#!/usr/bin/env python3
"""dashboard_job — one scheduled unit of the dashboard v1 recurring job.

  ./bench dashboard-job <device-key | auto> [--dry-run]
  python3 scripts/dashboard_job.py pixel8a --dry-run     # preflight + plan, no capture

Design: docs/dashboard-recurring-job-v1.md. Config: ops/dashboard-v1/schedule.json
(device keys, firing times, admission thresholds, retry policy). One invocation is
one sitting on one device. `auto` — what launchd runs every night at the times in
schedule.json "slots" — chooses the device: among the devices with no admitted
dashboard session since Monday 00:00 local, the attached, unheld ones (the iPhone
only inside its `auto_window` after `auto_idle_hours` without a record, the Mac only
while no heavy export pipeline runs), the one whose last admitted session is the
oldest (never measured = oldest; ties in schedule order); an entry with `auto: false`
is never chosen (by hand only: `./bench dashboard-job <key>`). A candidate whose
preflight says busy or not ready is passed over for the next one; when every
pending device is busy the firing polls per "retry" and chooses again. Each
device is measured once a week; a firing with nothing pending exits 0 and leaves
no ledger line. A device whose weekly set is in parts (schedule.json "parts": the
Mac since 2026-10-28, whose whole set outgrew one sitting's timeout) takes one
firing per part: a sitting runs one part, the first in the week's order with no
admitted session since Monday, and the week is done when every part has one (the
session of the whole set covers every part; a --cells file and a hand run with no
SESSION.json cover none: nobody knows which of its rows that one ran);
--part TAG runs a given part by hand. A device without parts is done for the week when every run
of its weekly plan has an admitted session since Monday: the set (its file, or each of its storage
halves) and each extra file; a session counts for the file its SESSION.json names, a hand run with
no SESSION.json for the whole plan, a --cells file (a slot, a coverage run) for none of it. A device
with a release_by (schedule.json, "HH:MM" local; docs/dashboard-recurring-job-v1.md §11) gives its
hold back by the first such time after the firing began: before the hold, the anchor phase and the
first payload run must be expected to end by then (else the device is passed over this firing, as
TooLate; the whole set gives way to the storage halves when only they fit); before each later run,
a run expected to end past it is not started, and the sitting closes with the runs it finished. The
runs left over run at a later firing of the week; a run under way is never stopped. --release-by
HH:MM|none sets or lifts it for one invocation. The sitting itself does only what a careful
operator did by hand for the first pass, in this order:

  preflight   device attached / unlocked / not held by another process / no foreign
              engine process / storage floor / host runner idle / the side builds the
              cells files launch are on the phone (a file whose build is missing is
              skipped by itself, the others run)
  hold        take the device's hold file for the run (hold_cli.py), and keep in it when
              the sitting expects to release it, rewritten as the sitting moves (expected_release,
              release_basis: scripts/hold_eta.py, docs/dashboard-recurring-job-v1.md §10)
  phase A     ./bench matrix matrices/anchors.cells   -> <campaign>-anchor
  admission   the fresh anchor against the newest ADMITTED session's anchor on this
              device that ran the same engine build (none: first session on that
              build): short / collapse / thermal rules (schedule.json "admission")
  phase B     ./bench matrix <dashboard cells>        -> <campaign>   (or one run per
              storage half, deleting other pushed copies when one lacks room (§13); or the
              sitting's part, <campaign> = <date>-dashboard-v1-<device>-<part tag>)
  close       SESSION.json in every campaign dir it created, a ledger line under
              logs/dashboard-job/, DASHBOARD.md re-rendered, hold released

Exit codes (ledger + launchd log):
  0 admitted and captured        3 busy — held, guarded, throttled, runner active
  4 aborted at admission         5 device not ready — absent, locked, no space, doctor FAIL
  6 whole-session timeout        2 configuration error
Busy and aborted sittings retry inside the firing's window per schedule.json
"retry"; one sitting per device (logs/dashboard-job/.job.lock.<device>): sittings
on different devices run side by side, a second run on a device already being
measured exits 3 at once, and `auto` holds .choose.lock while it picks so two
autos never pick the same device.

A phone's own firing (since 2026-12-23, docs/dashboard-recurring-job-v1.md §12): a slot of
schedule.json "slots" with "only": <phone key> is a launchd firing of its own,
`./bench dashboard-job auto --only <key>`: the same choice restricted to that one phone (its week,
window, idle hours, holds, its line, release_by), so the phones run side by side, one firing each.
While that firing is loaded in launchd (label com.edge-llm-bench.dashboard-v1.<key>), the shared
firing (`auto` with no --only) leaves the phone to it and only reports what it would find there;
while it is not loaded, the shared firing takes the phone as before. Only the shared firing puts
the Mac's week into the timing queue and runs the lab units. `auto --dry-run` prints every device's
next firing; --as-installed (dry run only) reads every own firing in the slots as loaded.

Since 2026-12-23 (design §13) a phone's own firing waits in the phone's line (scripts/line_keeper.py), runs one part per
sitting and joins the line again for the next; on every Android sitting one function (part_state) says which run can
start: its model files on the phone in the no-send window, its room, the phone's free-space floor. The hold names this
process from its first byte to its release (PhoneHold), and all that runs on the phone runs under it (run_on_phone).
`auto --only <key> --evening-send` sends the night's missing side builds and model files ahead.

--hold-held-by <pid> (one device, never `auto`): the device hold is already taken by that live
pid (a keeper script that queued for the phone through its waiting line); the job
checks that the hold file names it, neither acquires nor releases the hold, and stops with
exit 2 when the pid is dead or the hold names another pid.

--comparison <manifest> (a phone and --cells; scripts/compare.py passes it): the manifest goes into each
campaign dir of the sitting as compare.json before its first record, so scripts/build_summary.py leaves
the sitting out of the public summary; it is admitted and counted by the same rules as any other.

Nothing heavy runs on this host while a phone is held (§14): `bench matrix` leaves the summary to this job
(SUMMARY_LATER), the admission reads the sitting's own records, and once the phone is given back the summary, the pages
built from it and the post wait for this host's measurement window (after_phone).

After the ledger line, outside the hold, a sitting that exits 0 is handed to
scripts/dashboard_post.py (docs/dashboard-autopilot-v1.md): it commits the sitting's
campaign dirs locally when every one passes scripts/session_check.py, rebuilds
results/summary from the git index into the same commit and the dashboard page from
that commit, and pushes or publishes only what this checkout's switches turn on
(ops/autopilot/switch.json, all off, and its own switch.local.json: scripts/switches.py);
its exit code never changes the sitting's. A dry run prints that command only, and so does
--no-post (a sitting by hand whose commit and push wait for a person's review: the person runs
the printed command after it).

Before a device's weekly set, its pending retakes (logs/dashboard-job/retakes.json: a red point of
the dashboard page's rule that the post step found in a sitting, scripts/regression_watch.py) run as
one sitting of their own (docs/dashboard-autopilot-v1.md §8): the platform's rows of the anchors
file and each retake's row byte for byte in logs/dashboard-job/retake-<date>-<device>.cells,
campaign suffix retake-<slug>, the same preflight, hold, admission and close, its own ledger line
and post; an android native-benchmark retake row adds `./bench profile`'s pair in the same
campaign. `auto` takes a device whose weekly set is done when a retake of it is pending, and a
device with a pending retake before the others; the week counts weekly sets only (a retake
sitting's SESSION.json names its retakes). --cells (a run by hand) and --no-retake take none.

A Developer Device Platform lab unit (schedule.json platform "ddp", docs/dashboard-autopilot-v1.md
§9) has no device on this host, so `auto` never takes it as the firing's one device: after the
attached device's sitting (or at a firing with none) each lab unit whose weekly sitting is due runs
one (`ddp: …` lines in the auto log): the switch ddp_weekly on in this checkout, the checks `bench
doctor --platform ddp` requires (scripts/doctor.py check_ddp alone: no phone of this host is listed or
touched), the plan of `bench matrix --ddp --dry-run` within the switch's ddp_max_sessions (nothing is
billed past it), then `bench matrix <cells> --ddp <id>`. No hold, no reboot, no anchor
phase: SESSION.json is admitted when the sitting wrote records (each run carries its cap marks and
the text check), then the ledger line and the post as any sitting. At most once in its entry's
interval_days (6): an admitted session of the unit in the last 6 days, or a sitting in them that
ran Device Run sessions and was not admitted, means not due (not the attached devices' Monday week:
a Sunday-night sitting is not repeated at Monday 02:00). --no-ddp skips it; `dashboard_job.py <its
key>` runs it by hand.
What the job never does: edit a cells file, delete a raw record.
The storage cleanup deletes pushed MODEL COPIES on a storage-limited phone
between halves and prunes copies outside the weekly plan at the end of a sitting
(the host HF cache is the source), together with their engine caches and
firstEver markers — the markers must go with the caches, or
the next run 1 rebuilds the cache unlabelled and pools as speed.
"""
import argparse
import ast
import collections
import contextlib
import copy
import csv
import datetime
import fcntl
import fnmatch
import functools
import glob
import hashlib
import importlib
import importlib.util
import io
import json
import math
import os
import queue
import re
import shlex
import shutil
import signal
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.path.append(os.path.join(ROOT, "android", "ddp"))
import billing  # noqa: E402
import render_dashboard  # noqa: E402
from render_dashboard import CSV_PLATFORM, REGIME, is_beside_capture, load_cells  # noqa: E402
import beside_guard  # noqa: E402
import beside_turns  # noqa: E402
import build_summary  # noqa: E402
import run_flags  # noqa: E402
import run_mac_matrix  # noqa: E402
from bench_common import JAPANESE_TASK, tilde, in_cells, matches_prompt, text_prompt  # noqa: E402
import held_rows  # noqa: E402
import list_copy  # noqa: E402
import hold_eta  # noqa: E402
import mac_program  # noqa: E402
import measured_files  # noqa: E402
import not_run  # noqa: E402
import published_devices  # noqa: E402
import push_hours  # noqa: E402
import dashboard_plan  # noqa: E402
from dashboard_plan import (for_now_moment, for_now_until, tagged_lists, week_before, for_now_waits, for_now_rests,  # noqa: E402,F401
                            has_row, lists_with_rows, schedule_at, standing_or_changed, run_tag)
import regression_watch  # noqa: E402
import side_by_side  # noqa: E402
import adb_throttle  # noqa: E402
import device_ids  # noqa: E402
import phone_line  # noqa: E402
import phone_host_gate  # noqa: E402
import running_script  # noqa: E402
import iphone_screen  # noqa: E402
import iphone_store  # noqa: E402
import night_plan as night_notes  # noqa: E402
import flat_build  # noqa: E402
from phone_host_gate import MIN_TRANSFER, RELEASE_BY, WAIT_TOOL, host_stage, light_step, window_open  # noqa: E402
from phone_line import pid_alive, same_pid  # noqa: E402
from validate_cells import mac_capture_name as capture_name, without_mac_build  # noqa: E402
from validate_cells import MAC_BESIDE_PROGRAMS, MAC_BESIDE_RUNTIMES, canonical_cell_line, measured_mac_rows, parse_line, sampler_of  # noqa: E402
import gap_fill  # noqa: E402
import gone_runs  # noqa: E402
import repeat_moved  # noqa: E402
import older_beside  # noqa: E402
import switches  # noqa: E402

PY = sys.executable
SCHEDULE = os.path.join(ROOT, "ops", "dashboard-v1", "schedule.json")
# the step after a sitting that exits 0 (docs/dashboard-autopilot-v1.md): check, commit, page
POST = os.path.join(ROOT, "scripts", "dashboard_post.py")
POST_TIMEOUT_S = 3600
CLOUD_WEEK = "cloud-week"
CLOUD_WEEK_TIMEOUT_S = 3600
CLOUD_WEEK_VERDICTS = {0: "OK", 1: "REFUSED", 2: "CONFIG", 3: "HOLD", 4: "OK"}
# --no-post: the post command is printed, never run (main() sets it)
NO_POST = False
TRIAL = False           # --trial: every SESSION.json of this firing says so
# a retake's profile (`./bench profile`, scripts/why_slow/): a control run, then the row with profiling
PROFILE_TIMEOUT_S = 3600
LOG_DIR = os.path.join(ROOT, "logs", "dashboard-job")
OWN_LISTS = "own-lists.tsv"     # in LOG_DIR: campaign <TAB> its list, where the record does not name it as the schedule does (list_name)
SUMMARY_CSV = os.path.join(ROOT, "results", "summary", "device-runs.csv")
# a dashboard session's campaign (design §1): <date>-dashboard-v1-<device>[-<half>]-<plat>;
# the admission probe is <date>-dashboard-v1-<device>-anchor-<plat> and is not a session
DASHBOARD_CAMPAIGN = "-dashboard-v1-"
ANCHOR_CAMPAIGN_RE = r"-dashboard-v1-.*-anchor-"
# bench --platform name -> cells-file platform token (= campaign dir suffix); a DDP lab unit runs the
# android rows (bench matrix --ddp writes <campaign>-android)
PLATFORM_TOKEN = {"mac": "mac", "iphone": "ios", "android": "android", "ddp": "android", "windows": "windows",
                  "linux": "linux"}
RUNS_OF_A_ROW = {"android": 3, "iphone": 4}     # a line without runs= (run_campaign.py, bench_matrix_iphone.sh)
ANDROID_DEV_DIR = "/data/local/tmp/llmbench"
ANDROID_LOCK_DIR = "/tmp"
ANDROID_PRUNE_WAIT_S = 120
ANDROID_PRUNE_POLL_S = 5
# the Mac runner's own guard (scripts/bench_matrix_mac.sh heavy_guard), replicated so the
# job reports BUSY and polls instead of letting `bench matrix` fail once and give up the
# slot. Every pattern is anchored at the program the process runs: its argv[0] (the coreai
# venv's python, llm-benchmark, coreai-build), or the module / script a python argv[0]
# runs. Unanchored, a name anywhere in an argv matched: a prompt text in an
# agent CLI's argv that names coreai-models/.venv/bin/python would make this guard
# read an idle Mac as busy, and the runner's too.
MAC_HEAVY_PROGRAM_RE = re.compile(
    r"^[^ ]*(coreai-models/\.venv/bin/python|release/llm-benchmark( |$)|coreai-build compile)")
MAC_HEAVY_PYTHON_RE = re.compile(
    # python's own flags only before the module or script: a later operand is the argument of another program
    # (a python wrapper around an agent CLI whose prompt names scripts/convert.py is not the export)
    r"^[^ ]*[Pp]ython[0-9.]*( -[A-Za-z]*[IBEsSuOqbdRv][A-Za-z]*| -[XW] [^ ]+)* (-m coreai\.llm\.export|[^ ]*export_simple_template\.py|"
    r"[^ ]*scratchpad/export_[A-Za-z0-9_]*\.py|[^ ]*scripts/(convert|verify_lock)\.py|-m executorch\.extension\.llm\.export|"
    r"[^ ]*export_gemma4\.py|[^ ]*scripts/executorch/(export_|run_gemma4_export))")


def mac_heavy_command(command):
    """True when a live process whose argv (joined by spaces) is `command` is a heavy Mac
    pipeline by the runner's rule above: a Core AI export / benchmark / compile, or an
    ExecuTorch export, anchored at the program — never a name inside another process's
    arguments."""
    return bool(MAC_HEAVY_PROGRAM_RE.search(command) or MAC_HEAVY_PYTHON_RE.search(command))

EXIT_OK, EXIT_CONFIG, EXIT_BUSY, EXIT_ABORTED, EXIT_DEVICE, EXIT_TIMEOUT = 0, 2, 3, 4, 5, 6
VERDICT_NAME = {EXIT_OK: "OK", EXIT_CONFIG: "CONFIG", EXIT_BUSY: "BUSY",
                EXIT_ABORTED: "ABORTED", EXIT_DEVICE: "DEVICE", EXIT_TIMEOUT: "TIMEOUT"}
NOTHING = "NOTHING"     # a ledger line of a firing that measured nothing and is no failure (exit 0)


class Busy(Exception):
    """Retry later inside the slot window (exit 3)."""


class NotReady(Exception):
    """Needs a human (exit 5)."""


class ConfigError(Exception):
    """The invocation cannot run as given (exit 2)."""


class TooLate(Exception):
    """The sitting's first runs would end past the device's release_by: nothing started, no hold taken;
    `auto` passes the device over for this firing, a device by key exits 3."""


class NoSend(TooLate):
    """In the no-send window (§13) the sitting would need a model copy sent to the phone first: nothing started, the
    phone given back; `auto` passes the phone over as for release_by. The text names the copies."""


class FloorShort(Exception):
    """No part left tonight keeps the phone's free-space floor while it runs (§13): nothing started, the phone given
    back; the text has the figures."""


class BuildShort(FloorShort):
    """Every run left tonight launches a side build that is not on the phone (§13): nothing started, the line not joined; the
    evening step or a person brings the build."""


class NoRoom(Exception):
    """A phone's own firing waited in the phone's line (§13) past the latest start its release_by leaves for the
    anchor phase and one part: it has left the line; the text names what it waited behind."""


class HoldLost(Busy):
    """The phone's hold no longer names this sitting (removed by a person, or taken by another process): nothing is started
    on the phone under it, and what runs there is stopped."""


class DayOver(HoldLost):
    """A sitting by day (§19) gives the phone back before its run is over (DayTurn): the run is stopped and left for a
    later sitting."""


class Stopped(SystemExit):
    """A TERM or HUP (launchctl bootout, a logout) while a phone is held: the sitting ends as on any error, what runs on
    the phone stopped and the phone given back (stoppable)."""


# --hold-held-by: the pid that took the device hold for this sitting (None = the job takes it)
HOLD_KEEPER = None
# a dry run of a phone's own firing (§13, main: args.line_preview): its preflight reads a holder or a waiting keeper as
# what the firing would wait behind in the line, not as busy
LINE_PREVIEW = False
# the line keeper (scripts/line_keeper.py), the script name its line entry and the hold carry (the job's own hold's),
# how often it says what it waits behind, and how long past its latest time a keeper or a send still has for its last word
LINE_KEEPER = os.path.join(ROOT, "scripts", phone_line.KEEPER_NAME)
LINE_SCRIPT = "edge-llm-bench/scripts/dashboard_job.py"   # each phone has its own line: the job's name is enough
LINE_REPORT_S = 300
LINE_GRACE_S = 30
# attempt()'s reason, with exit 0 and no campaign dir, when an own firing has made or given up every run left
NOTHING_LEFT = "nothing left this firing can run"


# ---------------------------------------------------------------- utilities

_LOG = None


def log(msg):
    line = f"[{time.strftime('%F %T')}] {msg}"
    with contextlib.suppress(OSError, ValueError):      # a full disk costs the line, never the sitting
        print(line, flush=True)
    with contextlib.suppress(OSError, ValueError):
        if _LOG:
            _LOG.write(line + "\n")
            _LOG.flush()


def sh(cmd, timeout=60, env=None, cwd=ROOT):
    """(rc, combined output) — never raises on a non-zero exit."""
    try:
        # another process's arguments (ps) or a phone's text need not be valid UTF-8
        p = subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=timeout,
                           env=env, cwd=cwd)
        return p.returncode, (p.stdout or "") + (p.stderr or "")
    except subprocess.TimeoutExpired as e:
        return 124, f"timeout after {timeout}s: {e}"
    except OSError as e:
        return 127, str(e)


def no_send_start(now=None):
    """The next start of the no-send window from `now` (None when no window is set)."""
    if not NO_SEND:
        return None
    now = now or datetime.datetime.now()
    a = datetime.datetime.combine(now.date(), datetime.time(int(NO_SEND[0][:2]), int(NO_SEND[0][3:])))
    return a if a > now else a + datetime.timedelta(days=1)


@contextlib.contextmanager
def stoppable(on=True):
    """While a phone is held (`on`): TERM and HUP raise Stopped in the main thread, so the sitting's own cleanup runs (a
    plain TERM ends this process at once and leaves its run on the phone). Once: a second one during the cleanup is
    ignored."""
    if not on or threading.current_thread() is not threading.main_thread():
        yield
        return
    sigs = (signal.SIGTERM, signal.SIGHUP)

    def stop(signum, _frame):
        for s in sigs:
            signal.signal(s, signal.SIG_IGN)
        raise Stopped(128 + signum)
    before = {s: signal.signal(s, stop) for s in sigs}
    try:
        yield
    finally:
        for s, h in before.items():
            signal.signal(s, h if h is not None else signal.SIG_DFL)


def expand(p):
    return os.path.expanduser(p) if p else p


def read_hold(path):
    """phone_line.read_hold of a schedule path (~ expanded): None = no hold; {} = unowned; dict = owned."""
    return phone_line.read_hold(expand(path))


def pgrep(pattern):
    """The live processes that run one of these scripts ("run_campaign.py|run_cell.py"; "yardstick run" = the program and
    its first word), a line each: the pid and the argv text. Only the script a process runs counts (running_script.runs),
    never a name elsewhere in its line. An ssh client whose remote command names
    run_cell.py is no driver, nor is a shell that has the name in its -c text. `ps` and not `pgrep -fl`, which prints no
    argv on Linux; `ps` writes one line a process."""
    rc, out = sh(["ps", "-Awwo", "pid=,args="])
    if rc != 0 or not out.strip():
        raise Busy("the process list could not be read (ps): a running driver cannot be ruled out")
    mine = {os.getpid(), os.getppid()}
    lines = []
    for ln in out.splitlines():
        pid, _, args = ln.strip().partition(" ")
        if pid.isdigit() and int(pid) not in mine and any(
                running_script.runs(args, name, lambda pid=pid: running_script.process_cwd(pid)) for name in pattern.split("|")):
            lines.append(ln.strip())
    return lines


def driver_env(pid, var):
    """One variable of a live process's environment (`/proc/<pid>/environ` on Linux, `ps -E` on
    macOS), or None when the process is gone or does not set it. Only that variable is taken;
    nothing else of the environment is kept or logged (it carries the shell's secrets)."""
    if os.path.isdir("/proc"):
        try:
            with open(f"/proc/{pid}/environ", "rb") as fh:
                for item in fh.read().split(b"\0"):
                    if item.startswith(var.encode() + b"="):
                        return item.split(b"=", 1)[1].decode(errors="replace") or None
        except OSError:
            pass
        return None
    rc, out = sh(["ps", "-E", "-o", "command=", "-p", str(pid)])
    if rc != 0:
        return None
    m = re.search(r"(?:^|\s)" + re.escape(var) + r"=(\S+)", out)
    return m.group(1) if m else None


def driver_serial(pid):
    """The phone a host campaign driver drives, read from its environment: the bench
    wrapper hands run_campaign.py its phone (BENCH_ANDROID_SERIAL) and campaign (CAMPAIGN)
    through the environment, not argv. None when the process is gone or names no phone."""
    return driver_env(pid, "BENCH_ANDROID_SERIAL")


def other_phones_held(dev):
    """The keys of the other schedule devices whose live holds sit in this device's sibling hold
    files (the 17 Pro's .iphone_hold names its phone)."""
    mine = device_key_of(dev)
    keys = set()
    for path in dev.get("hold_also_check", []):
        h = read_hold(path)
        if not h or not pid_alive(h.get("pid")):
            continue
        other = KNOWN_DEVICES.get(str(h.get("device") or "").strip().lower())
        if other is not None and mine is not None and other != mine:
            keys.add(other)
    return keys


def iphone_runner_busy(udid, dev):
    """Why a live iPhone runner (scripts/bench_matrix_iphone.sh) makes this phone busy, or None.
    A runner whose environment names its phone (BENCH_UDID, the job's run_matrix env, or DEV) is
    read by that name: another schedule phone's runner shares only the host (2026-10-19 12:36: the
    17 Pro's runner held the 18 Pro's job at exit 3); this phone's, or an unknown id, is
    busy. macOS shows another session's environment as empty: such runners are explained only up to
    the number of other phones holding a live sibling lock (other_phones_held), one each; any runner
    left over may be this phone's and is busy."""
    mine = device_key_of(dev) or KNOWN_DEVICES.get(udid.lower())
    unnamed = []
    for ln in pgrep("bench_matrix_iphone.sh"):
        pid = ln.split(None, 1)[0]
        try:
            named = driver_env(int(pid), "BENCH_UDID") or driver_env(int(pid), "DEV")
        except ValueError:
            named = None
        if not named:
            unnamed.append(pid)
            continue
        other = KNOWN_DEVICES.get(named.strip().lower())
        if other is not None and mine is not None and other != mine:
            log(f"bench_matrix_iphone.sh pid {pid}: its environment names {other} — another phone's runner")
            continue
        return f"bench_matrix_iphone.sh is running (pid {pid}, device {named})"
    if unnamed:
        held = other_phones_held(dev)
        if len(unnamed) <= len(held):
            log(f"bench_matrix_iphone.sh pid(s) {', '.join(unnamed)}: environment unreadable; the live sibling "
                f"hold(s) name {', '.join(sorted(held))} — taken as those phones' runners")
            return None
        return (f"bench_matrix_iphone.sh is running (pid {', '.join(unnamed)}, phone unknown; "
                f"{len(held)} other phone(s) hold a sibling lock)")
    return None


# ---------------------------------------------------------------- preflight

# every name a hold file may use for a schedule device -> its key (register_devices, from the
# schedule the run loaded); device_key_of maps a device entry back to its key the same way
KNOWN_DEVICES = {}
PHONE_MODELS = {}   # an attached phone's key -> the model number its records carry


def register_devices(schedule):
    KNOWN_DEVICES.clear()
    PHONE_MODELS.clear()
    for key, d in (schedule.get("devices") or {}).items():
        if d.get("platform") in ("android", "iphone") and d.get("identifier"):
            PHONE_MODELS[key] = d["identifier"]
        for name in (key, d.get("display"), d.get("identifier"), d.get("serial"), d.get("udid"), d.get("coredevice")):
            if name:
                KNOWN_DEVICES[str(name).strip().lower()] = key


def device_key_of(dev):
    for name in (dev.get("key"), dev.get("identifier"), dev.get("serial"), dev.get("udid"), dev.get("coredevice"), dev.get("display")):
        if name and str(name).strip().lower() in KNOWN_DEVICES:
            return KNOWN_DEVICES[str(name).strip().lower()]
    return None


def require_model(dev, read):
    """NotReady for a phone of another model than the entry's. Every row is matched by this number, so the sitting
    would end after its anchor run with no row to show. A number that could not be read stops nothing."""
    if read and dev.get("identifier") and read != dev["identifier"]:
        known = ", ".join(f"{key} = {model}" for key, model in PHONE_MODELS.items())
        raise NotReady(f"this phone's model number is {read}, {device_key_of(dev)} is {dev['identifier']} "
                       f"(known: {known})")


def missing_id(dev):
    """The NotReady text when the host's device ids file (scripts/device_ids.py) gave a phone no id, else None."""
    key = device_key_of(dev) or dev.get("display") or "this device"
    if dev.get("platform") == "android" and not dev.get("serial"):
        return (f"no adb serial for {key}: add {{\"{key}\": {{\"serial\": \"<adb serial>\"}}}} to "
                f"{device_ids.path()} (scripts/device_ids.py)")
    if dev.get("platform") == "iphone" and not dev.get("udid"):
        return (f"no UDID for {key}: add {{\"{key}\": {{\"udid\": \"<UDID>\", \"coredevice\": \"<devicectl "
                f"identifier>\"}}}} to {device_ids.path()} (scripts/device_ids.py)")
    return None


def check_holds(dev, dry, line=True):
    """A live foreign pid in any of the device's hold files = busy. An
    unowned zero-byte hold cannot be attributed and is treated as busy too
    (someone's driver wrote it; leaving it alone costs a slot, taking the
    phone costs a measurement). With `line` and no keeper's hold, a keeper
    waiting in the phone's line = busy too (line_waiting)."""
    for path in [dev.get("hold")] + list(dev.get("hold_also_check", [])):
        if not path:
            continue
        h = read_hold(path)
        if h is None:
            continue
        if not h:
            raise Busy(f"unowned hold present: {path}")
        other, mine = KNOWN_DEVICES.get(str(h.get("device") or "").strip().lower()), device_key_of(dev)
        # only a sibling file: the device's own hold file is this phone's whatever its device field
        # says (hold_cli.py writes "S26" into every hold it takes, the iPhone 18 Pro's too)
        if path != dev.get("hold") and other is not None and mine is not None and other != mine:
            # the shared .iphone_hold serves two phones and names its phone:
            # a hold that names another device of the schedule is not
            # this sitting's business (2026-10-19 12:3x: another job held it for the 17 Pro while the
            # 18 Pro was free); a device string the schedule does not know stays busy
            log(f"hold at {path} names another device ({h.get('device')} = {other}, pid {h.get('pid')}, "
                f"{h.get('script')}): not this phone's")
            continue
        if HOLD_KEEPER is not None and same_pid(h.get("pid"), HOLD_KEEPER):
            log(f"hold kept by keeper pid {HOLD_KEEPER} at {path} — the sitting's own")
            continue
        if same_pid(h.get("pid"), os.getpid()):
            continue    # this sitting's own (hold_acquire reads the holds again with it taken)
        if h.get("pid") is not None and pid_alive(h.get("pid")):
            why = f"device held by pid {h.get('pid')} ({h.get('script')}) since {h.get('started')}: {path}"
            if dry and LINE_PREVIEW:
                # a dry run of a phone's own firing (§13): the firing waits in the line for this holder, and its
                # sitting reads the holds once its keeper holds the phone; the plan goes on as from that turn
                log(f"{why}: the own firing would wait for it in the phone's line [dry-run]")
                continue
            raise Busy(why)
        log(f"stale hold from pid {h.get('pid')} ({h.get('script')}) at {path} — "
            "not live; the acquire step will clear it" + (" [dry-run]" if dry else ""))
    if line and HOLD_KEEPER is None and not phone_line.names_pid(expand(dev.get("hold")), os.getpid()):
        # the hold is free (or stale): a keeper waiting in the phone's line takes it next, not this sitting (a
        # sitting that has the phone already has had its turn: the keepers behind it wait for it)
        why = line_waiting(dev)
        if why and dry and LINE_PREVIEW:
            log(f"{why}: the own firing would wait in the line with it [dry-run]")
        elif why:
            raise Busy(why)


def line_waiting(dev):
    """Why the phone's waiting line makes it busy for a sitting that would take the hold itself, or None.
    The jobs on this host queue for a shared phone in a line beside its hold (queue_cli.py, next to hold_cli.py:
    <hold>.queue, a JSON list). An entry whose `waiter` is a live `queue_cli.py wait` is a keeper polling for
    the hold, which takes it within seconds of its release; a sitting does not step in front of it (since
    2026-12-23, when each phone got its own firing, §12; hold_acquire reads the line again under its lock).
    Not counted: an entry with no live waiter (a place kept before its keeper starts, or a keeper gone: its
    `owner` pid dead; a waiter pid that started after the line's last write or whose command line is not this
    entry's `queue_cli.py wait <hold> <script> <owner>`, a reused pid of a wait killed hard), an entry without the field (a keeper of a version before
    2026-10-05, whose life cannot be read: a stale one would stop the phone for good) and the entry of a live
    holder (running; a dead holder's hold is free for the line, as queue_cli.py reads it). Only the device's
    own hold has a line here; a keeper's sitting (--hold-held-by) holds the phone already."""
    path = expand(dev.get("hold"))
    if not path:
        return None
    line = os.path.abspath(path) + ".queue"
    try:
        with open(line, encoding="utf-8") as fh:
            entries = json.load(fh)
        written = os.stat(line).st_mtime
    except (OSError, ValueError):
        return None
    if not isinstance(entries, list):
        return None
    holder = read_hold(path) or {}
    running = holder.get("script") if holder.get("script") and pid_alive(holder.get("pid")) else None
    for e in entries:
        if not isinstance(e, dict) or (running and e.get("script") == running):
            continue
        w = phone_line.keeper_waits(e, path, written)
        if w is not None:
            return (f"a keeper waits in the phone's line ({e.get('script', '?')}, pid {w}, queued "
                    f"{e.get('enqueued', '?')}): {line}")
    return None


@contextlib.contextmanager
def line_lock(path, wait_s=30):
    """The phone's line held still: the exclusive flock queue_cli.py takes on <hold>.queue.lock for every change
    of the line, for at most `wait_s` (it holds it for a load and a save); Busy past that, and Busy when the
    lock file can be neither made nor opened (the hold is never taken past the line unlocked)."""
    lock = os.path.abspath(path) + ".queue.lock"
    fd = None
    for flags in (os.O_RDWR | os.O_CREAT, os.O_RDONLY):   # a lock file another user made: read-only flocks too
        try:
            fd = os.open(lock, flags, 0o666)
            break
        except OSError as e:
            why = e
    if fd is None:
        raise Busy(f"the phone's line lock could not be opened ({why}): {lock}")
    try:
        end = time.time() + wait_s
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.time() >= end:
                    raise Busy(f"the phone's line stayed locked for {wait_s} s: {lock}")
                time.sleep(0.2)
        yield
    finally:
        os.close(fd)


def keeper_hold_problem(dev, pid):
    """--hold-held-by <pid>: why that pid's hold cannot stand for the job's own, or None.
    The pid must be alive and the device's hold file (schedule.json "hold") must name it."""
    if not pid_alive(pid):
        return f"keeper pid {pid} is not alive"
    path = dev.get("hold")
    if not path:
        return "this device has no hold file in schedule.json"
    h = read_hold(path)
    if h is None:
        return f"no hold at {expand(path)} (the keeper must hold it before the job starts)"
    if not same_pid(h.get("pid"), pid):
        return (f"the hold at {expand(path)} belongs to pid {h.get('pid')} ({h.get('script')}), "
                f"not to {pid}")
    return None


def adb_cmd(serial, *args):
    return ["adb", "-s", serial] + list(args)


def android_free_gb(serial):
    rc, out = sh(adb_cmd(serial, "shell", "df -k /data | tail -1"))
    parts = out.split()
    if rc != 0 or len(parts) < 4:
        return None
    try:
        return int(parts[3]) / 1e6  # KB -> GB
    except ValueError:
        return None


# A phone may hang on the Windows PC instead of this Mac (2026-12-08: the two Pixels). The PC's
# adb server is reached through a local port that ssh forwards to the PC (BENCH_PC_ADB_SOCKET
# overrides it); write 127.0.0.1, never localhost. The Mac's own server is tried first.
PC_ADB_SOCKET = os.environ.get("BENCH_PC_ADB_SOCKET", "tcp:127.0.0.1:5038")
_LOCAL_ADB_SOCKET = os.environ.get("ADB_SERVER_SOCKET")


def _adb_devices(socket):
    env = dict(os.environ)
    if socket:
        env["ADB_SERVER_SOCKET"] = socket
    else:
        env.pop("ADB_SERVER_SOCKET", None)
    rc, out = sh(["adb", "devices"], timeout=20, env=env)
    return {ln.split()[0]: ln.split()[1] for ln in out.splitlines()[1:]
            if len(ln.split()) >= 2} if rc == 0 else {}


def android_server(serial):
    """(adb server socket or None for the Mac's own, state word) for the serial; (None, None) when
    neither server lists it."""
    for socket in (_LOCAL_ADB_SOCKET, PC_ADB_SOCKET):
        state = _adb_devices(socket).get(serial)
        if state:
            return socket, state
    return None, None


def use_adb_server(serial, key=None, evening=False):
    """Point this process and every tool it starts (run_campaign, run_cell, adb) at the server that
    lists the serial. One device per firing, so a process-wide setting is safe. A phone the send limit
    names (send_rate) is reached through this process's throttling proxy in front of the PC's server
    (scripts/adb_throttle.py, §13). `evening`: the evening step, whose sends also wait while a timing run uses this
    computer (timing_run_file): any phone is reached through a proxy then, one behind this host's own server too."""
    socket, state = android_server(serial)
    limited = bool(key is not None and send_rate(key) and socket == PC_ADB_SOCKET)
    timing = timing_run_file() if evening and state else ""
    if socket:
        os.environ["ADB_SERVER_SOCKET"] = socket
        if socket != _LOCAL_ADB_SOCKET:
            log(f"{serial}: reached through the PC's adb server ({socket})")
    else:
        os.environ.pop("ADB_SERVER_SOCKET", None)
    if limited or timing:
        # the PC's link, also when the caller's own ADB_SERVER_SOCKET names it
        os.environ["ADB_SERVER_SOCKET"] = send_proxy(socket or OWN_ADB_SOCKET, limited, timing)
    if limited:
        log(f"{serial}: model sends held to {SEND_LIMIT['mb_per_s']:g} MB/s with the other phones of the "
            f"limit ({', '.join(SEND_LIMIT['phones'])}), through {os.environ['ADB_SERVER_SOCKET']}")
    if timing:
        log(f"{serial}: model sends wait while a timing run uses this computer")


# where adb's own server listens when nothing names another
OWN_ADB_SOCKET = "tcp:127.0.0.1:5037"


def timing_run_file():
    """This machine's file that holds a line while a timing run uses the computer (BENCH_MAC_TIMING_LOCK, else LOCAL_PATHS'
    "mac_timing_lock"), or "": the evening step waits for none."""
    return os.path.expanduser(os.environ.get("BENCH_MAC_TIMING_LOCK", "")) or local_path("mac_timing_lock")


# the send limit on the PC's link (schedule.json pc_send_limit, §13): {"mb_per_s": total MB/s, "phones": [keys]};
# None = off. Set by main() from the schedule
SEND_LIMIT = None
# a phone outside the limit is counted at this rate for a send's time: the Galaxy S26's pushes over its own cable ran at
# 30-34 MB/s on 2026-12-22, taken lower for a margin
UNLIMITED_SEND_B_S = 25e6
_PC_PROXY = {}


def send_rate(key):
    """Bytes a second a model send to phone `key` is counted at in a start test: its share of the limit (the total
    over the phones it names, as when they all send), or None when the limit is off or does not name it."""
    lim = SEND_LIMIT
    if not lim or key not in lim.get("phones", []):
        return None
    return float(lim["mb_per_s"]) * 1e6 / max(len(lim["phones"]), 1)


def send_pace(key):
    """Bytes a second a model send to phone `key` is counted at when its time decides something: send_rate, else
    UNLIMITED_SEND_B_S."""
    return send_rate(key) or UNLIMITED_SEND_B_S


def send_proxy(target, limited, timing):
    """This process's proxy in front of the adb server at `target` (started once) -> its socket: within the send limit when
    `limited`, waiting for a timing run's end when `timing` names the file that says so."""
    p = _PC_PROXY.get((target, limited, timing))
    if p is None:
        p = _PC_PROXY[(target, limited, timing)] = adb_throttle.Proxy(
            target,
            adb_throttle.Bucket(os.path.join(LOG_DIR, ".pc-send-bucket"), float(SEND_LIMIT["mb_per_s"]) * 1e6)
            if limited else None,
            adb_throttle.TimingRun(timing) if timing else None)
    return p.socket


def sends_paused():
    """Seconds this process's sends have waited for a timing run on this computer, in all."""
    return sum(p.paused() for p in _PC_PROXY.values())


def drop_sends():
    """End what is still on its way through this process's proxies (adb_throttle.Proxy.drop_connections): called when
    nothing of a run is left on this host, before the phone can go back."""
    for p in _PC_PROXY.values():
        n = p.drop_connections()
        if n:
            log(f"{n} adb connection{'s' if n != 1 else ''} left open by the run ended")


def send_seconds(key, dev, runs):
    """{stage key: seconds} the model copies each matrix run still sends to phone `key` take at its share of the send
    limit (send_rate; the copies not on the phone, sized from the host's Hub cache: android_push_need_gb), for the
    start tests (hold_eta.Sitting send); {} when the limit does not name the phone."""
    rate = send_rate(key)
    if not rate or dev.get("platform") != "android":
        return {}
    out = {}
    for kind, cells, _ in runs:
        if kind == "matrix" and f"{kind}|{cells}" not in out:
            need, _ = android_push_need_gb(dev["serial"], cells, dev)
            if need:
                out[f"{kind}|{cells}"] = need * 1e9 / rate
    return out


def check_send_limit(lim):
    """schedule.json pc_send_limit -> the setting, or None when off (absent, null, mb_per_s 0); ValueError when
    malformed."""
    if lim is None:
        return None
    if not isinstance(lim, dict):
        raise ValueError("pc_send_limit must be an object")
    rate, phones = lim.get("mb_per_s"), lim.get("phones")
    if not isinstance(rate, (int, float)) or isinstance(rate, bool) or rate < 0:
        raise ValueError("pc_send_limit.mb_per_s must be a number >= 0 (0: off)")
    if not isinstance(phones, list) or not all(isinstance(p, str) for p in phones):
        raise ValueError("pc_send_limit.phones must be a list of device keys")
    return lim if rate > 0 and phones else None


# the no-send window (schedule.json no_send_window, §13): ("HH:MM", "HH:MM") while the job sends no model file from
# this Mac to any phone; None = off. Set by main() from the schedule
NO_SEND = None


def check_no_send(win):
    """schedule.json no_send_window -> (from, to) "HH:MM", or None when off (absent, null); ValueError when
    malformed."""
    if win is None:
        return None
    if not isinstance(win, dict) or not all(isinstance(win.get(k), str) and re.fullmatch(r"\d\d:\d\d", win[k])
                                            for k in ("from", "to")):
        raise ValueError('no_send_window must be {"from": "HH:MM", "to": "HH:MM"} (or null: off)')
    return win["from"], win["to"]


def no_send_until(now=None):
    """The end of the no-send window when `now` is inside it, else None (a window past midnight wraps)."""
    if not NO_SEND:
        return None
    now = now or datetime.datetime.now()
    a, b = (datetime.datetime.combine(now.date(), datetime.time(int(t[:2]), int(t[3:]))) for t in NO_SEND)
    if a <= b:
        return b if a <= now < b else None
    if now >= a:
        return b + datetime.timedelta(days=1)
    return b if now < b else None


def android_state(serial):
    """adb's state word for the serial ('device', 'unauthorized', ...) or None, from the Mac's
    server or the PC's."""
    return android_server(serial)[1] if serial else None


def android_uptime_hours(serial):
    rc, out = sh(adb_cmd(serial, "shell", "cat /proc/uptime"))
    try:
        return float(out.split()[0]) / 3600
    except (ValueError, IndexError):
        return None


def android_memory_gb(serial):
    """(MemAvailable, swap in use) in GB from /proc/meminfo, or (None, None)."""
    rc, out = sh(adb_cmd(serial, "shell", "cat /proc/meminfo"))
    kv = {}
    for ln in out.splitlines():
        parts = ln.replace(":", " ").split()
        if len(parts) >= 2 and parts[1].isdigit():
            kv[parts[0]] = int(parts[1])
    try:
        return kv["MemAvailable"] / 1e6, (kv["SwapTotal"] - kv["SwapFree"]) / 1e6
    except KeyError:
        return None, None


def _gb(x):
    return "?" if x is None else f"{x:.2f}"


def android_reboot_if_stale(dev, dry):
    """Opt-in per device (`reboot_before` in schedule.json): reboot the phone
    before the sitting when its uptime exceeds `uptime_hours`, wait for
    sys.boot_completed, settle `settle_seconds`, drop background apps
    (`am kill-all`), and log uptime / MemAvailable / swap in use before and
    after. Called after the hold is taken, so no other job starts on the
    phone across the reboot. Returns True when it rebooted; a dry run only
    reports."""
    cfg = dev.get("reboot_before")
    if not cfg:
        return False
    serial = dev["serial"]
    limit = float(cfg.get("uptime_hours", 2))
    up = android_uptime_hours(serial)
    avail, swap = android_memory_gb(serial)
    log(f"uptime {_gb(up)} h, MemAvailable {_gb(avail)} GB, swap in use {_gb(swap)} GB "
        f"(reboot_before: uptime over {limit:g} h)")
    if up is None or up <= limit:
        log("no reboot: uptime within the limit" if up is not None else "no reboot: uptime unreadable")
        return False
    settle = int(cfg.get("settle_seconds", 300))
    if dry:
        log(f"would reboot the phone (uptime {up:.1f} h > {limit:g} h), wait for boot, "
            f"settle {settle} s, am kill-all [dry-run]")
        return False
    log(f"rebooting the phone: uptime {up:.1f} h > {limit:g} h")
    sh(adb_cmd(serial, "reboot"), timeout=30)
    time.sleep(float(cfg.get("reboot_grace_seconds", 10)))
    deadline = time.time() + float(cfg.get("boot_timeout_seconds", 300))
    booted = False
    while time.time() < deadline:
        rc, out = sh(adb_cmd(serial, "shell", "getprop sys.boot_completed"), timeout=20)
        if rc == 0 and out.strip() == "1":
            booted = True
            break
        time.sleep(5)
    if not booted:
        raise NotReady(f"{serial} did not finish booting within "
                       f"{cfg.get('boot_timeout_seconds', 300)} s of the reboot — look at the phone")
    log(f"boot completed; settling {settle} s")
    time.sleep(settle)
    if cfg.get("kill_background", True):
        sh(adb_cmd(serial, "shell", "am kill-all"))
        log("am kill-all: background processes dropped")
    # a phone waiting for its first unlock hides credential-encrypted storage;
    # the model directory must be readable before a cell runs
    rc, out = sh(adb_cmd(serial, "shell", f"ls {ANDROID_DEV_DIR}/models | head -1"))
    if rc != 0 or not out.strip():
        raise NotReady(f"{serial}: {ANDROID_DEV_DIR}/models unreadable after the reboot "
                       "(first unlock pending?) — unlock the phone once")
    rc, out = sh(adb_cmd(serial, "shell", "dumpsys power | grep -m1 mWakefulness="))
    if "Awake" not in out:
        sh(adb_cmd(serial, "shell", "input keyevent KEYCODE_WAKEUP"))
        log("screen woken after the reboot (KEYCODE_WAKEUP)")
    up2 = android_uptime_hours(serial)
    avail2, swap2 = android_memory_gb(serial)
    log(f"after reboot: uptime {_gb(up2)} h, MemAvailable {_gb(avail2)} GB, swap in use {_gb(swap2)} GB")
    return True


def iphone_row(udid):
    """The phone's line of `devicectl list devices`, "" when it has none."""
    rc, out = devicectl("list", "devices")
    return next((ln for ln in out.splitlines() if udid in ln), "")


def iphone_attached(udid, row=None):
    """Whether the phone can be reached, by the State in its line of `devicectl list devices` (`row`, read here without it):
    "available (paired)" or "connected". One that is away stays in the list as "unavailable" or "disconnected", so whole
    words count, and only those behind its identifier: the name before it may be any."""
    row = iphone_row(udid) if row is None else row
    return re.search(r"\b(?:available|connected)\b", row.partition(udid)[2]) is not None


def mac_guard():
    """Busy when a Mac capture runs or a heavy pipeline would contend for
    unified memory (the runner's own guard, replicated so the job reports
    BUSY and polls instead of letting `bench matrix` fail once)."""
    # ortgenai_mac.py: the ONNX Runtime GenAI cells' own driver, run by the matrix runner or by hand
    if pgrep("bench_matrix_mac.sh") or pgrep("yardstick run") or pgrep("scripts/ortgenai_mac.py"):
        raise Busy("a Mac capture is already running")
    # one line per process, its state and argv; a stopped one (T: paused for a timing window) does not count
    # and a live one gets GUARD_WAIT seconds to end, as in the runner's guard
    end = time.monotonic() + float(os.environ.get("GUARD_WAIT", "180"))
    while True:
        rc, out = sh(["ps", "-Awwo", "stat=,command="])
        if rc != 0 or not out.strip():
            raise Busy("the process list could not be read (ps): a heavy pipeline cannot be ruled out")
        live = [p[1] for p in (ln.split(None, 1) for ln in out.splitlines())
                if len(p) == 2 and not p[0].startswith("T")]
        heavy = [ln.strip() for ln in live if mac_heavy_command(ln.strip()) and "grep" not in ln]
        if not heavy:
            return
        left = end - time.monotonic()
        if left <= 0:
            # the whole command line (up to 600 chars): a cut name ("…/MacOS/Py") did not say which process held it
            raise Busy(f"heavy pipeline running (unified-memory contention): {heavy[0][:600]}")
        time.sleep(min(10, left))


def on_phone(rows, dev):
    """The rows of a cells file as phone `dev` runs them (android/bench/phone_settings.py row_options: which llama.cpp file
    and which step its CPU rows get); without a phone, as they stand."""
    return phone_runner().phone_settings.on_phone(rows, (dev or {}).get("identifier"))


def phone_tools(cells_file, dev=None):
    """[(row, the tool it launches from a folder laid on the phone for it, or None)] of a cells file's Android rows that run
    on `dev`; the runner says which tool a row starts (run_cell.tool_in_own_folder: a side build's,
    engine-build=, android/README.md "Side builds"; an ExecuTorch runner; ONNX Runtime GenAI's). Excluded rows launch
    nothing (on the phone `dev`, those exclude-on= names too); a file that is not there is left to `bench matrix` to
    report."""
    path = os.path.join(ROOT, cells_file)
    if not os.path.exists(path):
        return []
    key = device_key_of(dev) if dev else None
    return [(c, phone_runner().tool_in_own_folder(c["runtime"], c["model_id"], c["task"], c["opts"]))
            for c in on_phone(load_cells(path), dev) if c["platform"] == "android" and not c["exclude"]
            and (key is None or key not in c["exclude_on"])]


def side_build_tools(cells_file, dev=None, beside=None):
    """The on-device paths of the tools a cells file's rows launch from folders of their own (phone_tools). `beside`: True,
    those of its beside= rows alone; False, those of all others."""
    return sorted({tool for c, tool in phone_tools(cells_file, dev)
                   if tool and (beside is None or beside == bool(c["opts"].get("beside")))})


def nothing_left(cells_file, dev, wrong):
    """Whether the file does not run without the tools of `wrong` ({tool: words}): its anchor row launches one, or every
    other row does. A newer release's rows (beside=) keep no file going: they say something beside the pinned ones only.
    A program of the phone's own folder among them stops the file whole: the anchors measured with it may run it (flat_missing).
    A row that only came along with one that is due (side_by_side.along) keeps none going either."""
    rows = phone_tools(cells_file, dev) if wrong else []
    came = side_by_side.along(os.path.join(ROOT, cells_file)) if wrong else {}
    return bool(wrong) and (any(os.path.dirname(tool) == ANDROID_DEV_DIR for tool in wrong)
                            or any(tool in wrong for c, tool in rows if c["anchor"])
                            or all(tool in wrong for c, tool in rows if not c["anchor"] and not c["opts"].get("beside")
                                   and c["line"] not in came))


def rows_without_tool(cells_file, dev, wrong):
    """The rows of a file that launch a tool of `wrong`, each with that tool, for a log line."""
    return "; ".join(" ".join([c["runtime"], *([c["opts"]["backend"]] if c["opts"].get("backend") else []), c["model_id"],
                               c["task"], "needs", tool[len(ANDROID_DEV_DIR) + 1:]])
                     for c, tool in phone_tools(cells_file, dev) if tool in wrong)


# what android_side_builds_missing says of a build whose folder is there without the tool: the evening step adds the file
NO_TOOL_THERE = "its folder is there without it"
# the ledger's words before "<run's tag> (<rows_without_tool>), ..."; scripts/night_report.py makes a line of each row
ROWS_LEFT_OUT = "rows left out, side build not on the phone"


def android_side_builds_missing(serial, cells_files, mine=False, dev=None):
    """cells file -> {side-build tool it launches: what is wrong} for the tools the phone does not have as
    android/engine-pins.json says: "" when the build's folder is not there, else words about what is there in its
    place. run_cell.py stops each such cell before its launch (observed_engine), so the job leaves those rows out
    (BENCH_TOOLS_NOT_THERE; the whole file when no other row is in it, nothing_left; beside= rows by their build when they
    alone launch it, builds_apart) and runs the others; the evening step sends the builds, or the tools, that are not there. One `ls` tells what is there; on a phone
    that is the caller's (`mine`) the runner's witness reads the files too (run_cell.side_build_witness)."""
    tools = {f: side_build_tools(f, dev) for f in cells_files}
    wanted = {t: phone_runner().side_build(t).path for ts in tools.values() for t in ts}
    if not wanted:
        return {}
    rc, out = sh(adb_cmd(serial, "shell", "ls -d " + " ".join(sorted({*wanted, *wanted.values()})) + " 2>/dev/null"))
    there, wrong = set(out.split()), {}
    for tool, folder in wanted.items():
        if tool not in there:
            wrong[tool] = NO_TOOL_THERE if folder in there else ""
        elif mine:
            wrong[tool] = phone_runner().side_build_witness(tool, serial)
    wrong = {t: why for t, why in wrong.items() if why is not None}
    return {f: {t: wrong[t] for t in ts if t in wrong} for f, ts in tools.items() if any(t in wrong for t in ts)}


def flat_server_missing(serial, cells_files, dev=None):
    """Words when a row of these files, an anchor row too, runs in the llama-server of the flat llama.cpp build
    (android/README.md, "Push runtime to the device": by hand, once a release) and the phone has none, or one of another build;
    else None. An anchor row without its tool leaves a sitting without a verdict, so this is a reason for the whole device."""
    server = f"{ANDROID_DEV_DIR}/llama-server"
    if not any(c["runtime"] == "llama.cpp" and tool is None and phone_runner().counts_second_pass("llama.cpp", c["task"])
               for f in cells_files for c, tool in phone_tools(f, dev)):
        return None
    _, out = sh(adb_cmd(serial, "shell", f"[ -x {server} ] && sha256sum {server} || echo LACKS"))
    pins = phone_runner().load_pins(serial)
    tag = pins.get("android_pins", {}).get("llama.cpp")
    want, has = pins.get("llama.cpp", {}).get(tag, {}).get("llama_server_sha256"), re.search(r"\b[0-9a-f]{64}\b", out)
    if "LACKS" in out.split():
        wrong = "is not on the phone"
    elif want and has and has[0] != want:
        wrong = f"is not the one of {tag} (its sha256 begins with {has[0][:12]}, not {want[:12]})"
    else:
        return None
    return (f"{server} {wrong}: the text rows of llama.cpp and the anchor run in it — push it first, with its libraries "
            "(android/README.md, 'Push runtime to the device')")


def builds_words(tools):
    """One cells file's entry of android_side_builds_missing, for a log line."""
    return ", ".join(tool + (f" ({why})" if why else "") for tool, why in tools.items())


def builds_apart(missing, dev, *, sending=False):
    """android_side_builds_missing's answer in two: (what keeps a cells file from running, {cells file: {build
    (beside_guard.build_of): what is wrong}} of the builds that only its beside= rows launch). Those rows are left out and
    the file runs: a newer release never costs the pinned one its run. A file that measures nothing else is not run."""
    stops, beside = {}, {}
    for f, tools in missing.items():
        only = set(side_build_tools(f, dev, beside=True)) - set(side_build_tools(f, dev, beside=False))
        if only and not any(c["platform"] == "android" and not c["exclude"] and not c["anchor"] and not c["opts"].get("beside")
                            and device_key_of(dev) not in c["exclude_on"] for c in load_cells(os.path.join(ROOT, f))):
            only = set()
        # Send a newer build last even when one of its programs can already run.
        running = set() if sending else {tool_build(t) for t in only - tools.keys()}
        for tool, why in tools.items():
            if tool in only and tool_build(tool) not in running:
                beside.setdefault(f, {})[tool_build(tool)] = why
            else:
                stops.setdefault(f, {})[tool] = why
    return stops, beside


def tool_build(tool):
    """The build (beside_guard.build_of) a tool of side_build_tools belongs to, a LiteRT-LM or a llama.cpp one."""
    engine = "litert-lm" if os.path.basename(tool) == "litert_lm_advanced_main" else "llama.cpp"
    return f"{engine}/{tool.split('/engines/')[1].split('/')[0]}"


def note_builds(info, missing, dev):
    """Keep android_side_builds_missing's answer for this sitting in `info`, in builds_apart's two parts."""
    info["side_build_missing"], info["beside_missing"] = builds_apart(missing, dev)


def own_build_words(tools):
    """What is wrong with the builds in the phone's own folder, of one cells file's entry (flat_missing), or ""."""
    said = ", ".join(why for tool, why in (tools or {}).items() if os.path.dirname(tool) == ANDROID_DEV_DIR)
    return f"the phone's own build is not the pinned one ({said})" if said else ""


def preflight_android(dev, dry, cells_files=()):
    why = missing_id(dev)
    if why:
        raise NotReady(why)
    serial = dev["serial"]
    state = android_state(serial)
    if state is None:
        raise NotReady(f"{serial} not visible to adb — plug it in")
    if state != "device":
        raise NotReady(f"{serial} adb state {state!r} — authorize USB debugging")
    use_adb_server(serial, device_key_of(dev))
    rc, out = sh(adb_cmd(serial, "shell", "getprop ro.product.model"))
    require_model(dev, out.strip() if rc == 0 else "")
    for ln in pgrep("run_campaign.py|run_cell.py"):
        # run_cell.py names its phone in argv (--serial); a campaign driver names it only
        # in its environment (driver_serial), so the job's own sitting on another phone
        # made this phone report busy (2026-10-15, Pixel 8a during an S26 sitting). A
        # driver that names no phone either way counts as busy (conservative).
        m = re.search(r"--serial\s+(\S+)", ln)
        other = m.group(1) if m else driver_serial(int(ln.split(None, 1)[0]))
        if other and other != serial:
            continue
        raise Busy(f"host driver running: {ln.strip()[:160]}")
    # the campaign lock (run_campaign.py takes it for real; this is a probe)
    lock_path = os.path.join(ANDROID_LOCK_DIR, f"edge-llm-bench-android-{serial}.lock")
    try:
        fh = open(lock_path, "w")
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(fh, fcntl.LOCK_UN)
        fh.close()
    except OSError:
        raise Busy(f"campaign lock held: {lock_path}")
    check_holds(dev, dry)
    # the engines the Android rows run: LiteRT-LM, llama.cpp, ONNX Runtime GenAI (ortgenai_run,
    # model_benchmark in run_cell.ORTGENAI_DIR)
    rc, out = sh(adb_cmd(serial, "shell", "ps -A | grep -E 'litert_lm|llama|ortgenai_run|model_benchmark' | grep -v grep"))
    foreign = [ln for ln in out.splitlines() if ln.strip()]
    if foreign:
        raise Busy(f"foreign engine process on the phone: {foreign[0].strip()}")
    rc, out = sh(adb_cmd(serial, "shell", "dumpsys thermalservice | grep 'Thermal Status'"))
    m = re.search(r"Thermal Status: (\d+)", out)
    log(f"thermal status {m.group(1) if m else '?'} (the runner waits for 0 itself)")
    # a charge-throttle cap shows as scaling_max_freq far below cpuinfo_max_freq
    rc, out = sh(adb_cmd(serial, "shell",
                         "for p in /sys/devices/system/cpu/cpufreq/policy*; do "
                         "echo $(cat $p/scaling_max_freq) $(cat $p/cpuinfo_max_freq); done"))
    capped = []
    for ln in out.splitlines():
        try:
            cur, mx = (int(x) for x in ln.split())
            if mx and cur < 0.6 * mx:
                capped.append(f"{cur // 1000}/{mx // 1000} MHz")
        except ValueError:
            continue
    if capped:
        raise Busy(f"CPU frequency capped (charge/thermal throttle): {', '.join(capped)}")
    free = android_free_gb(serial)
    log(f"free on /data: {free:.1f} GB" if free is not None else "free on /data: unknown")
    # a side build that is not on the phone (android/README.md, "Side builds") costs only the
    # rows that launch it: phase B leaves them out and runs the rest; with nothing left to run the
    # device is not ready
    info = {"free_gb": free}
    note_builds(info, android_side_builds_missing(serial, cells_files, dev=dev), dev)
    missing = info["side_build_missing"]
    for f, tools in missing.items():
        log(f"side build not on the phone for {f}: {builds_words(tools)} — "
            + ("that file is skipped" if nothing_left(f, dev, tools) else "these rows are left out, the others run")
            + f": {rows_without_tool(f, dev, tools)}")
    for f, builds in info["beside_missing"].items():
        log(f"side build not on the phone for {f}: {builds_words(builds)} — its beside= rows are left out, the file runs")
    if cells_files and all(nothing_left(f, dev, missing.get(f)) for f in cells_files):
        raise NotReady("side build not on the phone for " + ", ".join(cells_files)
                       + " — push it first (android/README.md, 'Side builds')")
    why = flat_server_missing(serial, cells_files, dev)
    if why:
        raise NotReady(why)
    return info


def devicectl(*args, timeout=90):
    return sh(["xcrun", "devicectl"] + list(args), timeout=timeout)


def preflight_iphone(dev, dry, cells_files=()):
    why = missing_id(dev)
    if why:
        raise NotReady(why)
    udid = dev["udid"]
    if not dev.get("app"):
        raise NotReady("schedule.json: iphone device needs an explicit \"app\" bundle id "
                       "(the runner's default is the retired app)")
    if not iphone_attached(udid):
        raise NotReady(f"{udid} not available to devicectl — connect + trust the phone")
    model = re.search(r"\((iPhone\d+,\d+)\)", iphone_row(udid))   # the listing's Model column
    require_model(dev, model[1] if model else "")
    busy = iphone_runner_busy(udid, dev)
    if busy:
        raise Busy(busy)
    check_holds(dev, dry)
    rc, out = devicectl("device", "info", "lockState", "--device", udid)
    if rc != 0:
        raise NotReady(f"lockState query failed: {out.strip()[-200:]}")
    if "passcodeRequired: false" not in out:
        raise NotReady("phone is locked — a headless launch is refused until it is "
                       "unlocked (Auto-Lock Never for the session)")
    rc, out = devicectl("device", "info", "apps", "--device", udid, timeout=120)
    if rc == 0 and dev["app"] not in out:
        raise NotReady(f"{dev['app']} is not installed on the phone")
    if rc != 0:
        log("WARN could not list apps — install state unverified")
    return {}


def iphone_items(dev, cells_file):
    """What the iPhone rows of a cells file need on the phone (iphone_store.items_of), with the extra catalog the run will
    have; [] with a WARN when the file or a catalog cannot be read: the runner then says what is wrong with it."""
    catalog = device_env(dev, plan_entry(dev, cells_file)).get("BENCH_EXTRA_CATALOG")
    try:
        return iphone_store.items_of(cells_file, os.path.join(ROOT, os.path.expanduser(catalog)) if catalog else None)
    except (OSError, ValueError, KeyError) as e:
        log(f"WARN storage: what {cells_file} needs on the phone is not known ({type(e).__name__}: {e})")
        return []


def iphone_notes(key, **changes):
    """What the evening check leaves on this host for the phone's next firings (logs/dashboard-job/iphone-<key>.json), after
    `changes`: "copies", {bundle: {file: bytes}} of the bundle copies that began and were not seen whole since; "morning",
    {"day", "cells"}: the run it made room for and brought the models of, and the day of that run."""
    path = os.path.join(LOG_DIR, f"iphone-{key}.json")
    try:
        with open(path, encoding="utf-8") as fh:
            notes = json.load(fh)
    except (OSError, ValueError):
        notes = {}
    notes = notes if isinstance(notes, dict) else {}
    if changes:
        notes.update(changes)
        os.makedirs(LOG_DIR, exist_ok=True)
        with open(path + ".new", "w", encoding="utf-8") as fh:
            json.dump(notes, fh, indent=1, sort_keys=True)
        os.replace(path + ".new", path)
    return notes


def iphone_storage(key, dev, env, dry=False):
    """The iphone_store.Store of a phone this process holds, or None (and why in the log). A bundle whose copy broke off
    (iphone_notes) counts as missing until every file of it is there in its size."""
    try:
        with light_step("iPhone file listing", env=env, logger=log):
            files = iphone_store.read_files(dev)
        with light_step("iPhone free space", env=env, logger=log):
            store = iphone_store.Store(files, iphone_store.read_free(dev))
    except iphone_store.Unread as e:
        log(f"storage: not read: {e}")
        return None
    if not dry and store.free is not None and store.free < iphone_store.START_MARGIN:
        iphone_notes(key, full=f"{datetime.datetime.now():%F}")
    copies = iphone_notes(key).get("copies") or {}
    cut = {bundle: sizes for bundle, sizes in copies.items() if not store.whole(bundle, sizes)}
    store.cut = frozenset(cut)
    if cut:
        log(f"storage: the copy of {', '.join(sorted(cut))} broke off: not whole on the phone")
    if cut != copies and not dry:
        try:
            iphone_notes(key, copies=cut)
        except OSError as e:
            log(f"WARN {e}: the note of a finished copy stays and is looked at again")
    log(f"storage: {len(store.files)} files of the app, {sum(store.files.values()) / 1e9:.1f} GB; free on the phone "
        + (f"{store.free / 1e9:.1f} GB" if store.free is not None else "unknown"))
    return store


BOXED = "a box is on the phone's screen"
BOX_TAP = "a person has to tap it away (OK or Later, never Install)"


def box_words(said):
    """What a box on the phone's screen says, in the words of the ledger and the log, which stay on this computer. A screen
    can show anything of the phone's owner (an address, a code): a file that is committed gets BOXED without it."""
    return f'{BOXED} ("{said}"): {BOX_TAP}'


def screen_reader():
    """The compiled scripts/screen_words.swift; the evening check builds it (iphone_evening)."""
    return os.path.join(LOG_DIR, "bin", "screen_words")


def iphone_box(key, dev, env):
    """What the box over the bench app says on the phone this process holds; "" when nothing is seen. The picture stays in
    the log folder, the words in the log and the ledger (box_words)."""
    path = os.path.join(LOG_DIR, "screens", f"{key}-{datetime.datetime.now():%Y-%m-%d-%H%M%S}.png")
    with light_step("iPhone screen", env=env, logger=log):
        failed = iphone_screen.picture(iphone_store.call, dev, path)
        lines = (iphone_screen.words(iphone_store.call, screen_reader(), path)
                 if not failed and iphone_screen.reader_ready(screen_reader()) else None)
    if failed:
        log(f"screen: no picture of it: {failed}")
        return ""
    said = iphone_screen.box_of(lines or [])
    log(f"screen: {path}: " + (f"a box: {said}" if said else "no box seen" if lines is not None else "its text was not read"))
    return said


def iphone_silent(key, dev, env, failed):
    """`failed` (failed_cells), with a box over the app in place of a launch that began nothing, twice: (for SESSION.json,
    which is committed: that there is a box; for the ledger, which is not: what it says too)."""
    if not any(why.startswith(iphone_store.SILENT) for _, why in failed):
        return failed, failed
    said = iphone_box(key, dev, env)

    def named(box):
        return [(cell, (box or f"{why}: a person has to look at the phone's screen") if why.startswith(iphone_store.SILENT)
                 else why) for cell, why in failed]
    return (named(f"{BOXED}: {BOX_TAP}"), named(box_words(said))) if said else (named(""), named(""))


NEURAL_OK = "the Neural Engine gives as before"
NEURAL_BAND = 0.15      # of the last number: the GPU, where a refused model lands, is further away


NEURAL_WAITS = "the phone's storage was full on {}, and no known model has run on the Neural Engine since"


def full_since(key):
    """The day of the last firing whose ledger line said that the phone's storage was full, "" when a known bundle has given
    its number since (iphone_neural). After a full storage the Neural Engine can refuse models it took before, and Core AI
    then puts them on the GPU without a word."""
    path, day = os.path.join(LOG_DIR, "ledger.tsv"), ""
    if os.path.exists(path):
        with open(path, encoding="utf-8", errors="replace") as fh:
            for row in csv.DictReader(fh, delimiter="\t", quoting=csv.QUOTE_NONE):
                if row["device"] == key and row["reason"]:
                    day = ("" if NEURAL_OK in row["reason"] else
                           row["started"][:10] if iphone_store.FULL_START in row["reason"] else day)
    # Cleanup can restore space before the firing writes its ledger entry.
    return iphone_notes(key).get("full") or day


def iphone_neural(dev, items, day):
    """One known bundle on the Neural Engine after a full storage -> (it gives its last number again, the words for the
    ledger). The smallest of `items` with a number on record."""
    known, plat = [], CSV_PLATFORM[PLATFORM_TOKEN["iphone"]]
    warm = [r for r in load_rows() if r["platform"] == plat and r["device"] == dev["identifier"] and r["task"] == "short-chat"
            and r["runtime"].startswith("core-ai") and r["cold_run"] != "True" and r["decode_tps"]]
    for i in items:
        rows = [r for r in warm if r["model_id"] == i.model]
        last = max((r["campaign"] for r in rows), default=None)
        if last:
            known.append((i.size or 0, i.name, i, statistics.median(float(r["decode_tps"]) for r in rows if r["campaign"] == last)))
    if not known:
        return False, (f"the storage was full on {day} and no Neural Engine row here has a number to compare: a person has to "
                       "run a known bundle")
    _, name, item, before = min(known, key=lambda k: k[:2])
    rate, failed = iphone_store.short_chat_rate(dev, item)
    said = f"{name} {rate:.1f} tokens/s, {before:.1f} before" if rate else f"{name}: {failed}"
    if rate and abs(rate / before - 1) <= NEURAL_BAND:
        return True, f"{NEURAL_OK} the full storage of {day} ({said})"
    return False, (f"the Neural Engine does not give its number since the full storage of {day} ({said}): a person has to "
                   "install the app again")


MODEL_FILES = "MODEL_FILES.json"


def bundle_hash_file():
    return os.path.join(LOG_DIR, "bundle-hashes.json")


def iphone_model_files(dev, rel_path, cells_file, env):
    """MODEL_FILES.json of an iPhone run: which file each row of it had on the phone (iphone_store.model_files), read after
    the run while the phone is still held. It reads no weights: a bundle's hashes are those the evening check took."""
    items = iphone_items(dev, cells_file)
    bundles = expand(local_path("coreai_bundles"))
    try:
        with light_step("iPhone model files", env=env, logger=log):
            store = iphone_store.Store(iphone_store.read_files(dev))
            hashes = {i.bundle: iphone_store.bundle_hashes(os.path.join(bundles, i.bundle), bundle_hash_file(), read=False)
                      for i in items if i.bundle} if bundles else {}
    except (iphone_store.Unread, OSError) as e:
        log(f"WARN which model files ran is not known: {e}")
        return
    files = iphone_store.model_files(store, items, hashes)
    with open(os.path.join(ROOT, rel_path, MODEL_FILES), "w", encoding="utf-8") as fh:
        json.dump(files, fh, indent=1, sort_keys=True)
        fh.write("\n")
    unknown = [name for name, entry in files.items() if any(f["sha256"] is None for f in entry["files"])]
    log(f"model files: {len(files)} of {len(items)} models in {MODEL_FILES}"
        + (f"; no sha256 for {', '.join(unknown)}" if unknown else ""))


def iphone_catalog(dev, cells_file, names):
    """The extra catalog a run of `cells_file` goes by when one of `names` (iphone_store.Item names) is only in it, else
    None: the app knows such a model only once the file is in its Documents (iphone_store.send_catalog)."""
    path = iphone_store.catalog_file(device_env(dev, plan_entry(dev, cells_file)).get("BENCH_EXTRA_CATALOG"))
    try:
        return path if iphone_store.catalog_names(path) & set(names) else None
    except (OSError, ValueError, KeyError, TypeError) as e:
        log(f"WARN model list: {path} cannot be read ({type(e).__name__}: {e})")
        return None


def iphone_tell(key, dev, plan, env):
    """Before the anchor phase of an iPhone sitting (§17), with the phone held: the app gets the list of the models that its
    build does not name, when a run of `plan` has one. FloorShort when it does not take it: the run is passed over and stays
    to make. The runner sends the list of its own run once more (bench_matrix_iphone.sh)."""
    for f in plan:
        path = iphone_catalog(dev, f, [i.name for i in iphone_items(dev, f)])
        if path is None:
            continue
        with light_step("iPhone model list", env=env, logger=log):
            failed = iphone_store.send_catalog(dev, path)
        if failed:
            raise FloorShort(f"{iphone_store.UNTOLD} ({failed}): not started, the next firing tries again; by hand: ./bench "
                             f"dashboard-job auto --only {key} --evening-send" + (
                                 f" --part {tag}" if (tag := (plan_entry(dev, f) or {}).get("tag")) else ""))
        log(f"model list: {path.name} is with the app")
        return


def iphone_untold(rel_path):
    """{row name: why} of the rows the runner itself left out of a run, as its SKIPPED.txt has them: the app did not get
    the list that names their models."""
    return {" ".join(line.split()[2:4]): iphone_store.UNTOLD for line in read_lines(os.path.join(ROOT, rel_path, "SKIPPED.txt"))
            if line.startswith("CELL_SKIP ios ") and line.endswith(f"reason={iphone_store.UNTOLD}")}


def iphone_caches(dev, shelf, caches):
    """The builds still waiting for a comparison and the old caches that can go."""
    beside, waiting = dev.get("beside"), []
    if beside:
        import iphone_beside
        waiting = iphone_beside.due(Path(ROOT), shelf, Path(ROOT) / beside["cells"], beside["sittings"])
    numbers, old = {n for n, _, _ in waiting}, []
    for number, drop in caches:
        if not number:
            log(f"storage: keeping {drop.path}: app number unknown")
        elif number not in numbers:
            old.append(drop)
    return waiting, old


def iphone_drops(key, dev, week, active, caches, known, keep, shelf):
    """Old caches first, then the evening's order. Even a retake that must wait another night keeps its files."""
    left, done = week
    runs = [iphone_items(dev, p["cells"]) for p in [*done, *reversed(left)]]
    try:
        again = regression_watch.pending_retakes(LOG_DIR, key, write=False, root=ROOT, due=datetime.datetime.max)
        wanted = {tuple(e["row"].split()[1:3]) for e in again}
        waiting, old = iphone_caches(dev, shelf, caches)
        wanted.update((r.runtime, r.model) for _, _, rows in waiting for r in rows)
    except Exception as e:
        log(f"storage: keeping the app's files: waiting rows unknown ({one_line(e)})")
        return []
    protected = [i for run in [known, *runs] for i in run if (i.runtime, i.model) in wanted]
    if wanted - {(i.runtime, i.model) for i in protected}:
        log("storage: keeping the app's files: a waiting model is unknown")
        return []
    return old + iphone_store.removable(active, [*keep, *protected], known, runs)


def phone_seconds(limit, until):
    return min(limit, (until - datetime.datetime.now()).total_seconds()) if until else limit


class IPhoneLeftovers:
    """Try each download once across all turns and report the totals together."""

    def __init__(self):
        self.tried, self.size, self.failed, self.streak, self.stop = set(), 0, 0, 0, ""

    def clear(self, dev, store, until):
        """Whether we tried a deletion and need a fresh reading."""
        before = len(self.tried)
        checked = False
        for drop in iphone_store.leftovers(store):
            if self.stop:
                break
            if drop.path in self.tried:
                continue
            timeout = phone_seconds(iphone_store.REMOVE_S, until)
            if timeout < 1:
                self.stop = ", time limit reached"
                break
            if not checked:
                # A lost console can leave the app downloading after its host process has ended.
                rc, processes = iphone_store.call(["xcrun", "devicectl", "device", "info", "processes",
                                                   "--device", dev["udid"]], timeout=min(timeout, iphone_store.CALL_S))
                if rc or "BenchmarkApp" in processes or not re.search(r"(?m)^\s*\d+\s+/", processes):
                    log("storage: keeping downloads until the phone confirms the app has stopped")
                    return False
                checked = True
                timeout = phone_seconds(iphone_store.REMOVE_S, until)
                if timeout < 1:
                    self.stop = ", time limit reached"
                    break
            self.tried.add(drop.path)
            try:
                failed = iphone_store.remove(dev, drop, timeout)
            except OSError:
                failed = True
            if failed:
                self.failed += 1
                self.streak += 1
                if self.streak == 3:
                    self.stop = ", stopped after 3 in a row"
            else:
                self.streak = 0
                self.size += drop.size
        return len(self.tried) > before

    def words(self):
        return (f"download leftovers: {len(self.tried) - self.failed} deleted ({self.size / 1e9:.1f} GB), "
                f"{self.failed} failed{self.stop}")


def iphone_drop(dev, drop, until):
    """Whether the entry went, or None if there was no time to try."""
    timeout = phone_seconds(iphone_store.REMOVE_S, until)
    if timeout < 1:
        log("storage: no time for another deletion")
        return None
    failed = iphone_store.remove(dev, drop, timeout)
    log(f"drop: {drop.path} ({drop.size / 1e9:.1f} GB): {failed or 'deleted'}")
    return not failed


def iphone_room(key, dev, env, desk, store, drops, need, until):
    """Try each entry once under the hold. Only a new reading tells how much room the phone gave back."""
    before, previous, deleted = store.free, iphone_store.RUN, False
    desk.room = ""
    try:
        iphone_store.RUN = phone_tool(desk.hold, until)
        leftovers = IPhoneLeftovers()
        cleared = leftovers.clear(dev, store, until)
        if cleared:
            log(leftovers.words())
            deleted = bool(leftovers.size)
        while True:
            batch = [] if cleared else iphone_store.room_for(store, need, drops) or drops
            cleared = False
            drops = drops[len(batch):]
            for drop in batch:
                gone = iphone_drop(dev, drop, until)
                if gone is None:
                    drops = []
                    break
                deleted |= gone
            fresh = iphone_storage(key, dev, env)
            if fresh is None or fresh.free is None:
                return store
            store = fresh
            desk.room = f"; freed {(store.free - before) / 1e9:.1f} GB" if deleted and store.free > before else ""
            if not drops or store.free >= need:
                return store
    finally:
        iphone_store.RUN = previous


def iphone_largest(store, known):
    largest = iphone_store.largest_others(store, known)
    return "the app's largest other folders: " + (", ".join(f"{f} {s / 1e9:.1f} GB" for f, s in largest) or "none")


def iphone_start(key, dev, plan, anchors, env, retake=False, spare=None, others=False, week=None, desk=None):
    """Before the anchor phase of an iPhone sitting (§17), with the phone held -> {row name: why} of the rows that stay out:
    their model is not on the phone and nothing brings it during a run (a Core AI bundle, a side-loaded file), or it is
    still to download and does not fit, on the phone or, with `spare` ((the seconds left until the phone goes back beyond
    the anchor phase and the first run of `plan`, that run's own seconds)), in the time. The runner gets them as BENCH_ROWS_OUT.

    FloorShort, and the run is passed over, when what does not fit leaves it no row but the anchors, when the evening before
    made this morning ready for another run (iphone_notes), and for a retake, which is done or not done as a whole; for want
    of time also while `others` of the week are left to make: the evening check brings the models, and the run is made whole.
    NotReady when the storage is full whatever runs. A phone that does not tell its files keeps nothing out."""
    until = datetime.datetime.now() + datetime.timedelta(seconds=spare[0]) if spare else None
    lists = [iphone_items(dev, f) for f in dict.fromkeys([anchors, *plan])]
    first = {i.name for i in lists[0]}
    items = {i.name: i for run in lists for i in run}
    store = iphone_storage(key, dev, env) if items else None
    if store is None:
        day = full_since(key)
        out = {i.name: NEURAL_WAITS.format(day) for i in items.values() if i.neural} if day else {}
        if out:
            env["BENCH_ROWS_OUT"] = "\n".join(f"{name} {why}" for name, why in out.items())
        return out
    import iphone_app
    shelf = iphone_app.Shelf(key, ROOT)
    weekly = shelf.weekly() or {}

    def needs(store):
        active, other = iphone_store.for_app(store, weekly)
        missing = iphone_store.lacks(store, items.values())
        coming = [i for i in items.values() if i.repo or i not in missing]
        return active, other, missing, *iphone_store.to_come(active, coming)

    active, other_caches, missing, files, caches = needs(store)
    if store.free is not None and store.free < files + caches + iphone_store.START_MARGIN:
        known = iphone_known()
        if retake and week and week[0]:
            lists.append(iphone_items(dev, week[0][0]["cells"]))  # the weekly part follows the retake
        if week and plan and desk and desk.hold and all(lists) and shelf.open() is None:
            keep = [i for run in lists for i in run]
            ready = iphone_notes(key).get("morning") or {}
            if ready.get("day") == f"{datetime.datetime.now():%F}" and os.path.isfile(os.path.join(ROOT, ready.get("cells") or "?")):
                keep += iphone_items(dev, ready["cells"])       # what the evening brought for this morning: it runs if this one still does not fit
            drops = iphone_drops(key, dev, week, active, other_caches, known, keep, shelf)
            store = iphone_room(key, dev, env, desk, store, drops, files + caches + iphone_store.MARGIN, until)
            active, other_caches, missing, files, caches = needs(store)
            if spare:
                spare = ((until - datetime.datetime.now()).total_seconds(), spare[1])
        if store.free < iphone_store.START_MARGIN:
            raise NotReady(f"the phone's storage is full: {store.free / 1e9:.1f} GB free: a person has to make room; "
                           + iphone_largest(store, known))
        # Even a list with every model present can fill the phone rebuilding LiteRT caches.
        resident = [i for i in items.values() if i.cached and i not in missing]
        required = iphone_store.to_come(active, resident)[1]
        if store.free < required + iphone_store.START_MARGIN:
            raise FloorShort(f"the phone has {store.free / 1e9:.1f} GB free and needs {required / 1e9:.1f} GB for LiteRT caches")
    tight, short = [], ""
    if files:
        log(f"storage: {files / 1e9:.1f} GB to download during the run: "
            f"{', '.join(i.name for i in missing if i.repo)}")
        if store.free is not None and store.free < files + caches + iphone_store.START_MARGIN:
            short = (f"the phone's storage is short: {store.free / 1e9:.1f} GB free, {files / 1e9:.1f} GB of models "
                     f"still to download and {caches / 1e9:.1f} GB for the engines' caches: a person has to make room")
            ready = iphone_notes(key).get("morning") or {}
            other = ready.get("day") == f"{datetime.datetime.now():%F}" and ready.get("cells") not in plan
            tight = iphone_store.no_room(active, list(items.values()), first, iphone_store.START_MARGIN)
            if retake or other or any(i.name in first for i in tight):
                raise FloorShort(short)
    late = []
    if files and spare is not None:
        cells = [f"{c['runtime']} {c['model_id']}" for c in load_cells(os.path.join(ROOT, plan[0]))
                 if c["platform"] == PLATFORM_TOKEN["iphone"] and not c["exclude"]]
        late = iphone_store.no_time(store, [i for i in items.values() if i not in tight], first, spare[0],
                                    {name: cells.count(name) * spare[1] / len(cells) for name in cells})
        if late:
            slow = (f"{files / 1e9:.1f} GB of models still to download do not all come before the phone goes back: the evening "
                    "check brings them")
            ready = iphone_notes(key).get("morning") or {}
            other = ready.get("day") == f"{datetime.datetime.now():%F}" and ready.get("cells") not in plan
            if retake or other or others or any(i.name in first for i in late):
                raise FloorShort(slow)
            short = short or slow
    out = {i.name: (f"the model bundle {i.bundle} is not whole on the phone: its copy broke off" if i.bundle in store.cut else
                    f"the model bundle {i.bundle} is not on the phone" if i.bundle else
                    f"{i.file or i.model} is not on the phone and not on the Hub") for i in missing if not i.repo}
    neural = [i.name for i in items.values() if i.neural and i.name not in out]
    day = full_since(key) if neural else ""
    if day:
        out.update({name: NEURAL_WAITS.format(day) for name in neural})
    out.update({i.name: f"its model does not fit on the phone, {store.free / 1e9:.1f} GB free: a person has to make room"
                for i in tight})
    out.update({i.name: "its model is still to download and does not come before the phone goes back: the evening check brings it"
                for i in late})
    if (tight or late) and not set(items) - first - set(out):
        raise FloorShort(short)
    if out:
        env["BENCH_ROWS_OUT"] = "\n".join(f"{name} {why}" for name, why in out.items())
    return out


# The USB HDD the disk cleanup of 2026-10-28 moved hub-cache blobs to (2026-11-10). The Mac
# rows read their models from ~/.cache/huggingface/hub (HFDownloader: HubClient's cache on a non-sandboxed
# Mac), and ten of the weekly set's repos resolve there (the MLX Gemma 4 E2B / E4B pairs and Qwen3 4B, the
# five unsloth GGUFs: 33.4 GiB). The Mac headlines warm runs, which read no disk: the 2026-11-08 sittings
# ran those files from the HDD at their earlier warm speed. The loads do read it, and the HDD is seek-bound
# (about 20 streams shared 54-76 MB/s on 2026-11-10 01:3x, a few MB/s each), so a part's loads at such a
# time stretch the sitting toward its timeout. A Mac sitting whose cells read model files there waits
# while HDD_STREAMS_BUSY or more data files are open on it (the window's line: hdd_streams.sh -q), and
# does not start while the HDD is gone.
HDD_MOUNT = "/Volumes/HD-SGDA"
LOCAL_PATHS = os.path.join(ROOT, "ops", "local-paths.json")


def local_path(key, path=None):
    """A tool of this machine kept outside the repo, from LOCAL_PATHS (untracked: {key: path}), or ""."""
    try:
        with open(path or LOCAL_PATHS, encoding="utf-8") as fh:
            value = json.load(fh).get(key, "")
    except (OSError, ValueError, AttributeError):
        return ""
    return os.path.expanduser(value) if isinstance(value, str) else ""


# the stream counter: BENCH_HDD_STREAMS, else LOCAL_PATHS' "hdd_streams"; neither = the count is unread and
# the gate holds no sitting to it (hdd_gate says so)
HDD_STREAMS = os.path.expanduser(os.environ.get("BENCH_HDD_STREAMS", "")) or local_path("hdd_streams")
HDD_STREAMS_BUSY = 3
HUB_CACHE = os.path.expanduser("~/.cache/huggingface/hub")


def mac_catalog(dev, cells_file):
    """The Mac runner's catalog for a cells file (scripts/prefetch_models.py catalogs): which files of its repo a model
    id means. {} when it cannot be read: every file of the repo counts then."""
    import prefetch_models
    try:
        return prefetch_models.catalogs(device_env(dev, plan_entry(dev, cells_file)).get("BENCH_EXTRA_CATALOG"))
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
        log(f"the model catalog for {os.path.basename(cells_file)} could not be read ({type(e).__name__}: {e})")
        return {}


def cells_files_wanted(cells_files, dev=None):
    """{Hub repo (org/name): the file patterns the rows of the cells files need from it, None = every file}."""
    wanted = {}
    for f in cells_files:
        mac = None
        catalog = storage_catalog(dev, f)
        try:
            with open(f if os.path.isabs(f) else os.path.join(ROOT, f), encoding="utf-8") as fh:
                lines = fh.read().splitlines()
        except OSError:
            continue
        for line in lines:
            cols = line.split("#", 1)[0].split()
            if len(cols) < 3:
                continue
            platform, runtime, model = cols[:3]
            opts = dict(c.split("=", 1) for c in cols[4:] if "=" in c)
            if platform == "mac" and mac is None:
                mac = mac_catalog(dev, f) if dev else {}
            known = catalog.get((runtime, model)) or (mac or {}).get((runtime, model)) or {}
            file = measured_files.hub_name(opts.get("file"), opts.get("revision"))
            patterns = [file, file + "/*"] if file else known.get("hfFilePatterns")
            helper = opts.get("drafter-file")
            if helper and runtime == "mlx-swift":
                wanted[helper] = None    # a repository of its own
            elif platform == "mac" and runtime == "llama.cpp" and helper and "/" in helper:
                import drafters
                repo, name = drafters.gguf_address(model, helper)
                if wanted.get(repo, []) is not None:
                    wanted[repo] = sorted({*wanted.get(repo, []), name})
            elif patterns and helper:
                patterns = [*patterns, helper]
            if runtime != "mlx-swift":  # MLX uses the model id itself for Hub requests
                model = known.get("hfRepoId", model)
            if "/" in model:
                repo = "/".join(model.split("/")[:2])
                before = wanted.get(repo, [])
                wanted[repo] = None if patterns is None or before is None else sorted({*before, *patterns})
    return wanted


def cells_repos(cells_files, dev=None):
    """The Hub repos (org/name) the model column of the cells files names."""
    return set(cells_files_wanted(cells_files, dev))


def hub_files_on(wanted, mount=None, hub=None):
    """({repo: bytes}, [paths]) for the model files of cells_files_wanted (the copy measured_files.find names, whatever
    snapshot of the Hub cache holds it) that resolve under `mount`: the bytes of those there, and, when the volume is
    gone, the paths that resolve to it. A dangling link on a present volume is the runtime's to fetch again, not
    counted."""
    mount = mount or HDD_MOUNT
    present = os.path.isdir(mount)
    mount = os.path.realpath(mount).rstrip("/")   # the links' targets come back resolved (/var -> /private/var)
    hub = hub or HUB_CACHE
    on, gone = {}, []
    for repo, patterns in sorted(wanted.items()):
        for name in measured_files.matching(repo, patterns, hub):
            found = measured_files.find(repo, name, hub=hub)
            links = [found.link] if found.link and found.state != measured_files.OTHER else []
            if found.want is None and measured_files.main_snapshot(repo, hub) is None:
                links = measured_files.entries(repo, name, hub)   # downloaded by commit: which one, only the row says
            for link in links:
                real = os.path.realpath(link)
                if not real.startswith(mount + "/"):
                    continue
                if not present:
                    gone.append(link)
                    continue
                try:
                    on[repo] = on.get(repo, 0) + os.path.getsize(real)
                except OSError:
                    pass
    return on, gone


def hdd_gate(cells_files, dev=None):
    """Busy while the HDD that holds the sitting's model files carries HDD_STREAMS_BUSY or more
    data streams; NotReady when they resolve to it and it is gone; a sitting with none there passes."""
    on, gone = hub_files_on(cells_files_wanted(cells_files, dev))
    if gone:
        raise NotReady(f"{len(gone)} model file(s) of this sitting resolve to {HDD_MOUNT}, which is not "
                       f"mounted (first: {gone[0]})")
    if not on:
        return
    gib = sum(on.values()) / 2**30
    if not HDD_STREAMS or not os.path.isfile(HDD_STREAMS):
        log(f"model files on the USB HDD: {len(on)} repos, {gib:.1f} GiB; no stream counter here "
            f"(BENCH_HDD_STREAMS, or 'hdd_streams' in ops/local-paths.json), not held to it")
        return
    rc, out = sh(["bash", HDD_STREAMS, "-q"], timeout=120)
    try:
        n = int(out.strip().splitlines()[-1])
    except (ValueError, IndexError):
        log(f"model files on the USB HDD: {len(on)} repos, {gib:.1f} GiB; its stream count unread "
            f"(hdd_streams.sh rc {rc}), not held to it")
        return
    if n >= HDD_STREAMS_BUSY:
        raise Busy(f"the USB HDD that holds {len(on)} of this sitting's model repos ({gib:.1f} GiB) has {n} "
                   f"data files open (a job reading GBs there waits at {HDD_STREAMS_BUSY} or more)")
    log(f"model files on the USB HDD: {len(on)} repos, {gib:.1f} GiB; {n} data files open there "
        f"(below {HDD_STREAMS_BUSY})")


def mac_program_now(dry):
    """The program of this Mac holds the benchmark's code as this checkout has it, or nothing is measured: an older one times an engine in the
    older way, and its numbers would stand beside numbers of the newer way. scripts/mac_build.py renew brings it up to it: from another
    checkout of this computer ("checkouts" in LOCAL_PATHS), else by a build."""
    try:
        with open(LOCAL_PATHS, encoding="utf-8") as fh:
            others = json.load(fh).get("checkouts")
    except (OSError, ValueError, AttributeError):
        others = None
    others = [os.path.expanduser(p) for p in others if isinstance(p, str)] if isinstance(others, list) else []
    rc, out = sh([sys.executable, os.path.join(ROOT, "scripts", "mac_build.py"), "renew", *(["--dry-run"] if dry else []),
                  *(word for path in others for word in ("--from", path))], timeout=5400)
    said = out.strip().splitlines()
    if rc != 0:
        raise NotReady(f"the Mac's program is not of this checkout's code: {said[-1] if said else f'exit {rc}'}")
    for line in said:
        log(f"the Mac's program: {line}" + (" [dry-run]" if dry else ""))


def preflight_mac(dev, dry, cells_files=()):
    if not dry:
        mac_guard()   # a dry run measures nothing: the timing queue checks its entry with one, before the window
                      # that pauses the other jobs is open
    hdd_gate(cells_files, dev)
    rc, out = sh([os.path.join(ROOT, "bench"), "doctor", "--platform", "mac"], timeout=120)
    if rc != 0:
        raise NotReady("bench doctor --platform mac FAILED:\n" + out)
    mac_program_now(dry)
    return {}


# each takes (device entry, dry run, the cells files phase B may run); the Android preflight
# reads the files for their side builds, the Mac's for model files on the USB HDD (hdd_gate)
PREFLIGHT = {"android": preflight_android, "iphone": preflight_iphone, "mac": preflight_mac}


# a part's tag names its campaigns (<date>-dashboard-v1-<key>-<tag>-<plat>): these would read as an anchor
# probe, a retake, a repeat, a stopped sitting's quarantine or a lab unit's dir to the job and the session checker
PART_TAG_RE = re.compile(r"^[a-z][a-z0-9]{0,7}$")
PART_TAG_RESERVED = ("anchor", "retake", "repeat", "stopped", "ddp")


def device_parts(dev):
    """The device's weekly set in parts, one part per sitting, in the week's order (schedule.json
    "parts": [{"tag", "cells", "expected_hours"}]), or [] for the whole set at once. The device's
    "monthly" lists come after all of them, so none is chosen while a weekly part is pending (parts_pending)."""
    return list(dev.get("parts") or []) + [dict(p, every="month") for p in dev.get("parts") and dev.get("monthly") or []]


def plan_entry(dev, cells_file):
    """The scheduled entry owning this file, including a part's individual rungs."""
    entry = dashboard_plan.scheduled_entry(dev, cells_file, ROOT)
    if entry is not None:
        return entry
    key = cells_key(cells_file)
    # Generated files record the override so a later rerun or retake of them
    # can resolve its rows even though they are not listed in the schedule.
    if os.path.basename(key).startswith(("rerun-", "retake-", "repeat-")):
        try:
            with open(os.path.join(ROOT, cells_file), encoding="utf-8") as fh:
                for line in fh:
                    if line.startswith(EXTRA_CATALOG_HEADER):
                        return {"extra_catalog": json.loads(line[len(EXTRA_CATALOG_HEADER):])}
        except OSError:
            pass
    return None


EXTRA_CATALOG_HEADER = "# extra_catalog: "


def entry_catalog(dev, cells_file):
    return (plan_entry(dev, cells_file) or {}).get("extra_catalog")


def catalog_suffix(catalog):
    """A stable file/campaign suffix for a group of rows sharing one entry catalog."""
    return "-catalog-" + hashlib.sha256(catalog.encode()).hexdigest()[:12] if catalog else ""


def check_extra_catalogs(schedule):
    for key, dev in (schedule.get("devices") or {}).items():
        for field in ("parts", "split", "extra_cells"):
            for entry in dev.get(field) or []:
                if "extra_catalog" in entry:
                    value = entry["extra_catalog"]
                    if not isinstance(value, str) or not value.strip():
                        raise ValueError(f"devices.{key}.{field}: extra_catalog must be a nonempty file path")


def check_parts(schedule):
    """ValueError when a device's "parts" cannot run: each part needs a tag (PART_TAG_RE, not one of
    PART_TAG_RESERVED, unique: it names the campaigns) and a cells file, and a part is the sitting's
    one payload file, so no storage halves (split) or extra files (extra_cells) beside parts."""
    for key, dev in (schedule.get("devices") or {}).items():
        parts = device_parts(dev)
        if "release_sitting" in dev:
            switch = dev["release_sitting"]
            numbers = switch.get("numbers", [1, 1]) if isinstance(switch, dict) else None
            if (dev.get("platform") != "mac" or not parts or not isinstance(switch, dict)
                    or not isinstance(numbers, list) or len(numbers) != 2 or any(type(n) is not int or n < 1 for n in numbers)
                    or type(switch.get("hours")) not in (int, float) or not 0 < switch["hours"] <= 12
                    or type(switch.get("a_week")) is not int or not 1 <= switch["a_week"] <= 7
                    or any(p.get("tag") == "release" for p in parts)):
                raise ValueError(f"devices.{key}.release_sitting needs Mac parts, the tag release free, hours in (0, 12], a_week in 1..7 and, "
                                 "with numbers, two of them from 1")
        if not parts:
            continue
        tags = [p.get("tag") if isinstance(p, dict) else None for p in parts]
        bad = [t for t, p in zip(tags, parts) if not isinstance(p, dict) or not p.get("cells")
               or not PART_TAG_RE.match(t or "") or t in PART_TAG_RESERVED]
        if bad or len(set(tags)) != len(tags):
            raise ValueError(f"devices.{key}.parts: every part needs a cells file and a unique tag of "
                             f"{PART_TAG_RE.pattern}, not {'/'.join(PART_TAG_RESERVED)} (got {tags})")
        if dev.get("split") or dev.get("extra_cells"):
            raise ValueError(f"devices.{key}: parts with split or extra_cells (a part is the sitting's one "
                             "payload file)")


# the fields of a device whose entries each name a list (a cells file)
LIST_FIELDS = ("parts", "split", "extra_cells", "monthly")
NO_LIST = "NO LIST"     # the ledger's verdict for lists a firing could not measure: they are not in the checkout


def without_gone(schedule):
    """(the schedule without the lists this checkout does not hold, {device: [those lists]}).

    A device's other lists run as on any night; say_gone() writes the ledger line of the missing ones. A device whose
    week itself is gone (all its parts, or all its storage halves) gets "no_list" and is not ready: without them the job
    would take the whole set for its one sitting. ValueError when the anchors are gone: no attached
    device starts without them, and the one program serves the cloud units too."""
    def held(path):
        return os.path.isfile(os.path.join(ROOT, path))
    if schedule.get("anchors") and not held(schedule["anchors"]):
        raise ValueError(f"{schedule['anchors']} is not in this checkout, and no sitting of an attached device starts without it")
    devices, gone = dict(schedule.get("devices") or {}), {}
    for key, dev in devices.items():
        lost = {f: [e for e in dev.get(f) or [] if e.get("cells") and not held(e["cells"])] for f in LIST_FIELDS}
        if not any(lost.values()):
            continue
        gone[key] = [e["cells"] for f in LIST_FIELDS for e in lost[f]]
        devices[key] = dict(dev, **{f: [e for e in dev[f] if e not in lost[f]] for f in LIST_FIELDS if lost[f]})
        if any(lost[f] and not devices[key][f] for f in ("parts", "split")):
            devices[key]["no_list"] = "none of its weekly lists is in this checkout"
    return dict(schedule, devices=devices), gone


def gone_words(lists):
    return "not in this checkout, so not measured: " + ", ".join(lists)


def say_gone(schedule, gone, args):
    """One ledger line for each device this firing is for whose schedule names lists that are not in this checkout
    (without_gone), before its sittings: a list that is missing makes no sitting that could say so."""
    if args.device != "auto":
        keys = [args.device]
    elif args.only is not None:
        keys = [args.only]
    else:
        own = own_firings(schedule) if gone else {}
        keys = [k for k, d in schedule["devices"].items() if d.get("auto") is not False and not own.get(k, {}).get("loaded")]
    for key in [k for k in keys if k in gone]:
        log(f"{NO_LIST} {key}: {gone_words(gone[key])}")
        if not args.dry_run:
            now = time.strftime("%F %T")
            ledger({"started": now, "ended": now, "device": key, "campaign": "", "verdict": NO_LIST,
                    "reason": gone_words(gone[key]), "exit": EXIT_CONFIG, "minutes": 0.0, "attempt": 1})


RELEASE_BY_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


def check_release_by(schedule):
    """ValueError when a device's release_by is not "HH:MM" (local, 24 h)."""
    for key, dev in (schedule.get("devices") or {}).items():
        v = dev.get("release_by")
        if v is not None and not RELEASE_BY_RE.match(str(v)):
            raise ValueError(f"devices.{key}.release_by: \"HH:MM\" local time, not {v!r}")


# ---------------------------------------------------------------- firings (schedule.json "slots")

# the launchd label of the shared firing (ops/dashboard-v1/com.edge-llm-bench.dashboard-v1.plist.template); a phone's
# own firing is this label plus "." and its key (scripts/dashboard_plists.py renders one plist per firing)
FIRING_LABEL = "com.edge-llm-bench.dashboard-v1"
# the devices a slot's "only" may name: the phones. The Mac's week goes through this machine's timing queue (one
# sitting at a time, queue_sittings), which only the shared firing asks; a lab unit runs after the shared firing.
FIRING_PLATFORMS = ("android", "iphone")
# a machine of its own that this host reaches over the network, by its platform: the module whose
# firing(schedule, key, dev, args) -> exit code runs its week. Such a machine is measured by its own firing on the
# weekdays its slots name ("only" and "weekday"), never by the shared firing.
HOST_RUNNERS = {"windows": "windows_week", "linux": "linux_week"}
WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")   # as datetime counts them, Monday first


def host_runner(platform):
    """The module that runs the week of a machine of this platform (HOST_RUNNERS); it uses this very module, whose name is
    __main__ when the job runs as a script."""
    sys.modules.setdefault("dashboard_job", sys.modules[__name__])
    return importlib.import_module(HOST_RUNNERS[platform])


LEFTOVER_WAIT_S = 60          # the shared firing waits so long for the machines' modules, all together
LEFTOVER_END_S = 3 * 3600     # and one that never ends is over then: longer than a week's summary and post may take
LEFTOVER_LOADED = "its code is read; it closes what is left"   # the module's process says so before it begins


def load_late_imports():
    """Import what the loaded modules of this checkout import inside their functions only."""
    here, seen = ROOT + os.sep, set()
    while late := {n: m.__file__ for n, m in list(sys.modules.items())
                   if n not in seen and str(getattr(m, "__file__", None) or "").startswith(here)}:
        seen |= late.keys()
        for path in late.values():
            for node in ast.walk(ast.parse(Path(path).read_text(encoding="utf-8"))):
                names = ([a.name for a in node.names] if isinstance(node, ast.Import) else
                         [node.module, *(f"{node.module}.{a.name}" for a in node.names)]
                         if isinstance(node, ast.ImportFrom) and node.module and not node.level else [])
                for name in names:
                    try:
                        spec = None if name in sys.modules else importlib.util.find_spec(name)
                        if spec and str(spec.origin or "").startswith(here):
                            importlib.import_module(name)
                    except ImportError:     # a name in a module, or a module of another machine's
                        pass


def leftover(platform, schedule, args):
    """The process leftovers() starts: this platform's module closes what its last firing left. It may outlive its firing, and
    it is no sitting (its argument --leftover says so): a post may move the checkout meanwhile. So all code is read before
    the module begins, the program that waits for this host from a copy, and what it commits goes through dashboard_post.py."""
    signal.alarm(LEFTOVER_END_S)
    module = host_runner(platform)
    load_late_imports()
    with tempfile.TemporaryDirectory(prefix="leftover-") as own:
        phone_host_gate.HELPER = shutil.copy2(phone_host_gate.__file__, own)
        print(LEFTOVER_LOADED, flush=True)
        module.leftover(schedule, args)


def leftovers(schedule, argv, *, wait=LEFTOVER_WAIT_S, command=(PY, os.path.abspath(__file__))):
    """The shared nightly firing lets each machine of its own close what a firing of it left. Its module works in a process
    of its own (this command line with --leftover PLATFORM): one that lacks the function, throws or is at it longer than
    `wait` seconds costs one ledger line and nothing of this firing. A slow one is not ended, for it may be in the middle
    of a commit: it goes on by itself, also when this firing is over. One that is still reading its code has begun nothing
    and is ended. BENCH_JOB_ENDED names the file in which this firing itself tells ./bench how it ended: not theirs."""
    env = {name: value for name, value in os.environ.items() if name != "BENCH_JOB_ENDED"}
    keys, running, began = {}, {}, time.monotonic()
    for key, dev in (schedule.get("devices") or {}).items():
        if dev.get("platform") in HOST_RUNNERS:
            keys.setdefault(dev["platform"], []).append(key)

    def line(platform, code, words):
        log(f"{', '.join(keys[platform])}: {words}")
        ledger({"started": started, "ended": time.strftime("%F %T"), "device": ", ".join(keys[platform]), "campaign": "",
                "verdict": VERDICT_NAME[code], "reason": f"what its last firing left: {words}", "exit": code,
                "minutes": round((time.monotonic() - began) / 60, 1), "attempt": 1})
    started = time.strftime("%F %T")
    for platform in sorted(keys):
        said = os.path.join(LOG_DIR, f"{started[:10]}-leftover-{platform}.log")
        try:
            os.makedirs(LOG_DIR, exist_ok=True)
            with open(said, "a") as out:
                running[platform] = said, out.tell(), subprocess.Popen(
                    [*command, *argv, "--leftover", platform], stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                    start_new_session=True, env=env)
        except OSError as e:
            line(platform, EXIT_CONFIG, f"its module did not start: {one_line(e, 200)}")
    for platform, (said, start, child) in running.items():
        try:
            code = child.wait(max(0, wait - (time.monotonic() - began)))
        except subprocess.TimeoutExpired:
            code = None
        with open(said, "rb") as out:
            out.seek(start)
            words = [ln for ln in out.read().decode(errors="replace").splitlines() if ln.strip()] or ["no word"]
        if code is None and LEFTOVER_LOADED in words:
            line(platform, EXIT_TIMEOUT, f"its module is at it longer than {wait} s and goes on by itself (pid {child.pid}); "
                                         "this firing does not wait")
        elif code is None:
            child.kill()
            child.wait()
            line(platform, EXIT_TIMEOUT, f"its code was not read within {wait} s: it is ended and had begun nothing; the next "
                                         "shared firing tries again")
        elif code:
            words = words[-1]
            line(platform, EXIT_CONFIG, f"its module ended with exit {code}: {one_line(words, 200)}")


def firing_label(only=None):
    return FIRING_LABEL + (f".{only}" if only else "")


def check_slots(schedule):
    """ValueError unless every slot is {"at": "HH:MM", "device": "auto"} or, a phone's own firing, the same with
    "only": <key> of a phone (platform android or iphone, not `auto`: false), or, a machine of its own (HOST_RUNNERS),
    the same with "only": <its key> and "weekday": one of WEEKDAYS; no slot twice; and with an own firing, a shared
    slot too (the Mac's week, the lab units and a phone whose own firing is not loaded go there)."""
    devices = schedule.get("devices") or {}
    slots = schedule.get("slots")
    if slots is None:
        slots = []
    if not isinstance(slots, list) or not isinstance(devices, dict):
        raise ValueError(f"slots: a list of {{\"at\": \"HH:MM\", \"device\": \"auto\"}} (got {type(slots).__name__}), "
                         f"devices: an object (got {type(devices).__name__})")
    seen = set()
    for i, slot in enumerate(slots):
        if not isinstance(slot, dict) or slot.get("device") != "auto":
            raise ValueError(f"slots[{i}]: {{\"at\": \"HH:MM\", \"device\": \"auto\"}}, with \"only\": <phone key> "
                             f"for a phone's own firing (got {slot!r})")
        at, only = slot.get("at"), slot.get("only")
        if not isinstance(at, str) or not RELEASE_BY_RE.match(at):
            raise ValueError(f"slots[{i}].at: \"HH:MM\" local time, not {at!r}")
        if only is not None:
            dev = devices.get(only) if isinstance(only, str) else None
            if dev is None:
                raise ValueError(f"slots[{i}].only: {only!r} is no device key of the schedule")
            if dev.get("platform") not in FIRING_PLATFORMS + tuple(HOST_RUNNERS):
                raise ValueError(f"slots[{i}].only: {only} is not a phone (platform {dev.get('platform')}): the Mac's "
                                 "week goes through the timing queue the shared firing asks, a lab unit runs after it")
            if dev.get("auto") is False:
                raise ValueError(f"slots[{i}].only: {only} says auto: false (by hand only)")
        day, weekly = slot.get("weekday"), bool(only) and devices[only].get("platform") in HOST_RUNNERS
        if weekly and day not in WEEKDAYS:
            raise ValueError(f"slots[{i}].weekday: {only} is measured once a week, on one of {', '.join(WEEKDAYS)} "
                             f"(got {day!r})")
        if day is not None and not weekly:
            raise ValueError(f"slots[{i}].weekday: only a machine of its own ({', '.join(HOST_RUNNERS)}) has a weekday; "
                             "every other firing is nightly")
        if (at, only, day) in seen:
            raise ValueError(f"slots[{i}]: {day + ' ' if day else ''}{at} {'for ' + only if only else 'shared'} twice")
        seen.add((at, only, day))
    if seen and all(only is not None for _, only, _ in seen):
        raise ValueError("slots: own firings and no shared slot: the Mac's week, the lab units and a phone whose own "
                         "firing is not loaded have no firing")
    for key, dev in devices.items():
        if "spare_at" in dev and not (isinstance(dev["spare_at"], str) and RELEASE_BY_RE.match(dev["spare_at"]) and dev.get("platform") == "android"
                                      and dev["spare_at"] not in slot_times(schedule, key)):
            raise ValueError(f"devices.{key}.spare_at: \"HH:MM\" local time beside the slots of an Android phone's own firing, not {dev['spare_at']!r}")
        for hours in dev.get("clear_hours") or []:
            times = [hours.get("from"), hours.get("until")] if isinstance(hours, dict) else []
            if not (times and all(isinstance(t, str) and re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", t) for t in times) and times[0] < times[1]
                    and set(hours) <= {"from", "until", "weekday", "unfinished", "release_morning"}
                    and (hours.get("weekday") in WEEKDAYS) != (hours.get("release_morning") is True)):
                raise ValueError(f"devices.{key}.clear_hours: from and until as HH:MM on one day, with a weekday or with "
                                 f"\"release_morning\": true (got {hours!r})")
        mornings = dev.get("release_mornings")
        models = mornings.get("models", ["one"]) if isinstance(mornings, dict) else None
        if mornings is not None and not (
                isinstance(mornings, dict) and isinstance(mornings.get("on"), bool) and isinstance(mornings.get("wait_minutes", 0), int)
                and isinstance(models, list) and models and all(isinstance(m, str) and m for m in models)
                and ("models" not in mornings or dev.get("platform") == "windows")
                and dev.get("platform") in HOST_RUNNERS and slot_times(schedule, key)):
            raise ValueError(f"devices.{key}.release_mornings: {{\"on\": true or false}}, for a machine of its own "
                             f"({', '.join(HOST_RUNNERS)}) that has a weekday slot; \"models\": a list of names, for windows "
                             f"(got {mornings!r})")


# what schedule.json for_now may say of a phone
FOR_NOW_KEYS = ("week", "set", "first", "rests", "again")


def check_for_now(schedule):
    """ValueError unless schedule.json `for_now`, where there is one, is {"until": "YYYY-MM-DDTHH:MM" (local), "devices":
    {<Android key>: {"set": [tags], "first": [tag or entry, ...], "rests": {tag: why}, "again": {tag: moment}, "week": {"split":
    [entries], "extra_cells": [entries], "timeout_hours": hours}}}} with nothing else but `_` notes. The standing lists are those of `week` where it is there.
    A tag is that of a standing list; an entry is a list of its own, with a cells file that is there, a tag no standing
    list has and its hours. One with `waits_for` is not there yet (for_now_waits), and its `instead_of` lists run."""
    block = schedule.get("for_now")
    if block is None:
        return

    def need(ok, why):
        if not ok:
            raise ValueError(f"for_now: {why}")
    need(isinstance(block, dict) and all(k in ("until", "devices") or k.startswith("_") for k in block),
         f"an object with until and devices alone (got {sorted(block) if isinstance(block, dict) else block!r})")
    try:
        for_now_until(block)
    except (KeyError, TypeError, ValueError):
        raise ValueError(f"for_now: until: \"YYYY-MM-DDTHH:MM\", local time, not {block.get('until')!r}") from None
    need(isinstance(block.get("devices"), dict) and block["devices"], "devices: an object with one phone at least")
    for key, change in block["devices"].items():
        dev = (schedule.get("devices") or {}).get(key)
        need(dev is not None and dev.get("platform") == "android" and not device_parts(dev),
             f"devices.{key}: no Android phone of the schedule with a set in one piece")
        need(isinstance(change, dict) and all(k in FOR_NOW_KEYS or k.startswith("_") for k in change),
             f"devices.{key}: an object of {', '.join(FOR_NOW_KEYS)} (got {change!r:.120})")
        if "week" in change:
            week = change["week"]
            own = [e for k in ("split", "extra_cells") for e in week.get(k) or []] if isinstance(week, dict) else []
            need(own and week.get("split") and set(week) <= {"split", "extra_cells", "timeout_hours"} and all(
                isinstance(e, dict) and os.path.exists(os.path.join(ROOT, str(e.get("cells")))) for e in own)
                 and isinstance(week.get("timeout_hours", 1), (int, float)) and week.get("timeout_hours", 1) > 0,
                 f"devices.{key}.week: split and extra_cells, lists of entries with a cells file that is here, one half at least, "
                 "and timeout_hours; nothing else")
            dev = week_before(dev, change)
        standing, halves = tagged_lists(dev), [run_tag(e["cells"], {}) for e in dev.get("split") or []]
        first, keep, rests = change.get("first", []), change.get("set", halves), change.get("rests", {})
        need(isinstance(first, list) and isinstance(keep, list) and isinstance(rests, dict),
             f"devices.{key}: first and set are lists, rests an object of tags and words")
        need(all(t in halves for t in keep) and (keep or not halves),
             f"devices.{key}.set: one at least of {', '.join(halves)}, and no other (got {keep!r})")
        named = []
        for e in first:
            if isinstance(e, str):
                need(e in standing and e not in keep, f"devices.{key}.first: {e!r} is no standing list outside the set")
                named.append(e)
                continue
            cells, tag = (e.get("cells"), e.get("tag")) if isinstance(e, dict) else (None, None)
            need(isinstance(cells, str) and os.path.exists(os.path.join(ROOT, cells)),
                 f"devices.{key}.first: {cells!r} is no cells file here")
            need(isinstance(tag, str) and re.fullmatch(r"[a-z][a-z0-9-]*", tag) and tag not in standing
                 and cells not in [s["cells"] for s in standing.values()],
                 f"devices.{key}.first: {cells} needs a tag and a file that no standing list has (got {tag!r})")
            need(isinstance(e.get("expected_hours"), (int, float)) and e["expected_hours"] > 0,
                 f"devices.{key}.first: {tag} needs its expected_hours")
            need(isinstance(e.get("env", {}), dict) and all(isinstance(v, str) for v in e.get("env", {}).values()),
                 f"devices.{key}.first: {tag}: env is an object of texts")
            need(isinstance(e.get("instead_of", []), list), f"devices.{key}.first: {tag}: instead_of is a list of tags")
            need("waits_for" not in e or isinstance(e["waits_for"], str) and e["waits_for"],
                 f"devices.{key}.first: {tag}: waits_for is the name of a build (engine-build=)")
            named.append(tag)
        twice = sorted({t for t in named if named.count(t) > 1})
        need(not twice, f"devices.{key}.first: twice: {', '.join(twice)}")
        # a waiting entry too: the day its rows name the build, the lists of its instead_of rest
        resting = for_now_rests(dict(change, first=[{k: v for k, v in e.items() if k != "waits_for"} if isinstance(e, dict) else e for e in first]))
        wrong = sorted(str(t) for t in resting if t not in standing or t in keep or t in named)
        need(not wrong and all(isinstance(w, str) and w for w in resting.values()),
             f"devices.{key}: only a standing list outside the set and not in first can rest, each with a word why "
             f"(got {', '.join(wrong) or rests!r})")
        again = change.get("again", {})
        try:
            fine = isinstance(again, dict) and all(t in standing and t not in resting and for_now_moment(m) for t, m in again.items())
        except (TypeError, ValueError):
            fine = False
        need(fine, f"devices.{key}.again: {{tag of a standing list that does not rest: \"YYYY-MM-DDTHH:MM\"}}, local time (got {again!r})")


def beside_tags(cells, key):
    """The newer releases that a cells file has lines of for the phone `key` (beside=); none in a list of one version (one_version)."""
    if one_version(cells):
        return set()
    return {c["opts"]["beside"] for c in load_cells(os.path.join(ROOT, cells))
            if c["opts"].get("beside") and c["platform"] == "android" and not c["exclude"] and key not in c["exclude_on"]}


def beside_measured(rel_path):
    """The newer releases that a campaign has captures of (run_cell.capture_stem puts __beside<tag> into their names)."""
    names = gone_runs.names(ROOT, rel_path, "app-path-android")
    return {m.group(1) for m in (re.search(r"__beside([^_]+)_.*\.json$", n) for n in names) if m}


def beside_gave_way(rel_path):
    """The newer releases whose lines the week's turns left out of a campaign (beside_rotation)."""
    left_out = filter(None, map(beside_guard.read_line, (read_session_json(rel_path) or {}).get("skipped") or ()))
    return {said["beside"] for said in left_out if said["cause"] in (beside_guard.NO_TURN, beside_guard.NO_WEEK)}


def runs_again(dev, sessions, session_cells, monday):
    """The lists of `again` (schedule.json for_now) that have lines of a newer release no session of this week has captures
    of, and that have had no session since the moment written there, however many before it: they are left once more. The
    only session of the week may be a later one: if it gave no captures of the release, the list is left once more too. A
    release that never gives any takes one night more from the week, not every one. A list without such lines is done with
    its session, as ever, and so is one whose lines the week's turns left out: it ran without them so that every list has its night."""
    out = set()
    for cells, (key, since) in (dev.get("again") or {}).items():
        made = [(t, camp) for t, camp in sessions if t >= monday and session_cells.get(camp) == cells]
        if made and (len(made) == 1 or all(t < since.astimezone() for t, _ in made)) and (
                beside_tags(cells, key) - set().union(*(beside_measured(camp) | beside_gave_way(camp) for _, camp in made))):
            out.add(cells)
    return out


def resting_words(dev):
    """The lists of the phone that are not in its week now, in words for the ledger line, or "": those that rest, those that
    wait for a build (waits_for), those without a row for it."""
    return "; ".join([f"{tag} rests until {until}: {why}" for tag, (until, why) in (dev.get("resting") or {}).items()]
                     + [f"{tag} waits: no row of it names {build}" for tag, build in (dev.get("waiting") or {}).items()]
                     + [f"{tag} left out: it has no row for this phone" for tag in dev.get("no_row") or ()])


def later_words(schedule, key, now=None):
    """Where a run this sitting did not start goes: to a later firing of this week, or, when the phone's next firing is in
    another week, not into this week at all (its week begins anew then)."""
    now = (now or datetime.datetime.now()).astimezone()
    first = next_firing(slot_times(schedule, key) or slot_times(schedule), now)
    return ("left for a later firing this week" if first is None or week_start(first) == week_start(now)
            else "not this week")


def spare_times(schedule, key):
    """The one more start of phone KEY's own firing in a night (devices.KEY.spare_at), or []. For a night that ended early, above all one
    whose phone was gone from adb. No plan counts on it, so it is no slot: launchd starts it, and it takes what the week still owes,
    nothing else (spare_start)."""
    at = ((schedule.get("devices") or {}).get(key) or {}).get("spare_at")
    return [at] if at else []


def split_time(text):
    """A firing time of slot_times -> (weekday as datetime counts it or None, hour, minute)."""
    day, _, at = text.rpartition(" ")
    return WEEKDAYS.index(day) if day else None, int(at[:2]), int(at[3:])


def slot_times(schedule, only=None):
    """The local times, in order, of the firing whose slots name `only` (None: the shared firing): "HH:MM" for a
    nightly one, "tue HH:MM" for a slot with a weekday."""
    return sorted({f"{s['weekday']} {s['at']}" if s.get("weekday") else s["at"]
                   for s in schedule.get("slots") or [] if s.get("only") == only},
                  key=lambda t: (split_time(t)[0] or 0, *split_time(t)[1:]))


def release_mornings(schedule, key):
    """The local times of a machine's release mornings (docs/dashboard-recurring-job-v1.md section 23), as slot_times has them:
    each weekday without a slot of the machine, at the hour of its first slot. [] while its release_mornings.on is false."""
    slots = slot_times(schedule, key)
    if not ((schedule["devices"].get(key) or {}).get("release_mornings") or {}).get("on"):
        return []
    return [f"{day} {slots[0][4:]}" for day in WEEKDAYS if day not in {t[:3] for t in slots}]


def release_mornings_off(schedule):
    """{device key: what is missing} for each Windows machine whose release mornings are on and lack something outside the repo: the
    file windows_host names, the machine's entry in it, or a command of the timetable (the head of scripts/windows_week.py).
    Without "booked" no such morning begins; without "book" nobody else reads that its hours are taken. {} when all is there.
    It looks and starts nothing."""
    out = {}
    for key, dev in schedule["devices"].items():
        if dev.get("platform") != "windows" or not release_mornings(schedule, key):
            continue
        path = local_path("windows_host")
        if not path:
            out[key] = f"{LOCAL_PATHS} names no file under windows_host"
            continue
        try:
            with open(path, encoding="utf-8") as fh:
                facts = json.load(fh)
        except (OSError, ValueError):
            out[key] = f"{path}, which {LOCAL_PATHS} names under windows_host, cannot be read"
            continue
        facts = facts.get(key) if isinstance(facts, dict) else None
        if not isinstance(facts, dict):
            out[key] = f"{path} has no entry {key}"
            continue
        lacks = []
        for name in ("booked", "book"):
            words = facts.get(name)
            if not isinstance(words, list) or not words or not all(isinstance(w, str) for w in words):
                lacks.append(f'no command "{name}" (a list of words)')
                continue
            program, *more = map(os.path.expanduser, words)
            if not shutil.which(program):
                lacks.append(f'the program of "{name}" is not there or cannot be started: {program}')
            lacks += [f'a file of the command "{name}" is not there: {w}' for w in more if os.path.isabs(w) and not os.path.exists(w)]
        if lacks:
            out[key] = f"{path}, entry {key}: " + "; ".join(lacks)
    return out


def launchd_loaded(label):
    """True when launchd holds `label` in this user's GUI domain (`launchctl print` exits 0; 113 when it does not);
    False too where launchctl cannot be run (a Linux host: no firing runs there)."""
    try:
        r = subprocess.run(["launchctl", "print", f"gui/{os.getuid()}/{label}"], capture_output=True, text=True,
                           timeout=20)
    except (OSError, subprocess.SubprocessError):
        return False
    return r.returncode == 0


def own_firings(schedule, loaded=None):
    """{phone key: {"times", "label", "loaded"}} for every phone whose own firing the slots name. `loaded`: label ->
    bool, default launchd_loaded. A firing the slots name but launchd does not hold is no firing yet: the shared
    firing keeps taking that phone, so the schedule can reach the job's checkout before or after the plists are
    installed and no phone loses its nights either way."""
    loaded = launchd_loaded if loaded is None else loaded
    out = {}
    for key in dict.fromkeys(s["only"] for s in schedule.get("slots") or [] if s.get("only")):
        label = firing_label(key)
        out[key] = {"times": slot_times(schedule, key), "label": label, "loaded": bool(loaded(label))}
    return out


def next_firing(times, now):
    """The first of the local times (slot_times: "HH:MM" every day, "tue HH:MM" every week) after `now` (aware: the
    firing at this minute is not next), or None with no times."""
    best = None
    for t in times:
        day, h, m = split_time(t)
        at = now.replace(hour=h, minute=m, second=0, microsecond=0)
        if day is not None:
            at += datetime.timedelta(days=(day - now.weekday()) % 7)
        if at <= now:
            at += datetime.timedelta(days=1 if day is None else 7)
        if best is None or at < best:
            best = at
    return best


NIGHT_BEGAN = "night-began"                     # in LOG_DIR: when a firing of the night last began (scripts/heartbeat.py)
NIGHT_LATE = datetime.timedelta(hours=3)        # a start this long after a firing time still is that firing


def night_began(schedule, args):
    """A firing of the night leaves its time for scripts/heartbeat.py before it does anything else. A start by hand in the day
    is none of the slots' and leaves nothing. What goes wrong here is a line in the log: no night stops for it."""
    try:
        at = args.started_at.astimezone()
        due = next_firing(slot_times(schedule, args.only), at - NIGHT_LATE)
        if args.dry_run or os.path.abspath(args.schedule) != SCHEDULE or not due or due > at:
            return
        import other_repository
        if args.only in other_repository.keys(ROOT):
            return
        path = os.path.join(LOG_DIR, NIGHT_BEGAN)
        with open(f"{path}.{os.getpid()}", "w") as fh:
            fh.write(at.isoformat(timespec="seconds") + "\n")
        os.replace(f"{path}.{os.getpid()}", path)
    except Exception as e:  # noqa: BLE001
        log(f"the night's start is not noted ({type(e).__name__}: {e})")


STARTED_BY = "started-by.tsv"       # in LOG_DIR: who started the firings and the ledger's lines (scripts/run_lines.py reads it)
BY_ENV = "BENCH_JOB_BY"             # this process's word for it; what it starts inherits it, and so does a module loaded a second time
BY_TIMER, BY_DAY, BY_PERSON = "schedule", "by day", "person"      # "by day": the timer of a phone's day (day_clock)
BEGAN_ENV = "BENCH_JOB_BEGAN"       # when a firing began that started itself anew on origin/main (begin_on_main)
ON_TIME = datetime.timedelta(minutes=10)        # launchd starts a firing at its time; one that begins later was started again
NOTED = []                          # the firing this process has noted: its end is noted too


def began_at(args):
    """When this firing began (aware), also where it has started itself anew on origin/main since."""
    began = os.environ.get(BEGAN_ENV)
    return (datetime.datetime.strptime(began, "%Y-%m-%d %H:%M:%S") if began else args.started_at).astimezone()


def started_by(schedule, args):
    """"schedule" only where this process can tell: launchd started it under a firing's label at one of the firing's times, or
    such a firing put it into the timing queue (--from-firing). "by day" the same way for a firing by day. Everything else is a
    person."""
    if args.from_firing:
        return BY_TIMER
    at = began_at(args)
    times = day_clock(schedule, args.only) if args.by_day else slot_times(schedule, args.only) + (
        release_mornings(schedule, args.only) + spare_times(schedule, args.only) if args.only else [])
    due = next_firing(times, at - ON_TIME) if args.device == "auto" else None
    timer = os.environ.get("XPC_SERVICE_NAME", "").startswith(firing_label(args.only))
    return (BY_DAY if args.by_day else BY_TIMER) if timer and due and due <= at else BY_PERSON


def spare_start(schedule, args):
    """Whether launchd started this firing at the phone's spare time (own_firing)."""
    return bool(spare_times(schedule, args.only)) and started_by(dict(schedule, slots=[]), args) == BY_TIMER


def day_clock(schedule, key):
    """The times of phone KEY's firing by day ("sat 09:00", ...), as its timer has them (scripts/dashboard_plists.py); [] for hours
    that cannot be read."""
    try:
        windows = day_hours(schedule).get(key, ())
    except ValueError:
        return []
    return [f"{d} {t}" for d in DAYS for t in sorted({t for w in windows if d in w["days"] for t in w["at"]})]


def note_start(what, device, at=None):
    """One line of STARTED_BY: a firing's begin and end, a ledger line. Not written: a line in the log, and nothing else changes."""
    try:
        os.makedirs(LOG_DIR, exist_ok=True)
        with open(os.path.join(LOG_DIR, STARTED_BY), "a") as fh:
            fh.write(f"{at or time.strftime('%F %T')}\t{what}\t{device}\t{os.environ.get(BY_ENV, BY_PERSON)}\n")
    except OSError as e:
        log(f"who started this is not noted ({type(e).__name__}: {e})")


# a start this long before a firing time counts for that firing (one by hand); launchd itself starts none early
EARLY_FIRING = datetime.timedelta(hours=1)


def late_firing(schedule, key, dev, now, only=None):
    """Why an `auto` firing that starts at `now` (aware) is too late for `dev`, or "": the night its last firing time
    belongs to ended with the device's release_by before it started (the host slept through the night). The next
    release_by is another night's: a sitting that took it as its limit would hold the phone all day."""
    times = slot_times(schedule, only) or slot_times(schedule)
    if not dev.get("release_by") or not times or next_firing(times, now) - now <= EARLY_FIRING:
        return ""
    due = max(at if at <= now else at - datetime.timedelta(days=1) for at in (
        now.replace(hour=int(t[:2]), minute=int(t[3:]), second=0, microsecond=0) for t in times))
    end = release_deadline(dev, due)
    return "" if now < end else (f"too late: this firing was due {due:%F %H:%M} and that night ended at release_by "
                                 f"{end:%H:%M} (by hand: name the device, or --release-by)")


def firing_note(schedule, key, dev, own, now, only=None):
    """The bracket a report line starts with: which firing takes this device and when it fires next; '' for a device
    no firing takes (auto: false)."""
    if dev.get("auto") is False:
        return ""
    info = (own or {}).get(key)
    if dev.get("platform") in HOST_RUNNERS:
        nxt = next_firing(slot_times(schedule, key), now)
        off = f"; {info['label']} is not loaded in launchd, so nothing takes it" if info and not info["loaded"] else ""
        return (f"[own firing {', '.join(slot_times(schedule, key))}: next {nxt:%F %H:%M}{off}] " if nxt else
                "[no slot of its own: by hand only] ")
    if only is not None or (info and info["loaded"]):
        times = slot_times(schedule, key)
        nxt = next_firing(times, now)
        return (f"[own firing {', '.join(times)}: next {nxt:%F %H:%M}] " if nxt else
                "[no slot of its own: this invocation only] ")
    times = slot_times(schedule)
    nxt = next_firing(times, now)
    text = f"shared firing {', '.join(times)}: next {nxt:%F %H:%M}" if nxt else "no shared slot"
    if info:
        text += f"; its own firing {info['label']} is not loaded in launchd, so the shared firing takes it"
    return f"[{text}] "


def release_deadline(dev, start, override=None):
    """When a sitting of `dev` in an invocation begun at `start` (naive local time) gives its hold back: the
    first release_by (schedule.json "HH:MM", local) after `start`, so a firing's busy polls, its abort
    retry and its retake sitting keep that morning's time; --release-by (`override`) "HH:MM" replaces it,
    "none" lifts it. None when neither sets one."""
    text = dev.get("release_by") if override is None else override
    if not text or str(text).lower() == "none":
        return None
    m = RELEASE_BY_RE.match(str(text))
    t = start.replace(hour=int(m.group(1)), minute=int(m.group(2)), second=0, microsecond=0)
    return t if t > start else t + datetime.timedelta(days=1)


ONCE_SUFFIX = "-once"     # of the rerun run with the rows that are due once more, behind the week's lists
RERUN_TAG = "rerun"   # the run that takes the rows the week's runs left open (week_rerun, §11)
# the runners that take BENCH_GATE_DEADLINE: android/bench/run_campaign.py (since 2026-11-02) and
# scripts/bench_matrix_iphone.sh (since 2026-11-07); the Mac has no device hold and no release_by
GATE_DEADLINE_PLATFORMS = ("android", "iphone")


def rows_left_out(rel_path):
    """The battery-max= rows that a payload run left out, or stopped before their last run -> [{"cell", "reason"}]
    (android/bench/run_campaign.py cool_enough, its lines of SKIPPED.txt)."""
    found = (re.match(r"^CELL_SKIP (.*?) reason=((?:battery-|no-time-left-).*)$", ln)
             for ln in read_lines(os.path.join(ROOT, rel_path, "app-path-android", "SKIPPED.txt")))
    return [{"cell": m[1], "reason": m[2]} for m in found if m]


def is_rerun_file(cells_file):
    """Whether a SESSION.json's cells file is a rerun run's (write_rerun_cells: rerun-<date>-<key>.cells)."""
    return bool(cells_file) and os.path.basename(cells_file).startswith("rerun-")


def rerun_rows_text(schedule, dev, rows, notes=()):
    """The cells file of a sitting's rerun run (RERUN_TAG): the set's session anchor row (each half's first row:
    the session re-judges its own anchor records, §4), then each carried row byte for byte, once, in order. `notes`: the
    comment lines of the rows that are measured together (side_by_side.notes)."""
    token = PLATFORM_TOKEN[dev["platform"]]
    with open(os.path.join(ROOT, schedule["cells"]), encoding="utf-8") as fh:
        whole = [ln.split("#", 1)[0].strip() for ln in fh]
    anchor = next(r for r in whole if r.split(" ", 1)[0] == token and "anchor=1" in r.split())
    body = []
    for r in rows:
        if r not in body and r != anchor:
            body.append(r)
    head = ["# generated by scripts/dashboard_job.py: the rerun run of a sitting (docs/dashboard-recurring-job-v1.md "
            "section 11); not a committed matrix",
            f"# the session anchor row of {schedule['cells']}, then each row the week's runs so far left open "
            "(a gate re-run release_by deferred, a row without a number), byte for byte"]
    return "\n".join([*head, *notes, anchor, *body]) + "\n"


def rerun_cells_path(key, date, catalog=None, once=False):
    """rerun-<date>-<key>.cells under the job's log dir, as `bench matrix` takes it (relative to ROOT when inside it);
    rerun-<date>-<key>-once.cells for the rows that are due once more (`once`: runs_once)."""
    path = os.path.join(LOG_DIR, f"rerun-{date}-{key}{catalog_suffix(catalog)}{ONCE_SUFFIX if once else ''}.cells")
    rel = os.path.relpath(path, ROOT)
    return path if rel.startswith("..") else rel


def write_rerun_cells(schedule, key, dev, rows, date, catalog=None, once=False, notes=()):
    """Write the cells file of a rerun run -> rerun_cells_path."""
    os.makedirs(LOG_DIR, exist_ok=True)
    path = rerun_cells_path(key, date, catalog, once)
    with open(os.path.join(ROOT, path), "w") as fh:
        fh.write(rerun_rows_text(schedule, dev, rows, notes))
        if catalog:
            fh.write(EXTRA_CATALOG_HEADER + json.dumps(catalog) + "\n")
    return path


def came_along(cells_file):
    """The rows of a list that are not due themselves: they are measured with one that is, because the two are compared
    (scripts/side_by_side.py)."""
    return [side_by_side.plain(r) for r in side_by_side.along(os.path.join(ROOT, cells_file)).values()]


def rerun_floor(dev, rows):
    """The free-space floor of the rerun run: the largest min_free_gb of the device's halves and extra files that
    hold one of its rows (its models are theirs); 0 (part_takes counts its own files) when one of those has none."""
    best = 0.0
    for e in list(dev.get("split") or []) + list(dev.get("extra_cells") or []):
        try:
            with open(os.path.join(ROOT, e["cells"]), encoding="utf-8") as fh:
                have = {ln.split("#", 1)[0].strip() for ln in fh}
        except OSError:
            continue
        if any(r in have for r in rows):
            if not e.get("min_free_gb"):
                return 0.0
            best = max(best, float(e["min_free_gb"]))
    return best


def part_budget(dev, part):
    """A sitting's expected length in seconds for the hold's release estimate: the part's
    expected_hours, else the device's; None when neither is set."""
    return float((part or {}).get("expected_hours") or dev.get("expected_hours") or 0) * 3600 or None


def parts_problem(schedule, dev):
    """None when the device's parts hold its platform's rows of the weekly set (schedule.json "cells"),
    else what is off. A part with "own_set" holds another table's rows and is held only to the anchor. Each part's first row of the platform is the set's session anchor row (anchor=1:
    each part is a session of its own, re-judged on its own anchor records, §4), each part's other rows
    are rows of the set in the set's order, and together they are the set's rows but that anchor, each
    once. Rows compare as written, comments, blank lines and context-was= aside (the set's alone: what a table shows,
    render_dashboard.context_of). A row added to the set and to no part would never run in the weekly job:
    scripts/dashboard_job_selftest.py holds schedule.json to this. A row that exclude-on=
    keeps off this device need not be in a part: a part with no other row would measure its anchor alone.
    A machine of its own (HOST_RUNNERS) has lists of its own instead: each has rows, and no row is in two.
    Rows of the lists that the device's "in_parts" names (another engine's, compared with the set's rows on the same phone) stand
    in the parts too, anywhere in them: each one that this phone runs in exactly one part."""
    token = PLATFORM_TOKEN[dev["platform"]]
    key = next((k for k, d in schedule.get("devices", {}).items() if d.get("display") == dev.get("display")), None)

    def runs(row):
        off = re.search(r"\bexclude-on=(\S+)", row)
        return not off or key not in {k for group in off.group(1).split(";") for k in group.partition(":")[0].split(",")}

    def rows(path):
        with open(os.path.join(ROOT, path), encoding="utf-8") as fh:
            lines = [re.sub(r"\s+context-was=\S+", "", ln.split("#", 1)[0]).strip() for ln in fh]
        return [ln for ln in lines if ln.split(" ", 1)[0] == token]
    try:
        if dev["platform"] in HOST_RUNNERS:
            lists = {p["cells"]: rows(p["cells"]) for p in device_parts(dev)}
            every = [r for own in lists.values() for r in own]
            empty = [path for path, own in lists.items() if not own]
            return (f"no {token} row in {', '.join(empty)}" if empty
                    else None if len(every) == len(set(every)) else f"{len(every) - len(set(every))} rows in two lists")
        whole = rows(schedule["cells"])
        anchor = next(r for r in whole if "anchor=1" in r.split())
        guests = [r for path in dev.get("in_parts") or () for r in rows(path) if "anchor=1" not in r.split()]
        bodies = []
        for p in device_parts(dev):
            own = rows(p["cells"])
            if not own or own[0] != anchor:
                return (f"part {p['tag']} ({p['cells']}): its first {token} row is not the set's session "
                        "anchor row")
            if p.get("own_set"):
                # a part of another table measured in the weekly round (schedule.json "own_set": the
                # same-bits table of models/tracked-models.json since 2026-12-19): its rows are not the
                # set's, so only its anchor row is held to the set
                continue
            rest = iter(whole)
            if not all(r in rest for r in own[1:] if r not in guests):
                return (f"part {p['tag']} ({p['cells']}): a {token} row that is not in {schedule['cells']}, "
                        "or out of its order")
            bodies += own[1:]
    except (OSError, StopIteration, KeyError) as e:
        return f"parts unreadable: {type(e).__name__}: {e}"
    want, bodies = [r for r in whole + guests if r != anchor and runs(r)], [r for r in bodies if runs(r)]
    if sorted(bodies) == sorted(want):
        return None
    missing = [r for r in want if r not in bodies]
    twice = len(bodies) - len(set(bodies))
    return (f"the parts hold {len(bodies)} {token} rows besides the anchor, the set {len(want)}"
            + (f"; in no part: {missing[0]!r}" + (f" and {len(missing) - 1} more" if len(missing) > 1 else "")
               if missing else "")
            + (f"; {twice} in two parts" if twice else ""))


def phase_b_files(schedule, dev, cells_override, left=None):
    """The cells files phase B may run: an explicit --cells file alone (a targeted retake), or
    the whole set and the device's storage halves (only the halves when they have entry catalogs) followed by
    its extra files; with `left` (sitting_left: earlier sittings this week ran the rest), only the
    runs it names."""
    if cells_override:
        return [cells_override]
    split = dev.get("split", [])
    whole = [schedule["cells"]]
    if dev.get("platform") == "android" and any(h.get("extra_catalog") for h in split):
        whole = []
    if left is None:
        return (whole + [h["cells"] for h in split]
                + [e["cells"] for e in (dev.get("extra_cells") or [])])
    rest = ([] if left["set"] is None else list(left["set"]) if isinstance(left["set"], list)
            else whole + [h["cells"] for h in split])
    return rest + [e["cells"] for e in dev.get("extra_cells", []) if e["cells"] in left["extras"]]


def phase_b_halves(dev, args, info):
    """The storage halves phase B runs (schedule.json "split"), or None for the whole set: halves when
    the phone's free space (preflight's free_gb) is under storage_gb_full, or when the whole set would end
    past the device's release_by and the halves fit (info window_halves: window_plan), or when a half
    names its own catalog; the halves still to
    run this week when earlier sittings ran the others (args.week_left, sitting_left), and none when they
    ran the set; never for an explicit --cells file (single-file mode, a targeted retake: design §5)."""
    if dev["platform"] == "android" and dev.get("split") and not args.cells:
        left, halves = getattr(args, "week_left", None), {h["cells"]: h for h in dev["split"]}
        if left is not None and left["set"] != "whole":
            return [halves[f] for f in left["set"] or []] or None
        free = info.get("free_gb")
        if (any(h.get("extra_catalog") for h in dev["split"])
                or (free is not None and free < float(dev.get("storage_gb_full", 0)))
                or info.get("window_halves")):
            return [halves[f] for f in (left or {}).get("halves") or halves]
    return None


def phase_b_plan(schedule, dev, args, halves):
    """(the payload files with their storage floors in order, the extra files' entries by file):
    the halves or the whole set (an explicit --cells file alone; the sitting's part, args.part_entry,
    on a device whose set is in parts; none when this week's sittings ran the set, args.week_left), then
    the device's extra_cells files (an arm measured on this device only) still to run this week, none
    for --cells."""
    part = getattr(args, "part_entry", None)
    left = None if args.cells else getattr(args, "week_left", None)
    if halves:
        plan = [(h["cells"], float(h.get("min_free_gb", 0))) for h in halves]
    elif left is not None and left["set"] != "whole" and not part:
        # this week's sittings ran the set (or, on a device in parts, every part): the rerun run alone
        plan = []
    else:
        plan = [(args.cells or (part["cells"] if part else schedule["cells"]), 0.0)]
    entries = {e["cells"]: e for e in dev.get("extra_cells", [])}
    extras = {} if args.cells else entries if left is None else {f: entries[f] for f in left["extras"]}
    return plan, extras


# ---------------------------------------------------------------- a sitting's payload runs, and which can start now

# one payload run: its cells file, its storage floor in GB (min_free_gb: what its models and caches take on a phone that
# holds none of them; 0: not measured, part_takes counts its files), its campaign tag, and what it is of the week's plan
Part = collections.namedtuple("Part", "cells floor tag kind")
# (RETAKE: a retake sitting's file, in the evening's plan of a night alone)
RERUN, HALF, WHOLE, EXTRA, RETAKE = "rerun", "half", "set", "extra", "retake"
GAP = "gap"     # a list of the page's open cells (scripts/gap_fill.py, §21): the run of a sitting with args.gap
REPEAT = "repeat"       # what a new version changed on one night, measured on another (scripts/repeat_moved.py, §20)
FIRST = "first"         # the pairs of a new version that the week's lists do not measure this night, in the evening's plan alone (§20)


def rerun_sets(key, dev, left, say=None, date=None):
    """[(entry catalog, whether its rows are due only once more, [the rows measured together], [those of them that are due], words,
    whether they may wait)] of the rows `left` (sitting_left) says the week's runs left open. A row takes along what stands beside it
    in its home list ("rerun_home"; one that is not known or no longer holds it: the first of the device's lists that does), so that
    the engines that are compared get their numbers from one run (scripts/side_by_side.py); `words` name them, "" for a row that stays
    alone. Two rows of a set that are both due are in it once, and it waits for no second try when one of them does not. On the
    night of `date` a set may wait for room when that is the first night since each of its due rows was left open."""
    left = left or {}
    home, last = left.get("rerun_home") or {}, left.get("rerun_once") or ()
    lists = [e["cells"] for e in [*device_parts(dev), *(dev.get("split") or []), *(dev.get("extra_cells") or [])]]
    before = f"{datetime.date.fromisoformat(date) - datetime.timedelta(days=1)}" if date else None

    def homes(row):
        # an earlier rerun run is the last to ask: a list of the device tells the set, where one still holds the row
        own = [f for f, _ in [home.get(row) or ("", "")] if f]
        return [os.path.join(ROOT, f) for f in ([*lists, *own] if own and is_rerun_file(own[0]) else [*own, *lists])]
    out = []
    for catalog, rows in (left.get("rerun_catalogs") or {None: left.get("rerun") or []}).items():
        sets = (side_by_side.whole_sets(rows, homes, key, say) if dev.get("platform") in FIRING_PLATFORMS else
                [([r], [r], "") for r in dict.fromkeys(rows)])
        out += [(catalog, all(r in last for r in due), texts, due, words,
                 before is not None and all(r in home and home[r][1] >= before for r in due)) for texts, due, words in sets]
    return out


def week_reruns(schedule, key, dev, left, date):
    """{generated cells file: its rows that are due} of the rerun runs a sitting on `date` makes for the rows `left` (sitting_left)
    says the week's runs left open, one file per entry catalog (write_rerun_cells), and one more for those of them that are due
    once ("rerun_once"). What is compared with a due row is in the file with it (rerun_sets, came_along)."""
    files = {}
    for catalog, once, texts, due, words, patient in rerun_sets(key, dev, left, log, date):
        rows, mine, notes = files.setdefault((once, catalog), ([], [], []))
        rows += texts
        mine += due
        notes += side_by_side.notes(texts, due, words, patient)
    order = list(dict.fromkeys(catalog for _, catalog in files))
    return {write_rerun_cells(schedule, key, dev, files[once, catalog][0], date, catalog, once, files[once, catalog][2]): files[once, catalog][1]
            for once in (False, True) for catalog in order if (once, catalog) in files}


def runs_once(cells_file):
    """Whether a generated file holds the rows that are due once more (week_reruns). Their list had its sitting this week, so they
    come after the lists that had none. A row that is due until a session has it comes before them."""
    return os.path.basename(cells_file).startswith("rerun-") and cells_file.endswith(f"{ONCE_SUFFIX}.cells")


def first_of_week(runs, left, files=lambda f: [f]):
    """`runs` with those of the week's "first" (`left`: plan_left) before the others, in its order, and those of its "behind"
    after them; the others as they come. `files`: the cells files a run stands for, its own first (the whole set: its halves
    too)."""
    first, behind = (left or {}).get("first") or [], (left or {}).get("behind") or []

    def place(run):
        own = files(run)
        return (1, behind.index(own[0])) if own[0] in behind else (0, min((first.index(f) for f in own if f in first), default=len(first)))
    return sorted(runs, key=place)


def payload_plan(schedule, dev, args, info):
    """The payload runs a sitting makes after its anchor phase, in order -> [Part]: the rerun runs (args.rerun_files; the rows due
    once more last of all, runs_once),
    then phase B's files (phase_b_plan: the storage halves, the set, the sitting's part or the --cells file) and the
    device's extra files, the week's "first" before the others (plan_left); before them all the one that info "again" names
    (planned_sitting). Every step that asks what a sitting runs asks here."""
    halves = phase_b_halves(dev, args, info)
    plan, extras = phase_b_plan(schedule, dev, args, halves)
    part = getattr(args, "part_entry", None)

    def tag(f):
        if halves:
            return run_tag(f, extras)
        if args.cells:
            return os.path.basename(f).replace(".cells", "")
        return part["tag"] if part else "set"
    reruns = {} if args.cells else getattr(args, "rerun_files", None) or {}
    again = [Part(f, rerun_floor(dev, [*rows, *came_along(f)]), RERUN_TAG + catalog_suffix(entry_catalog(dev, f)) + (ONCE_SUFFIX if runs_once(f) else ""), RERUN)
             for f, rows in reruns.items()]
    plan = ([p for p in again if not runs_once(p.cells)]
            + first_of_week(
                [Part(f, floor, tag(f), HALF if halves else GAP if getattr(args, "gap", None) else
                      REPEAT if getattr(args, "repeat", None) else WHOLE) for f, floor in plan]
                + [Part(f, float(e.get("min_free_gb", 0)), run_tag(f, extras), EXTRA) for f, e in extras.items()],
                None if info.get("beside_order") else getattr(args, "week_left", None),
                lambda p: [p.cells, *([h["cells"] for h in dev.get("split") or []] if p.kind == WHOLE and not part else [])])
            + [p for p in again if runs_once(p.cells)])
    # a list that starts once more after one slow run goes first (long_lists)
    return sorted(plan, key=lambda p: p.cells != info["again"]) if info.get("again") else plan


class PhoneNow:
    """What an Android phone holds for a sitting's runs, read at most once each for one decision (a new one is made for
    the next). `mine`: the phone is this sitting's, so what is read is final (a copy whose bytes nothing vouches for is
    hashed there); without it another process may still change the phone, and what cannot be read is no reason against a
    run. `free`: the free GB, when the caller has it (a dry run: the preflight's)."""

    def __init__(self, dev, mine=False, free=None):
        self.dev, self.serial, self.mine = dev, dev.get("serial"), mine
        self._got = {} if free is None else {"free": free}

    def _once(self, name, read):
        if name not in self._got:
            self._got[name] = read()
        return self._got[name]

    def leave_out(self, names):
        """Read as if these entries of models/ were gone (a dry run)."""
        sizes, free = self.sizes, self.free
        self._got["free"] = None if free is None else free + sum(sizes.get(n, 0.0) for n in names)
        self._got["sizes"] = {n: gb for n, gb in sizes.items() if n not in names}

    @property
    def free(self):
        return self._once("free", lambda: android_free_gb(self.serial) if self.serial else None)

    @property
    def sizes(self):
        """android_sizes: {name under models/: GB}, {} when unreadable (nothing can then be counted or dropped)."""
        return self._once("sizes", lambda: android_sizes(self.serial) or {})

    def lacks(self, cells_file):
        return self._once(("lacks", cells_file), lambda: android_lacks(self.serial, cells_file, self.dev, self.mine))

    def builds(self, cells_file):
        """{tool: what is wrong} of the side builds a run launches (android_side_builds_missing)."""
        return self._once(("builds", cells_file), lambda: android_side_builds_missing(
            self.serial, [cells_file], self.mine, self.dev).get(cells_file, {}))

    def forget(self, cells_file):
        """The list has other rows now."""
        for name in ("lacks", "builds"):
            self._got.pop((name, cells_file), None)

    def present(self, cells_file):
        return android_present_gb(self.serial, cells_file, self.dev, self.sizes)


def send_block(key, phone, cells_file, now=None):
    """Why the no-send window (§13) keeps a run of `cells_file` from starting whose model files the phone (PhoneNow)
    lacks, or None: while it is open nothing can be sent; before it, a send that would not be over at its start is
    stopped there, and the run would go on without the file. A file this host has no copy of keeps only its own rows out
    (host_lacks). On a phone that is this sitting's, files that could not be
    read count as lacking."""
    now = now or datetime.datetime.now()
    lacks = phone.lacks(cells_file) if NO_SEND else []
    if lacks == [] or (lacks is None and not phone.mine):
        return None
    until = no_send_until(now)
    if until is not None:
        names, rest = host_lacks(cells_file, phone.dev)
        if lacks is not None and rest:
            lacks = [(c, s) for c, s in lacks if c.local]
            if not lacks:
                return None
        return (f"no-send window until {until:%H:%M}: model copies not on the phone: {lacks_words(lacks)}"
                + (f" ({host_lacks_words(names, rest)})" if names else "")
                + (f"; {NO_FILE}: {no_file_words([(cells_file, rows_lacking(cells_file, phone.dev))])}" if names and not rest else ""))
    gb, start = push_need(lacks)[0], no_send_start(now)
    took = (gb or 0.0) * 1e9 / send_pace(key)
    if gb and now + datetime.timedelta(seconds=took) > start:
        return (f"no-send window from {start:%H:%M}: the {gb:.1f} GB of model copies not on the phone take "
                f"~{hold_eta.fmt_span(took)} to send: {lacks_words(lacks)}")
    return None


def files_footprint(cells_file, dev, *more):
    """GB a run of `cells_file` (with `more`: all of them together) takes on a phone that holds none of it, from the sizes of
    its model files on this host (one this host lacks counts nothing; push_need names it): each file once, and a file
    LiteRT-LM runs on the CPU once more, for the weight cache it writes beside it. Against the footprints the job measured for the four halves of the
    weekly set (2026-11 and 2026-12) this is up to 20 % too much and never too little by more than 0.1 GB. The GPU's
    program caches are not in it: 15 to 20 MB for a 3B file with the engine of 2026-12."""
    sizes, cpu = {}, set()
    for c, repo in [row for f in (cells_file, *more) for row in part_rows(f, dev)]:
        for copy in row_copies(c, repo):
            sizes[copy.path] = os.path.getsize(copy.local) / 1e9 if copy.local else 0.0
            if c["runtime"] == "litert-lm" and c["opts"].get("backend", "cpu") == "cpu":
                cpu.add((copy.path, c["opts"].get("native-prompt")))
    return sum(sizes.values()) + sum(sizes[p] for p, _ in cpu)


def beside_caches_gb(cells_file, dev, without=()):
    """GB the beside= rows of a run (a newer release beside the pinned one) add to what its pinned rows take on the phone:
    their files are the pinned rows', and the weight cache LiteRT-LM writes for a file it runs on the CPU is there once
    more for each such build (run_cell.side_model_path). `without`: the builds whose rows are left out."""
    sizes = {}
    for c, repo in part_rows(cells_file, dev):
        if c.get("base_arm") and beside_guard.build_of(c) not in without and c["runtime"] == "litert-lm" and c["opts"].get("backend", "cpu") == "cpu":
            sizes.update({(copy.path, c["opts"]["engine-build"], c["opts"].get("native-prompt")): os.path.getsize(copy.local) / 1e9
                          for copy in row_copies(c, repo) if copy.local})
    return sum(sizes.values())


def part_takes(schedule, dev, part, phone, without=()):
    """(GB, GB, words): the free space `part` needs to run, and the most it adds to the phone while it runs. Both count
    what of the run the phone holds already as there (`present`: its copies, sent ahead or left by an earlier run, with
    their caches), and are never less than the copies it still sends plus PUSH_HEADROOM_GB. The first is the run's own
    floor: the measured min_free_gb or the size of its files (files_footprint), whichever is smaller: a measured value
    stays in the schedule when the files or the engine get smaller, and keeps out a run that would fit. The files do not
    count when this host lacks one of them, nor for the whole set. On top come the caches of its beside= rows
    (beside_caches_gb: no measured floor has them), `without` those of the builds that are left out. The second, which the phone's floor is held against (free_floor_gb), is
    that same footprint, or the device's storage_gb_full for the whole set, which has none of its own."""
    push, unknown = push_need(phone.lacks(part.cells))
    present = phone.present(part.cells)
    least = (push or 0.0) + PUSH_HEADROOM_GB
    files = files_footprint(part.cells, dev) if part.kind != WHOLE else 0.0
    floor = min(part.floor, files) if part.floor and files and not host_lacks(part.cells, dev)[0] else part.floor or files
    floor += beside_caches_gb(part.cells, dev, without) if floor else 0.0
    foot = floor or (float(dev.get("storage_gb_full", 0)) if part.cells == schedule.get("cells") else 0.0)
    words = (f"{foot:.4g} GB less {present:.1f} on the phone, " + (f"{push:.1f} GB" if push is not None else "an unknown size")
             + f" to push + {PUSH_HEADROOM_GB:g}"
             + (f", not in the host cache and not counted: {', '.join(unknown)}" if unknown else ""))
    return max(floor - present, least), max(foot - present, least), words


# what part_state answers. The first is the run that starts; NO_SEND passes with the window or an evening's send, the
# others stand for the night
RUNS, SKIPPED, NO_BUILD, HELD_BACK, NO_SPACE, UNDER_FLOOR = "runs", "skipped", "no side build", "no-send", "storage", "floor"
TOO_LONG, TOO_LATE = "too long", "too late"
# `short`: the GB that NO_SPACE and UNDER_FLOOR lack, None where the free space could not be read; `no_room`: {build of a newer
# release that this left out: the GB its caches lacked}
PartState = collections.namedtuple("PartState", "word why drops no_room short", defaults=({}, None))


def part_state(schedule, key, dev, args, info, part, later=(), phone=None, now=None):
    """part_state_without, asked so that a newer release beside the pinned one never keeps a run from starting: the builds
    that are left out anyway (beside_out) count for nothing, and when only the weight caches of the others do not fit,
    the run starts without their rows (`no_room` of the answer names them). A list of pairs does not start without them (pairs_lost)."""
    out, pairs = set(beside_out(args, info, part.cells, dev)), part.kind == REPEAT or one_version(part.cells)
    if pairs and out:
        why = pairs_lost(args, info, part.cells, dev)
        if why:
            return PartState(NO_BUILD, why, [])
    st = part_state_without(schedule, key, dev, args, info, part, later, phone, now, out)
    if st.word in (NO_SPACE, UNDER_FLOOR) and not pairs:
        more = {beside_guard.build_of(c) for c, _ in part_rows(part.cells, dev) if c["opts"].get("beside")} - out
        bare = part_state_without(schedule, key, dev, args, info, part, later, phone, now, out | more) if more else st
        # what a person has to make room for is the pinned rows
        return bare._replace(no_room=dict.fromkeys(sorted(more), st.short)) if bare.word == RUNS else bare
    return st


def part_state_without(schedule, key, dev, args, info, part, later, phone, now, without):
    """Whether the payload run `part` can start on the device now -> PartState(word, why, drops): the one answer to that
    question, asked before a turn in the phone's line (line_room), before the anchor phase (window_plan,
    first_part_gate) and before each run (attempt). It changes nothing. `later`: the runs of the sitting after it;
    `phone`: PhoneNow, None for a device with no adb storage.

    SKIPPED: this firing ran it or gave it up (args.skip_tonight). TOO_LONG: no night holds it, or only one that begins
    with it (info "long": planned_sitting). TOO_LATE: it would not end by release_by, and a run after it does (info "late":
    late_parts). NO_BUILD: preflight found the side builds that all its
    rows launch missing (nothing_left; a row alone is left out). HELD_BACK: the no-send window (send_block). NO_SPACE: too little free space for the run itself. UNDER_FLOOR:
    the run would take the phone below its free-space floor (free_floor_gb; free space unread: below). RUNS otherwise:
    `drops` are the entries of models/ that must go first (android_drop) to make the room (copies_for_room), for the run
    and for the phone's floor alike (`without`: builds of a newer release whose rows are left out): the copies of runs the week has done and no run left of it needs, for a storage
    half then the other halves' copies, then the copies no run of the week uses; never what kept_models names. A run
    that these would not save drops nothing."""
    if part.cells in (getattr(args, "skip_tonight", None) or ()):
        return PartState(SKIPPED, "ran or was skipped earlier this firing; not tried again tonight", [])
    if part.cells in info.get("long", ()):
        return PartState(TOO_LONG, info["long"][part.cells], [])
    if part.cells in info.get("late", ()):
        return PartState(TOO_LATE, info["late"][part.cells], [])
    tools = info.get("side_build_missing", {}).get(part.cells)
    if nothing_left(part.cells, dev, tools):
        return PartState(NO_BUILD, own_build_words(tools) or
                         f"side build not on the phone ({builds_words(tools)}; android/README.md, 'Side builds')", [])
    if phone is None:
        return PartState(RUNS, "", [])
    why = send_block(key, phone, part.cells, now)
    if why:
        short = evening_short(night_list(key, now)).get(part.cells)
        return PartState(HELD_BACK, why + (f"; the evening step had no room for them: {short_words(short)}" if short else ""),
                         [])
    room, adds, words = part_takes(schedule, dev, part, phone, without)
    free, dfloor = phone.free, free_floor_gb(dev)
    want = max(room, adds + dfloor if dfloor is not None else 0.0)
    keep = kept_models(schedule, key, dev, args, part, later, now) if free is None or free < want else set()
    drops = []
    # a gap run makes no room for itself: nothing on the phone goes for it
    if (free is None or free < want) and part.kind != GAP:
        # what came with a repeat goes before anything else, as if it had never come: only the run itself and the week's
        # runs of tonight keep it
        drops = repeat_moved.leftovers(sys.modules[__name__], key, phone.sizes, kept_models(schedule, key, dev, args, part, (), now))
    need = float("inf") if free is None else want - free - sum(phone.sizes[n] for n in drops)
    # nothing else on the phone goes for a repeat, and for a block by day only what the week is done with (repeat_moved.done_with)
    if need > 0 and part.kind == REPEAT and getattr(args, "done_with", None):
        drops += copies_for_room({n: gb for n, gb in phone.sizes.items() if n not in drops}, need, [args.done_with], keep)
    if need > 0 and part.kind not in (GAP, REPEAT):
        done = week_done(schedule, dev, None if args.cells else getattr(args, "week_left", None))
        todo = {p.cells for p in payload_plan(schedule, dev, args, info)}
        groups = [models_of(done, dev) - models_of(todo, dev)]
        if part.kind in (HALF, RERUN) and dev.get("split"):
            groups.append(models_of([h["cells"] for h in dev["split"]], dev))
        rest = {n: gb for n, gb in phone.sizes.items() if n not in drops}
        drops += copies_for_room(rest, need, groups, keep)
        need = float("inf") if free is None else want - free
        if free is not None and sum(phone.sizes[n] for n in drops) < need:
            keep |= models_of(weekly_files(schedule, dev), dev)
            for n in sorted((n for n in phone.sizes if n not in drops and not of_models(n, keep)),
                            key=lambda n: -phone.sizes[n]):
                if sum(phone.sizes[x] for x in drops) >= need:
                    break
                drops.append(n)
    gone = sum(phone.sizes[n] for n in drops)
    have = "free space unknown" if free is None else f"free {free:.1f} GB" + (
        f" + {gone:.1f} GB of other copies that can go" if drops else "")
    if free is not None and free + gone < room:
        return PartState(NO_SPACE, f"{have}, it needs {room:.1f} GB ({words}): needs a human look at the device "
                         "storage", [], short=room - free - gone)
    if dfloor is not None:
        have += (f" less up to {adds:.1f} GB it adds ({words}) against the phone's floor {dev['free_floor_gib']:g} GiB "
                 f"= {dfloor:.1f} GB")
        if free is None or free + gone - adds < dfloor:
            return PartState(UNDER_FLOOR, have, [], short=None if free is None else dfloor + adds - free - gone)
    else:
        have += f", it needs {room:.1f} GB ({words})"
    return PartState(RUNS, have, drops)


def week_done(schedule, dev, left):
    """The cells files of a week's plan whose admitted session is there, from what is `left` of it (plan_left; None: all
    of it, or a sitting by hand of a week that is done: no file counts as done)."""
    if left is None:
        return set()
    split = [h["cells"] for h in dev.get("split") or []]
    todo = set(split) if left["set"] == "whole" else set(left["set"] or ())
    return (set(split) | {e["cells"] for e in dev.get("extra_cells") or []}) - todo - set(left["extras"])


def models_of(files, dev):
    """android_models_of several cells files."""
    return set().union(*(android_models_of(f, dev) for f in files))


def copies_for_room(sizes, need, groups, keep):
    """The entries of models/ (`sizes`: android_sizes) that go to free `need` GB: whole models with their caches, from the
    first of `groups` (sets of models, android_models_of) on, the largest of a group first, until it is enough; never
    one of the models `keep` (a cache alone goes when only its file is kept). All of them when they are not enough: the
    caller drops none then."""
    names, gone = [], 0.0
    for models in groups:
        packs = []
        for file in sorted({m.partition("@")[0] for m in models}):
            names_of = {m for m in models if m.partition("@")[0] == file} | ({file + "@"} if file in models else set())
            pack = [n for n in sorted(sizes) if of_models(n, names_of) and not of_models(n, keep)]
            packs.append((sum(sizes[n] for n in pack), pack))
        for gb, pack in sorted(packs, key=lambda p: -p[0]):
            if gone >= need:
                return names
            new = [n for n in pack if n not in names]
            names += new
            gone += sum(sizes[n] for n in new)
    return names


def kept_models(schedule, key, dev, args, part, later=(), now=None):
    """What no cleanup before `part` may take, as android_models_of names it: the run's own models and the anchors', the
    copies the evening step sent ahead for a run this firing has neither made nor given up, and, while the no-send window
    is open, those of every later run of the sitting (nothing could send them back)."""
    done = set(getattr(args, "skip_tonight", None) or ())
    keep = android_models_of(part.cells, dev) | android_models_of(schedule["anchors"], dev)
    for f, names in sent_ahead(key, now).items():
        # the copies of a gap run or a repeat are kept from others of their kind only: a run of the week may take their room
        if f not in done and (part.kind in (GAP, REPEAT) or not (gap_fill.is_list(f) or repeat_moved.is_list(f))):
            keep |= names
    if no_send_until(now) is not None:
        for p in later:
            if p.cells not in done:
                keep |= android_models_of(p.cells, dev)
    return keep


def part_states(schedule, key, dev, args, info, phone=None, now=None):
    """[(Part, PartState)] of every payload run of the sitting, in its order, as they read now."""
    plan = payload_plan(schedule, dev, args, info)
    return [(p, state_or_alone(schedule, key, dev, args, info, p, plan[i + 1:], phone, now)) for i, p in enumerate(plan)]


def copy_groups(cells_file, dev):
    """{the paths of its model files on the phone: [its lines]} of a list's rows but the anchor, in its order: what one copy carries."""
    out = {}
    for c, repo in part_rows(cells_file, dev):
        if not c["anchor"]:
            out.setdefault(frozenset(x.path for x in row_copies(c, repo)), []).append(c["line"])
    return out


def state_or_alone(schedule, key, dev, args, info, part, later=(), phone=None, now=None):
    """part_state of a run. Where the copies of a list of rows that are measured again cannot get onto the phone, it runs without
    those that keep it back: the rows that are due first, model file by model file, then what came along with them. A due row that
    stays out stays due (args.rerun_files); a retake sitting is judged as one, so there only what came along can stay out. With the
    phone not this sitting's yet, only for a copy that nothing may send now: the space can still change."""
    st = part_state(schedule, key, dev, args, info, part, later, phone, now)
    path = os.path.join(ROOT, part.cells)
    if (phone is None or st.word not in ((HELD_BACK, NO_SPACE, UNDER_FLOOR) if phone.mine else (HELD_BACK,))
            or not side_by_side.is_generated(path) or not os.path.exists(path)):
        return st
    groups, came = copy_groups(part.cells, dev), side_by_side.along(path)
    own = [ns for ns in groups.values() if not all(n in came for n in ns)]
    free = [ns for ns in groups.values() if ns not in own]
    due = (getattr(args, "rerun_files", None) or {}).get(part.cells)
    if not free and (due is None or len(own) < 2):
        return st
    company = {x.number: {y.number for y in mine} for others, mine, _ in side_by_side.companies(path, key) for x in others}
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    lines = text.splitlines()

    def only(kept):
        """part_state with these lines alone, None when none of them is due."""
        kept = {n for n in kept if n not in came or company.get(n, set()) & set(kept)}
        if not kept - set(came):
            return None
        side_by_side.leave_out(path, text, {n: "its copy cannot get onto the phone now, " + (
            "the row that is due runs without it" if n in came else "it stays due") for ns in groups.values() for n in ns if n not in kept})
        phone.forget(part.cells)
        rows = [r for r in due or [] if side_by_side.plain(r) in {side_by_side.plain(lines[n - 1]) for n in kept}]
        got = part_state(schedule, key, dev, args, info, part._replace(floor=rerun_floor(dev, [lines[n - 1] for n in kept])) if rows else part,
                         later, phone, now)
        return (got, kept, rows) if got.word == RUNS else None
    best = None
    # (twice: a row whose file this host lacks starts no list, and stays out of one that starts by itself)
    for ns in [*own, *own] if due is not None else [[n for g in own for n in g]]:
        if best is None or not best[1] >= set(ns):
            best = only((best[1] if best else set()) | set(ns)) or best
    for ns in free if best else []:
        best = only(best[1] | set(ns)) or best
    if best is not None:
        best = only(best[1])        # the list as it runs
    if best is None:
        side_by_side.leave_out(path, text, {})
        phone.forget(part.cells)
        return st
    if due is not None:
        args.rerun_files[part.cells] = best[2]
    log(f"{part.tag}: {st.why}: without {'; '.join(side_by_side.plain(lines[n - 1]) for ns in groups.values() for n in ns if n not in best[1])}, the others run")
    return best[0]


def make_room(schedule, key, dev, args, info, part, deadline, at, over=None, spare=0.0):
    """The seconds that a list of rows that are measured again saves without some of them, when it would end after `deadline` (or a
    night cannot hold it) and then ends in time; else 0. It starts at `at` with the anchor phase before it, or, in the middle of a
    night, it is `over` seconds too long by that night's own count. Only a list that compares something is made shorter. A row that cannot
    run at `at` (cannot_run) takes no room from one that can: it goes last, and a due row runs without it. In the list's order, as
    long as there is room: the due rows of the sets that have waited a night (a whole set, else one engine of it), the sets that
    have not (PATIENT), each whole, then what came along with the first. A due row that goes out stays due (args.rerun_files). A retake
    sitting is judged as one: all its due rows run or none, and it waits only for a partner that can run and while none of its sets has
    waited. The list and its due rows are then what runs tonight; they stay as they were when nothing helps."""
    path, due = os.path.join(ROOT, part.cells), (getattr(args, "rerun_files", None) or {}).get(part.cells)
    sets = side_by_side.companies(path, key)
    lacks = cannot_run(part.cells, dev, (info.get("side_build_missing") or {}).get(part.cells), at) if sets else set()
    waits = [patient for came, _, patient in sets if any(x.number not in lacks for x in came)]      # nobody waits for one that cannot run
    if not sets or due is None and all(waits) and (waits or not lacks):
        return 0.0

    def length():
        info.get("long", {}).pop(part.cells, None)
        s = planned_sitting(schedule, key, dev, args, info, deadline, start=at)
        anchor, need = first_need(s, part.cells, profile=getattr(args, "profile", False) and dev["platform"] == "android")
        return float("inf") if part.cells in info.get("long", {}) else need + (anchor if over is None else 0.0)
    whole = length()
    if over is not None and whole == float("inf"):
        return 0.0
    room = (deadline - at).total_seconds() - spare if over is None else whole - over
    if over is None and whole <= room:
        return 0.0
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    able, rest, kept, why = [], [], set(), {}
    without = []        # [(the due rows that can run, what they were to be compared with and cannot)]
    for came, own, patient in sets:     # what cannot run tonight takes no room from the rows that can: it goes last, and a due row runs without it
        now = [x for x in own if x.number not in lacks]
        if now:
            able.append(([x for x in came if x.number not in lacks], now, patient and due is not None))
            why.update({x.number: "it cannot run now, the row that is due runs without it" for x in came if x.number in lacks})
            without.append((now, [x for x in came if x.number in lacks]))
        if len(now) < len(own):
            rest.append(([] if now else came, [x for x in own if x.number in lacks], patient and due is not None))
    sets = able + rest
    for came, own, patient in sets:
        why.update({x.number: "no room tonight for all of its set, it waits for the next night" if patient else
                    "no room for it tonight, it stays due" for x in own})
        why.update({x.number: "no room tonight for all of its set, it waits for the next night" if patient else
                    "no room for it tonight, and the row that is due has waited a night: that one runs alone" for x in came})

    def add(rows):
        """Whether these run tonight too."""
        more = kept | {x.number for x in rows}
        side_by_side.leave_out(path, text, {n: w for n, w in why.items() if n not in more})
        if length() > room:
            return False
        kept.update(more)
        return True
    if due is None:
        add([x for _, own, _ in sets for x in own])
    else:
        for _, own, patient in sets:
            if not patient and not add(own):
                for engine in dict.fromkeys(x.engine for x in own):
                    add([x for x in own if x.engine == engine]) if len({x.engine for x in own}) > 1 else None
        for came, own, patient in sets:
            if patient:
                add([*came, *own])
    for came, own, patient in sets if kept else ():
        if came and not patient and all(x.number in kept for x in own):
            add(came)
    side_by_side.leave_out(path, text, {n: w for n, w in why.items() if n not in kept} if kept else {})
    now_long = length()     # info has the plan's word on what runs again
    if not kept:
        return 0.0
    said = []
    for came, own, patient in sets:
        lines, runs = sorted([*came, *own], key=lambda x: x.number), [x for x in own if x.number in kept]
        if all(x.number in kept for x in lines):
            continue
        name = side_by_side.words_of(lines) if len({x.engine for x in lines}) > 1 else "; ".join(x.text for x in lines)
        said.append(f"{name} " + ("waits for the next night" if patient else "stays due" if not runs else "has waited a night: " + (
            "what is due runs alone" if len(runs) == len(own) else f"{' and '.join(dict.fromkeys(x.engine for x in runs))} runs alone, the rest stays due")))
    if due is not None:
        rows = {side_by_side.plain(x.text) for _, own, _ in sets for x in own if x.number in kept}
        args.rerun_files[part.cells] = [r for r in due if side_by_side.plain(r) in rows]
    gone = [side_by_side.plain(x.text) for now, rows in without if any(o.number in kept for o in now) for x in rows]
    if gone:
        log(f"left out of {part.cells}: it cannot run now, the row that is due runs without it: {'; '.join(gone)}")
    if said:
        log(f"{part.tag}: no room tonight for the whole list: {'; '.join(said)}")
    return whole - now_long


def only_came(cells_file, dev):
    """[the paths of its model files] of the rows that only came along in a list of rows that are measured again, for each file that
    no due row of the list needs."""
    came = side_by_side.along(os.path.join(ROOT, cells_file))
    groups = copy_groups(cells_file, dev) if came else {}
    due = set().union(*(k for k, ns in groups.items() if not all(n in came for n in ns)))
    return [k for k in groups if k and not k & due]


def step_aside(cells_file, dev, phone, why, bad=()):
    """Before the evening gives a list of rows that are measured again no copy at all: rows go out of it, and whether some went. Those that
    need a copy of `bad` (paths), or without it those of the one model file that has the most left to send; what only came along
    first, then a due row's, as long as another due row stays. The list says it in a comment, and the evening's log once
    (side_by_side.left_out). The night writes the list anew and asks for itself (state_or_alone)."""
    path = os.path.join(ROOT, cells_file)
    if not side_by_side.is_generated(path) or not os.path.exists(path):
        return False
    groups, came = copy_groups(cells_file, dev), side_by_side.along(path)
    lacks = [c for c, _ in phone.lacks(cells_file) or []]
    sizes, nowhere = {c.path: send_bytes(c) for c in lacks if c.local}, {c.path for c in lacks if not c.local}
    own = [k for k, ns in groups.items() if not all(n in came for n in ns)]
    free = [k for k in groups if k not in own]
    # a row whose file is not to be had stays out by itself (host_lacks), but counts for the room: it goes first
    dead = [k for k in own if k & nowhere]
    own = [k for k in own if k not in dead]
    if len(own) < 2 or os.path.basename(path).startswith("retake-"):       # a retake sitting is judged as one
        dead, own = dead if own else [], []
    if not bad and dead:
        go = dead
    elif bad:
        go = [k for k in free if k & set(bad)] or [k for k in own if k & set(bad)]
        go = go if len(go) < len(own) or go and go[0] in free else []
    else:
        go = sorted(free or own, key=lambda k: sum(sizes.get(f, 0) for f in k))[-1:]
    lines = {n for k in go for n in groups[k]}
    if not lines:
        return False
    with open(path, encoding="utf-8") as fh:
        text = fh.read().splitlines()
    rows = [text[n - 1] for n in sorted(lines)] + side_by_side.idle(path, lines, device_key_of(dev))[1]
    side_by_side.take_out(path, rows, why)
    phone.forget(cells_file)
    return True


def late_parts(s, states, args, dev, deadline, now, spare=0.0):
    """{cells: why} of the runs that would not end by `deadline` when each came right after the anchor phase, for info "late":
    a run that is whole or not at all gives the time that is left to a shorter one after it. {} when none of them would
    end in time: then the first one says so (window_test, line_room). `spare`: seconds more that must be left."""
    late, fits = {}, False
    for p, st in states:
        if st.word == RUNS:
            anchor_s, need = first_need(s, p.cells, profile=getattr(args, "profile", False) and dev["platform"] == "android")
            end = now + datetime.timedelta(seconds=anchor_s + need)
            if end + datetime.timedelta(seconds=spare) > deadline:
                late[p.cells] = (f"release_by {deadline:%F %H:%M}: the anchor phase and {p.tag} (~{hold_eta.fmt_span(need)}) "
                                 f"would end {end:%H:%M}; a shorter run after it goes first")
            else:
                fits = True
    return late if fits else {}


def first_part(states, final=True):
    """The run a sitting makes first: the first that can start; None when none can. Not `final` (the phone is not the
    sitting's yet): with none, the first that only lacks space, which the job that has the phone may give back."""
    for words in ((RUNS,),) if final else ((RUNS,), (NO_SPACE, UNDER_FLOOR)):
        part = next((p for p, s in states if s.word in words), None)
        if part is not None:
            return part
    return None


def first_part_gate(schedule, key, dev, args, info, dry):
    """Before the anchor phase of an Android sitting (§13), with every hold of the phone taken -> the Part it will run
    first (None: a dry run in which none could). The runs that cannot start as the phone reads now go into info not_now:
    the release estimate counts none of them (sitting_runs). NoSend when the anchors' model copies cannot be there for
    the anchor phase; with no run that can start, FloorShort (the phone's space kept one out: a person looks) or NoSend
    (all of them wait for a send): the anchor phase never runs for nothing. The side builds are asked again too: with the
    phone held their files are read, so a run whose build differs from its pin is skipped, as without one."""
    if not dry:
        files = [p.cells for p in payload_plan(schedule, dev, args, info)]
        # the phone's own builds too; when it did not answer, the runner's own look at each row decides
        own = flat_missing(schedule, dev, files, [b for b in flat_builds(dev["serial"], schedule, dev) if flat_other(*b[1:])])
        note_builds(info, android_side_builds_missing(dev["serial"], files, mine=True, dev=dev), dev)
        info["side_build_missing"].update(own)
    phone = PhoneNow(dev, mine=not dry, free=info.get("free_gb") if dry else None)
    why = send_block(key, phone, schedule["anchors"])
    if why:
        raise NoSend(f"the anchors: {why}: nothing started")
    states = part_states(schedule, key, dev, args, info, phone)
    first = first_part(states)
    if first is not None:
        info["not_now"] = {p.cells for p, s in states if s.word != RUNS}
        return first
    said = "; ".join(f"{p.tag}: {s.why}" for p, s in states if s.word != SKIPPED) or "every run was made or skipped tonight"
    if dry:
        log(f"no part left to run now: {said} [dry-run: the plan goes on as if one could]")
        return None
    words = {s.word for _, s in states}
    kind = (FloorShort if words & {NO_SPACE, UNDER_FLOOR} else NoSend if HELD_BACK in words else
            TooLate if words & {TOO_LONG, TOO_LATE} else NotReady)
    raise kind(f"no part left to run now: {said}: nothing started")


def sitting_runs(schedule, dev, args, info):
    """The runs a sitting makes once it holds the device, in order, for the release estimate and the start tests
    (scripts/hold_eta.py) -> [(kind, cells file, tag)]: the anchor phase, then its payload runs (payload_plan) less a
    file whose side build preflight found missing, those that cannot start as the phone reads with every hold taken
    (first_part_gate, info not_now), those too long for tonight (info long) and those this firing has made or given up
    (args.skip_tonight), a retake file followed by its profile pair."""
    out = ({f for f, tools in info.get("side_build_missing", {}).items() if nothing_left(f, dev, tools)}
           | set(info.get("not_now", ())) | set(info.get("long", ()))
           | set(getattr(args, "skip_tonight", None) or ()))
    runs = [("matrix", schedule["anchors"], "anchor")]
    for p in payload_plan(schedule, dev, args, info):
        if p.cells in out:
            continue
        runs.append(("matrix", p.cells, RERUN_TAG if p.kind == RERUN else p.tag))
        if p.kind != RERUN and getattr(args, "profile", False) and dev["platform"] == "android":
            runs.append(("profile", p.cells, "profile"))
    return runs


def run_keys(schedule, dev, args, info):
    """The runs a sitting may make ("<kind>|<cells>", hold_eta.Stage.key), the storage halves included on a device
    that has them: the lengths hold_eta.history looks for in older logs when the newest have none (history `want`)."""
    keys = {f"{k}|{c}" for k, c, _ in sitting_runs(schedule, dev, args, info)}
    if dev.get("split"):
        keys |= {f"{k}|{c}" for k, c, _ in sitting_runs(schedule, dev, args, dict(info, window_halves=True))}
    return keys


def forms_there(key, dev):
    """The engines' caches on the phone, as its records and logs say (hold_eta.built_forms). night_report.known_now puts its own in the
    place of this one: read once for all the nights it asks for."""
    return hold_eta.built_forms(load_rows(), dev["identifier"], hold_eta.files_gone(LOG_DIR, key))


def planned_sitting(schedule, key, dev, args, info, deadline=None, send=True, start=None):
    """hold_eta.Sitting of the runs a sitting makes (sitting_runs), each with its length: measured where the job logs
    have one, with the time its missing model copies take to send (`send`; not for a night whose copies are sent
    ahead). With a `deadline` it also says which lists are too long to start by it (long_lists): neither a whole night nor
    the time from `start` (default now) holds them. They go into info "long" with the reason, for part_state, and the one
    that starts once more goes first (info "again", for payload_plan). A --cells file is a person's or a retake's: never.
    The lines of a newer release that a run leaves out (beside_out) take no time, and a list that is too long because of them
    runs without them (beside_too_long), as does one whose turn it is not or whose lines cost the week a list
    (beside_rotation)."""
    for name in ("beside_rest", "beside_order") if deadline is not None and not args.cells else ():
        info.pop(name, None)        # asked anew below
    gap = getattr(args, "gap", None) or {}
    # a gap run's list is a new one every night: no older log has it (`history`: read before, by the caller)
    lengths = gap.get("history") or hold_eta.history(LOG_DIR, key, want=None if gap else run_keys(schedule, dev, args, info))
    if gap:
        lengths = copy.deepcopy(lengths)    # its estimates are its own: no run of the week is counted with them
    for label, seconds in (gap.get("launches") or {}).items():
        lengths["launches"].setdefault(label, [seconds])    # a row this phone never ran: gap_fill's estimate
    if dev["platform"] == "android":
        lengths["forms"] = forms_there(key, dev)
    # the device's expected_hours is the weekly set's (a part's, on a device whose set is in parts):
    # a --cells sitting (a retake) is not shared it
    budget = None if args.cells else part_budget(dev, getattr(args, "part_entry", None))
    runs = sitting_runs(schedule, dev, args, info)
    before, used = getattr(args, "beside_out", None), None
    if before is None and dev["platform"] == "android" and any(
            hold_eta.releases_beside(os.path.join(ROOT, cells), key) for _, cells, _ in runs):
        before, used = beside_out_before(key, start), beside_used(key, start)   # a plan that no sitting of this process made
    stages = hold_eta.plan_stages(runs, dev, key, lengths, platform_token=PLATFORM_TOKEN[dev["platform"]],
                                  budget_s=budget, out=lambda cells: {**beside_out(args, info, cells, dev, used=used), **(before or {})})
    s = hold_eta.Sitting(stages, lengths, deadline=deadline, send=send_seconds(key, dev, runs) if send else {})
    if deadline is not None and not args.cells:
        left = (deadline - (start or datetime.datetime.now())).total_seconds() - s.start_length(s.stages[0]) - hold_eta.GATE_RESERVE_S
        ran = set(getattr(args, "skip_tonight", None) or ()) - set(getattr(args, "nights_before", None) or ())
        night = whole_night(schedule, key, dev, s)      # None: what is left of this one says nothing of a whole one
        night = None if night is None else max(night, left)
        beside_too_long(s, night, info)
        info.setdefault("long", {}).update(long_lists(s, night, not ran, (start or datetime.datetime.now()).date()))
        info.update({"again": st.cells for st in s.stages if st.again})
        beside_rotation(schedule, key, dev, args, info, [s], None if night is None else night + hold_eta.GATE_RESERVE_S,
                        left + hold_eta.GATE_RESERVE_S, deadline, before)
    return s


def half_limit(dev, plan):
    """Seconds a storage half or the whole set of `dev` may take: the device's timeout_hours, shared by those of `plan`."""
    return float(dev.get("timeout_hours", 6)) * 3600 / max(sum(p.kind in (HALF, WHOLE) for p in plan), 1)


def list_env(dev, cells_file):
    """What the entry of a list adds to the environment of its runs (`env`), wherever the device names the list: a half of the
    set, a part, an extra file, or a monthly list that is started by hand (--cells)."""
    return next((e["env"] for f in LIST_FIELDS for e in dev.get(f) or []
                 if e.get("env") and cells_key(e["cells"]) == cells_key(cells_file)), {})


def list_limit(dev, part, plan):
    """Seconds the run `part` of `plan` may take before run_matrix ends it: an extra file has its entry's timeout_hours (one
    hour without), every other run a half's."""
    if part.kind != EXTRA:
        return half_limit(dev, plan)
    return float(next(e for e in dev["extra_cells"] if e["cells"] == part.cells).get("timeout_hours", 1)) * 3600


# a run's limit holds its length and this share more; a list with less is named the evening before (night_runs)
LIMIT_SHARE = 1.15


def first_need(sitting, cells_file, profile=False):
    """(seconds, seconds): the anchor phase of `sitting`, and its payload run `cells_file` (0.0: it has no such run) as
    the first after it, with the retake profile pair that follows. The runs planned before it do not count: they are
    not made (part_state)."""
    before = [st for st in sitting.stages[1:] if st.kind == "matrix" and not st.skipped]
    before = before[:next((i for i, st in enumerate(before) if st.cells == cells_file), 0)]
    for st in before:
        st.skipped = True
    try:
        need, _ = run_start_test(sitting, cells_file, datetime.datetime.now(), profile=profile)
        return sitting.start_length(sitting.stages[0]), need or 0.0
    finally:
        for st in before:
            st.skipped = False


def pinned_need(sitting, cells_file, profile=False):
    """first_need() of a run without its lines of newer releases: where they do not fit, it runs its pinned rows (beside_rotation)."""
    if one_version(cells_file):
        return first_need(sitting, cells_file, profile=profile)
    mine = [st for st in sitting.stages[1:] if st.cells == cells_file and st.rows is not None]
    kept = [st.rows for st in mine]
    for st in mine:
        st.rows = [r for r in st.rows if not r.beside]
    try:
        return first_need(sitting, cells_file, profile=profile)
    finally:
        for st, rows in zip(mine, kept):
            st.rows = rows


def release_estimate(schedule, key, dev, args, info, hold, dry, deadline=None):
    """The sitting's hold release estimate (scripts/hold_eta.py, docs/dashboard-recurring-job-v1.md
    §10) -> a hold_eta.HoldNote that keeps expected_release / release_basis / release_updated in the
    hold as the sitting moves, or None. The job writes only into a hold it took itself, never a
    keeper's (--hold-held-by); a dry run logs what the hold would read and writes nothing. A retake
    sitting the weekly set follows says so in the basis (that set takes a new hold). With the device's
    release_by (`deadline`, §11) the time ends with the runs expected to end by then. Nothing here
    stops a sitting: a failure is one WARN line and no estimate."""
    try:
        now = datetime.datetime.now()
        sitting = planned_sitting(schedule, key, dev, args, info, deadline)
        then = None
        if getattr(args, "weekly_follows", False):
            wargs = argparse.Namespace(**dict(vars(args), cells=None, profile=False))
            wargs.part_entry = sitting_part(schedule, key, dev, wargs)[0]
            wargs.week_left = sitting_left(schedule, key, dev, wargs)
            weekly = planned_sitting(schedule, key, dev, wargs, info, deadline, send=False)
            # from when this sitting is expected to end: the weekly set's runs meet release_by from there
            mine, _ = sitting.estimate(now)
            weta, _ = weekly.estimate(mine)
            then = (f"then the weekly set as its own sitting (a new hold), "
                    f"~{hold_eta.fmt_span((weta - mine).total_seconds())}")
        if dry or not hold or not _LOG:
            if dry:
                eta, basis = sitting.estimate(now)
                log(f"  the hold would read expected_release {eta.strftime(hold_eta.RELEASE_FMT)} "
                    f"({basis}{'; ' + then if then else ''}) [dry-run]")
            return None
        _LOG.flush()
        note = hold_eta.HoldNote(hold.path, os.getpid(), sitting, _LOG.name, os.path.getsize(_LOG.name),
                                 warn=log, then=then)
        note.update(force=True)
        return note
    except Exception as e:  # noqa: BLE001 — the estimate never stops a sitting
        log(f"WARN hold release estimate off for this sitting: {type(e).__name__}: {e}")
        return None


def run_start_test(sitting, cells_file, at, profile=False):
    """(seconds the run of `cells_file` is taken to need, the time it would end) when it starts at `at`, for
    the release_by test: hold_eta.Sitting.start_length of its stage (the launches its rows owe, or the newest
    length of its rounds on record when longer, with the CPU-cap allowance after a payload run; not the gate's
    re-runs, which the runner starts only when they end by BENCH_GATE_DEADLINE), with the retake profile pair
    that follows it; (None, None) when the sitting has no such stage."""
    st = next((s for s in sitting.stages if s.kind == "matrix" and s.cells == cells_file
               and s.start is None and not s.skipped), None)
    if st is None:
        return None, None
    own = sitting.own_lengths()
    need = sitting.start_length(st, own)
    if profile:
        need += sum(sitting.start_length(p, own) for p in sitting.stages
                    if p.kind == "profile" and p.cells == cells_file and p.start is None)
    return need, at + datetime.timedelta(seconds=need)


def run_limit(schedule, key, dev, args, info, cells_file, seconds):
    """The time limit of the run of `cells_file`: `seconds` is what schedule.json gives its pinned rows, and the lines of a
    newer release in it raise that as they lengthen the run (hold_eta.Sitting.beside_growth)."""
    if dev["platform"] != "android" or not hold_eta.releases_beside(os.path.join(ROOT, cells_file), key):
        return seconds
    s = planned_sitting(schedule, key, dev, args, info, send=False)
    st = next((st for st in s.stages if st.kind == "matrix" and st.cells == cells_file), None)
    return seconds if st is None else seconds * s.beside_growth(st)


def whole_night(schedule, key, dev, sitting):
    """Seconds a whole night of a phone has for one list: from its firing's time (the earliest one counted from its
    release_by back) to release_by, less the anchor phase of `sitting` (planned_sitting) and GATE_RESERVE_S. None: no
    release_by or no firing, so no night ends."""
    times = slot_times(schedule, key) or slot_times(schedule)
    if not dev.get("release_by") or not times:
        return None
    end = datetime.datetime(2000, 1, 2)     # any day: the span is asked for
    spans = [(release_deadline(dev, end.replace(hour=int(t[:2]), minute=int(t[3:5]))) - end.replace(
        hour=int(t[:2]), minute=int(t[3:5]))).total_seconds() for t in times]
    return max(spans) - sitting.start_length(sitting.stages[0]) - hold_eta.GATE_RESERVE_S


def long_list(sitting, stage, night):
    """Whether a list (`stage`, a payload run of `sitting`: planned_sitting) is too long for a night of `night` seconds
    (whole_night) -> None (a night holds it by its newest length, or no night ends), "again" or "waits". The one answer
    to that question. "again": its newest run was too long (the clock stopped it, or it took more than a night) and nothing
    else is: by the median of its newest three a night holds it, so it starts once more, as the first list of a night.
    "waits": too long twice running, or too long by its median too. It does not start until the list is
    split; a run by hand (--cells) does not ask. Neither the send of its files nor a wait behind another list counts.
    A run that was stopped with lines of a newer release in it says nothing of the pinned rows alone (`stage` without them)."""
    if night is None:
        return None
    lines = any(r.beside for r in stage.rows or ())
    stopped = (sitting.hist.get("stopped" if lines else "stopped_alone") or {}).get(stage.key, 0)
    lengths = sitting.run_lengths(stage)
    slow = [True] * stopped + [s > night for s in lengths]      # newest first: a stopped run is newer than every whole one
    if not slow[0]:
        return None
    return "waits" if slow[1:2] == [True] or statistics.median(lengths[:3]) > night else "again"


def beside_too_long(sitting, night, info):
    """The lines of a newer release never cost the pinned rows their list: one that is too long for a night (long_list) with
    them runs without them, by this plan and by the runner (info "beside_no_time", for beside_out), unless its pinned rows
    alone make it wait."""
    for st in sitting.stages[1:]:
        rows, builds = st.rows, sorted({r.beside for r in st.rows or () if r.beside})
        if st.kind != "matrix" or not builds or one_version(st.cells) or not long_list(sitting, st, night):
            continue
        st.rows = [r for r in rows if not r.beside]
        if long_list(sitting, st, night) == "waits":
            st.rows = rows      # too long by its pinned rows
        else:
            info.setdefault("beside_no_time", {})[st.cells] = builds


def beside_lines(cells_file, dev):
    """{newer release: its lines beside the pinned ones in a cells file, on this phone}. A line is what it measures, so the same
    one in two lists is equal. {} for a file that is gone."""
    out = collections.defaultdict(set)
    try:
        for c, _ in part_rows(cells_file, dev):
            if c["opts"].get("beside"):
                out[c["opts"]["beside"]].add((c["runtime"], c["model_id"], c["task"], tuple(sorted((k, str(v)) for k, v in c["opts"].items()))))
    except (OSError, ValueError, KeyError):
        return {}
    return dict(out)


def beside_turns_had(schedule, key, dev, known=None):
    """{cells file: {newer release: how often it had its try in all its lines there}} of every list of the phone's week that has
    lines of one beside the pinned rows: in how many admitted sessions (load_session_gate), and of whichever list, so that lines
    that a list of its own measured by day need no turn at night."""
    halves = [h["cells"] for h in dev.get("split") or []]
    whole = schedule.get("cells")
    main = halves + ([whole] if whole else [])
    weekly = [*main, *(e["cells"] for e in dev.get("extra_cells") or [])]
    lines = {f: beside_lines(f, dev) for f in weekly}
    if not any(lines.values()):
        return {}

    def build(line):
        return beside_guard.build_of(dict(runtime=line[0], opts=dict(line[3])))

    had = collections.Counter()
    known = known or dict(rows=load_rows(), admitted=load_admission(), skip=regression_watch.retake_sitting_dirs(ROOT),
                          session_cells=load_session_cells(), session_gate=load_session_gate())
    cells, gate = known["session_cells"], known["session_gate"]
    for _, camp in device_sessions({"devices": {key: dev}}, known["rows"], known["admitted"], known["skip"])[key]:
        run, f = gate.get(camp) or {}, cells.get(camp)
        releases = run.get("releases", [])
        partial = run.get("partial_builds", {})
        if not releases and not partial:
            continue
        files = main if f in (whole, None) else [f]
        for x in files:
            if x not in lines:
                lines[x] = beside_lines(x, dev)
        had.update({line for x in files for tag, group in lines[x].items() for line in group
                    if tag in releases or tag in partial and build(line) not in partial[tag]})
    turns = {}
    for f in weekly:
        for tag, group in lines[f].items():
            counts = turns.setdefault(f, {})
            counts[tag] = min(had[line] for line in group)
            # When only one build fit, the next turn belongs to the one that waited.
            builds = {build(line) for line in group}
            if len(builds) > 1:
                for name in builds:
                    counts[name] = min(had[line] for line in group if build(line) == name)
    return turns


def beside_space(schedule, dev, files, info):
    """(whether the phone has room for the files of its whole week at once, {those of `files` it has no room for with the lines
    of newer releases even when every other run's copies are gone: the GB it lacks}, the same of those it has none for without
    them either). A phone that cannot be read has room."""
    phone, floors = PhoneNow(dev, free=info.get("free_gb")), {e["cells"]: float(e.get("min_free_gb", 0)) for e in (
        *(dev.get("split") or []), *(dev.get("extra_cells") or []))}
    if phone.free is None or not phone.sizes:
        return True, {}, {}
    floor, out = free_floor_gb(dev) or 0.0, ({}, {})
    for f in files:
        keep = android_models_of(f, dev) | android_models_of(schedule["anchors"], dev)
        most = phone.free + sum(gb for n, gb in phone.sizes.items() if not of_models(n, keep))
        for bad, without in zip(out, ((), {beside_guard.build_of(c) for c, _ in part_rows(f, dev) if c["opts"].get("beside")})):
            room, adds, _ = part_takes(schedule, dev, Part(f, floors.get(f, 0.0), "", EXTRA), phone, without)
            if most < max(room, adds + floor):
                bad[f] = max(room, adds + floor) - most
    every = [f for f in weekly_files(schedule, dev) if os.path.exists(os.path.join(ROOT, f))]
    return phone.free + sum(phone.sizes.values()) >= floor + files_footprint(every[0], dev, *every[1:]), *out


def beside_rotation(*a, **k):
    """rotation_of(); an error in it leaves the lines as they were last settled, and costs no list its night."""
    try:
        rotation_of(*a, **k)
    except Exception as e:  # noqa: BLE001 — see above
        log(f"WARN the turns of the lines beside were not settled: {type(e).__name__}: {one_line(e)}")


def rotation_of(schedule, key, dev, args, info, sittings, night, left, deadline, before=None, ran=None, gone=(), current=None):
    """Which runs left of the week go without lines of a newer release tonight (scripts/beside_turns.py), into info
    "beside_rest" {cells file: {build: cause}} for beside_out; the stages of `sittings` (hold_eta.Sitting, the first one is
    measured) then count the rows that stay. When the lists that owe a release numbers cannot go first (release_first) without
    costing the week a list, they do not (info "beside_order", for payload_plan). `night`: the seconds a whole night has for
    lists after its anchor phase, `left`: those this one has. `before`: the builds left out for what they did earlier. `ran`:
    asked by a sitting before each of its runs, whose order stands: the lists that ran in it, on the phone tonight already, so
    they take none of the time that is left. `gone`: the lists the evening step could not send the files of."""
    if dev["platform"] != "android" or args.cells or deadline is None or night is None:
        return
    s, before = sittings[0], before if before is not None else getattr(args, "beside_out", None) or {}
    weekly = {e["cells"] for e in (*(dev.get("split") or []), *(dev.get("extra_cells") or []))}
    weekly.add(schedule.get("cells"))
    # a list that this night passed over (its files are not there yet) has its run later in the week: it keeps its turn and its time
    over = {*info.get("long", ()), *(ran or ())}
    stages = {st.cells: st for st in s.stages[1:] if st.kind == "matrix" and st.start is None and st.cells not in over}
    passed = {f for f, st in stages.items() if st.skipped}
    tags = {f: {beside_guard.build_of(c): c["opts"]["beside"] for c, _ in part_rows(f, dev) if c["opts"].get("beside")}
            for f in stages if f in weekly and not one_version(f)}
    if not any(tags.values()):
        return
    # Match the builds in part_rows: a phone can run a different file of the same release.
    rows = {f: hold_eta.stage_rows(os.path.join(ROOT, f), "android", key,
                                   {**beside_out(args, dict(info, beside_rest={}), f, dev), **before}, dev.get("identifier"))
            if tags.get(f) else st.rows for f, st in stages.items()}
    had = getattr(args, "beside_turns", None)
    had = beside_turns_had(schedule, key, dev) if had is None else had
    if "beside_space" not in info:
        info["beside_space"] = beside_space(schedule, dev, [f for f in tags if tags[f]], info)
    roomy, tight, never = info["beside_space"]
    here = {f for f in stages if f not in gone} if gone else None
    if no_send_until() is not None:
        if "beside_here" not in info:
            phone = PhoneNow(dev, free=info.get("free_gb"))
            info["beside_here"] = {f for f in stages if not send_block(key, phone, f)}
        here = info["beside_here"]
    here = (stages.keys() if here is None else here) - passed if passed else here
    sizes = {}

    def length(f, out):
        out = frozenset(out)
        if (f, out) not in sizes:
            st = stages[f]
            kept, st.rows, st.skipped = (st.rows, st.skipped), None if rows[f] is None else [r for r in rows[f] if r.beside not in out], False
            try:
                sizes[f, out] = first_need(s, f)[1]
            finally:
                st.rows, st.skipped = kept
        return sizes[f, out]
    tight = {f: tags.get(f, {}) for f in tight}

    def counts(f):
        turns = had.get(f, {})
        return {r.beside: turns.get(r.beside, turns.get(tags[f][r.beside], 0))
                for r in rows[f] or () if r.beside and f in tags}

    lists = [(f, {} if f in tight else counts(f)) for f in stages if f not in never]
    # a list that has this night because it waited (release_first) goes first for its own sake
    stands = ran is not None or (not roomy and (getattr(args, "week_left", None) or {}).get("moved"))
    plan = [f for f, _ in lists] if stands else [p.cells for p in payload_plan(schedule, dev, args, dict(info, beside_order="usual"))]
    # Where the files of the whole week do not fit, each night by itself keeps the lists it holds without the lines.
    nights = beside_turns.Nights(left, night, 6 - deadline.weekday(), hold_eta.GATE_RESERVE_S, hold_eta.CAP_WAIT_S, here,
                                 bool(ran), not roomy, {b: tag for builds in tags.values() for b, tag in builds.items()})
    usual = sorted(lists, key=lambda x: plan.index(x[0]) if x[0] in plan else -1)

    def pinned(f):
        return length(f, tags.get(f, {}))

    def allow(f):
        return pinned(f) * (1 if hold_eta.ran_so(s.hist, stages[f]) else hold_eta.NOT_RUN_YET)

    order, out = beside_turns.week(lists, usual, lambda f, out: length(f, set(tight.get(f, {})) | out), nights)
    if ran is None and order != [f for f, _ in lists]:
        info["beside_order"] = "usual"
        for x in sittings:
            x.stages[1:] = sorted(x.stages[1:], key=lambda st: order.index(st.cells) if st.cells in order else -1)
    causes = {beside_turns.TURN: beside_guard.NO_TURN, beside_turns.TIME: beside_guard.NO_WEEK}
    info["beside_rest"] = {f: rest for f in stages if (rest := {
        b: beside_guard.NO_ROOM if f in tight else causes[out[f][b]] for b in tags.get(f, {}) if f in tight or b in out.get(f, {})})}
    for st in [st for x in sittings for st in x.stages[1:]]:
        if st.kind == "matrix" and tags.get(st.cells) and st.start is None:
            st.rows = [r for r in rows[st.cells] if r.beside not in info["beside_rest"].get(st.cells, {})]

    if tags.get(current) and current in order and any(r.beside for r in stages[current].rows or ()):
        new = beside_turns.first_numbers(lists, nights)
        keep = beside_turns.keep([current, *(f for f in order if f != current)], pinned, nights,
                                 lambda f: pinned(f) if f == current else allow(f),
                                 first_numbers=any((current, r.beside) in new for r in stages[current].rows),
                                 planned=length(current, info["beside_rest"].get(current, {})))
        st, own = stages[current], s.own_lengths()
        launches = {r.label: s.length((r.label, 1), own, st) for r in st.rows if not r.anchor}
        if not hold_eta.ran_so(s.hist, st) and not any(s.hist["launches"].get(f"{label}|1") for label in launches):
            # With no measured launch to go by, allow for the whole entry, including its expected hours.
            counted = sum(launches[r.label] * r.runs for r in st.rows if not r.anchor)
            scale = hold_eta.NOT_RUN_YET * max(1, s.run_lengths(st, own)[0] / counted)
            launches = {label: seconds * scale for label, seconds in launches.items()}
        info["beside_end"] = (deadline.timestamp() - keep, launches)


def long_lists(sitting, night, first, day=None):
    """{cells file: why}: the payload runs of `sitting` that do not start tonight because of their length (long_list). Of
    those that start once more, one does: with nothing run yet tonight (`first`) the first of them is marked (Stage.again)
    and goes before every other run. One whose limit ended it on the same `day` waits for the next night: the day's second
    firing has less time than the run that was ended."""
    out, ended = {}, sitting.hist.get("ended") or {}
    for st in [st for st in sitting.stages[1:] if st.kind == "matrix"]:
        word = long_list(sitting, st, night)
        if word == "again" and first and ended.get(st.key, "") != str(day):
            st.again, first = True, False
            sitting.stages.insert(1, sitting.stages.pop(sitting.stages.index(st)))
        elif word:
            last = sitting.run_lengths(st)[0]
            whole = (sitting.hist.get("rounds") or {}).get(st.key)      # none: `last` is the plan's estimate
            took = f"~{hold_eta.fmt_span(last)}, a night has {hold_eta.fmt_span(night)}" if last > night else \
                f"its time limit ended it, {f'its last whole run took ~{hold_eta.fmt_span(last)}' if whole else 'no whole run of it is on record'}"
            out[st.cells] = (f"too long for a night ({took}): it waits, the next step is to split the list" if word == "waits"
                             else f"too long last time ({took}): once more as the first list of a night")
    return out


def window_plan(schedule, key, dev, args, info, deadline, now=None):
    """Before the hold, a sitting of a device with a release_by (`deadline`, release_deadline) -> the
    hold_eta.Sitting of its runs, which the cut between runs reads where the hold's own estimate is not
    kept (a dry run, a failed estimate). The whole set gives way to the storage halves (info window_halves)
    when it would end past the deadline after the anchor phase and the device has halves: the same rows,
    one session each, so a sitting can stop between them. Then the start test (window_test) of the first run
    that can start as the device reads now (first_part), which info first_part names."""
    now = now or datetime.datetime.now()
    s = planned_sitting(schedule, key, dev, args, info, deadline)
    after_anchor = now + datetime.timedelta(seconds=s.start_length(s.stages[0]))
    whole = next((st for st in s.stages[1:] if st.kind == "matrix" and st.cells == schedule["cells"]), None)
    if whole is not None and phase_b_halves(dev, args, dict(info, window_halves=True)):
        # the set starts after the runs before it (a rerun run)
        at = after_anchor + datetime.timedelta(seconds=sum(
            s.start_length(st) for st in s.stages[1:s.stages.index(whole)] if st.kind == "matrix"))
        need, end = run_start_test(s, whole.cells, at)
        if end > deadline:
            info["window_halves"] = True
            log(f"release_by {deadline:%F %H:%M}: the whole set (~{hold_eta.fmt_span(need)}) would end "
                f"{end:%H:%M} after the anchor phase — running its storage halves instead (the same rows, one "
                "session each, so the sitting can stop between them)")
            s = planned_sitting(schedule, key, dev, args, info, deadline)
    phone = PhoneNow(dev, free=info.get("free_gb")) if dev["platform"] == "android" else None
    states = part_states(schedule, key, dev, args, info, phone)
    if any([make_room(schedule, key, dev, args, info, p, deadline, now) for p, st in states if st.word in (RUNS, TOO_LONG)]):
        s = planned_sitting(schedule, key, dev, args, info, deadline)
        states = part_states(schedule, key, dev, args, info, phone)
    info["late"] = late_parts(s, states, args, dev, deadline, now)
    first = first_part([(p, st) for p, st in states if p.cells not in info["late"]], final=False)
    long = [f"{p.tag}: {st.why}" for p, st in states if st.word == TOO_LONG]
    if first is None and long:
        raise TooLate(f"no list left that a night holds: {'; '.join(long)}: nothing started")
    info["first_part"] = first.cells if first is not None else None
    if first is not None:
        window_test(s, first, dev, args, deadline, now)
    return s


def window_test(s, first, dev, args, deadline, now=None):
    """TooLate when the anchor phase and the sitting's first payload run (`first`, a Part) would not end by the device's
    release_by: nothing runs (docs/dashboard-recurring-job-v1.md §11)."""
    now = now or datetime.datetime.now()
    anchor_s, need = first_need(s, first.cells, profile=getattr(args, "profile", False) and dev["platform"] == "android")
    end = now + datetime.timedelta(seconds=anchor_s + need)
    if end > deadline:
        raise TooLate(f"release_by {deadline:%F %H:%M}: the anchor phase (~{hold_eta.fmt_span(anchor_s)}) and "
                      f"{first.tag} (~{hold_eta.fmt_span(need)}) would end {end:%H:%M}; nothing started")
    log(f"release_by {deadline:%F %H:%M}: the anchor phase and {first.tag} (~{hold_eta.fmt_span(need)}) are "
        f"expected to end {end:%H:%M}; a later run expected to end past release_by is not started")
    if dev["platform"] == "android":
        log(f"release_by {deadline:%F %H:%M}: the gate starts a block re-run only when it ends by "
            f"{s.gate_deadline:%H:%M} (BENCH_GATE_DEADLINE); a later one is deferred, its capture quarantined and "
            "its cell left for a later firing this week (the rerun run)")
    elif dev["platform"] == "iphone":
        log(f"release_by {deadline:%F %H:%M}: the gate starts a re-run only when it and the cells after it end by "
            f"{s.gate_deadline:%H:%M} (BENCH_GATE_DEADLINE); a later one is deferred, its capture quarantined and "
            "its cell left for a later firing this week (the rerun run)")


# ---------------------------------------------------------------- the hours by day (§19)

DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
DAY_GAP_MIN = 30    # a phone's hours by day end at least this long before its evening step begins
DAY_WAIT_MAX = 10   # the most minutes another program may be made to wait for the end of a list
DAY_WAITED_RE = re.compile(r"; another program waited ([\d, ]+) min for the phone")      # in a ledger line by day
DAY_WAITS = "another program waits in the phone's line"     # which one is not written by day


def day_hours(schedule, path=None):
    """When a phone may be measured by day on this computer (§19) -> {phone key: [{"days", "at", "until",
    "wait_minutes"}, with "only": KEPT_BACK or OF_RELEASE where they are not for every list]}, from the file that LOCAL_PATHS
    names as "phone_day_hours" (`path`: from this one): who else uses a phone by day, and when, is this computer's own. {}
    without the key or the file: no phone is. ValueError for hours that cannot be used."""
    path = path or local_path("phone_day_hours")
    if not path:
        return {}
    try:
        with open(path, encoding="utf-8") as fh:
            hours = json.load(fh)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        raise ValueError(f"{path}: {e}") from e
    devices, own = schedule.get("devices") or {}, {s.get("only") for s in schedule.get("slots") or []}
    evening = (schedule.get("evening_send") or {}).get("from")

    def time_of(v):
        return v if isinstance(v, str) and RELEASE_BY_RE.match(v) and len(v) == 5 else None
    if not isinstance(hours, dict):
        raise ValueError(f"{path}: an object with one list of hours per phone")
    for key, windows in hours.items():
        dev = devices.get(key) or {}
        if dev.get("platform") != "android" or key not in own or dev.get("auto") is False or not dev.get("hold"):
            raise ValueError(f"{path}: {key} is no Android phone with a firing of its own and a hold")
        for w in windows if isinstance(windows, list) else [None]:
            w = w if isinstance(w, dict) else {}
            days, at, until, wait = (w.get(k) for k in ("days", "at", "until", "wait_minutes"))
            if not set(w) <= {"days", "at", "until", "wait_minutes", "only"} or w.get("only", KEPT_BACK) not in (KEPT_BACK, OF_RELEASE):
                raise ValueError(f'{path}: {key}: a window has days, at, until, wait_minutes and perhaps "only": "{KEPT_BACK}" or "{OF_RELEASE}", not {w!r}')
            if not (isinstance(days, list) and days and set(map(str, days)) <= set(DAYS) and isinstance(at, list) and at
                    and all(map(time_of, at)) and time_of(until) and type(wait) is int and 0 <= wait <= DAY_WAIT_MAX):
                raise ValueError(f'{path}: {key}: {{"days": ["sat"], "at": ["09:00"], "until": "18:00", "wait_minutes": '
                                 f"0 to {DAY_WAIT_MAX}}}, not {w!r}")
            if not (dev.get("release_by") or "00:00") <= min(at) <= max(at) < until:
                raise ValueError(f"{path}: {key}: every start lies between the end of the night "
                                 f"({dev.get('release_by')}) and until ({until}), not {', '.join(at)}")
            if evening and _minutes(until) + DAY_GAP_MIN > _minutes(evening):
                raise ValueError(f"{path}: {key}: until {until} is less than {DAY_GAP_MIN} min before the evening step "
                                 f"({evening})")
    return hours


def _minutes(hhmm):
    return int(hhmm[:2]) * 60 + int(hhmm[3:])


# what a window's "only" may say: hours that are taken only in a week that is short without them (kept_back_needed), and hours that
# wait for the first pairs of a newer release (repeat_moved.day, §20)
KEPT_BACK, OF_RELEASE = "behind", "release"


def day_windows(schedule, key, day, only=None):
    """[(from, until, the seconds another program may be made to wait, whether the hours are kept back)] of the phone's hours by
    day on the date of `day`, naive local, the earliest first: the week's, or with `only` those that wait for a release."""
    def at(t):
        return day.replace(hour=int(t[:2]), minute=int(t[3:]), second=0, microsecond=0)
    return sorted((at(min(w["at"])), at(w["until"]), w["wait_minutes"] * 60, w.get("only") == KEPT_BACK)
                  for w in day_hours(schedule).get(key, ()) if DAYS[day.weekday()] in w["days"] and (w.get("only") == OF_RELEASE) == (only == OF_RELEASE))


def week_hours(schedule, key, path=None):
    """The phone's hours by day in a week, as hold_eta.PhoneWeek counts them -> [[weekday (Monday: 0), seconds, whether they are
    kept back]], without those that wait for a release: no list of the week runs in them. `path`: day_hours."""
    return sorted([DAYS.index(d), (_minutes(w["until"]) - _minutes(min(w["at"]))) * 60, w.get("only") == KEPT_BACK]
                  for w in day_hours(schedule, path).get(key, ()) if w.get("only") != OF_RELEASE for d in w["days"])


def later_rooms(schedule, key, dev, day):
    """[seconds] of what the phone has after the date of `day` until its week ends: each night, from the phone's first firing to its
    release_by (None: no end), and the hours by day behind it that are not kept back."""
    out, at = [], min(slot_times(schedule, key) or slot_times(schedule))
    while (day := day + datetime.timedelta(days=1)).weekday():
        start = day.replace(hour=int(at[:2]), minute=int(at[3:]), second=0, microsecond=0)
        end = release_deadline(dev, start)
        out.append(None if end is None else (end - start).total_seconds())
        out += [(until - t).total_seconds() for t, until, _, kept in day_windows(schedule, key, day) if not kept]
    return out


def kept_back_needed(runs, windows, later):
    """Whether the hours of `windows` (day_windows) that are kept back are needed: without them neither the other ones nor the
    rooms behind them (`later`: later_rooms) hold all of `runs` (hold_eta.fill's form). A run that is too long for each of
    these hours and nights, too, does not count: no hours help it."""
    rooms = [((until - t).total_seconds(), bool(kept and kept[0])) for t, until, _, *kept in windows]
    if not any(kept for _, kept in rooms):
        return False
    every = [room for room, _ in rooms] + list(later)
    left = hold_eta.fill(runs, [room for room, kept in rooms if not kept] + list(later))[1]
    return any(room is None or runs[n][0] <= room for n in left for room in every)


def day_window(schedule, key, now, only=None):
    """The one of day_windows that `now` lies in, or None."""
    return next((w for w in day_windows(schedule, key, now, only) if w[0] <= now < w[1]), None)


class DayTurn:
    """What makes a sitting by day (§19) give the phone back before its run is over, asked every WATCH_POLL_S while one is
    on the phone (PhoneHold.refresh). Nothing here is asked of the phone itself: the run is being measured."""

    def __init__(self, schedule, key):
        self.schedule, self.key, self.dev = schedule, key, schedule["devices"][key]
        self.note = None        # the sitting's release estimate (hold_eta.HoldNote), once it has one
        self.since = None       # since when somebody waits in the phone's line
        self.free = datetime.datetime.now()     # the last look at which nobody did
        self.waits = []         # how long each wait took, in seconds
        self.gone = False       # adb did not list the phone at the last look
        self.empty = 0          # looks in a row at which nobody waited

    def left(self, now):
        """The seconds the list under way still needs, None when that is not known; the anchor phase counts as unknown,
        since it is worth nothing without a list after it."""
        if self.note is None:
            return None
        self.note.update()      # what the run has logged since the last look
        sitting = self.note.sitting
        st = sitting.current
        if self.note.off or st is None or st.tag == "anchor":
            return None
        try:
            return sitting.stage_left(st, now, sitting.own_lengths())[0]
        except Exception as e:  # noqa: BLE001 — an estimate that fails is an unknown one
            log(f"WARN the time the list still needs could not be told: {type(e).__name__}: {e}")
            return None

    def look(self, names):
        """DayOver when the phone has to go back now: its hours are over or were taken away, adb no longer lists it (two
        looks in a row: a wireless link drops for a moment), or another program waits in the line of one of its `names`
        (PhoneHold) and would wait longer than the hours allow until the list under way is through."""
        now = datetime.datetime.now()
        try:
            window = day_window(self.schedule, self.key, now)
        except ValueError as e:
            raise DayOver(f"the hours by day cannot be read ({e})") from e
        if window is None:
            raise DayOver(f"no hours by day for {self.key} at {now:%H:%M}")
        gone, self.gone = self.gone, android_state(self.dev["serial"]) != "device"
        if gone and self.gone:
            raise DayOver(f"adb no longer lists {self.key}")
        if not self.waiting(names):
            return
        left, waited = self.left(now), (now - self.since).total_seconds()
        if left is None or waited + left > window[2]:
            raise DayOver(f"{DAY_WAITS}; the list under way would need "
                          + ("an unknown time" if left is None else f"~{hold_eta.fmt_span(left)}") + " more")

    def waiting(self, names):
        """Whether another program waits now in the line of one of the phone's `names`. One look that finds nobody does not end
        a wait, two in a row do: a program that asks again leaves the line for a moment."""
        now = datetime.datetime.now()
        if any(line_waiting(dict(self.dev, hold=p)) for p in names):
            self.since, self.empty = self.since or now, 0
            return True
        self.empty += 1
        if self.empty > 1 or self.since is None:
            self.over()
            self.free = now
        return False

    def over(self):
        """Nobody waits any more: the phone was given back, or the other program left the line. The wait is counted from
        the last look without it, so rather too long than too short."""
        if self.since is not None:
            self.waits.append((datetime.datetime.now() - self.free).total_seconds())
            self.since = None


# ---------------------------------------------------------------- holds

class PhoneHold:
    """The phone, taken for one sitting or one evening send: its hold file and its other names (`names`, in the order
    they were taken), each naming this process. This process is their only owner, from the first byte to release():
    a keeper that waited in the line created the hold in its name (line_join) and is gone.

    What uses the phone under it runs through run_on_phone, which writes the run's process groups into every name before
    the run starts (started / refresh): the write is refused when a name is no longer this process's (HoldLost), and a
    hold left by a process killed hard is kept by the hold tools until those groups are gone (device_hold.dead_hold)."""

    def __init__(self, cli, path, names=()):
        self.cli, self.path = cli, path
        self.names = list(names)
        self.groups = set()     # the process groups that run on the phone under this hold, as the hold files say
        self.runs = []
        self.day = None         # a sitting by day: its DayTurn, asked while a run is on the phone

    def take(self, dev, path, what=""):
        """Take one name of the phone with hold_cli.py: the line read again with the hold taken under its lock, so a
        keeper that queued after the preflight goes first, and one that queues now finds the phone held (§12)."""
        if phone_line.names_pid(path, os.getpid()):
            raise Busy(f"hold refused{what}: {path} still names this job (a run of an earlier sitting did not end)")
        try:
            with line_lock(path):
                why = line_waiting(dict(dev, hold=path))
                if why:
                    raise Busy(why)
                rc, out = sh([PY, self.cli, "acquire", path, LINE_SCRIPT, str(os.getpid())])
        except BaseException:
            phone_line.remove_own(path, os.getpid())   # stopped between the tool's write and here
            raise
        if rc != 0:
            raise Busy(f"hold refused{what}: {out.strip()}")
        self.names.append(path)
        self.record()
        log(f"hold taken: {path}")

    def record(self):
        """Write the job record (phone_line.job_record: this process and the groups that run) into every name."""
        job = phone_line.job_record(os.getpid(), self.groups)
        for p in self.names:
            if not (phone_line.update_hold(p, os.getpid(), {"job": job}) if job else
                    phone_line.names_pid(p, os.getpid())):
                raise HoldLost(f"the hold at {p} no longer names this sitting (pid {os.getpid()}): "
                               f"{phone_line.read_hold(p)}")

    def started(self, run):
        """`run` is about to start on the phone: its group goes into the hold first."""
        self.runs.append(run)
        self.groups |= run.groups()
        self.record()

    def refresh(self, run):
        """While `run` runs: a group it opened since goes into the hold; HoldLost when the hold is not ours any more."""
        now = run.groups()
        if not now <= self.groups:
            self.groups |= now
            self.record()
        else:
            for p in self.names:
                if not phone_line.names_pid(p, os.getpid()):
                    raise HoldLost(f"the hold at {p} no longer names this sitting (pid {os.getpid()}) while a run is "
                                   f"on the phone: {phone_line.read_hold(p)}")
        if self.day is not None:
            try:
                self.day.look(self.names)
            except HoldLost:
                raise
            except Exception as e:  # noqa: BLE001 — whoever waits cannot be seen: the phone goes back
                raise DayOver(f"it cannot be seen whether another program waits ({type(e).__name__})") from e

    def ended(self, run):
        """`run` is over: what is left of it is stopped, and only then does its group leave the hold."""
        left = run.left()
        if left:
            log(f"stopping what the run left on this host (pid {', '.join(map(str, left[:8]))})")
            left = run.stop()
        if left:
            log(f"WARN still running after KILL: pid {', '.join(map(str, left))}: the phone is not given back while "
                "they run")
            return
        self.runs.remove(run)
        self.groups = set().union(*(r.groups() for r in self.runs)) if self.runs else set()

    def release(self):
        """Give the phone back: the other names first, its own last, each once and only while it names this process. A
        phone on which a run could not be ended stays held: its hold names this process and the run's group, and the
        hold tools take it over once both are gone."""
        if self.runs:
            for run in list(self.runs):
                self.ended(run)
        if self.runs:
            log(f"WARN {', '.join(self.names)} not given back: a run could not be ended")
            return
        names, self.names = self.names, []
        try:
            if self.day is not None:
                with contextlib.suppress(Exception):    # a count never keeps the phone
                    self.day.waiting(names)     # who came after the last look
        finally:
            try:
                for p in names[:0:-1]:
                    self._give(p)
            finally:
                if names:
                    self._give(names[0])
                if self.day is not None:
                    self.day.over()

    def _give(self, path):
        me = os.getpid()
        if not phone_line.names_pid(path, me):
            log(f"WARN the hold at {path} was no longer this sitting's ({phone_line.read_hold(path)}): left as it is")
            return
        out = "stopped"
        try:
            _, out = sh([PY, self.cli, "release", path, str(me)])
        finally:
            tool = not phone_line.names_pid(path, me)
            gone = tool or phone_line.remove_own(path, me)
            log(f"hold released: {path}" + ("" if tool else f" (by the job itself: {out.strip()[-160:]})") if gone
                else f"WARN hold release failed: {path}: {out.strip()}")


def hold_acquire(schedule, dev, line=None, until=None):
    """The device hold for a sitting -> PhoneHold, None without a hold. `line`: what line_join returned (its phone is
    this process's already), to which the phone's other names are added here. On a refusal nothing stays taken."""
    cli, path = expand(schedule.get("hold_cli")), expand(dev.get("hold"))
    if line is None:
        if not path:
            return None
        if not cli or not os.path.exists(cli):
            log(f"WARN hold protocol not available on this host ({cli}); running without a hold")
            return None
    h = line if line is not None else PhoneHold(cli, path)
    # each hold file is created apart: the phone's other names that are its alone are taken too, so a job that
    # holds the phone by one of them waits for this sitting; a shared name (another phone's too) is only read
    try:
        if line is None:
            h.take(dev, path)
        for p in alias_holds(schedule, dev):
            h.take(dev, p, f" (another name of this phone; {path} given back)")
        # another process may have taken another name of this phone between the preflight and now: give the holds
        # back and wait as for any busy phone
        try:
            check_holds(dev, False, line=False)
        except Busy as e:
            raise Busy(f"{e} (taken while this sitting took {path}: given back)")
        week_app(dev, h, until)
    except BaseException:
        if h.names:
            hold_release(h)
        raise
    return h


SETTLE_S = 900      # the way back in three tries, each as long as an install may take


def week_app_room(key, dev, hold, shelf, until):
    """Free space for the install. Only a confirmed shortage calls for another try and adds to the reason."""
    import iphone_app
    end = datetime.datetime.now() + datetime.timedelta(minutes=10)
    end = min(end, until) if until else end
    weekly = shelf.weekly()
    if not weekly or phone_seconds(iphone_store.CALL_S, end) < 1:
        return ""
    try:
        size = iphone_app.app_size(shelf.folder(weekly))
    except (iphone_app.Phone, OSError):
        return ""
    if not size:
        return ""
    need = size + iphone_store.START_MARGIN
    previous, before = iphone_store.RUN, None
    try:
        iphone_store.RUN = phone_tool(hold, end)
        before = free = iphone_store.read_free(dev)
        if before is None or before >= need:
            return ""
        log(f"week's app: {before:,} bytes free, need {need:,.0f}")
        if before < iphone_store.START_MARGIN:
            iphone_notes(key, full=f"{datetime.datetime.now():%F}")
        store = iphone_store.Store(iphone_store.read_files(dev), before)
        leftovers = IPhoneLeftovers()
        if leftovers.clear(dev, store, end):
            log(leftovers.words())
            free = iphone_store.read_free(dev)
        if free is not None and free < need:
            try:
                _, drops = iphone_caches(dev, shelf, iphone_store.for_app(store, weekly)[1])
            except Exception as e:
                log(f"storage: keeping the caches: waiting builds unknown ({one_line(e)})")
                drops = []
            for drop in drops:
                if iphone_drop(dev, drop, end) is None:
                    break
                free = iphone_store.read_free(dev)
                if free is None or free >= need:
                    break
    except (iphone_store.Unread, OSError) as e:
        log(f"storage: not read: {e}")
        if before is None:
            return ""
        free = None
    finally:
        iphone_store.RUN = previous
    if free is None:
        return f"{before / 1e9:.1f} GB free before cleanup; amount freed unknown"
    return f"{free / 1e9:.1f} GB free; freed {max(0, free - before) / 1e9:.1f} GB"


def week_app(dev, hold, until=None):
    """The iPhone holds one app of the bench at a time: whoever takes it sees to it first that this is the week's app, before
    a row, a download or a look runs on another version (scripts/iphone_app.py, settle). NotReady when it is not there and
    does not come back."""
    key = device_key_of(dev)
    if dev.get("platform") != "iphone" or key is None:
        return
    import iphone_app       # here and not at the top: its builder needs android/scripts, which the tables are made without
    shelf = iphone_app.Shelf(key, ROOT)
    if shelf.open() is None and shelf.weekly() is None:
        return
    cmd = [sys.executable, os.path.join(ROOT, "scripts", "iphone_app.py"), "settle", "--device", dev["udid"],
           "--app-id", dev["app"], "--phone", key] + (["--deadline", str(until.timestamp())] if until else [])
    timeout = phone_seconds(SETTLE_S, until)
    code = run_on_phone(hold, cmd, timeout=timeout) if timeout >= 1 else 124
    if not code:
        return
    words = week_app_room(key, dev, hold, shelf, until) if hold else ""
    if words:
        timeout = phone_seconds(SETTLE_S, until)
        log(f"week's app: {words}" + ("; trying again" if timeout >= 1 else ""))
        if timeout >= 1:
            code = run_on_phone(hold, cmd, timeout=timeout)
    if code:
        raise NotReady(f"the week's app is not on the phone, or the phone does not say so (exit {code}, see the log): with the cable in and "
                       f"the phone unlocked, by a person: python3 scripts/iphone_app.py back --phone {key}" + (f"; {words}" if words else ""))


def alias_holds(schedule, dev):
    """The phone's other hold names (`hold_also_check`) that are its alone: no other device of the schedule names
    them as its hold or among its own, the folder exists and no id is missing ({serial} left in). Sorted."""
    def norm(p):
        return os.path.abspath(expand(p)) if isinstance(p, str) and p else None
    me = norm(dev.get("hold"))
    mine = {norm(p) for p in dev.get("hold_also_check") or []
            if isinstance(p, str) and p and "{" not in p}
    for other in (schedule.get("devices") or {}).values():
        if not isinstance(other, dict) or norm(other.get("hold")) == me:
            continue
        for p in [other.get("hold")] + list(other.get("hold_also_check") or []):
            mine.discard(norm(p))
    mine.discard(me)
    mine.discard(None)
    return sorted(p for p in mine if os.path.isdir(os.path.dirname(p)))


def hold_release(h):
    """Give back what hold_acquire or line_join took (PhoneHold.release; None: nothing was taken)."""
    if h is not None:
        h.release()


# ---------------------------------------------------------------- the phone's line (§13)

def line_words(data):
    """What a keeper waits behind, in words, from line_keeper.py's AHEAD / TIMEOUT payload."""
    if not isinstance(data, dict):
        return "?"
    if data.get("unreadable"):
        return f"(the line could not be read: {data['unreadable']})"
    out = []
    h = data.get("holder")
    if h:
        out.append(f"the holder {h.get('script', '?')} (pid {h.get('pid', '?')}, since {h.get('started', '?')}"
                   + (f", expected release {h['expected_release']}" if h.get("expected_release") else "")
                   + (f"; stale: {h['stale']}" if h.get("stale") else "") + ")")
    for e in data.get("ahead") or []:
        out.append(f"{e.get('script', '?')} (rank {e.get('rank', '?')}, ~{e.get('minutes', '?')} min, "
                   f"queued {e.get('enqueued', '?')})")
    return "; ".join(out) if out else "nothing (the line was free)"


def line_room(schedule, key, dev, args, deadline, now=None):
    """(the latest start, minutes, words, the next run's tag): how long a phone's own firing may wait in the phone's line
    (§13) for the run it would make next, the first that can start as the phone reads now (first_part; the phone may be
    another process's, so a run that only lacks space counts). With a release_by, until the anchor phase and that run
    (first_need: the measured lengths where the logs have them) still end by it, less GATE_RESERVE_S; when a shorter run
    can start too, until that one does: the start test chooses again at the turn (late_parts). Without a release_by, the
    busy window. The tag is None when nothing is left this firing can run. NoSend, the line not joined, when what is
    left waits for a send the no-send window does not allow; BuildShort when it lacks its side build."""
    now = now or datetime.datetime.now()
    info = {"window_halves": True} if dev.get("split") else {}
    phone = None
    if dev.get("platform") == "android" and android_state(dev["serial"]) == "device":
        use_adb_server(dev["serial"], key)
        note_builds(info, android_side_builds_missing(
            dev["serial"], [p.cells for p in payload_plan(schedule, dev, args, info)], dev=dev), dev)
        phone = PhoneNow(dev)
        why = send_block(key, phone, schedule["anchors"], now)
        if why:
            raise NoSend(f"the anchors: {why}: the line not joined")
    s = planned_sitting(schedule, key, dev, args, info, deadline, start=now) if deadline is not None else None
    states = part_states(schedule, key, dev, args, info, phone, now)
    if s is not None and any([make_room(schedule, key, dev, args, info, p, deadline, now, spare=hold_eta.GATE_RESERVE_S)
                              for p, st in states if st.word in (RUNS, TOO_LONG)]):
        s = planned_sitting(schedule, key, dev, args, info, deadline, start=now)
        states = part_states(schedule, key, dev, args, info, phone, now)
    info["late"] = late_parts(s, states, args, dev, deadline, now, hold_eta.GATE_RESERVE_S) if s is not None else {}
    states = [(p, PartState(TOO_LATE, info["late"][p.cells], []) if p.cells in info["late"] else st) for p, st in states]
    first = first_part(states, final=False)
    if first is None:
        held = [f"{p.tag}: {s.why}" for p, s in states if s.word == HELD_BACK]
        if held:
            raise NoSend(f"no part left to run now: {'; '.join(held)}: the line not joined")
        lacks = [f"{p.tag}: {s.why}" for p, s in states if s.word == NO_BUILD]
        if lacks:       # not "nothing left": the week still lacks these
            raise BuildShort(f"no part left to run now: {'; '.join(lacks)}: the line not joined")
        long = [f"{p.tag}: {s.why}" for p, s in states if s.word == TOO_LONG]
        if long:
            raise NoRoom(f"no list left that a night holds: {'; '.join(long)}: the line not joined")
        return now, 0.0, NOTHING_LEFT, None
    if deadline is None:
        window = float(schedule.get("retry", {}).get("busy_window_minutes", 120)) * 60
        return (now + datetime.timedelta(seconds=window), window / 60,
                f"no release_by: the busy window of {window / 60:.0f} min", first.tag)
    # with the phone free so late that only its pinned rows still end in time, it runs those
    anchor, part = pinned_need(s, first.cells, profile=getattr(args, "profile", False) and dev["platform"] == "android")
    need = anchor + part + hold_eta.GATE_RESERVE_S
    profile = getattr(args, "profile", False) and dev["platform"] == "android"
    short, tag = min([(pinned_need(s, p.cells, profile=profile)[1], p.tag) for p, st in states if st.word == RUNS]
                     + [(part, first.tag)], key=lambda x: x[0])
    return (deadline - datetime.timedelta(seconds=need - part + short), need / 60,
            f"release_by {deadline:%H:%M} less the anchor phase ~{hold_eta.fmt_span(anchor)} and {first.tag} "
            f"~{hold_eta.fmt_span(part)}" + (f", or {tag} ~{hold_eta.fmt_span(short)}" if short < part else ""), first.tag)


def line_join(schedule, dev, until, minutes, what):
    """Join the phone's line (queue_cli.py, next to hold_cli.py) through a keeper (scripts/line_keeper.py) that waits
    there at the bench rank and, at its turn, takes the phone in this process's name -> the PhoneHold, which
    hold_acquire goes on with; None where this host has no line tool (the hold is then taken directly).
    NoRoom when `until` (line_room) passes first, whatever the keeper does: its last word is waited for LINE_GRACE_S,
    then it is stopped; Busy when it ends without the hold. On every way out the keeper has ended, and on every way out
    but the first a hold in this process's name has gone back."""
    cli, path = expand(schedule.get("hold_cli")), expand(dev.get("hold"))
    qcli = os.path.join(os.path.dirname(cli), "queue_cli.py") if cli else None
    if not path or not qcli or not os.path.exists(qcli) or not os.path.exists(cli):
        log(f"line: no line tool on this host ({qcli}); the hold is taken directly")
        return None
    start, me = datetime.datetime.now(), os.getpid()
    if until <= start:
        raise NoRoom(f"line: no room left: {what}: the latest start {until:%H:%M} has passed; the line not joined")
    if phone_line.names_pid(path, me):
        raise Busy(f"line: {path} still names this job (a run of an earlier sitting did not end)")
    env = dict(os.environ)
    env.pop("QUIET_LANE", None)   # the keeper's start env: queue_cli.py ranks its entry at the bench rank, always
    env["QUIET_CLASS"] = "bench"
    if _LOG:
        _LOG.flush()
    keeper, ahead, words = None, None, queue.Queue()

    def listen(pipe):
        for ln in pipe:
            words.put(ln)
        words.put(None)

    def waited():
        now = datetime.datetime.now()
        return (f"waited {hold_eta.fmt_span((now - start).total_seconds())} ({start:%H:%M}-{now:%H:%M}) behind "
                f"{line_words(ahead)}")
    try:
        keeper = subprocess.Popen([PY, LINE_KEEPER, qcli, path, LINE_SCRIPT, str(max(int(round(minutes)), 1)),
                                   f"{until.timestamp():.3f}", "--job", str(me), "--report", str(LINE_REPORT_S)],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=_LOG or None, text=True,
                                  env=env, cwd=ROOT)
        threading.Thread(target=listen, args=(keeper.stdout,), daemon=True).start()
        log(f"line: joined {path}.queue (keeper pid {keeper.pid}, bench rank); waits until {until:%H:%M} at the "
            f"latest ({what})")
        while True:
            try:
                ln = words.get(timeout=max(until.timestamp() + LINE_GRACE_S - time.time(), 0.1))
            except queue.Empty:
                raise NoRoom(f"line: no room left: {what}: the keeper (pid {keeper.pid}) gave no word by "
                             f"{until:%H:%M} and was stopped; {waited()}")
            if ln is None:
                keeper_end(keeper)
                raise Busy(f"line: the keeper ended without the hold (exit {keeper.returncode})"
                           + (f"; it {waited()}" if ahead else ""))
            word, _, rest = ln.strip().partition(" ")
            try:
                data = json.loads(rest) if rest else {}
            except ValueError:
                data = {"unreadable": rest}
            if word == "AHEAD":
                ahead = data
                log(f"line: waiting behind {line_words(data)}")
            elif word == "HOLD":
                if time.time() > until.timestamp() + LINE_GRACE_S:
                    raise NoRoom(f"line: no room left: {what}: its turn was read at {datetime.datetime.now():%H:%M}, "
                                 f"past the latest start {until:%H:%M} (this host slept?)")
                h = PhoneHold(cli, path, [path])
                h.record()
                log(f"hold taken: {path} (its turn in the line after "
                    f"{hold_eta.fmt_span((datetime.datetime.now() - start).total_seconds())})")
                keeper_end(keeper)
                return h
            elif word == "TIMEOUT":
                ahead = data
                raise NoRoom(f"line: no room left: {what}: {waited()}; left the line")
            elif word == "LIVE":
                raise Busy(f"line: another keeper of this phone's dashboard sitting waits in its line ({path}.queue)")
            elif word == "LOST":
                raise Busy(f"line: the keeper's wait ended without the hold ({data})")
    except BaseException:
        # first the keeper, which may be taking the phone at this moment; then what it took
        keeper_end(keeper)
        if phone_line.names_pid(path, me):
            PhoneHold(cli, path, [path]).release()
        raise


def line_show(schedule, dev):
    """The phone's line as queue_cli.py lists it (the holder, then the waiting keepers in the order they are served),
    into the log: a dry run's view of what the own firing would wait behind. Read only."""
    cli, path = expand(schedule.get("hold_cli")), expand(dev.get("hold"))
    qcli = os.path.join(os.path.dirname(cli), "queue_cli.py") if cli else None
    if not path or not qcli or not os.path.exists(qcli):
        log(f"line: no line tool on this host ({qcli})")
        return
    rc, out = sh([PY, qcli, "list", path], timeout=60)
    for ln in (out.strip().splitlines() if out.strip() else ["(empty)"]):
        log(f"line now: {ln}")


def keeper_end(keeper):
    """The line keeper has ended when this returns: by itself (its last word said, or its input closed), else stopped."""
    if keeper is None:
        return
    try:
        keeper.stdin.close()
    except OSError:
        pass
    for stop in (None, keeper.terminate, keeper.kill):
        if stop is not None:
            stop()
        try:
            keeper.wait(timeout=15)
            return
        except subprocess.TimeoutExpired:
            continue


QUIET_SCHEDULED = re.compile(r"\d+\s+(?:adopted|thaw)\s+(\d+)")  # a scheduler's slot line names its root


def quiet_lock_others(path):
    """What the other jobs want of the Mac window at `path` -> a reason, or None when nothing.
    Counted as quiet_rank.py counts the jobs a window waits for (the quiet-window tools:
    window_blockers): a quiet_hold.py window waiter registered in `<lock>.waiters/<pid>`
    (hold_waiters), a quiet_yield.py job registered in `<lock>.yield_waiters/<pid>` while it waits for
    a build slot (waiting_jobs), and the job a held `<lock>.yield_slots/<i>` names (running_jobs): the
    pid its line starts with, or the root of a scheduler's `<pid> adopted|thaw <root>` line. quiet_yield
    jobs are the builds and exports that run outside the windows and stop while one is open.
    A registration counts while its process lives, is not stopped (SIGSTOP from outside: it cannot take
    its turn) and started before the file was written (else the pid was reused); a slot's job counts
    stopped too (it keeps the slot); the lock line's holder and this process's ancestors never count.
    Every such job counts: a file on the machine can put other timings first, and
    the job reads no ranks from it: it lets jobs of its own rank go first too, where quiet_hold orders them by
    waiting time. The one exception is a sitting by hand whose env QUIET_LANE names a key of that table
    (priority_rank): it counts only the jobs ranked as good as its key or better. quiet_rank's scan for quiet_yield waiters from before the registry (2026-10-28 09:05)
    is left out. 2026-10-28 02:47: a sitting took the free window while builds ran outside the
    windows, and they stood stopped for its length."""
    rc, out = sh(["ps", "-A", "-o", "pid=,ppid=,stat=,lstart="], env=dict(os.environ, LC_ALL="C"))
    procs = {}                                  # pid -> (ppid, state, start); {} when ps fails
    for ln in out.splitlines() if rc == 0 else []:
        f = ln.split()
        try:
            procs[int(f[0])] = (int(f[1]), f[2],
                                time.mktime(time.strptime(" ".join(f[3:8]), "%a %b %d %H:%M:%S %Y")))
        except (IndexError, ValueError):
            continue
    skip, pid = {os.getpid()}, os.getpid()
    while pid in procs and procs[pid][0] > 1 and procs[pid][0] not in skip:
        pid = procs[pid][0]
        skip.add(pid)
    skip.add(os.getppid())

    def alive(pid):
        if not procs:
            return pid_alive(pid)
        return pid in procs and not procs[pid][1].startswith("Z")

    def registered(directory, holder=None):
        out = []
        try:
            names = sorted(os.listdir(directory))
        except OSError:
            return out
        for name in names:
            f = os.path.join(directory, name)
            try:
                written, text = os.stat(f).st_mtime, open(f, encoding="utf-8", errors="replace").read()
            except OSError:
                continue
            pid = int(name) if name.isdigit() else None
            if (pid is None or pid in skip or pid == holder or not alive(pid)
                    or (procs and (procs[pid][1].startswith("T") or procs[pid][2] > written + 1))):
                continue
            out.append((pid, text.strip()))
        return out

    running, sdir = [], path + ".yield_slots"
    try:
        slots = sorted(os.listdir(sdir), key=lambda s: (len(s), s))
    except OSError:
        slots = []
    for name in slots:
        try:
            sfd = os.open(os.path.join(sdir, name), os.O_RDONLY)
        except OSError:
            continue
        try:
            try:
                fcntl.flock(sfd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                fcntl.flock(sfd, fcntl.LOCK_UN)
                line = ""
            except BlockingIOError:
                line = os.read(sfd, 4096).decode("utf-8", "replace")
        except OSError:
            line = ""
        finally:
            os.close(sfd)
        m = QUIET_SCHEDULED.match(line) or re.match(r"(\d+)", line)
        if m and int(m.group(1)) not in skip and alive(int(m.group(1))):
            running.append((int(m.group(1)), f"slot {name}: {line.strip()}"))
    busy = {pid for pid, _ in running}
    slot_waiters = [(pid, text) for pid, text in registered(path + ".yield_waiters") if pid not in busy]
    try:
        m = re.search(r"\bpid\s+(\d+)", open(path, encoding="utf-8", errors="replace").read())
    except OSError:
        m = None
    window_waiters = registered(path + ".waiters", int(m.group(1)) if m else None)
    prio, ranked = priority_rank(), ""
    if prio is not None:
        qr, mine, key = prio

        def ahead(pid, kind):
            """ranked as good as this sitting or better, or a rank that cannot be read (it counts)"""
            try:
                p = qr.proc(pid)
                return p is None or qr.Job(p, kind).rank <= mine
            except Exception:
                return True
        running = [(pid, text) for pid, text in running if ahead(pid, "run")]
        slot_waiters = [(pid, text) for pid, text in slot_waiters if ahead(pid, "yield")]
        window_waiters = [(pid, text) for pid, text in window_waiters if ahead(pid, "hold")]
        ranked = f" ranked {mine} or better (QUIET_LANE {key})"
    why = [f"{len(jobs)} job(s){ranked} {what} (pid {jobs[0][0]}: {jobs[0][1][:80]})"
           for jobs, what in ((window_waiters, "waiting for the window"),
                              (slot_waiters, "waiting for a build slot"), (running, "holding a build slot"))
           if jobs]
    return "; ".join(why) or None


def quiet_tools_dir():
    return os.path.expanduser(os.environ.get("BENCH_QUIET_TOOLS", "")) or local_path("quiet_tools")


def quiet_rank_tool():
    """This machine's quiet_rank.py (the Mac priority's reader, kept outside the repo: BENCH_QUIET_TOOLS, else
    LOCAL_PATHS' "quiet_tools", the directory that holds it), loaded fresh; None when there is none or it
    does not load."""
    d = quiet_tools_dir()
    f = os.path.join(d, "quiet_rank.py") if d else ""
    if not f or not os.path.isfile(f):
        return None
    try:
        spec = importlib.util.spec_from_file_location("bench_quiet_rank", f)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    except Exception:
        return None


def priority_rank():
    """(quiet_rank, rank, key) when env QUIET_LANE names a key of the Mac priority table, else None.
    The nightly sitting carries no QUIET_LANE and gives way to every other job (bench goes
    last); a sitting by hand under a key added to the table for it gives way only to the jobs ranked
    as good as that key or better (first used 2026-11-14: one Mac sitting)."""
    wanted = os.environ.get("QUIET_LANE", "").strip()
    if not wanted:
        return None
    qr = quiet_rank_tool()
    if qr is None:
        return None
    try:
        m = qr.match({"QUIET_LANE": wanted}, None, "", "")
    except Exception:
        return None
    if not m or m[2] != "QUIET_LANE":
        return None
    return qr, m[0], m[1]


_quiet_tool_missing_logged = False


def phone_gate_env(dev, args, *, after_release=False):
    if dev["platform"] not in ("android", "iphone", *HOST_RUNNERS) or args.dry_run:
        return {}
    settings = host_gate_env()
    if settings and not after_release:
        start = getattr(args, "started_at", None) or datetime.datetime.now()
        deadline = release_deadline(dev, start, getattr(args, "release_by", None))
        settings[RELEASE_BY] = str(deadline.timestamp()) if deadline else ""
    return settings


def host_gate_env():
    """The wait tool and the measurement window of this host."""
    global _quiet_tool_missing_logged
    directory = quiet_tools_dir()
    tool = os.path.join(directory, "quiet_wait.py") if directory else ""
    if not os.path.isfile(tool):
        if not _quiet_tool_missing_logged:
            log("phone host gate: quiet tools unavailable, skipping waits and transfer marks")
            _quiet_tool_missing_logged = True
        return {}
    settings = {WAIT_TOOL: os.path.abspath(tool)}
    rank_tool = quiet_rank_tool()
    for key, attr in (("QUIET_RANKS", "TABLE"), ("QUIET_LOCK", "LOCK")):
        path = os.environ.get(key) or getattr(rank_tool, attr, None)
        if path:
            settings[key] = os.path.abspath(os.path.expanduser(path))
    return settings


# set for `bench matrix` / `bench profile` on a phone: build no summary now, the job does it once the phone is given back
SUMMARY_LATER = "BENCH_SUMMARY_LATER"
# what the phones' sittings of this firing left to do on this host: [(step, its gate settings, what runs and says how it went)]
_AFTER = []
_PAIR_FIRST = [False]   # even a gap on this host belongs to the iPhone until its comparison is over


def leave_summary(gate):
    """A phone's sitting writes records: the summary and the pages built from it are due once the phone is given back."""
    def build(step, script):
        rc, out = sh([PY, os.path.join(ROOT, "scripts", script)], timeout=600)
        log(f"{step} exit {rc}" + (f": {one_line(out, 300)}" if rc else ""))
    steps = (("summary rebuild", "build_summary.py"), ("leaderboard render", "render_leaderboard.py"),
             ("dashboard render", "render_dashboard.py"))
    # all three once, before the posts, also when an earlier sitting's were left halfway
    _AFTER[:] = ([(step, gate, functools.partial(build, step, script)) for step, script in steps]
                 + [left for left in _AFTER if left[0] not in dict(steps)])


GOES_ON = [False]       # whether the firing goes on with the phone after what runs now (after_phone `more`)
SHARED = [False]        # the shared firing goes on after every post: the lab units come after the attached device, one after another


def after_phone(more=False):
    """Run what the sittings left (_AFTER), in order, with no phone held: these steps read and render all of results/raw,
    so each waits for this host's measurement window (host_stage). `more`: the firing goes on with the phone, which waits
    for none of it: what the window keeps from starting now is left for the next gap, or for the firing's end."""
    if _PAIR_FIRST[0]:
        return
    while _AFTER:
        step, gate, run = _AFTER[0]
        if more and window_open(gate):
            log(f"{step}: a measurement runs on this host; left for later, the phone goes on "
                f"({len(_AFTER)} step{'s' if len(_AFTER) > 1 else ''} left)")
            return
        _AFTER.pop(0)
        GOES_ON[0] = more or SHARED[0]
        try:
            with host_stage(step, env=gate, logger=log):
                run()
        finally:
            GOES_ON[0] = False


def ancestors(pid=None):
    """The pids above this process (or `pid`), nearest first, as ps names them."""
    out, pid = [], os.getppid() if pid is None else pid
    while pid > 1 and pid not in out:
        out.append(pid)
        try:
            pid = int(subprocess.run(["ps", "-o", "ppid=", "-p", str(pid)], capture_output=True, text=True,
                                     timeout=10).stdout.strip() or 0)
        except (OSError, ValueError, subprocess.SubprocessError):
            break
    return out


def held_by_ancestor(line):
    """True when the window's line ("<label> [timing] pid N since ...") names a process above this one."""
    m = re.search(r"\bpid (\d+) since \d{4}-\d\d-\d\dT[\d:]+[+-]\d{4}$", (line or "").strip())   # the line's end: a label may hold the words
    return bool(m) and int(m.group(1)) in ancestors()


def quiet_lock_take(dev, label):
    """The Mac measurement window for a sitting: flock the lock file schedule.json names in
    "quiet_lock" (the machine's one lock: every other heavy job waits on it
    through quiet_wait.py) and write the `timing` label the others read. None
    when the device names no lock. A lock another process holds = Busy (the job's busy retry), and
    so is a free one other processes want (quiet_lock_others): counted with the flock taken, so no other
    window opens between the count and the take, then let go untouched (its line, and the mtime
    quiet_hold.py's build gap reads).
    2026-10-19 12:39: an export ran on top of a Mac sitting because the sitting
    held no lock; the runner's name-based guard only refuses to start."""
    path = expand(dev.get("quiet_lock"))
    if not path:
        return None
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        try:
            holder = open(path, encoding="utf-8", errors="replace").read().strip()
        except OSError:
            holder = "?"
        os.close(fd)
        if held_by_ancestor(holder):
            # a sitting the timing queue started (queue_sittings): the window is open for it, and the
            # process that opened it closes it
            log(f"quiet window: inside the one this sitting was started in ({holder[:160]})")
            return None
        raise Busy(f"the Mac measurement window is held by another process: {holder[:160] or path}")
    try:
        prio = priority_rank()
        if prio is not None:
            log(f"quiet window: QUIET_LANE {prio[2]} ranks this sitting {prio[1]} in the Mac priority: it "
                f"gives way to the jobs ranked {prio[1]} or better")
        others = quiet_lock_others(path)
        if others:
            raise Busy(f"the Mac measurement window goes to the other jobs first (bench goes last): {others}")
    except BaseException:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)
        raise
    line = f"dashboard-job {label} timing pid {os.getpid()} since {time.strftime('%Y-%m-%dT%H:%M:%S%z')}"
    os.ftruncate(fd, 0)
    os.lseek(fd, 0, 0)
    os.write(fd, line.encode())
    os.fsync(fd)
    log(f"quiet window taken: {path} ({line})")
    return (fd, path)


def quiet_lock_release(q):
    if not q:
        return
    fd, path = q
    try:
        os.ftruncate(fd, 0)
        os.fsync(fd)
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)
        log(f"quiet window released: {path}")
    except OSError as e:
        log(f"WARN quiet window release failed: {e}")


# ---------------------------------------------------------------- capture

# how often a running `bench matrix` / `bench profile` lets the hold's release estimate read the log
WATCH_POLL_S = 30


def run_logged(cmd, env, watch=None):
    """Run cmd with its output in the job log -> its exit code. With `watch` (the hold's release
    estimate, hold_eta.HoldNote) the estimate reads the log every WATCH_POLL_S while it runs; the
    command, its output and its exit code are the same either way."""
    if watch is None:
        return subprocess.run(cmd, env=env, cwd=ROOT, stdout=_LOG or None, stderr=subprocess.STDOUT).returncode
    with subprocess.Popen(cmd, env=env, cwd=ROOT, stdout=_LOG or None, stderr=subprocess.STDOUT) as p:
        try:
            while True:
                try:
                    return p.wait(timeout=WATCH_POLL_S)
                except subprocess.TimeoutExpired:
                    watch.update()
        except BaseException:
            p.kill()   # as subprocess.run does on any interruption
            raise


# the engines this bench starts on a phone, as `ps -A` names them
ENGINES_RE = beside_guard.ENGINES_RE
# seconds an engine left on the phone gets to end by itself, then after a TERM, then after a KILL: together well inside the
# 20 s launchd gives a job it ends
ENGINE_END_S = 3


def phone_engines(serial):
    """{pid: name} of the engines that run on the phone, None when its process list cannot be read."""
    rc, out = sh(adb_cmd(serial, "shell", "ps -A"), timeout=20)
    if rc != 0:
        return None
    rows = [ln.split() for ln in out.splitlines() if ENGINES_RE.search(ln)]
    return {r[1]: r[-1] for r in rows if len(r) > 2 and r[1].isdigit()}


def engines_left(serial, last_s=300, poll_s=5):
    """phone_engines after a run that failed. A phone that does not answer is asked again for `last_s`, as the runner does: it
    may be starting anew, and giving it up costs the other lists of the night."""
    end = time.monotonic() + last_s
    while (left := phone_engines(serial)) is None and time.monotonic() < end:
        time.sleep(poll_s)
    return left


def end_phone_engines(serial):
    """After a run that was cut short, before the phone can go back: its engine may still run there, since the end of its
    adb shell on this host does not end it. It gets ENGINE_END_S to end by itself, then a TERM, then a KILL. The phone is
    this sitting's, so an engine on it is this run's."""
    for sig in ("", "TERM", "KILL", None):
        end = time.monotonic() + ENGINE_END_S
        left = phone_engines(serial)
        if left and sig:
            log(f"ending what the run left on the phone ({sig}): " + ", ".join(f"{n} (pid {p})" for p, n in left.items()))
            sh(adb_cmd(serial, "shell", f"kill -{sig} {' '.join(left)}"), timeout=20)
        while left and sig is not None and time.monotonic() < end:
            time.sleep(0.5)
            left = phone_engines(serial)
        if left is None:
            log("WARN the phone's process list could not be read: whether the run's engine still runs there is not known")
        if not left:
            return
    log("WARN still running on the phone after KILL: " + ", ".join(f"{n} (pid {p})" for p, n in left.items()))


def run_on_phone(hold, cmd, env=None, watch=None, timeout=None, out=None):
    """Run `cmd`, which uses the phone, under the sitting's `hold` (PhoneHold) -> its exit code, 124 when `timeout`
    seconds pass first. The one way a sitting or an evening send starts anything that keeps using the phone:
    - its process group is in the hold before it starts (phone_line.Run's gate), so while any of it runs the hold
      tools keep the phone for it, also when this job is killed hard;
    - every WATCH_POLL_S the hold is read again (HoldLost: the run is stopped) and `watch` reads the log (run_logged);
    - when this returns or raises, nothing of it runs on this host any more (its whole session, whatever process groups
      it opened), nor, after a bench run that did not end with 0, on the phone (end_phone_engines; its serial is in the
      run's environment, an evening send names none), so the phone is never given back under a run or a push."""
    run = phone_line.Run(cmd, env=env, cwd=ROOT, stdout=out or _LOG or None, stderr=subprocess.STDOUT)
    rc = None
    try:
        hold.started(run)
        run.go()
        end = None if timeout is None else time.monotonic() + timeout
        while True:
            left = WATCH_POLL_S if end is None else min(WATCH_POLL_S, max(end - time.monotonic(), 0.0))
            try:
                rc = run.p.wait(timeout=left)
                return rc
            except subprocess.TimeoutExpired:
                if end is not None and time.monotonic() >= end:
                    return 124
                hold.refresh(run)
                if watch is not None:
                    watch.update()
    except Stopped:
        # A pair ends its own runner and puts the week's app back. The usual ten seconds before a KILL can end in the middle of the install.
        until = (env or {}).get("BENCH_BESIDE_UNTIL")
        if until and run.p.poll() is None:
            with contextlib.suppress(ProcessLookupError, subprocess.TimeoutExpired):
                run.p.terminate()
                run.p.wait(timeout=max(0, float(until) - time.time()))
        raise
    finally:
        try:
            hold.ended(run)
        finally:
            drop_sends()
            serial = (env or {}).get("BENCH_ANDROID_SERIAL")
            if rc != 0 and serial and all(phone_line.names_pid(p, os.getpid()) for p in hold.names):
                end_phone_engines(serial)       # never on a phone another process has taken (HoldLost)


def run_matrix(cells, platform, campaign, env, timeout_s, dry, ddp=None, watch=None, hold=None):
    # a lab unit (ddp = its catalog id): the android rows as Device Run sessions, android/ddp/run_ddp.py
    target = ["--ddp", ddp] if ddp else ["--platform", platform]
    cmd = ["gtimeout", "--kill-after=60", str(int(timeout_s)),
           os.path.join(ROOT, "bench"), "matrix", cells] + target + ["--campaign", campaign]
    log("$ " + " ".join(cmd) + "   env: " + " ".join(f"{k}={v!r}" for k, v in env.items()))
    if dry:
        return 0
    if env.get(SUMMARY_LATER):
        leave_summary({k: env[k] for k in (WAIT_TOOL, "QUIET_RANKS", "QUIET_LOCK") if k in env})
    e = dict(os.environ)
    e.update(env)
    # the runners' progress lines (cells, rounds, gate verdicts) go to the job
    # log through a pipe; unbuffered, or they arrive in 8 KB chunks hours late
    # (first S26 run, 2026-09-08: round markers invisible until exit)
    e["PYTHONUNBUFFERED"] = "1"
    # every step of a phone's run on this host in one number: they run beside this host's measurements
    with light_step(f"{os.path.basename(cells)}, all steps of the run", env=env, logger=log, limit=None):
        rc = run_logged(cmd, e, watch) if hold is None else run_on_phone(hold, cmd, e, watch)
    log(f"bench matrix exit {rc}")
    if watch is not None:
        watch.update()
    return rc


def run_profile(cells, campaign, env, timeout_s, dry, watch=None, hold=None):
    """A retake's per-op profile (docs/dashboard-autopilot-v1.md §8): `./bench profile <cells>
    --campaign <campaign>` writes, per android litert-lm native-benchmark row of the file, a control
    run and its profile into <campaign>-android/profiles/ (scripts/why_slow/,
    docs/profiling-subcommand-design.md); the control's record is an ordinary speed run of the same
    sitting, the profiled twin's never is; the file's other rows are listed in profiles/SKIPPED.txt."""
    cmd = ["gtimeout", "--kill-after=60", str(int(timeout_s)),
           os.path.join(ROOT, "bench"), "profile", cells, "--campaign", campaign]
    log("$ " + " ".join(cmd) + "   env: " + " ".join(f"{k}={v!r}" for k, v in env.items()))
    if dry:
        return 0
    e = dict(os.environ)
    e.update(env)
    e["PYTHONUNBUFFERED"] = "1"
    rc = run_logged(cmd, e, watch) if hold is None else run_on_phone(hold, cmd, e, watch)
    log(f"bench profile exit {rc}")
    if watch is not None:
        watch.update()
    return rc


def device_env(dev, entry=None):
    env = dict(dev.get("env", {}))
    # Each consumer accepts one extra catalog file. The entry can replace the device's
    # default for its own payload, and a caller's explicit catalog still takes precedence.
    if entry and entry.get("extra_catalog"):
        env["BENCH_EXTRA_CATALOG"] = entry["extra_catalog"]
    if os.environ.get("BENCH_EXTRA_CATALOG"):
        env["BENCH_EXTRA_CATALOG"] = os.environ["BENCH_EXTRA_CATALOG"]   # named, so the run's log shows it
    if dev["platform"] == "android":
        env["BENCH_ANDROID_SERIAL"] = dev["serial"]
        env["BENCH_CPU_MASK"] = dev.get("cpu_mask", "f0")  # "" = unmasked (S26)
    elif dev["platform"] == "iphone":
        env["BENCH_UDID"] = dev["udid"]
        env["APP"] = dev["app"]
    return env


def extra_catalog_models(env):
    """The effective extra catalog's model metadata, keyed by runtime and id."""
    catalog = env.get("BENCH_EXTRA_CATALOG")
    if not catalog:
        return {}
    try:
        with open(os.path.join(ROOT, os.path.expanduser(catalog)), encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as e:
        raise ConfigError(f"extra catalog {catalog}: {e}") from e
    return {(runtime, model["id"]): model for runtime, models in data.items()
            if not runtime.startswith("_") for model in models}


def storage_catalog(dev, cells_file):
    """Legacy files keep their literal model IDs for storage checks."""
    entry = plan_entry(dev, cells_file) if dev else None
    return extra_catalog_models(device_env(dev, entry)) if entry and entry.get("extra_catalog") else {}


def campaign_rel(campaign, platform):
    return f"results/raw/{campaign}-{PLATFORM_TOKEN[platform]}"


# ---------------------------------------------------------------- admission

# how far back load_rows looks for sittings of the job that the summary does not hold yet: a week and a day
UNSUMMARIZED_DAYS = 8


def load_rows(path=None):
    """The summary's rows, plus those of the job's own sittings of the last days that it does not hold: its rebuild
    waits for this host's measurement window (after_phone), and a firing that is ended before it leaves none."""
    path = SUMMARY_CSV if path is None else path
    import other_repository
    if os.path.exists(path):
        with open(path) as fh:
            rows = list(csv.DictReader(fh))
        if path != SUMMARY_CSV:
            return in_cells(rows)
        built = os.stat(path).st_mtime
    elif path == SUMMARY_CSV and other_repository.route(ROOT):
        rows, built = [], 0
    else:
        return []
    known = {r["campaign"] for r in rows}
    missing = other_repository.missing(ROOT, known)
    raw = os.path.join(ROOT, "results", "raw")
    since = (datetime.date.today() - datetime.timedelta(days=UNSUMMARIZED_DAYS)).isoformat()
    for name in sorted(os.listdir(raw)) if os.path.isdir(raw) else ():
        rel_path = f"results/raw/{name}"
        if rel_path in missing:
            if not os.path.exists(os.path.join(raw, name, "compare.json")):
                rows.extend(campaign_rows(rel_path))
            continue
        if "-dashboard-v1-" not in name or name < since:
            continue
        try:
            ended = os.stat(os.path.join(raw, name, "SESSION.json")).st_mtime
        except OSError:
            continue
        # another phone's sitting may rebuild the summary while this one still writes records
        if rel_path in known and ended <= built or os.path.exists(os.path.join(raw, name, "compare.json")):
            continue
        rows = [r for r in rows if r["campaign"] != rel_path] + campaign_rows(rel_path)
    return in_cells(rows)


def mark_comparison(rel_path, manifest):
    """Copy a comparison's manifest into a campaign dir as compare.json, before the dir's first record: an
    interrupted sitting is left out of the public summary too."""
    directory = os.path.join(ROOT, rel_path)
    os.makedirs(directory, exist_ok=True)
    shutil.copyfile(manifest, os.path.join(directory, "compare.json"))


def campaign_rows(rel_path, *, first_launches=True):
    """The rows build_summary.py writes for one campaign dir, read from the dir's records alone."""
    rows = [row for _, _, row in build_summary.measurement_rows(os.path.join(ROOT, rel_path), campaign=rel_path,
                                                                first_launches=first_launches)]
    return [build_summary.as_csv_row(row) for row in build_summary.with_first_tokens(rows)]


def sitting_rows(dirs, *, first_launches=True):
    """The summary's rows with those of the campaign dirs in `dirs` read from the records themselves: a sitting reads
    its own anchor and cells before any summary holds them (the rebuild comes after the phone is given back, and
    leaves a comparison out)."""
    own = {}
    for rel_path in dirs:
        rows = campaign_rows(rel_path, first_launches=first_launches)
        if rows:
            own[rel_path] = rows
    return [r for r in load_rows() if r["campaign"] not in own and (first_launches or r.get("made_again") != build_summary.FIRST)] + [r for rows in own.values() for r in rows]


def session_stats(rows, regime):
    """(median, n, thermal states) of one cell's rows in one session, on the
    same basis as arm_row: firstEver out, a run its flags end out (run_flags),
    zero decode out, warm = coldRun False, cold = coldRun True."""
    want_cold = "True" if regime == "cold" else "False"
    vals, states = [], set()
    for r in rows:
        if r.get("first_ever") == "True" or r.get("cold_run") != want_cold or run_flags.left_out(r):
            continue
        try:
            v = float(r["decode_tps"] or 0)
        except ValueError:
            continue
        if v <= 0:
            continue
        vals.append(v)
        states.add(r.get("thermal_initial") or "nominal")
    return (statistics.median(vals) if vals else None), len(vals), sorted(states)


def counted_stats(rows):
    """session_stats of the pass that counts, where the launches of a session do their task twice (counted_pass: a phone's second
    pass, same-state-rule); None where no row names such a pass: those records have the one pass session_stats reads."""
    if not any(r.get("counted_pass") for r in rows):
        return None
    return session_stats([r for r in rows if r.get("counted_pass") and str(r.get("launch_pass")) == str(r["counted_pass"])], "warm")


def unknown_flags(rows):
    """What scripts/run_flags.py says of the flags it does not know on these summary rows, one text a flag."""
    return run_flags.unknown((r.get("source"), run_flags.row_flags(r)) for r in rows)


def anchor_cells(schedule, platform):
    plat = PLATFORM_TOKEN[platform]
    cells = [c for c in load_cells(os.path.join(ROOT, schedule["anchors"]))
             if c["platform"] == plat and c["anchor"] and not c["exclude"]]
    # the primary anchor is a non-litert arm (the engine most often under
    # test); its runtime's own anchor is recorded alongside, not gating
    cells.sort(key=lambda c: c["runtime"] == "litert-lm")
    return cells


def engine_version_of(rows):
    """The engine build stamped on a session's rows of one cell (the witness,
    which may differ from the pin registry); None when no row carries one.
    One session runs one cell on one build; if rows ever disagree, the build
    most of them carry."""
    counts = collections.Counter(r.get("engine_version") or "" for r in rows)
    counts.pop("", None)
    return counts.most_common(1)[0][0] if counts else None


def reference_note(p):
    """Tail of an admission reason: what the primary anchor was judged against."""
    engine = p["engine_version"]
    if p["ratio"]:
        return f"ratio {p['ratio']:.3f} vs reference" + (
            f" ({engine})" if engine else " (anchor rows unstamped: reference of any build)")
    if p["reference_any_version"]:
        ran = p["reference_any_version"]["engine_version"] or "unstamped rows"
        return (f"first session with engine version {engine} on this device "
                f"(newest admitted session ran {ran})")
    return "first session on this device"


def tracked_campaign_dirs():
    """The campaign dirs that origin/main tracks, with push_bench off the index (dashboard_post.public_dirs), or None if Git cannot
    list them."""
    import dashboard_post as post
    push = post.load_switch(os.path.join(ROOT, post.SWITCH_REL))["push_bench"]
    names = post.public_dirs(ROOT, push)
    if names is not None:
        names.update(post.other.folders(ROOT, push))
    if names is None:
        log("WARN could not list tracked campaigns in results/raw; using unfiltered admission references")
    return names


COUNTED_WORDS = "the second pass, which counts"


def admit(schedule, dev, campaign_rel_path, platform, sitting=()):
    """Compare this session's primary anchor with the newest admitted
    session's on the same device whose anchor ran the same engine build.
    `sitting`: the campaign dirs this sitting has written (the post commits them together);
    when git can list them, a reference is a public dir or one of these.
    details["unknown_flags"], when this dir's runs carry flags scripts/run_flags.py does not know: they cost
    their own runs, and an anchor they leave short says so in its reason.
    First passes are compared with first passes. Where the launches of this session do their task twice, the pass
    that counts is held to the same three bars, against the newest session that has one too (details "counted").
    Returns (admitted, reason, details)."""
    adm = schedule.get("admission", {})
    min_runs = int(adm.get("min_anchor_runs", 2))
    collapse = float(adm.get("collapse_ratio", 0.5))
    tol = float(adm.get("thermal_tolerance_pct", 5.0)) / 100.0
    rows = sitting_rows(sorted({campaign_rel_path, *sitting}))
    admitted_map = load_admission()
    tracked = tracked_campaign_dirs()
    page_only = set(schedule.get("page_only_campaigns", []))
    sitting_dirs = set(sitting)
    plat = CSV_PLATFORM[PLATFORM_TOKEN[platform]]
    regime = REGIME[PLATFORM_TOKEN[platform]]
    ident = dev["identifier"]
    details = {"regime": regime, "anchors": []}
    unknown = unknown_flags(r for r in rows if r["campaign"] == campaign_rel_path)
    if unknown:
        details["unknown_flags"] = unknown
    anchors = anchor_cells(schedule, platform)
    if not anchors:
        return True, "no anchor cell defined for this platform", details
    primary = anchors[0]
    for c in anchors:
        # a newer release measured beside the anchor's cell is no anchor run, in this session or an earlier one
        of_cell = [r for r in rows if r["device"] == ident and r["runtime"] == c["arm"]
                   and r["model_id"] == c["model_id"] and r["task"] == c["task"]
                   and not is_beside_capture(r["platform"], c["arm"], c["model_id"], c["task"], r.get("source"))]
        mine = [r for r in of_cell if r["campaign"] == campaign_rel_path]
        med, n, states = session_stats(mine, regime)
        second = counted_stats(mine)
        if c is primary:
            unknown_anchor = unknown_flags(mine)
        engine = engine_version_of(mine)
        # candidates: every admitted earlier session with this cell on this
        # device, newest first
        by_camp = {}
        for r in of_cell:
            if (r["platform"] == plat and os.path.basename(r["campaign"]) not in page_only
                    and r["campaign"] != campaign_rel_path
                    and (tracked is None or os.path.basename(r["campaign"]) in tracked
                         or r["campaign"] in sitting_dirs)
                    and admitted_map.get(r["campaign"], True)):
                by_camp.setdefault(r["campaign"], []).append(r)
        newest_first = sorted(by_camp, key=lambda k: max(x["timestamp"] or "" for x in by_camp[k]),
                              reverse=True)

        def usable(camp):
            rmed, rn, rstates = session_stats(by_camp[camp], regime)
            if rmed is None or rn < min_runs:
                return None
            return {"campaign": camp, "median": rmed, "n": rn, "thermal": rstates,
                    "engine_version": engine_version_of(by_camp[camp])}

        def counted_of(camp):
            cmed, cn, _ = second and counted_stats(by_camp[camp]) or (None, 0, [])
            return {"campaign": camp, "median": cmed, "n": cn} if cn >= min_runs else None

        # The reference must have run the anchor on the same engine build as
        # this session (its stamped build).
        # No admitted session on this build = first session on it. The session
        # the build-blind rule would have taken stays in the record as
        # reference_any_version, so the exclusion can be read back. Rows with
        # no stamp (pre-v1) never match; a session whose own anchor rows carry
        # no stamp is judged against any build, and its reason says so.
        ref = ref_nominal = ref_any = ref_counted = nominal_counted = None
        for camp in newest_first:
            cand = usable(camp)
            if cand is None:
                continue
            if ref_any is None:
                ref_any = cand
            if engine is not None and cand["engine_version"] != engine:
                continue
            if ref is None:
                ref = cand
            nominal = all(s in ("nominal", "") for s in cand["thermal"])
            if ref_nominal is None and nominal:
                ref_nominal = cand
            ref_counted = ref_counted or counted_of(camp)
            nominal_counted = nominal_counted or (counted_of(camp) if nominal else None)
            if ref and ref_nominal and (nominal_counted or not second):
                break
        details["anchors"].append({"cell": f"{c['arm']} {c['model_id']} {c['task']}",
                                   "primary": c is primary, "median": med, "n": n,
                                   "thermal": states, "engine_version": engine,
                                   "reference": ref, "reference_nominal": ref_nominal,
                                   "reference_any_version": ref_any,
                                   "ratio": (med / ref["median"]) if med and ref else None,
                                   **({"counted": {"median": second[0], "n": second[1], "reference": ref_counted,
                                                   "reference_nominal": nominal_counted,
                                                   "ratio": (second[0] / ref_counted["median"]) if second[0] and ref_counted else None}}
                                      if second else {})})
    p = details["anchors"][0]
    if p["median"] is None or p["n"] < min_runs:
        return False, "; ".join(["anchor-short", *unknown_anchor]), details
    second = p.get("counted")
    if second and second["n"] < min_runs:
        return False, "; ".join([f"anchor-short: {COUNTED_WORDS}, came in {second['n']} launches", *unknown_anchor]), details
    if p["reference"] and p["median"] < collapse * p["reference"]["median"]:
        return False, "anchor-collapse", details
    if second and second["reference"] and second["median"] < collapse * second["reference"]["median"]:
        return False, (f"anchor-collapse: {COUNTED_WORDS}, at {second['median']:.1f} against {second['reference']['median']:.1f} "
                       "tok/s; the first pass is within the limit"), details
    hot = [s for s in p["thermal"] if s not in ("nominal", "")]
    if hot:
        rn = p["reference_nominal"]
        cn = second and second["reference_nominal"]
        if rn and abs(p["median"] / rn["median"] - 1) <= tol and cn and abs(second["median"] / cn["median"] - 1) > tol:
            return False, (f"anchor-thermal: {COUNTED_WORDS}, at {second['median']:.1f} against {cn['median']:.1f} tok/s; "
                           "the first pass is within the limit"), details
        if rn and abs(p["median"] / rn["median"] - 1) <= tol:
            return True, (f"non-nominal start ({','.join(hot)}) admitted: anchor within "
                          f"{tol*100:.0f}% of the newest all-nominal session on this build"), details
        return False, "anchor-thermal", details
    return True, "anchor nominal, " + reference_note(p), details


# ---------------------------------------------------------------- storage rotation

_RUNNER = []


def phone_runner():
    """android/bench/run_cell.py, loaded once. The phone runner is the one owner of what a cells row needs on the phone:
    how a copy is named there, where this host has it, and whether the phone holds it (cell_copies, phone_states,
    device_prefix, push_verified). The job asks it; it answers none of these itself."""
    if not _RUNNER:
        folder = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "android", "bench")
        if folder not in sys.path:
            sys.path.append(folder)
        import run_cell
        _RUNNER.append(run_cell)
    return _RUNNER[0]


def part_rows(cells_file, dev=None, every=False):
    """The Android rows of a cells file that run on `dev`, as they run there (on_phone) -> (row, its Hub repo: the entry's catalog may name another
    than the model id). A row whose exclude-on= names the device does not run there (run_campaign.skip_on_device);
    `every` lists it too."""
    catalog = storage_catalog(dev, cells_file)
    key = device_key_of(dev) if dev else None
    for c in on_phone(load_cells(os.path.join(ROOT, cells_file)), dev):
        if c["platform"] != "android" or c["exclude"] or (not every and key is not None and key in c["exclude_on"]):
            continue
        yield c, catalog.get((c["runtime"], c["model_id"]), {}).get("hfRepoId", c["model_id"])


def row_copies(c, repo):
    """The model files one row (part_rows) needs on the phone: [run_cell.Copy]."""
    copies = phone_runner().cell_copies(c["model_id"], c["runtime"], c["opts"].get("file"), c["opts"].get("revision"), repo)
    if c["opts"].get("drafter") == "on" and c["opts"].get("drafter-file"):      # its helper model, a second file
        copies += phone_runner().cell_copies(c["model_id"], c["runtime"], c["opts"]["drafter-file"], None, repo)
    return copies


def part_copies(cells_file, dev=None):
    """Every model file a run of `cells_file` needs on phone `dev`: run_cell.Copy, one per path on the phone."""
    seen = {}
    for c, repo in part_rows(cells_file, dev):
        for copy in row_copies(c, repo):
            seen.setdefault(copy.path, copy)
    return list(seen.values())


def host_lacks(cells_file, dev=None):
    """([the model files of a run that this host has no copy of], whether the rest of the run can go on: its session
    anchor has its files, and one other row at least, when it has others). A row that only came along (came_along) counts for
    neither. In the no-send window and in the evening
    nothing is downloaded, so such a file comes only when someone fetches it: the runner leaves its rows out
    (run_campaign.no_file, not_run.NO_FILE), and the other rows of the run do not wait for it."""
    names, anchor, others, came = [], True, [], side_by_side.along(os.path.join(ROOT, cells_file))
    for c, repo in ((c, repo) for c, repo in part_rows(cells_file, dev) if c["line"] not in came):
        out = [copy_name(x) + (f" ({x.why})" if x.why not in ("", measured_files.ABSENT) else "")
               for x in row_copies(c, repo) if not x.local]
        names += [n for n in out if n not in names]
        if c["anchor"]:
            anchor = anchor and not out
        else:
            others.append(not out)
    return names, anchor and (any(others) or not others)


def cannot_run(cells_file, dev, tools, at=None):
    """The line numbers of a list's rows that cannot run at `at` (default now): the tool is not on the phone (`tools`: {tool: words}), or
    this host has no copy of the model file while nothing is downloaded."""
    lines = {c["line"] for c, repo in part_rows(cells_file, dev) if any(not x.local for x in row_copies(c, repo))} if no_send_until(at) else set()
    return lines | {c["line"] for c, tool in phone_tools(cells_file, dev) if tool in (tools or {})}


def leave_idle_out(cells_file, dev, tools):
    """Before a list of rows that are measured again starts: a row that only came along and cannot run now, for want of its model file
    or its tool (`tools`: {tool: words}), goes out of it, and so does one that no due row is left for. The runner would list the first as a
    row without a number, though it has one; what is due runs alone (scripts/side_by_side.py)."""
    path = os.path.join(ROOT, cells_file)
    if not side_by_side.along(path):
        return
    for rows, why in zip(side_by_side.idle(path, cannot_run(cells_file, dev, tools), device_key_of(dev)), (
            "it cannot run now, the row that is due runs without it", "the row that is due cannot run now")):
        if rows:
            side_by_side.take_out(path, rows, why)
            log(f"left out of {cells_file}: {why}: {'; '.join(rows)}")


def host_lacks_words(names, rest):
    return (f"not on this host, and nothing is downloaded now: {', '.join(names)}: "
            + ("its rows stay out, the rest of the run goes on" if rest else "nothing of the run is left"))


def rows_lacking(cells_file, dev=None):
    """[{"said": words}] of the rows of a run whose model file this host has no copy of, in the words the runner has for them
    (run_cell.lacks; not_run.file_lines reads those of a run that was made)."""
    said = (phone_runner().lacks(c["model_id"], c["runtime"], c["opts"].get("file"), c["opts"].get("revision"), repo)
            for c, repo in part_rows(cells_file, dev))
    return [{"said": words} for words in said if words]


def copy_name(copy):
    """A copy's path under models/, as the logs name it; a side build's is engines/<label>."""
    return copy.path.removeprefix(ANDROID_DEV_DIR + "/").removeprefix("models/")


def android_names(cells_file, dev=None, every=False):
    """(what the model files of a cells file begin with under models/ on the phone (run_cell.device_prefix), the weight
    caches LiteRT-LM writes for those it runs on the CPU: <that>@, or <that>@<build> for a side build's own
    (android_sizes)). `every`: the rows excluded on `dev` too."""
    files, cached = set(), set()
    for c, _ in part_rows(cells_file, dev, every=every):
        if c["opts"].get("file"):
            name = phone_runner().device_prefix(c["model_id"], c["runtime"], c["opts"]["file"])
            files.add(name)
            if c["runtime"] == "litert-lm" and c["opts"].get("backend", "cpu") == "cpu":
                cached.add(f"{name}@{c['opts'].get('engine-build', '')}")
        if c["opts"].get("drafter-file"):
            files.add(phone_runner().device_prefix(c["model_id"], c["runtime"], c["opts"]["drafter-file"]))
    return files, cached


def android_models_of(cells_file, dev=None):
    """What the storage steps keep and drop by: the names of a cells file's model files and of the weight caches its rows
    write (android_names), the rows excluded on `dev` included."""
    files, cached = android_names(cells_file, dev, every=True)
    return files | cached


def of_models(name, prefixes):
    """Whether an entry of models/ belongs to one of the models `prefixes` (android_models_of): the copy itself, or a
    marker, an engine cache or an input beside it. A CPU weight cache belongs to <model>@ alone, a side build's,
    <name>@<build>, to <model>@<build>: a run that has the file on the GPU only neither counts nor keeps one."""
    name, _, build = name.partition("@")
    cache = "xnnpack_cache" in name
    prefixes = [p for p, at, b in (p.partition("@") for p in prefixes) if bool(at) == cache and b == build]
    return any(name == p or name.startswith((p + "_", p + ".")) for p in prefixes)


def android_lacks(serial, cells_file, dev=None, mine=False):
    """[(Copy, state)] of the model files a run of `cells_file` would have to send first, by the runner's own check
    (run_cell.phone_states): not there, there with other bytes, or with no copy on this host to check it against. A file
    whose bytes were never checked at its size and time is hashed on the phone when the phone is this sitting's (`mine`)
    and counts as there until then. None when the phone's files cannot be read; no models folder yet = every file."""
    rc = phone_runner()
    try:
        states = rc.phone_states(part_copies(cells_file, dev), serial, settle=mine)
    except (OSError, RuntimeError, subprocess.SubprocessError) as e:
        log(f"the phone's copies for {os.path.basename(cells_file)} could not be read: {type(e).__name__}: {e}")
        return None
    return [(c, s) for c, s in states if s not in (rc.HELD, rc.UNHASHED)]


def lacks_words(lacks):
    """The copies android_lacks names, for a log line."""
    if lacks is None:
        return "its model files unreadable"
    absent = phone_runner().ABSENT
    return ", ".join(copy_name(c) + ("" if s == absent else f" ({s})") for c, s in lacks)


def android_sizes(serial):
    """{name under models/: GB} of what the phone holds there, as the job counts space (KiB / 10^6), and {name@build: GB}
    of the weight caches the LiteRT-LM side builds keep for those files in their own folders (run_cell.side_model_path);
    {} with no models folder, None when it cannot be read."""
    rc, out = sh(adb_cmd(serial, "shell", f"cd {ANDROID_DEV_DIR}/models 2>/dev/null && du -sk ./* 2>/dev/null; "
                         f"cd {ANDROID_DEV_DIR} 2>/dev/null && du -sk engines/*/models/*xnnpack_cache* 2>/dev/null; "
                         "echo DONE"), timeout=120)
    lines = out.splitlines()
    if rc != 0 or "DONE" not in [ln.strip() for ln in lines]:
        return None
    sizes = {}
    for ln in lines:
        p = ln.split(None, 1)
        if len(p) == 2 and p[0].isdigit() and p[1].strip().startswith("./"):
            sizes[p[1].strip()[2:]] = int(p[0]) / 1e6
        elif len(p) == 2 and p[0].isdigit() and (m := re.fullmatch(r"engines/([^/]+)/models/(.+)", p[1].strip())):
            sizes[f"{m[2]}@{m[1]}"] = int(p[0]) / 1e6
    return sizes


def cache_markers(cache, markers):
    """Of `markers` (names under markers/), those that say the CPU weight cache `cache` (a name of android_sizes) is built:
    its file's, of every CPU arm, for the same build (run_cell.litert_marker). They go with it, in the same command and
    first: while the file stays nothing else removes them, and the run that builds the cache again would be recorded
    firstEver false and count as speed. [] for an entry that is no weight cache."""
    name, _, build = cache.partition("@")
    file = re.fullmatch(r"(.+?)(_\d+_\d+)?[._]xnnpack_cache.*", name)
    if not file:
        return []
    of_build = rf"\.{re.escape(build)}\.sidecache(\..+)?" if build else r"(?!.*\.sidecache)(\..+)?"
    model = file[1].removesuffix("_prompt-text.litertlm")
    prompt = "-prompt-text" if model != file[1] else ""
    return [m for m in markers if re.fullmatch(rf"{re.escape(model)}\.cpu(-\w+)?{prompt}{of_build}\.cachebuilt", m)]


def phone_markers(serial):
    """The names under markers/ on the phone; None when they cannot be read."""
    rc, out = sh(adb_cmd(serial, "shell", f"ls {ANDROID_DEV_DIR}/markers 2>/dev/null; echo DONE"), timeout=60)
    lines = [ln.strip() for ln in out.splitlines()]
    return [ln for ln in lines if ln.endswith(".cachebuilt")] if rc == 0 and "DONE" in lines else None


def android_drop(serial, names, dry):
    """Delete entries of models/ (`names`: {name: GB}) with their firstEver markers (they go with the engine caches, or
    the next run 1 rebuilds a cache unlabelled and pools as speed; a weight cache that goes alone: cache_markers) and the
    program caches the side builds keep for them in their own folders (named after the copy's time: the next copy would
    not find them). A weight cache whose markers cannot be read stays. Raw records are never touched; the host's copy is
    sent again when a cells file needs it."""
    markers = phone_markers(serial) if any("xnnpack_cache" in n for n in names) else []
    for name, gb in names.items():
        if markers is None and "xnnpack_cache" in name:
            log(f"WARN {name}: not deleted, the phone's firstEver markers could not be read")
            continue
        built = "".join(f"{ANDROID_DEV_DIR}/markers/{shlex.quote(m)} " for m in cache_markers(name, markers or []))
        cmd = (f"rm -rf {built}{ANDROID_DEV_DIR}/models/{shlex.quote(name)} "
               f"{ANDROID_DEV_DIR}/markers/{shlex.quote(name)}.*.cachebuilt "
               f"{ANDROID_DEV_DIR}/engines/*/models/{shlex.quote(name)}_*cache*")
        if "@" in name:     # the weight cache of a side build (android_sizes)
            cache, _, build = name.rpartition("@")
            cmd = f"rm -rf {built}{ANDROID_DEV_DIR}/engines/{shlex.quote(build)}/models/{shlex.quote(cache)}"
        log(("[dry-run] " if dry else "") + f"adb shell {cmd} ({gb:.2f} GB)")
        if not dry:
            sh(adb_cmd(serial, "shell", cmd), timeout=120)


def side_caches(files, dev, beside):
    """{(a model file, a side build)}: the weight caches that the LiteRT-LM rows of the runs `files` leave in a side build's own
    folder; of the rows of a newer release beside the pinned one (`beside`), or of the others."""
    return {(phone_runner().device_prefix(c["model_id"], c["runtime"], c["opts"]["file"]), c["opts"]["engine-build"])
            for f in files for c, _ in part_rows(f, dev, every=True)
            if c["runtime"] == "litert-lm" and "file" in c["opts"] and "engine-build" in c["opts"]
            and ("beside" in c["opts"]) == beside}


def builds_that_go(schedule, dev, cells_file):
    """The builds (beside_guard.build_of) whose weight caches leave the phone when a run of `cells_file` ends: those that
    drop_beside_caches takes away whole."""
    mine = side_caches([cells_file], dev, True)
    stay = {build for _, build in mine & side_caches(weekly_files(schedule, dev), dev, False)} if mine else set()
    return {f"litert-lm/{build}" for _, build in mine} - {f"litert-lm/{build}" for build in stay}


def drop_beside_caches(schedule, dev, files, dry=False, hold=None):
    """Delete what the lines of a newer LiteRT-LM release beside the pinned rows (beside=) of the runs `files` cached on
    the phone, in that build's own folder (run_cell.side_model_path), with its firstEver markers: such a run comes once
    a week and builds them again in minutes, and the later runs of the week need the room. The caches of a build that a
    weekly row without beside= runs on the same file stay, as those of the pinned release do."""
    gone = side_caches(files, dev, True)
    gone -= side_caches(weekly_files(schedule, dev), dev, False) if gone else set()
    if not gone or not (dry or android_prune_has_hold(hold)):
        return
    held = android_sizes(dev["serial"]) or {}
    gb = sum(size for name, size in held.items() if of_models(name, {f"{file}@{build}" for file, build in gone}))
    words = [f"{ANDROID_DEV_DIR}/{at}" for file, build in sorted((shlex.quote(f), shlex.quote(b)) for f, b in gone)
             for at in (f"markers/{file}.*.{build}.sidecache*.cachebuilt", f"engines/{build}/models/{file}_*cache*")]
    log(("[dry-run] " if dry else "") + f"the caches of {', '.join(sorted({build for _, build in gone}))} go, the runs "
        f"beside the pinned release are over: {gb:.1f} GB of weight caches")
    if not dry:
        rc, out = sh(adb_cmd(dev["serial"], "shell", "rm -rf " + " ".join(words)), timeout=120)
        if rc != 0:
            log(f"WARN they could not be deleted ({rc}): {out.strip()[-200:]}")


def weekly_files(schedule, dev):
    """Every cells file of the device's week, its anchors' included: the runs whose models stay on the phone (the prune
    at a sitting's close, the cleanup before a run that lacks space)."""
    files = {schedule["anchors"]} | (set() if device_parts(dev) else set(phase_b_files(schedule, dev, None)))
    for entry in dashboard_plan.plan_entries(dev):
        files |= {entry["cells"], *(entry.get("rungs") or [])}
    return files


def android_prune_has_hold(hold):
    if hold is None:
        log("WARN android prune skipped: this job did not acquire the phone hold")
        return False
    if phone_line.names_pid(hold.path, os.getpid()):
        return True
    log(f"WARN android prune skipped: this job no longer owns the phone hold at {hold.path}")
    return False


def android_prune(serial, dev, dry, schedule=None, hold=None):
    """At sitting close, keep the device's weekly models and their caches/markers.

    `schedule` is the invocation's schedule (including --schedule); standalone
    callers default to the regular weekly plan. Never include the --cells override.
    Real cleanup requires the hold that this job acquired; a dry run only previews it.
    """
    if dev.get("prune", True) is False:
        return
    if not dry and not android_prune_has_hold(hold):
        return
    if schedule is None:
        with open(SCHEDULE) as fh:
            schedule = json.load(fh)
    keep = set()
    for cells_file in sorted(weekly_files(schedule, dev)):
        keep.update(android_models_of(cells_file, dev))
    keep.update(*sent_ahead(device_key_of(dev)).values())    # a retake's or a gap run's file need not be a weekly one
    keep.update(repeat_moved.wanted_models(sys.modules[__name__], schedule, dev))      # nor a wanted pair's (§20)

    beside = weekly_files(schedule, dev)     # what a run that was stopped left: the others' went when they ended
    if dry:
        drop_beside_caches(schedule, dev, beside, dry)
        _android_prune_files(serial, keep, dry)
        return
    # Retain the phone hold while waiting for an interrupted capture's driver
    # and on-device engines to finish. Keep the campaign lock through cleanup.
    lock_path = os.path.join(ANDROID_LOCK_DIR, f"edge-llm-bench-android-{serial}.lock")
    with open(lock_path, "a") as lock:
        deadline = time.monotonic() + ANDROID_PRUNE_WAIT_S
        waiting = None
        while android_prune_has_hold(hold):
            left = deadline - time.monotonic()
            if left <= 0:
                log(f"WARN android prune skipped after {ANDROID_PRUNE_WAIT_S}s: {waiting}; "
                    "will retry at the next sitting")
                return
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                reason = "campaign lock held"
            else:
                rc, out = sh(adb_cmd(serial, "shell", "ps -A"), timeout=min(60, left))
                if rc != 0:
                    reason = "phone process list unavailable"
                elif ENGINES_RE.search(out):
                    reason = "engine processes running"
                else:
                    if android_prune_has_hold(hold):
                        drop_beside_caches(schedule, dev, beside, hold=hold)
                        _android_prune_files(serial, keep, dry, hold=hold)
                    return
            if reason != waiting:
                log(f"android prune waiting up to {ANDROID_PRUNE_WAIT_S}s: {reason}")
                waiting = reason
            left = deadline - time.monotonic()
            if left > 0:
                time.sleep(min(ANDROID_PRUNE_POLL_S, left))


def _android_prune_files(serial, keep, dry, hold=None):
    # ONNX model paths name variants inside one repository directory. Keep the
    # top-level directory and all its contents, along with caches and .sha256
    # side files of kept bases.
    keep = {base.split("/", 1)[0] for base in keep}
    builds = {base for base in keep if "@" in base}

    def kept(name):
        return any(name == base or name.startswith((base + "_", base + ".", base + "/")) for base in keep)

    prefix = "[dry-run] " if dry else ""
    log(prefix + f"android prune: free before: {_gb(android_free_gb(serial))} GB")
    try:
        # Enumerate files without following symlinks. Only files in the three
        # model/cache locations are eligible; directories and binaries elsewhere
        # are never removed. NUL separators preserve spaces in names.
        root = shlex.quote(ANDROID_DEV_DIR)
        cmd = (f"for d in {root}/models {root}/markers {root}/engines; do "
               '[ ! -d "$d" ] || find "$d" -type f -print0 || exit 1; done')
        rc, out = sh(adb_cmd(serial, "shell", cmd), timeout=120)
        if rc != 0 or (out and not out.endswith("\0")):
            log(f"WARN android prune: could not list model files ({rc})")
            return
        at = f"{ANDROID_DEV_DIR}/markers/"
        markers = [p[len(at):] for p in sorted(out.split("\0")) if p.startswith(at)]
        for path in sorted(out.split("\0")):
            if not path.startswith(ANDROID_DEV_DIR + "/"):
                continue
            parts = path[len(ANDROID_DEV_DIR) + 1:].split("/")
            if any(p in ("", ".", "..") for p in parts):
                continue
            if len(parts) >= 2 and (parts[0] == "models" or (parts[0] == "markers" and path.endswith(".cachebuilt"))):
                name = "/".join(parts[1:])
            elif (len(parts) >= 4 and parts[0] == "engines" and parts[2] == "models"
                  and ("xnnpack_cache" in parts[-1] or "program_cache" in parts[-1]
                       or parts[-1].endswith(".cache"))):
                # under an engine, only runtime caches go: an engine's own files stay whatever their names
                name = "/".join(parts[3:])
                if "xnnpack_cache" in parts[-1] and not of_models(f"{name}@{parts[1]}", builds):
                    name = f"{name}@{parts[1]}"     # of a build no weekly row runs on the CPU
            else:
                continue
            if "@" not in name and kept(name):
                continue
            # a build's cache goes while its file stays: its markers with it (those of a file that goes are paths of their own)
            built = [at + m for m in cache_markers(name, markers) if kept(m)] if "@" in name else []
            quoted, also = shlex.quote(path), f", with {', '.join(built)}" if built else ""
            rc, size = sh(adb_cmd(serial, "shell", f"stat -c %s {quoted}"))
            if rc != 0 or not size.strip().isdigit():
                log(f"WARN android prune: could not stat {path} ({rc})")
                continue
            if dry:
                log(f"{prefix}android prune: delete {path} ({size.strip()} bytes){also}")
                continue
            if not android_prune_has_hold(hold):
                return
            rc, out_rm = sh(adb_cmd(serial, "shell", " ".join(["rm -f", *map(shlex.quote, built), quoted])), timeout=120)
            if rc == 0:
                log(f"android prune: deleted {path} ({size.strip()} bytes){also}")
            else:
                log(f"WARN android prune: deletion failed for {path} ({rc}): {out_rm.strip()}")
    finally:
        log(prefix + f"android prune: free after: {_gb(android_free_gb(serial))} GB")


def android_present_gb(serial, cells_file, dev=None, sizes=None):
    """GB the phone holds of what a run of `cells_file` leaves on it: its model copies with what is beside them, and the
    weight caches the run writes itself. One that another run left for a file this one has on the GPU only is not in the
    run's footprint, so it is not part of what is there of it (`sizes`: android_sizes, read when not given); 0.0 when none
    or unreadable. After a half has run it is the free space that half needs on a phone holding none of it: the measured
    value for schedule.json min_free_gb."""
    sizes = android_sizes(serial) if sizes is None else sizes
    files, cached = android_names(cells_file, dev)
    return sum(gb for name, gb in (sizes or {}).items() if of_models(name, files | cached))


# A run file with no measured floor (schedule.json min_free_gb: a single --cells file, the whole set) starts
# only with room for the model copies it still has to push plus this much. A policy margin for the run's
# engine caches, logs and records, not a measurement (the measured floors are the halves' min_free_gb).
PUSH_HEADROOM_GB = 1.0


def push_need(lacks):
    """(GB, unknown names) of the copies a run still sends (android_lacks): their size on this host, and the names of
    those this host has no copy of (the run downloads them first; their size is not counted). (None, []) when the
    phone's files could not be read: the need is unknown, not every copy."""
    if lacks is None:
        return None, []
    return (sum(os.path.getsize(c.local) for c, _ in lacks if c.local) / 1e9,
            [copy_name(c) for c, _ in lacks if not c.local])


def android_push_need_gb(serial, cells_file, dev=None):
    """push_need of a cells file, read from the phone now."""
    return push_need(android_lacks(serial, cells_file, dev))


GIB_GB = 2 ** 30 / 1e9    # one GiB in the job's GB (free_floor_gib is in GiB)


def night_of(now=None):
    """The night a time belongs to (§13): the date of the evening it began, so the evening step (20:30-01:50) and
    the 02:00 and 05:30 firings after it share one."""
    now = now or datetime.datetime.now()
    return (now - datetime.timedelta(hours=12)).date().isoformat()


def sent_ahead_path(key):
    return os.path.join(LOG_DIR, f"sent-ahead-{key}.json")


def last_evening(key):
    """What the evening step last wrote down for device `key` (save_sent_ahead), of whatever night; {} when unreadable."""
    try:
        with open(sent_ahead_path(key), encoding="utf-8") as fh:
            d = json.load(fh)
    except (OSError, ValueError):
        return {}
    return d if isinstance(d, dict) else {}


def night_list(key, now=None):
    """last_evening when it is tonight's, else {}."""
    d = last_evening(key)
    return d if d.get("night") == night_of(now) else {}


def evening_short(d):
    """{cells file: {"free", "needs", "evenings"}} of an evening's list `d` (last_evening): the runs without room, whatever
    else goes (evening_next `stuck`), and how many evenings in a row found that."""
    return {e["cells"]: e for e in d.get("short") or []
            if isinstance(e, dict) and isinstance(e.get("cells"), str)
            and all(isinstance(e.get(k), (int, float)) for k in ("free", "needs", "evenings"))}


def short_words(e):
    """An entry of evening_short in words, for the ledger and the log: both numbers, and how many evenings in a row."""
    return f"{e['free']:.1f} GB free, needs {e['needs']:.1f} GB, evening {e['evenings']}"


def sent_ahead(key, now=None):
    """{cells file: {on-device basenames}} the evening step (evening_send, `--evening-send`) sent ahead for tonight's
    parts of device `key`; {} when it sent none, or its list is another night's or unreadable."""
    out = {}
    for e in night_list(key, now).get("sent") or []:
        if isinstance(e, dict) and isinstance(e.get("cells"), str):
            out.setdefault(e["cells"], set()).update(b for b in e.get("bases") or [] if isinstance(b, str))
    return out


def free_floor_gb(dev):
    """The free space a part must leave on the phone while it runs (schedule `free_floor_gib`, GiB: the room that
    stays free there, §13) in the job's GB, or None when the device names none."""
    v = dev.get("free_floor_gib")
    return float(v) * GIB_GB if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0 else None


# ---------------------------------------------------------------- session record

def read_lines(path):
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8", errors="replace") as stream:      # a full disk can cut a line inside a character
        return [ln.rstrip("\n") for ln in stream]


def campaign_notes(rel_path):
    d = os.path.join(ROOT, rel_path)
    notes = {}
    for name in ("FAILURES.txt", "FLAGGED.txt", "SKIPPED.txt", "THERMAL_GATE.txt", "BESIDE.txt"):
        lines = read_lines(os.path.join(d, name)) + read_lines(os.path.join(d, "app-path-android", name))
        if lines:
            notes[name.split(".")[0].lower()] = beside_guard.newest(lines) if name == "BESIDE.txt" else lines
    return notes


BESIDE_MINUTES = 51  # what the beside pairs of one Mac run may take at most, as in scripts/bench_matrix_mac.sh


def beside_minutes(part):
    """Minutes the new releases beside the pinned ones may take of a sitting of this part: its own beside_minutes, else the
    runner's default when its list has a beside= row that runs as a pair, else none. The sitting's place in the queue is that
    much longer, so that a pair never costs a pinned row its turn. An ExecuTorch or MLX-LM row with beside= is a row like any
    other, and expected_hours has it."""
    if "beside_minutes" in part:
        return int(part["beside_minutes"])
    # a device without parts names no list of its own
    rows = [ln.split("#", 1)[0].split() for ln in (read_lines(os.path.join(ROOT, part["cells"])) if part.get("cells") else [])]
    pairs = (row for row in rows if row[:1] == ["mac"] and row[1] in MAC_BESIDE_PROGRAMS)
    return BESIDE_MINUTES if any(word.startswith("beside=") for row in pairs for word in row[4:]) else 0


def beside_words(rel_paths):
    """The ledger's words for the two-program pairs of a Mac session (BESIDE.txt), or "": how many counted, and why the
    others did not. They change no verdict: the pinned rows are the session's work."""
    lines = [ln for rel in rel_paths for ln in read_lines(os.path.join(ROOT, rel, "BESIDE.txt"))]
    pairs = sum(ln.startswith("PAIR ") for ln in lines)
    why = collections.Counter(m.group(1) for ln in lines if ln.startswith("REFUSED ")
                              for m in [re.search(r" reason=(\S+)", ln)] if m)
    if not pairs and not why:
        return ""
    return (f"; new release beside the pinned one: {pairs} pair{'' if pairs == 1 else 's'}"
            + (f", {sum(why.values())} refused ({', '.join(f'{w} x{n}' if n > 1 else w for w, n in why.items())})" if why else ""))


def mac_capture_name(c):
    return capture_name(c["runtime"], c["model_id"], c["task"], c["opts"])


def matches_model_file(cell, file):
    """Old phone records without a file still go by their capture and context."""
    listed = cell["opts"].get("file")
    return not file or file == listed or render_dashboard.same_file(cell["platform"], cell["model_id"], listed, file)


def beside_cell_of(cells, platform, arm, model, task, source, model_file=None):
    """The declared beside row owning a record's capture, independently of its engine stamp."""
    name = os.path.basename(source or "").removesuffix(".attempt1")
    for c in cells:
        if not c.get("base_arm") or (c["platform"], c["base_arm"], c["model_id"], c["task"]) != (
                platform, arm, model, task):
            continue
        if not matches_model_file(c, model_file):
            continue
        opts = c["opts"]
        tag = opts["beside"]
        prompt = "__prompt-text" if opts.get("native-prompt") == "text" else ""
        if platform == "mac" and c["runtime"] in MAC_BESIDE_RUNTIMES + MAC_BESIDE_PROGRAMS:
            if name == mac_capture_name(c):
                return c
        elif platform == "linux":
            if name == f"{arm}_{model.replace('/', '_')}_{task}{prompt}__beside{tag}.jsonl":   # run_linux_week.capture_stem
                return c
        elif platform == "android":
            # run_cell.capture_stem: allocation/file hash in round mode or with an explicit context.
            capture_arm = arm + ("-prompt-text" if prompt else "")
            stem = f"{capture_arm}_{model.replace('/', '_')}_{task}"
            ctx = opts.get("context-tokens")
            artifact = hashlib.sha256(opts.get("file", "auto").encode()).hexdigest()
            allocated = f"{stem}__ctx{int(ctx) if ctx else 'default'}_file{artifact}"
            stems = [allocated] if ctx and not task.startswith(("native-", "endurance-")) else [stem, allocated]
            suffix = f"__beside{tag}" + ("__warm" if opts.get("regime") == "warm" else "") + "_"
            # The cold suffix also prefixes __warm; a capture has a single underscore
            # before its timestamp, following the complete regime suffix.
            if name.endswith(".json") and any(name.startswith(s + suffix)
                                              and not name.startswith(s + suffix + "_") for s in stems):
                return c
        elif platform == "windows":
            # run_windows_matrix.WinRow.stem
            if name == (f"{arm}_{model.replace('/', '_')}_{task}{prompt}__beside{tag}"
                        + ("__warm" if opts.get("regime") == "warm" else "")
                        + ("__package" if opts.get("engine") == "package" else "") + ".jsonl"):
                return c
    return None


def measured_cell_key(c):
    """Android lists can repeat an arm, repository and task for different files. Keep each capture slot too."""
    line = c["line"] if c.get("base_arm") or c["opts"].get("sampler") or c["opts"].get("native-prompt") else None
    key = c["arm"], c["model_id"], c["task"], line
    return (*key, c["opts"].get("file")) if c["platform"] == "android" else key


def failed_cells(rel_path, cells_file, dev, out=()):
    """[(cell, why)] of an iPhone run's cells without a record, in the app's own words (the cell's console file); a row
    that did not start (`out`), and one whose re-run the gate deferred, is not among them."""
    d = os.path.join(ROOT, rel_path)
    rows = {measured_cell_key(c): c for c in load_cells(os.path.join(ROOT, cells_file))}
    want, have = recorded_cells(rel_path, cells_file, dev["platform"], dev["identifier"])
    later = {g["cell"] for sub in ("app-path-android", "")
             for g in not_run.gate_lines(read_lines(os.path.join(d, sub, "GATE_DEFERRED.txt")))}
    failed = []
    for key in sorted(want - have, key=lambda k: (rows[k]["line"], k[:3])):
        arm, model, task = key[:3]
        runtime = rows[key]["runtime"]
        pick = rows[key]["opts"].get("sampler")
        text = rows[key]["opts"].get("native-prompt") == "text"
        half = rows[key]["opts"].get("drafter")
        cell = f"{runtime} {model} {task}" + (f" drafter={half}" if half else "")
        if f"{runtime} {model}" in out or cell in later:
            continue
        said = ""
        for name in dict.fromkeys((runtime, arm)):
            suffix = (f"_sampler-{pick}" if pick else "") + ("_prompt-text" if text else "") + (f"_drafter-{half}" if half else "")
            path = os.path.join(d, "console_" + re.sub(r"[/.]", "_", f"{name}_{model}_{task}") + suffix + ".txt")
            if os.path.exists(path):
                with open(path, encoding="utf-8", errors="replace") as fh:
                    said = iphone_store.error_words(fh.read()) or "the app printed no error"
        failed.append((cell + (f" sampler={pick}" if pick else "") + (" native-prompt=text" if text else ""), said or "not started"))
    return failed


def failed_words(failed, most=3):
    """`failed` (failed_cells) for a ledger line: each reason once, with the cells it stopped."""
    by = {}
    for cell, why in failed:
        by.setdefault(why, []).append(cell)
    return "; ".join(f"{why}: {', '.join(cells[:most])}" + (f" and {len(cells) - most} more" if len(cells) > most else "")
                     for why, cells in by.items()).replace("\t", " ")


# reasons that another try half an hour later meets again
LASTING = (iphone_store.FULL, iphone_store.SILENT, iphone_store.HALF, BOXED, "is not on the phone")


def lasting(reason):
    return any(words in reason.partition("; ")[0] for words in LASTING)


def recorded_cells(rel_path, cells_file, platform, ident, key=None):
    """(the cells the device was to run, the cells with a record), two sets (cells_measured)."""
    want, have = cells_measured(rel_path, cells_file, platform, ident, key)
    return set(want), set(have)


def cells_wanted(cells, plat, key=None):
    """{cell: it} of a list's cells that a device was to run: the rows of the platform (`plat`, a row's first word) minus
    its excluded/manual rows and, on Android, the rows exclude-on= names for that device. The Mac skips unsupported
    beside rows."""
    return {measured_cell_key(c): c
            for c in cells if c["platform"] == plat and not c["exclude"]
            and not (plat == "android" and key and key in c["exclude_on"])
            and not (plat == "mac" and c.get("base_arm") and c["runtime"] not in MAC_BESIDE_RUNTIMES)}


def cells_measured(rel_path, cells_file, platform, ident, key=None, numbers=False):
    """({cell: it} the device was to run (cells_wanted), {cell: records}, those with a number when `numbers`). Each
    supported beside row needs records in its own capture file, as named in the summary's source column."""
    plat = PLATFORM_TOKEN[platform]
    cells = load_cells(os.path.join(ROOT, cells_file))
    want = cells_wanted(cells, plat, key)
    planned = collections.defaultdict(list)
    for k, cell in want.items():
        planned[k[:3], cell["opts"].get("native-prompt") == "text"].append(cell)
    have = collections.Counter()
    for r in sitting_rows([rel_path], first_launches=False):
        if r["campaign"] == rel_path and r["device"] == ident:
            if numbers and (not any(float(r.get(n) or 0) > 0 for n in ("decode_tps", "prefill_tps"))
                            or r.get("counted_pass") and r.get("first_ever") == "True"):     # it built a cache: one more is made for it
                continue
            file = r.get("model_file")
            c = beside_cell_of(cells, plat, r["runtime"], r["model_id"], r["task"], r.get("source"), file)
            if c is None and is_beside_capture(plat, r["runtime"], r["model_id"], r["task"], r.get("source")):
                continue
            slot = c["arm"] if c else r["runtime"], r["model_id"], r["task"]
            candidates = [cell for cell in planned[slot, text_prompt(r)] if matches_model_file(cell, file)]
            matches = [cell for cell in candidates
                       if (not c or c["line"] == cell["line"])
                       and (not cell["opts"].get("sampler") or cell["opts"]["sampler"] == sampler_of(r))
                       and (not cell["context_tokens"] or cell["context_tokens"] == r.get("context_tokens")
                            or len(candidates) == 1 and not cell["opts"].get("sampler"))]
            if len(matches) == 1:
                have[measured_cell_key(matches[0])] += 1
    return want, have


def cells_with_records(rel_path, cells_file, platform, ident, key=None):
    """(cells the device was to run, cells with a record): cells_measured, counted."""
    want, have = cells_measured(rel_path, cells_file, platform, ident, key)
    return len(want), len(want.keys() & have)


def per_launch(cell, platform, rows=(), two_pass=None):
    if platform != "android":
        return 1
    anchor = phone_runner().first_pass_only(cell, rows, two_pass=two_pass)
    return phone_campaign().records_per_launch(dict(cell, first_pass_only=anchor), two_pass=two_pass)


def session_two_pass(rel_path):
    """Use this session's runner setting. Older session notes omit it. In those
    sessions the Android text records themselves say which pass counted."""
    folder = os.path.join(ROOT, rel_path, "app-path-android")
    notes = read_lines(os.path.join(folder, "session_provenance.txt"))
    for line in reversed(notes):
        if mode := re.search(r"\bBENCH_TWO_PASS=([01])\b", line):
            return mode[1] == "1"
        if line.startswith("session start "):
            break
    session = read_session_json(rel_path)
    mode = session.get("two_pass", session.get("BENCH_TWO_PASS"))
    if mode in (True, False, "0", "1"):
        return bool(int(mode))
    if session or any(line.startswith("session start ") for line in notes):
        for _, record, _ in build_summary.campaign_records(os.path.join(ROOT, rel_path)):
            runtime = record.get("runtime", "").split("-cpu")[0].split("-gpu")[0]
            if phone_runner().counts_second_pass(runtime, record.get("task") or "", two_pass=True):
                return bool((record.get("conditions") or {}).get("countedPass"))
    return None


def phone_campaign():
    """android/bench/run_campaign.py, the runner of a phone's list: it knows a row's captures and when its gate asks for a re-run."""
    phone_runner()      # its folder is on the path from here on
    import run_campaign
    return run_campaign


def gate_owed(rel_path, cells, two_pass=None):
    """[(row, the gate's verdict)] of those of `cells` ([(row, its cell)], with all their runs) that an Android list which was cut still owed
    a re-run: the runner judges a row after the last round of all rows. One that had its re-run stands in session_provenance.txt."""
    runner, folder = phone_campaign(), os.path.join(ROOT, rel_path, "app-path-android")
    had = {ln[len("gate retry "):].split(" verdict=")[0] for ln in read_lines(os.path.join(folder, "session_provenance.txt")) if ln.startswith("gate retry ")}
    said = [(r, runner.gate_verdict(c, folder, int(c["opts"].get("runs", RUNS_OF_A_ROW["android"])), two_pass=two_pass)) for r, c in cells if runner.cell_id(c) not in had]
    return [(r, v) for r, v in said if v.split()[0] in runner.RETRY_VERDICTS]


def along_without(rel_path, cells_file, platform, ident, key=None):
    """The rows of a run that only came along (came_along) and have no record in it."""
    want, have = cells_measured(rel_path, cells_file, platform, ident, key)
    came = side_by_side.along(os.path.join(ROOT, cells_file))
    return [side_by_side.plain(came[c["line"]]) for k, c in want.items() if c["line"] in came and k not in have]


def rows_not_run(rel_path, cells_file, platform, ident, key=None, out=None, open_rows=False, ended=True):
    """The rows a payload run left without a number or with too few runs, each once with the reason (scripts/not_run.py), from the
    runner's GATE_DEFERRED.txt and SKIPPED.txt and from `out` ({row name: why} of the models that are not on the phone:
    iphone_start). `open_rows`: also those without a number and without a reason, and those that lost a run (a launch that
    failed, a phone that went away, a list its limit stopped); they are due again, once (week_rerun). The Mac's runner names those
    whose model file is not here or whose program is too old for them, and no others. `ended`: the runner came to its end, or its
    list runs no row again (turns_env); else gate_owed is asked too."""
    path = os.path.join(ROOT, rel_path)
    lines = {name: [ln for sub in ("app-path-android", "") for ln in read_lines(os.path.join(path, sub, name))]
             for name in ("GATE_DEFERRED.txt", "SKIPPED.txt")}
    no_file = not_run.file_lines(lines["SKIPPED.txt"])
    skips = not_run.skip_lines(lines["SKIPPED.txt"])
    if platform not in FIRING_PLATFORMS and not no_file and not any(why == not_run.TOO_OLD for lines_of in skips.values() for why, _ in lines_of):
        return []
    want, recorded = cells_measured(rel_path, cells_file, platform, ident, key)
    _, numbers = cells_measured(rel_path, cells_file, platform, ident, key, numbers=True)
    with open(os.path.join(ROOT, cells_file), encoding="utf-8") as fh:
        text = [ln.split("#", 1)[0].strip() for ln in fh]
    two_pass = session_two_pass(rel_path) if platform == "android" else None
    rows, cells = [], sorted(want.values(), key=lambda c: c["line"])
    for k, c in sorted(want.items(), key=lambda kc: kc[1]["line"]):
        beside, regime = c["opts"].get("beside"), c["opts"].get("regime")
        prompt = c["opts"].get("native-prompt") == "text"
        half = c["opts"].get("drafter")
        names = (c["runtime"], c.get("base_arm") or c["arm"], c["arm"])
        if prompt:      # the other runners name such a row with its option, and only in the skips that are about it
            asking = tuple(name + not_run.TEXT for name in names)
            names = asking if platform == "android" else names + asking
        rows.append({"row": text[c["line"] - 1], "names": names,
                     "cell": f"{c['runtime']} {c['model_id']} {c['task']}" + (" native-prompt=text" if prompt else "")
                             + (f" drafter={half}" if half else "")
                             + (f" beside={beside}" if beside else ""),
                     "model": c["model_id"], "task": c["task"], "beside": beside, "regime": regime,
                     "anchor": c["anchor"], "number": k in numbers, "recorded": k in recorded,
                     "runs": (numbers[k], int(c["opts"].get("runs", RUNS_OF_A_ROW.get(platform, 0))) * per_launch(c, platform, cells, two_pass))})
    owed = [] if ended or platform != "android" else [
        not_run.entry(r["row"], r["cell"], not_run.DEFERRED, f"verdict {v}, the list ended before its re-run")
        for r, v in gate_owed(rel_path, [(r, c) for r, c in zip(rows, cells) if not c["anchor"] and r["runs"][0] >= r["runs"][1]], two_pass)]
    return not_run.made(rows, not_run.gate_lines(lines["GATE_DEFERRED.txt"]) + no_file + owed, skips,
                        out or {}, open_rows)


NO_FILE = "left out, model file not here"       # the ledger's words before no_file_words (night_report.NOT_HERE)


def no_file_words(lists):
    """What the ledger says of the rows that did not start for want of their model file, `lists`: [(cells file, its not_run.NO_FILE
    entries)]: each file once, with the lists that lack it. The morning check calls for the file by these words
    (night_report.files_wanted)."""
    by = {}
    for cells_file, rows in lists:
        for d in rows:
            name, _, why = d["said"].partition(" (")
            by.setdefault(name, (re.sub(r"[;()]", " ", why).strip(), collections.Counter()))[1][cells_file] += 1
    return ", ".join(f"{name} (" + ", ".join(([why] if why else []) + [f"{n} row{'s' if n > 1 else ''} of {f}" for f, n in of.items()]) + ")"
                     for name, (why, of) in by.items())


def mac_rung_cells(cells_file):
    """Runnable Mac cells by canonical line, including the session anchor."""
    return {canonical_cell_line(c["platform"], c["runtime"], c["model_id"], c["task"], c["opts"]): c
            for c in load_cells(os.path.join(ROOT, cells_file))
            if c["platform"] == "mac" and not c["exclude"]
            and not (c.get("base_arm") and c["runtime"] not in MAC_BESIDE_RUNTIMES)}


def mac_rung_records(rel_path, cells, ident):
    """Canonical planned rows with a record in their own capture file."""
    captures = collections.defaultdict(set)
    for line, c in cells.items():
        arm, model, task = c.get("base_arm", c["arm"]), c["model_id"], c["task"]
        captures[(arm, model, task, mac_capture_name(c))].add(line)
        if arm == "core-ai" and task.startswith("native-benchmark-"):
            # The external llm-benchmark importer writes individual trial JSONs.
            captures[(arm, model, task, f"core-ai_{model.replace('/', '_')}_{task}_trial.json")].add(line)
    have = set()
    for r in load_rows():
        if r["campaign"] != rel_path or r["device"] != ident:
            continue
        name = os.path.basename(r.get("source") or "")
        # The stock Core AI native importer writes native_<capture stem>_<run>.json.
        name = re.sub(r"^native_(.+)_\d+\.json$", r"\1.jsonl", name)
        name = re.sub(r"_trial\d+\.json$", "_trial.json", name)
        matches = captures.get((r["runtime"], r["model_id"], r["task"], name), ())
        if not matches and "_drafter-" in name:
            plain = without_mac_build(name, r.get("engine_stamped") or r.get("engine_version"), r.get("engine_artifact"))
            if plain != name:
                arm = r["runtime"].replace("-metal-drafter-", "-drafter-")
                matches = captures.get((arm, r["model_id"], r["task"], plain), ())
        # Options such as runs= are part of the row, but not the capture name.
        # A shared capture cannot establish which of two distinct rows ran.
        if len(matches) == 1:
            have.update(line for line in matches if matches_prompt(cells[line]["opts"], r))
    return have


def read_session_json(rel_path):
    """A campaign dir's SESSION.json as a dict ({} when it is missing or does not parse); of a dir that is not in this checkout,
    the one of the last commit (gone_runs)."""
    if not gone_runs.is_here(ROOT, rel_path):
        return gone_runs.session(ROOT, rel_path)
    try:
        with open(os.path.join(ROOT, rel_path, "SESSION.json")) as fh:
            d = json.load(fh)
    except (OSError, ValueError):
        return {}
    return d if isinstance(d, dict) else {}


def measured_releases(rel_path, cells_file, ident):
    """The newer releases whose lines (beside=) have a record in an Android run, sorted: SESSION.json's "releases"; none of a list of
    one version (one_version)."""
    if one_version(cells_file):
        return []
    cells = load_cells(os.path.join(ROOT, cells_file))
    lines = [beside_cell_of(cells, "android", r["runtime"], r["model_id"], r["task"], r.get("source"))
             for r in sitting_rows([rel_path], first_launches=False) if r["campaign"] == rel_path and r["device"] == ident]
    return sorted({c["opts"]["beside"] for c in lines if c})


PINS_TAKEN = [None]     # pins_taken() at this sitting's start


def write_session(rel_path, payload):
    d = os.path.join(ROOT, rel_path)
    if not os.path.isdir(d):
        return
    payload = dict(payload, schema="dashboard-job-session.v1", job="dashboard-v1", **({"pins": PINS_TAKEN[0]} if any(PINS_TAKEN) else {}),
                   **({"trial": True} if TRIAL else {}))
    with open(os.path.join(d, "SESSION.json"), "w") as fh:
        json.dump(payload, fh, indent=1, default=str)
    log(f"wrote {rel_path}/SESSION.json (admitted={payload.get('admitted')}, "
        f"verdict={payload.get('verdict')})")


# a firing begins on origin/main (begin_on_main, set by the command line alone). The second start finds in this variable why the
# checkout stayed behind, or ""
FORWARD_ENV = "BENCH_JOB_BEGUN_ON"
SUMMARY_ENV = "BENCH_JOB_SUMMARY"       # results/summary could not be built at this firing's beginning: the words for its line
ON_MAIN_ENV = "BENCH_JOB_ON_MAIN_AT"    # when this firing began on origin/main (a time with its zone)
STAY_ENV = "BENCH_JOB_STAYS"    # the words for this firing's line when it stays on the commit of the evening step
PIN_FILES = ("android/engine-pins.json", "environment.lock.json")       # the ones scripts/session_check.py reads a sitting by
FROM_COMMAND_LINE = False
ENDED_ENV = "BENCH_JOB_ENDED"   # ./bench: the file that says that this firing ended by itself
LINE_ENV = "BENCH_JOB_LINE"     # set once this firing has written a ledger line
ENTERING_S = 10     # the firings launchd starts in one minute are all at their beginning by then
POST_WAIT_S = 300       # how long a firing's beginning waits for a post that works in the checkout


def behind():
    """What this firing's line says of its beginning, or "": why its checkout stayed behind origin/main, why its summary lacks runs."""
    why = os.environ.get(FORWARD_ENV)
    return "; ".join(words for words in (why and f"the checkout stayed behind origin/main: {why}", os.environ.get(SUMMARY_ENV)) if words)


def stays_on(evening=None):
    """The note of the evening step that this firing stays with (night_plan.py), or None: it goes to origin/main. The step for
    phone EVENING takes what is new, unless another phone was made ready before it and still has a firing to come: they run
    from one checkout."""
    if evening and not night_notes.due(LOG_DIR, but=evening):
        return None
    return next((n for n in night_notes.notes(LOG_DIR) if n["key"] != evening), None)


def staying(note):
    """The words for a firing that stays with NOTE, or "" when main has nothing newer than its commit. Results are not news, nor are the
    comparison tables that are counted from them each morning (morning_lines)."""
    import dashboard_post as post
    main, name = f"refs/remotes/origin/{post.PUSH_BRANCH}", note["commit"][:8]
    but_results = [".", ":(exclude)results", *(f":(exclude){table}" for table in post.renew_lines.TABLES)]
    news = lambda *what: post.git(ROOT, "rev-list", "--count", f"{note['commit']}..{main}", "--", *what)[1].strip()     # noqa: E731
    here = f"this firing runs on {name}, which the phones were made ready for at {note['at'][11:16]}"
    rc, moved = post.git(ROOT, "diff", "--name-only", note["commit"], "HEAD", "--", *but_results)
    if rc != 0 or moved.strip():
        here = f"the checkout is no longer on {name}, which the phones were made ready for at {note['at'][11:16]}: a list whose build no phone has is skipped"
    elif news(*but_results) in ("", "0"):
        return ""
    pins = " (the version pins too)" if news(*PIN_FILES) not in ("", "0") else ""
    return f"{here}; what is newer on origin/main{pins} counts from the next evening step on"


def begin_on_main(evening=None):
    """A firing (`auto`, the evening step too: EVENING, its phone) begins by bringing its checkout to origin/main, then starts
    again with the code, the schedule, the lists and the builds of that commit: what was pushed at 19:00 is sent at 20:30 and
    measured at 02:00. After an evening step it stays on that step's commit instead (stays_on). First goes out what earlier posts
    left here.
    It is the post's own fast-forward with its rules (never under a running sitting, never over local changes), and it never
    goes onto a commit that does not start (does_not_start). The firings of one minute take turns, and count as no sitting to
    each other until they are through. When it cannot be done the firing goes on with the tree it has, and its ledger line says
    why."""
    if FORWARD_ENV in os.environ:
        return
    entry, why = f".job.lock.entering.{os.getpid()}", ""
    os.environ[BEGAN_ENV] = time.strftime("%F %T")
    try:
        _try_lock(entry)
        with open(os.path.join(LOG_DIR, ".forward.lock"), "a") as turn:
            end = time.monotonic() + 600
            while True:
                try:
                    fcntl.flock(turn, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() > end:
                        raise TimeoutError("another firing kept its turn for 10 minutes") from None
                    time.sleep(0.5)
            send_left(True)
            note = stays_on(evening)
            if note is None:
                why = bring_forward()
                if not why:
                    os.environ[ON_MAIN_ENV] = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
            else:
                import dashboard_post as post
                post.fetch_main(ROOT, timeout=120)
                os.environ[STAY_ENV] = staying(note)
                log(os.environ[STAY_ENV] or f"this firing runs on {note['commit'][:8]}, which the phones were made ready for")
    except Exception as e:  # noqa: BLE001 - nothing here may cost the night
        why = f"{type(e).__name__}: {e}"
    if why:
        log(f"the checkout stays behind origin/main: {why}")
    # a post counted this firing as no sitting until now: it goes on when nobody is moving the checkout, and the start below gives the lock back
    with contextlib.suppress(OSError):
        end = time.monotonic() + 660
        while _try_lock(".move.lock") is not None and time.monotonic() < end:
            time.sleep(0.2)
    _unlock(entry)
    try:
        os.remove(os.path.join(LOG_DIR, entry))
    except OSError:
        pass
    os.environ[FORWARD_ENV] = " ".join(why.split())[:300]
    os.environ.pop(LINE_ENV, None)
    started = getattr(sys, "orig_argv", [sys.executable, *sys.argv])        # orig_argv is new in Python 3.10
    os.execv(sys.executable, [sys.executable, *started[1:]])


def send_left(goes_on):
    """The results that earlier posts committed here and could not push (no network, a firing that was cut) go out by themselves:
    python3 scripts/dashboard_post.py --left, with a line of its own in the posts' ledger. A firing at its beginning GOES ON: it
    moves the checkout itself, and it leaves the sending to its end when the network does not answer within a minute, since the other
    firings of that minute wait for it, or when a measurement runs on this host. At its end the step waits for that one, as every post
    does, and brings the checkout to origin/main when no other firing needs it here."""
    import dashboard_post as post
    head, main = post.rev(ROOT, "HEAD"), post.rev(ROOT, f"refs/remotes/origin/{post.PUSH_BRANCH}")
    if NO_POST or not head or not main or os.path.exists(post.move_note(ROOT)):
        return
    base, commits, _ = post.local_results(ROOT, main, head)
    if not commits or goes_on and not post.not_sent_yet(ROOT, base, main, commits)[0]:
        return
    gate = host_gate_env()
    if goes_on:
        later = ("a measurement runs on this host" if window_open(gate) else
                 "the network does not answer" if post.fetch_main(ROOT, timeout=60)[0] != 0 else "")
        if later:
            log(f"results of earlier posts wait here; {later}: they go out at the end of this firing")
            return
    with host_stage("the results that waited here", env=gate, logger=log):
        rc, out = sh([sys.executable, POST, "--left", "--lock-timeout", str(POST_WAIT_S), *["--goes-on"] * goes_on], timeout=POST_TIMEOUT_S)
    log(f"the results that waited here: exit {rc}: {one_line(out.strip().splitlines()[-1] if out.strip() else 'no word', 300)}")


def pins_commit():
    """The newest commit that changed the version pins, on this checkout's own line, or None."""
    import dashboard_post as post
    rc, out = post.git(ROOT, "log", "-1", "--first-parent", "--format=%H", "--", *PIN_FILES)
    return out.strip() or None if rc == 0 else None


def pins_taken():
    """{"commit", "on_main_at"}: the version pins that a sitting starting now is measured by, for its SESSION.json, or None. They
    are the evening step's, else the ones this firing began with, and always those of the files as they are here."""
    note = next(iter(night_notes.notes(LOG_DIR)), None)
    pins = note["pins"] if note else os.environ.get(ON_MAIN_ENV) and {"commit": pins_commit(), "on_main_at": os.environ[ON_MAIN_ENV]}
    return pins if pins and pins["commit"] and pins["commit"] == pins_commit() else None


def day_times(schedule, key, now, until):
    """The firings by day of phone KEY (day_hours) between NOW and UNTIL. With hours that cannot be read, one just before UNTIL stands
    for them: the checkout then stays until the next evening step."""
    try:
        hours = day_hours(schedule).get(key, [])
    except ValueError as e:
        log(f"WARN the hours by day cannot be read ({one_line(str(e), 200)}): the checkout stays until the next evening step")
        return [until - datetime.timedelta(minutes=1)]
    return sorted({at for day in (now, now + datetime.timedelta(days=1)) for w in hours if DAYS[day.weekday()] in w["days"] for at in
                   (day.replace(hour=int(t[:2]), minute=int(t[3:]), second=0, microsecond=0) for t in w["at"]) if now < at < until})


def note_evening(schedule, key, now=None):
    """Phone KEY is made ready on this checkout's commit: noted for its firings up to the next evening step."""
    import dashboard_post as post
    if not isinstance(schedule.get("evening_send"), dict):
        return
    now = now or datetime.datetime.now()
    others = [n for n in night_notes.notes(LOG_DIR, now) if n["key"] != key]
    pins = (others[0]["pins"] if others and others[0]["commit"] == post.rev(ROOT, "HEAD") else
            {"commit": pins_commit(), "on_main_at": os.environ.get(ON_MAIN_ENV) or now.astimezone().isoformat(timespec="seconds")})
    until = next_firing([schedule["evening_send"]["from"]], now.astimezone()).replace(tzinfo=None)
    times = slot_times(schedule, key) or slot_times(schedule)
    night_notes.write(LOG_DIR, key, post.rev(ROOT, "HEAD"), pins,
                      [at for at in (next_firing([t], now.astimezone()).replace(tzinfo=None) for t in times) if at < until]
                      + day_times(schedule, key, now, until), until, now)


def bring_forward():
    """The checkout to origin/main -> why it stays behind, or ""."""
    import dashboard_post as post
    rc, out = post.fetch_main(ROOT, timeout=120)
    unread = f"the fetch failed ({post.short(out, 120)}), so how far is unknown" if rc != 0 else ""
    left = lambda: post.git(ROOT, "rev-list", "--count", f"HEAD..refs/remotes/origin/{post.PUSH_BRANCH}")   # noqa: E731
    cut = os.path.exists(post.move_note(ROOT))      # the last move did not end: mended first, whatever comes of this one
    if not cut and (unread or left() == (0, "0\n")):
        return unread
    time.sleep(ENTERING_S)
    lock, holder = post.take_lock(ROOT, POST_WAIT_S)        # a post commits and moves this checkout too; before the look around, which is then new
    if lock is None:
        return f"a post held the checkout for {POST_WAIT_S} s (pid {holder})"
    with lock:
        return move_forward(cut, unread, left)


def move_forward(cut, unread, left):
    """bring_forward() with the post's lock in hand."""
    import dashboard_post as post
    # another firing of this minute whose ./bench is there and its job not yet: waited for until it says so, or is older
    while any(re.search(r"\bdashboard[-_]job(\.py)? auto\b", what) and first_minute(pid)
              for pid, what in post.running_drivers(ROOT) or []):
        time.sleep(1)
    if cut:
        why = post.mend_move(ROOT) or unread
        if why or left() == (0, "0\n"):
            return why
    branch = post.branch_of(ROOT)
    on = post.load_switch(os.path.join(ROOT, "ops", "autopilot", "switch.json"))["push_bench"]
    note, saved = post.fast_forward(ROOT, branch, on, False, first=does_not_start)
    if saved or cut or post.other.route(ROOT):        # they were built here: again on what main brought, with the runs that lie here and are on no main yet
        summary_again()
    rc, out = left()
    if (rc, out) == (0, "0\n"):
        return ""
    return note or ("push_bench is off" if not on else f"it is on {branch}, which is not {post.PUSH_BRANCH} and not in "
                    "DASHBOARD_POST_FF_BRANCHES" if branch not in post.ff_branches() else f"{out.strip()} commits, the log says why")


def summary_again():
    """results/summary as this commit's builder writes it from what lies here; HEAD's version when it cannot."""
    import dashboard_post as post
    rc, out = sh([sys.executable, "-B", os.path.join(ROOT, "scripts", "build_summary.py")], timeout=300)
    if rc != 0:
        post.git(ROOT, "checkout", "-q", "HEAD", "--", *post.BUILT)
        error = " ".join((out.strip().splitlines() or ["no error was printed"])[-1].split())
        os.environ[SUMMARY_ENV] = ("results/summary has the commit's runs alone, those that lie here and are on no main count as not measured: "
                                   f"build_summary.py failed ({error[:160]})")
        log(os.environ[SUMMARY_ENV])


def first_minute(pid):
    """Whether this process was started less than a minute ago."""
    rc, out = sh(["ps", "-o", "etime=", "-p", str(pid)])
    return rc == 0 and out.strip().startswith("00:")


def does_not_start(commit, args=None):
    """Why this command (or the job with ARGS) would not start on COMMIT, or None: its own code, unpacked in a folder of its own
    without the results, loads what a firing loads (--starts). A commit that breaks the job is not moved to, and the night runs
    as it was."""
    import dashboard_post as post
    return post.does_not_start(ROOT, commit, sys.argv[1:] if args is None else args)


def starts(schedule):
    """--starts: load what a firing of any device loads before it looks at one: the modules it takes later on, the phone runner,
    every list of the week with the model files and builds it names, and the programs that run as processes of their own. The
    first thing that does not load ends this with its error."""
    with open(os.path.abspath(__file__), encoding="utf-8") as fh:
        nodes = [n for n in ast.walk(ast.parse(fh.read())) if isinstance(n, (ast.Import, ast.ImportFrom))]
    for name in sorted({a.name for n in nodes if isinstance(n, ast.Import) for a in n.names} | {n.module for n in nodes if isinstance(n, ast.ImportFrom)}):
        if os.path.exists(os.path.join(ROOT, "scripts", f"{name}.py")):
            importlib.import_module(name)
    phone_runner()
    for path in [os.path.join(ROOT, "bench"), *sorted(glob.glob(os.path.join(ROOT, "android", "*", "*.py")))]:
        with open(path, encoding="utf-8") as fh:
            compile(fh.read(), path, "exec")
    import dashboard_post
    dashboard_post.load_switch(os.path.join(ROOT, "ops", "autopilot", "switch.json"))
    for key, dev in schedule["devices"].items():
        if dev.get("platform") not in ("mac", *FIRING_PLATFORMS) or dev.get("auto") is False:
            continue
        for cells in sorted(weekly_files(schedule, dev)):
            try:
                load_cells(os.path.join(ROOT, cells))
                if dev["platform"] == "android":
                    android_names(cells, dev, every=True)
                    side_build_tools(cells, dev)
            except Exception as e:
                raise ValueError(f"{cells}, a list of {key}: {type(e).__name__}: {e}") from e
    return EXIT_OK


def ledger(row, checkout=True):
    said = "; ".join(filter(None, (behind(), os.environ.get(STAY_ENV)))) if checkout else ""
    if said:
        row = dict(row, reason=f"{row.get('reason', '')}; {said}")
    os.environ[LINE_ENV] = "1"      # not a global: a machine's module writes through this file loaded a second time
    os.makedirs(LOG_DIR, exist_ok=True)
    path = os.path.join(LOG_DIR, "ledger.tsv")
    # a sitting that goes to the post and stays on this machine says so here too
    stays = switches.not_sent(SWITCH) if row.get("exit") == EXIT_OK and row.get("campaign") and not NO_POST else ""
    if stays:
        row = dict(row, reason=f"{row.get('reason')}; {stays}")
    with open(path, "a+", encoding="utf-8") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        size = os.fstat(fh.fileno()).st_size
        if size and os.pread(fh.fileno(), 1, size - 1) != b"\n":
            fh.write("\n")      # a full disk cut the last line
        if not size:
            fh.write("started\tended\tdevice\tcampaign\tverdict\treason\texit\tminutes\tattempt\n")
        fh.write("\t".join(str(row.get(k, "")) for k in
                           ("started", "ended", "device", "campaign", "verdict", "reason",
                            "exit", "minutes", "attempt")) + "\n")
    note_start("line", row.get("device", ""), row.get("started"))


def post_args(args, dirs):
    """The post's options a run by hand passes through: --post-page-out DIR -> --page-out
    DIR/<the sitting's last campaign> (the post builds into an empty or new dir), --no-page-commit."""
    out = []
    if getattr(args, "post_page_out", None) and dirs:
        out += ["--page-out", os.path.join(os.path.abspath(os.path.expanduser(args.post_page_out)),
                                           os.path.basename(dirs[-1]))]
    if getattr(args, "no_page_commit", False):
        out.append("--no-page-commit")
    return out


def spread_session(own_ok, own_reason, words):
    """What SESSION.json says of a payload run's admission. The numbers of a list that is only for the spread by chance (`words`:
    list_copy.spread_words) stand in no table, however good the anchor was. Without a good anchor it is a refused run like any other."""
    if own_ok and words:
        return {"admitted": False, "reason": f"only for the spread by chance: {words}", "spread_only": words}
    return {"admitted": bool(own_ok), "reason": own_reason}


def came_whole(rel_path):
    """Whether a payload run came home whole, by its SESSION.json: admitted, or kept out of the tables by its own list alone; the runner at its end without an error, the
    phone there to the last, a number or a known reason for every row (not_run.ONCE; not_run.unsaid counts them too for a run
    whose rows are in no list, a rerun run's); and no launch lost on the way (the runner's FAILURES.txt), which the check
    holds a session for."""
    s = read_session_json(rel_path)
    return not (s.get("admitted") is False and not s.get("spread_only") or s.get("verdict") in ("TIMEOUT", "DEVICE") or s.get("runner_exit")
                or s.get("device_lost") or not_run.due(s, not_run.ONCE) or not_run.unsaid(s)
                or any(read_lines(os.path.join(ROOT, rel_path, sub, "FAILURES.txt")) for sub in ("app-path-android", "")))


def sitting_posts(args, code, dirs):
    """[(campaign dirs, the post's options)]: the posts of a sitting that ended with `code`. One takes it whole when every
    part did (came_whole) or none. Else the anchor phase goes with the whole parts and each other part by itself: the check
    holds together what it is given together, and a part that was cut would hold the others' numbers. After another exit
    than 0 only the whole parts go; the others stay for a person."""
    # A successful single run has only one possible post. A planned run has no session to look up.
    if code == EXIT_OK and len(dirs) == 1:
        return [(list(dirs), post_args(args, dirs))]
    short = [d for d in payload_dirs(dirs) if not came_whole(d)]
    whole = [d for d in dirs if d not in short]
    if not payload_dirs(whole):
        lots = [list(dirs)] if code == EXIT_OK and dirs else []
    else:
        lots = [whole] + ([[d] for d in short] if code == EXIT_OK else [])
    return [(lot, post_args(args, lot) + (["--allow-subset"] if short and lot is whole else [])) for lot in lots]


def leave_post(key, dev, args, code, dirs):
    """The posts of a sitting (sitting_posts): a phone's are left for after_phone, behind the summary."""
    for lot, extra in sitting_posts(args, code, dirs):
        if dev["platform"] == "mac":      # its sitting is not over yet, and it measures nothing meanwhile
            extra += ["--lock-timeout", "120"]
        if args.dry_run or NO_POST:
            post_sitting(EXIT_OK, lot, args.dry_run, extra)
        elif dev["platform"] not in FIRING_PLATFORMS:
            post_noted(key, lot, extra)
        else:
            _AFTER.append(("post-sitting", phone_gate_env(dev, args, after_release=True),
                           functools.partial(post_noted, key, lot, extra)))


def post_sitting(code, dirs, dry, extra=(), *, gate=None, on_start=None):
    """Hand a sitting that exited 0 to scripts/dashboard_post.py over the campaign dirs it wrote
    SESSION.json in (docs/dashboard-autopilot-v1.md) -> the command, or None when there is
    nothing to hand over (another exit code, no dir). A dry run prints the command and runs
    nothing. The post's output goes to this job log; its exit code, a HOLD or a failure is one
    line here and its own ledger line (logs/dashboard-job/autopilot-ledger.tsv), never the
    sitting's exit code or ledger line. `extra`: post_args. `gate`: the wait for this host's measurement window
    (phone_gate_env), held around the post alone; None where the caller holds it already (after_phone)."""
    if code != EXIT_OK or not dirs:
        return None
    cmd = [PY, POST] + ["--goes-on"] * GOES_ON[0] + list(extra) + list(dirs)
    log("post: $ " + " ".join(cmd) + ("   [dry-run: printed, not run]" if dry else
                                      "   [--no-post: printed, not run; a person runs it after review]"
                                      if NO_POST else ""))
    if dry or NO_POST:
        return cmd
    import dashboard_post
    try:
        with contextlib.nullcontext() if gate is None else host_stage("post-sitting", env=gate, logger=log):
            with subprocess.Popen(cmd, cwd=ROOT, stdout=_LOG or None, stderr=subprocess.STDOUT,
                                  env=dict(os.environ, PYTHONUNBUFFERED="1")) as process:
                try:
                    if on_start:
                        on_start()
                    rc = process.wait(timeout=POST_TIMEOUT_S)
                except BaseException:
                    process.kill()
                    raise
    except subprocess.TimeoutExpired:
        rc = 124
    except OSError as e:
        log(f"post did not start: {e}")
        rc = 127
    what = {0: "committed, or nothing new", 1: "held, or a step after the commit failed", 2: "usage",
            dashboard_post.UNSEEN: f"committed; {dashboard_post.NO_DROPS}",
            124: f"killed after {POST_TIMEOUT_S} s"}.get(rc, "?")
    log(f"post exit {rc} ({what}; logs/dashboard-job/autopilot-ledger.tsv) — the sitting's exit "
        f"{code} stands")
    return cmd


# What still owes its post. A sitting is measured once a week, so one whose firing ended before its post did (a restart or a
# kill while the post waited for this machine's timing, a post that gave up behind another one) would never become public. A
# post that gives up is not made to wait longer: a phone's firing stands still behind its post, and the next firing posts. The
# note is written before anything says that the sitting is done, after each of its parts too: the week counts a part from its
# SESSION.json on, and the sitting may be killed in the next one. It goes when origin/main holds it (where nothing is pushed: a
# commit), or while one of its folders is with a person (REVIEW.md, by a post or by hand; or the post's own state: held_rows.has_sitting): a restart between the commit and
# its push leaves it on this host. A sitting measured with --no-post gets no note: whoever ran it posts it by hand.
POST_TRIES = 3      # firings that try one sitting's post before a person has to


def _write_owed(key, owed):
    """Return False if the note could not be written."""
    path = os.path.join(LOG_DIR, f"{key}-post.json")
    try:
        os.makedirs(LOG_DIR, exist_ok=True)
        with open(path + ".part", "w") as fh:
            json.dump(owed, fh, indent=1)
        os.replace(path + ".part", path)
    except OSError as e:
        log(f"WARN the note of the posts still to come was not written ({e})")
        return False


def owed_posts(key):
    """[{"dirs", "extra", "tries"}]: the sittings of this machine or phone that are home and whose post did not end."""
    until = ["HEAD"]
    with contextlib.suppress(ValueError):       # a switch file that cannot be read: the post says so
        until += ["refs/remotes/origin/main"] * switches.read(SWITCH).values["push_bench"]

    def open_still(rel):
        import other_repository
        elsewhere = other_repository.owed(ROOT, rel, len(until) > 1)
        if elsewhere is not None:
            return elsewhere and os.path.isdir(os.path.join(ROOT, rel))
        if published_devices.trial_folder(os.path.join(ROOT, rel)):
            return False
        exists = os.path.isfile if rel.startswith("results/school-maths/") else os.path.isdir
        return exists(os.path.join(ROOT, rel)) and not all(subprocess.run(
            ["git", "-C", ROOT, "ls-tree", "--name-only", rev, "--", rel], capture_output=True, text=True).stdout.strip() for rev in until)
    try:
        with open(os.path.join(LOG_DIR, f"{key}-post.json")) as fh:
            return [o for o in json.load(fh) if any(map(open_still, o["dirs"]))
                    and not any(held_rows.review_holds(ROOT, os.path.basename(d)) for d in o["dirs"]) and not held_rows.has_sitting(ROOT, o["dirs"])]
    except (OSError, ValueError):
        return []


def own_up(key):
    """A post that was killed behind its push (its time was over, this computer went down) leaves no line in the post's ledger, and
    its sitting is owed no more. The line is written here, with the commit and without a word of the check for drops in speed: the
    next post looks into it, and the morning check says it (dashboard_post.unlooked)."""
    import dashboard_post as post
    try:
        with open(os.path.join(LOG_DIR, f"{key}-post.json")) as fh:
            tried = [o["dirs"] for o in json.load(fh) if o["tries"]]
    except (OSError, ValueError):
        return
    owed = [o["dirs"] for o in owed_posts(key)]
    told = {d for r in post.ledger_rows(ROOT) if r.get("bench_commit") for d in (r.get("dirs") or "").split()}
    for dirs in tried:
        names = [os.path.basename(d) for d in dirs]
        rc, sha = post.git(post.other.destination(ROOT, dirs[0]), "log", "-1", "--format=%H", "--", *dirs)
        if dirs in owed or dirs[0].startswith("results/school-maths/") or told & set(names) or rc != 0 or not sha.strip():
            continue
        now = time.strftime("%F %T")
        try:
            post.write_ledger(ROOT, {"started": now, "ended": now, "dirs": " ".join(names), "bench_commit": sha.strip(),
                                     "note": "error: this post was ended behind its commit and left no line of its own"})
        except OSError as e:
            log(f"WARN the post of {' '.join(names)} was ended behind its commit, and its line was not written ({e})")
            continue
        log(f"the post of {' '.join(names)} was ended behind its commit: the next post looks for a drop in speed in it")


def note_posts(key, posts, instead_of=()):
    """Note these posts, [(campaign dirs, the post's options)], as still to come, in the place of what was noted for their dirs
    or for those of `instead_of`. It does not look at the folders: a list's is noted before it is moved into results/raw."""
    posts = [(list(lot), list(extra)) for lot, extra in posts if lot]
    dirs = set(instead_of).union(*(lot for lot, _ in posts))
    if NO_POST or not dirs:
        return
    if f".post.lock.{key}" not in _LOCKS:
        _try_lock(f".post.lock.{key}")      # no other firing takes them up while this process lives (take_owed)
    if f".post.lock.{key}" in _LOCKS:
        own_up(key)     # before the list is written anew: what is on main leaves it
    return _write_owed(key, [o for o in owed_posts(key) if not set(o["dirs"]) <= dirs]
                       + [{"dirs": lot, "extra": extra, "tries": 0} for lot, extra in posts])


def owe_post(key, args, code, dirs):
    """Note the posts of a sitting (sitting_posts) that are still to come, in the place of those noted for a part of it."""
    if not (NO_POST or args.dry_run) and dirs:
        return note_posts(key, sitting_posts(args, code, dirs), dirs)


def posts_wait(dirs=()):
    """Whether a post waits now: main is kept still for a change whose checks run on it (push_hours.py), and results would make them
    run again. Its note stays, and the next firing takes it up. Settings that cannot be read hold nothing back."""
    try:
        with open(LOCAL_PATHS, encoding="utf-8") as fh:
            hours = push_hours.held(push_hours.read(json.load(fh)), datetime.datetime.now())
    except (OSError, ValueError, AttributeError):
        return False
    if hours:
        log(f"no post before {hours[1]:%H:%M}: nothing goes onto main until then (no_push in ops/local-paths.json); the next firing after it posts "
            + (" ".join(dirs) or "what is owed"))
    return bool(hours)


def post_started(key, dirs):
    """Charge one try only after the post process has started."""
    _write_owed(key, [dict(o, tries=o["tries"] + (o["dirs"] == list(dirs))) for o in owed_posts(key)])


def post_owed(key, dirs=(), extra=(), *, gate=None):
    """The post of this firing's own dirs, then of each list an earlier firing still owes, one post for each: a list that is
    held holds no other."""
    dirs = list(dirs)
    own = [{"dirs": dirs, "extra": list(extra), "tries": 0}] if dirs else []
    if not NO_POST and posts_wait(dirs):
        note_posts(key, [(dirs, list(extra))] if dirs else [], dirs)
        return
    for owed in own + [o for o in owed_posts(key) if o["dirs"] != dirs and o["tries"] < POST_TRIES and not NO_POST]:
        t0, started = time.time(), time.strftime("%F %T")
        post_sitting(EXIT_OK, owed["dirs"], False, owed["extra"], gate=gate,
                     on_start=functools.partial(post_started, key, owed["dirs"]))
        if not NO_POST:
            own_up(key)
            say_unlooked(key, owed["dirs"], t0, started)
    if not NO_POST:
        _write_owed(key, owed_posts(key))


def owed_words(owed):
    """What a firing's ledger line says about the lists earlier firings still owe."""
    if NO_POST:
        return ""
    names = lambda some: " ".join(("--answers " if "--answers" in o.get("extra", ()) else "") + " ".join(o["dirs"]) for o in some)
    late, stuck = [o for o in owed if o["tries"] < POST_TRIES], [o for o in owed if o["tries"] >= POST_TRIES]
    return (f"; the post of {names(late)} had not ended, it follows now" if late else "") + (
        f"; NOT PUBLIC after {POST_TRIES} posts, a person runs: python3 scripts/dashboard_post.py {names(stuck)}" if stuck else "")


def say_unlooked(key, dirs, t0, started):
    """The job's ledger line for a post, begun at `started`, that sent these dirs out and in which nobody looked for a drop in speed."""
    import dashboard_post
    names = [os.path.basename(d) for d in dirs]
    # over every line of this post: an older sitting that went out behind this one may have had the check that worked, for both
    for why in [w for r, w in dashboard_post.unlooked(dashboard_post.ledger_rows(ROOT, started)) if (r.get("dirs") or "").split() == names][-1:]:
        ledger({"started": started, "ended": time.strftime("%F %T"), "device": key, "campaign": "", "verdict": NOTHING,
                "reason": f"{dashboard_post.NO_DROPS} ({' '.join(names)}): {why}; the next post whose check works looks into them too",
                "exit": EXIT_OK, "minutes": round((time.time() - t0) / 60, 1), "attempt": 1})


def post_noted(key, dirs, extra=()):
    """Count a try when the process starts. If the last try leaves no commit, tell a person once.
    Do the same if nobody checked a published sitting for a drop in speed. A sitting on main
    needs no more posts, whatever the exit code."""
    if posts_wait(dirs):
        return
    t0, started = time.time(), time.strftime("%F %T")
    post_sitting(EXIT_OK, dirs, False, extra, on_start=functools.partial(post_started, key, dirs))
    own_up(key)
    owed = owed_posts(key)
    _write_owed(key, owed)
    if any(o["dirs"] == list(dirs) and o["tries"] >= POST_TRIES for o in owed):
        ledger({"started": started, "ended": time.strftime("%F %T"), "device": key, "campaign": "", "verdict": NOTHING,
                "reason": f"NOT PUBLIC after {POST_TRIES} posts, a person runs: python3 scripts/dashboard_post.py {' '.join(dirs)}",
                "exit": EXIT_OK, "minutes": round((time.time() - t0) / 60, 1), "attempt": 1})
    say_unlooked(key, dirs, t0, started)


def owing_phones(schedule, key, own=None):
    """The devices whose owed posts main() takes up: the one it measured, and for the shared firing (`own`: own_firings())
    every one without a loaded firing of its own, whichever it chose."""
    return [k for k in schedule["devices"] if k == key or (own is not None and not own.get(k, {}).get("loaded"))]


def take_owed(key, dev, args, sitting=()):
    """What earlier firings of this device still owe goes to this firing's own work after it (after_phone). None while the
    firing that owes it is still at it: that one keeps .post.lock.<key> until its process ends, however it ends.
    `sitting`: the campaign dirs this command measured itself; leave_post posts them. Each waits for this host's timing,
    also a Mac's or a lab unit's: its own sitting is long over, and another one may be measuring now."""
    name = f".post.lock.{key}"
    if args.dry_run or NO_POST or (name not in _LOCKS and _try_lock(name) is not None):
        return
    own_up(key)
    for owed in owed_posts(key):
        if owed["tries"] < POST_TRIES and not set(owed["dirs"]) <= set(sitting):
            log(f"the post of {' '.join(owed['dirs'])} had not ended: it follows, try {owed['tries'] + 1} of {POST_TRIES}")
            _AFTER.append(("post-sitting", phone_gate_env(dict(dev, platform="android"), args, after_release=True),
                           functools.partial(post_noted, key, owed["dirs"], owed["extra"])))


# ---------------------------------------------------------------- a newer release beside the pinned one that is sick, or not there
# (scripts/beside_guard.py: the rules; §18)

BESIDE_DAYS = 60        # how far back the phone's sittings are read: a release stays beside the pinned one for a few weeks


def try_beside_path(key):
    return os.path.join(LOG_DIR, f"try-beside-{key}.json")


def phone_sittings(key, now=None):
    """The SESSION.json of this phone's sittings of the last BESIDE_DAYS days as they lie in this checkout, on main or held,
    and what was given another try (--try-beside)."""
    first = ((now or datetime.datetime.now()) - datetime.timedelta(days=BESIDE_DAYS)).date().isoformat()
    def recent(camp):
        name = os.path.basename(camp)
        return name[:10] >= first and f"-dashboard-v1-{key}" in name

    out = [read_session_json(c) for c in sorted(gone_runs.sessions(ROOT)) if recent(c)]
    # A renamed folder may still be under results/raw. Charge its time only once.
    out.extend(d for c, d in gone_runs.of_commit(ROOT).items() if recent(c) and d and d not in out)
    try:
        with open(try_beside_path(key), encoding="utf-8") as fh:
            tries = json.load(fh)
    except (OSError, ValueError):
        tries = []
    return [d for d in out if d.get("device_key") == key] + (tries if isinstance(tries, list) else [])


def beside_out_before(key, now=None):
    """The builds a sitting that starts now leaves out because of what they did before (beside_guard.left_out_before). What
    cannot be read leaves none out: one more try."""
    try:
        return beside_guard.left_out_before(phone_sittings(key, now), now)
    except Exception as e:  # noqa: BLE001 — never a reason to stop a sitting
        log(f"WARN what a newer release did in earlier sittings could not be read ({type(e).__name__}: {e}): it is tried")
        return {}


def beside_used(key, now=None):
    """What the builds beside used of the time a night has for them, before a sitting that starts now (beside_guard.used_before).
    What cannot be read counts for nothing."""
    try:
        return beside_guard.used_before(phone_sittings(key, now), now)
    except Exception as e:  # noqa: BLE001 — never a reason to stop a sitting
        log(f"WARN what a newer release took in this night could not be read ({type(e).__name__}: {e}): it counts from here on")
        return {}


def gb_short(gb):
    """The GB that were missing, one decimal and never less than there were."""
    return f"{math.ceil(round(gb * 10, 6)) / 10:.1f}"


def beside_out(args, info, cells_file, dev, no_room=(), used=None):
    """{build: why (the form of beside_guard.ENV)} of the builds whose rows a run of `cells_file` leaves out from its first
    round on: those of beside_out_before (args.beside_out), those that are not on the phone (info beside_missing,
    builds_apart), those no night has the time for (info beside_no_time, beside_too_long), those that wait for other lists' turn
    or cost the week a list (info beside_rest: beside_rotation), and `no_room` (PartState); all of
    them once the night's time for newer releases is used up (`used`: beside_used, args.beside_used). A build has the name
    of what the rows run on `dev` (on_phone), as the runner has it: a phone may take another file of the release than the
    list says."""
    used, path = used if used is not None else getattr(args, "beside_used", None) or {}, os.path.join(ROOT, cells_file)
    spent = beside_guard.total(used) > beside_guard.SLOW_BUDGET_S and os.path.exists(path)
    return {**{b: {"cause": beside_guard.SPENT} for b in filter(None, map(beside_guard.build_of, on_phone(load_cells(path), dev) if spent else ()))},
            **{b: {"cause": cause, **({"short": gb_short(info["beside_space"][1][cells_file])} if cause == beside_guard.NO_ROOM else {})}
               for b, cause in info.get("beside_rest", {}).get(cells_file, {}).items()},
            **{b: {"cause": beside_guard.NO_TIME} for b in info.get("beside_no_time", {}).get(cells_file, ())},
            **{b: {"cause": beside_guard.NO_ROOM, **({"short": gb_short(gb)} if gb else {})} for b, gb in dict(no_room).items()},
            **{b: {"cause": beside_guard.NOT_THERE} for b in info.get("beside_missing", {}).get(cells_file, {})},
            **(getattr(args, "beside_out", None) or {})}


def one_version(cells_file):
    """Whether a list runs one version beside itself, only for the spread by chance (list_copy.py). Its second line is no newer release that gives
    way to anything: without it the run measures nothing, so the list keeps it or does not run."""
    return bool(cells_file and list_copy.spread_words(cells_file, ROOT))


def pairs_lost(args, info, cells_file, dev, no_room=()):
    """Why a list of pairs, a first night's or a repeat's (§20), cannot run now: the builds of its lines beside that would be left
    out of it (beside_out), "" when none is. Without them the pinned lines alone would run, for a comparison nobody gets."""
    out = beside_out(args, info, cells_file, dev, no_room)
    mine = dict.fromkeys(filter(None, map(beside_guard.build_of, on_phone(load_cells(os.path.join(ROOT, cells_file)), dev)))) if out else ()
    return "; ".join(f"beside {b.split('/', 1)[1]}: {beside_guard.cause_words(out[b])}" + (f", left out since {out[b]['since']}" if out[b].get("since") else "")
                     for b in mine if b in out)


def beside_env(args, info, cells_file, dev, st, dry):
    """The runner's words of the builds it leaves out from its first round on (beside_guard.ENV) and of what they used of the
    night's time (USED_ENV), {} when there are none."""
    path = os.path.join(ROOT, cells_file)
    mine = {beside_guard.build_of(c) for c in on_phone(load_cells(path), dev)} if os.path.exists(path) else set()
    out = {b: {k: v for k, v in said.items() if k in ("cause", "exit", "since", "short") and v}
           for b, said in beside_out(args, info, cells_file, dev, st.no_room).items() if b in mine}
    used = getattr(args, "beside_used", None) or {}
    env = {beside_guard.USED_ENV: json.dumps(used)} if used and mine - {None} else {}
    if info.get("beside_end") and mine - {None} - out.keys():
        env[beside_guard.END_ENV] = json.dumps(info["beside_end"])
    if not out:
        return env
    log(f"the rows of {', '.join(out)} are left out of {cells_file} from its first round on: "
        + ", ".join(said["cause"] + (f" since {said['since']}" if said.get("since") else "") for said in out.values())
        + (" [dry-run]" if dry else ""))
    return {**env, beside_guard.ENV: json.dumps(out)}


def turns_env(key, dev, cells_file, run_env, base):
    """`run_env` with the block re-runs of a phone's run off (GATE_RETRY=0) or on, as the rows of its list say: off when one of them is
    there twice, by two engines or by two builds of one (side_by_side.in_turns). A row that is run again after the last round has
    nothing beside it, and the pair is lost. So no program that writes a newer release's line into a list has to change its entry:
    what schedule.json says does not count, and a word that says something else is named in the log. `base`: the environment without
    the entry's (list_env). The builds that the run leaves out (beside_env) have the names the phone's runner gives them (on_phone)."""
    path, left_out = os.path.join(ROOT, cells_file), json.loads(run_env.get(beside_guard.ENV) or "{}")
    rows = [c for c in on_phone(load_cells(path), dev) if not (c["anchor"] or c["exclude"] or key in c["exclude_on"])]
    gone = {c["line"] for c in rows if beside_guard.build_of(c) in left_out}
    try:
        off = side_by_side.in_turns(path, key, gone)
    except Exception as e:      # noqa: BLE001 (the names of the page are no reason to lose a run)
        # without them two engines are two, whatever their models: a pair that is lost costs more than a re-run that is not made
        off = any(c["opts"].get("beside") for c in rows if c["line"] not in gone) or len({c["runtime"] for c in rows if c["line"] not in gone}) > 1
        log(f"WARN {cells_file}: its models have no names ({type(e).__name__}: {e}); by its engines it {'compares two' if off else 'compares nothing'}")
    word, now = run_env.get("GATE_RETRY"), {"GATE_RETRY": "0"} if off else {k: v for k, v in base.items() if k == "GATE_RETRY"}
    if word is not None and word != now.get("GATE_RETRY", "1"):
        log(f"{cells_file}: its entry says GATE_RETRY={word}; by its rows it {'compares two' if off else 'compares nothing'}, so it runs "
            f"{'no row' if off else 'a flagged row'} again")
    return {**{k: v for k, v in run_env.items() if k != "GATE_RETRY"}, **now}


def beside_became(args, key, dev, cells_file, rel_path):
    """What the ledger says of the newer releases beside the pinned rows after a run (beside_guard.said_of), "" when each ran
    whole or there is none. A build this run was the last try of is named with what gives it another one, that once; the runs
    after it leave it out (args.beside_out)."""
    path = os.path.join(ROOT, cells_file)
    tags = [c["opts"]["beside"] for c, _ in part_rows(cells_file, dev) if c["opts"].get("beside")] if os.path.exists(path) else []
    if not tags:
        return ""
    before, args.beside_out, args.beside_used = args.beside_out, beside_out_before(key), beside_used(key)
    last = {b: said for b, said in args.beside_out.items() if said["for_good"] and not before.get(b, {}).get("for_good")}
    notes = campaign_notes(rel_path)
    text = beside_guard.said_of(tags, notes.get("skipped", []), notes.get("failures", []), last)
    if text and last:
        text += "; another try by hand: " + " or ".join(f"cd {tilde(ROOT)} && ./bench dashboard-job {key} --try-beside {tag}"
                                                        for tag in dict.fromkeys(args.beside_out[b]["tag"] for b in last))
    return text


def try_beside(key, tags):
    """`<phone> --try-beside TAG`: a release that is left out for good on this phone gets another try from its next sitting
    on -> exit code. It only writes that down (phone_sittings); no phone is touched."""
    out = beside_out_before(key)
    unknown = [t for t in tags if not any(beside_guard.named(b, [t]) for b in out)]
    if unknown:
        print(f"{key}: {', '.join(unknown)} is not left out; left out now: {', '.join(out) or 'nothing'}", file=sys.stderr)
        return EXIT_CONFIG
    path = try_beside_path(key)
    try:
        with open(path, encoding="utf-8") as fh:
            tries = json.load(fh)
    except (OSError, ValueError):
        tries = []
    os.makedirs(LOG_DIR, exist_ok=True)
    with open(f"{path}.{os.getpid()}.tmp", "w", encoding="utf-8") as fh:
        json.dump([*(tries if isinstance(tries, list) else []), {"started": f"{datetime.datetime.now():%F %T}", "try_beside": tags}],
                  fh, indent=1)
    os.replace(f"{path}.{os.getpid()}.tmp", path)
    spent = beside_guard.total(beside_used(key)) > beside_guard.SLOW_BUDGET_S
    print(f"{key}: {', '.join(tags)} runs again from the next {'night' if spent else 'sitting'} on"
          f"{' (newer releases have used up their time of this one)' if spent else ''}; crashes, hangs or slow launches on "
          f"{beside_guard.NIGHTS} more nights leave it out again")
    return EXIT_OK


def log_size():
    """How long the job log is now; None without one."""
    try:
        _LOG.flush()
        return os.path.getsize(_LOG.name)
    except (OSError, AttributeError, ValueError, TypeError):
        return None


def last_launch(since):
    """The launch the phone's runner named last in the job log after byte `since` (log_size): the engine that was at work when
    the run was cut; "" when none is there."""
    try:
        _LOG.flush()
        with open(_LOG.name, "rb") as fh:
            fh.seek(since)
            named = re.findall(r"^=== (.+ \(\d\d:\d\d:\d\d\))\s*$", fh.read().decode("utf-8", "replace"), re.M)
    except (OSError, AttributeError, ValueError, TypeError):
        return ""
    return named[-1] if named else ""


# ---------------------------------------------------------------- one attempt

class Desk:
    """What a sitting has taken that must go back however it ends (attempt)."""
    hold = None     # PhoneHold
    room = None     # the ledger suffix after an iPhone storage check


def attempt(schedule, key, dev, attempt_no, args):
    """One sitting -> (exit code, reason, the last campaign dir, the campaign dirs it wrote
    SESSION.json in — a dry run: the ones it would; what main() hands to the post step). Exit 0 says
    that a payload run was made and judged; a sitting that made none ends otherwise. The phone the sitting
    takes (in its turn in the line, or by hold_acquire) is given back here and nowhere else, once,
    whatever ended the sitting: an error, a TERM or HUP to this process included (stoppable)."""
    desk = Desk()
    PINS_TAKEN[0] = None if args.dry_run else pins_taken()
    with stoppable(dev["platform"] in FIRING_PLATFORMS and not args.dry_run):
        try:
            got = sitting_of(schedule, key, dev, attempt_no, args, desk)
            owe_post(key, args, got[0], got[3])      # before the ledger says that it is done
            return (got[0], got[1] + desk.room, got[2], got[3]) if desk.room else got
        except (NotReady, FloorShort, TooLate, Busy) as e:
            if desk.room:
                e.args = (str(e) + desk.room,)
            raise
        finally:
            hold_release(desk.hold)


def sitting_of(schedule, key, dev, attempt_no, args, desk):
    """The body of attempt(): what it takes of the phone is in `desk` from the moment it has it."""
    if dev.get("no_list") and not args.cells:
        raise ConfigError(dev["no_list"])
    platform = dev["platform"]
    date = getattr(args, "campaign_day", None) or datetime.date.today().isoformat()
    gap = getattr(args, "gap", None)
    suffix = ("-" + args.suffix.strip("-")) if args.suffix else ""   # always one leading dash
    # a device whose weekly set is in parts runs one part per sitting, named in its campaigns
    part, part_why = sitting_part(schedule, key, dev, args)
    if not part and getattr(args, "part", None) == "release":
        return EXIT_OK, part_why, None, []
    # the weekly plan's runs that earlier sittings this week left (a sitting stopped at release_by, §11)
    left = sitting_left(schedule, key, dev, args)
    cuts = "" if args.dry_run or args.cells else (cuts_untold(key, dev, week_start(datetime.datetime.now()))
                                                  + behind_untold(schedule, key, dev, datetime.datetime.now())
                                                  + moved_untold(key, dev, left, datetime.datetime.now()))
    # the rows the week's runs left open (week_rerun), grouped by catalog after the anchor phase
    release = part and part["tag"] == "release"
    rerun_files = {} if release else week_reruns(schedule, key, dev, left, date)
    # the runs made or given up, not tried again: this firing's (own_firing's set, one for all its sittings) or, for a
    # firing of one sitting, this sitting's
    skip_tonight = getattr(args, "skip_tonight", None)
    skip_tonight = set() if skip_tonight is None else skip_tonight
    args = argparse.Namespace(**dict(vars(args), part_entry=part, week_left=left, rerun_files=rerun_files,
                                     skip_tonight=skip_tonight,
                                     beside_out=beside_out_before(key) if platform == "android" else {},
                                     beside_used=beside_used(key) if platform == "android" else {},
                                     beside_turns=beside_turns_had(schedule, key, dev) if platform == "android" and not args.cells else {}))
    stem = f"{date}-dashboard-v1-{key}" + (f"-{part['tag']}" if part else "") + suffix
    n = attempt_no
    # a weekly sitting never runs in a campaign an earlier sitting of the day ran in (its anchor phase's
    # dir is on disk): admit() would pool both sittings' anchor rows;
    # the next -r<n> is free. Nor does a retake or a repeat that is tried again on its day: its number would be the median of both tries
    while (not args.cells or getattr(args, "retake", None) or getattr(args, "repeat", None)) and os.path.isdir(os.path.join(ROOT, campaign_rel(
            stem + (f"-r{n}" if n > 1 else "") + "-anchor", platform))):
        n += 1
    base = stem + (f"-r{n}" if n > 1 else "")
    env = device_env(dev)
    dry = args.dry_run
    gate = phone_gate_env(dev, args)
    env.update(gate)
    if platform in FIRING_PLATFORMS and not dry:
        env[SUMMARY_LATER] = "1"
    started = time.strftime("%F %T")
    log(f"=== slot {key} ({dev['display']}, {platform}) attempt {attempt_no} campaign base {base}"
        + (" [dry-run]" if dry else ""))
    if getattr(args, "comparison", None):
        # a comparison reads one sitting: the same command run again adds nothing to an earlier sitting's dirs
        for rel in (campaign_rel(f"{base}-anchor", platform), campaign_rel(base, platform)):
            if os.path.lexists(os.path.join(ROOT, rel)):
                raise ConfigError(f"{rel}: cannot resume a comparison with existing records; start a new campaign")
    if n != attempt_no:
        log(f"campaign base {base}: {campaign_rel(stem + (f'-r{attempt_no}' if attempt_no > 1 else '') + '-anchor', platform)}"
            " is on disk from an earlier sitting today")
    if part:
        log(f"part {part['tag']} of the week's parts {'/'.join(p['tag'] for p in device_parts(dev))}: "
            f"{part['cells']}, expected {part.get('expected_hours', '?')} h ({part_why})")
        problem = parts_problem(schedule, dev)
        if problem:
            log(f"WARN the parts and {schedule['cells']} differ, the weekly job misses what no part holds: "
                f"{problem}")
    elif part_why:
        log(f"the week's parts {'/'.join(p['tag'] for p in device_parts(dev))}: {part_why}")
    if left is not None:
        begun = left["set"] != "whole" or len(left["extras"]) != len(dev.get("extra_cells") or []) or left.get("rerun")
        log(f"the week's plan: {', '.join(left_tags(dev, left))} left by this week's earlier sittings — "
            "this sitting runs those" if begun else
            f"the week's order, the longest without a session first: {', '.join(left_tags(dev, left))}")
        if left.get("moved"):
            log(moved_words(dev, left))
        elif left.get("first"):
            log(f"before all others, for the first numbers of a newer release: "
                f"{', '.join(run_tag(f, {e['cells']: e for e in dev.get('extra_cells') or []}) for f in left['first'])}")
    # the device's release_by: the hold is given back by then (§11); never into a keeper's hold
    deadline = None if HOLD_KEEPER is not None else release_deadline(
        dev, getattr(args, "started_at", None) or datetime.datetime.now(), getattr(args, "release_by", None))
    if deadline is not None and platform in GATE_DEADLINE_PLATFORMS:
        # the phone runners start a gate re-run only when it ends by then (the iPhone's: it and the cells
        # after it, §11)
        env["BENCH_GATE_DEADLINE"] = str(int((deadline - datetime.timedelta(
            seconds=hold_eta.GATE_RESERVE_S)).timestamp()))
    if NO_SEND and platform == "android":
        # the runner pushes no model copy while the window is open (run_cell.push_verified reads the clock at each
        # push, so a run that began before the window is held too); the job's own checks come first (§13)
        env["BENCH_NO_SEND_WINDOW"] = f"{NO_SEND[0]}-{NO_SEND[1]}"
    for rerun_file, rows in rerun_files.items():
        log(f"the week's plan: {len(rows)} cell{'s' if len(rows) > 1 else ''} left open earlier this week (a gate re-run "
            f"release_by deferred, a row without a number) — the rerun run over {rerun_file} after the anchor phase"
            + (f"; {len(also)} more, because they are compared with one of these" if (also := came_along(rerun_file)) else ""))

    if HOLD_KEEPER is not None:
        # judged before the preflight, in a dry run too: the preflight's hold check reads
        # the keeper's hold as the sitting's own only once it is known to be the keeper's
        problem = keeper_hold_problem(dev, HOLD_KEEPER)
        if problem:
            raise ConfigError(f"--hold-held-by {HOLD_KEEPER}: {problem}")
        log(f"--hold-held-by {HOLD_KEEPER}: the keeper holds {expand(dev.get('hold'))}")
    files = (list(rerun_files)
             + phase_b_files(schedule, dev, args.cells or (part["cells"] if part else None), left))
    # a phone's own firing waits in the phone's line before it reads the phone (§13); at its turn the phone is this
    # sitting's
    preview = dry and getattr(args, "only", None) and getattr(args, "line_preview", False)
    line = None
    if platform in FIRING_PLATFORMS and (preview or getattr(args, "line", False) and HOLD_KEEPER is None and not dry):
        try:
            until, minutes, what, nxt = line_room(schedule, key, dev, args, deadline)
            until = min(until, getattr(args, "spare", None) or until)      # a start at the spare time leaves the line to the next slot
        except NoSend as e:
            if not dry:
                raise
            log(f"line: the own firing would not join it now: {e} [dry-run]")
        else:
            if dry:
                log(f"line: the own firing joins {expand(dev.get('hold'))}.queue through a keeper at the bench rank, "
                    f"one sitting per part; next part {nxt or 'none'}; it waits until {until:%H:%M} at the latest "
                    f"({what}) [dry-run]")
            elif nxt is None:
                skipped = sorted(os.path.basename(f) for f in skip_tonight)
                return (EXIT_OK, NOTHING_LEFT + (f" (made or skipped tonight: {', '.join(skipped)})" if skipped else ""),
                        None, [])
            else:
                line = desk.hold = line_join(schedule, dev, until, minutes, what)
        if dry:
            line_show(schedule, dev)
    info = PREFLIGHT[platform](dev, dry, files)  # raises Busy / NotReady
    log("preflight ok")
    if getattr(args, "one_part", False) and dev.get("split"):
        info["window_halves"] = True    # one part per sitting: the storage halves, each a part (§13)
    # before the hold: the anchor phase and the first payload run must end by release_by (TooLate)
    fit = window_plan(schedule, key, dev, args, info, deadline) if deadline is not None else None
    if platform == "iphone" and not dry:
        until = deadline
        runs = [p.cells for p in payload_plan(schedule, dev, args, info) if p.cells not in info.get("late", ())]
        if fit is not None and runs:
            anchor_s, run_s = first_need(fit, runs[0])
            until -= datetime.timedelta(seconds=anchor_s + run_s + hold_eta.GATE_RESERVE_S)
    if dry:
        log("plan:")
    if HOLD_KEEPER is not None:
        log(f"hold kept by keeper pid {HOLD_KEEPER} (not acquired / not released by the job)"
            + (" [dry-run]" if dry else ""))
    elif not dry and platform == "iphone":
        desk.hold = hold_acquire(schedule, dev, line=line, until=until)
    elif not dry:
        desk.hold = hold_acquire(schedule, dev, line=line)
    hold = desk.hold
    day = getattr(args, "day", None)    # a sitting by day: what makes it give the phone back early (§19)
    if day is not None and not dry:
        if hold is None:
            raise Busy("no hold to take on this computer: by day nothing runs without one")
        hold.day = day
    if platform == "android":
        # again with every hold of the phone taken: another process may have changed what is on it (§13)
        first = first_part_gate(schedule, key, dev, args, info, dry)
        if fit is not None and first is not None and first.cells != info.get("first_part"):
            log(f"the first run is {first.tag} now that the phone is this sitting's")
            window_test(fit, first, dev, args, deadline)
    rows_out = {}
    if platform == "iphone" and not dry:
        # in a firing that goes on with the next part (own_firing)
        week = week_parts(schedule, key, dev, datetime.datetime.now().astimezone()) if getattr(args, "one_part", False) else None
        others = week and any(p["cells"] not in {*runs, *skip_tonight} for p in week[0])
        spare = ((until - datetime.datetime.now()).total_seconds(), run_s) if fit is not None and runs else None
        retake = bool(getattr(args, "retake", None))
        rows_out = iphone_start(key, dev, runs, schedule["anchors"], env, retake=retake, spare=spare, others=others,
                                week=week if not args.cells or retake else None, desk=desk)
        iphone_tell(key, dev, runs, env)
        if desk.room is not None and spare and (deadline - datetime.datetime.now()).total_seconds() < anchor_s + run_s:
            raise TooLate("the anchor phase and the first run no longer fit after making room")
    for name, why in rows_out.items():
        log(f"{name}: does not start: {why}")
    created = []
    planned = []    # a dry run: the campaign dirs the sitting would create
    unknown = []    # the run flags scripts/run_flags.py does not know, as admit() reads them

    def sitting_dirs():
        return (list(planned) if dry else
                [d for d in created if os.path.exists(os.path.join(ROOT, d, "SESSION.json"))])
    qlock = None
    eta = None
    stopped = False
    prune = True
    try:
        # the Mac measurement window for the whole sitting (schedule "quiet_lock"; Busy when held)
        qlock = None if dry else quiet_lock_take(dev, f"{key} {base}")
        # a phone past its uptime limit is rebooted here, under the hold
        # (reboot_before, opt-in per device; §3) — then the state a reboot
        # changes is read again
        if platform == "android" and day is None and android_reboot_if_stale(dev, dry):
            info["free_gb"] = android_free_gb(dev["serial"])
            log(f"free on /data: {info['free_gb']:.1f} GB" if info["free_gb"] is not None
                else "free on /data: unknown")
        # when the hold is expected back, in the hold itself, rewritten as the sitting moves (§10)
        eta = release_estimate(schedule, key, dev, args, info, hold, dry, deadline)
        if day is not None:
            day.note = eta
        # a dry run's clock for the release_by test: each run taken to end when it is expected to
        clock = (datetime.datetime.now() + datetime.timedelta(seconds=fit.start_length(fit.stages[0]))
                 if fit is not None and dry else None)

        def lost_session(rel_path, phase, cells_file, why):
            """SESSION.json of a run that was stopped because the phone's hold was lost, or given back early by day (§19):
            never admitted, never posted (the dir waits for a person), and the file stays to run this week. What
            a newer release did in it counts."""
            if os.path.isdir(os.path.join(ROOT, rel_path)):
                write_session(rel_path, {"campaign": rel_path, "phase": phase,
                                         "cells": list_name(cells_file, rel_path, not comparison), "device_key": key,
                                         "device_display": dev["display"], "device_identifier": dev["identifier"],
                                         "platform": platform, "attempt": attempt_no, "started": started,
                                         "ended": time.strftime("%F %T"), "admitted": False, "verdict": "LOST",
                                         **({"by_day": True} if day is not None else {}), "reason": why,
                                         **{k: v for k, v in campaign_notes(rel_path).items() if k in ("skipped", "beside")}})
        # --- phase A: the session anchor as its own short campaign
        anchor_camp = f"{base}-anchor"
        anchor_rel = campaign_rel(anchor_camp, platform)
        comparison = None if dry else getattr(args, "comparison", None)
        if comparison:
            mark_comparison(anchor_rel, comparison)
        phase_a = datetime.datetime.now()
        try:
            rc = run_matrix(schedule["anchors"], platform, anchor_camp, env, 45 * 60, dry, watch=eta, hold=hold)
        except HoldLost as e:
            lost_session(anchor_rel, "anchor", schedule["anchors"], str(e))
            raise
        if dry:
            planned.append(anchor_rel)
            log(f"  admission would read {anchor_rel} against the newest admitted session "
                "on the same engine build")
        else:
            created.append(anchor_rel)
            if rc == 124:
                write_session(anchor_rel, {"campaign": anchor_rel, "phase": "anchor",
                                           "admitted": False, "verdict": "TIMEOUT",
                                           "reason": "anchor phase timed out",
                                           "device_key": key, "started": started,
                                           "ended": time.strftime("%F %T")})
                return EXIT_TIMEOUT, "anchor phase timed out", anchor_rel, sitting_dirs()
            with light_step("admission scan", env=gate, logger=log):
                admitted, reason, details = admit(schedule, dev, anchor_rel, platform, sitting=created)
            failed, failed_said = (iphone_silent(key, dev, env, failed_cells(anchor_rel, schedule["anchors"], dev, rows_out))
                                   if platform == "iphone" and not admitted else ([], []))
            write_session(anchor_rel, {"campaign": anchor_rel, "phase": "anchor",
                                       "cells": schedule["anchors"], "device_key": key,
                                       "device_display": dev["display"],
                                       "device_identifier": dev["identifier"],
                                       "platform": platform, "attempt": attempt_no,
                                       "started": started, "ended": time.strftime("%F %T"),
                                       "admitted": admitted,
                                       "verdict": "ADMITTED" if admitted else "ABORTED",
                                       "reason": reason, "anchor": details,
                                       **({"cells_failed": failed} if failed else {}),
                                       "runner_exit": rc, **campaign_notes(anchor_rel)})
            if failed:
                reason += ": " + failed_words(failed_said)     # after SESSION.json: the ledger's alone
            log(f"admission: {'ADMITTED' if admitted else 'ABORTED'} — {reason}")
            unknown += details.get("unknown_flags", [])
            if not admitted:
                return EXIT_ABORTED, reason, anchor_rel, sitting_dirs()

        # --- phase B: the payload, whole or in storage halves
        # an explicit --cells file is single-file mode (a targeted retake, design
        # §5): it names its own rows and never fans out into the storage halves
        halves = phase_b_halves(dev, args, info)
        if halves:
            free = info.get("free_gb")
            if left is not None and left["set"] != "whole":
                log(f"running the halves this week's earlier sittings left ({', '.join(run_tag(h['cells'], {}) for h in halves)}), "
                    "with model rotation")
            elif free is not None and free < float(dev.get("storage_gb_full", 0)):
                log(f"free {free:.1f} GB < {dev['storage_gb_full']} GB for the whole set — "
                    f"running {len(halves)} halves with model rotation")
            elif any(h.get("extra_catalog") for h in halves):
                log(f"running {len(halves)} halves with model rotation: their entries name extra catalogs")
            else:
                log(f"running {len(halves)} halves with model rotation: the whole set would end past release_by")
        # per-device extra files (schedule.json "extra_cells": an arm measured on
        # this device only, e.g. the ONNX Runtime GenAI cells on the Galaxy S26):
        # each runs after the set as its own tagged session with its own timeout
        # (the tag: the entry's "tag", else from the file name as for a half);
        # an explicit --cells retake never fans out into them
        plan = payload_plan(schedule, dev, args, info)
        one_part = getattr(args, "one_part", False)
        worst = EXIT_OK
        last_rel = None
        nextturn = []   # one part per sitting (§13): the runs left for this firing's next turn in the phone's line
        out = collections.defaultdict(list)     # PartState word -> the runs it kept from starting
        late_sends = set()
        late_send_words = "its model files did not get onto the phone in time"
        no_tool = []    # the rows left out of a run, their tool not on the phone (BENCH_TOOLS_NOT_THERE)
        errors = []     # the runs whose runner ended with an error: the records it wrote stand (§5)
        no_files = []       # (list, its rows that did not start for want of their model file)
        came_short = []     # the lists that left rows without a number or with too few runs (not_run.ONCE)
        no_number = []  # an iPhone run's cells without a record, each with the app's own reason
        beside_said = []    # what became of a newer release beside the pinned one, where it did not run whole
        cut_in = []     # the runs that reached their time limit, with the engine that ran then
        lost_hold = lost_phone = ""
        as_if = dry and platform == "android" and first is None

        def state_of(i):
            """(the phone as it reads now, part_state) of the i-th run."""
            phone = (PhoneNow(dev, mine=not dry, free=info.get("free_gb") if dry else None) if platform == "android"
                     else None)
            return phone, state_or_alone(schedule, key, dev, args, info, plan[i], plan[i + 1:], phone)

        def passed_over(p, st):
            """Whether the run does not start; said in the log (hold_eta takes the line) and, but for one that waits for a
            send or is too late, not tried again by this firing. A dry run in which none could start goes on as if they could: its
            plan is then what a night with the copies there would do."""
            if st.word == RUNS:
                return False
            if as_if and st.word in (HELD_BACK, NO_SPACE, UNDER_FLOOR):
                log(f"{p.tag}: would not start now: {st.why} [dry-run]")
                return False
            log(f"skipping {p.cells}: {st.why}")
            for s in fit.stages if fit is not None else ():
                # no run before the next one: the plan's own start test must say what the first one said (first_need)
                s.skipped = s.skipped or s.cells == p.cells
            out[st.word].append(p)
            if st.word not in (HELD_BACK, TOO_LATE):
                skip_tonight.add(p.cells)
            elif not dry and not host_lacks(p.cells, dev)[1]:       # nothing of it can run without a file that only a person fetches
                no_files.append((p.cells, rows_lacking(p.cells, dev)))
            return True
        for i, p in enumerate(plan):
            cells_file, tag, kind = p.cells, p.tag, p.kind
            phone, st = state_of(i)
            if passed_over(p, st):
                continue
            if one_part and last_rel is not None:
                # between parts (§13): the phone goes back to its line when a keeper waits there (or always, by the
                # schedule's own_firing_part_yield); with none waiting the next part follows at once, under
                # the anchor phase it has (a new sitting would run the anchor phase again)
                always = schedule.get("own_firing_part_yield", "waiting") == "always"
                waits = "" if always or dry else line_waiting(dev)
                if always or waits:
                    nextturn = [tag] + [plan[j].tag for j in range(i + 1, len(plan)) if state_of(j)[1].word == RUNS]
                    log("one part per sitting (§13): the phone goes back to its line"
                        + (f" ({waits if day is None else DAY_WAITS})" if waits else "") + f"; {', '.join(nextturn)} "
                        + ("left for a later firing" if day is not None else "at this firing's next turn")
                        + (" [dry-run]" if dry else ""))
                    break
                log(f"between parts (§13): no keeper waits in the phone's line; {tag} follows at once"
                    + (" [dry-run]" if dry else ""))
            base_env = dict(env, **(gap or getattr(args, "repeat", None) or {}).get("env", {}))
            run_env = dict(base_env, **list_env(dev, cells_file))
            catalog = entry_catalog(dev, cells_file)
            if catalog:
                run_env["BENCH_EXTRA_CATALOG"] = os.environ.get("BENCH_EXTRA_CATALOG") or catalog
            gone = info.get("side_build_missing", {}).get(cells_file) if platform == "android" else None
            if gone:
                run_env["BENCH_TOOLS_NOT_THERE"] = " ".join(sorted(gone))
            minutes = (part if release else plan_entry(dev, cells_file) or {}).get("beside_minutes")
            if minutes:    # what this part's new releases beside the pinned ones may take (bench_matrix_mac.sh)
                run_env["BENCH_BESIDE_MINUTES"] = str(int(minutes))
            if release and part.get("beside_seconds") is not None:
                run_env["BENCH_BESIDE_SECONDS"] = str(part["beside_seconds"])
            if getattr(args, "no_beside", False):
                run_env["BENCH_BESIDE_MINUTES"] = "0"      # the runner refuses each pair, for want of time (BESIDE.txt)
                run_env["BENCH_BESIDE_SECONDS"] = "0"
            camp = base if kind in (WHOLE, GAP, REPEAT) else f"{base}-{tag}"
            latest_start = None
            if deadline is not None:
                # release_by (§11): a run expected to end past it is not started, a shorter one after it is;
                # the run under way was never stopped. The hold's own estimate has read this sitting's
                # launches; a dry run's clock is the plan's
                at = clock if dry else datetime.datetime.now()
                # what is left of the night is known better now: asked again before each run
                info.pop("beside_end", None)
                rest = info.get("beside_rest", {}).get(cells_file, {})
                beside_rotation(schedule, key, dev, args, info, [x for x in (eta.sitting if eta is not None else None, fit) if x is not None],
                                None if fit is None or (whole := whole_night(schedule, key, dev, fit)) is None else whole + hold_eta.GATE_RESERVE_S,
                                (deadline - at).total_seconds(), deadline,
                                current=cells_file, ran=() if last_rel is None else {q.cells for q in plan[:i] if not any(q in held for held in out.values())})
                if phone is not None and info.get("beside_rest", {}).get(cells_file, {}) != rest:
                    # lines that the run takes along after all need the room of their caches
                    st = part_state(schedule, key, dev, args, info, p, plan[i + 1:], phone)
                    if passed_over(p, st):
                        continue
                need, end = run_start_test(eta.sitting if eta is not None else fit, cells_file, at,
                                           profile=getattr(args, "profile", False) and platform == "android")
                if need is None and eta is not None:
                    need, end = run_start_test(fit, cells_file, at,
                                               profile=getattr(args, "profile", False) and platform == "android")
                if need is not None and end > deadline:
                    saved = make_room(schedule, key, dev, args, info, p, deadline, at, over=(end - deadline).total_seconds())
                    need, end = need - saved, end - datetime.timedelta(seconds=saved)
                    if saved and phone is not None:
                        phone.forget(cells_file)
                if need is None:
                    log(f"WARN release_by: no estimate of {cells_file}; it runs")
                elif end > deadline:
                    passed_over(p, PartState(TOO_LATE, f"release_by {deadline:%F %H:%M}: {tag} (~{hold_eta.fmt_span(need)}) "
                                             f"would end {end:%H:%M} — not started, {later_words(schedule, key)}; a shorter "
                                             "run after it goes on" + (" [dry-run]" if dry else ""), []))
                    continue
                else:
                    latest_start = deadline - datetime.timedelta(seconds=need)
                    if dry:
                        clock = end
            if platform == "android":
                log(f"storage for {tag}: {st.why}" + (" [dry-run]" if dry else ""))
                missing, rest = host_lacks(cells_file, dev) if no_send_until() is not None else ([], True)
                if missing:
                    log(f"{tag}: {host_lacks_words(missing, rest)}")
            if st.drops:
                # the room it needs is made now that it is known to start, and read again (§13): other copies only,
                # never what tonight still needs (kept_models)
                log(f"{tag}: {len(st.drops)} other entries of models/ go first ({sum(phone.sizes[n] for n in st.drops):.1f} GB)")
                android_drop(dev["serial"], {n: phone.sizes[n] for n in st.drops}, dry)
                if not dry:
                    phone, st = state_of(i)
                    if st.word == RUNS and st.drops:
                        st = PartState(NO_SPACE, f"{st.why}: the copies that had to go are still there", [])
                    log(f"storage for {tag} after that: {st.why}")
                    if passed_over(p, st):
                        continue
            if gone:
                rows = rows_without_tool(cells_file, dev, gone)
                no_tool.append(f"{tag} ({rows})")
                log(f"{tag}: rows left out, side build not on the phone ({builds_words(gone)}): {rows}"
                    + (" [dry-run]" if dry else ""))
            if platform == "android" and not dry:
                leave_idle_out(cells_file, dev, gone)
            rel_path = campaign_rel(camp, platform)
            ordinary = list_limit(dev, p, plan)
            session_timeout = run_limit(schedule, key, dev, args, info, cells_file, ordinary)
            if info.get("beside_end") and info["beside_end"][0] < deadline.timestamp():
                # The lines may extend a run's time limit only into spare time. Never shorten the pinned limit.
                session_timeout = min(session_timeout, max(ordinary, info["beside_end"][0] - at.timestamp()))
            if gap and deadline is not None and not dry:
                # its lengths may be estimates: it is stopped when the phone is due back, whatever it is doing
                session_timeout = min(session_timeout, max((deadline - datetime.datetime.now()).total_seconds(), 1.0))
            if kind == REPEAT and not dry:
                # its minutes count from the anchor phase on, and it is stopped when the phone is due back
                end = min([phase_a + datetime.timedelta(seconds=args.repeat["seconds"])] + ([deadline] if deadline else []))
                session_timeout = min(session_timeout, max((end - datetime.datetime.now()).total_seconds(), 1.0))
            # Capture the runnable payload before launch, independently of later regeneration.
            rung = not dry and platform == "mac" and is_rung_file(
                cells_key(cells_file), {cells_key(f) for q in device_parts(dev) for f in q.get("rungs", [])})
            rung_cells = {}
            if rung:
                try:
                    rung_cells = mac_rung_cells(cells_file)
                except (OSError, ValueError) as e:
                    log(f"rung {cells_file}: cannot read before launch ({e}); no rung_rows will be recorded")
            prof_rc, log_at = None, log_size()
            run_env.update(beside_env(args, info, cells_file, dev, st, dry))
            if platform == "android":
                run_env = turns_env(key, dev, cells_file, run_env, base_env)
            try:
                if platform == "android" and not dry:
                    asked = datetime.datetime.now()
                    needed_files = send_first(hold, dev, phone, cells_file, run_env, session_timeout, latest_start)
                    if needed_files and latest_start is not None and datetime.datetime.now() > latest_start:
                        late_sends.add(cells_file)
                        passed_over(p, PartState(TOO_LATE, f"release_by {deadline:%F %H:%M}: {tag}: {late_send_words} "
                                                 f"to start by {latest_start:%H:%M} — not started, {later_words(schedule, key)}; "
                                                 "a shorter run after it goes on", []))
                        continue
                    if gap or kind == REPEAT:       # stopped at a time of day, however long the sends took
                        session_timeout = max(session_timeout - (datetime.datetime.now() - asked).total_seconds(), 1.0)
                if comparison:
                    mark_comparison(rel_path, comparison)
                limit = session_timeout
                if deadline is not None and cells_file == info.get("again"):
                    # its last run was too long: this one ends by release_by, however far it is
                    limit = min(limit, max((deadline - (at if dry else datetime.datetime.now())).total_seconds()
                                           - hold_eta.GATE_RESERVE_S, 60.0))
                    log(f"{tag}: too long last time, once more as the first list; stopped after "
                        f"{hold_eta.fmt_span(limit)}, for release_by")
                rc = run_matrix(cells_file, platform, camp, run_env, limit, dry, watch=eta, hold=hold)
                if rc == 124 and cells_file == info.get("again"):
                    cuts += f"; {tag} was too long twice running and was stopped: it waits, the next step is to split the list"
                if getattr(args, "profile", False) and platform == "android" and rc != 124:
                    # a retake's native-benchmark row: the per-op pair in the same campaign, under the hold
                    prof_rc = run_profile(cells_file, camp, run_env, PROFILE_TIMEOUT_S, dry, watch=eta, hold=hold)
                # after a run that did not end with 0 its engine was ended (run_on_phone): one that is still there is told
                stays = engines_left(dev["serial"]) if platform == "android" and not dry and rc != 0 else {}
            except HoldLost as e:
                lost_session(rel_path, "payload", cells_file, str(e))
                if last_rel is None:
                    raise
                lost_hold = f"{tag} stopped, left for a later sitting: {e}"
                lost_hold = ("the phone was given back early: " if isinstance(e, DayOver) else
                             "the phone's hold was lost: ") + lost_hold
                log(f"HOLD LOST: {lost_hold}")
                break
            # made: whatever came of it, this firing does not make it again
            skip_tonight.add(cells_file)
            last_rel = rel_path
            if dry:
                planned.append(rel_path)
                continue
            if rc not in (0, 124):
                errors.append(f"{tag} (exit {rc})")
            if kind in (HALF, RERUN) and dev.get("split"):
                # the measured storage floors (design §3, §7): what this half
                # consumed this sitting, and what its copies occupy on the phone
                # with their caches — the latter is what min_free_gb should carry
                free, after = phone.free, android_free_gb(dev["serial"])
                foot = android_present_gb(dev["serial"], cells_file, dev)
                used = (f"{free - after:.1f} GB" if free is not None and after is not None
                        else "unknown")
                log(f"free after {tag}: {after:.1f} GB" if after is not None
                    else f"free after {tag}: unknown")
                log(f"{tag} used {used} this sitting; on-device footprint of {tag}: {foot:.1f} GB "
                    "(models + caches — the measured floor for min_free_gb)")
            if platform == "android" and rc != 124:     # after a timeout an engine may still run: the prune waits for it
                drop_beside_caches(schedule, dev, [cells_file], hold=hold)
            created.append(rel_path)
            rung_rows = None
            if rung:
                measured = mac_rung_records(rel_path, rung_cells, dev["identifier"])
                expected, have = len(rung_cells), len(measured)
                payload = {line for line, c in rung_cells.items() if not c["anchor"]}
                current = read_rung_rows(cells_key(cells_file))
                if current is None or payload != current:
                    # An explicit empty snapshot also prevents legacy filename coverage.
                    log(f"rung {cells_file}: missing, unreadable or changed during the run; no rung_rows recorded")
                    rung_rows = set()
                else:
                    rung_rows = measured & payload
            else:
                expected, have = cells_with_records(rel_path, cells_file, platform, dev["identifier"], key)
            if platform == "iphone":
                rows_out.update(iphone_untold(rel_path))
            failed, failed_said = (iphone_silent(key, dev, env, failed_cells(rel_path, cells_file, dev, rows_out))
                                   if platform == "iphone" else ([], []))
            no_number += failed_said
            if platform == "iphone" and rc != 124:
                iphone_model_files(dev, rel_path, cells_file, env)
            spread = list_copy.spread_words(cells_file, ROOT)       # a row of such a list is due with its list alone
            lacking = rows_not_run(rel_path, cells_file, platform, dev["identifier"], key, rows_out,
                                   platform in FIRING_PLATFORMS and cells_file not in rerun_files and not args.cells and not spread,
                                   not rc or run_env.get("GATE_RETRY") == "0")
            no_file = [d for d in lacking if d["why"] == not_run.NO_FILE]
            if no_file:
                no_files.append((cells_file, no_file))
                log(f"{tag}: {len(no_file)} of {expected} rows not started, their model file is not here: {no_file_words(no_files[-1:])}")
            not_there = [d["cell"] for d in lacking if d["why"] == not_run.NO_TOOL]
            if not_there:
                log(f"{tag}: {len(not_there)} of {expected} rows not run, their engine is not on the phone; left for a later "
                    f"firing this week (the rerun run): {'; '.join(not_there)}")
            deferred = [d for d in lacking if d["why"] == not_run.DEFERRED]
            owed = [d for d in deferred if d.get("recorded")]
            if owed:
                deferred = [d for d in deferred if d not in owed]
                log(f"gate: the list ended before {len(owed)} re-run{'s' if len(owed) > 1 else ''} ({'; '.join(d['cell'] for d in owed)}): left for a later "
                    "firing this week (the rerun run)")
            if deferred:
                log(f"gate: {len(deferred)} re-run{'s' if len(deferred) > 1 else ''} deferred at release_by "
                    f"({'; '.join(d['cell'] for d in deferred)}): quarantined, the cell"
                    f"{'s' if len(deferred) > 1 else ''} left for a later firing this week (the rerun run)")
            left_out = rows_left_out(rel_path)
            for r in left_out:
                log(f"left out: {r['cell']}: {r['reason'].replace('-', ' ')}")
            missing = not_run.due({"not_run": lacking}, not_run.ONCE)
            if missing:
                came_short.append(f"{tag} ({len(missing)} of {expected})")
                log(f"{tag}: {len(missing)} of {expected} rows without a number or with too few runs; due again at a later firing this week, once "
                    f"(the rerun run): {'; '.join(missing)}")
                # not by this firing: what kept them from their number is still there
                skip_tonight.add(rerun_cells_path(key, date, catalog or entry_catalog(dev, cells_file), once=True))
            # the payload session runs its own anchor row first; re-judge it
            # so a contention that began after phase A is not admitted blindly
            with light_step("admission scan", env=gate, logger=log):
                own_ok, own_reason, own_details = admit(schedule, dev, rel_path, platform, sitting=created)
            unknown += own_details.get("unknown_flags", [])
            verdict = "TIMEOUT" if rc == 124 else "COMPLETED"
            # the iPhone runner ends a session whose phone stopped accepting
            # launches (two refusals in a row) and says so in DEVICE_LOST.txt:
            # the verdict is DEVICE, the captured cells stand, admission is
            # still the anchor's (design §5; the 2026-09-09 05:30 firing)
            lost = read_lines(os.path.join(ROOT, rel_path, "DEVICE_LOST.txt"))
            if not lost and stays != {}:
                lost = ["the phone's process list could not be read after the run" if stays is None else
                        "an engine still runs on the phone: " + ", ".join(f"{n} (pid {p})" for p, n in stays.items())]
            if lost:
                verdict = "DEVICE"
                log(f"device lost mid-session: {lost[-1]}")
            releases = measured_releases(rel_path, cells_file, dev["identifier"]) if platform == "android" else []
            write_session(rel_path, {"campaign": rel_path, "phase": "payload",
                                     "cells": list_name(cells_file, rel_path, not comparison),
                                     "device_key": key,
                                     "device_display": dev["display"],
                                     "device_identifier": dev["identifier"],
                                     "platform": platform, "attempt": attempt_no,
                                     "started": started, "ended": time.strftime("%F %T"),
                                     **spread_session(own_ok, own_reason, spread), "verdict": verdict, "anchor": own_details,
                                     "anchor_phase": anchor_rel, "runner_exit": rc,
                                     "cells_expected": expected, "cells_with_records": have,
                                     **({"cells_failed": failed} if failed else {}),
                                     **({"not_run": lacking} if lacking else {}),
                                     **({"rung_rows": sorted(rung_rows)} if rung_rows is not None else {}),
                                     **({"device_lost": lost} if lost else {}),
                                     **({"left_out": left_out} if left_out else {}),
                                     **({"carries": rerun_files[cells_file]} if cells_file in rerun_files else {}),
                                     **({"along": along} if (along := came_along(cells_file)) else {}),
                                     **({"along_lost": lost_too} if along and (lost_too := along_without(
                                         rel_path, cells_file, platform, dev["identifier"], key)) else {}),
                                     **({"releases": releases} if releases else {}),
                                     **({"extra_catalog": catalog} if catalog else {}),
                                     **({"part": part["tag"]} if part else {}),
                                     **({"release_by": deadline.strftime("%Y-%m-%d %H:%M")}
                                        if deadline is not None else {}),
                                     **({"retake": args.retake} if getattr(args, "retake", None) else {}),
                                     **({"gap": {k: gap[k] for k in ("cells", "rows")}} if gap else {}),
                                     **({"repeat": {k: args.repeat[k] for k in ("ids", "nights")}}
                                        if getattr(args, "repeat", None) else {}),
                                     **({"profile": {"exit": prof_rc, "dir": f"{rel_path}/profiles"}}
                                        if prof_rc is not None else {}),
                                     **campaign_notes(rel_path)})
            if platform == "android":
                beside_said.append(beside_became(args, key, dev, cells_file, rel_path))
            if rc == 124:
                worst = max(worst, EXIT_TIMEOUT)
                cut_in.append(f"{tag} was cut at its time limit" + (f" while {ran} ran" if (ran := last_launch(log_at)) else ""))
            elif lost:
                worst = max(worst, EXIT_DEVICE)
            elif not own_ok:
                worst = max(worst, EXIT_ABORTED)
            owe_post(key, args, EXIT_ABORTED, sitting_dirs())     # what is whole so far, should this process end here
            if lost and platform == "android":
                # no number is made beside an engine that cannot be ended, nor on a phone that is not there
                lost_phone = f"{tag}: {lost[-1]}; no run after it"
                log(f"DEVICE: {lost_phone}")
                break
        if not dry and platform not in FIRING_PLATFORMS:
            rc = sh([PY, os.path.join(ROOT, "scripts", "render_dashboard.py")], timeout=300)[0]
            log(f"render_dashboard exit {rc}")
        if out[NO_SPACE] and not one_part:
            worst = max(worst, EXIT_DEVICE)     # an own firing goes on with its other parts: its reason says it
        reason = "ok" if worst == EXIT_OK else VERDICT_NAME[worst].lower()
        reason += cuts
        # a flag no reader knows costs its own runs, not the sitting: the ledger names it for the person who adds it
        reason += "".join(f"; {text}" for text in filter(None, [lost_phone, *cut_in, *beside_said, *unknown]))
        for word, said in ((NO_BUILD, "skipped, side build not on the phone"),
                           (NO_SPACE, "skipped, too little free space on the phone (needs a human look)"),
                           (UNDER_FLOOR, "skipped tonight, the free space during the part would fall below the phone's "
                                         f"floor ({dev.get('free_floor_gib')} GiB)"),
                           (HELD_BACK, "not started, model copies not on the phone in the no-send window")):
            by = {}
            for p in out[word]:
                own = own_build_words(info.get("side_build_missing", {}).get(p.cells)) if word == NO_BUILD else ""
                by.setdefault(f"skipped, {own}" if own else said, []).append(os.path.basename(p.cells) if word == NO_BUILD else p.tag)
            reason += "".join(f"; {why}: {', '.join(names)}" for why, names in by.items())
        reason += "".join(f"; not started, {p.tag}: {info['long'][p.cells]}" for p in out[TOO_LONG])
        if no_files:
            reason += f"; {NO_FILE}: {no_file_words(no_files)}"
        if came_short:
            reason += f"; rows without all their runs, due again this week: {', '.join(came_short)}"
        if no_tool:
            reason += f"; {ROWS_LEFT_OUT}: {', '.join(no_tool)}"
        if errors:
            reason += f"; the runner ended with an error in {', '.join(errors)}"
        if rows_out and last_rel is not None:
            by = {}
            for name, why in rows_out.items():
                by.setdefault(why, []).append(name)
            reason += "; not started: " + "; ".join(f"{', '.join(names)}: {why}" for why, names in by.items())
        if no_number:
            reason += f"; no number for {len(no_number)} cell{'s' if len(no_number) > 1 else ''}: {failed_words(no_number)}"
        if platform == "mac":
            reason += beside_words(created)
        if out[TOO_LATE]:
            why = (f"release_by {deadline:%H:%M}: not started, {later_words(schedule, key)}: "
                   + ", ".join(p.tag + (f" ({late_send_words})" if p.cells in late_sends else "") for p in out[TOO_LATE]))
            if last_rel is None:
                # The anchor phase ran alone: no post, and the payload is left for a later firing.
                prune = not late_sends    # after a late send, give the phone back without waiting for cleanup
                return EXIT_BUSY, f"{why} (no payload run fits after the anchor phase)", anchor_rel, sitting_dirs()
            reason += f"; {why}"
        if nextturn:
            reason += f"; one part per sitting: {', '.join(nextturn)} " + (
                "left for a later firing: another program waits for the phone" if day is not None else
                "at the firing's next turn in the phone's line")
        if lost_hold:
            reason += f"; {lost_hold}"
        if resting_words(dev):
            reason += f"; {resting_words(dev)}"
        if last_rel is None:
            # the anchor phase ran and no payload run could start after it (the phone changed under the anchor phase):
            # nothing measured, no post
            return (EXIT_DEVICE if out[NO_SPACE] or out[UNDER_FLOOR] or out[NO_BUILD] else EXIT_BUSY,
                    "no payload run after the anchor phase" + reason[len("ok" if worst == EXIT_OK else VERDICT_NAME[worst]):],
                    anchor_rel, sitting_dirs())
        return worst, reason, last_rel, sitting_dirs()
    except (KeyboardInterrupt, SystemExit):
        stopped = True      # this process was told to end: the phone goes back now, uncleaned (the next sitting's prune)
        raise
    finally:
        try:
            if platform == "android" and prune and not stopped and day is None:   # by day somebody may wait: the night cleans up
                try:
                    android_prune(dev["serial"], dev, dry, schedule=schedule, hold=hold)
                except Exception as e:
                    log(f"WARN android prune failed: {type(e).__name__}: {e}")
        finally:
            if eta is not None:
                eta.stop()   # no estimate written after this: the hold goes next (attempt)
            quiet_lock_release(qlock)
            if HOLD_KEEPER is not None:
                log(f"hold kept by keeper pid {HOLD_KEEPER} (not acquired / not released by the job)")


def retake_groups(key, dev, write=True, builds=True, due=None):
    """The device's pending retakes -> {entry catalog: [retake]}, one sitting each (retake_sitting; the evening step asks
    too: night_runs); {} when there is none or the retake state is unusable. `write`: mark the expired and superseded.
    `builds`: a pair of versions whose older build is not on this computer stays out and pending. The evening step takes
    it along (False), and so gets the build for the night (NightBuilds). `due`: when the sitting begins, if not now."""
    try:
        gone = []
        entries = regression_watch.pending_retakes(LOG_DIR, key, write=write, root=ROOT, gone=gone, due=due)
        for rid, why in gone:
            log(f"retake {rid} superseded: {why} (the cell's row changed after it was queued; not run)")
        groups = {}
        for entry in entries:
            label = regression_watch.missing_build(ROOT, entry) if builds else ""
            if label:
                log(f"retake {entry['id']} waits: the build {label} of its pair is not on this computer (the evening step fetches it)")
                continue
            session = read_session_json(entry["red_campaign"]) if entry.get("red_campaign") else {}
            source = entry.get("cells_file")
            catalog = session.get("extra_catalog") or (entry_catalog(dev, source) if source else None)
            groups.setdefault(catalog, []).append(entry)
        return groups
    except (regression_watch.Config, OSError, ValueError, KeyError) as e:
        log(f"WARN retake state unusable, no retake this sitting: {e}")
        return {}


def retake_file(schedule, key, dev, catalog, entries, date):
    """(the cells file of the retake sitting of `date` over `entries`, written now and named from ROOT, its slug, its
    rows); None when it cannot be made: the retake state is the autopilot's, never a reason to skip the weekly set."""
    try:
        path, slug, rows = regression_watch.write_retake_cells(ROOT, LOG_DIR, schedule["anchors"],
                                                               PLATFORM_TOKEN[dev["platform"]],
                                                               key + catalog_suffix(catalog), entries, date)
        if catalog:
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(EXTRA_CATALOG_HEADER + json.dumps(catalog) + "\n")
    except (regression_watch.Config, OSError, ValueError, KeyError) as e:
        log(f"WARN retake state unusable, no retake this sitting: {e}")
        return None
    return os.path.relpath(path, ROOT), slug, rows


def retake_sitting(schedule, key, dev, args, weekly_follows=False):
    """The device's pending retakes grouped by entry catalog into sittings before its weekly set
    (docs/dashboard-autopilot-v1.md §8) -> its exit code, or None when it has none. The cells file is generated per sitting
    (regression_watch.retake_cells_text: the platform's anchor rows, then each retake's row byte for
    byte), the sitting is attempt() with that file and the suffix retake-<slug> (its own campaign, a
    single-file sitting), and it closes as a sitting does: its ledger line, then the post step, which
    judges it (the red segment). Exit 0 marks the retakes done with the payload campaign; another
    exit counts an attempt (abandoned after regression_watch.RETAKE_MAX_ATTEMPTS). One that ran in this firing, if only
    its anchor phase, is not taken again by it, when a busy phone sends the firing here a second time. A dry run writes
    the generated cells file its plan names and changes no retake state. weekly_follows: the weekly
    set runs after it (its hold's release estimate says so: that set takes a new hold)."""
    tried = getattr(args, "skip_tonight", None) or ()
    groups = {c: g for c, g in retake_groups(key, dev, write=not args.dry_run).items() if any(e["id"] not in tried for e in g)}
    codes = []
    for i, (catalog, group) in enumerate(groups.items()):
        last = i == len(groups) - 1
        code = retake_group(schedule, key, dev, args, group, catalog, weekly_follows=weekly_follows and last,
                            more=weekly_follows or not last)
        if code is not None:
            codes.append(code)
        if code in (EXIT_BUSY, EXIT_DEVICE):
            return code
    return max(codes) if codes else None


def retake_result(code, reason, sessions):
    """(exit code, reason) of a retake sitting as regression_watch.finish_retakes counts it, from its SESSION.json files.
    0 marks the retakes done, so only when their run was made and every row of it has a record. The busy code leaves them
    pending and counts no attempt: their run was not made (the phone busy, not ready, short of space; an anchor phase
    that was not admitted counts, as it always has), or a row's gate re-run was deferred at release_by, or a row did not start
    for want of its engine or its model file (its next sitting takes it). A row that only came along (SESSION.json "along")
    is no retake: what became of it says nothing here."""
    made = [s for s in sessions if s.get("phase") == "payload"]
    if code != EXIT_OK:
        ran = bool(made) or (bool(sessions) and code in (EXIT_ABORTED, EXIT_TIMEOUT))
        return (code if ran else EXIT_BUSY), reason
    if not made:
        return EXIT_BUSY, f"{reason}; its run was not made"
    for why, words in ((not_run.DEFERRED, "the gate's re-run was deferred at release_by in"),
                       (not_run.NO_TOOL, "an engine was not on the phone in"),
                       (not_run.NO_FILE, "a model file was not on this host in")):
        held = [str(s.get("campaign")) for s in made
                if any(side_by_side.plain(d.get("row") or "") not in (s.get("along") or ()) for d in not_run.of(s, why))]
        if held:
            return EXIT_BUSY, f"{reason}; {words} {', '.join(held)}"
    short = [f"{s.get('cells_with_records')} of {s.get('cells_expected')} rows of {s.get('campaign')}" for s in made
             if (s.get("cells_with_records") or 0) + len(s.get("along_lost") or ()) < (s.get("cells_expected") or 0)]
    if short:
        return EXIT_ABORTED, f"{reason}; records for only {', '.join(short)}"
    return code, reason


def retake_group(schedule, key, dev, args, entries, catalog, weekly_follows=False, more=False):
    """One retake sitting for rows that share the same entry catalog. more: the firing measures on after it."""
    suffix = catalog_suffix(catalog)
    # the day of the job's clock: the evening before wrote the same name (night_runs)
    date = datetime.datetime.now().date().isoformat()
    made = retake_file(schedule, key, dev, catalog, entries, date)
    if made is None:
        return None
    rel, slug, rows = made
    ids = [e["id"] for e in entries]
    profile, why = regression_watch.profile_plan(dev["platform"], entries)
    rargs = argparse.Namespace(**dict(vars(args), cells=rel, suffix=f"retake-{slug}{suffix}", profile=profile,
                                      retake={"ids": ids, "cells_file": rel, "rows": rows},
                                      weekly_follows=weekly_follows, campaign_day=date))
    log(f"=== retake: {len(ids)} pending for {key} ({', '.join(ids)}): one sitting over {rel} before the "
        "weekly set" + (" [dry-run]" if args.dry_run else ""))
    log(f"retake profile: {why}")
    t0, started = time.time(), time.strftime("%F %T")
    code, reason, camp, sitting = EXIT_CONFIG, "", "", []
    try:
        code, reason, camp, sitting = attempt(schedule, key, dev, 1, rargs)
    except Busy as e:
        code, reason = EXIT_BUSY, str(e)
        log(f"BUSY: {e}")
    except NotReady as e:
        code, reason = EXIT_DEVICE, str(e)
        log(f"DEVICE: {e}")
    except ConfigError as e:
        code, reason = EXIT_CONFIG, str(e)
        log(f"CONFIG: {e}")
    if sitting and getattr(args, "skip_tonight", None) is not None:
        args.skip_tonight.update(ids)
    if not args.dry_run:
        fcode, freason = retake_result(code, reason, [read_session_json(d) for d in sitting])
        try:
            regression_watch.finish_retakes(LOG_DIR, ids, fcode, freason, camp or "", cells_file=rel,
                                            suffix=rargs.suffix)
        except (regression_watch.Config, OSError) as e:
            log(f"WARN retake state not updated ({e}): the retakes stay as they were")
        ledger({"started": started, "ended": time.strftime("%F %T"), "device": key, "campaign": camp or "",
                "verdict": VERDICT_NAME.get(code, str(code)), "reason": f"retake {', '.join(ids)}: {reason}",
                "exit": code, "minutes": round((time.time() - t0) / 60, 1), "attempt": 1})
    log(f"=== retake done: {VERDICT_NAME.get(code, code)} ({reason}) exit {code}")
    leave_post(key, dev, args, code, sitting)
    after_phone(more=more)
    return code


# ---------------------------------------------------------------- DDP lab units (docs/dashboard-autopilot-v1.md §9)

# the autopilot's switch: ddp_weekly turns the lab-unit slot on (it goes
# off when another host runs the weekly DDP set), ddp_max_sessions caps the Device Run
# sessions one sitting may start (the plan's count, read before any is billed)
SWITCH = os.path.join(ROOT, "ops", "autopilot", "switch.json")
DDP_REASON = "ddp lab unit: no session anchor; each run carries its cap marks and the text check"
# a lab unit's sitting is due when no admitted session of it ended in this many days before the firing
# (schedule.json interval_days overrides): a rolling window, not the attached devices' Monday week, so a
# Sunday-night sitting is not repeated by the Monday 02:00 firing (2026-10-18)
DDP_INTERVAL_DAYS = 6


def load_switch(path=None):
    """(ddp_weekly, ddp_max_sessions) of the switch (default SWITCH) with the checkout's own switch.local.json on
    top (scripts/switches.py): only true turns the slot on; the cap is a whole number >= 0 (absent or anything
    else: 0, no session); no file = off. ConfigError when the committed file does not parse."""
    try:
        sw = switches.read(path or SWITCH).values
    except ValueError as e:
        raise ConfigError(str(e))
    return sw["ddp_weekly"], sw["ddp_max_sessions"]


def one_line(text, n=400):
    """A reason for the ledger (one TSV field): whitespace runs to one space, the last n characters."""
    text = " ".join(str(text or "").split())
    return text if len(text) <= n else "…" + text[-(n - 1):]


def log_tail(n=3):
    """The last lines of this sitting's log (a runner prints into it through the pipe), for a reason. SESSION.json, which is
    published, holds it: so without the names of the Cloud project, the bucket and the account."""
    if not _LOG:
        return ""
    try:
        with open(_LOG.name, errors="replace") as fh:
            lines = [ln.strip() for ln in fh if ln.strip()]
    except OSError:
        return ""
    return one_line(billing.nameless(" | ".join(lines[-n:])))


def ddp_doctor():
    """(rc, output) of the checks `bench doctor --platform ddp` makes required, alone (scripts/doctor.py
    check_ddp): gcloud on PATH and signed in (its exit code only, the token is never read),
    huggingface_hub, the pinned engine files (BENCH_ANDROID_BIN_DIR, else android/bin). Not the whole
    doctor: it also lists `adb devices` and `xcrun devicectl list devices`, and with one Android phone
    attached runs `adb -s <serial> shell sha256sum …` on it, which a lab unit's sitting must not do to a
    phone another run may be measuring."""
    code = ("import sys; sys.path.insert(0, sys.argv[1]); import doctor; doctor.check_ddp(True); "
            "[print(f'{s:4}  {n}  {d}'.rstrip()) for s, n, d in doctor._RESULTS]; "
            "sys.exit(1 if any(s == doctor.FAIL for s, _, _ in doctor._RESULTS) else 0)")
    return sh([PY, "-c", code, os.path.join(ROOT, "scripts")], timeout=180)


def ddp_plan(cells, ddp_id, campaign, env=None):
    """The plan `bench matrix <cells> --ddp <id> --dry-run` prints (android/ddp/run_ddp.py: no gcloud,
    no network, the models looked up in the local HF cache only) -> {jobs, sessions, skipped, cells:
    (arm, model id, task) per job, skips, upload_objects, upload_bytes, uncached, device_minutes (run_ddp's
    own estimate), engine}; ConfigError with the output's tail when it prints no summary. env: the unit's
    (schedule.json), over this process's, as the sitting's run gets it."""
    rc, out = sh([os.path.join(ROOT, "bench"), "matrix", cells, "--ddp", ddp_id, "--campaign", campaign,
                  "--dry-run"], timeout=900, env=dict(os.environ, **env) if env else None)
    plan, summary, upload = {"cells": [], "skips": []}, None, {}
    for ln in out.splitlines():
        if not ln.startswith("{"):
            continue
        try:
            d = json.loads(ln)
        except ValueError:
            continue
        if "job" in d:
            plan["cells"].append(tuple(d["cell"].split()[:3]))
        elif "skip" in d:
            plan["skips"].append(f"{d['skip']}: {d.get('reason')}"
                                 + (f" (exclude-on {d['excludeOn']})" if d.get("excludeOn") else ""))
        elif "uploadCandidates" in d:
            upload = d
        elif "summary" in d:
            summary = d["summary"]
    if rc != 0 or summary is None:
        raise ConfigError(f"the DDP plan (bench matrix {cells} --ddp {ddp_id} --dry-run) exit {rc}: "
                          + one_line(" | ".join(out.strip().splitlines()[-4:])))
    plan.update(jobs=summary.get("jobs", 0), sessions=summary.get("sessions", 0),
                skipped=summary.get("skipped", 0), device_minutes=summary.get("deviceMinutes"),
                engine=summary.get("engine"), upload_objects=len(upload.get("uploadCandidates") or []),
                upload_bytes=upload.get("uploadBytes") or 0, uncached=upload.get("uncached") or [])
    return plan


def ddp_time(text):
    """A Device Run API time ("2026-10-16T09:27:28.344Z", up to nanoseconds) -> aware datetime, or None."""
    m = re.match(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(\.\d+)?Z$", text or "")
    if not m:
        return None
    return datetime.datetime.fromisoformat(m.group(1) + (m.group(2) or ".0")[:7] + "+00:00")


def ddp_facts(rel):
    """The Device Run sessions a lab unit's campaign dir pulled (ddp/session-<n>.json, else the response
    in ddp/operation-<n>.json, as run_ddp.py reads them back) -> {sessions: [ids], jobs, device_minutes:
    the executions' start -> end summed, results: {resultType: jobs}}."""
    found = {}
    for p in glob.glob(os.path.join(ROOT, rel, "ddp", "*.json")):
        m = re.fullmatch(r"(session|operation)-(\d+)\.json", os.path.basename(p))
        if m:
            found.setdefault(int(m.group(2)), {})[m.group(1)] = p
    sessions, jobs, secs, results = [], 0, 0.0, collections.Counter()
    for n in sorted(found):
        doc = {}
        for kind in ("session", "operation"):
            try:
                with open(found[n][kind]) as fh:
                    d = json.load(fh)
            except (KeyError, OSError, ValueError):
                continue
            d = (d.get("response") or {}) if kind == "operation" and isinstance(d, dict) else d
            if isinstance(d, dict) and "sessionReport" in d:
                doc = d
                break
        if not doc:
            continue
        sessions.append((doc.get("name") or "").rsplit("/", 1)[-1] or f"session {n}")
        for j in (doc.get("sessionReport") or {}).get("jobReports") or []:
            jobs += 1
            results[(j.get("result") or {}).get("resultType") or "?"] += 1
            for e in j.get("executionReports") or []:
                a, b = ddp_time(e.get("startTime")), ddp_time(e.get("endTime"))
                if a and b:
                    secs += (b - a).total_seconds()
    return {"sessions": sessions, "jobs": jobs, "device_minutes": round(secs / 60, 1), "results": dict(results)}


def ddp_window(dev, now):
    """(days, start) of a lab unit's window at `now`: its interval_days (DDP_INTERVAL_DAYS), and now
    minus that many days."""
    days = float(dev.get("interval_days", DDP_INTERVAL_DAYS))
    return days, now - datetime.timedelta(days=days)


def ddp_asked(d):
    """The files of campaign dir d that show a Device Run session was asked for, and so may be billed: the
    stored operations, else run_ddp.py's ddp/creates.json when it names one (a POST with no answer stored)."""
    posted = glob.glob(os.path.join(d, "ddp", "operation-create-*.json"))
    asked = os.path.join(d, "ddp", "creates.json")
    if not posted and os.path.isfile(asked):
        try:
            with open(asked) as fh:
                posted = [asked] if json.load(fh) else []
        except (OSError, ValueError):
            posted = [asked]
    return posted


WITHDRAWN = "WITHDRAWN"         # in the verdict's place: a person took the sitting out (scripts/withdraw.py)


def ddp_committed(top, tree, name):
    """Evidence of a lab attempt in a folder present only in the last commit."""
    s = gone_runs.read(top, [tree])[tree]
    if s and s.get("admitted", True):
        return None
    if not s and gone_runs.git(top, "ls-tree", "--name-only", tree, "SESSION.json"):
        return None
    posted = []
    if not (s.get("ddp") or {}).get("sessions"):
        files = gone_runs.git(top, "ls-tree", "-z", "--name-only", f"{tree}:ddp").decode().split("\0")
        posted = [f for f in files if fnmatch.fnmatchcase(f, "operation-create-*.json")]
        if not posted and "creates.json" in files:
            # As in ddp_asked, a request with an unreadable reply may have started a session.
            creates = gone_runs.json_in(top, tree, "ddp/creates.json", missing=True)
            posted = ["creates.json"] if creates else []
    if s:
        if (s.get("ddp") or {}).get("sessions") or posted:
            return datetime.datetime.strptime(s.get("started") or "", "%Y-%m-%d %H:%M:%S").astimezone(), s
    elif posted:
        times = []
        for f in posted:
            d = gone_runs.json_in(top, tree, f"ddp/{f}")
            stamp = (d.get("metadata") or {}).get("createTime", "") if isinstance(d, dict) else ""
            if isinstance(stamp, str):
                stamp = re.sub(r"\.(\d+)Z$", lambda m: "." + m[1][:6].ljust(6, "0") + "+00:00", stamp)
                t = parse_ts(stamp)
                if t:
                    times.append(t)
        # Git cannot give the operation file's mtime. Without its own time keep the named day in the attempt window.
        t = max(times) if times else datetime.datetime.combine(datetime.date.fromisoformat(name[:10]), datetime.time.max).astimezone()
        return t, {"verdict": "CUT OFF", "reason": "it started Device Run sessions and wrote no SESSION.json"}
    return None


def ddp_tried(key, monday, root=None, rows=None):
    """The newest sitting of lab unit `key` started since `monday` (the window's start, ddp_window) that
    ran Device Run sessions and was not admitted -> (dir name, verdict, reason), or None. One that was
    withdrawn still counts as attempted. A summary row without a folder also holds off another attempt."""
    top = root or ROOT
    pattern = f"*-dashboard-v1-{key}-*"
    best = None

    def count(name, t, s):
        nonlocal best
        if t >= monday and (best is None or t > best[0]):
            gone = s.get("withdrawn")
            best = (t, name, *((WITHDRAWN, gone.get("why")) if gone else (s.get("verdict"), s.get("reason"))))

    for d in glob.glob(os.path.join(top, "results", "raw", pattern)):
        # a session is billed from its POST on, whatever became of the sitting: killed, it left no SESSION.json
        posted = ddp_asked(d)
        try:
            if os.path.isfile(os.path.join(d, "SESSION.json")):
                with open(os.path.join(d, "SESSION.json")) as fh:
                    s = json.load(fh)
                t = datetime.datetime.strptime(s.get("started") or "", "%Y-%m-%d %H:%M:%S").astimezone()
            elif posted:
                s = {"admitted": False, "verdict": "CUT OFF",
                     "reason": "it started Device Run sessions and wrote no SESSION.json"}
                t = datetime.datetime.fromtimestamp(max(map(os.path.getmtime, posted))).astimezone()
            else:
                continue
        except (OSError, ValueError, AttributeError):
            continue
        if not s.get("admitted", True) and ((s.get("ddp") or {}).get("sessions") or posted):
            count(os.path.basename(d), t, s)

    trees = gone_runs.folders(top)
    for name, tree in trees.items():
        if fnmatch.fnmatchcase(name, pattern) and not os.path.isdir(os.path.join(top, "results", "raw", name)):
            try:
                tried = ddp_committed(top, tree, name)
            except (TypeError, ValueError, AttributeError):
                continue
            if tried:
                count(name, *tried)

    if rows is None:
        rows = load_rows(os.path.join(top, "results", "summary", "device-runs.csv")) if root is not None else load_rows()
    for r in rows:
        camp, name = r["campaign"], os.path.basename(r["campaign"])
        if (r["platform"] == "android" and fnmatch.fnmatchcase(name, pattern)
                and not gone_runs.answered(trees.get(name)) and not gone_runs.is_here(top, camp)):
            t = parse_ts(r["timestamp"])
            if t:
                count(name, t, {"verdict": "RECORDS MISSING", "reason": "the summary has records but the folder is missing"})
    return best[1:] if best else None


def ddp_due(key, dev, now, sessions, switch_on, tried):
    """(due, why) of a lab unit's sitting at this firing (`sessions`: device_sessions of the unit, newest
    first; `tried`: ddp_tried over the same window). Not due: by hand only, the switch off, an admitted
    session in the last interval_days days (ddp_window), a sitting in them that ran Device Run sessions
    and was not admitted."""
    days, start = ddp_window(dev, now)
    last = sessions[0] if sessions else None
    if dev.get("auto") is False:
        return False, "auto: false, by hand only"
    if not switch_on:
        return False, f"off: ops/autopilot/switch.json ddp_weekly is not true ({switches.why_off(SWITCH, 'ddp_weekly')})"
    if last and last[0] >= start:
        return False, f"done: admitted {last[0]:%F %H:%M} {last[1]}, within {days:g} days"
    if tried:
        return False, (f"{tried[0]} ran Device Run sessions in the last {days:g} days and was not admitted ({tried[1]}: "
                       f"{one_line(tried[2], 120)}): a person looks before a new sitting is billed; "
                       f"by hand: dashboard_job.py {key}")
    return True, ("due: " + (f"last admitted {last[0]:%F %H:%M} {last[1]}" if last else "never measured")
                  + f", none in the last {days:g} days")


def ddp_sitting(schedule, key, dev, args, cells=None, suffix=None):
    """One sitting of a Developer Device Platform lab unit -> (exit code, reason, campaign dir, the dirs
    it wrote SESSION.json in; a dry run: the one it would). No hold, no reboot, no anchor phase: the
    switch (ddp_weekly), the doctor's DDP checks (ddp_doctor), the plan (its Device Run sessions within
    ddp_max_sessions: nothing is billed past the cap), then `bench matrix <cells> --ddp <id>` under
    gtimeout timeout_hours (it uploads what the bucket lacks, runs the sessions one after another, pulls,
    scrubs the logcats, writes the records, rebuilds the summary), then SESSION.json: admitted when the
    sitting wrote records (DDP_REASON; anchor null), the sessions, jobs and device minutes, and unknown_flags
    when its runs carry flags scripts/run_flags.py does not know (the reason names them too). The unit's env
    (schedule.json) goes to the plan and the run alike: s26-ddp's BENCH_DDP_ALL_RUNTIMES=1 makes run_ddp wire
    each row's engine-build=, the weekly GPU rows' side build v0.21.0-pregpu (2026-12-19), with the
    sessions still one after another (the --all-runtimes flag would create them all first)."""
    dry = args.dry_run
    ddp_id, cells = dev.get("ddp_id"), cells or dev.get("cells")
    if not ddp_id or not cells:
        raise ConfigError(f"schedule.json {key}: a ddp device needs ddp_id and cells")
    camp = (f"{datetime.date.today().isoformat()}-dashboard-v1-{key}-{ddp_id}"
            + (("-" + suffix.strip("-")) if suffix else ""))
    rel = campaign_rel(camp, "ddp")
    started = time.strftime("%F %T")
    log(f"=== slot {key} ({dev['display']}, DDP {ddp_id}) campaign {camp}" + (" [dry-run]" if dry else ""))
    on, cap = load_switch()
    if not on:
        raise ConfigError("ops/autopilot/switch.json ddp_weekly is not true: the lab-unit slot is off "
                          f"({switches.why_off(SWITCH, 'ddp_weekly')}; docs/dashboard-autopilot-v1.md §3)")
    if cap < 1 and not dry:     # before the doctor, whose sign-in check already talks to the cloud service
        raise ConfigError("ddp_max_sessions is 0: no Device Run session starts from this checkout "
                          f"({switches.why_off(SWITCH, 'ddp_max_sessions')}; docs/dashboard-autopilot-v1.md §3)")
    if os.path.exists(os.path.join(ROOT, rel, "SESSION.json")) or glob.glob(
            os.path.join(ROOT, rel, "app-path-android", "*.json")):
        raise ConfigError(f"{rel} holds a sitting already: a second one today takes --suffix")
    if ddp_asked(os.path.join(ROOT, rel)):
        raise ConfigError(f"{rel} asked for a Device Run session already (its ddp/), which may be billed: look at "
                          "it first; a second sitting today takes --suffix")
    try:        # first of all, and in the ledger with its whole sentence; bench matrix --ddp reads the two again (android/ddp/billing.py)
        pays = "billed to " + billing.without_names(billing.pair()[2])
    except billing.NotNamed as e:
        if not dry:
            raise ConfigError(billing.nameless(str(e))) from None
        pays = f"no Cloud project named yet: {billing.nameless(str(e))}"
    log(f"ddp: {pays}")
    rc, out = ddp_doctor()
    if rc != 0:
        fails = [ln.strip() for ln in out.splitlines() if ln.strip().startswith("FAIL")]
        raise NotReady("doctor (check_ddp) FAILED: " + one_line(" | ".join(fails) or out))
    log("doctor (check_ddp): ready")
    for ln in out.splitlines():
        if ln.strip():
            log("  " + ln.strip())
    env = dict(dev.get("env", {}))
    plan = ddp_plan(cells, ddp_id, camp, env)
    if dry:
        import before_paid_job
        before_paid_job.dry_run()
    log(f"ddp plan: {plan['jobs']} jobs in {plan['sessions']} Device Run sessions on {ddp_id} (engine "
        f"{plan['engine']}), {plan['skipped']} rows skipped; {plan['upload_objects']} upload candidates, "
        f"{plan['upload_bytes'] / 1e9:.2f} GB (the run uploads what the bucket lacks); run_ddp's estimate "
        f"{plan['device_minutes']} device-min; cap {cap} sessions (ops/autopilot/switch.json ddp_max_sessions)")
    for s in plan["skips"]:
        log(f"  ddp skip: {s}")
    if plan["uncached"]:
        log(f"  not in the local HF cache (the run downloads them): {', '.join(plan['uncached'])}")
    if not plan["jobs"]:
        raise ConfigError(f"no row of {cells} runs on DDP")
    if plan["sessions"] > cap:
        raise ConfigError(f"the plan needs {plan['sessions']} Device Run sessions, ops/autopilot/switch.json "
                          f"ddp_max_sessions is {cap}: nothing started"
                          + ("" if cap else f" ({switches.why_off(SWITCH, 'ddp_max_sessions')}; "
                                            "docs/dashboard-autopilot-v1.md §3)"))
    if dry:
        log("plan:")
    rc = run_matrix(cells, "ddp", camp, env, float(dev.get("timeout_hours", 6)) * 3600, dry, ddp=ddp_id)
    if dry:
        log(f"  SESSION.json would read admitted true once the sitting writes records ({DDP_REASON}), anchor "
            "null, ddp {id, sessions, jobs, device_minutes}")
        return EXIT_OK, "ok", rel, [rel]
    if not os.path.isdir(os.path.join(ROOT, rel)):
        why = f"bench matrix --ddp exit {rc} before its campaign dir: no Device Run session ({log_tail()})"
        return (EXIT_TIMEOUT if rc == 124 else EXIT_DEVICE), why, rel, []
    facts = ddp_facts(rel)
    want = set(plan["cells"])
    rows = [r for r in load_rows() if r["campaign"] == rel]
    have = {(r["runtime"], r["model_id"], r["task"]) for r in rows if r["device"] == dev["identifier"]} & want
    unknown = unknown_flags(rows)
    named = "".join(f"; {text}" for text in unknown)     # for the ledger, as attempt() names them
    admitted = bool(have)
    reason = DDP_REASON if admitted else f"no record (bench matrix --ddp exit {rc}: {log_tail()})"
    write_session(rel, {"campaign": rel, "phase": "payload", "cells": list_name(cells, rel), "device_key": key,
                        "device_display": dev["display"], "device_identifier": dev["identifier"],
                        "platform": "ddp", "attempt": 1, "started": started, "ended": time.strftime("%F %T"),
                        "admitted": admitted, "verdict": "TIMEOUT" if rc == 124 else "COMPLETED",
                        "reason": reason, "anchor": None, "runner_exit": rc,
                        "cells_expected": len(want), "cells_with_records": len(have),
                        "ddp": {"id": ddp_id, "sessions": facts["sessions"], "jobs": facts["jobs"],
                                "device_minutes": facts["device_minutes"], "results": facts["results"],
                                "plan": {"sessions": plan["sessions"], "jobs": plan["jobs"],
                                         "device_minutes_estimate": plan["device_minutes"]}},
                        **({"unknown_flags": unknown} if unknown else {}),
                        **campaign_notes(rel)})
    log(f"ddp: {len(facts['sessions'])} Device Run sessions ({', '.join(facts['sessions']) or 'none'}), "
        f"{facts['jobs']} jobs {facts['results']}, {facts['device_minutes']} device-min; {len(have)} of "
        f"{len(want)} cells with records")
    log(f"render_dashboard exit {sh([PY, os.path.join(ROOT, 'scripts', 'render_dashboard.py')], timeout=300)[0]}")
    if rc == 124:
        return EXIT_TIMEOUT, "timeout" + named, rel, [rel]
    if not admitted:
        return EXIT_DEVICE, reason + named, rel, [rel]
    return EXIT_OK, ("ok" if rc == 0 else f"ok; bench matrix --ddp exit {rc}") + named, rel, [rel]


def ddp_slot(schedule, key, dev, args, cells=None, suffix=None):
    """A lab unit's sitting with its close: the ledger line, the done line, then the post over its dir
    when it exits 0 (no hold to release first) -> its exit code."""
    t0, started = time.time(), time.strftime("%F %T")
    PINS_TAKEN[0] = None if args.dry_run else pins_taken()
    code, reason, camp, sitting = EXIT_CONFIG, "", "", []
    try:
        code, reason, camp, sitting = ddp_sitting(schedule, key, dev, args, cells, suffix)
    except NotReady as e:
        code, reason = EXIT_DEVICE, str(e)
        log(f"DEVICE: {e}")
    except ConfigError as e:
        code, reason = EXIT_CONFIG, str(e)
        log(f"CONFIG: {e}")
    if not args.dry_run:
        owe_post(key, args, code, sitting)      # before the ledger says that it is done
        ledger({"started": started, "ended": time.strftime("%F %T"), "device": key, "campaign": camp or "",
                "verdict": VERDICT_NAME.get(code, str(code)), "exit": code,
                # room for unknown run flags: each names a record by its path
                "reason": one_line(reason, 4000),
                "minutes": round((time.time() - t0) / 60, 1), "attempt": 1})
    log(f"=== done: {VERDICT_NAME.get(code, code)} ({reason}) exit {code}")
    leave_post(key, dev, args, code, sitting)
    return code


def ddp_after(schedule, args, now=None, rows=None, admitted=None, tried=None):
    """auto, after the attached device's sitting (or at a firing with none): each lab unit (platform
    ddp) whose weekly sitting is due (ddp_due) runs one, one after another; never the firing's device.
    `ddp: …` lines in the auto log say what was decided; a sitting logs to <date>-<key>.log. `tried`:
    key -> ddp_tried (default: read from results/raw). -> {key: exit code} of the sittings run."""
    units = {k: d for k, d in schedule.get("devices", {}).items() if d.get("platform") == "ddp"}
    if not units:
        return {}
    open_log("auto")
    try:
        on, _ = load_switch()
    except ConfigError as e:
        log(f"ddp: {e}; no lab-unit sitting")
        return {}
    now = now or datetime.datetime.now().astimezone()
    rows = load_rows() if rows is None else rows
    admitted = load_admission() if admitted is None else admitted
    sessions = device_sessions({"devices": units}, rows, admitted, regression_watch.retake_sitting_dirs(ROOT))
    out = {}
    for key, dev in units.items():
        t = tried.get(key) if tried is not None else ddp_tried(key, ddp_window(dev, now)[1], rows=rows)
        due, why = ddp_due(key, dev, now, sessions.get(key) or [], on, t)
        log(f"ddp: {key} ({dev['display']}): {why}")
        if not due:
            continue
        if not args.dry_run:
            other = device_lock(key)
            if other:
                log(f"ddp: {key}: a sitting is running on it (pid {other}); none started")
                continue
        log(f"ddp: {key}: its sitting starts now (log {datetime.date.today().isoformat()}-{key}.log)")
        open_log(key)
        try:
            out[key] = ddp_slot(schedule, key, dev, args)
        finally:
            _unlock(f".job.lock.{key}")
            open_log("auto")
        log(f"ddp: {key}: {VERDICT_NAME.get(out[key], out[key])}, exit {out[key]}")
    return out


# ---------------------------------------------------------------- auto: which device now

def parse_ts(text):
    """Accumulation-layer timestamp (UTC, 'Z') -> aware local datetime, or None."""
    if not text:
        return None
    try:
        if text.endswith("Z"):
            dt = datetime.datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ")
            dt = dt.replace(tzinfo=datetime.timezone.utc)
        else:
            dt = datetime.datetime.fromisoformat(text)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=datetime.timezone.utc)
    except ValueError:
        return None
    return dt.astimezone()


def week_start(now):
    """Monday 00:00 local of the week `now` falls in."""
    monday = now - datetime.timedelta(days=now.weekday())
    return monday.replace(hour=0, minute=0, second=0, microsecond=0)


def cut_sitting(rel_path, key, dev):
    """Whether a campaign dir is of a sitting of this job that ended before its SESSION.json (a crash, a restart, a kill), and
    not a run by hand, which writes none either: a sitting's anchor folder lies beside its own, and a lab unit's sitting
    has the name the job gives it."""
    folder, name = os.path.join(ROOT, rel_path), os.path.basename(rel_path)
    here = os.path.isdir(folder)
    if not (here or gone_runs.tree_of(ROOT, rel_path)) or read_session_json(rel_path):
        return False
    if dev.get("platform") == "ddp":
        return bool(re.match(rf"\d{{4}}-\d\d-\d\d{re.escape(DASHBOARD_CAMPAIGN)}{re.escape(key)}-{re.escape(str(dev.get('ddp_id')))}-", name))
    words = name.split("-")
    anchors = ["-".join(words[:n] + ["anchor", words[-1]]) for n in range(6, len(words))]
    return any(os.path.isdir(os.path.join(os.path.dirname(folder), anchor))
               or gone_runs.tree_of(ROOT, anchor) for anchor in anchors)


def cuts_untold(key, dev, monday):
    """The words for a sitting's ledger line about the sittings of this device that were cut since `monday`: each date once,
    in the first line written after it."""
    told = [ln for ln in read_lines(os.path.join(LOG_DIR, "ledger.tsv")) if f"\t{key}\t" in ln]
    days = sorted({name[:10] for name in (os.path.basename(d) for d in glob.glob(
        os.path.join(ROOT, "results", "raw", f"*{DASHBOARD_CAMPAIGN}{key}-*")))
        if name[:10] >= f"{monday:%F}" and not re.search(ANCHOR_CAMPAIGN_RE, name)
        and cut_sitting(f"results/raw/{name}", key, dev)})
    said = [f"the sitting of {day} was cut: its lists run again" for day in days]
    return "".join(f"; {s}" for s in said if not any(s in ln for ln in told))


CUT_TRIES = 2


def list_tags(schedule, dev):
    """{cells file: its tag in the names of its campaigns ("" for the whole set)} of a phone's weekly lists."""
    parts = device_parts(dev)
    if parts:
        return {p["cells"]: p["tag"] for p in parts}
    extras = {e["cells"]: e for e in dev.get("extra_cells") or []}
    whole = {schedule["cells"]: ""} if schedule.get("cells") else {}
    return {**whole, **{f: run_tag(f, extras) for f in [*(h["cells"] for h in dev.get("split") or []), *extras]}}


def cut_tries(schedule, key, dev, now):
    """{cells file: [the days it was tried and cut on, oldest first]} of a phone's lists in the last three months: the phone's
    hold was lost (SESSION.json: LOST), or the job ended before its SESSION.json (cut_sitting). A sitting by day (by_day,
    §19) that gave the phone back says nothing of its list."""
    out, tail = {}, PLATFORM_TOKEN.get(dev.get("platform"))
    if not key or dev.get("platform") not in FIRING_PLATFORMS:
        return out
    tags = list_tags(schedule, dev)
    for folder in sorted(glob.glob(os.path.join(ROOT, "results", "raw", f"*{DASHBOARD_CAMPAIGN}{key}-*"))):
        name = os.path.basename(folder)
        m = re.fullmatch(rf"(\d{{4}}-\d\d-\d\d){re.escape(DASHBOARD_CAMPAIGN + key)}(?:-r\d+)?-?(.*?)(?:-r\d+)?-{tail}", name)
        f = next((f for f, tag in tags.items() if m and tag == m[2]), None)
        if f is None or not 0 <= (now.date() - datetime.date.fromisoformat(m[1])).days < 92:
            continue
        rel = f"results/raw/{name}"
        s = read_session_json(rel)
        if s.get("verdict") == "LOST" and not s.get("by_day") or cut_sitting(rel, key, dev):
            out.setdefault(f, []).append(datetime.date.fromisoformat(m[1]))
    return out


def cut_lists(schedule, dev, last, now, tries=None):
    """The lists of a phone that go behind all others at `now` -> {cells file: the days of cut_tries since its last counted
    session (`last`: cells file -> its time)}: CUT_TRIES or more, the newest in this week (week_start). Such a list stays the
    longest without a session, so it would be the first of every night, and the others would not come. A new week begins with
    the list at its own place, for one try: in a week that is never finished it would not come from behind the others."""
    tries = cut_tries(schedule, device_key_of(dev), dev, now) if tries is None else tries
    since = {f: [d for d in days if not last.get(f) or d > last[f].astimezone().date()] for f, days in tries.items()}
    behind = {f: days for f, days in since.items() if len(days) >= CUT_TRIES and days[-1] >= week_start(now).date()}
    return dict(sorted(behind.items(), key=lambda fd: fd[1][-1]))


def behind_untold(schedule, key, dev, now):
    """The words for a sitting's ledger line about the lists that go behind the others (cut_lists), once until a session of
    the list counts."""
    tries = cut_tries(schedule, key, dev, now)
    if not any(len(days) >= CUT_TRIES for days in tries.values()):
        return ""
    sessions = device_sessions({"devices": {key: dev}}, load_rows(), load_admission(), regression_watch.retake_sitting_dirs(ROOT))[key]
    last = last_counted(schedule, dev, sessions, load_session_cells())
    lines, tags = [ln for ln in read_lines(os.path.join(LOG_DIR, "ledger.tsv")) if f"\t{key}\t" in ln], list_tags(schedule, dev)
    out = ""
    for f, days in cut_lists(schedule, dev, last, now, tries).items():
        word = f"list {tags[f] or 'set'} was cut on "
        if not any(word in ln and (not last.get(f) or ln[:10] >= f"{last[f].astimezone():%F}") for ln in lines):
            out += (f"; {word}{days[0]} and again on {days[1]}: it goes behind the others, with one try a week, until a sitting of "
                    "it counts")
    return out


def last_counted(schedule, dev, sessions, session_cells):
    """{cells file: the time of its last counted session} of a phone's weekly lists: a part's by part_sessions; a storage half's
    is the whole set's or a hand run's too."""
    if device_parts(dev):
        covered = part_sessions(device_parts(dev), sessions, session_cells, schedule.get("cells"))
        return {p["cells"]: covered[p["tag"]][0][0] for p in device_parts(dev) if covered[p["tag"]]}
    last = {}
    for t, camp in sessions:
        f = session_cells.get(camp)
        last[f] = max(t, last.get(f, t))
    for half in [h["cells"] for h in dev.get("split", [])]:
        times = [last[x] for x in {half, schedule.get("cells"), None} if x in last]
        if times:
            last[half] = max(times)
    return last


def with_zone(text):
    """A time that SESSION.json gives by this computer's clock, "2026-01-05 12:00:00", with its zone for parse_ts; "" where it has none."""
    try:
        return datetime.datetime.strptime(str(text), "%Y-%m-%d %H:%M:%S").astimezone().isoformat()
    except ValueError:
        return ""


def device_sessions(schedule, rows, admitted, skip=(), lost=None):
    """key -> [(ended, campaign)] of the device's admitted dashboard sessions,
    newest first. A session is a `-dashboard-v1-` campaign that is not the
    anchor probe, matched on the device's identifier and platform, whose
    SESSION.json does not say admitted:false (absent = admitted, as in
    render_dashboard) or says that its list is only for the spread by chance: that
    list has run; its time is its last record's, and for one that another checkout
    posted, of which `rows` have none, the end that its SESSION.json says. Hand-run first passes
    count the same way as the job's own sittings; the autopilot's retake
    sittings and a machine's second release mornings (`skip`, regression_watch.retake_sitting_dirs) do not, and neither
    does a sitting that ended before its SESSION.json (cut_sitting). A run with
    no folder here or in the last commit covers no desk list. For a lab unit its
    summary row still counts to prevent a duplicate attempt. `lost` gets
    the desk runs left out, key -> [(ended, campaign)]."""
    out = {}
    in_no_table = functools.lru_cache(None)(lambda camp: bool(read_session_json(camp).get("spread_only")))
    known = {r["campaign"] for r in rows}
    elsewhere = [{"campaign": camp, "platform": CSV_PLATFORM.get(PLATFORM_TOKEN.get(d.get("platform"))), "device": d.get("device_identifier"),
                  "timestamp": with_zone(d.get("ended"))} for camp in admitted if camp not in known and not gone_runs.is_here(ROOT, camp)
                 for d in [gone_runs.session(ROOT, camp)]]
    for key, dev in schedule.get("devices", {}).items():
        plat = CSV_PLATFORM[PLATFORM_TOKEN[dev["platform"]]]
        ended = {}
        for r in [*rows, *elsewhere]:
            camp = r["campaign"]
            if (DASHBOARD_CAMPAIGN not in camp or re.search(ANCHOR_CAMPAIGN_RE, camp) or camp in skip
                    or plat == "ios" and "-beside-" in camp
                    or r["platform"] != plat or r["device"] != dev["identifier"]
                    or not admitted.get(camp, True) and not in_no_table(camp) or gap_fill.is_campaign(camp) or repeat_moved.is_campaign(camp)
                    or plat == "mac" and re.search(r"-release(-r\d+)?-mac$", camp)):
                continue    # (neither is a session of the week, whatever it left: without its SESSION.json it would be all of it)
            t = parse_ts(r["timestamp"])
            if t and (camp not in ended or t > ended[camp]):
                ended[camp] = t
        gone = gone_runs.nowhere(ROOT, [c for c in ended if c not in admitted]) if dev["platform"] != "ddp" else set()
        if lost is not None:
            lost[key] = sorted(((ended[c], c) for c in gone), reverse=True)
        out[key] = sorted(((t, c) for c, t in ended.items() if c not in gone and not cut_sitting(c, key, dev)), reverse=True)
    return out


def list_name(cells_file, rel_path, week=True):
    """The name that SESSION.json gives a sitting's list (list_copy.lay). The week is counted by the schedule's own spelling, which
    may be a folder of this computer: that stays here (own_lists), out of the record."""
    name = list_copy.lay(cells_file, rel_path, ROOT)
    if week and name != cells_file:
        os.makedirs(LOG_DIR, exist_ok=True)
        with open(os.path.join(LOG_DIR, OWN_LISTS), "a", encoding="utf-8") as fh:
            fh.write(f"{rel_path}\t{cells_file}\n")
    return name


def own_lists():
    """campaign (results/raw/<name>) -> the list it ran, as the schedule spells it, where its record has another name (list_name)."""
    return dict(line.split("\t", 1) for line in read_lines(os.path.join(LOG_DIR, OWN_LISTS)) if "\t" in line)


def session_docs():
    """campaign (results/raw/<name>) -> its SESSION.json as it lies here, or as the last commit has it when it is not here."""
    out = {camp: d for camp, d in gone_runs.of_commit(ROOT).items() if d}
    for camp, f in gone_runs.sessions(ROOT).items():
        try:
            with open(f) as fh:
                d = json.load(fh)
        except (OSError, ValueError):
            continue
        if isinstance(d, dict):
            out[camp] = d
    return out


def load_admission(here=None):
    """render_dashboard.load_admission (`here`: its answer, read by the caller), and for the runs that are not here what the last commit says."""
    return {**{camp: bool(d.get("admitted", True)) for camp, d in gone_runs.of_commit(ROOT).items() if d},
            **(render_dashboard.load_admission() if here is None else here)}


def load_session_cells():
    """campaign (results/raw/<name>) -> the cells file its SESSION.json names (the job's sittings; a
    hand run has no SESSION.json), as the schedule spells it."""
    own = own_lists()
    return {camp: own.get(camp, d["cells"]) for camp, d in session_docs().items() if d.get("cells")}


def load_session_gate():
    """campaign (results/raw/<name>) -> {"deferred": [rows], "missing": [rows], "carries": [rows]}: the rows of that session
    that are due until one has them and those that are due once more (scripts/not_run.py: due). The first are also those the
    post step kept back from its commit to be measured again (held_rows.again_rows; a row is named there alone);
    the rows a rerun run took (carries), and "releases": the newer releases it has records of (measured_releases), or that
    had their try in it and were left out for what they did or for the time they need (not for the time others took)."""
    out = {}
    for camp, d in session_docs().items():
        if d.get("gap") or d.get("spread_only") or not (not_run.of(d) or d.get("carries") or d.get("releases") or d.get("skipped")):
            continue    # what a gap run left is the next gap run's, never a rerun run of the week; in one, a row of a list for the spread would be in the tables
        left_out = [said for ln in beside_guard.lines_of(d, "skipped") if (said := beside_guard.read_line(ln))]
        # A run that ran out of time can have records of the release without having had its turn.
        partial = {said["beside"] for said in left_out if said["cause"] in (beside_guard.NO_WEEK, beside_guard.NO_TURN)}
        releases = sorted({*(r for r in d.get("releases") or [] if isinstance(r, str)),
                           *(said["beside"] for said in left_out if said["cause"] not in beside_guard.NO_TRY)} - partial)
        missed = {tag: sorted({s["build"] for s in left_out if s["beside"] == tag and s["cause"] in beside_guard.NO_TRY})
                  for tag in partial if tag in (d.get("releases") or [])}
        out[camp] = {
            **({"partial_builds": missed} if missed else {}),
            "deferred": not_run.due(d),
            "carries": [r for r in d.get("carries") or [] if isinstance(r, str)],
            "missing": not_run.due(d, not_run.ONCE),
            **({"releases": releases} if releases else {}),
            **({"extra_catalog": d["extra_catalog"]} if d.get("extra_catalog") else {})}
    for camp, x in held_rows.again_rows(ROOT).items():
        have = out.setdefault(camp, {"deferred": [], "carries": [], "missing": []})
        have["deferred"] += [r for r in x["rows"] if r not in have["deferred"]]
        have["missing"] = [r for r in have["missing"] if r not in x["rows"]]
        if x["catalog"]:
            have.setdefault("extra_catalog", x["catalog"])
    return out


def cells_key(path):
    return dashboard_plan.cells_key(path, ROOT)

def is_rung_file(path, current):
    # The directory also identifies historical rung names removed from the schedule.
    return path in current or bool(path and path.startswith("matrices/rungs/"))


def read_rung_rows(path):
    """Canonical runnable Mac payload rows, or None when the file cannot be read."""
    try:
        return set(measured_mac_rows(os.path.join(ROOT, path)))
    except (OSError, ValueError):
        return None


def program_came(session):
    """Whether a Mac's set of runs left rows out because its program did not know their option, and the one that is here now does."""
    skipped = not_run.of(session, not_run.TOO_OLD)
    if session.get("platform") != "mac" or not skipped:
        return False
    try:
        program = mac_program.find(ROOT)
    except ValueError:
        return False
    markers = {not_run.TOO_OLD: JAPANESE_TASK, "program-without-mlx-drafter": "--mlx-drafter-model"}
    needed = {markers.get(d.get("said", "").partition(" ")[0], "--native-prompt") for d in skipped}
    return program is not None and all(mac_program.knows(program, marker) for marker in needed)


def rung_session_rows(session):
    """The saved rows of an admitted, complete rung session, and those that its program was too old for. When a newer one is here the rung
    alone is measured once more, by its own rule (scripts/weekly_mac/once_more.py), and its part is not open for that."""
    if session.get("verdict") in ("TIMEOUT", "DEVICE") or session.get("runner_exit") not in (None, 0):
        return set()
    expected, have = session.get("cells_expected"), session.get("cells_with_records")
    old = not_run.of(session, not_run.TOO_OLD)
    if isinstance(expected, int) and isinstance(have, int) and have + len(old) < expected:
        return set()
    rows = session.get("rung_rows")
    if not isinstance(rows, list) or not all(isinstance(r, str) for r in rows):
        return set()
    return set(rows) | {canonical_cell_line(*parse_line(d["row"])) for d in old}


def part_sessions(parts, sessions, session_cells, whole=None):
    """part tag -> [(ended, campaign)], newest first, of a device's admitted weekly sessions
    (device_sessions) that cover the part: a session whose SESSION.json names a part's cells file
    covers that part; the whole set (schedule.json "cells", `whole`)
    covers every part, as it covers a device without parts, but a part of another table ("own_set")
    only by a session of its own cells file: the weekly set's rows are not its rows. A hand run (no
    SESSION.json) covers no part, because nothing says what it ran. A rung session
    covers a current rung if it measured all its payload rows, even under a different name.
    Every rung must have coverage, at the oldest of their newest covering sessions.
    A set of runs of a whole part that left rows out for its old program does not cover it once a newer program is here (program_came).
    Other explicit cells files cover no part when `whole` is given.
    """
    by_file = {cells_key(p["cells"]): p["tag"] for p in parts}
    rung_files = {cells_key(f) for p in parts for f in p.get("rungs", [])}
    rung_rows = {f: read_rung_rows(f) for f in rung_files}
    rung_seen = {}
    whole = cells_key(whole) if whole else None
    out = {p["tag"]: [] for p in parts}
    for t, camp in sessions:
        f = session_cells.get(camp)
        if is_rerun_file(f):
            continue   # a rerun run carries deferred rows (week_rerun), no part
        f = cells_key(f) if f else f
        session = read_session_json(camp) if f and rung_files else {}
        if is_rung_file(f, rung_files) or "rung_rows" in session:
            if "rung_rows" not in session:
                # Filename coverage is only for sessions written before this change.
                # Part k's rung files are new, so no old session can match them by name.
                if f in rung_files:
                    rung_seen.setdefault(f, (t, camp))
            elif rung_files - rung_seen.keys():
                measured = rung_session_rows(session)
                for rung, rows in rung_rows.items():
                    if rung not in rung_seen and rows and rows <= measured:
                        rung_seen[rung] = (t, camp)
            continue
        tag = by_file.get(f)
        if not f or whole and tag is None and f != whole:
            continue   # a hand run, or another file's session: not the weekly set
        if program_came(session):
            continue
        for p in parts:
            if tag == p["tag"] or (tag is None and not p.get("own_set")):
                out[p["tag"]].append((t, camp))
    for p in parts:
        rungs = {cells_key(f) for f in p.get("rungs", [])}
        if rungs and rungs <= rung_seen.keys():
            out[p["tag"]].append(min(rung_seen[f] for f in rungs))
            out[p["tag"]].sort(reverse=True)
    return out


def week_order(schedule, dev, files, last, weekly=()):
    """`files` (cells files of a phone's week, in the schedule's order) in the order its sittings make them (§16), the one
    rule for the storage halves, the extra files (plan_left) and the parts (sitting_part): those in `weekly` (every_week)
    first, in their order; then the longest without a session first, one never measured before all others (`last`: file ->
    the time of its last session): what a week leaves out, for want of room or for a lost night, is the first of them in
    the next. One without room or side build, or too long for a night, keeps its turn: the firing passes it over
    (part_state, iphone_start)."""
    return sorted(files, key=lambda f: (0, 0.0) if f in weekly else (1, last[f].timestamp() if last.get(f) else 0.0))


RELEASE_NIGHTS = 3      # of the seven nights of a phone's week, at most half
FIRST_NIGHTS = 2        # of a newer release on a phone: they stay its own
LONG_WAIT = datetime.timedelta(days=14)


def begun_on(t):
    """The day on which the night that the moment `t` (aware) lies in began."""
    return (t.astimezone() - datetime.timedelta(hours=12)).date()


def owes_release(schedule, key, dev, cells, made, at, due=()):
    """The newer versions that a list (`cells`) of phone `key` owes numbers at `at` (aware): those it has lines of
    (hold_eta.releases_beside) and no counted session of it has records of (`made`: those that one has). After its first
    session a list stands in the week's order again, though its lines still stand beside the pinned ones. `due`: the newer
    versions whose change in a row of the list needs another night (repeat_moved.owed); it owes these again. A list of one version
    (one_version) owes none: it would go before all others for ever."""
    lines = set() if one_version(cells) else hold_eta.releases_beside(os.path.join(ROOT, cells), key)
    return (lines - set(made)) | set(due)


ReleaseTurn = collections.namedtuple("ReleaseTurn", "first due moved waits", defaults=((), (), None, ()))


def release_first(schedule, dev, files, sessions, session_cells, session_gate, monday, now, can=lambda f: True):
    """Whose night the one at `now` is, as far as newer releases have a say in it -> ReleaseTurn. `first`: the lists of `files` (a
    phone's week, in the schedule's order) that go before all others: those that owe a newer release, or a pin that moved, numbers
    (owes_release). `due`: the
    releases whose own first night it is. `moved`: (list, days without a session) when such a night goes to a list that waited, else
    None. `waits`: the lists that count as waiting. A release never holds a list back for longer than LONG_WAIT:

    - Once a list had no counted session for so long, nor since the release came (hold_eta.release_days), none goes first: the week's
      order holds, as it does without a release (week_order: the lists of every week, then the one that waited longest). A release that
      follows another does not begin that wait anew: it counts from the first night after the list's last session in which a list gave
      any release its first numbers. Only a list that could run in this night counts (`can`).
    - The release's first FIRST_NIGHTS nights on the phone stay its own even then. A night whose lists had no room for its lines, or
      that left them out for another cause of beside_guard.NO_TRY, is given back once; such a list then goes behind the others that owe.
    - A release that follows another within LONG_WAIT takes turns with the lists that wait: one of them has this night (a list of
      every week before the others, then the longest without a session), the release has the next one that runs, whatever waits then
      and whatever ran in this one. Where the lists of every week need all nights that are left of the week, both wait for its end.
    - Until then one that does not come every week goes first only while the week has more nights left than its weekly lists still to
      run need, in the release's first nights too: as many as they had their last sessions in, one more for each that never had one.
    - None goes first once RELEASE_NIGHTS earlier nights of the week went to such lists while a list waits longer than
      LONG_WAIT, whenever the release came.

    Nights are counted from the sessions, so one that was lost is none, and the answer is the same at each firing of a night.
    `sessions`, `session_cells`, `session_gate`: plan_left's. A session of the whole set is one of each half. None goes first while
    schedule.json `for_now` names the phone's order (schedule_at): it was written with these lists in it."""
    if dev.get("named_order"):
        return ReleaseTurn()
    key, whole, tonight = device_key_of(dev), {schedule.get("cells"), None}, begun_on(now)
    halves = {h["cells"] for h in dev.get("split") or []}
    days = {}       # newer release -> the day its lines came into the phone's lists
    for f in files:
        for rel, day in hold_eta.release_days(os.path.join(ROOT, f)).items():
            days[rel] = min(day, days.get(rel, day))
    made, last, nights = collections.defaultdict(set), {}, set()
    ran = collections.defaultdict(dict)     # release -> {a night in which a list that owed it ran: whether the release had a try}
    firsts = collections.defaultdict(set)   # release -> the nights in which a list gave it its first numbers
    before = {}     # list -> the last night before this one that it ran in
    begun = {}      # earlier night -> whether its first run was one for a release
    served = set()  # the nights in which a list ran that no release was owed by and that had waited LONG_WAIT

    def again(t, f):    # what moved and is not settled (repeat_moved, §20), as the nights before that one left it
        return repeat_moved.owed(sys.modules[__name__], schedule, key, dev, begun_on(t), sessions).get(f, ())
    for t, camp in sorted(sessions, key=lambda s: s[0]):
        f, got, night = session_cells.get(camp), set(((session_gate or {}).get(camp) or {}).get("releases") or ()), begun_on(t)
        theirs, for_release = [x for x in files if x == f or (f in whole and x in halves)], False
        for x in theirs:
            owed = owes_release(schedule, key, dev, x, made[x], t, again(t, x)) if night < tonight else ()
            if owed and t >= monday:
                nights.add(night)
            for rel in owed:
                ran[rel][night] = ran[rel].get(night, False) or rel in got
            for rel in got - made[x]:
                firsts[rel].add(night)
            if night < tonight:
                its = bool(got - made[x]) or any(rel in days and night >= days[rel] for rel in owed)
                for_release |= its
                if not its and x in before and night - before[x] >= LONG_WAIT:
                    served.add(night)
                before[x] = night
            made[x].update(got)
            last[x] = t
        if theirs and night < tonight:
            begun.setdefault(night, for_release)    # a session of the whole set is one for a release when one of its halves is
    for rel, its in repeat_moved.first_nights(sys.modules[__name__], dev, tonight, days).items():     # those of its pairs alone are its own too
        its = {night: True for night in its if night >= days[rel]}
        ran[rel].update(its)
        begun.update(its)
    owes = {f: owes_release(schedule, key, dev, f, made[f], now, again(now, f)) for f in files}
    owing = [f for f in files if owes[f]]
    if not owing:
        return ReleaseTurn()
    came = min((days[rel] for f in owing for rel in owes[f] if rel in days), default=None)

    def begins(rel):
        """Whether the first nights of `rel` on the phone are still to come."""
        had = [tried for night, tried in ran[rel].items() if rel in days and night >= days[rel]]
        return rel in days and sum(had) < FIRST_NIGHTS and len(had) <= FIRST_NIGHTS

    def waited(f):
        """Whether `f` has waited behind releases for LONG_WAIT."""
        had = before.get(f, came)
        return tonight - max(had, min([came, *(night for of in firsts.values() for night in of if night > had)])) >= LONG_WAIT

    def follows(rel):
        """Whether another release had its first numbers of a list within LONG_WAIT."""
        return any(night < tonight and tonight - night <= LONG_WAIT for r, of in firsts.items() if r != rel for night in of)

    def was_moved():
        """Whether the night of a release that is due was given away already: after the last one that began with a run for a release
        there was one that ran without, since these releases came or with a list that had waited."""
        since = [night for night in begun if not begun[night] and tonight - night <= LONG_WAIT
                 and night > max((n for n in begun if begun[n]), default=datetime.date.min)]
        return any(night in served or night >= min(days[rel] for rel in due) for night in since)
    due = sorted({rel for f in owing for rel in owes[f] if begins(rel)})
    own = [f for f in owing if owes[f] & set(due)]
    own.sort(key=lambda f: f in last and begun_on(last[f]) >= came)
    weekly = {schedule.get("cells"), *halves, *(e["cells"] for e in dev.get("extra_cells") or [] if e.get("every_week"))}
    needs = {begun_on(last[f]) if f in last else f for f in files if f in weekly and not (f in last and last[f] >= monday)}
    short = len(needs) > (monday + datetime.timedelta(days=7) - now).days       # so many whole nights come after this one
    waits = sorted((f for f in files if came and waited(f) and can(f)), key=lambda f: (f not in weekly, before.get(f, datetime.date.min)))
    if waits:
        at_once, held = [rel for rel in due if not follows(rel)], [f for f in waits if not owes[f]]
        if due and not at_once and held and not was_moved() and (held[0] in weekly or not short):
            return ReleaseTurn(held[:1], (), (held[0], (tonight - before.get(held[0], came)).days), waits)
        if short and not at_once:       # the lists of every week need this night
            return ReleaseTurn([f for f in own if f in weekly], waits=waits)
        due = at_once or due
        return ReleaseTurn([f for f in own if owes[f] & set(due)], due, None, waits)
    if short:
        owing, own, due = [f for f in owing if f in weekly], [f for f in own if f in weekly], []
    long = [f for f in files if not owes[f] and (f not in last or now - last[f] > LONG_WAIT) and can(f)]
    return ReleaseTurn([*dict.fromkeys([*own, *([] if long and len(nights) >= RELEASE_NIGHTS else owing)])], due)


def parts_in_order(schedule, key, dev, parts, covered, now=None):
    """These parts of a device as its sittings take them (`covered`: part_sessions): a phone's in week_order, the monthly
    ones after them, those that go behind all others at `now` (cut_lists) last; the Mac's in the schedule's order (its timing
    queue takes them). On an iPhone the shortest serves another version of an engine (shortest_part)."""
    if dev.get("platform") not in FIRING_PLATFORMS:
        return list(parts)
    now = now or datetime.datetime.now().astimezone()
    last = {p["cells"]: covered[p["tag"]][0][0] for p in parts if covered[p["tag"]]}
    order = week_order(schedule, dev, [p["cells"] for p in parts], last)
    behind = list(cut_lists(schedule, dev, last, now))
    parts = sorted(parts, key=lambda p: (behind.index(p["cells"]) + 1 if p["cells"] in behind else 0, bool(p.get("every")),
                                         order.index(p["cells"])))
    return shortest_part(schedule, key, dev, parts, last, now) if dev.get("beside") else parts


def shortest_part(schedule, key, dev, parts, last, now):
    """`parts` in the order of iphone_beside.week_order. One without a session, or without one for LONG_WAIT, keeps the turn the week
    gives it (`last`): no part stays out of the week for good. A fault here is a line in the log and changes no order."""
    begins = next((t for t in slot_times(schedule, key) if " " not in t), None)
    if not begins:
        return parts
    try:
        import iphone_beside
        return iphone_beside.week_order(dev, key, parts, begins,
                                        lambda p: p["cells"] in last and now - last[p["cells"]] < LONG_WAIT, ROOT)
    except Exception as exc:  # noqa: BLE001 — another version costs the week nothing
        log(f"WARN the week's parts of {key} keep their order: {type(exc).__name__}: {one_line(exc)}")
        return parts


def parts_pending(parts, covered, monday):
    """The tags of the parts with no admitted session since `monday` (part_sessions), in the week's order; a monthly
    list's with none since the month's first Monday (dashboard_plan.turn_began)."""
    return [p["tag"] for p in parts if not (covered[p["tag"]] and covered[p["tag"]][0][0] >= dashboard_plan.turn_began(p, monday))]


def release_part(schedule, key, dev, now, pending, rows, admitted):
    """Add the Mac's release list only to this turn, leaving weekly coverage and order alone."""
    if not dev.get("release_sitting"):
        return None
    try:
        import release_sitting
        part = release_sitting.sitting(sys.modules[__name__], schedule, key, dev, now, pending, rows, admitted)
    except Exception as exc:  # noqa: BLE001 — no fault in a release may cost the Mac its weekly list
        log(f"{key} release sitting waits: {type(exc).__name__}: {one_line(exc)}")
        return None
    if part:
        weekly = {p["tag"] for p in dev["parts"]}
        pending.insert(0 if part["first"] else sum(t in weekly for t in pending), part["tag"])
    return part


def sitting_part(schedule, key, dev, args, now=None, rows=None, admitted=None, skip=None,
                 session_cells=None, session_gate=None):
    """(the part of the device's weekly set this sitting runs, why), or (None, "") for a device without
    parts and for an explicit --cells file (single-file mode: a retake, a slot file). --part names it;
    else, of the parts with no admitted session since Monday, the first of parts_in_order; else (every part
    done this week: a sitting by hand) the part whose newest admitted session is the oldest, or none when a gate
    deferred rows this week that no later session took (week_rerun): the sitting is the rerun run alone."""
    parts = device_parts(dev)
    if not parts or args.cells:
        return None, ""
    want = getattr(args, "part", None)
    named_release = want == "release" and dev.get("release_sitting")
    if want and not named_release:
        part = next((p for p in parts if p["tag"] == want), None)
        if part is None:
            raise ConfigError(f"--part {want}: the parts of {key} are {', '.join(p['tag'] for p in parts)}")
        return part, "named by --part"
    now = now or datetime.datetime.now().astimezone()
    rows = load_rows() if rows is None else rows
    admitted = load_admission() if admitted is None else admitted
    skip = regression_watch.retake_sitting_dirs(ROOT) if skip is None else skip
    session_cells = load_session_cells() if session_cells is None else session_cells
    sessions = device_sessions({"devices": {key: dev}}, rows, admitted, skip)[key]
    covered = part_sessions(parts, sessions, session_cells, schedule.get("cells"))
    pending = parts_pending(parts, covered, week_start(now))
    release = release_part(schedule, key, dev, now, pending, rows, admitted)
    if named_release:
        return (release, "named by --part") if release else (None, "no release sitting due")
    if release:
        log(f"release sitting: {release['cells']} {release['expected_hours']} h" + (f", number {release['number']}" if release["number"] else ""))
    if pending:
        done = [f"{p['tag']} admitted {covered[p['tag']][0][0]:%F %H:%M}" for p in parts
                if p["tag"] not in pending]
        # a part this firing made or gave up is not its next one, nor one too long for a night (all of them: the first,
        # which part_state skips); one that starts once more goes first
        left = parts_in_order(schedule, key, dev, [p for p in parts if p["tag"] in pending], covered, now)
        if release:
            left.insert(pending.index("release"), release)
        again, long = long_parts(schedule, key, dev, args, left, now.replace(tzinfo=None))
        tried = set(getattr(args, "skip_tonight", None) or ()) | set(long)
        return (next((p for p in sorted(left, key=lambda p: p["cells"] != again) if p["cells"] not in tried), left[0]),
                f"the first part pending this week (pending: {', '.join(p['tag'] for p in left)}"
                + (f"; {', '.join(done)}" if done else "") + ")")
    rerun = week_rerun(sessions, session_cells, week_start(now),
                       load_session_gate() if session_gate is None else session_gate, dev=dev)
    if rerun:
        return None, (f"every part admitted this week; the rerun run alone ({len(rerun)} "
                      f"row{'s' if len(rerun) > 1 else ''} left open: a gate re-run release_by deferred, no number)")
    part = min((p for p in parts if not p.get("every")), key=lambda p: covered[p["tag"]][0][0])
    return part, (f"every part admitted this week; the one whose newest session is the oldest "
                  f"({covered[part['tag']][0][0]:%F %H:%M})")


def long_parts(schedule, key, dev, args, parts, now):
    """(the cells file of the part that starts once more or None, those of the parts too long to start at `now`): what
    planned_sitting says of a sitting of each."""
    deadline = release_deadline(dev, now, getattr(args, "release_by", None))
    again, long = None, []
    for p in parts if deadline is not None else ():
        info = {}
        planned_sitting(schedule, key, dev, argparse.Namespace(**dict(vars(args), part_entry=p, rerun_files={})), info, deadline,
                        send=False, start=now)
        again = again or info.get("again")
        long += [f for f in info["long"] if f == p["cells"]]
    return again, long


def plan_left(schedule, dev, sessions, session_cells, monday, session_gate=None, now=None, can=None, turns=None):
    """What of a device's weekly plan (a device without parts) has no admitted session since `monday`
    (`sessions`: device_sessions of the device, newest first; `session_cells`: campaign -> the cells file
    its SESSION.json names) -> {"set": "whole" (none of it: the sitting runs the set whole or in its
    storage halves, phase_b_halves) | [its split files still to run] | None (done), "extras": [its extra files still
    to run]}, both in week_order; "halves": all the split files in it, there only with a whole set and when it is not the
    schedule's order; "first": those of both that go before all others at `now` (release_first), "behind": those that go
    behind all others (cut_lists), each there only when one does; "moved": (list, days without a session) when the list has a night
    that was a newer release's first one, until it has run. `can`: whether a list could run in the night of `now` (cells file -> bool);
    None: what the evening step found (night_list "cannot"). `turns` (a list) gets release_first's answer.
    A session counts for the file its
    SESSION.json names: the set's file covers the set and its halves, a half or an extra file itself; a
    hand run with no SESSION.json covers the whole plan, as any admitted session covered the week until
    2026-10-31; a --cells file (a slot, a coverage run, a retake by hand) covers none of it. Since then a
    sitting can stop at the device's release_by with runs left (§11), and the week is done only when
    every run of the plan was admitted. Since 2026-11-02 the runner defers a gate re-run that would end
    past release_by (`session_gate`: load_session_gate): "rerun" lists the rows the admitted sessions of this week left
    open (week_rerun), in order, "rerun_home" the list each was in and the day it was left open,
    "rerun_once" those of them that are due once more only; each key is there only when it lists a row, and a hand run clears them."""
    files, hand = set(), False
    for t, camp in sessions:
        if t < monday:
            continue
        f = session_cells.get(camp)
        hand = hand or f is None
        files.add(f)
    files -= runs_again(dev, sessions, session_cells, monday)
    last, now = last_counted(schedule, dev, sessions, session_cells), now or datetime.datetime.now().astimezone()
    halves = [h["cells"] for h in dev.get("split", [])]
    split = week_order(schedule, dev, halves, last)
    if hand or (schedule.get("cells") and schedule["cells"] in files):
        rest = None
    elif split and any(f in files for f in split):
        rest = [f for f in split if f not in files] or None
    else:
        rest = "whole"
    entries = dev.get("extra_cells", [])
    extras = [] if hand else [f for f in week_order(schedule, dev, [e["cells"] for e in entries], last,
                                                    {e["cells"] for e in entries if e.get("every_week")}) if f not in files]
    out = {"set": rest, "extras": extras}
    if rest == "whole" and split != halves:
        out["halves"] = split
    todo = [f for f in (halves or [schedule.get("cells")] if rest == "whole" else rest or []) if f] + extras
    behind = [f for f in cut_lists(schedule, dev, last, now) if f in todo or (rest == "whole" and f == schedule.get("cells"))]
    if can is None:
        cannot = night_list(device_key_of(dev), now).get("cannot") or ()
        can = lambda f: f not in cannot  # noqa: E731
    turn = release_first(schedule, dev, [f for f in [*(halves or [schedule.get("cells")]), *(e["cells"] for e in entries)] if f],
                         sessions, session_cells, session_gate, monday, now,
                         lambda f: (f in last and begun_on(last[f]) == begun_on(now)) or (f in todo and f not in behind and can(f)))
    if turns is not None:
        turns.append(turn)
    first = [f for f in turn.first if f in todo and f not in behind]
    out.update({"first": first} if first else {}, **({"behind": behind} if behind else {}),
               **({"moved": turn.moved} if turn.moved and first else {}))
    catalogs, once, home = {}, [], {}
    rerun = week_rerun(sessions, session_cells, monday, session_gate, dev=dev, catalogs=catalogs, once=once, home=home)
    if rerun:
        out["rerun"], out["rerun_home"] = rerun, {row: home[row] for row in rerun}
        if once:
            out["rerun_once"] = once
        if any(catalogs):
            out["rerun_catalogs"] = catalogs
    return out


def week_rerun(sessions, session_cells, monday, session_gate=None, dev=None, catalogs=None, once=None, home=None):
    """The rows of the device's lists that are due again: what the admitted sessions since `monday` left open and none
    after them took, in order (`session_gate`: load_session_gate). This is what says that a list which ran is not over
    (plan_left "rerun", sitting_left, week_state and the morning check all ask here). A row whose gate re-run release_by
    deferred stays until a session takes it (its "carries") without deferring it again. A row without a number (not_run.ONCE)
    is tried twice in a week: a rerun run that carried it, or a second session of its list, ends it whatever came of it.
    None when a hand run (no SESSION.json) is among the sessions: it covers the plan. `once` (a list) gets those that are due only
    once more, `home` (a dict) the list each was in when it was left open first, with the day of the last session that did."""
    rerun, hand, lacked, until = [], False, {}, set()
    for t, camp in sorted(sessions):          # oldest first: a row deferred again stays left
        if t < monday:
            continue
        source = session_cells.get(camp)
        hand = hand or source is None
        g = (session_gate or {}).get(camp) or {}
        first = source not in lacked
        rerun = [r for r in rerun if first or r not in lacked[source]]
        lacked.setdefault(source, [])
        if not (g.get("deferred") or g.get("carries") or g.get("missing")):
            continue
        catalog = g.get("extra_catalog") or (entry_catalog(dev, source) if dev and source else None)
        if first:
            lacked[source] = [(catalog, row) for row in g.get("missing") or []]
        again = [(catalog, row) for row in g.get("deferred") or []] + (lacked[source] if first else [])
        carries = [(catalog, row) for row in g.get("carries") or []]
        rerun = [r for r in rerun if r not in carries or r in again]
        rerun += [r for r in again if r not in rerun]
        if home is not None:
            for _, row in again:
                home[row] = (home[row][0] if row in home else source, f"{t.astimezone():%F}")
        until |= {(catalog, row) for row in g.get("deferred") or []}
    if hand:
        return []
    if catalogs is not None:
        for catalog, row in rerun:
            catalogs.setdefault(catalog, []).append(row)
    if once is not None:
        once += [row for catalog, row in rerun if (catalog, row) not in until]
    return [row for _, row in rerun]


def release_turn(schedule, key, dev, now, can=None):
    """Whose night the one at `now` (aware) is on the phone `key`, from the job's records -> ReleaseTurn (release_first). The one
    answer for whatever has a newer release's first night. `can`: plan_left's."""
    if device_parts(dev) or not any(hold_eta.releases_beside(os.path.join(ROOT, f), key) for f in weekly_files(schedule, dev)):
        return ReleaseTurn()
    sessions = device_sessions({"devices": {key: dev}}, load_rows(), load_admission(), regression_watch.retake_sitting_dirs(ROOT))[key]
    turns = []
    plan_left(schedule, dev, sessions, load_session_cells(), week_start(now), load_session_gate(), now=now, can=can, turns=turns)
    return turns[0]


def moved_words(dev, left):
    """What a night says that goes to a list before a newer release's first one (`left`: plan_left, "moved"); "" for any other."""
    if not (left or {}).get("moved"):
        return ""
    f, days = left["moved"]
    return (f"the new release's first night is tomorrow: {run_tag(f, {e['cells']: e for e in dev.get('extra_cells') or []})} "
            f"had waited {days} days")


def moved_untold(key, dev, left, now):
    """moved_words for a sitting's ledger line, once a night."""
    word, since = moved_words(dev, left), f"{begun_on(now.astimezone()):%F}"
    told = word and any(word in ln and f"\t{key}\t" in ln and ln[:10] >= since for ln in read_lines(os.path.join(LOG_DIR, "ledger.tsv")))
    return f"; {word}" if word and not told else ""


def left_tags(dev, left):
    """The runs `left` (plan_left) names, by their campaign tags: "set", a half's or an extra file's tag."""
    extras = {e["cells"]: e for e in dev.get("extra_cells", [])}
    out = ["set"] if left["set"] == "whole" else [run_tag(f, extras) for f in left["set"] or []]
    return ([RERUN_TAG] if left.get("rerun") else []) + out + [run_tag(f, extras) for f in left["extras"]]


def sitting_left(schedule, key, dev, args, now=None, rows=None, admitted=None, skip=None, session_cells=None,
                 session_gate=None, can=None):
    """The runs of the weekly plan a sitting makes when earlier sittings this week made the others
    (plan_left), or None for the whole plan in its order: nothing of it admitted this week, or all of it (a sitting by
    key on a week done runs it all again, as before), a device whose set is in parts (sitting_part), an
    explicit --cells file. A device in parts: only the rows left open this week ({"set": None, "extras":
    [], "rerun": rows, "rerun_home": where from}, week_rerun), else None; its part is sitting_part's."""
    if args.cells or dev.get("platform") == "ddp":
        return None
    now = now or datetime.datetime.now().astimezone()
    rows = load_rows() if rows is None else rows
    admitted = load_admission() if admitted is None else admitted
    skip = regression_watch.retake_sitting_dirs(ROOT) if skip is None else skip
    session_cells = load_session_cells() if session_cells is None else session_cells
    session_gate = load_session_gate() if session_gate is None else session_gate
    sessions = device_sessions({"devices": {key: dev}}, rows, admitted, skip)[key]
    if device_parts(dev):
        catalogs, once, home = {}, [], {}
        rerun = week_rerun(sessions, session_cells, week_start(now), session_gate, dev=dev, catalogs=catalogs, once=once, home=home)
        return ({"set": None, "extras": [], "rerun": rerun, "rerun_home": {row: home[row] for row in rerun}, **({"rerun_once": once} if once else {}),
                 **({"rerun_catalogs": catalogs} if any(catalogs) else {})} if rerun else None)
    left = plan_left(schedule, dev, sessions, session_cells, week_start(now), session_gate, now=now, can=can)
    if not left.get("rerun") and "first" not in left and "behind" not in left and ((left["set"] is None and not left["extras"]) or (
            left["set"] == "whole" and "halves" not in left
            and left["extras"] == [e["cells"] for e in dev.get("extra_cells", [])])):
        return None
    return left


def newest_record(rows, dev):
    """When this device last produced a record in any campaign (its idle
    clock). Use by another process that leaves no record here is invisible
    beyond its hold file."""
    plat = CSV_PLATFORM[PLATFORM_TOKEN[dev["platform"]]]
    best = None
    for r in rows:
        if r["platform"] == plat and r["device"] == dev["identifier"]:
            t = parse_ts(r["timestamp"])
            if t and (best is None or t > best):
                best = t
    return best


def outside_window(dev, now):
    """'' when `now` is inside the device's auto_window ("HH:MM-HH:MM", local,
    end exclusive), else why not. No window = always."""
    w = dev.get("auto_window")
    if not w:
        return ""
    lo, hi = w.split("-")
    h1, m1 = (int(x) for x in lo.split(":"))
    h2, m2 = (int(x) for x in hi.split(":"))
    t = now.hour * 60 + now.minute
    if h1 * 60 + m1 <= t < h2 * 60 + m2:
        return ""
    return f"outside its window {w}"


def week_state(schedule, dev, sessions, session_cells, monday, session_gate):
    """(done, the pending parts' tags, words): whether every run of the device's week has an admitted session since
    `monday` (`sessions`: device_sessions of the device), and what is pending. A week with nothing admitted yet names
    nothing: all of it is."""
    parts = device_parts(dev)
    if parts:
        # a weekly set in parts is done when every part has an admitted session this week
        todo = parts_pending(parts, part_sessions(parts, sessions, session_cells, schedule.get("cells")), monday)
        # and the rows left open this week keep it open (week_rerun, §11)
        rerun = week_rerun(sessions, session_cells, monday, session_gate, dev=dev)
        said = ([RERUN_TAG] if rerun else []) + ([f"part{'s' if len(todo) > 1 else ''} {', '.join(todo)}"] if todo else [])
        return not todo and not rerun, todo, ", ".join(said)
    # done when every run of the weekly plan has an admitted session this week (plan_left): a
    # sitting stopped at release_by leaves runs for a later firing (§11)
    left = plan_left(schedule, dev, sessions, session_cells, monday, session_gate)
    done = left["set"] is None and not left["extras"] and not left.get("rerun")
    last = sessions[0] if sessions else None
    return done, [], ", ".join(left_tags(dev, left)) if not done and last and last[0] >= monday else ""


def resolve_device(schedule, key, exclude=None, now=None, rows=None, admitted=None, retakes=None,
                   skip=None, session_cells=None, session_gate=None, only=None, own=None, line=False, late=False):
    """(key, dev, report). An explicit key resolves as given (report []).

    `auto`: the device to measure at this firing — among the devices whose weekly
    plan is not all admitted since Monday 00:00 local (plan_left: the set, or each
    of its storage halves, and each extra file; a device whose set is in parts:
    while a part has none, part_sessions; `session_cells`, default the
    SESSION.json files, names each session's cells file), the attached, unheld
    ones (the iPhone only inside its auto_window after auto_idle_hours without a
    record; the Mac only while no heavy pipeline runs), ordered by the age of
    their last admitted session, oldest first (never measured = oldest; ties
    in schedule order); an entry with `auto: false` is never a candidate (by hand
    only, state by-hand), nor is a lab unit (platform ddp, state ddp: main() decides
    its sitting after the attached device's, ddp_after). A device with a pending retake (`retakes`: key -> count,
    default logs/dashboard-job/retakes.json) is a candidate though its weekly set
    is done (weekly_done in its report entry: the firing runs the retake only), and
    those devices go first; the autopilot's retake sittings (`skip`, default the
    SESSION.json files that name retakes) are not weekly sessions. `exclude` maps
    keys already tried this firing to (state, detail). The report has one dict per
    device — key, state (done / by-hand / ddp / candidate / busy / not-ready / waiting),
    detail, last, weekly_done, firing (the note of the firing that takes it and when it fires
    next, firing_note), own (its own firing takes it, not this one) — for the log.
    `only`: a phone's own firing (--only, §12): the same choice among that one device, and the
    report has its line alone. `own`: own_firings() for the shared firing: a phone whose own
    firing is loaded is evaluated and reported as usual but never chosen here (own: True). `line`: the
    own firing waits in the phone's line (§13): a phone that is held, or has a keeper waiting, is a
    candidate all the same (the detail says what holds it). `late`: a device whose night is over is no candidate
    (late_firing; not asked for a preview)."""
    register_devices(schedule)
    devices = schedule.get("devices", {})
    if key != "auto":
        dev = devices.get(key)
        if not dev:
            raise SystemExit(f"unknown device key {key!r}; known: {sorted(devices)}")
        return key, dev, []
    if only is not None and only not in devices:
        raise SystemExit(f"unknown device key {only!r}; known: {sorted(devices)}")
    own = {} if only is not None else (own or {})
    now = now or datetime.datetime.now().astimezone()
    rows = load_rows() if rows is None else rows
    admitted = load_admission() if admitted is None else admitted
    exclude = exclude or {}
    retakes = regression_watch.pending_counts(LOG_DIR, root=ROOT) if retakes is None else retakes
    skip = regression_watch.retake_sitting_dirs(ROOT) if skip is None else skip
    session_cells = load_session_cells() if session_cells is None else session_cells
    session_gate = load_session_gate() if session_gate is None else session_gate
    lost = {}
    sessions = device_sessions(schedule, rows, admitted, skip, lost=lost)
    monday = week_start(now)
    report, ranked = [], []
    for i, (k, dev) in enumerate(devices.items()):
        if only is not None and k != only:
            continue
        last = sessions[k][0] if sessions[k] else None
        entry = {"key": k, "last": last[0] if last else None, "state": "candidate",
                 "detail": (f"last admitted {last[0]:%F %H:%M}" if last else "never measured"),
                 "firing": firing_note(schedule, k, dev, own, now, only),
                 "own": bool(own.get(k, {}).get("loaded"))}
        report.append(entry)
        if dev.get("auto") is False:
            entry.update(state="by-hand", detail=f"auto: false, by hand only; {entry['detail']}")
            continue
        if dev.get("platform") == "ddp":
            # a lab unit uses no device on this host: never the firing's one device
            entry.update(state="ddp", detail=f"lab unit, decided after the attached device's sitting; "
                                             f"{entry['detail']}")
            continue
        if dev.get("no_list"):
            entry.update(state="not-ready", detail=f"{dev['no_list']}; {entry['detail']}")
            continue
        if dev.get("platform") in HOST_RUNNERS:
            # a machine of its own: its own weekly firing measures it, never this one
            done, _, said = week_state(schedule, dev, sessions[k], session_cells, monday, session_gate)
            entry.update(state="host", detail=("its week is done" if done else "its week is not done"
                                               + (f" ({said} pending)" if said else "")) + f"; {entry['detail']}")
            continue
        pending = retakes.get(k, 0)
        retake_text = f"{pending} retake{'s' if pending != 1 else ''} pending"
        week_done, todo, said = week_state(schedule, dev, sessions[k], session_cells, monday, session_gate)
        if said:
            entry["detail"] += f"; {said} pending this week"
        release = release_part(schedule, k, dev, now, todo, rows, admitted)
        if release:
            entry.update(release=release)
            week_done = False
        gone = [camp for t, camp in lost[k] if t >= monday]
        why = gone_runs.unavailable(ROOT, gone)
        where = f"here ({why})" if why else "here or in the last commit"
        lost_words = (f"; no folder {where} for {', '.join(gone)}: what {'they' if len(gone) > 1 else 'it'} "
                      "measured is not known, and no list counts as done by it") if gone else ""
        entry["detail"] += lost_words
        if week_done:
            if not pending:
                entry.update(state="done", detail=f"admitted {last[0]:%F %H:%M} {last[1]}{lost_words}")
                continue
            entry.update(weekly_done=True,
                         detail=f"{retake_text}; weekly set done ({last[0]:%F %H:%M} {last[1]}){lost_words}")
        elif pending:
            entry["detail"] += f"; {retake_text}"
        if k in exclude:
            entry.update(state=exclude[k][0], detail=exclude[k][1])
            continue
        if dev.get("queue"):
            # its sitting goes through this machine's timing queue (queue_sittings), never this firing's one device
            entry.update(state="queue", todo=todo, retakes=pending)
            continue
        why = missing_id(dev)
        if why:
            entry.update(state="not-ready", detail=f"{why}; {entry['detail']}")
            continue
        why = outside_window(dev, now) or (late_firing(schedule, k, dev, now, only) if late else "")
        if not why and dev.get("auto_idle_hours"):
            used = newest_record(rows, dev)
            age_h = (now - used).total_seconds() / 3600 if used else None
            if age_h is not None and age_h < float(dev["auto_idle_hours"]):
                why = f"last record {age_h:.1f} h ago, needs {dev['auto_idle_hours']} h idle"
        if why:
            entry.update(state="waiting", detail=f"{why}; {entry['detail']}")
            continue
        try:
            holder = device_lock_holder(k)
            if holder:
                raise Busy(f"a dashboard sitting is running on it (pid {holder})")
            if line and dev.get("platform") in FIRING_PLATFORMS:
                # a phone's own firing in its line (§13): the holder and the keepers ahead are what it waits behind
                try:
                    check_holds(dev, dry=True)
                except Busy as e:
                    entry["detail"] += f"; {e}: this firing waits for it in the phone's line"
            else:
                check_holds(dev, dry=True)
            if dev["platform"] == "mac":
                mac_guard()
        except Busy as e:
            entry.update(state="busy", detail=f"{e}; {entry['detail']}")
            continue
        if dev["platform"] == "android":
            state = android_state(dev["serial"])
            if state != "device":
                entry.update(state="not-ready", detail=(
                    "not visible to adb" if state is None else f"adb state {state!r}")
                    + f"; {entry['detail']}")
                continue
        elif dev["platform"] == "iphone" and not iphone_attached(dev["udid"]):
            entry.update(state="not-ready", detail=f"not available to devicectl; {entry['detail']}")
            continue
        if entry["own"]:
            # its own firing takes it (§12): this firing only says what that one would find
            continue
        # a pending retake first (the next firing re-measures a red cell), then the oldest
        ranked.append(((0 if pending else 1,) + ((1, last[0].timestamp(), i) if last else (0, 0, i)), k))
    if not ranked:
        return None, None, report
    chosen = min(ranked)[1]
    return chosen, devices[chosen], report


def window_label(dev):
    """The label of the sitting that has this machine's measurement window now (what the line in schedule.json "quiet_lock"
    says before "timing pid"), or "": the queue lists the entries that wait, and says of the running one only its id."""
    try:
        with open(expand(dev.get("quiet_lock")) or os.devnull, encoding="utf-8", errors="replace") as fh:
            m = re.match(r"(.+?) (?:timing )?pid (\d+) since ", fh.readline())
        if m:
            os.kill(int(m[2]), 0)       # a line whose process has ended says nothing
            return m[1]
    except (OSError, ValueError, OverflowError):
        pass
    return ""


def queued_by_stacker(key, dev, labels):
    """{part: the label it has there} of the parts that scripts/weekly_mac/stack.sh has in the timing queue: a whole part
    (weekly-mac-part-<tag>) or one of its rungs (weekly-mac-rung-<the rung's file, without the device's name>)."""
    out = {}
    if dev.get("release_sitting") and "weekly-mac-part-release" in labels:
        out["release"] = "weekly-mac-part-release"
    for p in device_parts(dev) if dev.get("platform") == "mac" else ():
        rungs = [os.path.basename(r).removesuffix(".cells").removeprefix(f"{key}-") for r in p.get("rungs", [])]
        there = [x for x in (f"weekly-mac-part-{p['tag']}", *(f"weekly-mac-rung-{r}" for r in rungs)) if x in labels]
        if there:
            out[p["tag"]] = there[0]
    return out


def queue_hours(base):
    """Seconds of the longest opening that the timing queue names at the end of its list: what is left of the one that is open
    now ("band hours: open until T") or the whole next one ("next band hours: T to T"). None when it names no hours, or one
    without an end, or cannot be read: then no sitting is too long for them. The minutes of grace that the queue gives a sitting
    past the end do not count: with them it could start only in the first minutes of the opening. `base`: the queue's tool."""
    try:
        said = subprocess.run(base + ["list"], capture_output=True, text=True, timeout=120).stdout
        when = lambda text: datetime.datetime.strptime(text, "%Y-%m-%dT%H:%M:%S%z").timestamp()
        spans = [when(end) - time.time() for end in re.findall(r"^band hours: open until (\S+)$", said, re.M)]
        spans += [when(end) - when(start) for start, end in re.findall(r"^next band hours: (\S+) to (.+)$", said, re.M)]
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return max(spans, default=None)


def queue_sittings(schedule, report, dry=False, flags=()):
    """The devices in state "queue" (schedule.json "queue": their weekly set is not done): one entry each in this
    machine's timing queue (band_queue.py in quiet_tools_dir), unless one waits or runs there already. The
    entry runs `bench dashboard-job <key> --once` when its turn comes, inside the window the queue opens
    (quiet_lock_take: held_by_ancestor); this firing goes on to the phones. -> {key: what was done}.
    It enters the first open part that scripts/weekly_mac/stack.sh does not have in the queue (queued_by_stacker), and
    none when that has them all; that script leaves out the part entered here. An entry that runs and does not have the
    window yet could be any part: nothing is entered then, and the next to come asks again. An entry that ended without a
    result on main counts for neither, so the next of the two enters the part again.
    "queue": {"lane" (this device's own: a running entry is told by its id, which starts with the lane),
    "mem_gb", and "number" with "add_args" when the queue admits one} (a part may name its own mem_gb); the
    window's limit is 1.4 x the next part's expected_hours plus 15 min, 45 min more with retakes pending (an
    entry with retakes takes the device's mem_gb), and what its new releases beside the pinned ones may take (beside_minutes).
    When the queue's hours (queue_hours) are too short for all of it, the retakes stay for the next sitting (regression_watch.retakes_wait).
    When they are too short even then, the pinned rows go without the new releases beside them (--no-beside), and the ledger says
    so in a line of the name beside-<key>: a pair never costs a pinned row its turn. The next sitting asks for them again.
    A week that is done with retakes pending enters as
    --retake-only. `flags`: this firing's own restrictions (--no-post, --no-retake), passed on.
    Nothing here raises: a queue that cannot be read or written is a log line and the next firing tries again."""
    if not dry and any(e.get("release") for e in report):
        # Keep the look and the add together, even when stack.sh starts at the same time.
        dev = next(schedule["devices"][e["key"]] for e in report if e.get("release"))
        lock = expand(dev.get("quiet_lock")) or os.path.join(LOG_DIR, "mac")
        try:
            with line_lock(lock + ".release"):
                return enter_sittings(schedule, report, dry, flags)
        except Busy as exc:
            return {e["key"]: f"the release queue is busy: {exc}" for e in report if e.get("release")}
    return enter_sittings(schedule, report, dry, flags)


def give_number(base, lane, said, number):
    """Its place in a queue that goes by numbers, for the entry just added: what the line says of it. An entry without one waits behind
    those that have one."""
    entry, why = re.search(rf"^{re.escape(lane)}-\d{{8}}-\d{{6}}-\d+$", said, re.M), "the queue named no entry"
    if entry:
        try:
            r = subprocess.run(base + ["number", entry[0], str(number)], capture_output=True, text=True, timeout=120)
            why = "" if r.returncode == 0 else one_line(r.stderr or r.stdout or f"exit {r.returncode}", 160)
        except (OSError, subprocess.SubprocessError) as err:
            why = one_line(str(err), 160)
    return f"; without its number {number}: {why}" if why else f", number {number}"


def enter_sittings(schedule, report, dry, flags):
    """Check both ways into the timing queue before adding the next part."""
    out = {}
    for e in report:
        if e.get("state") != "queue":
            continue
        key, dev = e["key"], schedule["devices"][e["key"]]
        q, label = dev["queue"], f"dashboard-{e['key']}-week"
        tool = os.path.join(quiet_tools_dir() or "", "band_queue.py")
        if not os.path.isfile(tool):
            out[key] = "this machine has no timing queue (ops/local-paths.json quiet_tools)"
        else:
            base = [sys.executable, "-B", tool]
            try:
                running = subprocess.run(base + ["status"], capture_output=True, text=True, timeout=120)
                waiting = subprocess.run(base + ["list", "--json"], capture_output=True, text=True, timeout=120)
                # read again after the list: an entry that starts between the two is seen by one of them
                later = subprocess.run(base + ["status"], capture_output=True, text=True, timeout=120)
                running.stdout += later.stdout
                if waiting.returncode or running.returncode or later.returncode:
                    raise ValueError(one_line(waiting.stderr or running.stderr, 160))
                labels = {x.get("label") for x in json.loads(waiting.stdout)}
                there = bool(re.search(rf"^running: {re.escape(q['lane'])}-\d{{8}}-", running.stdout, re.M) or label in labels)
                window = window_label(dev)
                theirs = queued_by_stacker(key, dev, labels | {window})
                unnamed = not window and re.search(r"^running: (?!none\b)(\S+)", later.stdout, re.M)
            except (OSError, ValueError, AttributeError, subprocess.SubprocessError) as err:
                there, out[key] = None, f"the timing queue could not be read: {one_line(str(err), 160)}"
            todo = e.get("todo", [])
            if there:
                out[key] = f"{label} is in the timing queue already"
            elif there is False and todo and unnamed:
                out[key] = f"{unnamed[1]} runs and does not have the window yet, so its part is not known: asked again next time"
            elif there is False and todo and all(t in theirs for t in todo):
                out[key] = f"every open part is in the timing queue already ({', '.join(theirs[t] for t in todo)})"
            elif there is False:
                parts = device_parts(dev)
                if e.get("release"):
                    parts = sorted([*parts, e["release"]], key=lambda p: todo.index(p["tag"]) if p["tag"] in todo else len(todo))
                part = next((p for p in parts if p["tag"] in todo and p["tag"] not in theirs), dev)
                release = part is e.get("release")
                retakes = not release and e.get("retakes") and "--no-retake" not in flags
                only = bool(e.get("weekly_done"))
                hours = 0.75 if only else (part_budget(dev, part) or 3600) / 3600
                pairs = 0 if only or release else beside_minutes(part) * 60
                again = 2700 if retakes and not only else 0
                # what the pinned rows may take; a release's sitting as long as the weekly stacker holds it (scripts/weekly_mac/stack.sh)
                plain = math.ceil(hours * 4500) if release else int(hours * 1.4 * 3600) + 900
                number = release and part.get("number") or q.get("number")
                limit = plain + again + pairs
                without, alone, room = "", "", queue_hours(base) if again or pairs else None
                if room is not None and plain <= room < limit:      # one whose pinned rows alone do not fit waits whole, for longer hours
                    hours_are = f"the queue's hours are {room / 3600:.1f} h long"
                    if again:
                        without = (f"the sitting with them{' and with new releases beside the pinned ones' if pairs else ''} "
                                   f"may take {limit / 3600:.1f} h, {hours_are}")
                        retakes, limit = 0, limit - again
                    if pairs and limit > room:      # still: the pinned rows go alone, and with the retakes where these fit
                        alone, limit = f"the sitting with them may take {limit / 3600:.1f} h, {hours_are}", limit - pairs
                        if again and limit + again <= room:
                            without, retakes, limit = "", e["retakes"], limit + again
                mem = q["mem_gb"] if retakes or only else part.get("mem_gb", q["mem_gb"])
                body = [sys.executable, os.path.join(ROOT, "bench"), "dashboard-job", key, "--once",
                        *(["--from-firing"] if os.environ.get(BY_ENV) == BY_TIMER else []),
                        *(["--retake-only"] if only else ["--part", part["tag"]] if part.get("tag") else []),
                        # no retake was counted into this window: one that comes up meanwhile waits for the next
                        *(["--no-retake"] if not only and not retakes and "--no-retake" not in flags else []),
                        *(["--no-beside"] if alone else []), *flags]
                cmd = base + ["add", "--lane", q["lane"], "--kind", "bench", "--label", label,
                              "--hold-max", str(limit), "--mem-need", str(mem),
                              "--cwd", ROOT, *[str(a) for a in q.get("add_args", [])],
                              "--released-only", "the weekly set: every runtime at its pinned release",
                              "--form", (f"audience=the weekly page; use=the weekly set of {dev['display']}; backend, "
                                         "model, prefill, decode, ctx and runs=each row of the part's cells file"),
                              "--dry-check", shlex.join(body + ["--dry-run"]), "--", *body]
                kept = f"; its {e['retakes']} pending retakes wait for the next sitting: {without}" if without else ""
                left = f"part {part.get('tag', 'whole')} goes without the new releases beside the pinned ones: {alone}; asked again with its next sitting"
                kept += f"; {left}" if alone else ""
                if dry:
                    out[key] = f"would enter the timing queue: {label}, {hours:g} h expected{kept}"
                else:
                    try:
                        r = subprocess.run(cmd, capture_output=True, text=True, timeout=900)
                        if number and r.returncode == 0:
                            kept = give_number(base, q["lane"], r.stdout, number) + kept
                        if alone and r.returncode == 0:
                            now = time.strftime("%F %T")
                            with contextlib.suppress(OSError):      # a line of its own name, as for the iPhone's second app
                                ledger({"started": now, "ended": now, "device": f"beside-{key}", "campaign": "", "verdict": "BESIDE",
                                        "reason": left, "exit": 0, "minutes": 0, "attempt": 1})
                        if without and r.returncode == 0:
                            regression_watch.retakes_wait(LOG_DIR, key, without)
                        out[key] = (f"entered the timing queue: {one_line(r.stdout, 160)}{kept}" if r.returncode == 0 else
                                    f"the timing queue refused it (exit {r.returncode}): "
                                    f"{one_line(r.stderr or r.stdout, 300)}")
                    except (OSError, subprocess.SubprocessError) as err:
                        out[key] = f"the timing queue did not answer: {one_line(str(err), 160)}"
                    except regression_watch.Config as err:
                        out[key] = f"entered the timing queue without its retakes, not noted: {one_line(str(err), 160)}"
        log(f"queue: {key}: {out[key]}")
    return out


def log_report(now, report, chosen, only=None):
    log(f"auto{' --only ' + only if only else ''} @ {now:%F %H:%M} (week of Mon {week_start(now):%F}):")
    for e in report:
        log(f"  {e['key']:<12} {e['state']:<10} {e.get('firing', '')}{e['detail']}")
    own = [e["key"] for e in report if e.get("own")]
    log(f"  -> {chosen}" if chosen else "  -> no device to measure now"
        + (f" (their own firings take {', '.join(own)})" if own else ""))


# ---------------------------------------------------------------- main

_LOCKS = {}


def _try_lock(name):
    """-> None when this process now holds the flock on LOG_DIR/<name>, else
    the pid written by the holder (or '?')."""
    os.makedirs(LOG_DIR, exist_ok=True)
    fh = open(os.path.join(LOG_DIR, name), "a+")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fh.seek(0)
        holder = fh.read().strip() or "?"
        fh.close()
        return holder
    fh.seek(0)
    fh.truncate()
    fh.write(str(os.getpid()))
    fh.flush()
    _LOCKS[name] = fh
    return None


def _unlock(name):
    fh = _LOCKS.pop(name, None)
    if fh:
        try:
            fcntl.flock(fh, fcntl.LOCK_UN)
        finally:
            fh.close()


def device_lock(key):
    """One sitting per DEVICE (since 2026-09-08; until then one per host).
    The devices are independent — a phone sitting is adb traffic on the host
    while the Mac measures itself — so sittings on different devices run side
    by side; two on the same device cannot (the hold files serialize the
    phones with other processes too, and the Mac has its runner guard). The
    derived files both sittings regenerate at their close (results/summary,
    DASHBOARD.md) are written atomically (bench_common.atomic_write)."""
    return _try_lock(f".job.lock.{key}")


def device_lock_holder(key):
    """pid of a sitting running on `key`, or None (a probe; no lock is kept)."""
    holder = _try_lock(f".job.lock.{key}")
    if holder is None:
        _unlock(f".job.lock.{key}")
    return holder


def choose_lock():
    """`auto` only, held from the device choice until that device's lock is
    taken: two autos side by side (a manual one beside the launchd firing)
    would otherwise both pick the same free device. Blocks instead of
    failing — a choice takes seconds."""
    os.makedirs(LOG_DIR, exist_ok=True)
    fh = open(os.path.join(LOG_DIR, ".choose.lock"), "a+")
    fcntl.flock(fh, fcntl.LOCK_EX)
    _LOCKS[".choose.lock"] = fh


def choose_unlock():
    _unlock(".choose.lock")


def open_log(name, day=None):
    global _LOG
    if _LOG:
        with contextlib.suppress(OSError):      # what a full disk did not take
            _LOG.close()
    os.makedirs(LOG_DIR, exist_ok=True)
    day = day or datetime.date.today().isoformat()
    _LOG = open(os.path.join(LOG_DIR, f"{day}-{name}.log"), "a")


# the evening step (§13): one file of a run's models sent as the runner sends it (run_cell.push_verified), the very file
# this host holds, to the runner's own path on the phone, in a child of its own (run_on_phone); a side build the same way,
# as a whole (run_cell.push_side_build)
SEND_ONE = ("import sys; sys.path[:0] = sys.argv[1:3]; import run_cell; "
            "run_cell.push_verified(sys.argv[3], sys.argv[4], sys.argv[5], sys.argv[6] or None); print('SENT', flush=True)")
SEND_BUILD = ("import sys; sys.path[:0] = sys.argv[1:3]; import run_cell; "
              "run_cell.push_side_build(run_cell.SideBuild(*sys.argv[3:7]), sys.argv[7]); print('SENT', flush=True)")
Send = collections.namedtuple("Send", "part copy gb seconds latest drops folder", defaults=((), None))

# a side build as the evening step sends it, beside run_cell.Copy for a model file: its folder on the phone, this host's
# folder (None: it cannot be sent, `said` tells why), the bytes to send, where they come from, its run_cell.SideBuild, and,
# when only rows of a newer release beside the pinned one launch it, its name (beside_guard.build_of).
# missing holds the paths of pinned programs this host cannot send.
BuildCopy = collections.namedtuple("BuildCopy", "path local bytes said build beside missing", defaults=("", frozenset()))


class NightBuilds:
    """The side builds of a night's runs, for the evening step (§13): which of them the phone lacks
    (android_side_builds_missing; what was read with the phone held stays known for the evening), and the copy this host
    sends: android/bin/, else what side_build_fetch gets there, always checked against android/engine-pins.json.

    A build that only beside= rows launch (builds_apart) never costs their list its evening: when it cannot be had, does not go
    through or has no room, `out` or `left` says why and the list goes on without it. `sick`: the builds the night leaves out
    anyway (beside_out_before); nothing is sent for them, and nothing is said again."""

    def __init__(self, dry, end, sick=()):
        self.dry, self.end, self.copies, self.read, self.pins = dry, end, {}, {}, phone_runner().load_pins()
        self.sick, self.out, self.left = set(sick), {}, {}      # out: {build: why}; left: {cells file: {build: why}}
        self.kept = set()      # side builds on the phone that differ from their pins
        self.own = lambda cells_file: {}        # flat_missing of one run
        self.rest = {}      # {cells file: builds} whose lines the night leaves out by plan (beside_rotation): nothing to tell
        self.usual = False      # when the night keeps the week's usual order, its last copies go first
        self.replan = None      # night_runs: the runs again when some of them cannot come tonight, their lines asked anew
        self.barred, self.asked = [], {}    # night_runs': the runs it left out for a build, [(Part, 0)]; {cells file: the arguments of its sitting}

    def resting(self, info, plan):
        """Take over what beside_rotation left out of the runs of `plan`. Where the phone has no room, the evening finds that out
        itself, and says so."""
        self.rest.update({p.cells: {b for b, cause in info.get("beside_rest", {}).get(p.cells, {}).items() if cause != beside_guard.NO_ROOM} for p in plan})

    def without(self, cells_file):
        """The builds whose rows the night leaves out of a run, as the evening knows it."""
        return self.sick | set(self.out) | set(self.left.get(cells_file, {})) | self.rest.get(cells_file, set())

    def pairs_lost(self, cells_file, dev):
        """Why no pair of a first night's or a repeat's list (§20) can be measured tonight: the builds of its lines beside that the
        night leaves out; "" when none is."""
        mine = dict.fromkeys(beside_guard.build_of(c) for c, _ in part_rows(cells_file, dev) if c["opts"].get("beside"))
        return "; ".join(f"beside {b.split('/', 1)[1]}: {self.out.get(b) or self.left.get(cells_file, {}).get(b) or 'left out for what it did before'}"
                         for b in mine if b in self.without(cells_file))

    def leave(self, cells_file, dev, why):
        """Leave the newer releases' builds out of a run -> whether there was one to leave: the run is then asked again."""
        if one_version(cells_file):
            return False
        more = {beside_guard.build_of(c) for c, _ in part_rows(cells_file, dev) if c["opts"].get("beside")} - self.without(cells_file)
        self.left.setdefault(cells_file, {}).update(dict.fromkeys(more, why))
        return bool(more)

    def release_space(self, schedule, dev, runs, phone, need):
        """One folder to give up for a weekly list, only if the release folders together suffice. Only the files of
        the registry entry count. Check them with the hold taken, and leave anything else in the folder alone."""
        rc = phone_runner()
        files = weekly_files(schedule, dev) | {p.cells for p, *_ in runs}
        keep = {p.cells for p, *_ in runs if p.kind in (FIRST, REPEAT)}
        folders, stay = {}, set(self.pins.get("android_pins", {}).values())
        for f in files:
            for c, tool in phone_tools(f, dev):
                if tool and tool.startswith(rc.ENGINES_DIR + "/"):
                    build = rc.side_build(tool)
                    if c["opts"].get("beside") and f not in keep and not one_version(f):
                        folders[build] = tool_build(tool)
                    else:
                        stay.add(build.label)
        found = []
        for build, name in folders.items():
            if build.label in stay or name in self.out or name in self.kept:
                continue
            pins = {f"{build.path}/{n}": sha for n, sha in rc.side_build_pins(build, self.pins).items()}
            if not pins:
                continue
            paths = " ".join(map(shlex.quote, pins))
            code, out = phone._once(("du", paths), lambda: sh(adb_cmd(phone.serial, "shell", f"du -sk {paths} 2>/dev/null")))
            sizes = [int(x[0]) for line in out.splitlines() if (x := line.split()) and x[0].isdigit()]
            if code or len(sizes) != len(pins):
                continue
            if phone.mine:
                code, out = phone._once(("files", paths), lambda: sh(adb_cmd(phone.serial, "shell", f"sha256sum {paths}"), timeout=900))
                got = {pair[1]: pair[0] for ln in out.splitlines() if len(pair := ln.split(None, 1)) == 2}
                if code or got != pins:
                    self.kept.add(name)
                    continue
            found.append((sum(sizes) / 1e6, name, build.path, paths))
        return max(found) if found and sum(gb for gb, *_ in found) >= need else None

    def give_back(self, why):
        """What leave() left out for this reason is in the runs again: it did not help."""
        for left in self.left.values():
            for build in [b for b, said in left.items() if said == why]:
                del left[build]

    def not_sent(self, copy, why):
        """A send that did not go through."""
        if getattr(copy, "beside", ""):
            self.out[copy.beside] = why

    def said(self, plan):
        """What of a newer release does not run tonight in the runs of `plan`, for the ledger; "" when nothing."""
        said = {}       # build -> {why: the runs it goes for, none: all}
        for p in plan:
            for b in dict.fromkeys(beside_guard.build_of(c) for c, _ in part_rows(p.cells, self.dev) if c["opts"].get("beside")):
                if b in self.out:
                    said[b] = {self.out[b]: []}
                elif b in self.left.get(p.cells, {}):
                    said.setdefault(b, {}).setdefault(self.left[p.cells][b], []).append(p.tag)
        return "; ".join(f"beside {b.split('/', 1)[1]} ({b.split('/', 1)[0]}): " + ", ".join(
            why + (f" in {', '.join(tags)}" if tags else "") for why, tags in whys.items()) for b, whys in said.items())

    def beside_copies(self, phone, cells_file, builds, gave_up):
        """The copies to send of a newer release's builds (`builds`: builds_apart's, {build: what is wrong}), less those that
        are left out."""
        rc, out = phone_runner(), []
        tools = side_build_tools(cells_file, phone.dev, beside=True)
        folders = {tool_build(t): rc.side_build(t) for t in tools}
        for name, why in builds.items():
            if name in self.without(cells_file):
                continue
            copy = self.copy(folders[name], phone.mine)._replace(beside=name)
            if why and why != NO_TOOL_THERE:
                self.out[name] = f"on the phone, not as android/engine-pins.json has it, and never written over: {why}"
            elif copy.path in gave_up:
                self.out[name] = "its send did not go through"
            elif copy.local is None:
                if copy.path in self.copies:
                    self.out[name] = f"not on the phone and not to be had here: {copy.said}"
            else:
                # A different list may need another program from this same folder.
                listed = {f"{copy.path}/{n}" for n in rc.side_build_pins(copy.build, self.pins)}
                needed = {t for t in tools if t in phone.builds(cells_file) and tool_build(t) == name}
                if needed & (listed - copy.missing):
                    out.append(copy)
                else:
                    self.left.setdefault(cells_file, {})[name] = f"cannot send {', '.join(sorted(needed))}: {copy.said}"
        return out

    def lacks(self, phone, cells_file, gave_up=()):
        """([BuildCopy] a run needs sent, {tool: words} of those that are there with other files). No file of a build that
        is there is written over: a person decides about it. One whose folder only lacks the tool gets it.
        `gave_up`: paths whose send did not go through."""
        self.dev = phone.dev
        wrong, side_build = phone.builds(cells_file), phone_runner().side_build
        if self.own(cells_file):
            return [], self.own(cells_file)
        if phone.mine:
            self.read.update({t: wrong.get(t) for t in side_build_tools(cells_file, phone.dev)})
        else:       # what is not there shows by name: only what was read in a file is carried over
            wrong = {**wrong, **{t: self.read[t] for t in side_build_tools(cells_file, phone.dev)
                                 if t not in wrong and self.read.get(t) not in (None, "", NO_TOOL_THERE)}}
        wrong, beside = (part.get(cells_file, {}) for part in builds_apart({cells_file: wrong}, phone.dev, sending=True))
        bad = {t: why for t, why in wrong.items() if why not in ("", NO_TOOL_THERE)}
        kept = {side_build(t).path for t in bad}
        builds, copies = {b.path: b for b in map(side_build, (t for t in wrong if t not in bad)) if b.path not in kept}, []
        for b in builds.values():
            listed = phone_runner().side_build_pins(b, self.pins)
            needed = {t for t in wrong if t.startswith(b.path + "/")}
            other = sorted(os.path.basename(t) for t in needed if t[len(b.path) + 1:] not in listed)
            if listed and other:
                copies.append(BuildCopy(b.path, None, 0, f"android/engine-pins.json names no {' and no '.join(other)} of it", b))
                continue
            copy = self.copy(b, phone.mine)
            if copy.local and needed <= copy.missing:
                copy = copy._replace(local=None, bytes=0)
            copies.append(copy)
        return copies + self.beside_copies(phone, cells_file, beside, gave_up), {
            **bad, **{t: why or "another tool of it differs" for t, why in wrong.items() if t not in bad and side_build(t).path in kept}}

    def lost(self, phone, cells_file, gave_up=()):
        """({tool: words} of the tools the phone will not have tonight, the BuildCopies that cannot be sent): those of lacks()
        that are there with other files, and those this host has no copy of or that did not go through (`gave_up`). A newer
        release's are not among them: `out` and `left` have those."""
        copies, wrong = self.lacks(phone, cells_file, gave_up)
        by_path = {c.path: c for c in copies if not c.beside}
        stuck = {}
        for tool in phone.builds(cells_file):
            copy = by_path.get(phone_runner().side_build(tool).path)
            if copy and (not copy.local or copy.path in gave_up or tool in copy.missing):
                wrong[tool] = copy.said
                stuck[copy.path] = copy
        return wrong, list(stuck.values())

    def copy(self, build, held=False):
        """The BuildCopy of a build, found once an evening; nothing is fetched while the phone is `held`."""
        if build.path in self.copies:
            return self.copies[build.path]
        if held:
            return BuildCopy(build.path, None, 0, "not looked for with the phone held", build)
        try:
            got = self._find(build)
        except Exception as e:  # noqa: BLE001 — a build that cannot be had costs its own runs only
            got = BuildCopy(build.path, None, 0, f"{type(e).__name__}: {one_line(str(e), 300)}", build)
        self.copies[build.path] = got
        return got

    def _find(self, build):
        rc, home, said = phone_runner(), os.path.relpath(build.local, ROOT), ""
        if not rc.side_build_pins(build, self.pins):
            return BuildCopy(build.path, None, 0, "android/engine-pins.json has no entry for it", build)
        here = os.path.isdir(build.local)
        if here and (why := rc.side_build_problem(build, self.pins, required=())):
            return BuildCopy(build.path, None, 0, f"{home}: {why}", build)
        missing = rc.missing_programs(build, self.pins) if here else set()
        if not here or missing:
            import side_build_fetch
            shown = sys.stdout

            def pause():
                """Waits while a timing run uses this computer; ends the fetch when one outlasts the evening's sends."""
                timing = adb_throttle.TimingRun(timing_run_file())
                if timing.on():
                    with contextlib.redirect_stdout(shown):
                        log(f"{copy_name(build)}: the fetch of {found.name} waits, a timing run uses this computer")
                while timing.on() and datetime.datetime.now() < self.end:
                    time.sleep(timing.POLL_S)
                if timing.on():
                    raise TimeoutError(f"{found.name} not fetched, a timing run uses this computer")
            try:
                found = side_build_fetch.source(build)
                if found is None:
                    if not here:
                        return BuildCopy(build.path, None, 0, f"not in {home}, and it has no public archive", build)
                elif self.dry:
                    return BuildCopy(build.path, build.local, found.bytes, f"to be fetched: {found.name}, "
                                     + ("its packed size" if found.bytes else "its size is not known before"), build)
                else:
                    pause()
                    with contextlib.redirect_stdout(io.StringIO()):
                        if here:
                            side_build_fetch.fill(build, self.pins, found, pause)
                        else:
                            side_build_fetch.fetch(build, found, lambda b: rc.side_build_problem(b, self.pins), pause)
                    said = f"fetched: {found.name}"
                    log(f"{copy_name(build)}: {said} -> {home}")
            except Exception as exc:
                if not here:
                    raise
                said = one_line(str(exc), 300)
            missing = rc.missing_programs(build, self.pins)
            if missing:
                said = f"{home}: {', '.join(sorted(map(os.path.basename, missing)))} missing. {said}"
            required = None if build.path.startswith(f"{rc.DEV_DIR}/flat/") else ()
            if why := rc.side_build_problem(build, self.pins, required):
                return BuildCopy(build.path, None, 0, f"{home}: {why}", build)
        size = sum(os.path.getsize(c.local) for c in rc.side_build_files(build, self.pins) if c.local)
        return BuildCopy(build.path, build.local, size, said or f"from {home}", build, missing=missing)


def send_bytes(copy):
    """What the send of a model file (run_cell.Copy) or of a side build (BuildCopy) moves."""
    return copy.bytes if isinstance(copy, BuildCopy) else os.path.getsize(copy.local)


def stray_builds(serial, schedule, dev):
    """The folders of side builds on the phone that neither android/engine-pins.json nor a list of the device's weeks
    names (weekly_files: the lists are the same every week). For the log only: nothing here deletes one."""
    rc = phone_runner()
    _, out = sh(adb_cmd(serial, "shell", f"ls -d {ANDROID_DEV_DIR}/engines/* {ANDROID_DEV_DIR}/executorch-* 2>/dev/null"))
    known = {rc.side_build(t).path for f in weekly_files(schedule, dev) for t in side_build_tools(f, dev)}
    pins = rc.load_pins()
    known |= {f"{ANDROID_DEV_DIR}/engines/{label}" for engine in rc.SIDE_DIRS for label in pins.get(engine, {})}
    known |= {f"{ANDROID_DEV_DIR}/executorch-{tag}{b}" for tag in pins.get("executorch", {})
              for b in ("", *("-" + b for b in rc.EXECUTORCH_BACKENDS))}
    return sorted(set(out.split()) - known)


def flat_engines(cells_file, dev):
    """The engines whose build in the phone's own folder a cells file's rows run (flat_build.ENGINES; no engine-build=)."""
    path, key = os.path.join(ROOT, cells_file), device_key_of(dev)
    return {c["runtime"] for c in (load_cells(path) if os.path.isfile(path) else []) if c["platform"] == "android" and not c["exclude"]
            and key not in c["exclude_on"] and not c["opts"].get("engine-build")} & set(flat_build.ENGINES)


def flat_engines_of_week(schedule, dev):
    return set().union(*(flat_engines(f, dev) for f in weekly_files(schedule, dev)))


def flat_builds(serial, schedule, dev):
    """[(engine, what is on the phone, the pin)] of the builds in the phone's own folder that rows of its weekly lists run and that are
    another version than android/engine-pins.json pins, or a version without some of its files ("b1 without its llama-server"); the
    second is None when the phone did not answer."""
    rc, out = phone_runner(), []
    pins = rc.load_pins()
    for engine in sorted(flat_engines_of_week(schedule, dev)):
        tool = flat_build.ENGINES[engine][1]
        try:
            found = rc.observed_engine(tool, pins, serial)[0]
            lacks = flat_build.lacking(flat_build.Phone(rc, serial), engine, found, pins) if found in pins.get(engine, {}) else []
            found += f"{WITHOUT}{', '.join(lacks)}" if lacks else ""
        except (Exception, SystemExit) as e:  # noqa: BLE001 - asked again below
            flat_build.failed(e)
            _, said = sh(adb_cmd(serial, "shell", f"ls {ANDROID_DEV_DIR}/{tool} 2>/dev/null; echo asked"))
            found = "no build" if said.split() == ["asked"] else None
        if found != pins["android_pins"][engine]:
            out.append((engine, found, pins["android_pins"][engine]))
            if " (" in (found or ""):
                log(f"{flat_build.ENGINES[engine][0]} on the phone: {found}")
    return out


WITHOUT = " without its "


def flat_other(found, pin):
    """The phone has another build than the pin's. The pin's without a file is none: whether a row can run without it is for the preflight
    and the runner to say."""
    return bool(found) and found.partition(WITHOUT)[0] != pin


def flat_words(engine, found, pin):
    """One bracket of a ledger line, which the morning check reads: of a build it does not know the runner says the files too, in brackets
    of their own; those stand in the log (flat_builds)."""
    return f"{flat_build.ENGINES[engine][0]}: {(found or 'no answer').partition(' (')[0]} on the phone, {pin} is the pin"


def flat_missing(schedule, dev, files, wrong):
    """{cells file: {the program: what is wrong}} of the runs that cannot be good while the phone's own builds are the ones of `wrong`
    (flat_builds): their own rows run one, or the anchors measured with them do."""
    anchors, out = flat_engines(schedule["anchors"], dev), {}
    for f in files:
        bad = {f"{ANDROID_DEV_DIR}/{flat_build.ENGINES[e][1]}": flat_words(e, found, pin) for e, found, pin in wrong
               if e in anchors | flat_engines(f, dev)}
        if bad:
            out[f] = bad
    return out


def flat_change(schedule, key, dev, engine, found, pin, dry, end, builds):
    """The pinned build of ENGINE whole into the phone's own folder (flat_build.change), in a turn of its own in the phone's line -> ""
    when it is there, else why the phone keeps what it has. A build that lacks files (WITHOUT) gets them first, the one before the pin
    too: only a whole one can be kept."""
    import dashboard_post as post
    rc, serial, name, hold = phone_runner(), dev["serial"], flat_build.ENGINES[engine][0], None
    has, _, lacks = found.partition(WITHOUT)
    try:
        before, _ = flat_build.pinned_before(lambda *a: post.git(ROOT, *a), engine, pin)
        if has not in (before, pin) and has in builds.pins[engine]:
            return f"{before} was pinned before {pin}, and only that one is replaced"
        steps = [(before, has, f"beside what is there of it, which lacks {lacks}")] if lacks else []
        steps += [(before, pin, f"into the place of {before}")] if has != pin else []
        copies = {label: builds.copy(flat_build.build(rc, engine, label)) for _, label, _ in steps}
        for copy in copies.values():
            if copy.local is None:
                return copy.said
        words = " and ".join(f"{name} {label} {where}" for _, label, where in steps)
        size = {label: send_bytes(copy) / 1e9 for label, copy in copies.items()}
        if dry:
            log(f"would put {words} ({sum(size.values()):.2f} GB, {', '.join(c.said for c in copies.values())}) in a turn of its own in the "
                "phone's line [dry-run]")
            return ""
        seconds = sum(size.values()) * 1e9 / send_pace(key)

        def room(gb):
            free, floor = android_free_gb(serial), free_floor_gb(dev) or 0.0
            if free is None or free - 3 * gb < floor:       # the new build twice and the old one once
                raise flat_build.Refused(f"free {'unknown' if free is None else f'{free:.1f} GB'}, and it needs {3 * gb:.1f} GB above "
                                         f"the phone's floor of {floor:.1f} GB")

        def send(build):
            done, text, _ = send_one(hold, dev, Send(None, copies[build.label], size[build.label], size[build.label] * 1e9 / send_pace(key), None), end)
            if not done:
                raise RuntimeError(f"it was not sent ({text})")

        def reset(label):
            if engine == "litert-lm":
                code, said = sh(["bash", os.path.join(ROOT, "android/scripts/deploy_litert_lm_android.sh"), label, serial, "--check",
                                 "--reset-caches"], timeout=900)
                if code != 0:
                    raise RuntimeError(f"the engine caches did not go ({one_line(said, 200)})")
        hold = hold_acquire(schedule, dev, line=line_join(
            schedule, dev, end - datetime.timedelta(seconds=seconds + 300), seconds / 60 + 5,
            f"the sends end by {end:%H:%M}, less {words}, first"))
        for old, label, where in steps:
            flat_build.change(flat_build.Phone(rc, serial), engine, old, label, builds.pins, send, reset, lambda gb=size[label]: room(gb), log)
            log(f"the phone's own {name}: {label} {where}" + ("" if label == has else f"; {old} stays in flat/ until a night has passed with it"))
        return ""
    except (flat_build.Refused, RuntimeError, NoRoom, Busy, OSError, subprocess.SubprocessError) as e:
        return one_line(str(e), 400)
    finally:
        hold_release(hold)


def flat_passed(key, dev, engine, since):
    """A sitting of the phone with rows of ENGINE's own build was measured after `since` (seconds) and admitted."""
    cells = load_session_cells()
    sessions = device_sessions({"devices": {key: dev}}, load_rows(), load_admission(), regression_watch.retake_sitting_dirs(ROOT))[key]
    return any(t.timestamp() > since and engine in flat_engines(cells.get(camp, ""), dev) for t, camp in sessions)


def own_builds(schedule, key, dev, dry, began, t0, end, builds):
    """The phone's own builds become the pinned ones (flat_change) -> those that stay another build, as flat_builds has them: the lists that
    run one are left out tonight, those of a build that only lacks a file are not (first_part_gate reads the same); None while somebody
    else has the phone: reading them takes some of its time. What stays another build is said in the log and in one ledger line. A build
    that could not be read is none of them: its lists stay, and the sitting asks again (first_part_gate)."""
    try:
        check_holds(dev, True)
    except Busy:
        return None
    wrong, left = flat_builds(dev["serial"], schedule, dev), []
    silent = {engine for engine, found, _ in wrong if found is None}
    if silent:
        log(f"WARN the phone did not say which build of its own it has ({', '.join(flat_build.ENGINES[e][0] for e in sorted(silent))}): the sitting asks again")
    for engine, found, pin in wrong:
        if engine in silent:
            continue
        why = flat_change(schedule, key, dev, engine, found, pin, dry, end, builds)
        if why:
            left.append((engine, found, pin, why))
    if left:
        out = flat_missing(schedule, dev, sorted(weekly_files(schedule, dev) - {schedule["anchors"]}), [x[:3] for x in left if flat_other(*x[1:3])])
        said = ("the phone's own builds are not the pinned ones, the next evening step tries again (" + "; ".join(f"{flat_words(*x[:3])}; not changed: {x[3]}" for x in left)
                + f"): left out until they are: {', '.join(os.path.basename(f) for f in out) or 'no list'}; by a person: ./bench setup android --replace")
        log(f"WARN {said} --serial {dev['serial']}")
        if not dry:
            ledger({"started": began, "ended": time.strftime("%F %T"), "device": key, "campaign": "", "verdict": VERDICT_NAME[EXIT_DEVICE],
                    "exit": EXIT_DEVICE, "minutes": round((time.time() - t0) / 60, 1), "attempt": 1, "reason": f"evening step: {said}"})
    if not dry:
        pins = builds.pins["android_pins"]
        for engine in sorted(flat_engines_of_week(schedule, dev) - {x[0] for x in left} - silent):
            try:
                gone = flat_build.tidy(flat_build.Phone(phone_runner(), dev["serial"]), engine, pins[engine],
                                       lambda since, e=engine: flat_passed(key, dev, e, since))
            except (OSError, subprocess.SubprocessError) as e:
                gone = []
                log(f"flat/ on the phone was not looked through ({type(e).__name__}): the next evening does it")
            if gone:
                log(f"flat/ on the phone: {', '.join(gone)} deleted, {pins[engine]} is in place"
                    + (" and a night has passed with it" if any(n != f"{engine}-{pins[engine]}" for n in gone) else ""))
    return [x[:3] for x in left if flat_other(*x[1:3])]


def evening_window(win, now=None):
    """The end (until) of the evening window `win` {"from", "until"} when `now` is inside it, else None (a window
    past midnight wraps)."""
    if not isinstance(win, dict) or not all(isinstance(win.get(k), str) and RELEASE_BY_RE.match(win[k])
                                            for k in ("from", "until")):
        return None
    now = now or datetime.datetime.now()
    a, b = (now.replace(hour=int(win[k][:2]), minute=int(win[k][3:]), second=0, microsecond=0)
            for k in ("from", "until"))
    if a <= b:
        return b if a <= now < b else None
    if now >= a:
        return b + datetime.timedelta(days=1)
    return b if now < b else None


def night_runs(schedule, key, dev, args, start, builds, can=None):
    """Every payload run the phone's own firing has to make from `start` on (its first firing, naive local), in its order
    -> [(Part, seconds, seconds)]: one for each of its retake sittings (retake_sitting goes first), then the runs the week `start`
    falls in still lacks then (week_state: none when it is done, though a sitting by hand would run it all again), less
    those whose side build is not on the phone and cannot be sent (`builds`, NightBuilds; the log names it and the step by
    hand). The first number: a sitting of its own as the firing itself counts it (line_room: pinned_need and GATE_RESERVE_S; no
    send counted, the copies are sent ahead). The second: behind another run of its sitting, without an anchor phase and
    with the wait between two runs. A newer release's lines are in neither, so the night has the files of every list
    it would have them of without such lines, and settles then which lists take theirs along. A retake without its build
    stays, with more of them than a night has: none is expected to run it, and no cleanup takes its copies.
    `can`: plan_left's."""
    at, date = start.astimezone(), start.date().isoformat()
    known = dict(rows=load_rows(), admitted=load_admission(), skip=regression_watch.retake_sitting_dirs(ROOT),
                 session_cells=load_session_cells(), session_gate=load_session_gate())
    sessions = device_sessions({"devices": {key: dev}}, known["rows"], known["admitted"], known["skip"])[key]
    largs = argparse.Namespace(**dict(vars(args), cells=None, one_part=True, skip_tonight=set()))
    info = {"window_halves": True} if dev.get("split") else {}
    sittings = []
    for catalog, entries in ({} if getattr(args, "no_retake", False) else
                             retake_groups(key, dev, write=not args.dry_run, builds=False, due=start)).items():
        made = retake_file(schedule, key, dev, catalog, entries, date)
        if made is not None:
            rargs = argparse.Namespace(**dict(vars(largs), cells=made[0],
                                              profile=regression_watch.profile_plan(dev["platform"], entries)[0]))
            sittings.append((rargs, [Part(made[0], 0.0, "retake" + catalog_suffix(catalog), RETAKE)]))
            largs.skip_tonight = largs.skip_tonight | {made[0]}     # the week's lists are not the first of the night then
    if not week_state(schedule, dev, sessions, known["session_cells"], week_start(at), known["session_gate"])[0]:
        largs.part_entry = sitting_part(schedule, key, dev, largs, now=at, **known)[0]
        largs.week_left = sitting_left(schedule, key, dev, largs, now=at, can=can, **known)
        largs.rerun_files = week_reruns(schedule, key, dev, largs.week_left, date)
        sittings.append((largs, payload_plan(schedule, dev, largs, info)))
    phone, info["side_build_missing"] = PhoneNow(dev), {}
    builds.barred, builds.asked = [], {p.cells: sargs for sargs, plan in sittings for p in plan}
    for p in [p for _, plan in sittings for p in plan]:
        lost, stuck = builds.lost(phone, p.cells)
        if lost:
            whole = nothing_left(p.cells, dev, lost)
            if whole:
                info["side_build_missing"][p.cells] = lost
            own = builds.own(p.cells)       # programs of the phone's own folder, which is no side build
            wrong = {} if own else {t: why for t, why in lost.items() if phone_runner().side_build(t).path not in {c.path for c in stuck}}
            log(f"{p.tag}: not run tonight, nothing sent for it: {', '.join(own.values())}" if own else
                f"{p.tag}: " + ("not run tonight, nothing sent for it: side build " if whole else
                                f"rows left out tonight, the others run ({rows_without_tool(p.cells, dev, lost)}): side build ")
                + "; ".join([f"on the phone, not as android/engine-pins.json has it, and never written over: {builds_words(wrong)}"]
                            * bool(wrong) + [f"not on the phone and not to be had here: "
                                             f"{'; '.join(f'{copy_name(c)}: {c.said}' for c in stuck)}"] * bool(stuck))
                + " (by hand: android/README.md, 'Side builds')")
    out, guessed = [], []
    for sargs, plan in sittings:
        deadline = release_deadline(dev, start)
        s = planned_sitting(schedule, key, dev, sargs, info, deadline, send=False, start=start)
        if deadline is not None and any([make_room(schedule, key, dev, sargs, info, p, deadline, start, spare=hold_eta.GATE_RESERVE_S) for p in plan]):
            s = planned_sitting(schedule, key, dev, sargs, info, deadline, send=False, start=start)
        guessed.append(s.unmeasured())
        builds.resting(info, plan)
        for p in [p for p in plan if p.cells in info.get("long", ())]:
            log(f"{p.tag}: not run tonight, nothing sent for it: {info['long'][p.cells]}")
        order = [(p.cells, p.kind) for p in payload_plan(schedule, dev, sargs, info)]       # as the sitting made of it: "again", "beside_order"
        plan = [p for p in sorted(plan, key=lambda p: order.index((p.cells, p.kind)) if (p.cells, p.kind) in order else -1)
                if p.cells not in info.get("long", ())]
        builds.barred += [(p, 0.0) for p in plan if p.cells in info["side_build_missing"]]
        plan = [p for p in plan if p.kind == RETAKE or p.cells not in info["side_build_missing"]]
        for p in [p for p in plan if p.cells not in info["side_build_missing"]]:
            need, limit = first_need(s, p.cells, profile=getattr(sargs, "profile", False))[1], list_limit(dev, p, plan)
            if limit < LIMIT_SHARE * need:
                log(f"{p.tag}: its time limit of {hold_eta.fmt_span(limit)} is short for a run of ~{hold_eta.fmt_span(need)}: "
                    "it may be cut before its end (timeout_hours in ops/dashboard-v1/schedule.json)")
        wait = hold_eta.CAP_WAIT_S if dev["platform"] == "android" else 0.0

        def timed(s=s, sargs=sargs, plan=plan, before=tuple(out)):
            made = []
            for p in plan:
                anchor, need = (first_need if p.kind == RETAKE else pinned_need)(s, p.cells, profile=getattr(sargs, "profile", False))
                made.append((p, 7 * 86400.0, 7 * 86400.0) if p.cells in info["side_build_missing"] else
                            (p, anchor + need + hold_eta.GATE_RESERVE_S, need + wait + hold_eta.GATE_RESERVE_S))
            return [*before, *made]
        out = timed()

        def replanned(gone, used=0.0, s=s, sargs=sargs, plan=plan, timed=timed):
            """`used`: the seconds a sitting before the week's takes of this night."""
            deadline, night = release_deadline(dev, start), whole_night(schedule, key, dev, s)
            beside_rotation(schedule, key, dev, sargs, info, [s], None if night is None else night + hold_eta.GATE_RESERVE_S,
                            None if deadline is None else (deadline - start).total_seconds() - used - s.start_length(s.stages[0]), deadline, ran=False, gone=gone)
            builds.resting(info, plan)
            return timed()
        builds.replan = replanned
    builds.usual = bool(info.get("beside_order"))
    if guessed and all(guessed):
        log(f"{key}: {guessed[0]}")
    return out


OWN_SITTINGS = RETAKE, FIRST, REPEAT, GAP



def goes_on(p, before):
    """Whether the run `p` goes on in the sitting of the run `before` it (None: there is none), with that one's anchor phase: the
    week's runs do; a retake, a first night, a repeat and an open cell's run are sittings of their own."""
    return before is not None and not {p.kind, before.kind} & set(OWN_SITTINGS)


def night_seconds(runs, plan):
    """What the runs of `plan` (night_plan) take one after the other, by `runs` (night_runs)."""
    times, out, last = {p: t for p, *t in runs}, 0.0, None
    for p in plan:
        alone, *behind = times[p]
        out, last = out + (behind[0] if behind and goes_on(p, last) else alone), p
    return out


def night_plan(runs, dev, start, without=(), passed=None):
    """The runs of `runs` (night_runs) the firing is expected to make tonight -> [Part], in order: each that ends by the
    release_by after `start`, behind those before it. A run that cannot run tonight (`without`: cells files) or would end too
    late (`passed` gets it) is passed over, as the firing does it, and its hours go to the next ones. It keeps its place in the
    week, so it is before them in the next night. A sitting has one anchor phase (goes_on)."""
    deadline, runs = release_deadline(dev, start), [run for run in runs if run[0].cells not in without]
    (made,), late = hold_eta.fill(run_times(runs), [None if deadline is None else (deadline - start).total_seconds()])
    if passed is not None:
        passed += [runs[n][0] for n in late]
    return [runs[n][0] for n in made]


def run_times(runs):
    """`runs` (night_runs) as hold_eta.fill takes them: what is a sitting of its own (goes_on), and so is a run without a second number."""
    return [(alone, behind[0] if behind else alone, p.kind in OWN_SITTINGS) for p, alone, *behind in runs]


def day_plan(runs, plan, windows, without=(), later=()):
    """The runs of `runs` (night_runs) that the phone's hours by day (`windows`: day_windows of the day after) are expected
    to take once the night has made `plan` (night_plan) -> [Part], in order. `without`: as night_plan. Retakes, a new version's
    first night, repeats and the runs of the page's open cells (GAP) are the nights' own. As at night the runs of one set
    have one anchor phase, so only the first of these hours counts its time alone, and one that would end after the hours is
    passed over for a shorter one behind it. Hours that are kept back take
    none unless the week needs them (kept_back_needed; `later`: what it has after that day, later_rooms)."""
    made = {p.cells for p in plan} | set(without)
    rest = [run for run in runs if run[0].kind not in OWN_SITTINGS and run[0].cells not in made]
    if not kept_back_needed(run_times(rest), windows, later):
        windows = [w for w in windows if not any(w[3:])]
    turns, _ = hold_eta.fill(run_times(rest), [(until - t).total_seconds() for t, until, *_ in windows])
    return [rest[n][0] for some in turns for n in some]


def week_files(schedule, key, dev, start, can=None, usual=False):
    """(done, left) of the week `start` falls in: the cells files with their admitted session, and the others in the
    order the phone's sittings make them (plan_left, with its `can`). With `usual`, no list goes first for a release."""
    sessions = device_sessions({"devices": {key: dev}}, load_rows(), load_admission(),
                               regression_watch.retake_sitting_dirs(ROOT))[key]
    left = plan_left(schedule, dev, sessions, load_session_cells(), week_start(start.astimezone()), load_session_gate(),
                     now=start.astimezone(), can=can)
    done = week_done(schedule, dev, left)
    order = [*(left.get("halves") or (left["set"] if isinstance(left["set"], list) else [])), *left["extras"]]
    rest = [h["cells"] for h in dev.get("split") or []] + [e["cells"] for e in dashboard_plan.plan_entries(dev)]
    # the halves in front of the extra files, as phase_b_plan has them
    halves = {h["cells"] for h in dev.get("split") or []}
    files = sorted(dict.fromkeys(order + rest), key=lambda f: f not in halves)
    return done, first_of_week([f for f in files if f not in done], None if usual else left)


def evening_spare(dev, week, plan):
    """The models whose copies the evening step may delete to make room for the runs of the coming night (`plan`,
    night_plan), as sets in the order they go (copies_for_room): first those of the runs that have their admitted session
    of the week (`week`: week_files), less those a run left of that week needs; then those of the runs left that are not
    expected tonight, the last of the week's order first, each less those an earlier one needs too. The second kind is
    sent again on a later evening. Without it a phone whose space last week's runs still fill would take no file at all.
    Only files of the phone's weekly runs are named: nothing another process put on the phone goes."""
    done, order = week
    out = [models_of(done, dev) - models_of(order, dev)]
    tonight = {p.cells for p in plan}
    for i in range(len(order) - 1, -1, -1):
        if order[i] not in tonight:
            out.append(android_models_of(order[i], dev) - models_of(order[:i], dev))
    return out


def evening_next(schedule, key, dev, runs, week, builds, phone, start, end, sent=(), gave_up=(), now=None, roomed=(),
                 by_day=(), later=()):
    """(Send or None, {tag: words}, the runs expected tonight, stuck): the file the evening step sends next, as the phone
    reads now, and why a run of the night (`runs`, night_runs) gets none. `stuck`: {Part: (GB free, GB free it needs)} of
    the runs without room that would have none with the copies of every other weekly run gone either (the second number
    counts them as gone), so that no later evening helps: a person makes the room. It is asked before a turn in the
    phone's line and again with the phone held: only the second answer is sent. A side build the run launches (`builds`,
    NightBuilds) counts as one file and goes first; before it the anchors' own files. The first file missing of the first
    run that could then run tonight whole:
    - a build that only a newer release's rows launch goes after the run's own files; it, or the caches of those rows, that
      would fail one of the points below is left out and the run is asked again without it (`builds`.leave); where a list
      after it would have no room, it is left out too, of the last of the runs before that list first (not when the list has
      none without all of them either);
    - a list of rows that are measured again goes without the copies that fail one of them, as long as a due row stays (step_aside); a copy
      for nothing but what only came along goes after the files of all others, and not at all when one of them has no room then (make_way);
    - none of the files it lacks was given up this evening; one this host has no copy of (nothing is downloaded) keeps
      only its own rows out (host_lacks), a run of which nothing is left gets none;
    - all of them would be over by `end`;
    - the phone keeps its free-space floor with all that this run and the runs before it still add (part_takes: their
      caches too, also where every copy is there already; of the runs before it less what goes when they end,
      builds_that_go), where that is needed after some other copies are gone
      (evening_spare; `week`: week_files, None: none goes): the file's `drops`, none when they are not enough, and never a
      copy that a run of the night or a pending retake needs, tonight's or not.
    A run that fails one of these cannot run tonight: its hours go to the next ones (night_plan), and all is asked again
    without it. A run whose copies are all there and that lacks room for what it writes beside them gets a Send with no
    file (`copy` None), its `drops` alone, once (`roomed`: each tag with the entries already tried for it). `sent`: the paths taken as sent (a
    dry run's). `by_day` (day_windows, given once the night lacks nothing more) and `later` (later_rooms): the runs of the
    next day's hours (day_plan) come after the night's, each only with the room left free that all of the night's still take;
    for one of the night's their copies may go. Last come the night's gap runs (GAP), with the room left free that all of
    these take; what is there for them goes for any of these."""
    now = now or datetime.datetime.now()
    words, out, stuck_runs, dfloor = {}, set(), {}, free_floor_gb(dev)
    own_lines = {}      # the list's own releases before it tried to fit without them
    way = {}        # {the list that had too little room: [(another list, its text before it made way)]}
    held = [schedule["anchors"], *(p.cells for p, *_ in runs if p.kind == RETAKE)]
    asked = set()
    while True:
        if builds.replan is not None and out != asked:
            # it knows the week's runs: a first night stays before them, the repeat and the gap runs behind
            before = [r for r in runs if r[0].kind == FIRST]
            runs = before + builds.replan(out, sum(r[1] for r in before)) + [r for r in runs if r[0].kind in (REPEAT, GAP)]
            asked = set(out)
        nights, reserved, counted, last = night_plan(runs, dev, start, out), 0.0, set(), None
        week_runs = [p for p in nights if p.kind != GAP]
        plan = week_runs + day_plan(runs, nights, by_day, out, later) + [p for p in nights if p.kind == GAP]
        keep, spare = models_of(held + [p.cells for p in week_runs], dev), evening_spare(dev, week, nights) if week else []
        for p in plan:
            if p not in week_runs:
                own = [q.cells for q in plan if q.kind != GAP or p.kind == GAP]     # a gap run's copies go for a list by day too
                keep, spare = models_of(held + own, dev), evening_spare(dev, week, plan) if week else []
            lacks = phone.lacks(p.cells)
            if lacks is None:
                words[p.tag] = "the phone's model files could not be read: nothing sent for it"
                continue
            lost, stuck = builds.lost(phone, p.cells, gave_up)
            if nothing_left(p.cells, dev, lost):
                own = {t: why for t, why in lost.items() if os.path.dirname(t) == ANDROID_DEV_DIR}
                wrong = {t: why for t, why in lost.items() if t not in own and phone_runner().side_build(t).path not in {c.path for c in stuck}}
                failed = [copy_name(c) for c in stuck if c.local]
                words[p.tag] = (
                    f"nothing sent for it: {', '.join(own.values())}" if own else
                    "nothing sent for it: its side build on the phone is not as android/engine-pins.json has "
                    f"it and is never written over, its list is skipped: {builds_words(wrong)}" if wrong else
                    f"not sent ahead any more this evening: {', '.join(failed)} did not go through" if failed else
                    f"not sent ahead: side build {'; '.join(f'{copy_name(c)}: {c.said}' for c in stuck)}")
                out.add(p.cells)
                break
            why = builds.pairs_lost(p.cells, dev) if p.kind in (FIRST, REPEAT) or one_version(p.cells) else ""
            if why:
                words[p.tag] = f"not sent ahead: {why}"
                out.add(p.cells)
                break
            engines = [c for c in builds.lacks(phone, p.cells, gave_up)[0] if c.local and c.path not in gave_up]
            # the anchors' files go first: no run starts without them (send_block), and no list of the night need name them
            named = {c.path for c, _ in lacks} | set(sent)
            first = [(c, s) for c, s in phone.lacks(schedule["anchors"]) or [] if c.local and c.path not in named]
            lacks = first + [(c, s) for c, s in [(c, "") for c in engines if not c.beside] + lacks
                             + [(c, "") for c in engines if c.beside] if c.path not in sent]
            if any(not c.local for c, _ in lacks):
                names, rest = host_lacks(p.cells, dev)
                if not rest:
                    words[p.tag] = f"not sent ahead: {host_lacks_words(names, rest)}"
                    out.add(p.cells)
                    break
                lacks = [(c, s) for c, s in lacks if c.local]
            late = set().union(*only_came(p.cells, dev))
            lacks.sort(key=lambda x: x[0].path in late)
            stuck = [copy_name(c) for c, _ in lacks if c.path in gave_up]
            if stuck and step_aside(p.cells, dev, phone, "its copy did not go through this evening", gave_up):
                break
            if stuck:
                words[p.tag] = f"not sent ahead any more this evening: {', '.join(stuck)} did not go through"
                out.add(p.cells)
                break
            out_of_it = builds.without(p.cells)
            _, adds, figures = part_takes(schedule, dev, p, phone, out_of_it)
            goes = adds - part_takes(schedule, dev, p, phone, out_of_it | builds_that_go(schedule, dev, p.cells))[1]
            adds += sum(send_bytes(c) for c, _ in first) / 1e9
            engines = {c.path: send_bytes(c) / 1e9 for c in engines if c.path not in counted}
            if engines:
                adds += sum(engines.values())
                figures += f", and {sum(engines.values()):.2f} GB of side builds"
            # what the run needs whatever the floor is; a phone with no floor of its own is held to that
            short = float("inf") if phone.free is None else reserved + adds + (dfloor or 0.0) - phone.free
            drops = []
            weekly = week and p.kind in (HALF, EXTRA, WHOLE, RERUN)
            if 0 < short < float("inf"):
                # An interrupted run may have left its weight caches even for a model whose pinned copy stays tonight.
                if weekly and any("@" in n for n in phone.sizes):
                    files = weekly_files(schedule, dev) | {q.cells for q, *_ in runs}
                    only = {f"{m}@{b}" for m, b in side_caches(files, dev, True) - side_caches(files, dev, False)}
                    caches = [n for n in phone.sizes if of_models(n, only)]
                    if caches and (p.tag, tuple(caches)) not in roomed:
                        return Send(p, None, 0.0, 0.0, end, caches), words, nights, stuck_runs
                # what came with a repeat goes first, as if it had never come; nothing else goes for a repeat, and for a gap
                # run no copy that a run of this week still needs, tonight's or not
                drops = repeat_moved.leftovers(sys.modules[__name__], key, phone.sizes, keep) if p.kind != GAP else []
                rest = short - sum(phone.sizes[n] for n in drops)
                if rest > 0 and p.kind != REPEAT:
                    drops += copies_for_room({n: gb for n, gb in phone.sizes.items() if n not in drops}, rest,
                                             spare[:1] if p.kind == GAP else spare, keep)
            gone = sum(phone.sizes[n] for n in drops)
            if not lacks and drops and gone >= short and (p.tag, tuple(drops)) not in roomed:
                return Send(p, None, 0.0, 0.0, end, drops), words, nights, stuck_runs
            if short > gone and (phone.free is not None or lacks and dfloor is not None):
                # what only came along in the other lists makes way, the last one's first, one model file after the other: in the
                # lists before it, and in those after it where the copy is on the phone already
                q, copies = next(((q, k) for q in reversed(plan) if q != p for k in only_came(q.cells, dev)
                                  if q in plan[:plan.index(p)] or not k & {c.path for c, _ in phone.lacks(q.cells) or []}), (None, None))
                if q is not None and p.kind not in (GAP, REPEAT):
                    with open(os.path.join(ROOT, q.cells), encoding="utf-8") as fh:
                        way.setdefault(p.cells, []).append((q.cells, fh.read()))
                    step_aside(q.cells, dev, phone, f"no room on the phone for it beside {p.tag}", copies)
                    break
                own_lines.setdefault(p.cells, builds.left.get(p.cells, {}).copy())
                if p.kind not in (FIRST, REPEAT) and builds.leave(p.cells, dev, "no room for it and its weight caches"
                                + ("" if phone.free is None else f" ({gb_short(short - gone)} GB too little)")):
                    break
                if step_aside(p.cells, dev, phone, "no room on the phone for all of its set"):
                    break
                # before a list of the week stays without its files, a newer release in the runs before it gives up its own; not that of a
                # first night or a repeat, which are nothing without it: the list behind them waits for another night. Nor does one of
                # these take it from a list
                for_it = f"no room for {p.tag} beside it and its weight caches"
                if p.kind not in (GAP, FIRST, REPEAT) and any(builds.leave(q.cells, dev, for_it) for q in reversed(plan[:plan.index(p)])
                                                              if q.kind not in (FIRST, REPEAT)):
                    break
                if weekly:
                    folder = builds.release_space(schedule, dev, runs, phone, short - gone)
                    if folder:
                        return Send(p, None, 0.0, 0.0, end, folder=folder), words, nights, stuck_runs
                builds.give_back(for_it)        # all of it was too little for the list
                builds.left[p.cells] = own_lines.pop(p.cells)
                for f, text in reversed(way.pop(p.cells, ())):       # it did not help
                    side_by_side.leave_out(os.path.join(ROOT, f), text, {})
                    phone.forget(f)
                words[p.tag] = (("not sent ahead" if lacks else "every copy on the phone, but too little room")
                                + f": free {'unknown' if phone.free is None else f'{phone.free:.1f} GB'}"
                                + (f" + {gone:.1f} GB of other weekly runs' copies" if drops else "")
                                + f" less {reserved:.1f} GB for the runs before it less up to {adds:.1f} GB for it "
                                + f"({figures}) " + ("is too little" if dfloor is None else "would fall below the phone's "
                                                     f"floor {dev['free_floor_gib']:g} GiB = {dfloor:.1f} GB"))
                if phone.free is not None and p.kind not in (GAP, REPEAT):
                    others = copies_for_room(phone.sizes, float("inf"), [models_of(weekly_files(schedule, dev), dev)],
                                             models_of(held + [p.cells], dev))
                    lacking = adds + (dfloor or 0.0) - phone.free - sum(phone.sizes[n] for n in others)
                    if lacking > 0 and p in nights:
                        stuck_runs[p] = (phone.free, phone.free + lacking)
                        words[p.tag] += f"; {lacking:.1f} GB too little with every other weekly run's copies gone"
                out.add(p.cells)
                break
            seconds = [send_bytes(c) / send_pace(key) for c, _ in lacks]
            if lacks and now + datetime.timedelta(seconds=sum(seconds)) > end:
                if p.kind not in (FIRST, REPEAT) and any(getattr(c, "beside", "") for c, _ in lacks) and builds.leave(
                        p.cells, dev, "no time left for it"):
                    break
                if step_aside(p.cells, dev, phone, f"no time left to send it before {end:%H:%M}"):
                    break
                words[p.tag] = (f"not sent ahead: its {len(lacks)} files (~{hold_eta.fmt_span(sum(seconds))}) would end "
                                f"past {end:%H:%M}")
                out.add(p.cells)
                break
            reserved += adds - goes
            counted |= engines.keys()
            if lacks:
                copy = lacks[0][0]
                send = Send(p, copy, send_bytes(copy) / 1e9, send_bytes(copy) / send_pace(key),
                            end - datetime.timedelta(seconds=sum(seconds)), drops)
                if copy.path not in late:
                    return send, words, nights, stuck_runs
                last = last or send         # what is due in the lists after it goes first
                words[p.tag] = f"{copy_name(copy)}, which only comes along, goes after the files of the others"
                continue
            words[p.tag] = "every copy on the phone"
            if lost:
                words[p.tag] += f"; rows left out, side build not to be had tonight: {rows_without_tool(p.cells, dev, lost)}"
            if any(t not in builds.read and t not in phone.builds(p.cells) for t in side_build_tools(p.cells, dev)):
                words[p.tag] += "; its side build is there by name, its files are read before the run"
        else:
            return last, words, nights, stuck_runs


# the own time of one send, its wait for a timing run left out: past it the send is taken as stuck. What the runner gives
# a push and the phone's hash of it by themselves (run_cell.push_verified, device_sha256: 1800 s and 900 s)
SEND_TIME_S = 2700


class SendStuck(Exception):
    """A send that is not over after SEND_TIME_S of its own time."""


class SendTime:
    """run_on_phone's look at a send while it runs: SendStuck when it has used SEND_TIME_S of its own time, the time a
    timing run on this computer held it back (sends_paused) not counted. The one limit of a send that does not get on:
    the runner's push counts none while the job names its end (push_by), since a pause looks like a dead phone there."""

    def __init__(self):
        self.start, self.before = time.monotonic(), sends_paused()

    def paused(self):
        return sends_paused() - self.before

    def update(self):
        if time.monotonic() - self.start - self.paused() > SEND_TIME_S:
            raise SendStuck(f"not over after {hold_eta.fmt_span(SEND_TIME_S)} of its own time: stopped")


def send_first(hold, dev, phone, cells_file, env, seconds, latest_start=None):
    """Send the missing model files before a run with a latest start or one that may still be going when the no-send
    window opens (`seconds`: the longest it may take). Each send ends by the earlier of those times. Return whether the
    run needed files sent now. Files that could not be sent are left to the runner if the run still starts."""
    now = datetime.datetime.now()
    start = no_send_start(now)
    crosses_window = start is not None and now + datetime.timedelta(seconds=seconds) > start
    if no_send_until(now) is not None or (latest_start is None and not crosses_window):
        return False
    end = start if latest_start is None else min(latest_start, start or latest_start)
    if latest_start is not None:
        env = dict(env, **{RELEASE_BY: str(end.timestamp())})   # the wait for this host's measurement window
    why = f", which may still be going at {start:%H:%M}, when the no-send window opens" if crosses_window else ""
    left = ": left to the runner" if latest_start is None else ""
    lacks = phone.lacks(cells_file) or []
    for copy, _ in lacks:
        if latest_start is not None and datetime.datetime.now() >= end:
            break
        done, text = (send_one(hold, dev, Send(None, copy, 0.0, 0.0, end), end, env)[:2] if copy.local
                      else (False, "no copy on this host yet"))
        log(f"{copy_name(copy)}: " + (f"sent before the run{why}" if done else f"not sent before the run ({text}){left}"))
    return bool(lacks)


def send_one(hold, dev, send, end, env=None):
    """Send one file under `hold`, over by `end` whatever happens -> (sent, the child's last words, the seconds it waited
    for a timing run on this computer). The runner's own guards hold too (the no-send window, BENCH_SEND_BY: a push still
    running then is stopped, a paused one like any other). `env`: a sitting's own settings for its runner."""
    env = dict(os.environ, **(env or {}), BENCH_SEND_BY=f"{end.timestamp():.0f}")
    if NO_SEND:
        env["BENCH_NO_SEND_WINDOW"] = f"{NO_SEND[0]}-{NO_SEND[1]}"
    here = os.path.dirname(os.path.abspath(__file__))
    what = ([SEND_ONE, send.copy.local, send.copy.path, dev["serial"], send.copy.sha or ""]
            if not isinstance(send.copy, BuildCopy) else [SEND_BUILD, *send.copy.build, dev["serial"]])
    cmd = [PY, "-c", what[0], os.path.join(os.path.dirname(here), "android", "bench"), here, *what[1:]]
    spent = SendTime()
    with tempfile.TemporaryFile("w+", errors="replace") as out:
        try:
            rc = run_on_phone(hold or PhoneHold(None, None), cmd, env, watch=spent, out=out,
                              timeout=max((end - datetime.datetime.now()).total_seconds(), 0.0) + LINE_GRACE_S)
        except SendStuck as e:
            return False, str(e), spent.paused()
        out.seek(0)
        said = out.read()
    return rc == 0 and "SENT" in said.split(), f"exit {rc}: {one_line(said, 300)}", spent.paused()


def save_sent_ahead(key, data):
    path = sent_ahead_path(key)
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=1)
    os.replace(tmp, path)


PUBLIC_FILES_S = 240        # for all questions of one evening
PUBLIC_FILES = """import sys
sys.path.insert(0, sys.argv[1] + "/scripts")
import public_files
public_files.TABLE = sys.argv[2]
sys.exit(public_files.main(["--refresh"]))
"""


def public_files_waiting():
    """The lines of logs/dashboard-job/public-files.tsv (ask_public_files) for files that the table in git has no line for. A line of git's stands for one that waits
    when it has its sha256, one of the names of its record (run_as; the script refuses a table that has a name twice), or its name in its repository ("-": in none, and the name alone says nothing)."""
    table, copy = ([ln.split("\t") for ln in read_lines(os.path.join(*x))] for x in ((ROOT, "models", "public-files.tsv"), (LOG_DIR, "public-files.tsv")))
    names = lambda x: set(x[6].split(", ")) - {"-"} if len(x) > 6 else set()        # noqa: E731
    sums, files, records = {x[0] for x in table} - {"-"}, {tuple(x[:3]) for x in table if x[2:3] != ["-"]}, set().union(*map(names, table))
    return ["\t".join(x) for x in copy if x[0] not in sums and tuple(x[:3]) not in files and not names(x) & records]


def ask_public_files(limit=PUBLIC_FILES_S):
    """Once a day, behind an evening step: where can the files behind the newest numbers be fetched? scripts/public_files.py asks the Hugging Face Hub, where
    this checkout has it. Its table is in git, and a night's commit holds records and the summary alone: it works on a copy, logs/dashboard-job/public-files.tsv,
    and what is new waits there for a commit of its own. It holds nothing up: no answer in `limit` seconds, a timing run on this computer or any fault is a line
    in the log, what had come by then stays, and the next phone's evening step asks for the rest."""
    copy = os.path.join(LOG_DIR, "public-files.tsv")
    new = f"{copy}.{os.getpid()}"       # the phones' evening steps begin in the same minute
    try:
        if not os.path.exists(os.path.join(ROOT, "scripts", "public_files.py")) or (
                os.path.exists(copy) and datetime.date.fromtimestamp(os.path.getmtime(copy)) == datetime.date.today()):
            return
        if timing_run_file() and adb_throttle.TimingRun(timing_run_file()).on():
            log("where the model files can be fetched is not asked now: a timing run uses this computer; the next evening step asks")
            return
        with open(os.path.join(ROOT, "models", "public-files.tsv"), encoding="utf-8") as fh:
            text = fh.read()
        with open(new, "w", encoding="utf-8") as fh:
            fh.write(text + "".join(f"{ln}\n" for ln in public_files_waiting()))
        why = said = ""
        try:
            r = subprocess.run([sys.executable, "-c", PUBLIC_FILES, ROOT, new], cwd=ROOT, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=limit)
            said = one_line(r.stdout, 300).replace(os.path.basename(new), os.path.basename(copy))
            why = "" if not r.returncode else one_line((r.stderr or r.stdout).strip().rpartition("\n")[2], 200) or f"exit {r.returncode}"
        except subprocess.TimeoutExpired:
            why = f"no answer in {limit} s"
        with open(new, encoding="utf-8") as fh:
            text = fh.read()
        if text.endswith("\n") and len({ln.count("\t") for ln in text.splitlines()}) == 1:       # not cut in the middle of a line
            os.utime(new, (0, 0) if why else None)
            os.replace(new, copy)
        n = len(public_files_waiting())
        log((f"WARN where the model files can be fetched was not asked to the end ({why}); the next evening step asks again" if why else
             f"where the model files can be fetched: {said}")
            + (f"; {n} new line{' waits' if n == 1 else 's wait'} in logs/dashboard-job/public-files.tsv for a commit of {'its' if n == 1 else 'their'} own" if n else ""))
    except Exception as e:  # noqa: BLE001 - the evening step is done, and nothing here is worth its exit code
        log(f"WARN where the model files can be fetched was not asked ({type(e).__name__}: {one_line(str(e), 200)}); the next evening step asks again")
    finally:
        if os.path.exists(new):
            os.remove(new)


def evening_send(schedule, args):
    """The evening step of a phone's own firing (`auto --only <key> --evening-send`, §13) -> exit code. Inside
    schedule.json evening_send it sends the side builds and the model files the runs expected tonight (night_runs,
    night_plan) do not find on the phone, in their order (evening_next): each in a turn of its own in the phone's line
    (line_join: the keeper at the bench rank, the phone given back after the file, so short checks get in between), under
    the send limit (the proxy, use_adb_server). What is on the phone for tonight goes into
    logs/dashboard-job/sent-ahead-<key>.json for the night (no cleanup takes it: kept_models), and so do the runs that no
    evening will have room for (evening_next `stuck`), which get a DEVICE line in the ledger too; a phone on which the night
    would then measure nothing gets one as well, and a person is called (nothing_tonight). Its log:
    logs/dashboard-job/<date>-<key>-evening.log. Exit 0 (sent, or nothing to send), 3 (the phone busy, or the line left no
    turn), 5 (the phone not ready)."""
    key, dry = args.only, args.dry_run
    dev = schedule["devices"][key]
    open_log(f"{key}-evening")
    now = datetime.datetime.now()
    end = evening_window(schedule.get("evening_send"), now)
    log(f"evening send {key} ({dev['display']})" + (" [dry-run]" if dry else ""))
    if dev.get("platform") not in FIRING_PLATFORMS:
        log("the job sends this device no model file: nothing to do")
        return EXIT_OK
    by_hand = getattr(args, "part", None) is not None     # an iPhone's part by hand: at any hour
    if end is None and not dry and not by_hand:
        log(f"outside the evening window {schedule.get('evening_send')}: nothing sent")
        return EXIT_OK
    end = end or now + datetime.timedelta(hours=6 if by_hand else 1)
    end = min(end, no_send_start(now) or end)
    first = next_firing(slot_times(schedule, key) or slot_times(schedule), now.astimezone())
    start = first.replace(tzinfo=None) if first is not None else now
    args.older_schedule = schedule
    schedule = schedule_at(schedule, start)
    dev = schedule["devices"][key]
    poll = float(schedule.get("retry", {}).get("busy_poll_minutes", 15)) * 60
    other = None if dry else device_lock(key)
    while other:
        # this step starts once an evening: it waits for the end of a sitting by hand
        left = (end - datetime.datetime.now()).total_seconds()
        if left <= 0:
            log(f"a dashboard sitting still runs on {key} (pid {other}) at {end:%H:%M}: nothing sent")
            return EXIT_BUSY
        log(f"a dashboard sitting runs on {key} (pid {other}): looking again in {min(poll, left) / 60:.0f} min")
        time.sleep(min(poll, left))
        other = device_lock(key)
    try:
        if not dry:
            try:
                note_evening(schedule, key)
            except Exception as e:  # noqa: BLE001 - without its note the night goes to origin/main, as before
                log(f"WARN what this evening made ready was not noted ({type(e).__name__}: {one_line(str(e), 200)})")
        with stoppable(not dry):
            return (iphone_evening if dev["platform"] == "iphone" else evening_turns)(schedule, key, dev, args, start, end)
    finally:
        if not dry:
            _unlock(f".job.lock.{key}")


def night_cannot(schedule, key, dev, runs, start, end, dry):
    """Of the lists that a newer release would have to wait for (release_turn "waits"), those that could not run in the night from
    `start` on, were it all theirs (`runs`: night_runs): no night holds them, their side build is not to be had, or evening_next says
    that their files or their room are not. The release does not wait for these, and the night reads the same answer (night_list)."""
    waits = release_turn(schedule, key, dev, start.astimezone(), can=lambda f: True).waits
    alone, phone, week, out = {r[0].cells: r for r in runs}, PhoneNow(dev), week_files(schedule, key, dev, start) if waits else None, []
    for f in waits:
        builds = NightBuilds(dry, end, beside_out_before(key, start))
        if f not in alone or f not in {p.cells for p in evening_next(schedule, key, dev, [alone[f]], week, builds, phone, start, end)[2]}:
            out.append(f)
    return out


# the ledger's words for a phone on which the coming night would measure nothing; scripts/night_report.py makes a finding of them
NOTHING_TONIGHT = "nothing would start on the phone tonight"
NOT_LISTED = "adb does not list it as ready"        # one cause, whatever adb says of the phone at each look


def phone_back(serial, end, poll, tell):
    """Wait until adb lists the phone as ready, until `end` at the latest -> whether it does. `tell` gets the words at the
    second look that does not find it: at the first one the phone may be starting again."""
    looks = 0
    while True:
        state = android_state(serial)
        if state == "device":
            if looks:
                log(f"adb lists {serial} again")
            return True
        left = (end - datetime.datetime.now()).total_seconds()
        if left <= 0:
            return False
        looks += 1
        if looks == 2:
            tell(NOT_LISTED)
        log(f"{serial} not ready (adb state {state!r}): looking again in {min(poll, left) / 60:.0f} min")
        time.sleep(min(poll, left))


def nothing_tonight(schedule, key, dev, args, runs, start, builds, short=()):
    """Why the firing at `start` would measure nothing on the phone as it is now, or None: none of the night's runs (`runs`,
    night_runs) that fit into it could start, nor one that night_runs left out for its side build. Whether a run could is the
    firing's own answer (state_or_alone); the words are these, with no ";" in them (scripts/night_report.py reads up to one).
    With no such run: None. `short`: the cells files of the runs that no evening has room for."""
    phone, whys, info = PhoneNow(dev), {}, {"window_halves": True} if dev.get("split") else {}
    fit = [p for p, *hours in [*runs, *builds.barred] if night_plan([(p, *hours)], dev, start)]

    def lacks(cells_file):
        files = phone.lacks(cells_file) or []
        return ", ".join(f"{what}: {', '.join(names)}" for what, names in (
            ("model files not on the phone", [copy_name(c) for c, _ in files if c.local]),
            ("model files this computer has no copy of", [copy_name(c) for c, _ in files if not c.local])) if names)
    why = fit and (flat_server_missing(dev["serial"], [schedule["anchors"], *(p.cells for p in fit)], dev)
                   or send_block(key, phone, schedule["anchors"], start) and lacks(schedule["anchors"]))
    if why:
        return why
    week = argparse.Namespace(**dict(vars(args), cells=None, skip_tonight=set(), part_entry=None, week_left=None, rerun_files={}))
    for i, p in enumerate(fit):
        # what is not there shows by name; that a tool there is another one was read with the phone held (NightBuilds.lacks)
        wrong = {**phone.builds(p.cells), **{t: builds.read[t] for t in side_build_tools(p.cells, dev)
                                             if builds.read.get(t) not in (None, "", NO_TOOL_THERE)}}
        gone = builds_apart({p.cells: wrong}, dev)[0]
        if builds.own(p.cells):         # the phone's own builds: no run of theirs starts, whatever its side builds are
            gone = {p.cells: builds.own(p.cells)}
        st = state_or_alone(schedule, key, dev, builds.asked.get(p.cells, week), {**info, "side_build_missing": gone}, p, fit[i + 1:],
                            phone, start)
        if st.word == RUNS:
            return None
        why = ("no room on the phone" if p.cells in short or st.word in (NO_SPACE, UNDER_FLOOR) else
               own_build_words(gone.get(p.cells)).replace(";", ",") or
               "side build not on the phone as android/engine-pins.json has it: " + ", ".join(dict.fromkeys(map(tool_build, gone[p.cells])))
               if st.word == NO_BUILD else lacks(p.cells) or st.why.replace(";", ","))
        whys.setdefault(why, []).append(p.tag)
    return " | ".join(f"{why} ({', '.join(tags)})" for why, tags in whys.items()) or None


def call_person(text):
    """The call-out of the morning check (LOCAL_PATHS "morning_call" gets the text on its standard input) -> words for the log."""
    cmd = local_path("morning_call")
    if not cmd:
        return "nobody was called (no morning_call in ops/local-paths.json)"
    try:
        done = subprocess.run(["/bin/sh", "-c", cmd], input=text, text=True, capture_output=True, timeout=20)
    except (OSError, subprocess.SubprocessError) as e:
        return f"the call-out command did not end: {type(e).__name__}"
    return f"a person was called (exit {done.returncode})"


def evening_turns(schedule, key, dev, args, start, end):
    """The body of evening_send, with the device's lock taken."""
    dry, serial, t0, began = args.dry_run, dev.get("serial"), time.time(), time.strftime("%F %T")
    poll, told = float(schedule.get("retry", {}).get("busy_poll_minutes", 15)) * 60, []

    def tell(why):
        """The night would measure nothing: the ledger and a person get to know it while a send still helps, each cause once."""
        if dry or why in told:
            return
        told.append(why)
        log(f"{NOTHING_TONIGHT}: {why}")
        ledger({"started": began, "ended": time.strftime("%F %T"), "device": key, "campaign": "",
                "verdict": VERDICT_NAME[EXIT_DEVICE], "exit": EXIT_DEVICE, "minutes": round((time.time() - t0) / 60, 1),
                "attempt": 1, "reason": f"evening step: {NOTHING_TONIGHT}: {why}; by hand: "
                f"./bench dashboard-job auto --only {key} --evening-send"})
        log(call_person(f"{dev['display']} ({key}): {NOTHING_TONIGHT} ({start:%F %H:%M}): {why}\nUntil {end:%H:%M} this sends what "
                        f"is missing: cd {shlex.quote(ROOT)} && ./bench dashboard-job auto --only {key} --evening-send\n"))
    state = android_state(serial) if serial else None
    if state != "device" and (dry or not serial or not phone_back(serial, end, poll, tell)):
        log(f"{serial} not ready (adb state {state!r}): nothing sent")
        return EXIT_DEVICE
    use_adb_server(serial, key, evening=True)
    strays = stray_builds(serial, schedule, dev)
    if strays:
        log("side builds on the phone that no pin and no weekly list names (only named here, nothing is deleted): "
            + ", ".join(strays))
    builds = NightBuilds(dry, end, beside_out_before(key, start))
    own = own_builds(schedule, key, dev, dry, began, t0, end, builds)
    builds.own = lambda f: flat_missing(schedule, dev, [f], own or []).get(f, {})
    runs = night_runs(schedule, key, dev, args, start, builds, can=lambda f: True)
    cannot = night_cannot(schedule, key, dev, runs, start, end, dry)
    if cannot:
        log(f"no newer release waits for {', '.join(list_tags(schedule, dev)[f] or 'the set' for f in cannot)}: not to be run tonight")
        runs = night_runs(schedule, key, dev, args, start, builds, can=lambda f: f not in cannot)
    moved = moved_words(dev, {"moved": release_turn(schedule, key, dev, start.astimezone(), can=lambda f: f not in cannot).moved})
    if moved:
        log(moved)
    why = flat_server_missing(serial, [schedule["anchors"], *(p.cells for p, *_ in runs)] if runs else [], dev)
    if why:
        log(f"WARN tonight's firing will not start: {why}")
    done, order = week_files(schedule, key, dev, start, can=lambda f: f not in cannot, usual=builds.usual)
    # what earlier gap runs left on the phone goes with the copies this week is done with, the first to go
    week = set(done) | set(gap_fill.leftovers(sys.modules[__name__], key, dev)), order

    def tags(plan):
        return ", ".join(p.tag for p in plan) or "nothing"
    late = []
    expected = tags(night_plan(runs, dev, start, passed=late))
    log(f"expected tonight from {start:%H:%M}: {expected}; the sends end by {end:%H:%M}")
    if late:
        log(f"not tonight, they would end after {release_deadline(dev, start):%H:%M}: {tags(late)}; they keep their place for the next night")
    night = night_of(start - datetime.timedelta(minutes=1))
    last = last_evening(key)
    short = {f: e["evenings"] - (last.get("night") == night) for f, e in evening_short(last).items()}
    there = sent_ahead(key, now=start - datetime.timedelta(minutes=1))    # {cells file: what is there for tonight}
    sent, through, gave_up, roomed, said, count, engines, stop = set(), set(), set(), set(), {}, 0, 0, None
    freed = 0.0     # side builds a dry run would have taken away
    named, gone = set(), set()      # the runs whose files this host lacks are said; what a dry run would have deleted
    tries, late = {}, {}    # {path: its sends that failed}; the side builds that failed twice: {path: BuildCopy}, tried once more at the end
    try:
        hours, by_day = day_windows(schedule, key, start), ()   # by_day: once the night lacks nothing more (§19)
        later = later_rooms(schedule, key, dev, start) if hours else ()
    except ValueError as e:
        log(f"WARN the hours by day cannot be read, nothing is sent for them: {e}")
        hours = by_day = later = ()
    first = repeat_moved.first_evening(sys.modules[__name__], schedule, key, dev, args, start, runs, lambda part, seconds: evening_next(
        schedule, key, dev, [(part, seconds), *runs], week, builds, PhoneNow(dev), start, end)[:2], can=lambda f: f not in cannot)
    runs = first + runs     # it is made before the week's, so a list that has no time beside it is another night's
    # Once the week has all it gets this evening, send for the repeat, the older release and then the open cells.
    repeats = older = gaps = None
    plan, stuck = [], {}
    while True:
        if not dry and not phone_back(serial, end, poll, tell):
            stop = "adb does not list the phone any more"
            break
        phone = PhoneNow(dev)
        if freed and phone.free is not None:
            phone = PhoneNow(dev, free=phone.free + freed)
        if gone:
            phone.leave_out(gone)
        send, words, plan, stuck = evening_next(schedule, key, dev, runs, week, builds, phone, start, end, sent, gave_up,
                                                roomed=roomed, by_day=by_day, later=later)
        stuck = {p: {"cells": p.cells, "free": round(free, 1), "needs": math.ceil(needs * 10) / 10,
                     "evenings": short.get(p.cells, 0) + 1} for p, (free, needs) in stuck.items()}
        for p in plan:
            missing, rest = host_lacks(p.cells, dev) if p.cells not in named else ([], True)
            named.add(p.cells)
            if missing and rest:
                log(f"{p.tag}: {host_lacks_words(missing, rest)}")
        for tag, text in words.items():
            if said.get(tag) != text:
                said[tag] = text
                log(f"{tag}: {text}")
        for p in plan:
            for why, rows in side_by_side.left_out(os.path.join(ROOT, p.cells)).items():
                if said.get((p.cells, why)) != rows:
                    said[p.cells, why] = rows
                    log(f"{p.tag}: {why}: {'; '.join(rows)}")
        if tags(plan) != expected:
            expected = tags(plan)
            log(f"expected tonight from {start:%H:%M} now: {expected}")
        if not dry:
            # what is there for tonight, and of every pending retake: no cleanup of the night takes it
            before, there = there, {}
            for f in dict.fromkeys([p.cells for p, *_ in runs if p.kind == RETAKE] + [p.cells for p in plan]):
                lacks = phone.lacks(f)
                files = {c.prefix for c in part_copies(f, dev)} - {c.prefix for c, _ in lacks or []}
                there[f] = (before.get(f, set()) if lacks is None else
                            files | {m for m in android_names(f, dev)[1] if m.partition("@")[0] in files})
            repeat_moved.claimed(sys.modules[__name__], key, set().union(*(b for f, b in there.items() if not repeat_moved.is_list(f))))
            save_sent_ahead(key, {"night": night, "key": key,
                                  "sent": [{"cells": f, "bases": sorted(b)} for f, b in there.items() if b],
                                  "short": list(stuck.values()), **({"cannot": cannot} if cannot else {})})
        if send is None and not dry and android_state(serial) != "device" and datetime.datetime.now() < end:
            time.sleep(60)      # the connection broke: once it is back, what the phone lacks is asked again
            continue
        if send is None and late:
            again, late = late, {}
            if (end - datetime.datetime.now()).total_seconds() > poll:
                log(f"one more try in {poll / 60:.0f} min: {', '.join(map(copy_name, again.values()))}")
                time.sleep(poll)
                for path, copy in again.items():
                    gave_up.discard(path)
                    builds.out.pop(copy.beside, None)
                continue
        if send is None and hours and not by_day:
            by_day = hours
            log(f"expected by day on {start:%F}, after the night's: {tags(day_plan(runs, plan, hours, later=later))}")
            continue
        if send is None and repeats is None:
            def ask_repeat(part, ph=phone):
                return evening_next(schedule, key, dev, runs + [(part, 0.0)], week, builds, ph, start, end, sent, gave_up,
                                    roomed=roomed, by_day=by_day, later=later)[:2]
            repeats = repeat_moved.evening(sys.modules[__name__], schedule, key, dev, args, start, runs, ask_repeat)
            if repeats:
                runs = runs + repeats       # with its seconds: the gap runs get what it leaves of the night
                continue
        if send is None and older is None:
            older = older_beside.evening(sys.modules[__name__], schedule, key, dev, args, start, runs)
            if older:
                runs = runs + older
                continue
        if send is None and gaps is None:
            def ask(more, ph=phone):
                return evening_next(schedule, key, dev, runs + [(p, 0.0) for p in more], week, builds, ph, start, end, sent,
                                    gave_up, roomed=roomed, by_day=by_day, later=later)[:2]
            gaps = gap_fill.evening(sys.modules[__name__], schedule, key, dev, args, start,
                                    [(p, seconds) for p, seconds, *_ in runs if p in plan], ask, log)
            runs = runs + [(p, 0.0) for p in gaps]      # their time is counted: they fit after the week's (gap_fill.sittings)
            week = week[0] | {p.cells for p in gaps}, week[1]       # what is sent for them goes first when the week needs the room
            if gaps:
                continue
        if send is None:
            break
        name, about = "room for its caches", "every copy is there"
        if send.copy is not None:
            name, about = copy_name(send.copy), f"{send.gb:.2f} GB, ~{hold_eta.fmt_span(send.seconds)}"
            if isinstance(send.copy, BuildCopy):
                about += f"; side build, {send.copy.said}"
        if dry and send.folder:
            gb, name, *_ = send.folder
            builds.out[name] = f"no room beside {send.part.tag}"
            log(f"[dry-run] {name} would go for {send.part.tag} ({gb:.2f} GB)")
            freed += gb
            continue
        if dry:
            android_drop(serial, {n: phone.sizes[n] for n in send.drops}, dry)
            gone.update(send.drops)
            log(f"{send.part.tag}: would {'send' if send.copy else 'make'} {name} ({about}) in a turn of its own in the "
                "phone's line [dry-run]")
            (sent.add(send.copy.path) if send.copy else roomed.add((send.part.tag, tuple(send.drops))))
            continue
        hold = None
        try:
            hold = line_join(schedule, dev, send.latest, send.seconds / 60,
                             f"the sends end by {end:%H:%M}, less the files of {send.part.tag} still to send, {name} first")
            hold = hold_acquire(schedule, dev, line=hold)
            # the phone is this process's now: what to send is asked again, with its files and its space read again
            mine = PhoneNow(dev, mine=True)
            again, words, *_ = evening_next(schedule, key, dev, runs, week, builds, mine, start, end, sent, gave_up,
                                            roomed=roomed, by_day=by_day, later=later)
            if again is not None and again.folder:
                gb, name, folder, paths = again.folder
                builds.out[name] = f"no room beside {again.part.tag}"
                log(f"{name} goes for {again.part.tag} ({gb:.2f} GB)")
                folder = shlex.quote(folder)
                sh(adb_cmd(serial, "shell", f"rm -f {paths} && rmdir {folder}/bin {folder}/lib {folder} 2>/dev/null"))
                continue        # read the space again before sending anything
            if again is not None and again.drops:
                log(f"{again.part.tag}: room for it: {len(again.drops)} entries of models/ go, copies of weekly runs that "
                    f"are done or not expected tonight ({sum(mine.sizes[n] for n in again.drops):.1f} GB; free "
                    f"{mine.free:.1f} GB)")
                android_drop(serial, {n: mine.sizes[n] for n in again.drops}, dry)
                if again.copy is None:
                    roomed.add((again.part.tag, tuple(again.drops)))
                again, words, *_ = evening_next(schedule, key, dev, runs, None, builds, PhoneNow(dev, mine=True), start, end,
                                                sent, gave_up, by_day=by_day, later=later)
            if again is not None and again.copy is None:
                continue        # room for another run (what a repeat left goes for any): that is a turn of its own
            asked = send.copy.path if send.copy else None
            if (again.copy.path if again else None) != asked:
                log(f"{send.part.tag}: {name} is not what to send now that the phone is held ("
                    + words.get(send.part.tag, f"first {copy_name(again.copy)}" if again else "nothing is") + ")")
            if again is None:
                (gave_up.add(asked) if asked else roomed.add((send.part.tag, tuple(send.drops))))
                continue
            name, t0 = copy_name(again.copy), time.time()
            done, text, paused = send_one(hold, dev, again, end)
            took = time.time() - t0
        except (NoRoom, Busy) as e:
            stop = str(e)
            break
        finally:
            hold_release(hold)
        waited = (f"; paused for {hold_eta.fmt_span(paused)} of it in all, a timing run used this computer" if paused >= 1
                  else "")
        if done:
            count, engines = count + (not isinstance(again.copy, BuildCopy)), engines + isinstance(again.copy, BuildCopy)
            if again.copy.path in through:
                gave_up.add(again.copy.path)    # it went through before and is read as missing again: not a third time
            through.add(again.copy.path)
            log(f"{again.part.tag}: sent {name} ({again.gb:.2f} GB in {hold_eta.fmt_span(took)}, "
                f"{again.gb * 1e3 / max(took - paused, 1):.1f} MB/s{waited})")
        else:
            path, side, cut = again.copy.path, isinstance(again.copy, BuildCopy), android_state(serial) != "device"
            tries[path] = tries.get(path, 0) + 1
            log(f"{again.part.tag}: {name} not sent ({text}{waited})")
            if tries[path] == 1 and (side or cut):
                continue        # a side build may be what every list of the night waits for; a broken connection is no fault of a file
            gave_up.add(path)
            builds.not_sent(again.copy, f"not sent ({text}{waited})")
            if side and tries[path] == 2:
                late[path] = again.copy
    if stop:
        log(f"stopped: {stop}")
        for copy in [c for p in plan for c in builds.lacks(PhoneNow(dev), p.cells, gave_up)[0]]:
            builds.not_sent(copy, f"not sent ({stop})")
    sick = builds.said(plan)
    if sick:
        log(f"left out tonight, their lists run without them: {sick}")
    if sick and not dry:
        ledger({"started": began, "ended": time.strftime("%F %T"), "device": key, "campaign": "", "verdict": "EVENING", "exit": EXIT_OK,
                "minutes": round((time.time() - t0) / 60, 1), "attempt": 1,
                "reason": f"evening step: {sick}; its lines are left out tonight, the lists run without them; the next evening "
                          "tries again by itself; by hand: android/README.md, 'Side builds'"})
    if own is None and own_builds(schedule, key, dev, dry, began, t0, end, builds) is None:
        log("the phone's own builds were not compared with the pins: the phone was taken")
    if stuck and not dry:
        ledger({"started": began, "ended": time.strftime("%F %T"), "device": key, "campaign": "",
                "verdict": VERDICT_NAME[EXIT_DEVICE], "exit": EXIT_DEVICE, "minutes": round((time.time() - t0) / 60, 1),
                "attempt": 1, "reason": "evening step: no room on the phone for "
                + "; ".join(f"{p.tag}: {short_words(e)}" for p, e in stuck.items())
                + f" (the copies of the other weekly runs taken as gone); expected tonight: {expected}; asked again every "
                  "evening; by a person: free the difference on the phone"})
    if not dry:
        state = android_state(serial)
        why = (nothing_tonight(schedule, key, dev, args, runs, start, builds, {p.cells for p in stuck}) if state == "device" else
               NOT_LISTED)
        if why:
            tell(why)
    log(f"=== evening send done: {count} file{'s' if count != 1 else ''}"
        + (f" and {engines} side build{'s' if engines != 1 else ''}" if engines else "") + f" sent ahead for {night}"
        + (f"; stopped: {stop}" if stop else ""))
    return EXIT_BUSY if stop else EXIT_OK


def week_parts(schedule, key, dev, now):
    """(left, done) of a device in parts in the week of `now`: the parts still to make in the order its firings take them
    (sitting_part), and those with an admitted session, the newest first."""
    parts = device_parts(dev)
    sessions = device_sessions({"devices": {key: dev}}, load_rows(), load_admission(),
                               regression_watch.retake_sitting_dirs(ROOT))[key]
    covered = part_sessions(parts, sessions, load_session_cells(), schedule.get("cells"))
    pending = parts_pending(parts, covered, week_start(now))
    return (parts_in_order(schedule, key, dev, [p for p in parts if p["tag"] in pending], covered, now),
            sorted((p for p in parts if p["tag"] not in pending), key=lambda p: covered[p["tag"]][0][0], reverse=True))


IPhoneStep = collections.namedtuple("IPhoneStep", "kind what item gb")     # DROP, SEND, FETCH; what: Drops or a folder
DROP, SEND, FETCH = "drop", "send", "fetch"


def iphone_next(store, left, done, items, anchors, known, bundles, tried, keep=()):
    """What the iPhone's evening check does next -> (IPhoneStep or None, [the part tomorrow's firing can make], {key: what a
    person has to know}). It changes nothing.

    Tomorrow's is the first part of `left` (week_parts) whose models have room (auto_idle_hours: a firing makes one part);
    a part before it without room is named. Room is what may go (iphone_store.removable: models no weekly run names, then
    those of the runs this week made, then those of the parts after tomorrow's, the last one first). Its models come first:
    room, bundles, downloads; then the bundles of the later parts, while there is room beside them. `items`: {cells file:
    [iphone_store.Item]}; `anchors`: those of the anchor phase and the pending retakes, needed tomorrow whatever the part;
    `known`: every model the bench runs on the phone; `bundles`: this host's folder of Core AI bundles, or None; `tried`:
    {item name: what went wrong} of the steps made; `keep`: items that do not go either."""
    trouble, short, group, step, mine = {}, [], [], None, []
    for p in left:
        mine = [*anchors, *items[p["cells"]]]
        files, caches = iphone_store.to_come(store, mine)
        need = files + caches + iphone_store.MARGIN
        runs = [items[q["cells"]] for q in [*done, *(q for q in reversed(left) if q is not p)]]
        drops = iphone_store.removable(store, [*mine, *keep], known, runs) if store.free is not None else []
        chosen = iphone_store.room_for(store, need, drops) if store.free is not None else []
        if chosen is not None:
            group = [p]
            if chosen:
                step = IPhoneStep(DROP, chosen, None, sum(d.size for d in chosen) / 1e9)
            break
        short.append(f"{p['tag']} needs {need / 1e9:.1f} GB ({files / 1e9:.1f} GB of models to bring, "
                     f"{caches / 1e9:.1f} GB for the engine's caches, {iphone_store.MARGIN / 1e9:.0f} GB spare) and "
                     f"the bench can make {(store.free + sum(d.size for d in drops)) / 1e9:.1f} GB free")
    if short:
        trouble["room"] = (f"the phone's storage is short, {store.free / 1e9:.1f} GB free: {'; '.join(short)}; "
                           f"{iphone_largest(store, known)}; a person has to make room")
    if not group or step is not None:
        return step, group, trouble
    spare = float("inf") if store.free is None else store.free - sum(iphone_store.to_come(store, mine)) - iphone_store.MARGIN
    tag_of = {}
    tomorrow = {p["tag"] for p in group}
    for p in [*group, *(q for q in left if q not in group)]:
        for i in items[p["cells"]]:
            tag_of.setdefault(i.name, (p["tag"], i))
    for name, (tag, i) in tag_of.items():
        if i.repo or not i.bundle:
            if not i.repo and not store.has(i):
                trouble[name] = f"{tag}: {name} is not on the phone and not on the Hub: its row stays out"
            continue
        source = os.path.join(bundles, i.bundle) if bundles else ""
        here = bool(source) and os.path.isfile(os.path.join(source, "metadata.json"))
        if store.has(i) and not (here and iphone_store.bundle_lacks(store, i, source, sent=name in tried)):
            continue
        size = sum(iphone_store.bundle_files(source).values()) if here else 0
        why = ("this host has no copy of it" if not here else
               f"sending it failed ({tried[name]})" if name in tried else
               f"{size / 1e9:.1f} GB more, and as much for its cache, do not fit" if tag not in tomorrow and 2 * size > spare
               else "")
        if why:
            trouble[name] = f"{tag}: the model bundle {i.bundle} is not whole on the phone and {why}: its row stays out"
            continue
        return IPhoneStep(SEND, source, i, size / 1e9), group, trouble
    for i in iphone_store.lacks(store, mine):
        if i.repo and i.name not in tried:
            return IPhoneStep(FETCH, i.repo, i, (i.size or 0) / 1e9), group, trouble
        if i.repo and tried[i.name]:
            trouble[i.name] = f"{tag_of.get(i.name, ('the anchors',))[0]}: {i.name} did not come to the phone ({tried[i.name]})"
    return None, group, trouble


def iphone_evening(schedule, key, dev, args, start, end):
    """The evening check of the iPhone (§17), with the job's lock of it taken -> exit code: the models of the part that
    tomorrow's firing makes, and the Core AI bundles of every part left, are on the phone, and there is room; each step in
    a turn of its own in the phone's line. An evening that did something, found what only a person can mend, or was ended
    by a TERM or an error leaves one line in the ledger."""
    t0, started, made = time.time(), time.strftime("%F %T"), []

    def note(code, words):
        ledger({"started": started, "ended": time.strftime("%F %T"), "device": key, "campaign": "",
                "verdict": VERDICT_NAME[code], "exit": code, "minutes": round((time.time() - t0) / 60, 1), "attempt": 1,
                "reason": one_line(f"evening check: {words}", 4000)})
    try:
        return iphone_evening_steps(schedule, key, dev, args, start, end, made, note)
    except BaseException as e:      # the phone is given back by now; the line says why the check is not done
        why = ("it was told to stop" if isinstance(e, (Stopped, KeyboardInterrupt)) else
               f"{type(e).__name__}: {e}: a person has to look at the evening's log")
        log(f"evening check ended: {why}")
        if not args.dry_run:
            try:
                note(EXIT_BUSY if isinstance(e, (Stopped, KeyboardInterrupt)) else EXIT_DEVICE, "; ".join(
                    [f"stopped: {why}", *made, "what is missing comes the next evening"]))
            except OSError as full:
                log(f"WARN no ledger line: {full}")
        raise


def iphone_evening_steps(schedule, key, dev, args, start, end, made, note):
    """iphone_evening's own steps -> exit code; `made` takes what each one did, `note(code, words)` writes the ledger line."""
    dry = args.dry_run

    def tags(parts):
        return ", ".join(p["tag"] for p in parts)
    why = missing_id(dev) or (None if iphone_attached(dev["udid"]) else
                              "the phone is not available to devicectl (unplugged, or not trusted)")
    if why:
        log(f"not ready: {why}: nothing checked")
        if not dry:
            note(EXIT_DEVICE, f"{why}: nothing checked; the next firing will not find it either")
        return EXIT_DEVICE
    left, done = week_parts(schedule, key, dev, start.astimezone())
    by_hand, others = getattr(args, "part", None), []
    if by_hand is not None:     # that part alone; what the others still to make have on the phone stays
        left, others = [p for p in left if p["tag"] == by_hand], [p for p in left if p["tag"] != by_hand]
    if not left:
        log(f"{'every part' if by_hand is None else by_hand} of the week is done: nothing to bring")
        return EXIT_OK
    env = phone_gate_env(dev, args)
    items = {p["cells"]: iphone_items(dev, p["cells"]) for p in left + others + done}
    keep, told = [i for p in others for i in items[p["cells"]]], set()
    anchors, known = iphone_items(dev, schedule["anchors"]), iphone_known()
    # the retakes go first tomorrow (retake_sitting): their models stay, and come if they are gone
    again = {tuple(e["row"].split()[1:3]) for group in retake_groups(key, dev, write=not dry).values() for e in group}
    anchors += [i for i in known if (i.runtime, i.model) in again]
    bundles = expand(local_path("coreai_bundles"))
    log(f"left this week: {', '.join(p['tag'] for p in left)}; done: {', '.join(p['tag'] for p in done) or 'none'}")
    tried, dropped, trouble, group, stop, heavy, read, box, store = {}, 0, {}, [], None, False, False, None, None
    leftovers, sweep, budget = IPhoneLeftovers(), True, datetime.timedelta(minutes=10)
    if not dry and not iphone_screen.reader_ready(screen_reader()):
        with host_stage("compile the reader of the screen", MIN_TRANSFER, env=env, logger=log):
            failed = iphone_screen.build_reader(iphone_store.call, screen_reader())
        if failed:
            log(f"WARN the reader of the screen was not built: {failed}")
    for folder in sorted({os.path.join(bundles, i.bundle) for p in left + done for i in items[p["cells"]] if i.bundle}
                         if bundles and not dry else ()):
        if os.path.isdir(folder) and not iphone_store.bundle_hashes(folder, bundle_hash_file(), read=False):
            with host_stage("hashes of a Core AI bundle", MIN_TRANSFER, env=env, logger=log):
                iphone_store.bundle_hashes(folder, bundle_hash_file())
    while True:
        if heavy:       # the copy waits for the window of a measurement here, with the phone given back
            with host_stage("wait before the bundle copy", MIN_TRANSFER, env=env, logger=log):
                heavy = False
        hold = None
        try:
            if not dry:
                hold = line_join(schedule, dev, end, 15, f"the evening check ends by {end:%H:%M}")
                hold = hold_acquire(schedule, dev, line=hold, until=end)
                iphone_store.RUN = phone_tool(hold) if hold is not None else None
            busy = iphone_runner_busy(dev["udid"], dev)
            if busy:
                raise Busy(busy)
            if box is None and not dry:
                said = iphone_box(key, dev, env)
                box = box_words(said) if said else ""
            store = iphone_storage(key, dev, env, dry)
            # The launch has ended and this turn holds the phone again. Only a FETCH can leave another download.
            if store is not None and hold is not None and sweep:
                sweep = False
                began = datetime.datetime.now()
                if leftovers.clear(dev, store, min(end, began + budget)):
                    store = iphone_storage(key, dev, env)
                budget -= datetime.datetime.now() - began
            if store is None:
                stop = "the phone did not tell its files"
                break
            read = True
            step, group, trouble = iphone_next(store, left, done, items, anchors, known, bundles, tried, keep)
            if step is None:
                neural = [i for p in left for i in items[p["cells"]] if i.neural and store.has(i)]
                day = full_since(key) if neural and not box and not dry else ""
                if day:
                    passed, words = iphone_neural(dev, neural, day)
                    log(words)
                    if passed:
                        iphone_notes(key, full="")
                        made.append(words)
                    trouble.update({} if passed else {"neural": words})
                break
            words = (f"{len(step.what)} entries of the app go, models {tags(group)} do not need ({step.gb:.1f} GB: "
                     f"{', '.join(d.path for d in step.what[:4])}{' ...' if len(step.what) > 4 else ''})" if step.kind == DROP
                     else f"{step.item.name}: {'the bundle ' + step.item.bundle if step.kind == SEND else 'its model'} "
                          f"({step.gb:.1f} GB)")
            log(f"{step.kind}: {words}" + (" [dry-run: the check stops at its first step]" if dry else ""))
            if dry:
                break
            if box and step.kind == FETCH:
                stop = f"no app starts behind the box: {step.kind}: {words}"
                break
            room = (end - datetime.datetime.now()).total_seconds()
            if room <= 0:
                stop = f"the evening ended before: {step.kind}: {words}"
                break
            if step.kind == DROP:
                dropped += 1
                failed = [f"{d.path}: {w}" for d in step.what for w in [iphone_store.remove(dev, d)] if w]
                made.append(f"{len(step.what) - len(failed)} entries deleted ({step.gb:.1f} GB)")
                if failed or dropped > 2:
                    stop = f"deleting did not make the room: {failed[0] if failed else 'the free space did not grow'}"
                    break
                continue
            if step.kind == SEND:
                if window_open(env):
                    heavy = True
                    log("a measurement runs on this host: the copy waits, the phone goes back meanwhile")
                    continue
                # noted before the copy begins: however it ends, it counts as whole only once it was seen whole
                iphone_notes(key, copies={**(iphone_notes(key).get("copies") or {}),
                                          step.item.bundle: iphone_store.bundle_files(step.what)})
                with host_stage("Core AI bundle copy", int(step.gb * 1e9), env=env, logger=log):
                    failed = iphone_store.send_bundle(dev, step.item, step.what, min(room, 1800))
                tried[step.item.name] = failed or "the phone does not hold every file of it"
            else:
                path = iphone_catalog(dev, group[0]["cells"], [step.item.name])
                if path is not None and path not in told:
                    failed = iphone_store.send_catalog(dev, path)
                    if failed:
                        stop = (f"{iphone_store.UNTOLD} ({failed}): {step.item.name} and what else only the list names do not "
                                "come; the next firing tries again")
                        break
                    told.add(path)
                    log(f"model list: {path.name} is with the app")
                failed = iphone_store.fetch_model(dev, step.item, min(room, 900 + step.gb * 1e9 / 3e6))
                sweep = True
                tried[step.item.name] = failed
            log(f"{step.item.name}: " + (f"FAILED: {failed}" if failed else "there"))
            if not failed:
                made.append(f"{step.item.bundle or step.item.model} brought ({step.gb:.1f} GB)")
        except (NoRoom, Busy) as e:
            stop = str(e)
            break
        finally:
            iphone_store.RUN = None
            hold_release(hold)
    if leftovers.tried:
        made.append(leftovers.words())
        log(made[-1])
    plan = ([f"tomorrow: {tags(group)}"] if group else ["no part has room tomorrow"] if read else []) if by_hand is None else [
        f"part {by_hand} alone, by hand"]
    if plan:
        log(plan[0])
        if not dry and by_hand is None:     # what the morning does when a run's models do not fit then (iphone_start)
            iphone_notes(key, morning={"day": f"{start:%F}", "cells": group[0]["cells"]} if group else {})
    trouble = {**({"screen": box} if box else {}), **trouble}
    if store is not None and store.free is None:
        trouble["free"] = ("the phone's free space was not read, as when it is reached over Wi-Fi alone: "
                           "a person has to look at its cable")
    said = list(trouble.values()) + ([f"stopped: {stop}"] if stop else [])
    for words in said:
        log(words)
    code = EXIT_DEVICE if trouble else EXIT_BUSY if stop else EXIT_OK
    if (said or made) and not dry:
        note(code, "; ".join(said + made + plan))
    log(f"=== evening check done: {VERDICT_NAME.get(code, code)}")
    return code


def phone_tool(hold, until=None):
    """How iphone_store.call runs a device tool while `hold` is this process's: through run_on_phone, so its process group is
    in the hold before it starts. A job that is killed hard leaves the tool, and the app's launch under it, running: the phone
    then stays taken until they have ended, where a hold of a dead process alone would look free."""
    def run(cmd, timeout):
        if until:
            timeout = phone_seconds(timeout, until)
            if timeout < 1:
                return 124, "time limit reached"
        with tempfile.TemporaryFile("w+", errors="replace") as out:
            began = time.monotonic()
            rc = run_on_phone(hold, cmd, timeout=timeout, out=out)
            if rc == 124 and time.monotonic() - began >= timeout:
                return rc, f"no answer in {timeout:.0f} s"
            out.seek(0)
            return rc, out.read()
    return run


def iphone_known():
    """Every model a cells file of this repo runs on the iPhone: what the bench knows of the app's folders."""
    out = {}
    for path in sorted(glob.glob(os.path.join(ROOT, "matrices", "*.cells"))):
        try:
            for i in iphone_store.items_of(os.path.relpath(path, ROOT)):
                out.setdefault((i.name, i.file), i)
        except (OSError, ValueError, KeyError):
            continue        # another platform's grammar, or a model an extra catalog names
    return list(out.values())


def payload_dirs(dirs):
    """The campaign dirs of a sitting that are payload runs (its anchor phase measures nothing for the table)."""
    return [d for d in dirs if not re.search(ANCHOR_CAMPAIGN_RE, d)]


def pair_waits(dev, key):
    """Whether another version of an engine waits for this iPhone's morning. Without one, what the sittings leave runs in the next gap, as on every phone."""
    if dev.get("platform") != "iphone" or not dev.get("beside"):
        return False
    try:
        import iphone_beside
        return iphone_beside.waits(ROOT, dev, key)
    except Exception as e:  # noqa: BLE001 — the pair itself tells what is wrong (newer_app)
        log(f"WARN whether another version waits for this morning could not be read: {type(e).__name__}: {one_line(e)}")
        return False


def own_firing(schedule, args):
    """A phone's own firing (own_turn) -> its exit code. One that launchd started at the phone's spare time takes runs of the
    week alone and waits for no sitting by hand: the next slot does the rest. While it is still at work launchd drops that
    slot's start, so the slot's whole turn follows here, as of the slot's time."""
    if spare_start(schedule, args):
        slot = next_firing(slot_times(schedule, args.only), began_at(args)).replace(tzinfo=None)
        due = lambda: time.time() >= slot.timestamp() - 60
        code = None if due() else own_turn(schedule, argparse.Namespace(**dict(vars(args), no_retake=True, spare=slot)))
        if not due():
            args.spare = slot
            return code
        log(f"the start at {slot:%H:%M} came while this firing was at work, and launchd drops such a start: its turn follows here")
        args.started_at, args.made = slot, code is not None
    return own_turn(schedule, args)


def own_turn(schedule, args):
    """The sittings of a phone's own firing (own_sittings), then what they, and those of a firing that ended too early, left
    for this host -> the exit code."""
    dev = schedule["devices"][args.only]
    if not getattr(args, "spare", None):
        take_owed(args.only, dev, args)
    _PAIR_FIRST[0] = pair_waits(dev, args.only)
    try:
        code = own_sittings(schedule, args)
        with stoppable(dev.get("platform") == "iphone" and bool(dev.get("beside"))):
            newer_app(schedule, args.only, args)
    finally:
        _PAIR_FIRST[0] = False
    after_phone()
    return code


def newer_app(schedule, key, args=None):
    """The rest of an iPhone's morning: an engine's new version beside the week's app (scripts/iphone_beside.py, morning). Whatever
    comes of it, the day's list stays what it was."""
    started, t0 = time.strftime("%F %T"), time.time()
    try:
        dev = schedule.get("devices", {}).get(key, {})
        if dev.get("beside") and outside_window(dev, datetime.datetime.now()):
            return
        import iphone_beside        # as iphone_app in the step above
        said = iphone_beside.morning(sys.modules[__name__], schedule, key, None, args)
    except Exception as e:  # noqa: BLE001 — a fault here is told and costs no result of the day
        said = f"stopped: {type(e).__name__}: {one_line(e)}; by a person: read the phone's log of the day in logs/dashboard-job"
    if said:
        log(f"another version of an engine on the iPhone: {said}")
        # a line of its own name: the phone's last line stays the day's, which the morning check reads
        ledger({"started": started, "ended": time.strftime("%F %T"), "device": f"beside-{key}", "campaign": "", "verdict": "BESIDE", "reason": said,
                "exit": 0, "minutes": round((time.time() - t0) / 60, 1), "attempt": 1})


def own_sittings(schedule, args):
    """A phone's own firing in the phone's line (§13): `auto --only <key>`, not a dry run -> its exit code: the week's
    (week_firing). Before the week come the pairs of a new version that no night has measured and no list of tonight has
    (repeat_moved.firing, first; §20). What the week leaves of the night goes to the repeats first (repeat_moved.firing, §20), then to open falls
    (older_beside.firing), then to the page's open cells (gap_fill.firing, §21). They have their own ledger lines and change
    nothing of the week's exit code."""
    largs = argparse.Namespace(**dict(vars(args), line=True, one_part=True, skip_tonight=set()))
    others = not args.cells and not getattr(args, "spare", None)
    if others:
        repeat_moved.firing(sys.modules[__name__], schedule, largs, True, first=True)
    code, over = week_firing(schedule, args, largs)
    if others and repeat_moved.firing(sys.modules[__name__], schedule, largs, over) and over:
        if older_beside.firing(sys.modules[__name__], schedule, largs):
            gap_fill.firing(sys.modules[__name__], schedule, largs)
    return code


def week_firing(schedule, args, largs):
    """The week's part of own_firing -> (its exit code, whether the week needs no more of this night: nothing is left of it,
    or nothing of it can start any more; False after a sitting that ended badly, a phone that is not ready or busy).

    One sitting per part. Each sitting joins the phone's line through a keeper at the bench rank (line_join, in
    attempt()), takes the phone in its turn, runs the anchor phase and one part (args one_part) and gives the phone
    back; then the firing chooses again and joins the line for the next part, while a part is left this week and
    the release_by leaves room for the anchor phase and that part (line_room). Each sitting writes its ledger line
    and leaves its post for the time the phone is not held (after_phone); a pending retake runs first, in the line too. A run
    this firing made, whatever came of it, or gave up (side build, storage) is not made again by it (args
    skip_tonight, attempt()).

    It stops when nothing is left (the week done, or every run left was made or given up tonight), when the line, the
    start test or the no-send window leaves no room (a ledger line names what it waited behind), when the phone is not
    ready (one that was there at the firing's last sitting is asked for again after the busy poll), after a sitting that made no payload run, and after one that ended otherwise than ok (an aborted sitting is
    followed by one more after the abort wait, a busy preflight by another after the busy poll, both bounded). While a
    sitting by hand runs on the phone it chooses again after the busy poll, within the busy window."""
    schedule = schedule_at(schedule, getattr(args, "started_at", None) or datetime.datetime.now())
    key = args.only
    retry = schedule.get("retry", {})
    poll = float(retry.get("busy_poll_minutes", 15)) * 60
    busy_left = 0 if getattr(args, "spare", None) else max(int(float(retry.get("busy_window_minutes", 120)) * 60 // max(poll, 1)), 0)
    abort_wait = retry.get("abort_retry_after_minutes", {})
    aborts_left = 0 if getattr(args, "spare", None) else int(retry.get("max_attempts_per_slot", 2)) - 1
    code, reason, retaken, made, away = EXIT_OK, "", False, getattr(args, "made", False), ""
    log(f"own firing of {key} (§13): one sitting per part, each in the phone's line")
    while True:
        now = datetime.datetime.now().astimezone()
        t0, started = time.time(), time.strftime("%F %T")
        choose_lock()
        try:
            k, dev, report = resolve_device(schedule, "auto", now=now,
                                            retakes={} if (args.cells or args.no_retake) else None,
                                            only=key, line=True, late=getattr(args, "release_by", None) is None)
            if k:
                other = device_lock(k)
                if other:
                    for e in report:
                        e.update(state="busy", detail=f"a dashboard sitting is running on it (pid {other})")
                    k = dev = None
            log_report(now, report, k, key)
        finally:
            choose_unlock()
        if not k:
            e = report[0] if report else {"state": "?", "detail": "not in the schedule"}
            if (e["state"] == "busy" or made and e["state"] == "not-ready") and busy_left > 0:
                # a sitting by hand has the device: the phone's line is joined after it, as main()'s loop chooses again; or
                # the phone went away in the night (a cable, adb's server): the rest of the night is still there for it
                busy_left -= 1
                away = e["detail"] if e["state"] == "not-ready" else ""
                log(f"{key} {e['state']} ({e['detail']}) — choosing again in {poll / 60:.0f} min")
                time.sleep(poll)
                continue
            code, reason = {"not-ready": EXIT_DEVICE, "busy": EXIT_BUSY}.get(e["state"], EXIT_OK), e["detail"]
            if code == EXIT_OK:
                reason = ("nothing pending this week" if e["state"] == "done"
                          else f"nothing to measure now: {key}: {e['detail']}")
            if away and e["state"] == "waiting":    # the night ended while the phone was away: a person has to plug it in
                code, reason = EXIT_DEVICE, f"{away}; {e['detail']}"
            # turned down with work left (its idle hours, its window, a night that is over): after a run it made that is this
            # firing's normal end, and stays in the log
            turned_down = e["state"] == "waiting" and not made
            if code != EXIT_OK or turned_down or behind():      # by the lists of a checkout that stayed behind: somebody has to hear it
                ledger({"started": started, "ended": time.strftime("%F %T"), "device": key, "campaign": "",
                        "verdict": VERDICT_NAME.get(code, str(code)) if code != EXIT_OK else NOTHING, "reason": reason, "exit": code,
                        "minutes": round((time.time() - t0) / 60, 1), "attempt": 1})
            log(f"=== done: {VERDICT_NAME.get(code, code)} ({reason}) exit {code}")
            return code, code == EXIT_OK
        away = ""
        open_log(k)
        weekly_done = any(e.get("weekly_done") for e in report)
        stop = False
        if not retaken and not (args.cells or args.no_retake):
            retaken = True
            try:
                rcode = retake_sitting(schedule, k, dev, largs, weekly_follows=not weekly_done)
            except (TooLate, NoRoom, FloorShort) as e:
                # the retake has no room tonight (it stays pending); whether a run of the week has is asked next
                rcode = None
                code, reason = (EXIT_DEVICE if isinstance(e, FloorShort) else EXIT_BUSY), f"retake: {e}"
                log(f"NO ROOM: {reason}")
                ledger({"started": started, "ended": time.strftime("%F %T"), "device": k, "campaign": "",
                        "verdict": VERDICT_NAME[code], "reason": reason, "exit": code,
                        "minutes": round((time.time() - t0) / 60, 1), "attempt": 1})
                stop = weekly_done
            else:
                if rcode == EXIT_BUSY and busy_left > 0:
                    # nothing of it was made (the clock held down, another engine on the phone): the phone is chosen again
                    # after the poll, the week's runs behind it included
                    busy_left -= 1
                    retaken = False
                    _unlock(f".job.lock.{k}")
                    open_log("auto")
                    log(f"busy (its retake sitting) — choosing again in {poll / 60:.0f} min")
                    time.sleep(poll)
                    continue
                if weekly_done:
                    code = EXIT_OK if rcode is None else rcode
                    reason, stop = "the retake sitting only: the weekly set is done this week", True
                elif rcode in (EXIT_BUSY, EXIT_DEVICE, EXIT_CONFIG):
                    code, reason, stop = rcode, f"its retake sitting: {VERDICT_NAME[rcode]}", True
        if stop:
            _unlock(f".job.lock.{k}")
            log(f"=== done: {VERDICT_NAME.get(code, code)} ({reason}) exit {code}")
            return code, weekly_done and (code == EXIT_OK or reason.startswith("retake: "))
        t0, started = time.time(), time.strftime("%F %T")
        camp, sitting, noroom, passed = "", [], False, False
        try:
            code, reason, camp, sitting = attempt(schedule, k, dev, 1, largs)
        except (NoRoom, TooLate) as e:
            code, reason, noroom = (EXIT_BUSY, str(e) if isinstance(e, (NoRoom, NoSend)) else f"release_by: {e}",
                                    True)
            log(f"NO ROOM: {reason}")
        except FloorShort as e:
            code, reason, noroom = EXIT_DEVICE, str(e), True
            log(f"DEVICE: {e}")
            part = sitting_part(schedule, k, dev, largs)[0]
            if part is not None and part["cells"] not in largs.skip_tonight:
                # a part the phone has no room for (iphone_start) gives this firing to the next one
                largs.skip_tonight.add(part["cells"])
                reason, following = f"{part['tag']}: {reason}", sitting_part(schedule, k, dev, largs)[0]
                noroom = following is None or following["cells"] in largs.skip_tonight
                passed = not noroom
        except Busy as e:
            code, reason = EXIT_BUSY, str(e)
            log(f"BUSY: {e}")
        except NotReady as e:
            code, reason = EXIT_DEVICE, str(e)
            log(f"DEVICE: {e}")
        except ConfigError as e:
            code, reason = EXIT_CONFIG, str(e)
            log(f"CONFIG: {e}")
        left_none = code == EXIT_OK and not sitting and reason.startswith(NOTHING_LEFT)
        if not left_none:
            ledger({"started": started, "ended": time.strftime("%F %T"), "device": k, "campaign": camp or "",
                    "verdict": VERDICT_NAME.get(code, str(code)), "reason": reason, "exit": code,
                    "minutes": round((time.time() - t0) / 60, 1), "attempt": 1})
        log(f"=== sitting done: {VERDICT_NAME.get(code, code)} ({reason}) exit {code}")
        leave_post(k, dev, largs, code, sitting)
        after_phone(more=True)      # the last of it after the loop (own_firing)
        _unlock(f".job.lock.{k}")
        open_log("auto")
        if noroom or left_none:
            log(f"=== done: {VERDICT_NAME.get(code, code)} ({reason}) exit {code}")
            return code, True
        if passed:
            continue
        if code == EXIT_ABORTED and aborts_left > 0 and not lasting(reason):
            aborts_left -= 1
            wait = float(abort_wait.get(reason.partition(":")[0], 30)) * 60
            log(f"aborted ({reason}) — the next sitting joins the line again in {wait / 60:.0f} min")
            time.sleep(wait)
            continue
        if code == EXIT_BUSY and not sitting and busy_left > 0:
            busy_left -= 1
            log(f"busy ({reason}) — the next sitting joins the line again in {poll / 60:.0f} min")
            time.sleep(poll)
            continue
        if code != EXIT_OK or not payload_dirs(sitting):
            log(f"=== done: {VERDICT_NAME.get(code, code)} ({reason}) exit {code}")
            return code, False
        made = True


def day_needed(schedule, key, dev, args, window, now):
    """Whether the week needs the hours by day of `window` (day_windows), which are kept back, from `now` on: by the runs it lacks
    now, a night's that did not come included. A run that no room on the phone was found for (the evening's list) does not count."""
    runs = night_runs(schedule, key, dev, argparse.Namespace(**dict(vars(args), no_retake=True)), now, NightBuilds(True, None))
    short = evening_short(last_evening(key))
    windows = [(now, *window[1:]), *(w for w in day_windows(schedule, key, now) if w[0] > now)]
    return kept_back_needed(run_times([run for run in runs if run[0].cells not in short]), windows, later_rooms(schedule, key, dev, now))


def day_firing(schedule, args):
    """A phone's firing by day (§19): `auto --only <key> --by-day` -> its exit code. One sitting at most, and only inside
    the phone's hours (day_hours), with the phone free and nobody in its line as it begins: it takes the hold directly
    and never waits. Hours that are kept back it leaves alone while the week does not need them (kept_back_needed). The sitting runs the week's next lists as a night would, retakes left out; it sends no model file
    (the evening before did), starts no list that would end after the hours, and gives the phone back early when DayTurn
    says so. Whatever kept it from measuring is no failure: the ledger line says NOTHING and why. What it measured is
    posted by the phone's next night (take_owed; attempt() noted it): a post waits for this computer's measurement window,
    by day for hours, and launchd starts no later firing of the day while it does. The line also says how many minutes
    another program waited for the phone (day_waits reads that), and never which one."""
    global NO_SEND
    key, dry, now = args.only, args.dry_run, datetime.datetime.now()
    dev, t0, started = schedule["devices"][key], time.time(), time.strftime("%F %T")
    code, reason, camp, sitting, turn = EXIT_OK, "", "", [], DayTurn(schedule, key)
    open_log("auto")
    log(f"firing of {key} by day (§19)" + (" [dry-run]" if dry else ""))
    try:
        window, release = (day_window(schedule, key, now, only) for only in (None, OF_RELEASE))
        # where the week's hours are open too, its lists have them, but for hours kept back that it does not need
        if release and (window is None or window[3] and not day_needed(schedule, key, dev, args, window, now)):
            return repeat_moved.day(sys.modules[__name__], schedule, args, now, release[1]) or EXIT_OK
        if window is None:
            raise Busy(f"no hours by day for {key} at {now:%a %H:%M}")
        until = f"{window[1]:%H:%M}"
        NO_SEND = (f"{now:%H:%M}", until)
        choose_lock()
        try:
            chosen, _, report = resolve_device(schedule, "auto", now=now.astimezone(), retakes={}, only=key)
            other = device_lock(key) if chosen and not dry else None
            log_report(now, report, chosen if not other else None, key)
        finally:
            choose_unlock()
        # a planner of short lists (a repeat, an open cell) would be called here, when the phone is free (`report`) and the
        # week owes it no list: for one list that ends by window[1], run through attempt() below with the same `day`
        if other or not chosen:
            raise Busy(f"a dashboard sitting is running on it (pid {other})" if other else
                       "; ".join(f"{e['state']}: {e['detail']}" for e in report))
        open_log(key)
        if window[3] and not day_needed(schedule, key, dev, args, window, now):
            raise Busy("these hours are kept back, and the week has time for its lists without them")
        code, reason, camp, sitting = attempt(schedule, key, dev, 1, argparse.Namespace(**dict(
            vars(args), line=False, one_part=True, no_retake=True, release_by=until, day=turn)))
    except (Busy, NotReady, TooLate, FloorShort) as e:
        reason = str(e)
    except (ConfigError, ValueError) as e:
        code, reason = EXIT_CONFIG, str(e)
    measured = bool(payload_dirs(sitting))
    if not measured and code != EXIT_CONFIG:
        reason = f"{VERDICT_NAME[code]}: {reason}" if code != EXIT_OK else reason
        code = EXIT_OK
    verdict = NOTHING if not measured and code == EXIT_OK else VERDICT_NAME[code]
    turn.over()     # a phone that could not be given back
    reason = re.sub(r"a keeper waits in the phone's line \(.*?, pid \d+, queued [^)]*\)(: \S+\.queue)?", DAY_WAITS, reason)
    if turn.waits:
        reason += f"; another program waited {', '.join(str(math.ceil(s / 60)) for s in turn.waits)} min for the phone"
    if not dry:
        ledger({"started": started, "ended": time.strftime("%F %T"), "device": key, "campaign": camp or "",
                "verdict": verdict, "reason": f"by day: {reason}", "exit": code,
                "minutes": round((time.time() - t0) / 60, 1), "attempt": 1})
    log(f"=== done: {verdict} ({reason}) exit {code}" + ("; the phone's next night posts it" if measured and code == EXIT_OK else ""))
    return code


def day_waits():
    """What the sittings by day (§19) made other programs wait so far -> one line, from the ledger."""
    try:
        with open(os.path.join(LOG_DIR, "ledger.tsv"), encoding="utf-8", errors="replace") as fh:
            rows = [dict(zip(("started", "ended", "device", "campaign", "verdict", "reason"), ln.rstrip("\n").split("\t"))) for ln in fh]
    except FileNotFoundError:
        rows = []
    # a sitting whose first list was stopped has no campaign: its wait counts all the same
    rows = [r for r in rows if r.get("reason", "").startswith("by day: ") and (r.get("campaign") or DAY_WAITED_RE.search(r["reason"]))]
    if not rows:
        return "by day: no sitting yet"
    said, every = [], []
    for key in sorted({r["device"] for r in rows}):
        mine = [r["reason"] for r in rows if r["device"] == key]
        waits = [int(n) for m in map(DAY_WAITED_RE.search, mine) if m for n in m[1].split(", ")]
        every += waits
        said.append(f"{key} {len(mine)} sitting{'s' * (len(mine) > 1)}, " + (
            f"another program waited {len(waits)} time{'s' * (len(waits) > 1)} ({', '.join(map(str, waits))} min)" if waits
            else "nobody waited"))
    return (f"by day since {min(r['started'] for r in rows)[:10]}: {'; '.join(said)}; longest wait {max(every, default=0)} min, "
            f"all together {sum(every)} min")


def morning_lines(now, claimed=False, note="lines"):
    """Once at the morning firing, after the night's posts. A second report reads the same note. A session that runs from this checkout
    is not waited for: the count reads committed records, and the post of that session waits for the lock. A cloud week that comes in
    later (take_weeks) starts it again, with a NOTE of its own: the morning's stays as it was."""
    from bench_common import atomic_write
    import dashboard_post as post

    note = Path(LOG_DIR, f"{note}-{now:%F}.txt")
    try:
        if not switches.read(SWITCH).values["renew_lines"]:
            return ""
        if not claimed and note.exists():
            return note.read_text()
        note.parent.mkdir(parents=True, exist_ok=True)
        with line_lock(note, wait_s=2100):
            if not claimed and note.exists():
                return note.read_text()
            try:
                gate = host_gate_env()
                with host_stage("renew comparison lines", MIN_TRANSFER, env=gate, logger=log):
                    if window_open(gate):
                        raise RuntimeError("a measurement still holds the host")
                    lock, holder = post.take_lock(ROOT, 300)
                    if lock is None:
                        raise RuntimeError("another post still holds the checkout")
                    with lock, tempfile.TemporaryDirectory() as tmp:
                        text = post.post_lines(ROOT, post.load_switch(SWITCH), tmp) or post.renew_lines.UNCHANGED
            except Exception as e:  # the records are already posted and the morning sheet must still go out
                text = "Line renewal failed. " + one_line(str(e).removeprefix("Line renewal failed. "), 320)
            text = re.sub(r"/[^ '\n]+/", "", text)
            with atomic_write(str(note)) as out:
                out.write(text)
            return text
    except Exception as e:
        return f"Line renewal failed. {type(e).__name__} reading the switch or daily note."


def morning_check_missed():
    """The morning check (scripts/night_report.py, docs/morning-check-v1.md) when the last whole report is more than a day
    old: its own agent is not loaded, or it broke. It only reads. Started and not waited for: this process is a sitting to
    every post (running_drivers), and launchd starts no firing while it lives."""
    try:
        with open(os.path.join(LOG_DIR, "morning-check.out"), "a") as out:
            subprocess.Popen([sys.executable, os.path.join(ROOT, "scripts", "night_report.py"), "--if-missed"], cwd=ROOT,
                             stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, start_new_session=True)
    except (OSError, subprocess.SubprocessError) as e:
        log(f"morning check: not run ({type(e).__name__})")


def import_cloud_weeks(settings):
    """Run the importer for at most an hour, and collect its words even if it is cut."""
    cmd = [sys.executable, "-u", os.path.join(ROOT, "scripts", "cloud_week_import.py"), "--new", settings]
    with tempfile.TemporaryFile() as output:
        with subprocess.Popen(cmd, cwd=ROOT, stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT,
                              start_new_session=True) as child:
            try:
                code = child.wait(timeout=CLOUD_WEEK_TIMEOUT_S)
            except subprocess.TimeoutExpired:
                code = None
            finally:
                if child.returncode is None:
                    # macOS answers EPERM for a group whose processes have all ended and wait to be collected
                    with contextlib.suppress(ProcessLookupError, PermissionError):
                        os.killpg(child.pid, signal.SIGKILL)
                    child.wait()
        output.seek(0)
        return code, output.read().decode("utf-8", "replace")


def cloud_week_result(settings):
    """Wait for the timing run, then return the import's exit, ledger state and words."""
    try:
        if not os.path.isfile(settings):
            raise OSError()
        with open(settings, "rb"):
            pass
    except (OSError, ValueError):
        return EXIT_CONFIG, "CONFIG", f"cannot read the settings file {settings}"
    try:
        with stoppable():
            timing = adb_throttle.TimingRun(timing_run_file())
            while timing.on():
                time.sleep(timing.POLL_S)
            code, words = import_cloud_weeks(settings)
    except OSError as e:
        return EXIT_CONFIG, "CONFIG", f"cannot start the importer: {e}"
    if code is None:
        return EXIT_TIMEOUT, "TIMEOUT", words or "the import was cut after 60 minutes"
    return code, CLOUD_WEEK_VERDICTS.get(code, "REFUSED"), words or f"the importer gave no output (exit {code})"


def take_weeks():
    """Take finished cloud weeks in a firing of their own, with one ledger line for each start."""
    settings = local_path("cloud_week_settings")
    if not settings:
        return EXIT_OK
    settings = os.path.join(ROOT, settings)
    started, began = time.strftime("%F %T"), time.monotonic()
    other = device_lock(CLOUD_WEEK)
    try:
        if other:
            code, verdict, words = EXIT_BUSY, "BUSY", f"another cloud week import is running (pid {other})"
        else:
            code, verdict, words = cloud_week_result(settings)
        taken = re.search(r": taken\b", words)       # one of several weeks, even where another one was refused or held
        words = one_line(words)
        ledger({"started": started, "ended": time.strftime("%F %T"), "device": CLOUD_WEEK, "verdict": verdict,
                "reason": words, "exit": code, "minutes": round((time.monotonic() - began) / 60, 1),
                "attempt": 1}, checkout=False)
        log(f"{CLOUD_WEEK}: {verdict} ({words})")
    finally:
        if other is None:
            _unlock(f".job.lock.{CLOUD_WEEK}")
    if taken:       # the morning's renewal is over: the new week would wait for the next one
        log(f"{CLOUD_WEEK}: comparison lines: {morning_lines(datetime.date.today(), True, 'lines-cloud-week') or 'their renewal is off'}")
    return code


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("device", help="device key from schedule.json, or 'auto' (the pending "
                                   "device whose last admitted session is oldest)")
    ap.add_argument("--schedule", default=SCHEDULE)
    ap.add_argument("--cells", help="override the cells file (single-file mode)")
    ap.add_argument("--suffix", help="campaign-name suffix (e.g. -retake) so a second run on the "
                                     "same day does not land in that day's campaign dir")
    ap.add_argument("--comparison", metavar="MANIFEST",
                    help="with --cells on a phone: a comparison's manifest (scripts/compare.py), copied into each "
                         "campaign dir as compare.json so the public summary leaves the sitting out")
    ap.add_argument("--part", metavar="TAG",
                    help="on a device whose weekly set is in parts (schedule.json \"parts\"): run this "
                         "part (default: the first part with no admitted session this week). Not with "
                         "auto or --cells, but with an iPhone's --evening-send: bring this part's models now, at any hour")
    ap.add_argument("--dry-run", action="store_true",
                    help="preflight and print the plan; take no hold, capture nothing")
    ap.add_argument("--once", action="store_true",
                    help="no busy polling / abort retry — one attempt")
    ap.add_argument("--from-firing", action="store_true", help=argparse.SUPPRESS)     # queue_sittings alone writes this
    ap.add_argument("--no-retake", action="store_true",
                    help="run no pending retake of the device before its weekly set (--cells implies it)")
    ap.add_argument("--no-beside", action="store_true",
                    help="the Mac: this sitting runs no newer release beside the pinned one (the queue's hours are too short for both)")
    ap.add_argument("--retake-only", action="store_true",
                    help="one device by its key: run its pending retakes and nothing of its weekly set")
    ap.add_argument("--no-ddp", action="store_true",
                    help="auto: no lab-unit (DDP) sitting after the attached device's")
    ap.add_argument("--only", metavar="KEY",
                    help="auto, a phone's own firing (schedule.json slots \"only\", design §12): the same choice "
                         "among this one phone; the timing queue is not asked and no lab unit runs")
    ap.add_argument("--as-installed", action="store_true",
                    help="auto --dry-run: read every phone's own firing in the slots as loaded in launchd "
                         "(what a night looks like once their plists are installed)")
    ap.add_argument("--evening-send", action="store_true",
                    help="auto --only KEY: a machine with files_at reads the files of its next lists and fetches what it "
                         "lacks (§22); a phone's evening step (§13): send the model copies of the parts expected "
                         "tonight ahead, one file per turn in the phone's line, inside schedule.json evening_send, "
                         "within the free-space floor and the send limit (--dry-run: the plan only)")
    ap.add_argument("--by-day", action="store_true",
                    help="auto --only KEY: one sitting inside the phone's hours by day (§19: the file that "
                         "ops/local-paths.json names as phone_day_hours), only while the phone is free and nobody waits "
                         "for it")
    ap.add_argument("--day-waits", action="store_true",
                    help="only say, in one line from the ledger, how long the sittings by day made other programs wait (§19)")
    ap.add_argument("--try-beside", metavar="TAG", action="append",
                    help="one phone by its key: a newer release (its beside= tag, or one of its builds) that crashed or hung on "
                         "two nights and is left out since gets another try from the phone's next sitting on (the next night's, "
                         "once this one's time for newer releases is used up). Writes that down and ends")
    ap.add_argument("--starts", action="store_true",
                    help="load what this command loads before it looks at a phone, then end (exit 0): a firing asks "
                         "this of a new commit of main before its checkout moves there")
    ap.add_argument("--release-morning", action="store_true",
                    help="auto --only KEY, a machine of its own: the firing of a release morning (section 23): its lists when "
                         "a new release waits for them and the machine is free, else one ledger line")
    ap.add_argument("--take-weeks", action="store_true", help="auto: bring finished cloud weeks from their bucket")
    ap.add_argument("--post-page-out", metavar="DIR",
                    help="the post builds the page into DIR/<the sitting's last campaign> "
                         "(scripts/dashboard_post.py --page-out)")
    ap.add_argument("--no-page-commit", action="store_true",
                    help="the post commits nothing in the page repo (scripts/dashboard_post.py --no-page-commit)")
    ap.add_argument("--hold-held-by", type=int, metavar="PID",
                    help="the device hold is held by this live pid (a keeper that queued for the "
                         "phone): the job neither acquires nor releases it; exit 2 when the pid is "
                         "dead or the hold names another pid. Not with auto")
    ap.add_argument("--no-post", action="store_true",
                    help="print the post command after a sitting that exits 0 and run nothing: no "
                         "check, commit, page or push (a person runs it after review)")
    ap.add_argument("--trial", action="store_true",
                    help="this list only tries the way: its SESSION.json says so, and no post, neither this one nor a later one, "
                         "brings it to this repository's main (docs/dashboard-autopilot-v1.md)")
    ap.add_argument("--leftover", choices=sorted(HOST_RUNNERS), help=argparse.SUPPRESS)   # leftovers() alone calls this
    ap.add_argument("--release-by", metavar="HH:MM|none",
                    help="give the hold back by this local time (the first after this invocation began) "
                         "instead of the device's schedule.json release_by; none: no such time")
    args = ap.parse_args()
    if args.take_weeks:
        if args.device != "auto" or any(value != ap.get_default(name) for name, value in vars(args).items()
                                       if name not in ("device", "take_weeks")):
            ap.error("--take-weeks: with auto alone")
        return take_weeks()
    if args.hold_held_by is not None and args.device == "auto":
        ap.error("--hold-held-by names one device's hold: not with auto")
    if args.only is not None and args.device != "auto":
        ap.error("--only restricts auto's choice to one phone: only with auto (a device by its key runs whatever "
                 "its week)")
    if args.as_installed and not (args.device == "auto" and args.dry_run and args.only is None):
        ap.error("--as-installed reads the own firings as loaded for the shared firing's dry run: only with "
                 "auto --dry-run, without --only")
    if args.release_by is not None and args.release_by.lower() != "none" and not RELEASE_BY_RE.match(args.release_by):
        ap.error(f"--release-by {args.release_by}: HH:MM local time, or none")
    # a firing by day stays on what the evening step prepared: a newer main can name a side build that is not on the phone. But for the
    # day a release's lines came: they are on main, and its build is sent before they run (repeat_moved.day)
    if FROM_COMMAND_LINE and args.device == "auto" and not args.dry_run and not args.starts and not args.day_waits and (
            not args.by_day or repeat_moved.landed(sys.modules[__name__], datetime.date.today())):
        begin_on_main(args.only if args.evening_send else None)     # once: it starts this command again
    # the invocation's start: a sitting's release_by is the first after it (release_deadline)
    args.started_at = datetime.datetime.now()
    global HOLD_KEEPER, NO_POST, SEND_LIMIT, NO_SEND, LINE_PREVIEW, TRIAL
    HOLD_KEEPER = args.hold_held_by
    NO_POST, TRIAL = args.no_post, args.trial

    try:
        schedule = json.load(open(args.schedule))
        device_ids.merge(schedule.get("devices", {}))  # the ids live on this host (scripts/device_ids.py)
        register_devices(schedule)
        check_parts(schedule)
        schedule, gone = without_gone(schedule)
        check_extra_catalogs(schedule)
        check_release_by(schedule)
        check_slots(schedule)
        check_for_now(schedule)
        SEND_LIMIT = check_send_limit(schedule.get("pc_send_limit"))
        NO_SEND = check_no_send(schedule.get("no_send_window"))
    except (OSError, ValueError) as e:
        print(f"schedule unreadable: {e}", file=sys.stderr)
        # one line in any case: ./bench writes it for a firing that it started, else it is written here
        if os.environ.pop(ENDED_ENV, None) is None and not args.dry_run and not args.evening_send:
            now = time.strftime("%F %T")
            ledger({"started": now, "ended": now, "device": args.only or args.device, "campaign": "",
                    "verdict": VERDICT_NAME[EXIT_CONFIG], "reason": f"schedule unreadable, the job does not start with it: {one_line(e, 300)}",
                    "exit": EXIT_CONFIG, "minutes": 0.0, "attempt": 1})
        return EXIT_CONFIG
    os.environ[BY_ENV] = started_by(schedule, args)
    if args.device == "auto" and not (args.dry_run or args.starts or args.evening_send) and os.path.abspath(args.schedule) == SCHEDULE:
        note_start("firing", args.only or "auto", f"{args.started_at:%F %T}")
        NOTED.append(args.only or "auto")
    for k, lists in gone.items():
        print(f"WARN {k}: {gone_words(lists)}", file=sys.stderr)
    if args.leftover:
        leftover(args.leftover, schedule, args)
        return EXIT_OK
    auto = args.device == "auto"
    machine = schedule.get("devices", {}).get(args.only if auto else args.device) or {}
    if args.release_morning and not (auto and machine.get("platform") in HOST_RUNNERS and not args.cells and args.part is None):
        ap.error("--release-morning: with auto --only <a machine of its own> alone")
    if machine.get("platform") in HOST_RUNNERS:
        # a machine of its own, by its own firing (auto --only <key>) or by hand (<key>): its module runs its week, or with
        # --evening-send looks at the files of its next lists
        if args.evening_send and not machine.get("files_at"):
            ap.error("--evening-send: schedule.json names no files_at for this machine")
        if args.starts:
            host_runner(machine["platform"])
            return starts(schedule)
        return host_runner(machine["platform"]).firing(schedule, args.only if auto else args.device, machine, args)
    if auto and args.only is None and not args.dry_run and not args.starts:
        leftovers(schedule, sys.argv[1:])
    if args.only is not None:
        odev = schedule.get("devices", {}).get(args.only)
        if odev is None or odev.get("platform") not in FIRING_PLATFORMS:
            ap.error(f"--only {args.only}: " + ("no device key of the schedule" if odev is None else
                     f"not a phone (platform {odev.get('platform')}); the Mac's week goes through the timing "
                     "queue the shared firing asks, a lab unit runs after the shared firing"))
    if args.starts:
        return starts(schedule)
    if args.try_beside:
        if auto or schedule.get("devices", {}).get(args.device, {}).get("platform") != "android":
            ap.error("--try-beside: with one Android phone by its key")
        return try_beside(args.device, args.try_beside)
    # a dry run of a phone's own firing shows the line it would join (§13); the firing itself is own_firing()
    args.line_preview = bool(auto and args.only is not None and args.dry_run and not args.by_day
                             and schedule.get("own_firing_line", True))
    LINE_PREVIEW = args.line_preview
    if args.evening_send:
        tags = ([p["tag"] for p in device_parts(odev)] if auto and args.only is not None and odev["platform"] == "iphone" else [])
        if not auto or args.only is None or args.cells or args.retake_only or args.part not in (None, *tags):
            ap.error("--evening-send: with auto --only <phone key> alone; for an iPhone also with --part TAG"
                     + (f" ({', '.join(tags)})" if tags else ""))
        code = evening_send(schedule, args)
        if behind() and not args.dry_run:       # it writes no line of its own
            log(behind())
            at = f"{args.started_at:%F %T}"
            ledger({"started": at, "ended": time.strftime("%F %T"), "device": args.only, "campaign": "", "verdict": "EVENING",
                    "reason": f"evening send exit {code}", "exit": code, "attempt": 1,
                    "minutes": round((datetime.datetime.now() - args.started_at).total_seconds() / 60, 1)})
        if not args.dry_run:
            ask_public_files()
        return code
    args.older_schedule = schedule
    schedule = schedule_at(schedule, args.started_at)
    if args.day_waits:
        print(day_waits())
        return EXIT_OK
    if args.by_day:
        if not auto or args.only is None or args.cells or args.part is not None or args.retake_only or args.release_by:
            ap.error("--by-day: with auto --only <phone key> alone")
        return day_firing(schedule, args)
    if args.retake_only and (auto or args.cells or args.no_retake or args.part is not None):
        ap.error("--retake-only runs one device's pending retakes: not with auto, --cells, --part or --no-retake")
    if args.part is not None and (auto or args.cells):
        ap.error("--part names a part of one device's weekly set: not with auto or --cells")
    # auto chooses in its loop, under the choice lock: no probe of every device before it (a probe takes and
    # lets go of each device lock, and the firings of 02:00 start together, §12)
    key, dev, _ = (None, None, []) if auto else resolve_device(schedule, args.device)
    if args.comparison is not None:
        if auto or not args.cells or dev.get("platform") not in ("android", "iphone"):
            ap.error("--comparison goes with one phone and --cells")
        try:
            with open(args.comparison, encoding="utf-8") as fh:
                manifest = json.load(fh)
        except (OSError, ValueError) as e:
            ap.error(f"--comparison {args.comparison}: {e}")
        if not isinstance(manifest, dict):
            ap.error(f"--comparison {args.comparison}: not a comparison manifest")
    if not auto and dev.get("platform") == "ddp" and HOLD_KEEPER is not None:
        ap.error("--hold-held-by: a lab unit (platform ddp) has no hold")
    if args.retake_only and dev.get("platform") == "ddp":
        ap.error("--retake-only: a lab unit (platform ddp) has no retakes")
    tags = [p["tag"] for p in device_parts(dev)] if not auto else []
    if not auto and dev.get("release_sitting"):
        tags.append("release")
    if args.part is not None and args.part not in tags:
        ap.error(f"--part {args.part}: the weekly set of {key} has "
                 + (f"the parts {', '.join(tags)}" if tags else "no parts"))
    if not args.dry_run and not auto:
        other = device_lock(key)
        if other:
            print(f"a dashboard sitting is already running on {key} (pid {other}); exit {EXIT_BUSY}")
            return EXIT_BUSY
    open_log("auto" if auto else key)
    if not args.cells and not args.retake_only:
        say_gone(schedule, gone, args)
    if auto:
        night_began(schedule, args)
    if not auto and dev.get("platform") == "ddp":
        # a lab unit by hand: its sitting, ledger line and post (no retake, no busy poll, one attempt)
        return ddp_slot(schedule, key, dev, args, cells=args.cells, suffix=args.suffix)

    if auto and args.only is not None and not args.dry_run and not args.once and schedule.get("own_firing_line", True):
        # a phone's own firing waits in the phone's line, one sitting per part (§13)
        code = own_firing(schedule, args)
        if os.path.abspath(args.schedule) == SCHEDULE and not getattr(args, "spare", None):      # it waits for this host, and the next slot comes
            send_left(False)
        return code
    SHARED[0] = bool(auto and args.only is None)
    retry = schedule.get("retry", {})
    poll = float(retry.get("busy_poll_minutes", 15)) * 60
    window = float(retry.get("busy_window_minutes", 120)) * 60
    max_attempts = int(retry.get("max_attempts_per_slot", 2))
    abort_wait = retry.get("abort_retry_after_minutes", {})
    t0 = time.time()
    attempt_no, code, reason, camp = 1, EXIT_CONFIG, "", ""
    sitting = []      # the campaign dirs of the last attempt (its SESSION.json dirs), for the post step
    started = time.strftime("%F %T")
    tried = {}        # auto: key -> (state, detail) for devices passed over this firing
    pinned = False    # auto: an abort retry stays on the device it aborted on
    retaken = set()   # devices whose pending retakes this firing has run (one retake sitting each)
    retake_only = args.retake_only   # or auto chose a device for its retake: its weekly set is done this week
    queue_asked = False   # auto: the timing queue is asked once a firing (queue_sittings)
    own_ledger = False    # the retake sitting wrote the firing's ledger line; nothing else ran
    while True:
        if auto and not pinned:
            now = datetime.datetime.now().astimezone()
            if not args.dry_run:
                choose_lock()
            # the phones whose own firing launchd holds now, read with the choice lock held (§12): the shared
            # firing leaves them to it
            own = (own_firings(schedule, loaded=(lambda label: True) if args.as_installed else None)
                   if args.only is None else {})
            try:
                key, dev, report = resolve_device(schedule, "auto", exclude=tried, now=now,
                                                  retakes={} if (args.cells or args.no_retake) else None,
                                                  only=args.only, own=own, line=args.line_preview,
                                                  late=not args.dry_run and args.release_by is None)
                if key and not args.dry_run:
                    other = device_lock(key)
                    if other:  # taken between the probe and now: pass it over
                        for e in report:
                            if e["key"] == key:
                                e.update(state="busy", detail=f"a sitting started on it (pid {other})")
                        tried[key] = ("busy", f"a sitting is running on it (pid {other})")
                        key = dev = None
                # under the choice lock: the firings that start at the same minute (§12) log their choices whole
                log_report(now, report, key, args.only)
            finally:
                if not args.dry_run:
                    choose_unlock()
            # the shared firing alone asks the timing queue for the Mac (one sitting at a time there)
            if not queue_asked and args.only is None:
                queue_asked = True
                asking = None if args.dry_run else _try_lock(".job.lock.queue")
                if asking:
                    log(f"queue: another firing asks the timing queue (pid {asking}); not asked twice")
                else:
                    try:
                        queue_sittings(schedule, report, dry=args.dry_run,
                                       flags=[f for f, on in (("--no-post", args.no_post), ("--no-retake", args.no_retake),
                                                             ("--no-page-commit", args.no_page_commit), ("--trial", args.trial)) if on]
                                       + (["--post-page-out", args.post_page_out] if args.post_page_out else []))
                    finally:
                        _unlock(".job.lock.queue")
            if not key:
                # a phone its own firing takes is not this firing's to wait for or to report
                busy = [e["key"] for e in report if e["state"] == "busy" and not e.get("own")]
                notready = [e for e in report if e["state"] == "not-ready" and not e.get("own")]
                if busy and not (args.once or args.dry_run) and time.time() - t0 + poll <= window:
                    log(f"pending devices busy ({', '.join(busy)}) — choosing again in "
                        f"{poll/60:.0f} min")
                    time.sleep(poll)
                    tried = {k: v for k, v in tried.items() if v[0] != "busy"}
                    continue
                late = [e for e in report if e["state"] == "waiting" and (e["key"] in tried or "too late:" in e["detail"])]
                if notready:
                    code, reason = EXIT_DEVICE, "; ".join(f"{e['key']}: {e['detail']}" for e in notready)
                elif busy:
                    code, reason = EXIT_BUSY, "busy: " + ", ".join(busy)
                elif late or (args.only and any(e["state"] == "waiting" for e in report)):
                    code, reason = EXIT_OK, "nothing to measure now: " + "; ".join(
                        f"{e['key']}: {e['detail']}" for e in (late or report))
                else:
                    code, reason = EXIT_OK, "nothing pending this week"
                own_keys = [e["key"] for e in report if e.get("own")]
                if own_keys:
                    reason += f"; their own firings take {', '.join(own_keys)}"
                break
            open_log(key)
            log(f"auto chose {key} (the decision is in {datetime.date.today().isoformat()}-auto.log)")
            retake_only = any(e["key"] == key and e.get("weekly_done") for e in report)
        late = None   # TooLate: the device's release_by leaves no room for this sitting's first runs (§11)
        if key not in retaken and not (args.cells or args.no_retake):
            # stage 3a: the device's pending retakes as their own sitting before its weekly set
            retaken.add(key)
            try:
                rcode = retake_sitting(schedule, key, dev, args, weekly_follows=not retake_only)
            except (TooLate, FloorShort) as e:
                retaken.discard(key)    # nothing ran: no ledger line, no retake attempt
                late = e
            if late is None and rcode == EXIT_BUSY:
                retaken.discard(key)    # taken again with the device, after the busy poll
            if late is None and rcode in (EXIT_BUSY, EXIT_DEVICE) and auto and not pinned:
                tried[key] = ("busy" if rcode == EXIT_BUSY else "not-ready",
                              f"its retake sitting: {VERDICT_NAME[rcode]}")
                _unlock(f".job.lock.{key}")
                open_log("auto")
                continue
            if late is None and retake_only:
                code = EXIT_OK if rcode is None else rcode
                reason = ("the retake sitting only: the weekly set is done this week" if rcode is not None
                          else "nothing to retake (expired or superseded, or the retake state unusable: the log says which)")
                camp, sitting, own_ledger = "", [], True
                break
        if late is None:
            sitting = []
            try:
                code, reason, camp, sitting = attempt(schedule, key, dev, attempt_no, args)
            except (TooLate, FloorShort) as e:
                late = e
            except Busy as e:
                code, reason = EXIT_BUSY, str(e)
                log(f"BUSY: {e}")
            except NotReady as e:
                code, reason = EXIT_DEVICE, str(e)
                log(f"DEVICE: {e}")
            except ConfigError as e:
                code, reason = EXIT_CONFIG, str(e)
                log(f"CONFIG: {e}")
        if late is not None:
            short = isinstance(late, FloorShort)    # the phone's free space, a person's to look at, not the time
            log(f"{'DEVICE' if short else 'TOO LATE'}: {late}")
            if auto and not pinned:
                # passed over for this firing, not polled again: the time to release_by only gets shorter
                tried[key] = ("not-ready" if short else "waiting", str(late))
                _unlock(f".job.lock.{key}")
                open_log("auto")
                continue
            # by key: busy (exit 3), not ready for a floor (5); an abort retry that no longer fits keeps the abort's verdict
            code, reason = ((EXIT_ABORTED, f"{reason}; the retry not started: {late}") if pinned else
                            (EXIT_DEVICE if short else EXIT_BUSY, str(late)))
            break
        if code == EXIT_BUSY and sitting and reason.startswith("release_by "):
            break       # the anchor phase ran; the payload stays for a later firing and this sitting gets its ledger line
        if auto and not pinned and code in (EXIT_BUSY, EXIT_DEVICE):
            # pass over this device now; a busy one is reconsidered after the poll
            tried[key] = ("busy" if code == EXIT_BUSY else "not-ready", reason)
            sitting = []      # its whole parts are noted (owe_post) and go with what the phones owe
            _unlock(f".job.lock.{key}")
            open_log("auto")
            continue
        if args.dry_run or args.once or code in (EXIT_OK, EXIT_DEVICE, EXIT_TIMEOUT, EXIT_CONFIG):
            break
        if code == EXIT_BUSY:
            if time.time() - t0 + poll > window:
                log("busy window exhausted — giving up this slot")
                break
            log(f"retrying in {poll/60:.0f} min")
            time.sleep(poll)
            continue
        if code == EXIT_ABORTED:
            if attempt_no >= max_attempts:
                log("max attempts reached — giving up this slot")
                break
            if lasting(reason):
                log(f"aborted ({reason}) — another try would meet the same: giving up this slot")
                break
            wait = float(abort_wait.get(reason.partition(":")[0], 30)) * 60
            log(f"aborted ({reason}) — retrying once in {wait/60:.0f} min")
            time.sleep(wait)
            attempt_no += 1
            pinned = True
            continue
        break
    ended = time.strftime("%F %T")
    # a firing that found nothing pending is the normal nightly case: log only, unless it read the lists of a checkout that
    # stayed behind origin/main
    nothing = auto and not key and code == EXIT_OK
    if not args.dry_run and not own_ledger and (not nothing or behind()):
        # an own firing's busy or not-ready line names its phone (§12)
        ledger({"started": started, "ended": ended, "device": key or args.only or "auto", "campaign": camp or "",
                "verdict": NOTHING if nothing else VERDICT_NAME.get(code, str(code)), "reason": reason,
                "exit": code, "minutes": round((time.time() - t0) / 60, 1),
                "attempt": attempt_no})
    log(f"=== done: {VERDICT_NAME.get(code, code)} ({reason}) exit {code}")
    # after the ledger line and outside the hold (attempt() released it): the sitting's
    # campaign dirs to the post step; nothing it does changes `code` or the line above
    for k in owing_phones(schedule, key, own if auto and args.only is None else None):
        take_owed(k, schedule["devices"][k], args, sitting)
    leave_post(key, dev, args, code, sitting)
    if key:     # the device is free: what is left waits for this host's measurement window, and the device's next list does not wait for that
        _unlock(f".job.lock.{key}")
    after_phone()
    if auto and not args.no_ddp and args.only is None:
        # the lab units after the attached device's sitting (the shared firing only: a phone's own firing runs none, §12)
        ddp_after(schedule, args)
    SHARED[0] = False
    if auto and args.only is None and not args.dry_run and os.path.abspath(args.schedule) == SCHEDULE:
        send_left(False)
        morning_check_missed()
    return code


if __name__ == "__main__":
    FROM_COMMAND_LINE = True
    EXIT = main()
    for FIRED in NOTED:
        note_start("end", FIRED)
    # A leftover or a cloud week import leaves its own line when it has work.
    if behind() and LINE_ENV not in os.environ and not {"--leftover", "--take-weeks"}.intersection(sys.argv):
        ledger({"started": time.strftime("%F %T"), "ended": time.strftime("%F %T"), "campaign": "", "verdict": NOTHING, "exit": EXIT,
                "device": sys.argv[sys.argv.index("--only") + 1] if "--only" in sys.argv[:-1] else "auto",
                "reason": f"no line of its own, exit {EXIT}", "minutes": 0, "attempt": 1})
    if os.environ.get(ENDED_ENV):       # this firing has said how it ended, or had nothing to say
        with open(os.environ[ENDED_ENV], "w") as ENDED:
            ENDED.write(f"{EXIT}\n")
    sys.exit(EXIT)

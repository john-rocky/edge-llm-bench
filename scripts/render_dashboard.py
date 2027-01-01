#!/usr/bin/env python3
"""Render the dashboard table — the display surface behind the recurring job.

  ./bench dashboard                       # -> DASHBOARD.md + .dashboard/dashboard-v1.{csv,json}
  python3 scripts/render_dashboard.py --cells matrices/dashboard-text-v1.cells --stale-days 10   # one list alone
  python3 scripts/render_dashboard.py --check      # CI: render into a temp dir, exit 1 on error

One row per (device, model, arm, task, context-tokens) cell of the cells FILE,
filled from results/summary/device-runs.csv through render_leaderboard.arm_row —
the one aggregation (latest capture session per cell, never pooled across
sessions, firstEver rows excluded) — so the dashboard, LEADERBOARD.md and the
charts cannot show two numbers for one cell. A cell with context-tokens= reads
only the rows recorded at that allocation (the long-context ladder is three
cells, not one pooled cell); a cell without it reads every row of its key.

Without --cells the table holds every list of the schedule, each on the devices it runs on, and the lists that run when a model
or a version is new. A place without a number says why (scripts/gaps.py): left out with the reason, not measured yet with
the next turn, or in no list. The last lines say what is not in it.

A clone without results/raw (the README's) gives the same table: the summary says which sessions do not count.

What this adds over LEADERBOARD.md:
  - the cells file is the authority: a cell with no rows renders "not yet
    measured", an exclude= cell renders its reason (failed-runs-stay), an
    exclude-on=<device key>:<reason> cell renders its reason on the devices it
    names (schedule.json key -> the identifier the rows carry) and its number
    everywhere else, and rows that are not in the file are not shown.
  - session admission: a campaign whose SESSION.json (written by
    scripts/dashboard_job.py) says "admitted": false is dropped BEFORE arm_row
    picks the latest session, so an aborted sitting never displaces the last
    admitted one. Campaigns without SESSION.json (the first passes, hand-run
    sessions) stay admitted, as they were.
  - staleness: a cell older than --stale-days carries "stale", so a missed
    weekly slot shows in the table and not only in the job ledger.
  - text check (text-check-rule): arm_row keeps runs whose decoded text
    failed the check out of the pool; a cell left with no headline number
    for that reason renders "— (not counted: <flags> (k of N runs))"
    (status text-fail), and the detail table's "text fail" column says how
    many runs of a measured cell left the pool (— = the text was not checked).
  - runs that ended badly (run-ended-rule): arm_row keeps a run out whose flags
    say it crashed, timed out, produced other token counts than the cell's or ran
    on another device (scripts/run_flags.py). A cell left with no headline number
    for that reason renders "— (no valid run: <flags> (k of N runs))" (status
    run-ended); a number over the runs that are left carries
    "✕ left out: <flags> (k of N runs)", and the "left out" column repeats it.
  - CPU cap (cpu-cap-rule): arm_row keeps runs during which the clock ceiling
    of a CPU the engine ran on fell more than CPU_CAP_MAX_DROP_PCT (15 %) below
    its hardware maximum out of the pool the same way; a cell left with no
    headline number for that reason renders
    "— (no valid run: cpu-capped >15 % (k of N runs))" (status cpu-capped), and
    the "cpu capped >15 %" column says how many runs left the pool (— = caps
    not read). Runs under a shallower cap pool: the number carries
    "◇ cpu-capped ≤15 % (k of N runs)" and the "cpu capped, counted" column
    says how many of the pool's runs ran under one. On an Android NPU or GPU
    arm (render_leaderboard.CPU_CAP_EXEMPT_ARMS) every capped run pools: the
    number carries "◇ cpu-capped, counted (accelerator arm), max drop D %
    (k of N runs)", D the largest fall among them. On an Android long-input
    CPU task (a fixed input of 1,024 tokens or more) every capped run also
    pools, marked with the largest fall.
  - no ranking: one grid per (device, task), rows in cells-file order
    (light -> heavy; a context-tokens= cell gets its own row per allocation),
    arm columns in a fixed alphabetical order. The recipe (artifact, quantization, engine pin)
    sits next to every number (quant-per-arm-rule); cold and warm are named,
    never mixed (cold-warm-split).

Every output is LOCAL and gitignored: the rendered table is cross-runtime
standings, which this repo does not publish (CLAUDE.md, since
2026-08-27). Paste it where it is needed or read it here.
"""
import argparse
import csv
import datetime
import functools
import glob
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "history_page"))
from bench_common import (TEXT_KINDS, matches_prompt, prompt_key, text_prompt, DEVICE_DISPLAY, GET_ALL_RECORDS, in_cells, METAL_ARM, engine_words, share_of_rows, artifact_entry, atomic_write, bandwidth_beside, bandwidth_ceiling,  # noqa: E402
                          bandwidth_utilization, fmt_bw, left_out_records, logical_model, drafter_of, plain_arm, KNOWN_WRONG, KNOWN_WRONG_HEAD, release_of_stamp)
# REGIME, PROTOCOL_TASK_PREFIX and headline_regime live in render_leaderboard since 2026-11-06
# (arm_row reads prefill and TTFT by the same rule); imported here under the same names,
# so `from render_dashboard import headline_regime` / `REGIME` (dashboard_job.py,
# regression_watch.py, the dashboard page's build.py) reads the one rule as before
from render_leaderboard import (CPU_CAP_EXEMPT_ARMS, CPU_CAP_MAX_DROP_PCT,  # noqa: E402,F401
                                PROTOCOL_TASK_PREFIX, REGIME, SECOND_PASS_PLATFORMS, arm_row,
                                counts_at_any_fall, headline_regime, rising_reason, run_ended_reason, first_full_pass, prompt_fields, prompt_text, ttft_note, long_answers, long_answer,
                                would_pool, form_model)
import set_aside  # noqa: E402
from reasons import FILE_ONLY, LIST_ONLY, reason_text  # noqa: E402
from validate_cells import (MAC_BESIDE_PROGRAMS, METAL_BUILD, MAC_BESIDE_RUNTIMES, KEEPS_LAST_NUMBER, is_release, parse_exclude_on,  # noqa: E402
                            parse_line, sampler_of)
import fastest_forms  # noqa: E402
from render_leaderboard import (marked_value, sampler_detail, table_notes, CACHE_NOTE, CEILING_NOTE, HELPER_OFF, MEM_APART_NOTE, mem_note, file_note, file_of, login_note, read_files, MARK_LEGEND, START_DROP, apart_mark, beside_mark, cell_row,  # noqa: E402
                                faster_form, headline_reply, headline_state, mlx_words, note_beside, runtime_name,
                                with_place, text_fail_reason, unlike_marks, newer_than_pin)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_CELLS = os.path.join("matrices", "dashboard-text-v1.cells")
DEFAULT_SCHEDULE = os.path.join("ops", "dashboard-v1", "schedule.json")
SUMMARY_CSV = os.path.join(ROOT, "results", "summary", "device-runs.csv")
ANDROID_PINS = os.path.join(ROOT, "android", "engine-pins.json")
# cells-file platform token -> device-runs.csv platform value
CSV_PLATFORM = {"ios": "ios", "mac": "mac", "android": "android", "windows": "windows", "linux": "linux"}


# the cpu-cap-rule line as the tables print it ("15 %"); the value lives in render_leaderboard
CAP_LINE = f"{CPU_CAP_MAX_DROP_PCT:g} %"


def rel(p):
    return os.path.relpath(p, ROOT)


def arm_of(plat, runtime, opts):
    """_arm_of, and behind it which half of a pair with and without a helper model a row with drafter= is (run_cell.arm_name)."""
    return _arm_of(plat, runtime, opts) + (f"-drafter-{opts['drafter']}" if opts.get("drafter") else "")


def _arm_of(plat, runtime, opts):
    """The arm id as device-runs.csv records it: Android litert carries its
    backend in the runtime string (litert-lm-cpu / litert-lm-gpu / litert-lm-npu),
    and so does an Android llama.cpp side build on its npu / gpu device
    (llama.cpp-npu / llama.cpp-gpu; without backend= the row is the CPU arm,
    bare `llama.cpp`); the Mac CPU arm stamps litert-lm-cpu too, while the Mac
    GPU arm keeps the bare `litert-lm` every Apple row has carried (yardstick
    --litert-backend), or litert-lm-metal where the line asks for the build of
    the release's source with the Metal backend (engine-build=<release>-metal;
    build_summary.record_arm). onnxruntime-genai carries its backend on every platform
    (onnxruntime-genai-cpu / onnxruntime-genai-webgpu)."""
    if plat == "mac" and runtime == "litert-lm" and opts.get("backend") == "npu":
        return "litert-lm-npu"
    if plat == "mac" and runtime == "litert-lm" and METAL_BUILD.fullmatch(opts.get("engine-build", "")):
        return METAL_ARM
    if runtime == "onnxruntime-genai" and opts.get("backend"):
        return f"{runtime}-{opts['backend']}"
    if plat == "android" and runtime == "litert-lm" and opts.get("ynnpack") == "0":
        return "litert-lm-cpu-xnnpack"
    if plat in ("android", "windows", "ios") and runtime == "litert-lm" and opts.get("ynnpack") == "1":
        # a CPU row with YNNPACK asked for (cells ynnpack=1: run_cell.py --ynnpack, run_ddp_ios_lm.lay_out)
        return f"{runtime}-{opts.get('backend', 'cpu')}-ynnpack"
    if plat == "windows" and runtime == "litert-lm" and opts.get("adapter"):
        # a GPU row that names the GPU it asks Windows for (adapter=igpu: litert-lm-gpu-igpu,
        # scripts/run_windows_matrix.py ADAPTERS)
        return f"{runtime}-{opts.get('backend', 'gpu')}-{opts['adapter']}"
    if plat == "windows" and runtime == "litert-lm" and opts.get("cpu-threads"):
        # a CPU row that asks for a thread count is an arm of its own (scripts/run_windows_matrix.py)
        return f"{runtime}-{opts.get('backend', 'cpu')}-threads{opts['cpu-threads']}"
    if plat in ("android", "windows", "linux") and runtime in ("litert-lm", "llama.cpp") and opts.get("backend"):
        return f"{runtime}-{opts['backend']}"
    if plat in ("mac", "ios") and runtime in ("litert-lm", "llama.cpp") and opts.get("backend") == "cpu":
        # the iPhone app and Mac yardstick stamp litert-lm-cpu / llama.cpp-cpu when
        # --litert-backend cpu / --llama-backend cpu is passed; without backend=cpu they stay the bare GPU arm
        return f"{runtime}-cpu"
    # executorch carries its delegate on every platform (executorch-xnnpack, …;
    # docs/executorch-arm-v1.md)
    if runtime == "executorch" and opts.get("backend"):
        return f"{runtime}-{opts['backend']}"
    # the Core AI stock arm (Apple's exports on the Neural Engine) stamps core-ai-ane on Mac
    # and iPhone (CoreAIRuntime.recordRuntimeLabel; docs/coreai-arm-v1.md); the own-export
    # rows without backend= stay `core-ai`
    if plat in ("mac", "ios") and runtime == "core-ai" and opts.get("backend") == "ane":
        return "core-ai-ane"
    return runtime


def model_row(mid, file=""):
    """Dashboard row label = the model block (family + size). LOGICAL_MODELS
    keeps recipe variants apart ("Gemma 4 E2B (QAT OptiQ)") so pivots never
    pool them; here the cell key is (arm, model_id, task, allocation), nothing pools, and the
    recipe travels in the detail table — so the parenthetical comes off the
    row label. load_cells restores it where two cells of one arm would
    otherwise share a row (the CQ4 lineages case)."""
    return form_model(mid, file)


def full_model(mid, file):
    """Keep recipe names where the id names a model. A collection needs the file as well."""
    name = logical_model(mid)
    return name if name != mid else form_model(mid, file)


def ctx_key(v):
    """A KV allocation as the summary's context_tokens column spells it: digits,
    or "" for none (build_summary.context_tokens_of)."""
    v = str(v or "").strip()
    return str(int(v)) if v.isdigit() else ""


def artifact_tag(c):
    """Which artifact a cell runs, short: the file= name when the cell names one,
    else the model id after its org. Shown only where two cells share a grid slot."""
    if c["opts"].get("file"):
        return os.path.basename(c["opts"]["file"])
    return c["model_id"].split("/", 1)[-1]


def grid_heading(arms):
    return "With and without a helper model — " if drafter_of(arms[0]) else ""


def grid_sections(dcells):
    """One device's cells as [(task, arms, [(row label key, [cells per arm slot])])]:
    a grid per task, with helper pairs apart, rows = (model, allocation) in file order.
    A slot holding two cells (two artifacts of one arm on one row) keeps both —
    the grid never hides a cell of the file."""
    sections = []
    groups = {}
    for c in dcells:
        groups.setdefault((c["task"], bool(drafter_of(c["arm"]))), []).append(c)
    for (task, _), tcells in groups.items():
        arms = sorted({c["arm"] for c in tcells})
        rows = list(dict.fromkeys((c["model"], c["context_tokens"]) for c in tcells))
        grid = [((m, ctx), {a: [c for c in tcells if (c["model"], c["context_tokens"], c["arm"])
                                == (m, ctx, a)] for a in arms}) for m, ctx in rows]
        sections.append((task, arms, grid))
    return sections


def is_beside_capture(platform, arm, model, task, source):
    """Does the capture name mark a beside release, even without a matching cells row?"""
    name = os.path.basename(source or "").removesuffix(".attempt1")
    # the CPU arms of the yardstick keep the runtime's name in the capture (litert-lm_…_cpu_ctx2048.jsonl)
    base = "executorch" if arm.startswith("executorch") else plain_arm(arm).removesuffix("-cpu")
    if platform == "mac" and base in MAC_BESIDE_RUNTIMES + MAC_BESIDE_PROGRAMS:
        stem = f"{base}_{model}_{task}".replace("/", "_").replace(".", "_")
        return name.startswith(stem) and "_beside" in name[len(stem):] and name.endswith(".jsonl")
    if platform == "ios":
        return "__beside" in name and name.endswith(".json")
    if platform == "android":
        stem = f"{arm}_{model.replace('/', '_')}_{task}"
        text_stem = f"{arm}-prompt-text_{model.replace('/', '_')}_{task}"
        return name.startswith((stem, text_stem)) and "__beside" in name[len(stem):] and name.endswith(".json")
    if platform in ("windows", "linux"):
        stem = f"{arm}_{model.replace('/', '_')}_{task}"
        return name.startswith((stem + "__beside", stem + "__prompt-text__beside")) and name.endswith(".jsonl")
    return False


@functools.lru_cache(maxsize=2)
def _summary(path, _stamp):
    """{(platform, runtime, model_id, task): its rows}. The weekly job loads the cells thousands of times while it plans."""
    rows = {}
    with open(path) as fh:
        for r in in_cells(csv.DictReader(fh)):
            rows.setdefault((r["platform"], r["runtime"], r["model_id"], r["task"]), []).append(r)
    return rows


def _stamp_of(path):
    """What tells one state of a file from another, without reading it."""
    at = os.stat(path)
    return at.st_mtime_ns, at.st_size


def _by_context(rows, plat, arm, mid, task, options):
    """(the devices with a run of this row under its context-was=, {(device, session): its runs under its context-tokens=}) among ROWS
    of the summary. OPTIONS: all options of the row, as pairs."""
    opts = dict(options)
    new, was = ctx_key(opts.get("context-tokens")), ctx_key(opts.get("context-was"))
    before, since = set(), {}
    for r in rows:
        if ((r["platform"], r["runtime"], r["model_id"], r["task"]) == (plat, arm, mid, task)
                and matches_prompt(opts, r) and (not opts.get("sampler") or opts["sampler"] == sampler_of(r))
                and same_file(plat, mid, opts.get("file"), r.get("model_file"))
                and not is_beside_capture(plat, arm, mid, task, r.get("source"))):
            if ctx_key(r.get("context_tokens")) == new:
                since.setdefault((r["device"], r["campaign"]), []).append(r)
            elif ctx_key(r.get("context_tokens")) == was:
                before.add(r["device"])
    return before, since


def _gives_a_number(plat, task, mine):
    a = arm_row(mine)
    return bool(a and a["warm" if headline_regime(plat, task, a) == "warm" else "cold_median"])


@functools.lru_cache(maxsize=1024)
def _stored_by_context(path, stamp, *row):
    """_by_context of the summary, kept as long as that file stays as it is: a night's plan asks for the same few rows thousands of times."""
    return _by_context(_summary(path, stamp).get(row[:4], []), *row)


@functools.lru_cache(maxsize=4096)
def _stored_number(path, stamp, device, campaign, *row):
    """_gives_a_number of one session in the summary, kept like _stored_by_context."""
    return _gives_a_number(row[0], row[3], _stored_by_context(path, stamp, *row)[1][device, campaign])


def context_of(plat, arm, mid, task, opts, rows=None):
    """(the allocation a row stands for, {device: another one it stands for there}). context-was=<N> names the one it ran with
    before its context-tokens= was changed: on a device the row stays that one, with its numbers, until any admitted session
    there has a number of it with the new allocation, and is the new one from then on, whatever a later session gives. So a
    changed row is never empty meanwhile, a device that is not measured again keeps its number, and no number stands under
    an allocation it was not measured with. The row itself is the new one as soon as one device is. An excluded row is the new
    one at once, but for a reason that keeps its last number (KEEPS_LAST_NUMBER): that number may have the older allocation.
    rows = the summary's; None = read here, and only for a file that has such a row."""
    new, was = ctx_key(opts.get("context-tokens")), ctx_key(opts.get("context-was"))
    if not was or opts.get("exclude", "") not in ("", *KEEPS_LAST_NUMBER):
        return new, {}
    row = plat, arm, mid, task, tuple(sorted(opts.items()))
    summary = (SUMMARY_CSV, _stamp_of(SUMMARY_CSV)) if rows is None and os.path.exists(SUMMARY_CSV) else None
    before, since = _stored_by_context(*summary, *row) if summary else _by_context(rows or [], *row)
    changed = set()
    for (device, campaign), mine in since.items():
        if device in changed or mine[0].get("session_rejected") or not session_admitted(campaign):     # a clone without the records has only the first
            continue
        if _stored_number(*summary, device, campaign, *row) if summary else _gives_a_number(plat, task, mine):
            changed.add(device)
    return (new, dict.fromkeys(before - changed, was)) if changed else (was, {})


def withdrawn_words(session):
    """Why a session that was published counts no more (scripts/withdraw.py), "" for every other one."""
    gone = session.get("withdrawn") if isinstance(session, dict) else None
    return f"withdrawn: {gone.get('why')} ({gone.get('day')})" if isinstance(gone, dict) else ""


@functools.lru_cache(maxsize=1024)
def _admitted(path, _stamp):
    with open(path) as fh:
        session = json.load(fh)
    return not isinstance(session, dict) or bool(session.get("admitted", True))


def session_admitted(campaign):
    """load_admission's answer for one session."""
    path = os.path.join(ROOT, campaign, "SESSION.json")
    try:
        return _admitted(path, _stamp_of(path))
    except (OSError, ValueError):
        return True


def load_cells(path, rows=None):
    """Active + excluded cells of one or more files, in file order. rows: context_of."""
    paths = [path] if isinstance(path, (str, os.PathLike)) else list(path)
    cells = []
    for p in paths:
        with open(p) as fh:
            for lineno, raw in enumerate(fh, 1):
                line = raw.split("#", 1)[0].strip()
                if not line:
                    continue
                plat, rt, mid, task, opts = parse_line(line)
                if opts.get("manual") == "1":
                    continue
                arm = arm_of(plat, rt, opts)
                context, context_on = context_of(plat, arm, mid, task, opts, rows)
                cells.append({
                    "platform": plat, "runtime": rt, "arm": arm,
                    "model_id": mid, "task": task, "opts": opts, "line": lineno,
                    "model": model_row(mid, opts.get("file", "")), "exclude": opts.get("exclude"),
                    # {schedule.json device key: reason}; exclusion() reads it per device
                    "exclude_on": parse_exclude_on(opts["exclude-on"]) if opts.get("exclude-on") else {},
                    "anchor": opts.get("anchor") == "1",
                    "context_tokens": context, "context_on": context_on,
                })
                if opts.get("beside"):
                    # a newer release beside the pinned row: its own slot, its own records only
                    cells[-1]["base_arm"] = cells[-1]["arm"]
                    cells[-1]["arm"] = f"{cells[-1]['arm']} {opts['beside']}"
    # two artifacts of one arm on one row would collide in the matrix view —
    # give those cells their full logical name back (recipe visible in the row);
    # one artifact at several context-tokens= allocations is a row per
    # allocation (grid_sections), not two artifacts
    seen = {}
    for c in cells:
        seen.setdefault((c["platform"], c["model"], c["arm"], c["task"]), []).append(c)
    for group in seen.values():
        if len({(c["model_id"], c["opts"].get("file")) for c in group}) > 1:
            for c in group:
                c["model"] = full_model(c["model_id"], c["opts"].get("file", ""))
    return cells


def load_admission(raw_dirs=None):
    """campaign (results/raw/<name>) -> admitted? from the job's SESSION.json.
    Absent file = admitted (hand-run and first-pass sessions)."""
    out = {}
    roots = [os.path.join(ROOT, "results", "raw")] if raw_dirs is None else list(raw_dirs)
    for rdir in roots:
        for f in glob.glob(os.path.join(rdir, "**", "SESSION.json"), recursive=True):
            try:
                with open(f, encoding="utf-8") as stream:
                    d = json.load(stream)
            except (OSError, ValueError):
                continue
            if not isinstance(d, dict):
                continue
            camp_dir = os.path.dirname(f)
            admitted = bool(d.get("admitted", True))
            out[rel(camp_dir)] = admitted
            if raw_dirs is not None:
                abs_r = os.path.abspath(rdir)
                abs_c = os.path.abspath(camp_dir)
                if abs_c == abs_r:
                    out[os.path.basename(abs_r) or "flat"] = admitted
                elif abs_c.startswith(abs_r + os.sep):
                    out[os.path.relpath(abs_c, abs_r)] = admitted
    return out


def admission(rows, raw_dirs=None):
    """campaign -> admitted?: its SESSION.json where the records are here, else what the summary says (session_rejected)."""
    out = {r["campaign"]: False for r in rows if r.get("session_rejected")}
    out.update(load_admission() if raw_dirs is None else load_admission(raw_dirs=raw_dirs))
    return out


def load_schedule(path):
    if not os.path.exists(path):
        return {}
    with open(path) as fh:
        return json.load(fh)


def exclusion_device_keys(schedule, root):
    """Schedule key -> the key the runner reads in exclude-on=."""
    devices = schedule.get("devices", {})
    catalog = load_schedule(os.path.join(root, "android", "ddp", "devices.json")) if any(d.get("ddp_id") for d in devices.values()) else {}
    return {key: catalog.get(dev.get("ddp_id"), {}).get("scheduleKey") or key for key, dev in devices.items()}


def device_keys(schedule):
    """Device identifier -> the device keys read by exclude-on=."""
    out = {}
    for key, on in exclusion_device_keys(schedule, ROOT).items():
        out.setdefault(schedule["devices"][key].get("identifier"), set()).add(on)
    return out


def exclusion(c, keys):
    """Why cell `c` is not a measurement on the device with these schedule keys,
    or None: its exclude= (every device), else the exclude-on= reason of one of
    the keys. The one rule for this table and the dashboard page."""
    if c.get("exclude"):
        return c["exclude"]
    on = c.get("exclude_on") or {}
    return next((on[k] for k in sorted(keys) if k in on), None)


@functools.lru_cache(maxsize=None)
def _left_out():
    """({(platform, arm, model id, task): its lines of the dashboard's list} of every such place that has a line with exclude= or
    exclude-on=, the schedule's device keys per device identifier)."""
    slots = {}
    for c in load_cells(os.path.join(ROOT, DEFAULT_CELLS)):
        slots.setdefault((c["platform"], c.get("base_arm", c["arm"]), c["model_id"], c["task"]), []).append(c)
    return ({slot: found for slot, found in slots.items() if any(c["exclude"] or c["exclude_on"] for c in found)},
            device_keys(load_schedule(os.path.join(ROOT, DEFAULT_SCHEDULE))))


def left_out(r):
    """Why the dashboard's list no longer measures a row of device-runs.csv on its device, or None: it leaves out there every line that the
    row can belong to (exclusion). This takes the row out of what is measured next, not out of what is shown: LEADERBOARD.md and ./bench page
    keep the number that it has and say this beside it (render_leaderboard.not_again). A line that only the list skips (LIST_ONLY) gives None."""
    slots, keys_of = _left_out()
    found = [exclusion(c, keys_of.get(r["device"], ())) for c in slots.get((r["platform"], r["runtime"], r["model_id"], r["task"]), ())
             if (not c.get("base_arm") or (r.get("engine_version") or "") == c["opts"]["beside"])
             and matches_prompt(c["opts"], r) and (not c["opts"].get("sampler") or c["opts"]["sampler"] == sampler_of(r))
             and (not c["context_tokens"] or ctx_key(r.get("context_tokens")) == c["context_tokens"])
             and same_file(r["platform"], r["model_id"], c["opts"].get("file"), r.get("model_file"))]
    return found[0] if found and all(found) and not LIST_ONLY.intersection(found) else None


def devices_for(plat, schedule, rows):
    """(csv device identifier, display) per platform: the schedule's devices
    first, then anything else the accumulation layer has seen there."""
    from published_devices import pattern
    unpublished = pattern()
    out = []
    for dev in schedule.get("devices", {}).values():
        if unpublished.search(dev["identifier"]) and not any(r["device"] == dev["identifier"] for r in rows):
            continue
        if CSV_PLATFORM.get({"iphone": "ios"}.get(dev["platform"], dev["platform"])) == plat:
            out.append((dev["identifier"], dev.get("display") or dev["identifier"]))
    seen = {d for d, _ in out}
    for ident in sorted({r["device"] for r in rows if r["platform"] == plat and r["device"]}):
        if ident not in seen:
            out.append((ident, DEVICE_DISPLAY.get(ident, ident)))
    return out


def list_key(c):
    """What makes a row of a list the same place in another list: runtime with its processor, model, task, file, allocation."""
    return (c["platform"], c.get("base_arm", c["arm"]), c["model_id"], c["task"], c["opts"].get("file") or "", c["context_tokens"]) + prompt_key(c["opts"])


def held_rows(schedule, dev):
    """list_key of every row in the lists a schedule device is measured from: the schedule's
    default list, unless the device names one of its own, and its split, parts and extra lists. None when a list
    cannot be read: then nothing is said about what it holds."""
    paths = [dev.get("cells") or schedule.get("cells")]
    paths += [e["cells"] for field in ("split", "parts", "extra_cells") for e in dev.get(field) or []]
    paths = [os.path.join(ROOT, p) for p in paths if p]
    if not paths or not all(map(os.path.exists, paths)):
        return None
    return {list_key(c) for p in paths for c in load_cells(p)}


def no_row_reason(devs, held, c):
    """Why cell `c` has no record on a device, as far as the schedule says it: devs = the schedule entries of the
    device, held = their held_rows. A list a person starts, a list that starts by itself and no list are told apart;
    "" = the schedule does not know the device or one of its lists cannot be read, or the device runs lists of its own."""
    if devs and any(d.get("own_rounds") is True for d in devs):
        return ""
    if devs and all(d.get("auto") is False for d in devs):
        return "phone-measured-only-when-free"
    key = list_key(c)
    if devs and all(h is not None and key not in h for h in held):
        return "not-in-this-devices-list"
    if any(h is not None and key in h for h in held or ()):
        return "in-a-list-that-starts-by-itself"
    return ""


def on_grid(cells):
    """The cells of the devices a list holds: they have a column in the grids."""
    return [c for c in cells if c.get("listed", True)]


def measured_once(cells):
    """The cells with runs on a device no list holds: a small table of their own, so that nothing measured is lost."""
    return [c for c in cells if not c.get("listed", True) and c["status"] not in ("missing", "excluded")]


ONCE_HEAD = "Measured, but in no list"
ONCE_NOTE = ("Phones that no list holds: each number is from one set of runs, with its date and engine version, and nothing "
             "measures them again by itself. A phone that a list takes in gets its column in the grids.")


def fmt(v, nd=1):
    return "—" if v is None else f"{v:.{nd}f}"


def session_name(platform, arm, model_file):
    """The file name that the session recorded, for the dated entries of models/artifact-bytes.json: a LiteRT-LM matrix of the Mac or the
    iPhone can name just the catalog model."""
    return model_file if platform in ("mac", "ios") and arm.startswith("litert-lm") else ""


def size_words(c):
    """What stands in place of a size where the registry has the file by its name, and nothing says which content of it a measured cell ran,
    or the registry does not have that content. A file that it does not name at all keeps the dash."""
    return "size not known" if c["status"] == "measured" and c.get("size_known") is False else ""


def bw_of(c):
    """The bandwidth_utilization dict a rendered cell carries (None when n/a)."""
    if c.get("bw_util_pct") is None:
        return None
    return {"pct": c["bw_util_pct"], "bytes": c["artifact_bytes"],
            "gbps": c["bw_ceiling_gbps"], "basis": c["bw_basis"]}


# the memory columns' reading note, shared with render_dashboard_html
MEM_NOTE = ("mem MB = the median of the middle samples of the runs behind the headline speed. mem peak MB = the "
            "highest value inside the same runs, the middle of them. iPhone and Mac: loading is not in it, except in "
            "LiteRT-LM's 1,024 / 256 rows, where every run opened an engine of its own. Android and Windows: the highest "
            "value since the process started, loading included. The counter differs "
            "from row to row, so no order between runtimes can be read from them. "
            f"{MEM_APART_NOTE} "
            "iPhone and Mac: phys_footprint, every 100 ms over the generation; weights mapped from a file (llama.cpp, LiteRT-LM) and "
            "what the system books to the Neural Engine (Core AI) are not in it. LiteRT-LM's GPU rows of the "
            "text tasks on the Mac in sessions since 2026-12-20 are first launches, which still build the weight "
            "cache: 9 to 38 % more than a later launch in the three models compared. ExecuTorch on the Mac: the "
            "resident high-water of the whole process, load included; memory that only the GPU touches is not in it. Android: VmRSS / VmHWM of the engine "
            "process, read every 0.5 s; the middle sample is taken between the end of the load and the last "
            "token. GPU memory coverage depends on the driver. It excludes most of the Galaxy S26's GPU memory "
            "and all NPU buffers (before 2026-10-06 only the BENCH_STRICT_SMOKE sessions read "
            "VmHWM, so older Android short-chat cells show —). uzu: the process RSS high-water "
            "(load included, decimal MB) — methodology/memory.md \"Peak memory\".")


def _long_input_exception(c):
    """Does a cell's number stand on the long-input exception of cpu-cap-rule (render_leaderboard.counts_at_any_fall)?"""
    return counts_at_any_fall({"platform": c.get("platform"), "task": c.get("task"), "runtime": (c.get("arm") or "").split(" ")[0],
                               "engine_version": c.get("engine")})


def _free_at_the_start(c):
    """Did all counted capped runs of a cell start under a free ceiling, by their records?"""
    start = c.get("cpu_capped_counted_start_drop")
    return start is not None and start <= START_DROP


def _is_deep_cpu_cap_counted(c):
    """True when a CPU arm pooled runs capped >CPU_CAP_MAX_DROP_PCT via --include-cpu-capped."""
    if plain_arm((c.get("arm") or "").split(" ")[0]) in CPU_CAP_EXEMPT_ARMS or _long_input_exception(c) or _free_at_the_start(c):
        return False
    drop = c.get("cpu_capped_counted_max_drop")
    return (drop is not None and drop > CPU_CAP_MAX_DROP_PCT) or (
        bool(c.get("include_cpu_capped")) and drop is None)


def cap_fields(a):
    """The clock readings of a leaderboard row in the form cap_mark reads."""
    would = would_pool(a)
    return {"cpu_capped": f"{a['cpu_capped_n']}/{would}",
            "cpu_capped_counted": f"{a['cpu_capped_counted_n']}/{would}",
            **{k: a[k] for k in ("cpu_capped_counted_max_drop", "cpu_capped_counted_start_drop", "cpu_capped_counted_static")},
            **({"ceiling_fell": a["ceiling_fell"]} if a.get("ceiling_fell") else {})}


def cap_mark(c):
    """The mark a measured cell carries when runs of its pool ran under a CPU frequency cap
    (cpu-cap-rule): "◇ cpu-capped ≤15 % (k of N runs)" for the runs within the line, on an
    accelerator arm (render_leaderboard.CPU_CAP_EXEMPT_ARMS, whose capped runs all pool)
    "◇ cpu-capped, counted (accelerator arm), max drop D % (k of N runs)", on an Android
    long-input CPU task "◇ cpu-capped, counted (long input), max drop D % (k of N runs)", for a deeper fall after a free start
    "◇ cpu-capped, counted (free at the start), max drop D % (k of N runs)", and on a CPU arm
    when --include-cpu-capped pooled runs above the line
    "⚠ cpu-capped >15 %, counted (--include-cpu-capped), max drop D % (k of N runs)", D = the
    largest fall among them; where the line would have left the cell empty (render_leaderboard.cell_row) CEILING_NOTE; N = the session's runs that would have pooled; "" when none did."""
    k, _, n = (c.get("cpu_capped_counted") or "").partition("/")
    if k in ("", "0"):
        return ""
    if c.get("ceiling_fell"):
        drop = c.get("cpu_capped_counted_max_drop")
        return f"⚠ {c['ceiling_fell']}{'' if drop is None or c['ceiling_fell'] != CEILING_NOTE else f', max drop {drop:.1f} %'}, no order ({k} of {n} runs)"
    if plain_arm((c.get("arm") or "").split(" ")[0]) in CPU_CAP_EXEMPT_ARMS:
        drop = c.get("cpu_capped_counted_max_drop")
        drop = "not recorded" if drop is None else f"{drop:.1f} %"
        return f"◇ cpu-capped, counted (accelerator arm), max drop {drop} ({k} of {n} runs)"
    if _long_input_exception(c):
        drop = c.get("cpu_capped_counted_max_drop")
        drop = "not recorded" if drop is None else f"{drop:.1f} %"
        return f"◇ cpu-capped, counted (long input), max drop {drop} ({k} of {n} runs)"
    if _is_deep_cpu_cap_counted(c):
        drop = c.get("cpu_capped_counted_max_drop")
        start_drop = c.get("cpu_capped_counted_start_drop")
        if drop is not None and start_drop is not None:
            if c.get("cpu_capped_counted_static"):
                return (f"⚠ cpu-capped >{CAP_LINE}, counted (--include-cpu-capped), "
                        f"static {drop:.1f} % from start ({k} of {n} runs)")
            return (f"⚠ cpu-capped >{CAP_LINE}, counted (--include-cpu-capped), "
                    f"max drop {drop:.1f} % (start {start_drop:.1f} %, {k} of {n} runs)")
        drop_s = "not recorded" if drop is None else f"{drop:.1f} %"
        return f"⚠ cpu-capped >{CAP_LINE}, counted (--include-cpu-capped), max drop {drop_s} ({k} of {n} runs)"
    if (c.get("cpu_capped_counted_max_drop") or 0) > CPU_CAP_MAX_DROP_PCT:
        return f"◇ cpu-capped, counted (free at the start), max drop {c['cpu_capped_counted_max_drop']:.1f} % ({k} of {n} runs)"
    return f"◇ cpu-capped ≤{CAP_LINE} ({k} of {n} runs)"


def left_out_mark(c):
    """The mark a measured cell carries when runs of its session were left out: they ended badly (run-ended-rule), or their
    reply failed the text check."""
    why = "; ".join(filter(None, (c.get("run_ended"), c.get("text_left_out"))))
    return f"✕ left out: {why}" if why else ""


def aside_mark(c):
    """The mark of a cell whose number is older than a run of the same row that gives none."""
    return f"(a newer run, of {c['set_aside']}, was set aside)" if c.get("set_aside") else ""


def pass_mark(c):
    """The mark of a llama-bench row and same-pass-rule: "(mean of repetitions)", "(first repetition only)" or
    "(one repetition only)" on a number none of whose runs has the repetition that counts, "(k runs of another repetition left out)" where
    others had it; "" on every other row."""
    marks = [f"({c['bench_other']})"] if c.get("bench_other") else []
    if c.get("reply_fell_n"):
        marks.append(f"◇ reply fell ({c['reply_fell_n']} of {c['n']} runs)")
    if c.get("bench_left_out_n"):
        marks.append(f"({c['bench_left_out_n']} runs of another repetition left out)")
    return " ".join(marks)


def cap_marked_text(cells):
    """The coverage line's count of measured cells marked ◇ or ⚠ (cap_mark), CPU arms and
    accelerator arms apart."""
    marked = [c for c in cells if c["status"] == "measured" and cap_mark(c)]
    accel = sum(1 for c in marked if plain_arm((c.get("arm") or "").split(" ")[0]) in CPU_CAP_EXEMPT_ARMS)
    long_input = sum(1 for c in marked if _long_input_exception(c)
                     and plain_arm((c.get("arm") or "").split(" ")[0]) not in CPU_CAP_EXEMPT_ARMS)
    fell = sum(1 for c in marked if c.get("ceiling_fell"))
    deep_cpu = sum(1 for c in marked if _is_deep_cpu_cap_counted(c) and not c.get("ceiling_fell"))
    free = sum(1 for c in marked if "free at the start" in cap_mark(c))
    shallow_cpu = len(marked) - accel - long_input - deep_cpu - fell - free
    parts = []
    if shallow_cpu:
        parts.append(f"{shallow_cpu} with runs cpu-capped ≤{CAP_LINE}")
    if accel:
        parts.append(f"{accel} with runs cpu-capped on an accelerator arm, counted")
    if free:
        parts.append(f"{free} with runs whose clock ceiling fell by more than {CAP_LINE} after a free start, counted")
    if long_input:
        parts.append(f"{long_input} with runs cpu-capped on an Android long-input CPU task, counted")
    if deep_cpu:
        parts.append(f"{deep_cpu} with runs cpu-capped >{CAP_LINE} on a CPU arm, counted (--include-cpu-capped, ⚠)")
    if fell:
        parts.append(f"{fell} only with launches whose clock ceiling was more than {CAP_LINE} down, in no order (⚠)")
    if not parts:
        return ""
    suffix = "" if deep_cpu + fell == len(marked) else ", ◇"
    return f" ({'; '.join(parts)}{suffix})"


def cache_mark(c):
    """The mark of a cell whose launches all built the engine's file cache (render_leaderboard.cell_row), and of one with a login on the PC beside a launch."""
    return " ".join([*([f"⚠ {CACHE_NOTE}, no order"] if c.get("cache_launches") else []), *([f"⚠ {login_note(c)}"] if login_note(c) else [])])


def rising_mark(c):
    """The mark of a cell whose launches were still getting faster after the counted passes, "" on every other."""
    return f"↗ {c['still_rising']}; never called the slower one in it" if c.get("still_rising") else ""


def last_measured(c):
    """How old the number of a cell past the stale limit is, in words; "" for a newer one."""
    if not c.get("stale"):
        return ""
    days = c.get("age_days")
    if days is None:  # a JSON file from before the field
        return f"last measured on {c['captured']}"
    return f"last measured {days} day{'' if days == 1 else 's'} ago"


def page_model(c):
    """The model of a row whatever its file: two files of one model are two rows of one model."""
    model_id = c["model_id"]
    name = full_model(model_id, c.get("file", ""))
    if name != model_id:
        return name
    from names import model_name
    return model_name(model_id, c["file"])


def grid_text(c, notes=None):
    """A grid cell's text: the headline decode with its flags, or why there is none. notes: where a long reason goes."""
    if c["status"] == "text-fail":
        return f"— ({c['reason']})"
    if c["status"] == "excluded":
        return f"— ({notes.words(c['reason']) if notes else reason_text(c['reason'])})"
    if c["status"] in ("cpu-capped", "run-ended"):
        return f"— (no valid run: {c['reason']})"
    if c["status"] == "missing":
        return "not yet measured" + (f" {notes.mark(c['reason'])}" if notes is not None and c["reason"] else "")
    if c["status"] == "no-decode" and c.get("reason"):
        return f"— ({c['reason']})"
    if c["status"] == "no-decode":
        return "— (records without a decode figure)"
    t = marked_value(c, c["decode_tps"], fmt(c["decode_tps"]))
    if c["regime"] != REGIME[c["platform"]]:
        # a protocol cell reads its session's regime (headline_regime), not the device header's
        t += f" ({c['regime']})"
    t += note_beside(c.get("reply_note") or "", c["state_mark"]) + note_beside(c.get("file_note") or "")
    if c["state_mark"]:
        t += " " + c["state_mark"]
    t += c.get("apart_mark") or ""
    if c.get("still_rising"):
        t += " ↗"
    if cap_mark(c):
        t += " " + cap_mark(c)
    if cache_mark(c):
        t += " " + cache_mark(c)
    if left_out_mark(c):
        t += " " + left_out_mark(c)
    if aside_mark(c):
        t += " " + aside_mark(c)
    if pass_mark(c):
        t += " " + pass_mark(c)
    t += form_mark(c)
    if c["bw_util_pct"] is not None:
        t += f" · bw {fmt_bw(bw_of(c))}"
    if c["stale"]:
        t += f" · {last_measured(c)}"
    return t


def same_file(platform, model_id, cell_file, model_file):
    """False when an Android record ran another file of the row's repo (an earlier recipe) or names none: not this row's number.
    model_file is the file's name, with the repo in front of it when the runner pushed it (<repo>_<file>)."""
    if platform != "android" or not cell_file:
        return True
    name = os.path.basename(cell_file.rstrip("/"))
    return model_file in (name, f"{model_id.replace('/', '_')}_{name}")


def read_rows(summary_csv=None):
    csv_path = SUMMARY_CSV if summary_csv is None else summary_csv
    if not os.path.exists(csv_path):
        return []
    with open(csv_path) as fh:
        return in_cells(csv.DictReader(fh))


def build(cells_path, schedule_path, stale_days, today, summary_csv=None, raw_dirs=None,
          include_cpu_capped=False, cells=None):
    """cells: the rows of the table where they come from more than one list (gaps.Gaps.cells), in the place of cells_path."""
    rows = read_rows(summary_csv)
    admitted = admission(rows, raw_dirs)
    rows = [r for r in rows if admitted.get(r["campaign"], True)]
    answers = long_answers(rows)
    cells = load_cells(cells_path, rows) if cells is None else cells
    of_place = {}
    for r in rows:
        of_place.setdefault((r["platform"], r["device"], r["runtime"], r["model_id"], r["task"]), []).append(r)
    schedule = load_schedule(schedule_path)
    keys_of = device_keys(schedule)
    listed = {}
    for dev in schedule.get("devices", {}).values():
        listed.setdefault(dev.get("identifier"), []).append(dev)
    held = {ident: [held_rows(schedule, d) for d in devs] for ident, devs in listed.items()}

    # the beside= cells per standing cell (platform, arm, model id, task, allocation, file): only the standing cell
    # the beside line copies leaves its release out, so a claim never empties another task's cell; and only on a
    # device where the beside cell itself is not excluded (claimed(), per device)
    def slot_key(c):
        context = ctx_key(c["opts"].get("context-tokens", c["context_tokens"]))
        return (c["platform"], c.get("base_arm", c["arm"]), c["model_id"], c["task"], context,
                c["opts"].get("file") or "", c["opts"].get("sampler")) + prompt_key(c["opts"])
    beside_cells = {}
    for c in cells:
        if c.get("base_arm"):
            beside_cells.setdefault(slot_key(c), []).append(c)

    def claimed(c, keys):
        # A comparison from an extra list can name today's pin. It must not take
        # the standing list's measurement away when the dashboard includes both.
        return {b["opts"]["beside"] for b in beside_cells.get(slot_key(c), ())
                if (c.get("more") or not b.get("more")) and not exclusion(b, keys)}
    out_cells, read, failed = [], {}, {}
    aside = set_aside.whole_rows([os.path.join(ROOT, "results", "raw")] if raw_dirs is None else raw_dirs, rows)
    for plat in ("mac", "ios", "android", "windows", "linux"):
        plat_cells = [c for c in cells if c["platform"] == plat]
        if not plat_cells:
            continue
        for ident, display in devices_for(plat, schedule, rows):
            for c in plat_cells:
                why = None if ident in c.get("runs", ()) else (c.get("skips", {}).get(ident) or exclusion(c, keys_of.get(ident, ())))
                context = c["context_on"].get(ident, c["context_tokens"])
                # on the Mac the capture's name says it (is_beside_capture): the pin can move to a release that a
                # beside= line still names
                taken = set() if c.get("base_arm") or plat == "mac" else claimed(c, keys_of.get(ident, ()))
                sel = [r for r in of_place.get((plat, ident, c.get("base_arm", c["arm"]), c["model_id"], c["task"]), ())
                       if (is_release(release_of_stamp(plat, r.get("engine_version")), c["opts"]["beside"]) if c.get("base_arm")
                            else not any(is_release(release_of_stamp(plat, r.get("engine_version")), tag) for tag in taken)
                            and not newer_than_pin(r)
                            and not is_beside_capture(plat, c["arm"], c["model_id"], c["task"], r.get("source")))
                       and matches_prompt(c["opts"], r) and (not c["opts"].get("sampler") or c["opts"]["sampler"] == sampler_of(r))
                       and (not context or ctx_key(r.get("context_tokens")) == context)
                       and same_file(plat, r["model_id"], c["opts"].get("file"), r.get("model_file"))]
                if not sel and ident not in c.get("asked", (ident,)):
                    continue        # no list runs it on this device, and nobody measured it here
                rec = {
                    "platform": plat, "device": ident, "device_display": display,
                    # a device of the schedule; without a schedule every device counts as one
                    "listed": not listed or ident in listed,
                    "regime": REGIME[plat], "model": c["model"] + (" (text prompt)" if prompt_key(c["opts"]) else ""), "arm": c["arm"],
                    "model_id": c["model_id"], "task": c["task"], "anchor": c["anchor"],
                    "file": c["opts"].get("file") or "",
                    **({"native_prompt": "text"} if prompt_key(c["opts"]) else {}),
                    "status": "missing", "reason": "", "decode_tps": None,
                    "spread_pct": None, "n": 0, "prefill_tps": None, "ttft_ms": None,
                    "ttft_left_out": "",  # why a measured cell has no time to first token
                    "prefill_apart": "",  # its slowest and fastest prompt speed, where they lie far apart
                    "ttft_about": "",  # what the time is: the first answer in a new process
                    "ttft_estimate": "",  # that nobody timed it, and between which ends it lies
                    "mem_mb": None, "mem_left_out": "",  # why a measured cell has no steady memory though a run has one
                    "quant": "", "engine": "", "captured": "",
                    "campaign": "", "thermal_initial": "", "stale": False,
                    # the cell's context-tokens= ("" = none: every allocation's rows)
                    # and the median per-run memory high-water (arm_row mem_peak)
                    "context_tokens": context, "mem_peak_mb": None, "mem_peak_left_out": "",
                    "mem_peak_since_start_mb": None,  # loading included; None = no record holds it
                    "mem_apart": "",  # why its memory is compared with nothing (render_leaderboard.MEM_APART)
                    "artifact_tag": artifact_tag(c),
                    # bw util: decode tok/s x bytes per token / the device ceiling
                    # (bench_common.bandwidth_utilization; both registries cited).
                    # stream_bytes = the per-token figure the column uses (the
                    # artifact minus per-token-gathered tables where registered)
                    "artifact_bytes": None, "stream_bytes": None, "bw_ceiling_gbps": None,
                    "bw_basis": "", "bw_util_pct": None,
                    # "k/N": runs of the session the text check kept out of the pool,
                    # of the runs that would have pooled; "" = text not checked
                    "text_fail": "",
                    # the flags of the session's runs that ended badly, with "(k of N runs)";
                    # "" = none (run-ended-rule)
                    "run_ended": "",
                    # "k/N": the same for the CPU cap past the line (cpu-cap-rule); "" =
                    # caps not read
                    "cpu_capped": "",
                    # "k/N": counted capped runs of the pool, of the same N; "" = caps not read
                    "cpu_capped_counted": "",
                    # the largest fall (%) among those runs; None = none, or not recorded
                    "cpu_capped_counted_max_drop": None,
                    # the largest initial fall (%) at launch start among those runs; None = not recorded
                    "cpu_capped_counted_start_drop": None,
                    # a protocol cell that headlines warm, or a text cell of SECOND_PASS_PLATFORMS that does: the
                    # cold (first-call) medians of the same session beside it, first use reported separately
                    # (headline_regime)
                    "cold_tps": None, "cold_prefill_tps": None, "cold_ttft_ms": None,
                    # the wall clock from the start of the program to the first word of the first pass, loading inside
                    "start_to_first_word_ms": None,
                    # the prompt speed by the time to the first token (render_leaderboard.prompt_fields); prefill_tps is the engine's own rate
                    "prefill_low": None, "prefill_high": None, "prefill_note": "",
                    # what the engine had done before the counted pass, and the mark it makes beside the
                    # row's other numbers (render_leaderboard.unlike_marks); "" = no number, no mark
                    "pass_state": "", "state_mark": "",
                    # what was still getting faster after the counted passes ("" = nothing, or no later pass was made):
                    # the number stands, in no order (cold-warm-split)
                    "still_rising": "",
                    # what the replies behind the number say of it: "the reply repeats itself", "the reply ended after 58 tokens (limit 256)"
                    "reply_note": "",
                    # the day of a newer run of this row whose records were all set aside ("" = none): the number stays the older one
                    "set_aside": "",
                    # what a reader has to know of the model file: that nobody can download it, or that the comparison reads another one of this
                    # runtime (render_leaderboard.file_note)
                    "file_note": "",
                    # the flags of the runs a measured cell leaves out because their reply failed the text check
                    "text_left_out": "",
                    # a faster public form of the runtime that the cell was not measured in (render_leaderboard.faster_form): its id in
                    # methodology/fastest-forms.tsv ("" = none is known), what it is faster at, its mark on this page and the note
                    "faster_form": "", "faster_form_at": [], "faster_form_mark": "", "faster_form_note": "",
                }
                if why and not (sel and why in KEEPS_LAST_NUMBER):  # no new run, the last number stays
                    rec.update(status="excluded", reason=why)
                elif sel and (answer := long_answer(sel, answers)) and not answer["shown"]:
                    rec.update(status="text-fail", reason=answer["answer"])
                elif sel:
                    a = cell_row(sel, include_cpu_capped=include_cpu_capped)
                    if answer:
                        a["open"] = answer["open"]
                    if include_cpu_capped:
                        rec["include_cpu_capped"] = True
                    if a["text_fail_n"]:
                        failed.setdefault((plat, rec["device"]), set()).add((c.get("base_arm", c["arm"]), file_of(a)))
                    regime = headline_regime(plat, c["task"], a)
                    if regime == "warm":
                        dec, spread, n = a["warm"], a["spread"], a["warm_n"]
                    else:
                        dec, spread, n = a["cold_median"], a["cold_spread"], a["cold_n"]
                    rec["start_to_first_word_ms"] = a["first_word"]
                    if regime == "warm" and (c["task"].startswith(PROTOCOL_TASK_PREFIX) or plat in SECOND_PASS_PLATFORMS):
                        rec.update(cold_tps=a["cold_median"], cold_prefill_tps=a["cold_prefill"], cold_ttft_ms=a["cold_ttft"])
                    if dec:
                        rec.update(sampler=a["sampler"], reason=why if why in FILE_ONLY else "")
                        rec["pass_state"] = headline_state(plat, c["task"], a)
                        rec["reply_note"], rec["text_left_out"] = headline_reply(plat, c["task"], a), text_fail_reason(a)
                        if answer:
                            rec["reply_note"] = "; ".join(filter(None, (rec["reply_note"], answer["answer"])))
                        read[len(out_cells)] = c.get("base_arm", c["arm"]), a
                    captured = a["date"]
                    stale, age = False, None
                    if captured:
                        age = (today - datetime.date.fromisoformat(captured)).days
                        stale = age > stale_days
                    rec.update(status="measured" if dec else "no-decode", regime=regime,
                               decode_tps=dec, spread_pct=spread, n=n, apart_mark=apart_mark(plat, c.get("base_arm", c["arm"]), a),
                               prefill_tps=a["prefill"], ttft_ms=a["ttft"],
                               ttft_mark=apart_mark(plat, c.get("base_arm", c["arm"]), a, "ttft_ms"),
                               ttft_left_out=a["ttft_left_out"], prefill_apart=a["prefill_apart"], ttft_about=a["ttft_about"], ttft_estimate=a["ttft_estimate"],
                               mem_mb=a["mem"], mem_left_out=a["mem_left_out"], mem_peak_mb=a["mem_peak"],
                               mem_peak_left_out=a["mem_peak_left_out"], mem_peak_since_start_mb=a["mem_peak_since_start"],
                               mem_apart=a["mem_apart"],
                               quant=a["quant"], engine=a["engine"],
                               captured=captured, campaign=a["campaign"],
                               thermal_initial=",".join(a["thermal_initial"]),
                               stale=stale, age_days=age)
                    rec.update(prompt_fields(a, first_full_pass(c["platform"], c["task"], a)))
                    # same-pass-rule, only where it has something to say (pass_mark)
                    rec.update({k: a[k] for k in ("bench_other", "bench_left_out_n", "reply_fell_n") if a[k]})
                    # the session's runs that would have pooled (cache-build runs aside)
                    would = would_pool(a)
                    rec["run_ended"] = run_ended_reason(a)
                    rec["still_rising"] = rising_reason(a) if dec else ""
                    newer = [day for day, version in aside.get((ident, c.get("base_arm", c["arm"]), c["model_id"], c["task"]), ())
                             if day > captured and (not c.get("base_arm") or version == c["opts"]["beside"])]
                    rec["set_aside"] = max(newer, default="") if dec else ""
                    rec.update({"cache_launches": True} if a.get("cache_launches") else {})
                    rec.update({"login_launches": list(a["login_launches"])} if login_note(a) else {})
                    if a["text_checked_n"]:
                        rec["text_fail"] = f"{a['text_fail_n']}/{would}"
                    if a["cpu_read_n"]:
                        rec.update(cap_fields(a))
                    if not dec and a["text_fail_n"]:
                        # text-check-rule: no headline because the text check emptied
                        # the pool — the reason is the datum, never the rate
                        rec.update(status="text-fail", spread_pct=None,
                                   reason=f"not counted: {text_fail_reason(a)}")
                    elif not dec and a["cpu_capped_n"]:
                        # cpu-cap-rule: no headline because every run that could give it
                        # ran under a CPU frequency cap past the line — no valid run, never
                        # the rate
                        rec.update(status="cpu-capped", spread_pct=None,
                                   reason=f"cpu-capped >{CAP_LINE} ({a['cpu_capped_n']} of {would} runs)")
                    elif not dec and rec["run_ended"]:
                        # run-ended-rule: every run that could give the number ended badly
                        rec.update(status="run-ended", spread_pct=None, reason=rec["run_ended"])
                    elif not dec and a["cache_built_n"] and not would:
                        rec.update(spread_pct=None, reason="measured, but no launch can be counted: each one was the first after an install or built the engine's file cache")
                    elif not dec and a["second_pass_due"]:
                        # cold-warm-split: the launches make a second pass and none is valid. The first pass is another
                        # state and never stands in for it (it stays beside the cell as the cold number)
                        rec.update(spread_pct=None, reason=f"no valid later pass: {a['cold_n']} launches have a valid first one")
                    elif not dec and a["cold_n"] and regime == "warm":
                        # launches of one run each where the number is a later run's: the words of the page (standings.why_empty)
                        rec.update(spread_pct=None, reason="only a first run after a start gave a number, and this table reads it from later runs here")
                    arm, file = c.get("base_arm", c["arm"]), c["opts"].get("file") or ""
                    if a.get("package") and a["model_file"]:
                        file = os.path.basename(a["model_file"])
                        rec.update(file=file, artifact_tag=file)
                    ran = dict(session_file=session_name(plat, arm, a["model_file"]), **a["content"])
                    u = share_of_rows(dec, arm, c["model_id"], ident, plat, a["model_file"], captured, listed_file=file, **a["content"])
                    entry = artifact_entry(arm, c["model_id"], plat, file, captured, device=ident, **ran)
                    rec["size_known"] = entry is not None or not artifact_entry(arm, c["model_id"], plat, file)
                    if u:
                        rec.update(artifact_bytes=u["artifact_bytes"], stream_bytes=u["bytes"],
                                   bw_ceiling_gbps=u["gbps"], bw_basis=u["basis"],
                                   bw_util_pct=u["pct"])
                if rec["status"] == "missing":
                    rec["reason"] = no_row_reason(listed.get(ident), held.get(ident), c)
                if c.get("more"):
                    rec["more"] = True      # not of the standing list: it stands in a table of its own
                out_cells.append(rec)
    # same-state-rule: one device, model and task is one comparison, whatever the arms' allocations
    beside = {}
    for i, rec in enumerate(out_cells):
        if rec["status"] == "measured":
            key = (rec["platform"], rec["device"], page_model(rec), rec["task"], rec.get("native_prompt"),
                   bool(rec.get("more")), bool(drafter_of(rec["arm"])))
            beside.setdefault(key, {})[i] = read[i]
    for (plat, device, _, task, *_), line in beside.items():
        line = read_files(plat, task, line, failed.get((plat, device), ()))
        for i, one in line.items():
            rec = out_cells[i]
            rec["file_note"] = "; ".join(filter(None, (file_note(plat, *one), reason_text(rec["reason"]))))
        for i, mark in unlike_marks(plat, task, line).items():
            out_cells[i]["state_mark"] = " ".join(filter(None, (mark, beside_mark(plat, *line[i]))))
    forms = fastest_forms.Notes()
    for i, (arm, a) in read.items():
        rec = out_cells[i]
        if form := faster_form(rec["platform"], rec["task"], arm, a):
            rec.update(faster_form=form.line["id"], faster_form_at=[m for m in fastest_forms.METRICS if m in form.gains],
                       faster_form_mark=forms.mark(form, runtime_name(arm)).strip(), faster_form_note=fastest_forms.sentence(form, runtime_name(arm)))
    return out_cells, cells


FORM_LEGEND = "a faster public form of the runtime is known; the list at the end of the page names it"      # only on a page that has the mark


def form_mark(c, metric=None):
    """The mark of a cell whose runtime has a faster public form, behind the number of a metric only where it is faster at that."""
    return " " + c["faster_form_mark"] if c.get("faster_form_mark") and (not metric or metric in c["faster_form_at"]) else ""


def form_notes(cells):
    """[(mark, note)] of the marks that occur, each once, in their order."""
    return sorted({(c["faster_form_mark"], c["faster_form_note"]) for c in cells if c.get("faster_form_mark")},
                  key=lambda found: int(found[0].removeprefix(fastest_forms.MARK)))


def _cells_title(cells_path):
    if isinstance(cells_path, (str, os.PathLike)):
        return f"`{rel(cells_path)}`"
    return ", ".join(f"`{rel(p)}`" for p in cells_path)


class Notes:
    """The reasons under one table, each with a number that stands at every place it explains."""

    def __init__(self, words=str):
        self.said, self.words = {}, words

    def mark(self, why):
        return f"[{self.said.setdefault(why, len(self.said) + 1)}]"

    def lines(self):
        return [f"[{number}] {why[:1].upper()}{why[1:]}{'' if why.endswith('.') else '.'}" for why, number in self.said.items()]


def rows_without_number(dcells):
    """The rows beside the standing list in which nothing was measured and nothing is left out for a reason of its own ->
    ({(task, model, context)}, {why: {model: [task]}})."""
    rows, waiting = {}, {}
    for c in dcells:
        if c.get("more"):
            rows.setdefault((c["task"], c["model"], c["context_tokens"]), []).append(c)
    empty = {key: cs for key, cs in rows.items() if all(c["status"] == "missing" for c in cs)}
    for (task, model, _), cs in empty.items():
        for why in dict.fromkeys(c["reason"] for c in cs):
            tasks = waiting.setdefault(why, {}).setdefault(model, [])
            tasks += [task] if task not in tasks else []
    return set(empty), waiting


PROMPT_NOTE = ("Prompt speed counts the tokens up to the first output token. A range gives the lower and upper bounds used to compare speeds. "
               "Where no common clock is known, the table labels the engine's own rate and says why it cannot be compared.")
SHORT_PROMPT = "In short chat the prompt has too few tokens for a speed. The engine's own rate is shown without an order."


def render_md(out_cells, cells_path, stale_days, today, include_cpu_capped=False, gaps=None, after=(), title=None):
    """gaps: scripts/gaps.py's Gaps where every place without a number says why; after: lines on what is not in the table."""
    out_cells = [c for c in out_cells if drafter_of(c["arm"]) or (c["task"] not in TEXT_KINDS and c["arm"] != "mlx-vlm")]
    L = []
    L.append(f"# Dashboard v1 — {title or _cells_title(cells_path)}")
    L.append("")
    L += [line for text in after for line in (text, "")]
    L.append(f"Rendered {today.isoformat()} by `scripts/render_dashboard.py` from "
             "`results/summary/device-runs.csv` (the same `arm_row` aggregation as "
             "LEADERBOARD.md: latest admitted capture session per cell, never pooled "
             "across sessions, cache-build runs excluded"
             + ("; `--include-cpu-capped` active — additional CPU runs capped >15 % are pooled and marked ⚠"
                if include_cpu_capped else "")
             + "). Local file — the repo does "
             "not publish cross-runtime standings.")
    L += ["", HELPER_OFF]
    L.append("")
    L.append("In a grid, a cell with `·` alone has no row in the list: that runtime is not measured with that model here. `— (…)` = the list has "
             "the row and leaves it out on this device, or no run of it counts; the words say why. "
             "Set aside = the records of that run lie in a folder of their own inside its session, because of a flag or a round that was cut short, and "
             "give no number.")
    L.append("")
    L.append("Reading rules: **warm** = median of same-session warm runs (Apple lanes); "
             "**cold** = median of the session's fresh-process runs (Android: the first "
             "pass of each launch). Arms compare only within one device and one model; each cell "
             "runs its arm's own published recipe (artifact, quantization, engine pin in "
             "the detail table) — a different recipe is a different deployment profile, "
             "not a win. One grid per device and task; columns are alphabetical, rows are in "
             "cells-file order, a cell that pins `context-tokens=` gets a row per allocation "
             "(`ctx N`), and a slot holding two artifacts of one arm lists both, named; nothing "
             "is ranked. Behind each arm stands the place that computed the number (CPU, GPU, integrated GPU, NPU or Neural Engine): numbers of two places are in no order. `last measured N days ago` = the "
             f"session of the number is more than {stale_days} days old. `↗` = the launches' fifth pass was still more than 5 % faster than the middle of "
             "passes 2 to 4, which the number is: the cell is never called the slower one in what still rose (cold-warm-split; the detail table says how "
             "much). `— (not counted: …)` = every run of the "
             "session that could have given the cell's number failed the decoded-text "
             "check (an empty or broken reply, a prompt that never reached the model, or a kept beginning that never mentions "
             "what was asked), so none is shown "
             f"(text-check-rule; the runs stay in raw). `⚠ {CEILING_NOTE} …` = every launch of the cell "
             "ran while the phone held the clock ceiling of a "
             f"CPU the engine ran on more than {CAP_LINE} below its hardware maximum (seen with "
             "the thermal status still 0): the number is the middle of those launches and stands in no order (cpu-cap-rule). A phone of a device lab can be "
             "held down from the start, and then the mark says at how much of the maximum. "
             f"`⚠ {CACHE_NOTE}` = the same for a cell with no other launches: they loaded the engine in another state than "
             "a later one does. "
             "`⚠ somebody logged into the PC during k of these N launches` = they count, and the order stays; how many cores other programs kept busy "
             "beside them is judged like any other work beside a launch (run-ended-rule). "
             f"`◇ cpu-capped ≤{CAP_LINE} (k of N runs)` = k of the runs behind the number "
             f"ran under a shallower cap, at most {CAP_LINE} below the maximum: they count, "
             "and the number says so. `◇ cpu-capped, counted (accelerator arm), max drop D % "
             "(k of N runs)` = the same on an Android NPU or GPU arm, whose capped runs count "
             "whatever the fall (the CPUs carry the engine's host side there; since "
             "2026-10-08); D = the largest fall among them. "
             "`◇ cpu-capped, counted (long input), max drop D % (k of N runs)` = Android "
             "CPU runs of a long-input task (a fixed input of 1,024 tokens or more; a native-benchmark run only "
             "from the engine release on that methodology/fairness-rules.md names) count at any fall, "
             "with the largest fall shown. `◇ cpu-capped, counted (free at the start), max drop D % (k of N runs)` = the launches started "
             "under a free ceiling, and how far it fell afterwards is the engine's own work. "
             "`✕ left out: <flags> (k of N runs)` = k of the session's N runs ended badly, were not the "
             "run the cell asks for (a crash, a timeout, other token counts, another device) or gave an empty or broken reply, or "
             "one to a prompt that never arrived (`scripts/run_flags.py`), so the number is over the others; `— (no valid run: <flags> …)` = "
             "that left none (run-ended-rule; the runs stay in raw). "
             "Protocol cells (`native-benchmark-*`, each engine's own benchmark entry: a "
             "launch's first call cold, the rest warm) read the protocol's regime, the "
             "warm median, wherever the session has warm runs, on every platform, and the cold "
             "median only where it has none (one call per launch); a cell that reads another "
             "regime than its device's header says `(cold)` / `(warm)`, and the detail table "
             "gives a warm protocol cell's cold first-call median beside it. "
             "`the reply ended after 58 tokens (limit 256)` = it stopped before its token limit: the speed is counted over "
             "that short reply and is in no order. "
             "`the reply was longer than the task allows (492 of 128 tokens)` = the engine wrote past the limit: in no order either. "
             "`the reply repeats itself`, `the reply never mentions what was asked` = why the number beside it is in no order; "
             "where every runtime of a line has the same words, the model does it and the order stands. "
             f"{MARK_LEGEND} "
             f"{f'`{fastest_forms.MARK}1` = {FORM_LEGEND}. ' if form_notes(out_cells) else ''}"
             "On Windows a text-task launch of four or five passes reads the middle one of its passes 2 to 4, marked "
             "`(warm)`, with the first beside it as the cold number. A launch of fewer passes reads its first one; a "
             "llama.cpp record before 2026-12-23 holds one pass, after its own two-token run at load. "
             "On Android a text-task launch of LiteRT-LM and llama.cpp makes two passes in one process: "
             "the second one counts, marked `(warm)`, with the first beside it as the cold number; a cell whose records "
             "have one pass, and every other engine there, stays `(cold)`. "
             f"{PROMPT_NOTE} "
             "Short-chat prefill is "
             "overhead-dominated and does "
             "not compare across arms (docs/OPERATIONS.md); it is listed, not headlined. "
             "`bw N%` = decode tok/s × bytes per token ÷ the device's memory-bandwidth "
             "ceiling (`devices/memory-bandwidth.json`, cited per device below): the share "
             "of the memory bus the arm turns into tokens, which reads the recipe — a 4-bit "
             "and an 8-bit artifact of one model are different byte counts. Bytes per token "
             "= the artifact's weight bytes minus the tables a decode step gathers instead of "
             "streams (Gemma 4's per-layer-embedding table, a LiteRT bundle's separate "
             "input-embedding table, audio/vision/drafter sections), from "
             "`models/artifact-bytes.json` (`scripts/artifact_streamed_bytes.py`); tied "
             "embeddings stay counted as the LM head. `~` marks a ceiling that is a "
             "derivation or an estimate, not a vendor figure; n/a where no ceiling is "
             "citable or the artifact is unregistered. An estimate, not a bus counter.")
    L.append("")
    L += mlx_words(c["arm"] for c in out_cells if c["status"] == "measured")
    L += [KNOWN_WRONG_HEAD, "", *(f"- {line}" for line in KNOWN_WRONG), ""]
    with open(ANDROID_PINS) as fh:
        pin = json.load(fh)["android_pins"]["litert-lm"]
    L.append(f"Engine builds: every Android LiteRT-LM GPU cell is measured on the side build `{pin}-pregpu` "
             f"(`android/engine-pins.json`): LiteRT-LM {pin} with Google's prebuilt GPU accelerator, loaded at run time. "
             f"Its rows stamp engine {pin} and name the build in `conditions.engineBuild`; CPU cells run the {pin} build. "
             "A cell shows its newest session's build, so a cell not yet re-measured stays on its earlier engine.")
    L.append("")

    by_dev = {}
    for c in on_grid(out_cells):
        by_dev.setdefault((c["platform"], c["device"], c["device_display"]), []).append(c)
    for (plat, ident, display), dcells in by_dev.items():
        measured = sum(1 for c in dcells if c["status"] == "measured")
        excluded = sum(1 for c in dcells if c["status"] == "excluded")
        text_failed = sum(1 for c in dcells if c["status"] == "text-fail")
        cpu_capped = sum(1 for c in dcells if c["status"] == "cpu-capped")
        run_ended = sum(1 for c in dcells if c["status"] == "run-ended")
        noted = sum(1 for c in dcells if c["status"] == "missing" and c.get("reason"))
        missing = sum(1 for c in dcells if c["status"] in ("missing", "no-decode")) - noted
        dates = sorted({c["captured"] for c in dcells if c["captured"]})
        engines = sorted({engine_words(c["arm"], c["engine"]) for c in dcells if c["engine"]})
        L.append(f"## {display} — `{ident}`, {plat}, headline regime **{REGIME[plat]}**")
        L.append("")
        L.append(f"{measured} of {len(dcells)} cells measured" + cap_marked_text(dcells)
                 + (f", {excluded} excluded with a reason" if excluded else "")
                 + (f", {text_failed} failed the text check" if text_failed else "")
                 + (f", {cpu_capped} had no valid run (cpu-capped >{CAP_LINE})" if cpu_capped else "")
                 + (f", {run_ended} had no valid run (every run ended badly)" if run_ended else "")
                 + (f", {missing} not yet measured" if missing else "")
                 + (f", {noted} not measured, with the reason" if noted else "")
                 + (f"; captures {dates[0]} .. {dates[-1]}" if dates else "")
                 + (f"; engines observed: {', '.join(engines)}" if engines else "") + ".")
        gbps, basis, source = bandwidth_ceiling(ident)
        if gbps:
            L.append(" ".join([f"Memory-bandwidth ceiling for `bw`: {gbps:g} GB/s ({basis}) — {source}", *bandwidth_beside(ident)]))
        else:
            L.append(f"Memory-bandwidth ceiling for `bw`: n/a ({basis}) — {source or 'no entry in devices/memory-bandwidth.json'}")
        L.append("")
        empty, waiting = rows_without_number(dcells)
        shown = [c for c in dcells if not (c.get("more") and (c["task"], c["model"], c["context_tokens"]) in empty)]
        sections = [(section, more) for more in (False, True) for section in grid_sections([c for c in shown if bool(c.get("more")) is more])]
        for (task, arms, grid), more in sections:
            notes = Notes(gaps.words) if gaps else None
            of_model = {(c["arm"], page_model(c)) for c in shown if c["task"] == task} if gaps else ()
            L.append(f"### {grid_heading(arms)}`{task}`{', more files and models' if more else ''}")
            L.append("")
            L.append("| model | " + " | ".join(f"{with_place(plat, a)}, {REGIME[plat]} tok/s" for a in arms) + " |")
            L.append("|---|" + "---|" * len(arms))
            for (m, ctx), slots in grid:
                line = [f"**{m}**" + (f" · ctx {ctx}" if ctx else "")]
                for a in arms:
                    group = slots[a]
                    if not group and gaps:
                        near = {page_model(c) for other in slots.values() for c in other}
                        beside = [(c["model_id"], c["file"]) for other in slots.values() for c in other]
                        line.append("· " + notes.mark(gaps.no_line(a, any((a, model) in of_model for model in near), beside)))
                    elif not group:
                        line.append("·")
                    elif len(group) == 1:
                        line.append(grid_text(group[0], notes))
                    else:
                        line.append("<br>".join(f"`{c['artifact_tag']}`: {grid_text(c, notes)}"
                                                for c in group))
                L.append("| " + " | ".join(line) + " |")
            L.append("")
            section = [c for c in shown if c["task"] == task and c["arm"] in arms and bool(c.get("more")) is more]
            under = table_notes(c for c in section if c["status"] == "measured")
            for note in (notes.lines() if notes else []) + under:
                L.extend([note, ""])
            L.append("<details><summary>per-cell detail (recipe, session, memory, prefill, bandwidth)</summary>")
            L.append("")
            header = ["model", "arm", "ctx", "artifact", "quant", "engine", "decode tok/s",
                      "spread %", "n", "left out", "text fail", f"cpu capped >{CAP_LINE}",
                      "cpu capped, counted", "artifact MB", "MB/token",
                      "bw util", "prefill tok/s", "TTFT ms", "mem MB", "mem peak MB",
                      "thermal at start", "captured", "session"]
            L.append("| " + " | ".join(header) + " |")
            L.append("|" + "---|" * len(header))
            for c in section:
                head = [c["model"], with_place(plat, c["arm"]), c["context_tokens"] or "—", f"`{c['model_id']}`" + sampler_detail(c)]
                if c["status"] in ("excluded", "missing"):
                    why = grid_text(c, notes) if notes else (f"— ({reason_text(c['reason'])})" if c["reason"] else "not yet measured")
                    row = head + ["", "", why] + [""] * (len(header) - len(head) - 3)
                else:
                    mb = f"{c['artifact_bytes'] / 1e6:.0f}" if c["artifact_bytes"] else size_words(c) or "—"
                    tok = f"{c['stream_bytes'] / 1e6:.0f}" if c["stream_bytes"] else "—"
                    dec = (f"— ({c['reason']})" if c["status"] == "text-fail"
                           else f"— (no valid run: {c['reason']})" if c["status"] in ("cpu-capped", "run-ended")
                           else marked_value(c, c["decode_tps"], fmt(c["decode_tps"])))
                    if c["status"] == "measured" and c["regime"] != REGIME[plat]:
                        dec += f" ({c['regime']})"
                    if c.get("cold_tps") is not None:
                        dec += f" (cold first call {marked_value(c, c['cold_tps'], fmt(c['cold_tps']))})"
                    dec += c.get("apart_mark") or ""
                    if pass_mark(c):
                        dec += " " + pass_mark(c)
                    if rising_mark(c):
                        dec += " " + rising_mark(c)
                    if cache_mark(c):
                        dec += " " + cache_mark(c)
                    dec += note_beside(c["reply_note"]) + note_beside(c["file_note"]) + form_mark(c, "decode_tps")
                    row = head + [
                        c["quant"], engine_words(c["arm"], c["engine"]), dec, fmt(c["spread_pct"]),
                        str(c["n"]), c["run_ended"] or "—", c["text_fail"] or "—", c["cpu_capped"] or "—",
                        c["cpu_capped_counted"] or "—", mb, tok,
                        fmt_bw(bw_of(c)) if c["bw_util_pct"] is not None else "n/a",
                        marked_value(c, c["prefill_tps"], prompt_text(c)) + (form_mark(c, "prefill_tps") if c["prefill_tps"] else ""),
                        marked_value(c, c["ttft_ms"], fmt(c["ttft_ms"], 0)) + ttft_note(c) + c.get("ttft_mark", "") + (form_mark(c, "ttft_ms") if c["ttft_ms"] else ""),
                        marked_value(c, c["mem_mb"], fmt(c["mem_mb"], 0)) + mem_note(c["mem_left_out"]) + mem_note(c["mem_apart"]),
                        marked_value(c, c["mem_peak_mb"], fmt(c["mem_peak_mb"], 0)) + mem_note(c["mem_peak_left_out"]) + mem_note(c["mem_apart"]), c["thermal_initial"] or "—",
                        f"{c['captured']}{f' ({last_measured(c)})' if c['stale'] else ''}",
                        f"`{os.path.basename(c['campaign'])}`"]
                L.append("| " + " | ".join(row) + " |")
            L.append("")
            for note in under:
                L.extend([note, ""])
            if task == "short-chat":
                L += [SHORT_PROMPT, ""]
            L.append(MEM_NOTE + " ctx = the cell's context-tokens= (its rows are the runs "
                     "recorded at that KV allocation; — = the cell pins none). artifact MB = "
                     "decimal megabytes of the whole artifact; MB/token = the bytes a decode step "
                     "reads (artifact minus per-token-gathered tables, models/artifact-bytes.json); "
                     "bw util = decode tok/s × MB/token ÷ this device's ceiling. runs A to B = the gap exceeds the task's width on this processor. left out = the "
                     "session's runs that ended badly, by their flags (run-ended-rule). text fail = "
                     "the session's runs whose decoded text failed the text check (kept out of "
                     "every number, text-check-rule) / the runs that would have pooled, cold "
                     "and warm; — = the text was not checked. cpu capped >" + CAP_LINE + " = the "
                     "session's runs during which the clock ceiling of a CPU the engine ran on "
                     "fell more than " + CAP_LINE + " below its hardware maximum and were kept out "
                     "of every number (cpu-cap-rule) / the same runs that would have pooled; cpu capped, "
                     "counted = the pool's runs under a cap, including those on Android NPU or GPU arms "
                     "and long-input CPU tasks at any fall / the same N; — = the "
                     "caps were not read (records before 2026-10-07).")
            L.append("")
            L.append("</details>")
            L.append("")
        nowhere = gaps.without_rows(ident, {c["model"].split(", ")[0] for c in dcells}) if gaps else {}
        if waiting or nowhere:
            L += ["### Followed, without a number here", ""]
            for why, models in waiting.items():
                L.append(f"- **{why[:1].upper()}{why[1:]}** " + "; ".join(f"{model} ({', '.join(f'`{t}`' for t in tasks)})" for model, tasks in models.items()) + ".")
            for why, models in nowhere.items():
                L.append(f"- **In no list: {why.rstrip('.')}.** " + "; ".join(models) + ".")
            L.append("")
    L += fastest_forms.listed(form_notes(out_cells))
    once = measured_once(out_cells)
    if once:
        L += [f"## {ONCE_HEAD}", "", ONCE_NOTE, "",
              "| phone | model | task | runtime | decode tok/s | engine | date |", "|---|---|---|---|---|---|---|"]
        for c in once:
            L.append("| " + " | ".join([c["device_display"], c["model"], f"`{c['task']}`", with_place(c["platform"], c["arm"]),
                                        grid_text(c), (c["engine"] or "—") + sampler_detail(c), c["captured"] or "—"]) + " |")
        L.append("")
        L.extend(table_notes(once))
    return "\n".join(L) + "\n"


CSV_FIELDS = ["platform", "device", "device_display", "regime", "model", "arm", "model_id",
              "task", "anchor", "status", "reason", "decode_tps", "spread_pct", "n",
              "prefill_tps", "ttft_ms", "mem_mb", "quant", "engine", "thermal_initial",
              "captured", "campaign", "stale",
              "artifact_bytes", "stream_bytes", "bw_ceiling_gbps", "bw_basis", "bw_util_pct",
              "mem_peak_mb", "context_tokens", "text_fail", "cpu_capped", "cpu_capped_counted",
              "cold_tps", "run_ended", "pass_state", "state_mark", "ttft_left_out",
              "cold_prefill_tps", "cold_ttft_ms", "still_rising", "reply_note", "text_left_out", "faster_form", "start_to_first_word_ms", "prefill_apart", "file_note", "mem_peak_since_start_mb",
              "mem_apart", "ttft_estimate", "ttft_about", "prefill_low", "prefill_high", "prefill_note"]


def write_outputs(out_cells, md, md_path, out_dir, include_cpu_capped=False):
    os.makedirs(out_dir, exist_ok=True)
    os.makedirs(os.path.dirname(os.path.abspath(md_path)) or ".", exist_ok=True)
    with atomic_write(md_path, "w") as fh:
        fh.write(md)
    csv_fields = CSV_FIELDS + (["cpu_capped_counted_max_drop"] if include_cpu_capped else [])
    if any(c.get("native_prompt") for c in out_cells):
        csv_fields.append("native_prompt")
    with atomic_write(os.path.join(out_dir, "dashboard-v1.csv"), "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=csv_fields)
        w.writeheader()
        for c in out_cells:
            row = {k: c.get(k) for k in csv_fields}
            row["reply_note"] = "; ".join(filter(None, (row["reply_note"], c.get("sampler"))))
            for k in ("decode_tps", "spread_pct", "prefill_tps", "prefill_low", "prefill_high", "ttft_ms", "mem_mb", "bw_util_pct",
                      "mem_peak_mb", "mem_peak_since_start_mb", "cold_tps", "cold_prefill_tps", "cold_ttft_ms", "start_to_first_word_ms",
                      "cpu_capped_counted_max_drop"):
                if k in row and isinstance(row[k], float):
                    row[k] = round(row[k], 2)
            w.writerow(row)
    payload = {"generated": datetime.datetime.now().isoformat(timespec="seconds"),
               "cells": out_cells}
    if include_cpu_capped:
        payload["include_cpu_capped"] = True
    with atomic_write(os.path.join(out_dir, "dashboard-v1.json"), "w") as fh:
        json.dump(payload, fh, indent=1)


def no_row_line(out_cells):
    """The models of the model list that have no row on this page, in one line; None when each has one."""
    import model_list
    models = [m for m in model_list.load()["models"] if not m.get("retired")]
    ids = {c["model_id"] for c in out_cells}
    absent = [model_list.shown(m) for m in models if not any(model_list.covers(m, i) for i in ids)]
    if not absent:
        return None
    return (f"No row on this page for {len(absent)} of the {len(models)} models in models/tracked-models.json: "
            f"{', '.join(absent)}")


def left_out_lines(rows, out_cells, scheduled, some_lists):
    """What the table does not hold, one line each. some_lists: only the lists that --cells names were asked for."""
    shown = {(c["device"], c["arm"].split(" ")[0], c["model_id"], c["task"], c.get("native_prompt") == "text") for c in out_cells}
    others = {(r["device"], r["runtime"], r["model_id"], r["task"], text_prompt(r)) for r in rows if r["decode_tps"]} - shown
    out = []
    if others:
        out.append(f"Not in this table: {len(others)} measured rows that {'--cells does' if some_lists else 'its lists do'} not name. "
                   "`./bench page` shows every row, `./bench where <model> <device>` tells of one.")
    by_hand = sorted({c["device_display"] for c in out_cells if c["device"] not in scheduled})
    if by_hand and not some_lists:
        out.append(f"No schedule measures {', '.join(by_hand)}: of these devices the table holds only what somebody measured there.")
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--cells", action="append", default=None,
                    help="cells file(s), one list alone or several (repeatable; default: every list of the schedule)")
    ap.add_argument("--summary-csv", default=None,
                    help="summary device-runs.csv path (default: <repo>/results/summary/device-runs.csv)")
    ap.add_argument("--raw-dir", action="append", default=None,
                    help="raw campaign directory for SESSION.json admission (repeatable)")
    ap.add_argument("--include-cpu-capped", action="store_true",
                    help="pool CPU-arm runs capped >15 %% (marked with a ⚠ warning badge; for shared DDP lab phones)")
    ap.add_argument("--schedule", default=os.path.join(ROOT, DEFAULT_SCHEDULE))
    ap.add_argument("--stale-days", type=int, default=None,
                    help="default: schedule.json stale_days, else 10")
    ap.add_argument("--md", default=os.path.join(ROOT, "DASHBOARD.md"))
    ap.add_argument("--out-dir", default=os.path.join(ROOT, ".dashboard"))
    ap.add_argument("--check", action="store_true",
                    help="render into a temp dir only (CI: the script runs on the shipped raw)")
    args = ap.parse_args(argv)
    summary = read_rows(args.summary_csv)
    if args.raw_dir is None and not (summary and "session_rejected" in summary[0]) and any(
            path.endswith("/SESSION.json") for path in left_out_records(ROOT)):
        # Without these files a sitting that failed its admission would read as admitted.
        print("render_dashboard: no summary here says which sessions count, and the files that do are not in this clone: "
              f"{GET_ALL_RECORDS}", file=sys.stderr)
        return 2
    cells_arg = args.cells if args.cells else os.path.join(ROOT, DEFAULT_CELLS)
    for path in args.cells or ():
        if not os.path.isfile(path):
            print(f"render_dashboard: there is no file {path}; nothing was written", file=sys.stderr)
            return 2
    if isinstance(cells_arg, list) and len(cells_arg) == 1:
        cells_arg = cells_arg[0]
    stale_days = args.stale_days
    if stale_days is None:
        stale_days = load_schedule(args.schedule).get("stale_days", 10)
    today = datetime.date.today()
    from gaps import Gaps       # here: it reads the lists through this module
    gaps = Gaps(ROOT, today)
    out_cells, cells = build(cells_arg, args.schedule, stale_days, today,
                             summary_csv=args.summary_csv, raw_dirs=args.raw_dir,
                             include_cpu_capped=args.include_cpu_capped, cells=None if args.cells else gaps.cells(cells_arg, summary))
    for c in out_cells:
        if c["status"] == "missing":
            c["reason"] = gaps.cell(c)
    after = left_out_lines(summary, out_cells, gaps.lists.keys, bool(args.cells))
    md = render_md(out_cells, cells_arg, stale_days, today,
                   include_cpu_capped=args.include_cpu_capped, gaps=gaps, after=after,
                   title=None if args.cells else f"every list of `{rel(args.schedule)}`, each on the devices it runs on")
    if args.check:
        tmp = tempfile.mkdtemp(prefix="dashboard-check-")
        write_outputs(out_cells, md, os.path.join(tmp, "DASHBOARD.md"), tmp,
                      include_cpu_capped=args.include_cpu_capped)
        print(f"rendered {len(out_cells)} device-cells from {len(cells)} file cells into {tmp}")
        return 0
    write_outputs(out_cells, md, args.md, args.out_dir,
                  include_cpu_capped=args.include_cpu_capped)
    n_meas = sum(1 for c in out_cells if c["status"] == "measured")
    n_stale = sum(1 for c in out_cells if c["stale"])
    no_row = None if args.cells else no_row_line(out_cells)
    for text in after + ([no_row] if no_row else []):       # before the line that says what was written: a program that starts this one reads the last line
        print(text.replace("`", ""))
    print(f"wrote {rel(args.md)} and {rel(args.out_dir)}/dashboard-v1.{{csv,json}}: "
          f"{n_meas} measured of {len(out_cells)} device-cells"
          f"{f', {n_stale} last measured more than {stale_days} days ago' if n_stale else ''}; every other one says why")
    return 0


if __name__ == "__main__":
    sys.exit(main())

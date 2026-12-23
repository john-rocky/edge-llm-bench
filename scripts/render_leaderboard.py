#!/usr/bin/env python3
"""Render LEADERBOARD.md from results/summary/*.csv (continuous-bench
condition 6: an always-current standings view over the accumulation layer).

  python3 scripts/render_leaderboard.py          # rewrite the generated block
  python3 scripts/render_leaderboard.py --check  # CI: fail if stale

Neutrality invariants (why cells look the way they do):
  - quantization and engine version sit NEXT TO every number
    (quant-per-arm-rule; the 2026-07-17 trophy audit).
  - structural exclusions render as "— (<reason>)" from matrices/*.cells
    (failed-runs-stay).
  - no trophy marks; rows sort by warm decode but the recipe is visible.
  - cold and warm are separate columns, never pooled (cold-warm-split);
    the headline is the SHORT-CHAT task; other tasks live in RESULTS.md.
  - a warm median whose trial spread exceeds SPREAD_FLAG carries ⚠
    (spread-rule).
  - a run that ended badly or was not the run the cell asks for (a flag of the
    summary's run_flags that ends the run: scripts/run_flags.py) pools into no
    number, like a firstEver run; the row says how many and why (run-ended-rule).
  - nor does a run whose decoded text failed the text check (summary
    text_check FAIL:…) (text-check-rule).
  - a run during which the phone capped the clock of a CPU the engine ran
    on (summary cpu_capped true) pools into no number when the ceiling fell
    by more than CPU_CAP_MAX_DROP_PCT (summary cpu_cap_drop_pct); a run whose
    ceiling fell by at most that much pools, counted (cpu-cap-rule). On an
    Android NPU or GPU arm (CPU_CAP_EXEMPT_ARMS) or an Android long-context
    task, a capped run pools at any fall, counted and marked with the largest fall.
  - nor does a llama.cpp side-build run whose own device lines did not show
    the cell's npu / gpu device (summary backend_registered false).
  - GSM8K joins on (model_id, runtime); pre-v1 quality rows have no
    model_id and deliberately do not join (tag prose is not decoded).
"""
import argparse
import csv
import glob
import math
import os
import re
import statistics
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from bench_common import (DEVICE_DISPLAY, atomic_write, bandwidth_utilization,  # noqa: E402
                          corrected_quant, fmt_bw, logical_model)
from regression_rule import SPREAD_FLAG as SPREAD_FLAG  # noqa: E402
import run_flags  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SUMMARY = os.path.join(ROOT, "results", "summary")
TARGET = os.path.join(ROOT, "LEADERBOARD.md")
BEGIN = "<!-- BEGIN GENERATED: scripts/render_leaderboard.py -->"
END = "<!-- END GENERATED: scripts/render_leaderboard.py -->"
HEADLINE_TASK = "short-chat"
# cpu-cap-rule line (2026-10-08, methodology/fairness-rules.md §13): a run
# flagged cpu-capped still pools, counted and marked, while the clock ceiling of the CPUs
# the engine ran on fell by at most this many percent (summary cpu_cap_drop_pct: the
# largest (1 - min / hw) x 100 over their cpufreq policies); a deeper cap keeps it out of
# every pool unless an exception applies. Material, the Galaxy S26 of 2026-10-08
# (results/raw/2026-10-08-dashboard-ortgenai-v1-s26-*-android): the largest fall of a run was 3-14 % in the LiteRT-LM GPU
# anchor's run 1 and the ONNX Runtime GenAI Qwen3 1.7B short-chat runs, 19 % in its 4B
# short-chat runs and 49-58 % in every 1K launch (the prime cluster, policy6, fell
# furthest in each).
CPU_CAP_MAX_DROP_PCT = 15
# cpu-cap-rule, the accelerator arms (2026-10-08, methodology/fairness-rules.md
# §13): the Android arms whose engine places the model on the NPU or the GPU. A run of theirs
# flagged cpu-capped pools, counted and marked with its fall, whatever the fall; the line above
# holds for other arms outside Android long-context tasks (the CPU arms llama.cpp,
# litert-lm-cpu, executorch-xnnpack, onnxruntime-genai-cpu, litert-cpu).
# On accelerator arms the capped CPUs carry the engine's host
# side. Material, the Galaxy S26 (notes outside this repo,
# 2026-10-07/08): five llama-bench tg256 repetitions under a cap that set in during the test
# spread 1.2 % with no trend on the NPU arm and fell 3.4 % from the first to the last on the
# GPU arm (the cap's direction; the cause not established); the cap follows the SoC's
# temperature, not the skin sensor or charging, so no phone setting removes it; with the line
# alone the Qwen3 1.7B 1K cells of both llama.cpp arms (28-44 %) and every protocol cell
# (53-63 %) had no valid run. Only the Android runner reads the caps: the same arm names on
# the Mac and the iPhone carry no flag. To revert the accelerator exemption, make
# CPU_CAP_EXEMPT_ARMS empty. To revert the Android long-context exemption, make
# is_android_long_context always return False (also used for the dashboard's marks).
# Either change is independent. Re-render the surfaces with the default options
# using the existing summary, which depends on neither exemption.
CPU_CAP_EXEMPT_ARMS = frozenset({
    "llama.cpp-npu",      # llama.cpp side build, Hexagon NPU (--device HTP0)
    "llama.cpp-gpu",      # llama.cpp side build, Adreno GPU through OpenCL (--device GPUOpenCL)
    "litert-lm-npu",      # LiteRT-LM, NPU through the Qualcomm dispatch
    "litert-lm-gpu",      # LiteRT-LM, GPU
    "executorch-vulkan",  # ExecuTorch, Vulkan delegate (GPU)
    "executorch-qnn",     # ExecuTorch, QNN delegate (Hexagon NPU)
})
# cpu-cap-rule (2026-12-20): every tested Galaxy S26 long-context CPU run fell
# past 15 %, even after cooling to the starting temperature. Keep the measured
# rates and disclose the largest fall (methodology/fairness-rules.md §13).
LONG_CONTEXT_TASK_PREFIX = "long-context-"
# cold-warm-split, the headline regime per platform (moved here from render_dashboard on
# 2026-11-06, so that arm_row reads prefill and TTFT by it as the surfaces read decode):
# the Apple harnesses have in-process warm runs, the Android and Windows CLIs compare fresh-process cold
# runs — the column header says which
REGIME = {"ios": "warm", "mac": "warm", "android": "cold", "windows": "cold"}
# the protocol task family (native-benchmark-<P>x<D>: one launch of an engine's own benchmark
# entry; methodology/protocol-gemma4.md, docs/dashboard-cells-v1.md)
PROTOCOL_TASK_PREFIX = "native-benchmark-"


def headline_regime(plat, task, a):
    """The regime cell `task` on `plat` headlines from arm_row result `a` (cold-warm-split: one
    regime per number, never mixed). A text-task cell reads its platform's (REGIME). A protocol
    cell reads the protocol's regime, warm (methodology/protocol-gemma4.md: warm
    for the side-by-side, cold reported separately as first use), wherever its session has warm
    runs, on every platform and for every arm alike — LiteRT-LM benchmark() calls 2..N of a
    launch, Core AI trials 1..N (the trials llm-benchmark averages), llama-bench's in-process
    repeats — and its cold median only where the session has none (one call per launch, as the
    sittings before 2026-10-08 ran). The one rule for this table, the dashboard page
    (litert-bench-dashboard make_cell) and arm_row's prefill and TTFT. Reads only a["warm_n"]."""
    if task.startswith(PROTOCOL_TASK_PREFIX):
        return "warm" if a["warm_n"] else "cold"
    return REGIME[plat]


def load(name):
    path = os.path.join(SUMMARY, name)
    if not os.path.exists(path):
        return []
    with open(path) as fh:
        return list(csv.DictReader(fh))


def fnum(v):
    try:
        n = float(v)
    except (TypeError, ValueError):
        return None
    return n if math.isfinite(n) else None


def device_name(model_identifier):
    # modelIdentifier ("iPhone18,1") is the join key; DEVICE_DISPLAY keys are
    # filename labels — show the identifier as-is when no mapping applies.
    return DEVICE_DISPLAY.get(model_identifier, model_identifier)


_VERSION_TAG = re.compile(r"^v?\d+(\.\d+)+$")


def latest_session(rows):
    """Rows of the newest capture SESSION for one (device, runtime, model) cell —
    cross-session pooling is invalid. A session is a
    campaign dir (one sitting), not a calendar date: two sittings on one day
    must not pool (2026-08-24, a fair-thermal morning + a nominal evening
    retake of MiniCPM produced a fictitious pooled warm median under the old
    date key). Date remains the key for legacy flat rows with no campaign.

    Engine first, then time: a regression pair re-measures the OLD engine
    after the new one (the v0.15.0 baseline rehearsal ran after the v0.16.0
    capture), so pure timestamp order would crown the baseline. When every
    engine string in the cell is a comparable version tag, the newest engine
    wins before the newest session; hash/opaque engines keep timestamp order.
    A cell that mixes version tags and labels keeps its tag rows first: a build
    registered under a label (`bench matrix --ddp --engine-build`) never crowns
    a standing cell; its rows stay in the summary."""
    engines = {r["engine_version"] or "" for r in rows}
    tags = {e for e in engines if _VERSION_TAG.match(e)}
    if tags and tags != engines:
        rows, engines = [r for r in rows if (r["engine_version"] or "") in tags], tags
    if len(engines) > 1 and all(_VERSION_TAG.match(e) for e in engines):
        top = max(engines, key=lambda e: [int(x) for x in re.findall(r"\d+", e)])
        rows = [r for r in rows if (r["engine_version"] or "") == top]

    def skey(r):
        return r["campaign"] or (r["timestamp"] or "")[:10]
    newest = max(rows, key=lambda r: r["timestamp"] or "")
    sess = [r for r in rows if skey(r) == skey(newest)]
    return sess, max((r["timestamp"] or "")[:10] for r in sess)


def is_android_long_context(r):
    return r.get("platform") == "android" and (r.get("task") or "").startswith(LONG_CONTEXT_TASK_PREFIX)


def shallow_cap(r, arm=None, include_cpu_capped=False):
    """A row flagged cpu-capped that pools, counted (cpu-cap-rule): on an arm of
    CPU_CAP_EXEMPT_ARMS or an Android long-context task whatever its fall, otherwise when
    its engine CPUs' clock ceiling fell by at most CPU_CAP_MAX_DROP_PCT (summary cpu_cap_drop_pct, read as the
    column shows it), or when include_cpu_capped=True (opt-in for shared lab phones whose
    CPUs start capped >15 %, marked explicitly on the surfaces). arm = the row's arm, by
    default its runtime column. A CPU arm's flagged row without the column (a summary built
    before 2026-10-08) stays out unless an exception applies."""
    if r.get("cpu_capped") != "true":
        return False
    if include_cpu_capped:
        return True
    if (r.get("runtime") if arm is None else arm) in CPU_CAP_EXEMPT_ARMS:
        return True
    if is_android_long_context(r):
        return True
    drop = fnum(r.get("cpu_cap_drop_pct"))
    return drop is not None and drop <= CPU_CAP_MAX_DROP_PCT


def text_fail_flags(r):
    """What the text check says of a run that failed it ([""] = no reason given), [] when it passed or was not checked."""
    check = r.get("text_check") or ""
    if check.startswith("FAIL"):
        return check[len("FAIL:"):].split(",")
    return [] if check else run_flags.ended(r, run_flags.TEXT)


def is_backend_off(r):
    """A run that did not run on the cell's device, by its device lines or by its flags."""
    return r.get("backend_registered") == "false" or bool(run_flags.ended(r, run_flags.BACKEND))


def run_ended_flags(r):
    """The flags that say a run ended badly or ran on another device; a failed reply has its own (text_fail_flags)."""
    return run_flags.ended(r) + (["backend-not-registered"] if is_backend_off(r) else [])


def would_pool(a):
    """The session's runs that would have pooled (arm_row result `a`), cache-build runs aside: the N of every
    "k of N runs"."""
    return a["n"] + a["run_ended_n"] + a["text_fail_n"] + a["cpu_capped_n"] + a["backend_off_n"]


def run_ended_reason(a):
    """The flags that left runs of arm_row result `a` out (run-ended-rule and the device check) and how many, "" when
    none did."""
    k = a["run_ended_n"] + a["backend_off_n"]
    flags = [a["run_ended_flags"]] if a["run_ended_n"] else []
    flags += ["backend-not-registered"] if a["backend_off_n"] else []
    return f"{', '.join(flags)} ({k} of {would_pool(a)} runs)" if k else ""


def run_ended_note(a):
    """The same as the leaderboard's date column carries it."""
    return f" ✕ left out: {run_ended_reason(a)}" if run_ended_reason(a) else ""


def arm_row(rows, include_cpu_capped=False):
    """One leaderboard line from one cell's latest-session rows."""
    sess, date = latest_session(rows)
    # firstEver rows are the engine-cache build (cold-warm-split: reported
    # separately, never as the engine's speed) — they stay in the session for
    # quant/engine identity but contribute to no metric pool
    meas = [r for r in sess if r.get("first_ever") != "True"]
    # run-ended-rule: a run that ended badly (a wrong exit, a timeout, other token counts than
    # the cell's) is not a measurement, whatever rates it printed; first, so that such a run gives
    # this reason and not the empty reply it left behind; .get: summaries built before
    # 2026-12-23 have no run_flags column
    run_ended = [r for r in meas if run_flags.ended(r)]
    meas = [r for r in meas if not run_flags.ended(r)]
    # text-check-rule: a run whose decoded text failed the text check is not a
    # measurement either — same treatment, counted so the surfaces can say why
    # a pool shrank or emptied; .get: summaries built before 2026-10-06 have no
    # text_check column
    text_fail = [r for r in meas if text_fail_flags(r)]
    text_checked = sum(1 for r in meas if r.get("text_check") or text_fail_flags(r))
    meas = [r for r in meas if not text_fail_flags(r)]
    # cpu-cap-rule: a run during which the ceiling of a CPU the engine ran on fell
    # more than CPU_CAP_MAX_DROP_PCT below its hardware maximum measured the phone's
    # cap, not the engine — same treatment again, after the text check (a run that
    # failed both counts as a text failure); a shallower cap pools, counted below, and
    # so does any cap on an accelerator arm, an Android long-context task (shallow_cap),
    # or when include_cpu_capped=True; summaries built before 2026-10-07 have no cpu_capped
    cpu_capped = [r for r in meas
                  if r.get("cpu_capped") == "true"
                  and not shallow_cap(r, include_cpu_capped=include_cpu_capped)]
    cpu_read = sum(1 for r in meas if r.get("cpu_capped"))
    meas = [r for r in meas
            if r.get("cpu_capped") != "true"
            or shallow_cap(r, include_cpu_capped=include_cpu_capped)]
    # a run whose own device lines did not show the cell's device measured another
    # device — same treatment, last; .get: summaries built before 2026-10-07 have no
    # backend_registered column
    backend_off = [r for r in meas if is_backend_off(r)]
    meas = [r for r in meas if not is_backend_off(r)]
    # the pool's runs that ran under a cap and passed shallow_cap: the surfaces mark the
    # number with how many there were and the largest fall among them
    capped_counted = [r for r in meas if shallow_cap(r, include_cpu_capped=include_cpu_capped)]
    counted_drops = [fnum(r.get("cpu_cap_drop_pct")) for r in capped_counted]
    counted_start_drops = [fnum(r.get("cpu_cap_start_drop_pct")) for r in capped_counted]
    # A static cap is a property of each run. Two group maxima may come from
    # different runs, and missing launch samples cannot establish a static cap.
    starts_complete = bool(capped_counted) and None not in counted_start_drops
    warm = [fnum(r["decode_tps"]) for r in meas if r["cold_run"] == "False"]
    warm = [v for v in warm if v]
    cold = [fnum(r["decode_tps"]) for r in meas if r["cold_run"] == "True"]
    cold = [v for v in cold if v]
    wmed = statistics.median(warm) if warm else None
    spread = ((max(warm) - min(warm)) / wmed * 100) if wmed and len(warm) > 1 else 0.0
    # Cold median + spread for the regimes that have no warm runs (Android
    # v1: every run is a fresh process). `cold` below stays the session's
    # last cold run — the leaderboard's historical column — so nothing that
    # renders from it moves; the dashboard reads cold_median where the
    # platform's headline regime is cold (no-cherry-pick: the median of the
    # session's runs, with its spread, never a single trial).
    cmed = statistics.median(cold) if cold else None
    cspread = ((max(cold) - min(cold)) / cmed * 100) if cmed and len(cold) > 1 else 0.0
    # cold-warm-split for prefill and TTFT as for decode (2026-11-06): one median over
    # the runs of the regime the cell headlines (headline_regime: its platform's for a text
    # task, warm for a protocol cell whose session has warm runs), never over both. Pooled
    # together, a cell whose cold and warm prefill read apart moved with the mix of its runs:
    # the Pixel 11 Pro's Qwen3 0.6B CPU long-context-1024 cell (cold 113-123 tok/s, warm
    # 169-176) read 168.6 on 2026-11-05 (its first-ever cold run out of the pool) and 119.3 on
    # the 2026-11-06 retake (none out; one warm run at 115.2), a 29.3 % fall that held the post
    # (prefill-drop) where cold against cold read -3.5 % and warm against warm +4.0 %. A session
    # whose platform or task is not one value, or a text task on a platform REGIME does not
    # name, keeps the pool of all its runs (prefill_regime "").
    plats = {r.get("platform") or "" for r in sess}
    tasks = {r.get("task") or "" for r in sess}
    p_regime = ""
    if len(plats) == 1 and len(tasks) == 1:
        plat, task = next(iter(plats)), next(iter(tasks))
        if task.startswith(PROTOCOL_TASK_PREFIX) or plat in REGIME:
            p_regime = headline_regime(plat, task, {"warm_n": len(warm)})
    p_runs = ([r for r in meas if r["cold_run"] == ("False" if p_regime == "warm" else "True")]
              if p_regime else meas)
    prefill = [fnum(r["prefill_tps"]) for r in p_runs]
    prefill = [v for v in prefill if v]
    ttft = [fnum(r["ttft_ms"]) for r in p_runs]
    ttft = [v for v in ttft if v]
    # iOS rows carry phys_footprint; android rows only RSS (no Android
    # equivalent of footprint — never fabricated). Same column, semantics
    # disclosed in the header note.
    mem = [fnum(r["mem_footprint_median_mb"]) or fnum(r["mem_resident_median_mb"])
           for r in meas]
    mem = [v for v in mem if v]
    # per-run high-water, same basis choice as mem; .get: summaries built
    # before 2026-10-06 have no peak columns
    mem_peak = [fnum(r.get("mem_footprint_peak_mb")) or fnum(r.get("mem_resident_peak_mb"))
                for r in meas]
    mem_peak = [v for v in mem_peak if v]
    quants, qcorr = set(), False
    for r in sess:
        # corrected_quant also restores an audited label for rows recorded
        # without one (the Android Qwen3-4B LiteRT case), so it runs on every row
        q, c = corrected_quant(r["runtime"], r["model_id"], r["quantization"] or "", r)
        if q:
            quants.add(q)
            qcorr = qcorr or c
    quants = sorted(quants)
    engines = sorted({r["engine_version"] for r in sess if r["engine_version"]})
    files = sorted({os.path.basename(r.get("model_file") or "") for r in sess} - {""})
    return {
        "warm": wmed, "warm_n": len(warm), "spread": spread,
        "cold": cold[-1] if cold else None,
        "cold_median": cmed, "cold_n": len(cold), "cold_spread": cspread,
        "campaign": sess[0]["campaign"] if sess else "",
        "thermal_initial": sorted({r.get("thermal_initial") or "" for r in meas}),
        "prefill": statistics.median(prefill) if prefill else None,
        # of the same runs as prefill, as "spread" is of the warm decode
        "prefill_spread": ((max(prefill) - min(prefill)) / statistics.median(prefill) * 100) if len(prefill) > 1 else 0.0,
        "ttft": statistics.median(ttft) if ttft else None,
        # the regime prefill and ttft were read in ("cold" / "warm"; "" = all runs, see above)
        "prefill_regime": p_regime,
        "mem": statistics.median(mem) if mem else None,
        "mem_peak": statistics.median(mem_peak) if mem_peak else None,
        "mem_peak_n": len(mem_peak),
        "quant": (" / ".join(quants) or "unrecorded") + ("†" if qcorr else ""),
        "engine": " / ".join(engines) or "pre-stamp",
        "date": date, "n": len(meas),
        # the session's model file when it ran one file (bench_common.artifact_entry's dated entries)
        "model_file": files[0] if len(files) == 1 else "",
        # runs that ended badly, kept out of the pool, and the flags that say so
        "run_ended_n": len(run_ended),
        "run_ended_flags": ", ".join(sorted({f for r in run_ended for f in run_flags.ended(r)})),
        # runs the text check kept out of the pool, the flags they raised, and
        # how many of the would-be pool were checked at all (0 = no text check)
        "text_fail_n": len(text_fail),
        "text_fail_flags": ", ".join(sorted({f for r in text_fail for f in text_fail_flags(r) if f})),
        "text_checked_n": text_checked,
        # runs the CPU cap kept out of the pool (a fall past CPU_CAP_MAX_DROP_PCT), the
        # pool's counted capped runs with the largest fall among them (None: none, or no fall
        # recorded), and the runs past the
        # text check whose caps were read, capped or not (0 = not read: no cpu-cap-rule
        # verdict)
        "cpu_capped_n": len(cpu_capped),
        "cpu_capped_counted_n": len(capped_counted),
        "cpu_capped_counted_max_drop": max((v for v in counted_drops if v is not None), default=None),
        "cpu_capped_counted_start_drop": max(counted_start_drops) if starts_complete else None,
        "cpu_capped_counted_static": starts_complete and counted_start_drops == counted_drops,
        "cpu_read_n": cpu_read,
        # runs their device lines kept out of the pool (backend-not-registered)
        "backend_off_n": len(backend_off),
    }


def quality_lookup(quality_rows):
    out = {}
    for r in quality_rows:
        if r.get("model_id") and r.get("runtime"):
            key = (r["model_id"], r["runtime"])
            out.setdefault(key, []).append(r)
    return out


def structural_exclusions():
    """exclude= cells from matrices/*.cells, grouped by platform."""
    out = {}
    for path in sorted(glob.glob(os.path.join(ROOT, "matrices", "*.cells"))):
        for raw in open(path):
            line = raw.split("#", 1)[0].strip()
            if not line:
                continue
            parts = line.split()
            if len(parts) < 4:
                continue
            reason = next((p.split("=", 1)[1] for p in parts[4:]
                           if p.startswith("exclude=")), None)
            if reason:
                runtime = parts[1]
                if runtime == "litert-lm":
                    if "ynnpack=0" in parts[4:]:
                        runtime = "litert-lm-cpu-xnnpack"
                    elif "ynnpack=1" in parts[4:]:
                        runtime = "litert-lm-cpu-ynnpack"
                out.setdefault(parts[0], set()).add(
                    (runtime, parts[2], parts[3], reason))
    return out


def beside_label(r, plat, beside):
    """The line a record goes to: "<runtime> <tag>" when a beside= cell claims its release on the record's device,
    else its runtime. beside = (claims, device keys) from beside_tags()."""
    claims, keys_of = beside
    tag = r.get("engine_version") or ""
    keys = keys_of.get(r["device"], ())
    on = [eo for t, eo in claims.get((plat, r["runtime"], r["model_id"]), ()) if t == tag]
    # the same rule as the dashboard (render_dashboard.exclusion): a beside line excluded on this device claims nothing
    return f"{r['runtime']} {tag}" if any(not any(k in eo for k in keys) for eo in on) else r["runtime"]


def beside_tags():
    """The releases beside= cells claim, per (platform, arm, model id), for this page's headline task only, each with
    its exclude-on= map; and the schedule's device keys per device identifier. Their records form their own line
    "<arm> <tag>", so a newer release never takes the pinned line's place. The arms come from render_dashboard.arm_of
    and the exclusion rule is the dashboard's, so both surfaces claim the same records."""
    # here, not at the top: render_dashboard imports this module
    from render_dashboard import arm_of, device_keys, load_schedule, DEFAULT_SCHEDULE
    from validate_cells import parse_exclude_on, parse_line
    out = {}
    for path in sorted(glob.glob(os.path.join(ROOT, "matrices", "*.cells"))):
        for raw in open(path):
            line = raw.split("#", 1)[0].strip()
            if "beside=" not in line:
                continue  # only beside lines are parsed: a malformed other line never stops this page
            try:
                plat, rt, mid, task, opts = parse_line(line)
                eo = parse_exclude_on(opts["exclude-on"]) if opts.get("exclude-on") else {}
            except ValueError:
                continue
            if (not opts.get("beside") or task != HEADLINE_TASK or opts.get("manual") == "1"
                    or opts.get("exclude")):
                continue
            out.setdefault((plat, arm_of(plat, rt, opts), mid), []).append((opts["beside"], eo))
    if not out:
        return out, {}
    try:
        keys_of = device_keys(load_schedule(os.path.join(ROOT, DEFAULT_SCHEDULE)))
    except (OSError, ValueError):
        keys_of = {}
    return out, keys_of


def fmt(v, unit=""):
    if v is None:
        return "—"
    return f"{v:.1f}{unit}"


def generate():
    device_rows = load("device-runs.csv")
    qlook = quality_lookup(load("quality.csv"))
    excl = structural_exclusions()
    beside = beside_tags()
    from render_dashboard import is_beside_capture    # here: render_dashboard imports this module

    # (platform, device) -> logical model -> (runtime, model_id) -> rows
    tree = {}
    latest_stamp = ""
    for r in device_rows:
        if r["task"] != HEADLINE_TASK or not r["model_id"] or not r["device"]:
            continue
        latest_stamp = max(latest_stamp, (r["timestamp"] or "")[:10])
        plat = r.get("platform") or "?"
        label = beside_label(r, plat, beside)
        if label == r["runtime"] and is_beside_capture(plat, label, r["model_id"], r["task"], r.get("source")):
            continue    # measured beside the pinned release by a line that is gone, or left out on this device
        tree.setdefault((plat, r["device"]), {}) \
            .setdefault(logical_model(r["model_id"]), {}) \
            .setdefault((label, r["model_id"]), []).append(r)

    lines = [
        BEGIN,
        "",
        f"Generated from `results/summary/*.csv` (latest capture {latest_stamp or 'n/a'}) "
        "by `scripts/render_leaderboard.py` — do not edit inside the markers.",
        "",
        f"Headline task: **{HEADLINE_TASK}**, warm = median of same-session warm runs "
        "(cold-warm-split); other tasks and full history: RESULTS.md. Rows sort by warm "
        "decode; the recipe (quantization, engine build) is part of every row — a faster "
        "number under a different recipe is a different deployment profile, not a win.",
        "",
        "† = quantization label carries the audited in-place correction "
        "(the Gemma 4 E2B / E4B `.litertlm` is the wNa8o8 mobile schema; early rows recorded "
        "\"INT4 (QAT)\" — quant-label-rule). mem MB = phys_footprint on Apple rows, "
        "RSS on Android rows (no footprint equivalent; methodology/android.md). "
        "bw util = the headline decode (warm on Apple, cold median on Android) × "
        "bytes per token (the artifact minus per-token-gathered tables such as Gemma 4's "
        "per-layer embeddings; `models/artifact-bytes.json`) ÷ the device's memory-bandwidth "
        "ceiling (`devices/memory-bandwidth.json`, cited per device; `~` = derived or "
        "estimated ceiling, not a vendor figure; — = no citable ceiling or unregistered "
        "artifact). A recipe-normalized estimate, never a ranking. "
        "✕ left out: <flags> (k of N runs) = k of the session's N runs ended badly or were not the "
        "run the cell asks for, and no number counts them (scripts/run_flags.py).",
        "",
    ]
    for plat in ("mac", "ios", "android"):
        keys = sorted(k for k in tree if k[0] == plat)
        if not keys and plat not in excl:
            continue
        lines.append(f"## {plat}")
        lines.append("")
        if plat == "android":
            lines.append(
                "Android decode spans are not budget-matched across arms: llama-cli "
                "caps at the 128-token task budget, while `litert_lm_main` runs to "
                "the model's own stop (441–1037 generated tokens per run in the raw "
                "records) — v0.16.0 has no working output cap on that binary. LiteRT "
                "decode rates reproduce within ~1% across sessions, so the longer "
                "span is not visibly depressing them, but the asymmetry is real and "
                "per-run token counts are in `results/raw/` "
                "(budget-mode-rule; methodology/android.md).")
            lines.append("")
        for key in keys:
            _, dev = key
            models = tree[key]
            # comparison first: models with >=2 arms, then single-arm cells compactly
            multi = {m: arms for m, arms in models.items() if len(arms) >= 2}
            single = {m: arms for m, arms in models.items() if len(arms) < 2}
            lines.append(f"### {device_name(dev)}")
            lines.append("")
            for model in sorted(multi):
                arms = multi[model]
                lines.append(f"**{model}**")
                lines.append("")
                lines.append("| runtime | artifact | quant | engine | warm tok/s | cold tok/s | bw util | prefill tok/s | TTFT ms | mem MB | GSM8K | captured |")
                lines.append("|---|---|---|---|---|---|---|---|---|---|---|---|")
                entries = []
                for (rt, mid), rows in arms.items():
                    a = arm_row(rows)
                    q = qlook.get((mid, rt.split(" ")[0]))
                    if q:
                        qbest = q[-1]
                        thinking = qbest.get("thinking") or "off"
                        qtxt = f"{float(qbest['acc'])*100:.1f}% (n={qbest['n']}, thinking {thinking})"
                    else:
                        qtxt = "—"
                    entries.append((a["warm"] or 0, rt, mid, a, qtxt))
                for _, rt, mid, a, qtxt in sorted(entries, reverse=True):
                    warm_txt = fmt(a["warm"])
                    if a["warm"] and a["spread"] > SPREAD_FLAG:
                        warm_txt += f" ⚠spread {a['spread']:.0f}%"
                    headline = a["warm"] if plat != "android" else a["cold_median"]
                    bw = fmt_bw(bandwidth_utilization(headline, rt.split(" ")[0], mid, dev, plat, a["model_file"], a["date"]))
                    lines.append(
                        f"| {rt} | `{mid}` | {a['quant']} | {a['engine']} | {warm_txt} | "
                        f"{fmt(a['cold'])} | {bw} | {fmt(a['prefill'])} | {fmt(a['ttft'])} | "
                        f"{fmt(a['mem'])} | {qtxt} | {a['date']}{run_ended_note(a)} |")
                lines.append("")
            if single:
                lines.append("<details><summary>single-arm cells (no cross-runtime comparison)</summary>")
                lines.append("")
                lines.append("| model | runtime | artifact | quant | engine | warm tok/s | cold tok/s | captured |")
                lines.append("|---|---|---|---|---|---|---|---|")
                for model in sorted(single):
                    for (rt, mid), rows in single[model].items():
                        a = arm_row(rows)
                        # same ⚠ as the comparison branch — a wide cell is no
                        # less wide for lacking a rival (audited 2026-08-27:
                        # three >5% cells published unmarked through this gap)
                        warm_txt = fmt(a["warm"])
                        if a["warm"] and a["spread"] > SPREAD_FLAG:
                            warm_txt += f" ⚠spread {a['spread']:.0f}%"
                        lines.append(f"| {model} | {rt} | `{mid}` | {a['quant']} | {a['engine']} | "
                                     f"{warm_txt} | {fmt(a['cold'])} | {a['date']}{run_ended_note(a)} |")
                lines.append("")
                lines.append("</details>")
                lines.append("")
        if plat in excl:
            lines.append("**Structural exclusions** (failed-runs-stay — the row exists, the reason is the datum):")
            lines.append("")
            for rt, mid, task, reason in sorted(excl[plat]):
                lines.append(f"- `{rt} {mid} {task}` — {reason}")
            lines.append("")
    lines.append(END)
    return "\n".join(lines) + "\n"


HEADER = """# Leaderboard — current standings per platform

Neutral, reproducible standings for local LLM runtimes on-device. Every number
carries its recipe (quantization + engine build): arms run at their own best
available build, which is only a fair comparison when the recipe is visible.
Method and rules: `methodology/fairness-rules.md`. Raw records: `results/`.
Regenerate: `python3 scripts/build_summary.py && python3 scripts/render_leaderboard.py`.

"""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    args = ap.parse_args()
    block = generate()
    if os.path.exists(TARGET):
        current = open(TARGET).read()
        if BEGIN in current and END in current:
            head, _, rest = current.partition(BEGIN)
            _, _, tail = rest.partition(END)
            new = head + block.rstrip("\n").replace(BEGIN + "\n", BEGIN + "\n", 1) + tail
            new = head + block + tail.lstrip("\n")
        else:
            new = current.rstrip("\n") + "\n\n" + block
    else:
        new = HEADER + block
    if args.check:
        if not os.path.exists(TARGET) or open(TARGET).read() != new:
            print("LEADERBOARD.md is stale — run scripts/render_leaderboard.py", file=sys.stderr)
            return 1
        print("LEADERBOARD.md is up to date.")
        return 0
    with atomic_write(TARGET) as fh:
        fh.write(new)
    print(f"wrote {os.path.relpath(TARGET, ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

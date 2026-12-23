#!/usr/bin/env python3
"""Normalize every structured result in the repo into results/summary/ (continuous-bench
condition 2: machine-readable accumulation, kept separate from the raw logs).

Inputs (read-only):
  results/quality/*.json                 six historical schema variants (see gap audit)
  results/raw/**/app-path*/*.json        device per-run records (BenchmarkResult shape)
  results/raw/**/device-jsonl/*.json     warm-matrix campaign pulls (same shape)
  results/raw/*.jsonl                    flat records behind RESULTS.md (same shape;
                                         single pretty JSON or one record per line)

Duplicate records (a campaign pull later imported to a flat file) are dropped by
record UUID, campaign shapes winning over flat.

Outputs (overwritten each run — derived data, raw stays canonical):
  results/summary/quality.csv
  results/summary/device-runs.csv
  results/summary/README.md

Stdlib only. Idempotent. New writers should emit schema/result.v1.json natively;
this script is the bridge for pre-v1 records.
"""
import argparse, csv, glob, io, json, os, subprocess, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from bench_common import GET_ALL_RECORDS, atomic_write, corrected_engine, left_out_records  # noqa: E402
import run_flags  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "results", "summary")


def rel(p, base=None):
    return os.path.relpath(p, ROOT if base is None else base)


QUALITY_EXTRA = ["schema_version", "timestamp", "runtime", "thinking",
                 "engine_version", "engine_artifact",
                 "model_id", "model_quantization"]


def build_quality(out_dir=None):
    target_out = OUT if out_dir is None else out_dir
    os.makedirs(target_out, exist_ok=True)
    rows = []
    # regression/*/ holds re-captures made by `./reproduce ... --regress` (condition 3);
    # they accumulate alongside the published reports, distinguished by `source`.
    files = (glob.glob(os.path.join(ROOT, "results", "quality", "*.json"))
             + glob.glob(os.path.join(ROOT, "results", "quality", "regression", "*", "*.json")))
    for f in sorted(files):
        d = json.load(open(f))
        if "mode" in d and "results" in d:  # fakequant harness variant
            rows.append({
                "source": rel(f), "tag": d.get("mode"), "n": d.get("n"),
                "correct": d.get("ok"),
                "acc": round(d.get("ok", 0) / d["n"], 4) if d.get("n") else None,
                "max_tokens": None, "runtime_build": None, "backend": None,
                "bundle": None, "has_correction_note": "rescored" in d,
                "gen_tokens_median": None, "decode_tps_median": None,
                **{k: None for k in QUALITY_EXTRA},
            })
            continue
        rows.append({
            "source": rel(f), "tag": d.get("tag"), "n": d.get("n"),
            "correct": d.get("correct"), "acc": d.get("acc"),
            "max_tokens": d.get("max_tokens") or d.get("max_output_tokens"),
            "runtime_build": d.get("runtime_build"), "backend": d.get("backend"),
            "bundle": d.get("bundle"),
            "has_correction_note": bool(d.get("correction") or d.get("note")),
            "gen_tokens_median": d.get("gen_tokens_median"),
            "decode_tps_median": d.get("decode_tps_median"),
            "schema_version": d.get("schemaVersion"),
            "timestamp": d.get("timestamp"),
            "runtime": d.get("runtime"),
            "thinking": d.get("conditions", {}).get("thinking"),
            "engine_version": d.get("engineVersion"),
            "engine_artifact": d.get("engineArtifact"),
            # v1 reports carry model identity (parity_gsm8k.py emits model.id /
            # model.quantization) — the quality<->speed join key is
            # (model_id, runtime, thinking). Pre-v1 rows stay empty: tag prose is
            # not decoded by guessing.
            "model_id": d.get("model", {}).get("id"),
            "model_quantization": d.get("model", {}).get("quantization"),
        })
    path = os.path.join(target_out, "quality.csv")
    # a fresh checkout (e.g. the carved-out harness repo) starts with no
    # quality reports — emit a header-only csv instead of crashing
    fields = list(rows[0].keys()) if rows else (
        ["source", "tag", "n", "correct", "acc", "max_tokens", "runtime_build",
         "backend", "bundle", "has_correction_note", "gen_tokens_median",
         "decode_tps_median"] + QUALITY_EXTRA)
    with atomic_write(path, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=fields)
        w.writeheader(); w.writerows(rows)
    return path, len(rows)


# Historical flat-file device labels -> hardware identifiers, so label-space
# rows and identifier-space rows of the SAME machine join. Factual basis, not
# guesswork: the author's "m4max" machine was chassis-verified as a Mac Studio
# Mac16,9 via system_profiler on 2026-08-15
# (results/raw/2026-08-15-muse-glimmer-30b-3way/ENV.md). m3air (a MacBook Air,
# different machine) is deliberately NOT aliased.
DEVICE_ALIASES = {"m4max": "Mac16,9"}


def context_tokens_of(d, m):
    """The KV allocation a run was configured with, as the summary's context_tokens.

    Mac records write metrics.contextTokensConfigured; the Android runner writes
    conditions.contextTokens (an int when the cell carried context-tokens=, the
    string "bundle-default" otherwise — android/bench/run_cell.py engine_command).
    Reading only the Mac field left every Android long-context row blank, so the
    S26 ladder's three allocations pooled into one cell (found 2026-10-02)."""
    v = m.get("contextTokensConfigured")
    if v in (None, ""):
        v = (d.get("conditions") or {}).get("contextTokens")
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return v if (isinstance(v, str) and v.isdigit()) else None
    return int(v)


# the session checker's text screen of a campaign dir's Mac / iPhone text cells (2026-10-19):
# <campaign dir>/text_screen.json, written by scripts/session_check.py, read into text_check
TEXT_SCREEN = "text_screen.json"
TEXT_SCREEN_SCHEMA = "text-screen.v1"


def cell_key_of(d):
    """A cell as scripts/session_check.py names it in its findings and keys it in text_screen.json:
    arm, model, task and the engine build the record stamps."""
    return (f"{d.get('runtime')} {(d.get('model') or {}).get('id')} {d.get('task')} "
            f"({d.get('engineVersion') or 'unstamped'})")


def prompt_version_of(d):
    """conditions.promptVersion as the summary's prompt_version: the version of the task's prompt text
    (prompts/text/versions.tsv), None where the record names none (the text the task id was born
    with, or a record written before 2026-10-19)."""
    v = (d.get("conditions") or {}).get("promptVersion")
    return v if isinstance(v, str) and v else None


def campaign_dir_of(f, raw_dirs=None):
    """The results/raw/<campaign> dir a record file lies in, at any depth, or None for a flat
    results/raw/*.jsonl file."""
    abs_f = os.path.abspath(f)
    if raw_dirs:
        for rdir in raw_dirs:
            abs_r = os.path.abspath(rdir)
            if abs_f.startswith(abs_r + os.sep):
                rest = abs_f[len(abs_r) + 1:].split(os.sep)
                if len(rest) >= 2:
                    return os.path.join(abs_r, rest[0])
                return None
    parts = abs_f.split(os.sep)
    for i in range(len(parts) - 3, 0, -1):
        if parts[i] == "raw" and parts[i - 1] == "results":
            return os.sep.join(parts[:i + 2])
    return None


def comparison_campaign_of(f, cache):
    """Find a comparison manifest even when a caller supplies its raw dir directly."""
    directory = os.path.dirname(os.path.abspath(f))
    parents = []
    while directory not in cache:
        if os.path.isfile(os.path.join(directory, "compare.json")):
            cache[directory] = directory
            break
        parent = os.path.dirname(directory)
        if parent == directory:
            cache[directory] = None
            break
        parents.append(directory)
        directory = parent
    campaign = cache[directory]
    for parent in parents:
        cache[parent] = campaign
    return campaign


def text_screen_of(f, cache, raw_dirs=None):
    """The text_screen.json of the campaign dir a record file lies in, or None (a flat file, no
    sidecar, one that does not parse or names another schema); read once per dir."""
    d = campaign_dir_of(f, raw_dirs=raw_dirs)
    if d is None:
        return None
    if d not in cache:
        try:
            with open(os.path.join(d, TEXT_SCREEN), encoding="utf-8") as fh:
                s = json.load(fh)
        except (OSError, ValueError):
            s = None
        cache[d] = s if isinstance(s, dict) and s.get("schema") == TEXT_SCREEN_SCHEMA else None
    return cache[d]


def text_check_of(d, screen=None):
    """conditions.textCheck as the summary's text_check (text-check-rule): "PASS",
    "FAIL:<flag>,<flag>" (the flags android/bench/parsers.text_integrity raised), or ""
    when the run's decoded text was not checked. A record without conditions.textCheck (the
    Mac and iPhone runners write none) reads its campaign dir's text_screen.json (`screen`):
    "FAIL:<rule>,<rule>" (the session checker's reply-empty / reply-loop / reply-off-task)
    or "PASS:screen" for a run the screen names by record id under the record's cell, ""
    for one it does not name. A FAIL run stays a row here; render_leaderboard.arm_row keeps
    it out of every metric pool."""
    c = d.get("conditions")
    tc = c.get("textCheck") if isinstance(c, dict) else None
    if isinstance(tc, dict):
        if tc.get("status") == "FAIL":
            return "FAIL:" + ",".join(tc.get("flags") or [])
        return "PASS" if tc.get("status") == "PASS" else ""
    cells = screen.get("cells") if isinstance(screen, dict) else None
    cell = cells.get(cell_key_of(d)) if isinstance(cells, dict) else None
    runs = cell.get("run_rules") if isinstance(cell, dict) else None
    rules = runs.get(str(d["id"])) if isinstance(runs, dict) and d.get("id") else None
    if not isinstance(rules, list):
        return ""
    return "FAIL:" + ",".join(rules) if rules else "PASS:screen"


def cpu_cap_of(d):
    """(cpu_capped, cpu_max_freq) of one record (cpu-cap-rule). cpu_capped: "true" when
    conditions.protocolFlags carries cpu-capped (a policy of the engine's CPUs sat below its
    hardware maximum during the run), "false" when the runner read the caps
    (conditions.cpuMaxFreqMHz) and raised no flag, "" when it did not read them (Android
    records before 2026-10-07, every other writer). cpu_max_freq: "p<N> <min>/<hw>" per
    cpufreq policy in MHz, e.g. "p0 1704/1704 p4 1418/2367 p8 2914/2914". A capped run
    stays a row here; render_leaderboard.arm_row keeps it out of every metric pool when its
    cpu_cap_drop_pct (cpu_cap_drop_of) is above the line."""
    c = d.get("conditions")
    if not isinstance(c, dict):
        return "", ""
    freq = c.get("cpuMaxFreqMHz") if isinstance(c.get("cpuMaxFreqMHz"), dict) else {}
    flags = c.get("protocolFlags") if isinstance(c.get("protocolFlags"), list) else []
    capped = "true" if "cpu-capped" in flags else "false" if freq else ""
    parts = []
    for name in sorted(freq, key=lambda n: (len(n), n)):
        v = freq[name] if isinstance(freq[name], dict) else {}
        label = "p" + name[len("policy"):] if name.startswith("policy") else name
        parts.append(f"{label} {v.get('min')}/{v.get('hw')}")
    return capped, " ".join(parts)


def cpu_set(text):
    """A kernel CPU list ("4-8", "0-3,8", "0 1 2 3") -> {4, 5, 6, 7, 8}, as
    android/bench/run_cell.cpu_set reads it."""
    cpus = set()
    for part in str(text).replace(" ", ",").split(","):
        first, _, last = part.partition("-")
        if first.isdigit() and (not last or last.isdigit()):
            cpus.update(range(int(first), int(last or first) + 1))
    return cpus


def _cpu_cap_drop(d, field="min"):
    """Largest (1 - value / hw) x 100 over the engine CPUs' cpufreq policies for `field`
    ("min" = lowest ceiling during the run, "start" = initial ceiling at launch). Returns
    "" when no policy carries `field`."""
    c = d.get("conditions")
    if not isinstance(c, dict) or not isinstance(c.get("cpuMaxFreqMHz"), dict):
        return ""
    engine = cpu_set(c.get("cpusAllowedList") or "")
    affinity = str(c.get("cpuAffinity") or "")
    if not engine and affinity.startswith("taskset "):
        try:
            mask = int(affinity.split()[1], 16)
            engine = {i for i in range(mask.bit_length()) if mask >> i & 1}
        except (IndexError, ValueError):
            pass
    drops = []   # (fall %, the policy is one of the engine's CPUs)
    for v in c["cpuMaxFreqMHz"].values():
        try:
            low, hw = float(v[field]), float(v["hw"])
        except (KeyError, TypeError, ValueError):
            continue
        if hw > 0:
            cpus = cpu_set(v.get("cpus") or "")
            drops.append(((1 - low / hw) * 100, not engine or not cpus or bool(cpus & engine)))
    if not drops:
        return ""
    drop = max((x for x, mine in drops if mine), default=0.0)
    flags = c.get("protocolFlags") if isinstance(c.get("protocolFlags"), list) else []
    if field == "min" and "cpu-capped" in flags and round(drop, 1) <= 0:
        drop = max(x for x, _ in drops)
    return f"{max(drop, 0.0):.1f}"


def cpu_cap_drop_of(d):
    """How far the clock ceiling of the CPUs the engine ran on fell during the run, as the
    summary's cpu_cap_drop_pct (cpu-cap-rule line, 2026-10-08): the largest
    (1 - min / hw) x 100 over the cpufreq policies of the engine's CPUs in
    conditions.cpuMaxFreqMHz, one decimal ("0.0" = read, none fell); "" when the caps were
    not read. The engine's CPUs are chosen in run_cell.cpu_conditions's order:
    conditions.cpusAllowedList, else the launch mask (conditions.cpuAffinity
    "taskset <hex>"), else every CPU. The runner flags against every Cpus_allowed_list it
    read and the record keeps the last one, so a flagged run whose last list shows no fall
    (an engine that narrowed its own affinity mid-run) reads its fall over every policy.
    render_leaderboard.arm_row pools a flagged run whose drop is at most
    CPU_CAP_MAX_DROP_PCT, counted, and keeps a deeper one out."""
    return _cpu_cap_drop(d, "min")


def cpu_cap_start_drop_of(d):
    """How far the clock ceiling of the engine's CPUs was already capped at launch start:
    the largest (1 - start / hw) x 100 over the engine's cpufreq policies when
    conditions.cpuMaxFreqMHz records `start`, else "" (pre-start records)."""
    return _cpu_cap_drop(d, "start")


def backend_registered_of(d):
    """conditions.backendRegistered as the summary's backend_registered: "true" when the
    Android llama.cpp device lines or Mac LiteRT-LM CoreAI dispatch lines showed the
    cell's backend, "false" when the run carries protocolFlags backend-not-registered,
    "" when the runner did not read them (every other row). A "false" run stays a row here;
    render_leaderboard.arm_row keeps it out of every metric pool."""
    c = d.get("conditions")
    if not isinstance(c, dict) or not isinstance(c.get("backendRegistered"), list):
        return ""
    flags = c.get("protocolFlags") if isinstance(c.get("protocolFlags"), list) else []
    return "false" if "backend-not-registered" in flags else "true"


def platform_of(d):
    """ios / mac / android / windows, from the record itself (never from file paths)."""
    dev = d.get("device", {})
    sysname = (dev.get("systemName") or "").lower()
    if sysname.startswith("ios"):
        return "ios"
    if sysname.startswith("mac"):
        return "mac"
    if sysname.startswith("android"):
        return "android"
    if sysname.startswith("windows"):
        return "windows"
    mi = dev.get("modelIdentifier") or ""
    if mi.startswith(("iPhone", "iPad")):
        return "ios"
    if mi.startswith("Mac"):
        return "mac"
    return d.get("platform") or ""


DEVICE_FIELDS = [
    "source", "campaign", "platform", "timestamp", "runtime", "schema_version",
    "engine_version", "engine_stamped", "engine_artifact", "model_id", "model_file",
    "quantization", "task", "prompt_version", "harness_stamp", "decode_tps",
    "decode_tps_wall", "prefill_tps", "prompt_tokens", "gen_tokens", "ttft_ms",
    "mem_footprint_median_mb", "mem_resident_median_mb", "energy_j_per_tok",
    "thermal_initial", "thermal_final", "battery_state", "cold_run", "first_ever",
    "context_tokens", "device", "os_version", "mem_footprint_peak_mb",
    "mem_resident_peak_mb", "text_check", "cpu_capped", "cpu_max_freq",
    "backend_registered", "cpu_cap_drop_pct", "mem_total_median_mb", "mem_total_peak_mb",
    "mem_external_median_mb", "mem_external_peak_mb", "mem_overlap_at_total_peak_mb",
    "cpu_cap_start_drop_pct", "run_flags", "source_record",
]


def keyed_jsonl(path):
    """Map each original object to its ID, or to its physical line if IDs cannot identify this file."""
    with open(path, encoding="utf-8") as stream:
        text = stream.read()
    if not text.strip():
        return {}
    try:
        record = json.loads(text)  # some historical files contain one pretty-printed object
    except json.JSONDecodeError:
        entries = [(n, json.loads(line)) for n, line in enumerate(text.splitlines(), 1) if line.strip()]
    else:
        first = next(n for n, line in enumerate(text.splitlines(), 1) if line.strip())
        entries = [(first, record)]
    ids = [record.get("id") for _, record in entries]
    if all(ids) and len(set(ids)) == len(ids):
        return {record["id"]: record for _, record in entries}
    return {f"line:{n}": record for n, record in entries}


def iter_device_records(raw_dirs=None, *, with_source_key=False, exclude_comparisons=False):
    """Yield (path, record) across the three raw shapes, campaign shapes first
    so UUID dedup drops the flat re-imports, not the campaign originals.
    Public summaries exclude comparison campaigns before reading their records."""
    seen_ids = set()
    comparisons = {}
    roots = [os.path.join(ROOT, "results", "raw")] if raw_dirs is None else list(raw_dirs)
    campaign_files = []
    for rdir in roots:
        if os.path.isfile(rdir) and rdir.endswith(".json"):
            campaign_files.append(rdir)
        else:
            campaign_files.extend(glob.glob(os.path.join(rdir, "**", "app-path*", "*.json"), recursive=True))
            campaign_files.extend(glob.glob(os.path.join(rdir, "**", "device-jsonl", "*.json"), recursive=True))
    for f in sorted(set(campaign_files)):
        if exclude_comparisons and comparison_campaign_of(f, comparisons) is not None:
            continue
        try:
            d = json.load(open(f))
        except Exception:
            continue
        rid = d.get("id")
        if rid:
            if rid in seen_ids:
                continue
            seen_ids.add(rid)
        yield (f, d, "") if with_source_key else (f, d)
    # flat top-level jsonl (RESULTS.md pipeline) + campaign-dir jsonl (the Mac
    # and Windows matrix/protocol runners append one JSONL per cell inside the campaign dir)
    jsonl_files = []
    for rdir in roots:
        if os.path.isfile(rdir) and rdir.endswith(".jsonl"):
            jsonl_files.append(rdir)
        else:
            jsonl_files.extend(sorted(glob.glob(os.path.join(rdir, "*.jsonl"))))
            jsonl_files.extend(sorted(glob.glob(os.path.join(rdir, "*", "*.jsonl"))))
    if raw_dirs is not None:
        jsonl_files = list(dict.fromkeys(jsonl_files))
    for f in jsonl_files:
        if exclude_comparisons and comparison_campaign_of(f, comparisons) is not None:
            continue
        try:
            records = keyed_jsonl(f)
        except json.JSONDecodeError:
            continue
        for key, d in records.items():
            rid = d.get("id")
            if rid:
                if rid in seen_ids:
                    continue
                seen_ids.add(rid)
            # Some older campaign jsonls record device as a bare label string —
            # normalize to the dict shape, keeping the label as the identifier.
            if isinstance(d.get("device"), str):
                d["device"] = {"modelIdentifier": d["device"]}
            # Early flat Mac records carry the degenerate modelIdentifier
            # "arm64" (all Macs would pool). The flat TOP-LEVEL filename
            # convention (<device>-<rest>, same rule render_results.py uses)
            # carries the real label — restore it from there, never by
            # guessing. Campaign-dir jsonl names start with the runtime, so
            # the restore is scoped to flat files only; a degenerate campaign
            # row keeps "arm64" honestly (fixed at the writer: DeviceSnapshot
            # now records hw.model on macOS).
            dev = d.setdefault("device", {})
            if (dev.get("modelIdentifier") in ("arm64", "", None)
                    and os.path.basename(os.path.dirname(f)) == "raw"):
                label = os.path.basename(f).split("-", 1)[0]
                if label:
                    dev["modelIdentifier"] = label
            yield (f, d, key) if with_source_key else (f, d)


def _source_and_campaign(f, raw_dirs):
    parent = os.path.dirname(f)
    if raw_dirs is None:
        if os.path.basename(parent) == "raw":
            return rel(f), "flat"
        if os.path.basename(os.path.dirname(parent)) == "raw":
            return rel(f), rel(parent)
        return rel(f), rel(os.path.dirname(parent))
    abs_f = os.path.abspath(f)
    abs_root = os.path.abspath(ROOT)
    if abs_f.startswith(abs_root + os.sep):
        src = rel(abs_f)
    else:
        src = abs_f
        for rdir in raw_dirs:
            abs_r = os.path.abspath(rdir)
            if abs_f.startswith(abs_r + os.sep):
                src = os.path.relpath(abs_f, abs_r)
                break
    leaf = os.path.basename(parent)
    camp_dir = os.path.dirname(parent) if (leaf.startswith("app-path") or leaf == "device-jsonl") else parent
    for rdir in raw_dirs:
        abs_r = os.path.abspath(rdir)
        if os.path.abspath(camp_dir) == abs_r:
            return src, os.path.basename(abs_r) or "flat"
        if os.path.abspath(camp_dir).startswith(abs_r + os.sep):
            return src, os.path.relpath(os.path.abspath(camp_dir), abs_r)
    return src, (rel(camp_dir) if os.path.abspath(camp_dir).startswith(abs_root + os.sep)
                 else os.path.basename(camp_dir))


def device_row(f, d, screens, campaign=None, raw_dirs=None):
    """One device-runs.csv row of the record d stored at f, or None for a record without metrics;
    screens caches each campaign dir's text_screen.json (text_screen_of). raw_dirs: build_device's
    --raw-dir dirs (None = this tree's results/raw), which name the source and campaign columns
    (_source_and_campaign). campaign: the column's value when f is not under this tree
    (scripts/session_check.py reads a sitting's records into rows for render_leaderboard.arm_row,
    prefill-drop). A DDP lab unit's record (device.ddp, android/ddp/record.py) gets the device
    "<modelIdentifier> (DDP <catalog id>)", never the attached phone's identifier."""
    m, dev, model = d.get("metrics", {}), d.get("device", {}), d.get("model", {})
    if not m:
        return None
    cpu_capped, cpu_max_freq = cpu_cap_of(d)
    source, found = _source_and_campaign(f, raw_dirs)
    if campaign is None:
        campaign = found
    return {
        "source": source,
        "campaign": campaign,
        "platform": platform_of(d),
        "timestamp": d.get("timestamp"),
        "runtime": d.get("runtime"),
        "schema_version": d.get("schemaVersion"),
        "engine_version": corrected_engine(campaign, platform_of(d), d.get("runtime") or "", d.get("engineVersion"))[0],
        "engine_stamped": d.get("engineVersion"),
        "engine_artifact": d.get("engineArtifact"),
        "model_id": model.get("id"),
        "model_file": os.path.basename(str(model.get("file") or model.get("primaryFile") or "")) or None,
        "quantization": model.get("quantization"),
        "task": d.get("task"),
        # the version of the task's prompt text (2026-10-19, prompts/text/versions.tsv): the 1K
        # task's text changed under its id, and a series across two versions is never compared
        "prompt_version": prompt_version_of(d),
        "harness_stamp": m.get("harnessStamp"),
        "decode_tps": m.get("decodeTokensPerSecond"),
        "decode_tps_wall": m.get("decodeTokensPerSecondWallClock"),
        "prefill_tps": m.get("promptTokensPerSecond"),
        "prompt_tokens": m.get("promptTokenCount"),
        "gen_tokens": m.get("generatedTokenCount"),
        "ttft_ms": m.get("firstTokenLatencyMS"),
        "mem_footprint_median_mb": m.get("memoryMedianMB"),
        "mem_resident_median_mb": m.get("memoryMedianResidentMB"),
        "energy_j_per_tok": m.get("energyJoulesPerToken"),
        "thermal_initial": m.get("initialThermalState"),
        "thermal_final": m.get("finalThermalState"),
        "battery_state": dev.get("batteryState"),
        "cold_run": m.get("coldRun"),
        "first_ever": m.get("firstEver"),
        # KV allocation the run was configured with (2026-09-18): the
        # long-context column measures one cell at several allocations,
        # and a derived row without this axis would pool them.
        "context_tokens": context_tokens_of(d, m),
        "device": (f"{dev.get('modelIdentifier')} (DDP {dev['ddp'].get('deviceId')})"
                   if isinstance(dev.get("ddp"), dict) else
                   DEVICE_ALIASES.get(dev.get("modelIdentifier"), dev.get("modelIdentifier"))),
        "os_version": dev.get("systemVersion"),
        # peak memory (2026-10-06), appended so every earlier column keeps
        # its position: the phys_footprint high-water of the Apple sampler
        # (the field is named "during decode"; its window is the whole
        # generation, load excluded) and the resident high-water each
        # writer records (methodology/memory.md "Peak memory")
        "mem_footprint_peak_mb": m.get("memoryPeakDuringDecodeMB"),
        "mem_resident_peak_mb": m.get("memoryPeakResidentMB"),
        # the decoded-text verdict (2026-10-06), appended last like the peaks:
        # a FAIL run is a row, never a measurement (text-check-rule); a Mac / iPhone
        # run's from its dir's text_screen.json (2026-10-19)
        "text_check": text_check_of(d, text_screen_of(f, screens, raw_dirs=raw_dirs)),
        # the CPU frequency cap during the run (2026-10-07), appended after it:
        # a capped run is a row, never a measurement (cpu-cap-rule)
        "cpu_capped": cpu_capped,
        "cpu_max_freq": cpu_max_freq,
        # a llama.cpp side build's device lines (2026-10-07), appended after them:
        # a run off the cell's device is a row, never a measurement
        "backend_registered": backend_registered_of(d),
        # how far the engine CPUs' clock ceiling fell, appended after it: a
        # capped run within the line pools, counted (cpu-cap-rule)
        "cpu_cap_drop_pct": cpu_cap_drop_of(d),
        # memory in three places (2026-11-14, Mac only), appended last: the Apple sampler's
        # total that counts each page once, the mapped file pages, and both overlaps at the
        # total's peak; empty on rows from an older binary and on every other writer
        # (methodology/memory.md "Three places and a total")
        "mem_total_median_mb": m.get("memoryMedianTotalMB"),
        "mem_total_peak_mb": m.get("memoryPeakTotalMB"),
        "mem_external_median_mb": m.get("memoryMedianExternalMB"),
        "mem_external_peak_mb": m.get("memoryPeakExternalMB"),
        "mem_overlap_at_total_peak_mb": (m.get("memoryAtTotalPeak") or {}).get("overlapMB"),
        # initial CPU frequency cap at launch start (empty on pre-start records)
        "cpu_cap_start_drop_pct": cpu_cap_start_drop_of(d),
        # what the record says went wrong with the run, as flags (2026-12-23): scripts/run_flags.py says which
        # of them leave it out of every number
        "run_flags": ",".join(run_flags.flags_of(d)),
    }


def as_csv_row(row):
    """A device_row as a reader of device-runs.csv gets it back: csv.DictWriter writes str(value) and
    None as ''. render_leaderboard.arm_row compares those strings (first_ever "True", cold_run "True" /
    "False"), so a row that never went through the file comes through here first: a bool True is not
    "True" (2026-11-05: prefill-drop pooled a firstEver run, read 96.7 tok/s where the page read 78.18,
    and passed a 28.7 % fall)."""
    return {k: "" if v is None else str(v) for k, v in row.items()}


def committed_rows(left_out):
    """The committed summary's rows of the records in `left_out`: a clone without them on its disk keeps their rows
    and adds its own, instead of writing a summary of its own rows alone."""
    if not left_out:
        return []
    shown = subprocess.run(["git", "-C", ROOT, "show", "HEAD:results/summary/device-runs.csv"],
                           stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    if shown.returncode:
        sys.exit("build_summary: this clone leaves out results/raw and its committed summary cannot be read, so "
                 f"nothing is written: {GET_ALL_RECORDS}")
    rows = [{field: row.get(field) or "" for field in DEVICE_FIELDS}
            for row in csv.DictReader(io.StringIO(shown.stdout.decode("utf-8"), newline=""))
            if row["source"] in left_out]
    print(f"results/raw is not in this clone: kept {len(rows)} rows of the committed summary")
    return rows


def build_device(raw_dirs=None, out_dir=None):
    """Public device-runs.csv: ordinary device rows under this tree's results/raw
    or the --raw-dir dirs, written into results/summary or --out-dir."""
    target_out = OUT if out_dir is None else out_dir
    os.makedirs(target_out, exist_ok=True)
    rows = committed_rows(left_out_records(ROOT)) if raw_dirs is None else []
    screens = {}    # campaign dir -> its text_screen.json (text_screen_of)
    for f, d, key in iter_device_records(raw_dirs=raw_dirs, with_source_key=True, exclude_comparisons=True):
        row = device_row(f, d, screens, raw_dirs=raw_dirs)
        if row is not None:
            row["source_record"] = key
            rows.append(row)
    rows.sort(key=lambda r: (r["campaign"], r["timestamp"] or ""))
    path = os.path.join(target_out, "device-runs.csv")
    fields = list(rows[0].keys()) if rows else DEVICE_FIELDS
    with atomic_write(path, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=fields)
        w.writeheader(); w.writerows(rows)
    for text in run_flags.unknown((r["source"], run_flags.row_flags(r)) for r in rows):
        print(f"WARN {text}")
    return path, len(rows)


def build_history(out_dir=None):
    """Flatten results/regression-reports/*/verdicts.json into history.csv —
    the per-cell verdict series behind release-over-release tracking. The
    committed verdicts.json files are the canon; this is derived."""
    target_out = OUT if out_dir is None else out_dir
    os.makedirs(target_out, exist_ok=True)
    rows = []
    for f in sorted(glob.glob(os.path.join(ROOT, "results", "regression-reports",
                                           "*", "verdicts.json"))):
        report = os.path.basename(os.path.dirname(f))
        try:
            d = json.load(open(f))
        except Exception:
            continue
        for v in d.get("verdicts", []):
            anchor = v.get("anchor") or {}
            rows.append({
                "report": report, "mode": v.get("mode"), "verdict": v.get("verdict"),
                "cell": v.get("cell"), "metric": v.get("metric"),
                "base_median": v.get("base_median"), "cand_median": v.get("cand_median"),
                "raw_delta_pct": v.get("raw_delta_pct"),
                "normalized_delta_pct": anchor.get("normalized_delta_pct"),
                "anchor_cell": anchor.get("cell"),
                "baseline": d.get("baseline"), "candidate": d.get("candidate"),
            })
    path = os.path.join(target_out, "history.csv")
    fields = ["report", "mode", "verdict", "cell", "metric", "base_median",
              "cand_median", "raw_delta_pct", "normalized_delta_pct",
              "anchor_cell", "baseline", "candidate"]
    with atomic_write(path, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=fields)
        w.writeheader(); w.writerows(rows)
    return path, len(rows)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--raw-dir", action="append", default=None,
                    help="raw results directory (repeatable; default: <repo>/results/raw)")
    ap.add_argument("--out-dir", default=None,
                    help="output summary directory (default: <repo>/results/summary)")
    args = ap.parse_args(argv)
    target_out = OUT if args.out_dir is None else args.out_dir
    os.makedirs(target_out, exist_ok=True)
    qp, qn = build_quality(out_dir=target_out)
    dp, dn = build_device(raw_dirs=args.raw_dir, out_dir=target_out)
    hp, hn = build_history(out_dir=target_out)
    readme = os.path.join(target_out, "README.md")
    with atomic_write(readme, "w") as fh:
        fh.write(
            "# results/summary — derived, machine-readable accumulation\n\n"
            "Generated by `scripts/build_summary.py` from `results/quality/` and the\n"
            "committed `app-path*/` device records. Raw logs stay canonical; this layer is\n"
            "for querying, regression tracking, and leaderboard export — regenerate any\n"
            f"time with `python3 scripts/build_summary.py`.\n\n"
            f"- `quality.csv` — {qn} GSM8K report rows (all historical schema variants normalized)\n"
            f"- `device-runs.csv` — {dn} per-run device records (speed / memory / energy cells)\n"
            f"- `history.csv` — {hn} regression verdicts flattened from "
            "`results/regression-reports/*/verdicts.json`\n\n"
            "Engine version is absent from pre-v1 rows (see the gap audit). Builds from\n"
            "2026-08-13 onward stamp `engineVersion`/`engineArtifact` into every device row\n"
            "(`stamp_engine_pins.sh` -> bundled engine-pins.json -> BenchmarkResult),\n"
            "surfaced here as `engine_version`/`engine_artifact`; new writers must emit\n"
            "`schema/result.v1.json`.\n\n"
            "Peak memory (the two columns after `os_version` in `device-runs.csv`, 2026-10-06):\n"
            "`mem_footprint_peak_mb` = `memoryPeakDuringDecodeMB`, the phys_footprint\n"
            "high-water of the Apple sampler (every 100 ms over the whole generation, load\n"
            "excluded); `mem_resident_peak_mb` = `memoryPeakResidentMB`, the resident\n"
            "high-water as each writer records it (Android `run_cell.py`: the largest VmHWM\n"
            "read of the launch). Android `run_cell.py` reads VmHWM on every launch only\n"
            "from 2026-10-06; its earlier rows carry a peak only from the\n"
            "`BENCH_STRICT_SMOKE=1` sittings. Definitions and windows:\n"
            "`methodology/memory.md` \"Peak memory\".\n\n"
            "`engine_version` is the engine the row ran on; `engine_stamped` (after it, 2026-10-19) the record's own\n"
            "`engineVersion`. They differ only for the Mac LiteRT-LM rows of the 2026-10-12..10-19 dashboard sittings, whose\n"
            "yardstick loaded the v0.16.0 dylib while the pins file stamped v0.18.0 (bench_common.corrected_engine).\n"
            "`model_file` (after `model_id`, 2026-10-19) is the artifact file the run loaded (the record's `model.file`, or\n"
            "`model.primaryFile` on the Apple native path; empty before): one model id can ship several files, and the\n"
            "session checker keys the prompt-token history by it (quant-label-rule: the recipe is visible in every row).\n"
            "`prompt_version` (after `task`, 2026-10-19) is the version of the task's prompt text (the record's\n"
            "`conditions.promptVersion`, `prompts/text/versions.tsv`), empty where the record names none:\n"
            "`long-context-1024-gen256` reads `noref-2026-10-19` from the filler tail on, empty before (the \"passage above\"\n"
            "tail); `long-context-2048-gen256-noref` reads `noref-2026-10-12` from 2026-10-19 on, empty before with the same\n"
            "text. The session checker keys the prompt-token history by it, and a regression series across two versions is\n"
            "marked, never compared (`scripts/regression_watch.py` prompt_changed; `docs/dashboard-cells-v1.md` \"1K task tail\").\n"
            "`text_check` (after the peaks, 2026-10-06) is the record's `conditions.textCheck`:\n"
            "`PASS`, `FAIL:<flags>`, or empty where the run's decoded text was not checked; a\n"
            "`FAIL` run stays a row here and in raw but pools into no number\n"
            "(`render_leaderboard.arm_row`; `methodology/fairness-rules.md` text-check-rule).\n"
            "A Mac or iPhone record carries no `conditions.textCheck`: its `text_check` comes from\n"
            "the campaign dir's `text_screen.json` (2026-10-19), the session checker's screen of each\n"
            "run's reply (`scripts/session_check.py`): `FAIL:<rules>` (`reply-empty`, `reply-loop`,\n"
            "`reply-off-task`) or `PASS:screen` per record id, empty for a run the file does not name.\n"
            "Unlike the Android runner's check, written into the record at capture time from the\n"
            "stored decoded text, the screen runs on the sitting's dir before its commit and is kept\n"
            "beside the records (the same lexical tests, `android/bench/parsers.text_integrity`,\n"
            "and the cell gate's loop test).\n\n"
            "`cpu_capped` / `cpu_max_freq` (after `text_check`, 2026-10-07) are the CPU frequency\n"
            "cap the Android runner read during the run: `cpu_capped` = `true` when a cpufreq\n"
            "policy of the engine's CPUs sat below its hardware maximum (the record's\n"
            "`protocolFlags` carry `cpu-capped`), `false` when the caps were read and none was\n"
            "below, empty where they were not read; `cpu_max_freq` = `p<N> <min>/<hw>` MHz per\n"
            "policy (`conditions.cpuMaxFreqMHz`). A `true` run stays a row here and in raw; it\n"
            "pools into no number when `cpu_cap_drop_pct` is above the line\n"
            "(`render_leaderboard.CPU_CAP_MAX_DROP_PCT`, 15) and pools, counted, when it is at or\n"
            "below it (`render_leaderboard.arm_row`; `methodology/fairness-rules.md` cpu-cap-rule).\n\n"
            "`backend_registered` (after `cpu_max_freq`, 2026-10-07) reads the device lines in\n"
            "`conditions.backendRegistered` for Android llama.cpp side builds and Mac LiteRT-LM NPU.\n"
            "It is `true` when they show the cell's device,\n"
            "`false` when the record carries `backend-not-registered`, empty on every other row. A\n"
            "`false` run stays a row here and in raw but pools into no number\n"
            "(`render_leaderboard.arm_row`; `docs/dashboard-cells-v1.md` \"NPU and Android GPU\n"
            "rows\").\n\n"
            "`cpu_cap_drop_pct` (after `backend_registered`, 2026-10-08) is how far the clock ceiling of the\n"
            "CPUs the engine ran on fell during the run: the largest `(1 - min / hw) x 100` over the\n"
            "cpufreq policies of those CPUs (`conditions.cpusAllowedList`, else the launch mask,\n"
            "else every CPU), one decimal; `0.0` where the caps were read and none of them fell,\n"
            "empty where they were not read. `render_leaderboard.arm_row` keeps a `cpu_capped`\n"
            "`true` run out of every number when it is above `CPU_CAP_MAX_DROP_PCT` (15) and pools\n"
            "it, counted, when it is not (`methodology/fairness-rules.md` cpu-cap-rule).\n\n"
            "`run_flags` (before `source_record`, 2026-12-23) is the run's flags, comma-separated: the record's\n"
            "`conditions.protocolFlags`, and what other fields say about how it ended (`engine-exit-<n>`, `stop-<reason>`,\n"
            "`status-failed`, `endurance-<status>`, a `native-benchmark-<P>x<D>` run's other token counts). The table in\n"
            "`scripts/run_flags.py` says which of them end the run: such a run stays a row here and in raw but pools into no number (`render_leaderboard.arm_row`;\n"
            "`methodology/fairness-rules.md` run-ended-rule). So does a run with a flag the table does not know.\n\n"
            "Memory in three places (written only on the Mac, by `BenchmarkRunner` and the yardstick's LiteRT-LM,\n"
            "MLX and llama.cpp native paths; empty on rows from an older binary and on every other writer): `mem_total_*` =\n"
            "`memory{Median,Peak}TotalMB`, the sampler's total that counts each page once (phys_footprint +\n"
            "mapped file pages in the page table + the pages in RAM of the regions that look wrapped by the GPU,\n"
            "minus their measured overlaps with the first two); `mem_external_*` =\n"
            "`memory{Median,Peak}ExternalMB`, the mapped file pages in the page table;\n"
            "`mem_overlap_at_total_peak_mb` = the overlaps subtracted at the total's peak\n"
            "(`memoryAtTotalPeak.overlapMB`). Definitions: `methodology/memory.md` \"Three places and a total\".\n\n"

            "Release-regression diffing over this layer: `scripts/regression_diff.py`\n"
            "(quality joins on tag; device cells join on device/runtime/model/task/cold-warm\n"
            "with budget-mode-rule/spread-rule/cross-session guardrails). The capture+diff loop is\n"
            "`./reproduce <platform> <table> --regress` (continuous-bench condition 3).\n"
        )
    print(f"wrote {qp} ({qn} rows)")
    print(f"wrote {dp} ({dn} rows)")
    print(f"wrote {hp} ({hn} rows)")
    print(f"wrote {readme}")


if __name__ == "__main__":
    main()

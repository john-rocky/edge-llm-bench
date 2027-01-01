#!/usr/bin/env python3
"""Normalize every structured result in the repo into results/summary/ (continuous-bench
condition 2: machine-readable accumulation, kept separate from the raw logs).

Inputs (read-only):
  results/quality/*.json                 six historical schema variants (see gap audit)
  results/raw/**/app-path*/*.json        device per-run records (BenchmarkResult shape)
  results/raw/**/app-path*/*.json.attempt1, **/device-jsonl-flagged/*.json, */*.jsonl.attempt1
                                         the first launches of a row that its runner made once more the
                                         same night (made_again); nothing else that was set aside
  results/raw/**/device-jsonl/*.json     warm-matrix campaign pulls (same shape)
  results/raw/*.jsonl                    flat records behind RESULTS.md (same shape;
                                         single pretty JSON or one record per line)

Duplicate records (a campaign pull later imported to a flat file) are dropped by
record UUID, campaign shapes winning over flat.

Outputs (overwritten each run — derived data, raw stays canonical):
  results/summary/quality.csv
  results/summary/device-runs.csv
  results/summary/beside-failures.csv (omitted with --raw-dir)
  results/summary/history.csv
  results/summary/own-past.json
  results/summary/README.md

Stdlib only. Idempotent. New writers should emit schema/result.v1.json natively;
this script is the bridge for pre-v1 records.
"""
import argparse, contextlib, csv, functools, glob, hashlib, io, json, os, re, subprocess, sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "android", "bench"))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
from bench_common import (TEXT_PROMPT, text_prompt, of_sessions_that_count, GET_ALL_RECORDS, METAL_FLAG, MIDDLE, size_by_sha256, arm_of_record, plain_arm, KNOWN_WRONG, KNOWN_WRONG_HEAD, logical_model, engine_of, atomic_write, corrected_engine,  # noqa: E402
                          current_label, left_out_records, LOAD_READ)
import cell_gate  # noqa: E402
import changed  # noqa: E402
import cpu_library  # noqa: E402
import beside_failures  # noqa: E402
import device_system  # noqa: E402
import lab_pairs  # noqa: E402
import list_copy  # noqa: E402
import record_conditions  # noqa: E402
import run_flags  # noqa: E402
import same_way  # noqa: E402
import stored_reply  # noqa: E402
from parsers import llama_timings, RE_LLAMA_BRACKET, is_llama_bench_record, llama_bench_counted  # noqa: E402
from prompt_clock import FIRST_TEXT, ONE_ENGINE  # noqa: E402

OUT = os.path.join(ROOT, "results", "summary")


def rel(p, base=None):
    return os.path.relpath(p, ROOT if base is None else base)


QUALITY_EXTRA = ["schema_version", "timestamp", "runtime", "thinking",
                 "engine_version", "engine_artifact",
                 "model_id", "model_quantization"]


@functools.lru_cache(maxsize=1)
def engine_settings():
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "methodology", "engine-settings.tsv")
    with open(path, encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream, delimiter="\t"))


@functools.lru_cache(maxsize=1)
def setting_names():
    return {name for row in engine_settings() for name in row["names"].split()}


def check_engine_settings(record, source):
    conditions = record.get("conditions")
    if not isinstance(conditions, dict) or "engineSettings" not in conditions:
        return
    named = conditions["engineSettings"]
    if not isinstance(named, dict):
        raise ValueError(f"{source}: conditions.engineSettings must be an object")
    unknown = named.keys() - setting_names()
    if unknown:
        raise ValueError(f"{source}: settings missing from methodology/engine-settings.tsv: {', '.join(sorted(unknown))}")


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
        check_engine_settings(d, f)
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
            "runtime": record_arm(d),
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
    return (f"{record_arm(d)} {(d.get('model') or {}).get('id')} {d.get('task')} "
            f"({d.get('engineVersion') or 'unstamped'})" + (" native-prompt=text" if text_prompt(d) else ""))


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
    """The campaign dir of a record that is in no table: a comparison's (its manifest) or one whose list is only for the spread by
    chance (list_copy.SPREAD). Found even when a caller supplies its raw dir directly."""
    directory = os.path.dirname(os.path.abspath(f))
    parents = []
    while directory not in cache:
        if any(os.path.isfile(os.path.join(directory, name)) for name in ("compare.json", list_copy.SPREAD)):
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


def why_rejected(session):
    """Why the runs of a session do not count, from its SESSION.json: None where they do. Never an empty text, which would say that they count."""
    if session.get("admitted", True):
        return None
    return next(words for said in (session.get("reason"), session.get("verdict"), "no reason given") if (words := " ".join(str(said or "").split())))


def session_rejected_of(f, cache):
    """Why the runs of the session that record file f belongs to do not count: the reason in its SESSION.json where that says
    "admitted": false, else None. cache: device_row's `screens`, so each folder is read once."""
    directory = os.path.dirname(os.path.abspath(f))
    key = ("SESSION.json", directory)
    if key not in cache:
        path = os.path.join(directory, "SESSION.json")
        if os.path.isfile(path):
            try:
                with open(path, encoding="utf-8") as fh:
                    cache[key] = why_rejected(json.load(fh))
            except (OSError, ValueError, AttributeError):
                cache[key] = None
        else:
            cache[key] = None if os.path.dirname(directory) in (directory, ROOT) else session_rejected_of(directory, cache)
    return cache[key]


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


def session_flags(f, cache, raw_dirs=None):
    """A withdrawal covers the session. A weekly import can also rule out individual records.
    A comparison may start at the campaign itself, with no results/raw above it."""
    d = campaign_dir_of(f, raw_dirs=raw_dirs)
    parent = os.path.dirname(os.path.abspath(f))
    if os.path.basename(parent).startswith("app-path-") or os.path.basename(parent) == "device-jsonl":
        d = os.path.dirname(parent)
    if d is None:
        return []
    key = d, "session_flags"
    if key not in cache:
        try:
            with open(os.path.join(d, "SESSION.json"), encoding="utf-8") as fh:
                session = json.load(fh)
        except (OSError, ValueError):
            session = None
        if not isinstance(session, dict):
            session = {}
        cache[key] = isinstance(session.get("withdrawn"), dict), run_flags.incomplete_records(session)
    withdrawn, incomplete = cache[key]
    flags = [run_flags.WITHDRAWN] if withdrawn else []
    if incomplete and os.path.relpath(f, d) in incomplete:
        flags.append(run_flags.INCOMPLETE)
    return flags


# the names of the list a set of runs ran, kept beside its records: scripts/bench_matrix_mac.sh writes list.cells by itself
SITTING_LISTS = "SITTING.cells", "list.cells"


def two_forms_of(f, d, cache, raw_dirs=None):
    """The word behind forms= on the line of the set's own list (SITTING_LISTS) that this record ran, "" for every other record: its
    set ran the runtime in two forms to compare them, and none of the two fills a cell (bench_common.in_cells)."""
    camp = campaign_dir_of(f, raw_dirs=raw_dirs)
    if camp is None:
        return ""
    key = camp, SITTING_LISTS
    if key not in cache:
        cache[key] = {}
        lines = []
        for name in SITTING_LISTS:
            try:
                with open(os.path.join(camp, name), encoding="utf-8") as fh:
                    lines += [(name, line.split("#", 1)[0].strip()) for line in fh if " forms=" in line.split("#", 1)[0]]
            except OSError:
                pass
        if lines:
            from render_dashboard import arm_of    # here: render_dashboard's own imports need this module
            from validate_cells import parse_line
            for name, line in lines:
                try:
                    platform, runtime, model, task, opts = parse_line(line)
                except ValueError as e:
                    raise ValueError(f"{os.path.basename(camp)}/{name}: {e}: {line}") from None
                cache[key][platform, arm_of(platform, runtime, opts), model, task, opts.get("native-prompt") == "text"] = opts["forms"]
    if not cache[key]:
        return ""
    return cache[key].get((platform_of(d), record_arm(d), (d.get("model") or {}).get("id"), d.get("task"), text_prompt(d)), "")


def first_token_clock(d, platform):
    """What `firstTokenLatencyMS` of a Windows, Mac or iPhone text record spans: the clock the record names, else the one its program
    had. None on every other record. ExecuTorch's runner opens its window at the call (the tokenizer is in it) and closes it
    where the first token is picked, right before its text; its unit is 1 ms, so it is the same clock."""
    if platform == "windows" and (d.get("runtime") or "").startswith("litert-lm") and not (d.get("task") or "").startswith("native-"):
        if (d.get("metrics") or {}).get("firstTextLatencyMS"):
            return "call to first token"
        return (d.get("conditions") or {}).get("firstTokenClock")
    if platform not in ("mac", "ios") or (d.get("task") or "").startswith("native-benchmark-"):
        return None
    if clock := (d.get("conditions") or {}).get("firstTokenClock"):
        return clock
    harness = str((d.get("provenance") or {}).get("harness") or "")
    if harness.endswith("ortgenai_mac.py"):
        return "prompt pass and first pick"
    if harness.endswith(("executorch_mac.py", "litertlm_npu_mac.py")) or (d.get("metrics") or {}).get("streamedChunkCount"):
        return "call to first text"
    return None


# the launches whose reply fell (cell_gate.fell), per record id the percentage they replied at:
# <campaign dir>/reply_fell.json, written by scripts/session_check.py, read into run_flags (a mark: the run counts)
REPLY_FELL = "reply_fell.json"


def reply_fell_of(f, d, raw_dirs=None):
    """["reply-fell-<percent>"] for a record its campaign dir's reply_fell.json names, else []."""
    camp = campaign_dir_of(f, raw_dirs=raw_dirs)
    try:
        with open(os.path.join(camp or "", REPLY_FELL), encoding="utf-8") as fh:
            percent = json.load(fh)["runs"].get(str(d.get("id")))
    except (OSError, ValueError, KeyError, AttributeError, TypeError):
        return []
    return [] if percent is None else [f"reply-fell-{percent}"]


def text_check_of(d, screen=None):
    """conditions.textCheck as the summary's text_check (text-check-rule): "PASS",
    "FAIL:<flag>,<flag>" (the flags android/bench/parsers.text_integrity raised), or ""
    when the run's decoded text was not checked. A record without conditions.textCheck (the
    Mac and iPhone runners write none) reads its campaign dir's text_screen.json (`screen`):
    "FAIL:<rule>,<rule>" (the session checker's reply-empty / reply-loop / reply-off-task)
    or "PASS:screen" for a run the screen names by record id under the record's cell, ""
    for one it does not name. device_row sets it right by the stored reply (stored_reply.verdict).
    A FAIL run stays a row there; render_leaderboard.arm_row keeps it out of every metric pool."""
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
    cpufreq policy in MHz, e.g. "p0 1800/1800 p4 1440/2400 p8 3000/3000". A capped run
    stays a row here; render_leaderboard.arm_row keeps it out of every metric pool when its
    cpu_cap_drop_pct (cpu_cap_drop_of) is above the line."""
    c = d.get("conditions")
    if not isinstance(c, dict):
        return "", ""
    freq = cpu_max_freq_of(c)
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


def cpu_max_freq_of(conditions):
    """The clock ceilings a record is judged by: those of its pass where the launch made two (conditions.cpuMaxFreqPassMHz,
    same-state-rule), else the launch's (cpuMaxFreqMHz); {} when they were not read."""
    for key in ("cpuMaxFreqPassMHz", "cpuMaxFreqMHz"):
        if isinstance(conditions.get(key), dict):
            return conditions[key]
    return {}


def _cpu_cap_drop(d, field="min"):
    """Largest (1 - value / hw) x 100 over the engine CPUs' cpufreq policies for `field`
    ("min" = lowest ceiling during the run, "start" = initial ceiling at launch: the launch's
    own, also for a later pass of it). Returns "" when no policy carries `field`."""
    c = d.get("conditions")
    ceilings = (c or {}).get("cpuMaxFreqMHz") if field == "start" and isinstance(c, dict) else None
    ceilings = ceilings if isinstance(ceilings, dict) else cpu_max_freq_of(c) if isinstance(c, dict) else {}
    if not ceilings:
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
    for v in ceilings.values():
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


@functools.lru_cache(maxsize=8)     # the iterations of one launch share its log
def _log_cpu_starts(path):
    """{policy: MHz}: the clock ceilings a launch started under, by the first CPUMAX line that the runner's sampler wrote into its log before the
    engine's output; of the two launches of a llama-bench run the lower one, as the runner itself records it."""
    with open(path, encoding="utf-8", errors="replace") as fh:
        launches = re.split(r"^===LAUNCH .*$", fh.read(), flags=re.M)
    starts = {}
    for launch in launches:
        order = []
        for parts in map(str.split, launch.split("===ENGINE_OUTPUT===", 1)[0].splitlines()):
            if parts[:1] == ["CPUPOLICY"] and len(parts) >= 3:
                order.append(parts[1])
            elif parts[:1] == ["CPUMAX"] and order and len(parts) == len(order) + 1:
                for name, khz in zip(order, parts[1:]):
                    if khz.isdigit():
                        starts[name] = min(starts.get(name, float("inf")), int(khz) / 1000)
                break
    return starts


def cpu_cap_start_drop_of(d, f=None):
    """How far the clock ceiling of the engine's CPUs was already capped at launch start:
    the largest (1 - start / hw) x 100 over the engine's cpufreq policies when
    conditions.cpuMaxFreqMHz records `start`. A record from before that field has it in its launch's stored log (f: the record's file), where the
    runner read the same line; "" where neither has it."""
    c = d.get("conditions") if isinstance(d.get("conditions"), dict) else {}
    freq, log = c.get("cpuMaxFreqMHz"), (d.get("provenance") or {}).get("rawLog")
    if f and log and isinstance(freq, dict) and not any("start" in v for v in freq.values() if isinstance(v, dict)):
        path = next((p for p in (os.path.join(os.path.dirname(f), log), os.path.join(ROOT, log)) if os.path.isfile(p)), None)
        starts = _log_cpu_starts(path) if path else {}
        freq = {name: {**v, "start": starts[name]} if name in starts and isinstance(v, dict) else v for name, v in freq.items()}
        d = {**d, "conditions": {**c, "cpuMaxFreqMHz": freq}}
    return _cpu_cap_drop(d, "start")


def picks_its_cores(d):
    """LiteRT-LM binds its own threads to cores on Google's chips, and nowhere else. No other engine here does."""
    return (d.get("runtime") or "").startswith("litert-lm") and str((d.get("device") or {}).get("soc") or "").startswith("Tensor")


THREAD_FLAG = re.compile(r"(?:^|\s)(?:-t|--threads|--num_threads|--num_cpu_threads|--cpu_threads)[ =](-?\d+)")


def cpu_setup_of(d):
    """(cpu_mask, cpu_threads) of a record on a processor: how the bench started the engine on the cores. A computer's has the threads alone: the number of its
    conditions, "default" where they say that the engine took its own; "" when they say nothing. An Android record:
    cpu_mask: the core mask of conditions.cpuAffinity, "f0" or "none"; "" when the record does not say. An engine that never binds
    itself (picks_its_cores) and yet ran on other cores than that gives (cpusAllowedList) was bound by somebody else, and
    the cores follow: "none, ran on 0-3". One that does bind itself chose them: "none, picked 2-5", and then our mask did not count.
    cpu_threads: the number in the command, or in each launch's; else what the engine said it took (cpuThreads); "default" when a
    command names none; "" when the record has neither. Two launches that differ give both: "1 / 4".
    "not recorded" in place of "": the runner that wrote the record names both (conditions.cpuSetupForm), and here it is missing."""
    c, platform = d.get("conditions"), platform_of(d)
    if not isinstance(c, dict) or platform == "ios":
        return "", ""
    if platform != "android":
        said = c.get("threads") or c.get("cpuThreads") or ""
        return "", "" if changed.processor(platform, d.get("runtime") or "") != "CPU" else "default" if said == "engine default" else str(said)
    said = str(c.get("cpuAffinity") or "").split()
    mask = ""
    if said[:1] == ["none"]:
        mask = "none"
    elif said[:1] == ["taskset"] and re.fullmatch(r"(0x)?[0-9a-fA-F]+", said[-1]):
        mask = f"{int(said[-1], 16):x}"
    policies = c.get("cpuMaxFreqMHz") if isinstance(c.get("cpuMaxFreqMHz"), dict) else {}
    every = set().union(*(cpu_set(v.get("cpus") or "") for v in policies.values() if isinstance(v, dict)))
    ran = cpu_set(c.get("cpusAllowedList") or "")
    given = every if mask in ("", "none") else {i for i in range(int(mask, 16).bit_length()) if int(mask, 16) >> i & 1}
    if mask and given and ran and ran != given:
        mask += f", {'picked' if picks_its_cores(d) else 'ran on'} {c['cpusAllowedList']}"
    launches = c.get("launches") if isinstance(c.get("launches"), list) else []
    commands = [str(x["engineCommand"]) for x in (c, *launches) if isinstance(x, dict) and x.get("engineCommand")]
    named = {m[1] if (m := THREAD_FLAG.search(one)) else "default" for text in commands for one in text.split(" ; ")}
    if c.get("cpuThreads") and named <= {"default"}:
        named = {str(c["cpuThreads"])}
    silent = "not recorded" if c.get("cpuSetupForm") else ""
    return mask or silent, " / ".join(sorted(named)) or silent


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


BESIDE_COUNTED = os.path.join(ROOT, "devices", "beside-counted.tsv")
BESIDE_SECONDS = 3      # of the log a launch needs at least, and half of the time of its counted passes
# what beside_cores was read from (the column beside_read)
BESIDE_PASSES, BESIDE_LOOK, BESIDE_LOOKS = "counted passes", "before the start", "before and after"


@functools.cache
def _beside_counted(path):
    """{(campaign, file): [(the time of a launch's first record, of its last one, the share of its counted passes that the log misses, mean
    cores over the rest)]} of devices/beside-counted.tsv, or of the file of that name in a set's own folder. Without the file there is no log."""
    launches = {}
    if not os.path.isfile(path):
        return launches
    with open(path, encoding="utf-8", newline="") as fh:
        for r in csv.DictReader(fh, delimiter="\t"):
            covered, counted = float(r["covered_seconds"]), float(r["counted_seconds"])
            if covered >= max(BESIDE_SECONDS, counted / 2):
                missed = 1 - covered / counted if covered < counted else 0
                launches.setdefault((r["campaign"], r["file"]), []).append((r["first_timestamp"], r["last_timestamp"], missed, float(r["mean_cores"])))
    return launches


def beside_of(f, d):
    """(how many cores other programs kept busy beside the launch of record d stored at f, what says it), (None, "") = not on record. A log of
    the computer with one line a second (devices/beside-counted.tsv; since 2026-12-26 beside-counted.tsv in the set's own folder,
    scripts/beside_log.py) says it for the counted passes themselves; where it has the launch, it is asked. The record's own look (beside_cores_of) can miss both ways: a program that was busy then has ended, or another one came.
    For the seconds that the log misses the larger of the two stands."""
    if platform_of(d) == "mac" and changed.processor("mac", plain_arm(d.get("runtime"))) == "CPU" and (host := beside_host_of(d)) is not None:
        return host, LOAD_READ
    cores, (folder, name) = beside_cores_of(d), os.path.split(str(f))
    key = os.path.basename(folder), name
    for first, last, missed, mean in (*_beside_counted(BESIDE_COUNTED).get(key, ()),
                                      *_beside_counted(os.path.join(ROOT, folder, os.path.basename(BESIDE_COUNTED))).get(key, ())):
        if first <= (d.get("timestamp") or "") <= last:
            return round(mean + missed * max(0, (cores or 0) - mean), 2), BESIDE_PASSES
    return cores, "" if cores is None else BESIDE_LOOKS if platform_of(d) == "windows" else BESIDE_LOOK


def beside_host_of(d):
    """How many cores the whole Mac kept busy beside record d, less the engine's own (conditions.hostLoad): for the pass where the record
    has it, else for the whole launch. None = not on record: a look before the launch alone is not enough. On the CPU it takes the place of the log."""
    c = d.get("conditions") if isinstance(d.get("conditions"), dict) else {}
    host = c.get("hostLoad") if isinstance(c.get("hostLoad"), dict) else {}
    for part in ("pass", "launch"):
        load = host.get(part) or {}
        if not isinstance(load, dict) or load.get("othersCores") is None:
            continue
        cores, ticks = load["othersCores"], load.get("ticks")
        capacity = (d.get("device") or {}).get("processorCount")
        if type(cores) not in (int, float) or not 0 <= cores < float("inf"):
            return None
        if isinstance(capacity, int) and capacity > 0 and cores > capacity:
            return None
        return None if ticks is not None and (not isinstance(ticks, dict) or not any(ticks.values())) else cores
    return None


def beside_gpu_of(d):
    """How long the GPU worked for other programs beside the launch of record d, in % of the time: at least so much (conditions.hostGpu, a
    Mac's). For the pass where the record has it, else for the whole launch. None = not on record. From a line on it takes the
    number out of every order (render_leaderboard.gpu_shared)."""
    c = d.get("conditions") if isinstance(d.get("conditions"), dict) else {}
    host = c.get("hostGpu") if isinstance(c.get("hostGpu"), dict) else {}
    found = [x for part in ("pass", "launch") if isinstance(x := (host.get(part) or {}).get("othersGpuPercent"), (int, float))]
    return found[0] if found else None


BESIDE_SINCE = "2026-12-24"     # from this day on a Mac's runs come together with the lines of its log


def beside_unread(rows):
    """{set of runs: (runs without a line, runs)} of a Mac's sets since BESIDE_SINCE that lack lines in devices/beside-counted.tsv: what ran beside them is
    known from the look before the start alone. An order takes a larger lead there or there is none, so a line that was forgotten must not go unseen."""
    sets = {}
    for r in rows:
        folder = os.path.basename(r["campaign"] or "")
        if r["platform"] == "mac" and folder[:10] >= BESIDE_SINCE:
            sets.setdefault(folder, []).append(r["beside_read"] not in (BESIDE_PASSES, LOAD_READ))
    return {folder: (sum(without), len(without)) for folder, without in sorted(sets.items()) if any(without)}


def beside_cores_of(d, before=""):
    """How many cores other programs kept busy beside a launch, by its own record. A Mac's record names each other program that took
    20 % of a core or more just before the launch (conditions.busyOthers, mac_host_busy.py): their sum, so 0 where it names none. Linux, and the
    weekly run on a Mac: the cores in use just before it (busyCoresBeforeLaunch; run_linux_cpu.py, cloud_week/this_mac.py), which
    counts the programs too that one look does not find. Windows: the larger of two reads of one second, just before the
    engine started and just after it had ended (conditions.hostBefore and hostAfter, cpuBusyPercent, windows/run_job.ps1), times
    the PC's logical processors (the ones conditions.hostCpu lists). What ran during the launch cannot be told from the
    engine's own work. A run of two engine launches (conditions.launches) takes the largest of all its reads. With before=metric, take
    only the reads just before the launches of that metric. None where a read or the number of processors is not on record:
    that is not a quiet PC."""
    c = d.get("conditions") if isinstance(d.get("conditions"), dict) else {}
    if isinstance(c.get("busyCoresBeforeLaunch"), (int, float)):
        return round(c["busyCoresBeforeLaunch"], 3)
    if isinstance(c.get("busyOthers"), list):
        return round(sum(float(m[1]) for x in c["busyOthers"] if (m := re.search(r":([\d.]+)%$", str(x)))) / 100, 3)
    host = (d.get("provenance") or {}).get("hostBefore") if isinstance(d.get("provenance"), dict) else None      # ONNX Runtime on the Mac keeps it there
    others = (host.get("snapshot") if isinstance(host.get("snapshot"), dict) else host).get("others") if isinstance(host, dict) else None
    if isinstance(others, list):
        return beside_cores_of({"conditions": {"busyOthers": others}})
    launches = [x for x in c.get("launches") or [] if isinstance(x, dict) and "hostBefore" in x] if isinstance(c.get("launches"), list) else []
    if before and launches:
        phase = "decode" if before == "decode_tps" else "prefill"
        launches = [x for x in launches if x.get("phase", phase) == phase]
        if not launches:
            return None
    cores = []
    for one in launches or [c]:
        processors = [k for k in (one.get("hostCpu") or {}).get("busyPercent") or {} if k != "_Total"]
        for when in ("hostBefore",) if before else ("hostBefore", "hostAfter"):
            share = (one.get(when) or {}).get("cpuBusyPercent")
            # without processorTimePercent the job is older than 9ffa57be6 and read another counter, far above the programs' own time
            if share is None or not processors or "processorTimePercent" not in (one.get("hostBefore") or {}):
                return None
            cores.append(share / 100 * len(processors))
    return round(max(cores), 3)      # one step of the read is 0.016 on 16 processors: two decimals would lift 0.496 to half a core


def llama_bench_rates_of(f, d):
    """parsers.llama_bench_counted of the record d stored at f (same-pass-rule), with the log
    provenance.rawLog names beside the record; {} for a record of any other tool."""
    if not is_llama_bench_record(d):
        return {}
    try:
        with open(os.path.join(os.path.dirname(f), d["provenance"]["rawLog"]), encoding="utf-8", errors="replace") as fh:
            log = fh.read()
    except (OSError, KeyError, TypeError):
        log = None
    return llama_bench_counted(d, log)


def record_arm(d):
    """A record's arm, the summary's runtime: what the record writes, but "litert-lm-metal" for LiteRT-LM on a Mac where the library is a
    build of the release's source with the Metal backend (bench_common.METAL_FLAG), which the record names in engineArtifact alone."""
    runtime = arm_of_record(d)
    if runtime:
        # Android names the capture arm too. Keep the same engine/backend as older text records.
        runtime = runtime.removesuffix("-prompt-text")
    if (str(runtime or "").startswith("litert-lm") and METAL_FLAG.search(str(d.get("engineArtifact") or ""))
            and (not isinstance(d.get("device"), dict) or platform_of(d) == "mac")):
        base, marker, mode = runtime.partition("-drafter-")
        return f"{base}-metal{marker}{mode}"
    return runtime


def platform_of(d):
    """ios / mac / android / windows / linux, from the record itself (never from file paths)."""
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
    "cpu_cap_start_drop_pct", "run_flags", "bench_pass", "prefill_tps_mean", "decode_tps_mean",
    "model_sha256", "model_disk_mb", "model_bytes", "mem_peak_since_start_mb", "mem_way", "mem_state",
    "first_step_ms", "first_step_warm_ms", "first_step_max_ms", "ttft_left_out", "counted_pass", "launch_pass", "launch_index",
    "pass_state", "ttft_clock", "beside_cores", "beside_read", "beside_host_cores", "beside_gpu_pct", "cpu_mask", "cpu_threads",
    "gpu_mem_counter", "gpu_mem_peak_mb", "gpu_mem_not_resident_mb", "cpu_library", "prompt_tokens_from", "gen_tokens_from",
    "start_to_first_word_ms", "session_rejected", "engine_cache", "engine_cache_from", "decode_tps_before", "prefill_tps_counted", "decode_tps_counted", "run_settings",
    "ttft_how", "ttft_least_ms", "ttft_most_ms", "ttft_engine_ms", "first_step_in_reply_ms", "reply_tps", "reply_least_tps", "reply_most_tps", "ttft_before_ms", "beside", "made_again", "source_record", "security_patch", "os_build",
]

# The runners make all launches of a row once more when the first ones lie too far apart, began warm or failed (scripts/cell_gate.py). Then
# the night has the row twice, and all its launches count: a run is not dropped for being slow. The first ones lie beside the others:
#   Android  <record>.json.attempt1, the night's session_provenance.txt names the row (run_campaign.py, apply_gate), and the row stands there from later on;
#   iPhone   device-jsonl-flagged/<record>.json (bench_matrix_iphone.sh, quarantine_cell);
#   Mac      <row>.jsonl.attempt1 (bench_matrix_mac.sh, post_capture_gate).
# The last two leave no note. There a set of launches comes back where the same row stands beside it from later that night, and the gate, asked again,
# says that it had to be made once more: whoever sets records aside by hand has another reason (another build, another program beside the runs).
SET_ASIDE, SET_ASIDE_MAC, SET_ASIDE_IOS = ".json.attempt1", ".jsonl.attempt1", "device-jsonl-flagged"
REPEATED_ROW = re.compile(r"^gate retry (\S+) (\S+) (\S+)((?: [\w-]+=\S+)*) verdict=", re.M)
MAKES_AGAIN = ("HOT", "SPREAD", "DEAD", "COLLAPSE")
FIRST, AGAIN = "first", "again"


@functools.lru_cache(maxsize=None)
def _repeated_rows(folder):
    """How the record names of the rows begin that an Android's runner made once more in this folder (run_cell.capture_stem, before the time)."""
    try:
        with open(os.path.join(folder, "session_provenance.txt"), encoding="utf-8", errors="replace") as fh:
            notes = REPEATED_ROW.findall(fh.read())
    except OSError:
        return ()
    names = []
    for arm, model, task, options in notes:
        given = dict(option.split("=", 1) for option in options.split())
        name = f"{arm}_{model.replace('/', '_')}_{task}"
        if "context-tokens" in given:
            name += f"__ctx{given['context-tokens']}_file{hashlib.sha256(given['file'].encode()).hexdigest()}"
        names.append(name + (f"__beside{given['beside']}" if "beside" in given else "") + ("__warm" if given.get("regime") == "warm" else ""))
    return tuple(dict.fromkeys(names))


@functools.lru_cache(maxsize=None)
def _records_of(folder, name, ending):
    """The records of that row in the folder whose names end so, the earliest first: SET_ASIDE = those set aside before the runner made the row again, ".json" = those that stand."""
    return tuple(sorted(f for f in os.listdir(folder) if f.endswith(ending) and _is_of(f, name)))


def _is_of(file, name):
    return re.match(re.escape(name) + r"_\d{4}-\d\d-\d\dT", file) is not None


def _gate_says_again(runs, *files):
    """Does the gate say of these launches, today, that the row has to be made once more?"""
    said = io.StringIO()
    with contextlib.redirect_stdout(said):
        cell_gate.main(["--runs", str(runs), *files])
    verdict, *why = said.getvalue().split()
    return verdict in MAKES_AGAIN and not (verdict == "DEAD" and any(word.startswith("drafter-") for word in why))


@functools.lru_cache(maxsize=None)
def _twice_on_iphone(session):
    """{how the record names of a row begin: the last record of its first time} of the rows that an iPhone's runner made once more in this folder."""
    def records(place):
        try:
            names = os.listdir(os.path.join(session, place))
        except OSError:
            return {}
        rows = {}
        for m in filter(None, (re.fullmatch(r"(.+)_\d{4}-\d\d-\d\dT.+\.json", n) for n in sorted(names))):
            rows.setdefault(m[1], []).append(m[0])
        return rows
    standing = records("device-jsonl")
    return {row: files[-1] for row, files in records(SET_ASIDE_IOS).items() if standing.get(row, [""])[-1] > files[-1]
            and _gate_says_again(len(files), *(os.path.join(session, SET_ASIDE_IOS, f) for f in files))}


@functools.lru_cache(maxsize=None)
def _twice_on_mac(standing):
    """Did a Mac's runner make the row of this file once more? A file that FLAGGED.txt names was set aside for another reason: another program beside it."""
    aside = standing.removesuffix(".jsonl") + SET_ASIDE_MAC
    if not (os.path.isfile(standing) and os.path.isfile(aside)):
        return False
    try:
        with open(os.path.join(os.path.dirname(standing), "FLAGGED.txt"), encoding="utf-8", errors="replace") as fh:
            if os.path.basename(aside) in fh.read():
                return False
    except OSError:
        pass
    try:
        records = keyed_jsonl(aside).values()
        builds = {(r.get("engineVersion"), r.get("engineArtifact")) for r in (*records, *keyed_jsonl(standing).values())}
        return len(builds) == 1 and bool(records) and all(platform_of(d) == "mac" for d in records) and _gate_says_again(len(records), "--jsonl", aside)
    except (OSError, ValueError, AttributeError, TypeError, KeyError):       # lines of a console, or a record cut short
        return False


def made_again(path):
    """Of a row that its runner made twice in one night: "first" or "again", which of the two this record is from. None for every other
    record, also for one that somebody set aside by hand."""
    folder, file = os.path.split(path)
    session, place = os.path.split(folder)
    if place in ("device-jsonl", SET_ASIDE_IOS):
        if not file.endswith(".json"):      # the turns of an endurance run lie beside its record
            return None
        row = re.sub(r"_\d{4}-\d\d-\d\dT.+", "", file)
        last = _twice_on_iphone(session).get(row)
        return None if last is None else FIRST if place == SET_ASIDE_IOS else AGAIN if file > last else None
    if file.endswith((".jsonl", SET_ASIDE_MAC)):
        first = file.endswith(SET_ASIDE_MAC)
        return (FIRST if first else AGAIN) if _twice_on_mac(path.removesuffix(".attempt1") if first else path) else None
    name = next((n for n in _repeated_rows(folder) if _is_of(file, n)), None)
    if name is None:
        return None
    if file.endswith(SET_ASIDE):    # the note says that the runner began it: a second time that left no record is none
        return FIRST if _records_of(folder, name, ".json")[-1:] > (file,) else None
    first = _records_of(folder, name, SET_ASIDE)
    return AGAIN if first and file > first[-1] else None    # the names end in the time


HOT_STATES = ("serious", "critical", "severe", "emergency", "shutdown")


def mark_launches_that_began_hot(rows):
    """Of a row that was made twice in one night a launch counts only if it began free: on an Android under a clock limit no more than START_DROP
    percent down, elsewhere, and where that was not read, below the heat states of HOT_STATES. The others get the flag run_flags.BEGAN_HOT, first and
    repeated ones alike; it was known before the launch ran, so nothing is left out for its speed. Where none began free, all stay. rows as for
    mark_first_ever_launches."""
    from render_leaderboard import START_DROP
    sets = {}
    for r in rows:
        if r.get("made_again"):
            row = tuple(str(r.get(k) or "") for k in ("campaign", "device", "runtime", "engine_version", "model_id", "model_file", "task", "context_tokens"))
            # an Android's launch is a process with one start time; an iPhone's and a Mac's runner makes all passes of a set one after the other
            launch = r["made_again"], r["timestamp"] if r["platform"] == "android" else ""
            sets.setdefault((row, text_prompt(r)), {}).setdefault(launch, []).append(r)

    def began_hot(launch):
        first = min(launch, key=lambda r: r["timestamp"] or "")
        drop = first.get("cpu_cap_start_drop_pct") if first["platform"] == "android" else None
        return float(drop) > START_DROP if drop not in (None, "") else first.get("thermal_initial") in HOT_STATES
    for launches in sets.values():
        hot = [launch for launch in launches.values() if began_hot(launch)]
        for r in (r for launch in hot for r in launch) if len(hot) < len(launches) else ():
            if run_flags.BEGAN_HOT not in run_flags.row_flags(r):
                r["run_flags"] = ",".join([*run_flags.row_flags(r), run_flags.BEGAN_HOT])


def keyed_jsonl(path):
    """Map each original object to its ID, or to its physical line if IDs cannot identify this file."""
    with open(path, encoding="utf-8") as stream:
        return keyed_jsonl_text(stream.read())


def keyed_jsonl_text(text):
    """The same keys when the file is read from git in a sparse checkout."""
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


def record_paths(roots, *, campaigns=False, first_launches=True):
    """Candidate files in summary order, before checking retry evidence. A raw root
    holds flat files and campaign directories. A campaign never contains campaigns."""
    phones, flat, computers, first = set(), [], [], []
    for root in map(os.fspath, roots):
        if os.path.isfile(root):
            if root.endswith(".json"):
                phones.add(root)
            elif root.endswith(".jsonl"):
                flat.append(root)
            continue
        def matches(*parts):
            return glob.glob(os.path.join(glob.escape(root), *parts))

        flat.extend(matches("*.jsonl"))
        for prefix in [()] if campaigns else [(), ("*",)]:
            if prefix:
                computers.extend(matches(*prefix, "*.jsonl"))
            phones.update(matches(*prefix, "app-path*", "*.json"))
            phones.update(matches(*prefix, "device-jsonl", "*.json"))
            if first_launches:
                phones.update(matches(*prefix, "app-path*", "*" + SET_ASIDE))
                phones.update(matches(*prefix, SET_ASIDE_IOS, "*.json"))
                first.extend(matches(*prefix, "*" + SET_ASIDE_MAC))
    return dict.fromkeys(sorted(phones) + sorted(flat) + sorted(computers) + sorted(first))


def first_file(path):
    return path.endswith((SET_ASIDE, SET_ASIDE_MAC)) or os.path.basename(os.path.dirname(path)) == SET_ASIDE_IOS


def file_records(path):
    if path.endswith((".jsonl", SET_ASIDE_MAC)):
        return keyed_jsonl(path)
    with open(path, encoding="utf-8") as stream:
        record = json.load(stream)
    if not isinstance(record, dict):
        raise ValueError("not a JSON object")
    return {"": record}


def iter_device_records(raw_dirs=None, *, with_source_key=False, exclude_comparisons=False,
                        campaigns=False, first_launches=True, on_error=None, on_duplicate=None, accept=None):
    """Read each ID once. Campaign records precede flat re-imports. on_duplicate gets the
    records whose ID an earlier file has, on_error the files that cannot be read."""
    seen_ids, comparisons = set(), {}
    roots = [os.path.join(ROOT, "results", "raw")] if raw_dirs is None else raw_dirs
    for f in record_paths(roots, campaigns=campaigns, first_launches=first_launches):
        if accept is not None and not accept(f):
            continue
        if exclude_comparisons and comparison_campaign_of(f, comparisons) is not None:
            continue
        try:
            records = file_records(f)
            if first_file(f) and not made_again(f):
                continue
        except (OSError, ValueError, AttributeError, TypeError) as error:
            if on_error:
                on_error(f, error)
            continue
        for key, d in records.items():
            check_engine_settings(d, f"{f}:{key}" if key else f)
            rid = d.get("id")
            if rid and rid in seen_ids:
                if on_duplicate:
                    on_duplicate(f, d, key)
                continue
            if rid:
                seen_ids.add(rid)
            if isinstance(d.get("device"), str):
                d["device"] = {"modelIdentifier": d["device"]}
            # Only flat Mac filenames identify the device of an early arm64 record.
            if f.endswith(".jsonl") and os.path.basename(os.path.dirname(f)) == "raw":
                dev = d.setdefault("device", {})
                if dev.get("modelIdentifier") in ("arm64", "", None):
                    dev["modelIdentifier"] = os.path.basename(f).split("-", 1)[0]
            yield (f, d, key) if with_source_key else (f, d)


def campaign_records(directory, *, first_launches=False, **options):
    """Read one campaign. Only the final attempt counts toward progress."""
    return iter_device_records([directory], campaigns=True, first_launches=first_launches, with_source_key=True, **options)


def measurement_rows(directory, *, screens=None, campaign=None, raw_dirs=None, first_launches=True,
                     campaigns=True, exclude_comparisons=False, on_duplicate=None):
    """(path, original record, summary row), marked together before any caller selects a cell."""
    screens = {} if screens is None else screens
    rows = []
    for path, record, key in iter_device_records([directory], campaigns=campaigns, first_launches=first_launches,
                                                 with_source_key=True, exclude_comparisons=exclude_comparisons,
                                                 on_duplicate=on_duplicate):
        row = device_row(path, record, screens, campaign=campaign, raw_dirs=raw_dirs)
        if row is not None:
            rows.append((path, record, with_record(row, key)))
    mark_first_ever_launches([row for _, _, row in rows])
    return rows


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
    camp_dir = os.path.dirname(parent) if (leaf.startswith("app-path") or leaf in ("device-jsonl", SET_ASIDE_IOS)) else parent
    for rdir in raw_dirs:
        abs_r = os.path.abspath(rdir)
        if os.path.abspath(camp_dir) == abs_r:
            return src, os.path.basename(abs_r) or "flat"
        if os.path.abspath(camp_dir).startswith(abs_r + os.sep):
            return src, os.path.relpath(os.path.abspath(camp_dir), abs_r)
    return src, (rel(camp_dir) if os.path.abspath(camp_dir).startswith(abs_root + os.sep)
                 else os.path.basename(camp_dir))


@functools.lru_cache(maxsize=8)     # the iterations of one launch share its log
def _log_first_steps(path):
    from parsers import litert_first_steps
    with open(path, encoding="utf-8", errors="replace") as fh:
        return litert_first_steps(fh.read())


def raw_log_of(f, d):
    """The path of the stored console log that the record d at f names (provenance.rawLog), None without one."""
    log = (d.get("provenance") or {}).get("rawLog")
    return log and next((p for p in (os.path.join(os.path.dirname(f), log), os.path.join(ROOT, log)) if os.path.isfile(p)), None)


@functools.lru_cache(maxsize=8)
def _log_rss_after_load(path, device, reply_s):
    from parsers import rss_after_load_mb
    with open(path, encoding="utf-8", errors="replace") as fh:
        return rss_after_load_mb(fh.read(), device, reply_s)


@functools.lru_cache(maxsize=8)
def _log_gpu_programs(path):
    from parsers import gpu_programs
    with open(path, encoding="utf-8", errors="replace") as fh:
        return gpu_programs(fh.read())


def gpu_programs_of(f, d):
    """Read the recorded GPU cache state first. Older launches have only the log."""
    if d.get("runtime") != "litert-lm-gpu" or platform_of(d) != "android":
        return ""
    conditions = d.get("conditions") or {}
    if "gpuPrograms" in conditions:
        return (conditions["gpuPrograms"] or {}).get("state") or ""
    log = raw_log_of(f, d)
    return _log_gpu_programs(log) if log else ""


REPLY_TOKENS = re.compile(r"-gen(\d+)|-benchmark-\d+x(\d+)")


def peak_since_start_of(d):
    """The most memory (MiB) a run's process held since it started, the loading of the model included; None where the record
    does not hold it. The high-water marks that a kernel keeps for a process do: Android's VmHWM, Windows' PeakWorkingSet64,
    ru_maxrss (ExecuTorch, the LiteRT-LM command line and uzu on the Mac; uzu's in decimal MB), ri_lifetime_max_phys_footprint
    (ONNX Runtime on the Mac). So do the speech and vision programs' samples, taken from the start of their process on. The app on the Mac and the iPhone reads phys_footprint after the load only, but for two: LiteRT-LM's forced benchmark opens an engine
    in every pass, inside the reading, unless all passes ran on one engine; and Core AI's forced records hold what the
    preparation needed. MLX, llama.cpp and the app's text tasks: not recorded."""
    m = d.get("metrics", {})
    own, whole, load = (m.get(k) for k in ("memoryPeakDuringDecodeMB", "memoryLifetimePeakMB", "prepareFootprintPeakMB"))
    if whole is not None or own is None:
        return m.get("memoryPeakResidentMB") if whole is None else whole
    if load is not None:
        return max(load, own)
    opens = ((d.get("runtime") or "").startswith("litert-lm") and (d.get("task") or "").startswith("native-benchmark-")
             and ONE_ENGINE not in (m.get("harnessStamp") or d.get("harnessStamp") or ""))
    return own if opens else None


def resident_median_of(f, d):
    """(a run's middle resident memory in MiB, is it one of a loaded model). On Android the record holds the middle of every read of the launch, the model's
    load and the exit included; here it is the middle of the reads between the end of the load and the last token, read from
    the run's stored log, for every engine alike (parsers.rss_after_load_mb; no record is changed), also where the record
    itself has none. A run without such a log, and every other platform, keeps the record's value, which can have the load in it."""
    m = d.get("metrics", {})
    own = m.get("memoryMedianResidentMB")
    path = platform_of(d) == "android" and raw_log_of(f, d)
    if not path:
        return own, False
    # llama-cli writes neither the time of its load nor its number of tokens: the task's budget stands in for the reply's, and
    # without a count of the prompt's the window is the reply's alone
    named = REPLY_TOKENS.search(d.get("task") or "")
    made = (m.get("generatedTokenCount") or (d.get("conditions") or {}).get("outputTokenBudget")
            or (int(named.group(1) or named.group(2)) if named else 128 if d.get("task") == "short-chat" else None))
    decode, prompt = m.get("decodeTokensPerSecond"), m.get("promptTokensPerSecond")
    reply_s = made / decode + (m.get("promptTokenCount") or 0) / (prompt or 1) if made and decode else None
    loaded = _log_rss_after_load(path, (d.get("device") or {}).get("modelIdentifier"), reply_s)
    return (own, False) if loaded is None else (loaded, True)


HELD_TOKENS, LATE_STEPS, STOOD_STILL_MS = 50, 50, 60_000


def first_text_late(d):
    """Why a record's time to first token is none, in words; "" where it may stand. A time of 0 ms is no time: no text was handed
    over in the run (4 records of gemma-3-270m, v0.18.0, iPhone 17 Pro). The first text of a LiteRT-LM text task on the Mac or
    iPhone can also come so late that it says nothing about the first token. So can that of any program on a Mac that is timed from
    the call to the first text: mlx-vlm hands a reply of Gemma 4 over word by word, and a Japanese reply has no spaces.
    Three signs, each far from every other record (2,928 records to 2026-12-23):
    - text held back: tokens picked but not handed over one by one (generatedTokenCount - streamedChunkCount). Qwen3-1.7B in
      v0.16.0 has 401 and 476 of them (16 records), every other record fewer than 20. A round with a helper model hands all its tokens
      over in one text, so there the rounds are counted;
    - a later pass whose first text comes more than 50 mean steps after the prompt: MiniCPM5-1B in v0.16.0, 71 to 74 steps on
      both devices. No other later pass is above 30. A first pass can wait that long for its start-up, so it keeps its time;
    - more than a minute after the prompt: the program stood still (3 records, about 600 s; the next longest wait is 9 s)."""
    m = d.get("metrics", {})
    if m.get("firstTokenLatencyMS") == 0:
        return "no first text was recorded"
    if (platform_of(d) not in ("mac", "ios") or (d.get("task") or "").startswith(("native-", "endurance"))
            or not ((d.get("runtime") or "").startswith("litert-lm")
                    or (d.get("conditions") or {}).get("firstTokenClock") == FIRST_TEXT)):
        return ""
    first, tokens, prompt, decode = (m.get(k) for k in ("firstTokenLatencyMS", "promptTokenCount", "promptTokensPerSecond", "decodeTokensPerSecond"))
    if not (first and tokens and prompt and decode):
        return ""
    made, pieces, late = m.get("generatedTokenCount"), m.get("streamedChunkCount"), first - tokens / prompt * 1e3
    if late > STOOD_STILL_MS:
        return f"first text {late / 1e3:.0f} s after the prompt: the program stood still"
    helper, what = (d.get("conditions") or {}).get("drafter"), "tokens"
    if made and isinstance(helper, dict) and helper.get("guessedTokens"):
        made, what = round(1 + (made - 1) / helper["tokensPerRound"]) if helper.get("tokensPerRound") else None, "rounds"
    if made and pieces and made - pieces >= HELD_TOKENS:
        return f"first text held back: {made - pieces} of {made} {what} came without a text of their own"
    if not m.get("coldRun") and late * decode / 1e3 > LATE_STEPS:
        return f"first text held back: it came {late * decode / 1e3:.0f} average reply steps after the prompt"
    return ""


# What a launch of LiteRT-LM on a phone did with the engine's file cache, by its own log. The first of these that any part of the model
# gives is the launch's: one part made anew because nothing was stored makes the whole launch a cache build.
CACHE_BUILT_NOW, CACHE_READ_IN_PART, CACHE_READ_BACK, CACHE_NOT_SAID = "built", "read back in part", "read back", "not said"
# CPU: XNNPACK writes the weights of the model into one file, or loads that file.
CPU_CACHE_LINES = ((re.compile(r"XNNPack weight cache(?:: written to| build for)"), CACHE_BUILT_NOW),
                   (re.compile(r"XNNPack weight cache:? loaded from"), CACHE_READ_BACK))
# GPU: each compiled part of the model says that it looks for its stored program, then that it was read back or that what was stored did not
# fit (LiteRT dcb657e8, ml_drift_delegate/delegate/delegate_kernel.cc:1016, :902, :911; v0.21.0 prints them from :1239, :1126, :1135). A part
# that says neither found nothing, and this launch made it. Some files have parts that never fit: every launch of those makes them anew
# (116 stored logs to 2026-12-23), so that is no first build.
GPU_CACHE_ASKED = re.compile(r"Initializing \S+-based API from serialized data")
GPU_CACHE_LINES = (("Initialized InferenceContext from serialized data", CACHE_READ_BACK),
                   ("Deserialization failed", CACHE_READ_IN_PART), ("Discarding stale program cache entry", CACHE_READ_IN_PART))


@functools.lru_cache(maxsize=8)     # the iterations of one launch share its log
def _log_engine_cache(path):
    """{"cpu" or "gpu": (what the launch did with the engine's file cache, the number of the first line that says it)}"""
    first, asked = {"cpu": {}, "gpu": {}}, None
    with open(path, encoding="utf-8", errors="replace") as fh:
        for n, line in enumerate(fh, 1):
            if GPU_CACHE_ASKED.search(line):
                if asked:
                    first["gpu"].setdefault(CACHE_BUILT_NOW, asked)
                asked = n
            for words, what in GPU_CACHE_LINES if asked else ():
                if words in line:
                    first["gpu"].setdefault(what, n)
                    asked = None
            for words, what in CPU_CACHE_LINES:
                if words.search(line):
                    first["cpu"].setdefault(what, n)
    if asked:
        first["gpu"].setdefault(CACHE_BUILT_NOW, asked)
    return {place: next(((what, lines[what]) for what in (CACHE_BUILT_NOW, CACHE_READ_IN_PART, CACHE_READ_BACK) if what in lines), (CACHE_NOT_SAID, None))
            for place, lines in first.items()}


def engine_cache_of(f, d):
    """(what an Android launch of LiteRT-LM on the CPU or the GPU did with the engine's file cache, "<its log>:<the line that says it>"); (None, None)
    for every other record: the logs of the other engines and places say nothing about it."""
    place = re.match(r"litert-lm-(cpu|gpu)", d.get("runtime") or "")
    if platform_of(d) != "android" or not place:
        return None, None
    path = raw_log_of(f, d)
    what, line = _log_engine_cache(path)[place[1]] if path else (CACHE_NOT_SAID, None)
    return what, f"{os.path.basename(path)}:{line}" if line else None


def first_ever_of(f, d):
    """Did this run's launch build the engine's file cache? The launch's own log has the last word, both ways: the mark of the record
    (metrics.firstEver, conditions.launchFirstEver) only says that the runner found no note about this file, engine build and context
    length on the phone. Where the log says nothing the mark stands."""
    c = d.get("conditions") or {}
    marked, said = c.get("launchFirstEver") or platform_of(d) == "android" and lab_pairs.built_cache(d), engine_cache_of(f, d)[0]
    if said == CACHE_BUILT_NOW or marked and said in (None, CACHE_NOT_SAID):
        return True
    return False if marked else (d.get("metrics") or {}).get("firstEver")


def request_beyond(d):
    """How many ms longer a request to llama.cpp took than the engine's own times for its prompt and its reply, 0.1 at the least; None where
    no program around the engine timed it (conditions.runSeconds of ./bench compare). The prompt may have taken so much longer than the
    engine says."""
    m = d.get("metrics") or {}
    tokens, rate, made, reply = (m.get(k) for k in ("promptTokenCount", "promptTokensPerSecond", "generatedTokenCount", "decodeTokensPerSecond"))
    seconds = (d.get("conditions") or {}).get("runSeconds")
    if not (d.get("runtime") or "").startswith("llama.cpp") or not all(isinstance(n, (int, float)) and n > 0 for n in (tokens, rate, made, reply, seconds)):
        return None
    return max(round(1000 * (seconds - tokens / rate - (made - 1) / reply), 1), 0.1)      # the first token is in the prompt's time


def _passes_of(f, d):
    """(the first steps of every pass in the stored log of a LiteRT-LM record on Android or Windows, which of them is the record's own)."""
    path = raw_log_of(f, d)
    passes = _log_first_steps(path) if path else []
    # a launch with one record holds the warm-up and the measured iteration, and the record is the last one's
    c = d.get("conditions") or {}
    if c.get("launchPasses"):   # the record is the whole launch and none of its passes: launch_pass_rows gives each its own first step
        return passes, 0
    # one log of the engine's own benchmark can hold a warm-up pass and the pass the record's speeds are from: measuredIteration names the second,
    # iterationIndex is then the number of the process
    return passes, (c.get("nativeBenchmark") or {}).get("measuredIteration") or c.get("iterationIndex") or len(passes)


def step_in_reply_of(f, d):
    """The part of a LiteRT-LM run's first step that is sure to lie inside its reply's clock, in ms, or None (parsers.litert_first_steps)."""
    if not (d.get("runtime") or "").startswith("litert-lm") or platform_of(d) not in ("android", "windows"):
        return None
    passes, at = _passes_of(f, d)
    return passes[at - 1].get("firstStepInReplyMS") if 0 < at <= len(passes) else None


def before_its_clock(f, d):
    """How long an Android run worked on the question before the clock of its own time to the first token started, in ms, or None where the
    record does not say. That time belongs to the first token (measurement.md, TTFT). metrics.questionToFirstTokenMS is the whole time;
    ONNX Runtime's older records have the generator's making beside a clock that starts at the prompt, and LiteRT-LM's log has the opening
    of the conversation."""
    if platform_of(d) != "android":
        return None
    c, runtime = d.get("conditions") or {}, d.get("runtime") or ""
    own, whole = ((d.get("metrics") or {}).get(k) for k in ("firstTokenLatencyMS", "questionToFirstTokenMS"))
    if whole and own and whole >= own:
        return round(whole - own, 3)
    if runtime.startswith("onnxruntime-genai"):
        made = (c.get("engineReport") or {}).get("generator_ms")
        return float(made) if made else None
    if runtime.startswith("litert-lm"):
        passes, at = _passes_of(f, d)
        return passes[at - 1].get("conversationMS") if 0 < at <= len(passes) else None
    return None


def first_step_of(f, d):
    """(this run's, after a warm-up, at most) milliseconds from the end of a LiteRT-LM run's prompt clock to its first
    output token, each None where the run has no such number. The first two are measured, on Android and Windows, and read
    from the run's stored log (no record is changed). After a warm-up = the second iteration of the same process, for the
    record of the first one, and the record's own iteration for any later one. At most, on the Mac, the iPhone, Linux and Windows: the
    program's own clock to the first streamed text, which the engine hands over after the token, or the engine's clock
    of this pass alone, where the opening of the conversation may still be in it (firstStepAtMostMS; the programs take the
    earlier passes of an engine that stayed loaded off before they write it). For llama.cpp: request_beyond."""
    m = d.get("metrics", {})
    if not (d.get("runtime") or "").startswith("litert-lm"):
        return None, None, request_beyond(d)
    if platform_of(d) in ("android", "windows"):
        passes, at = _passes_of(f, d)
        steps = [s.get("firstStepMS") for s in passes]
        if not 0 < at <= len(steps):
            return m.get("firstStepMS"), None, m.get("firstStepAtMostMS")
        return steps[at - 1], steps[max(at, 2) - 1] if len(steps) > 1 else None, None
    if m.get("firstStepAtMostMS"):
        return None, None, m["firstStepAtMostMS"]
    tokens, prompt, text = (m.get(k) for k in ("promptTokenCount", "promptTokensPerSecond", "promptTokensPerSecondWallClock"))
    if tokens and prompt and text and prompt > text and not first_text_late(d):
        return None, None, round((tokens / text - tokens / prompt) * 1e3, 3)
    return None, None, None


LLAMA_PROMPT_TOKENS = os.path.join("models", "llama-prompt-tokens.tsv")
LLAMA_REPLY_TOKENS = os.path.join("models", "llama-reply-tokens.tsv")
FROM_THE_LOG, COUNTED_LATER = "the run's log", "counted later"      # prompt_tokens_from; gen_tokens_from has the first and
REPLY_COUNTED = "counted from the stored reply"


@functools.lru_cache(maxsize=2)
def _llama_prompt_tokens(path):
    """{(sha256 of the file, or its name and size), task, prompt version, thinking, build: prompt tokens} of the table at path."""
    out = {}
    if os.path.isfile(path):
        with open(path, encoding="utf-8", newline="") as fh:
            for r in csv.DictReader(fh, delimiter="\t"):
                for build in r["builds"].split(","):
                    for file in (r["sha256"], (r["model_file"], int(r["bytes"]))):
                        out[file, r["task"], r["prompt_version"], r["thinking"], build] = int(r["prompt_tokens"])
    return out


@functools.lru_cache(maxsize=2)
def _llama_reply_tokens(path):
    """{(sha256 of the model file, or its name and size), sha256 of the reply: tokens} of the table at path."""
    out = {}
    if os.path.isfile(path):
        with open(path, encoding="utf-8", newline="") as fh:
            for r in csv.DictReader(fh, delimiter="\t"):
                for file in (r["sha256"], (r["model_file"], int(r["bytes"]))):
                    out[file, r["reply_sha256"]] = int(r["reply_tokens"])
    return out


# "> " and the prompt as llama-cli repeats it: whole, or the start of a long one
RE_LLAMA_ECHO = re.compile(r"(?ms)^> (?:.*? \.\.\. \(truncated\)|[^\n]*)$")


def whole_reply(log):
    """The reply in the log of a llama-cli run: what stands between the repeated prompt and the line with the two rates. None where
    one of the two is missing, because the reply may be cut there. The turning bar before a reply is taken off, and so is
    the memory table that b8999 prints behind it."""
    out = log.split("===ENGINE_OUTPUT===", 1)[-1]
    echo = RE_LLAMA_ECHO.search(out)
    end = echo and RE_LLAMA_BRACKET.search(out, echo.end())
    if not end:
        return None
    reply = re.sub(r"\A\s*(?:[-|/\\ ]?\x08)+", "", out[echo.end():end.start()])
    return re.split(r"(?:common|llama)_memory_breakdown_print:", reply)[0].strip() or None


def _reply_limits():
    """Token budgets for the text tasks, also usable on raw directories outside this checkout."""
    relative = os.path.join("prompts", "text", "budgets.tsv")
    path = os.path.join(ROOT, relative)
    if not os.path.isfile(path):
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), relative)
    return _load_reply_limits(path)


@functools.lru_cache(maxsize=4)
def _load_reply_limits(path):
    with open(path, encoding="utf-8") as fh:
        return {words[0]: int(words[1]) for words in map(str.split, fh) if len(words) == 2 and words[1].isdigit()}


def reply_token_limit(task):
    """The output budget for a text or fixed-length native task."""
    task = task or ""
    if task.startswith("native-benchmark-"):
        _, _, tokens = task.partition("x")
        if tokens.isdecimal():
            return int(tokens)
    return _reply_limits().get(task)


def clear_over_budget_reply_limits(row):
    """Keep the recorded count and point speed, but discard derived reply limits."""
    limit = reply_token_limit(row.get("task"))
    count = row.get("gen_tokens")
    if limit is not None and count and float(count) > limit:
        return {**row, "reply_least_tps": None, "reply_most_tps": None}
    return row


def reply_counted(d, log):
    """The length of the reply in the run's log from models/llama-reply-tokens.tsv, else None: this very text was read again by the
    tokenizer of this very model file."""
    model, reply = d.get("model") or {}, whole_reply(log)
    file = model.get("sha256") or (os.path.basename(str(model.get("file") or "")), model.get("onDiskSizeBytes"))
    n = reply and _llama_reply_tokens(os.path.join(ROOT, LLAMA_REPLY_TOKENS)).get((file, hashlib.sha256(reply.encode()).hexdigest()))
    return n and min(n, _reply_limits().get(d.get("task"), n))      # llama-cli stops at the limit: a count above it is the count's own error


def counted_later(d):
    """The prompt length of a llama.cpp text run from models/llama-prompt-tokens.tsv, else None: the same build counted the same
    text with the same model file again, after the run. Only an exact match counts: the file's content (on Windows, where the
    record has no sha256, its name and size), the task's text, thinking on or off, the build."""
    model, cond = d.get("model") or {}, d.get("conditions") or {}
    build = re.match(r"b\d+", str(d.get("engineVersion") or ""))
    file = model.get("sha256") or (os.path.basename(str(model.get("file") or "")), model.get("onDiskSizeBytes"))
    return build and _llama_prompt_tokens(os.path.join(ROOT, LLAMA_PROMPT_TOKENS)).get(
        (file, d.get("task"), prompt_version_of(d) or "", "off" if cond.get("thinking") is False else "default", build[0]))


def lengths_of(f, d):
    """(prompt tokens, reply tokens, where the first is from, where the second is from: None = the record) of the record d stored
    at f. A runner writes both where llama-cli's log has them; older records of llama.cpp's text runs on Android and Windows have
    neither. Older GPU and NPU runs print both into their stored logs. CPU runs without a timing log print neither: their
    prompt was counted later (counted_later), and their reply from its text in the log (reply_counted). A run without a prompt
    rate read nothing and gets none."""
    m = d.get("metrics", {})
    prompt, reply = m.get("promptTokenCount"), m.get("generatedTokenCount")
    if (prompt is not None or not m.get("promptTokensPerSecond") or platform_of(d) not in ("android", "windows")
            or not (d.get("runtime") or "").startswith("llama.cpp") or is_llama_bench_record(d)):
        return prompt, reply, None, None
    log = (d.get("provenance") or {}).get("rawLog")
    path = log and next((p for p in (os.path.join(os.path.dirname(f), log), os.path.join(ROOT, log)) if os.path.isfile(p)), None)
    text = ""
    if path:
        with open(path, encoding="utf-8", errors="replace") as fh:
            text = fh.read()
    _, read, wrote = llama_timings(text)
    prompt, prompt_from = (int(read[1]), FROM_THE_LOG) if read else (counted_later(d), COUNTED_LATER)
    reply_from = None
    if reply is None:
        reply, reply_from = (int(wrote[1]), FROM_THE_LOG) if read and wrote else (reply_counted(d, text), REPLY_COUNTED)
    return prompt, reply, prompt and prompt_from, reply and reply_from
def why_no_number(f, d):
    """Why the run of record d, stored at f, is in no number whatever speed it printed: in words, "" for a run that counts. By the
    flags of its summary row, as in render_leaderboard._counts; that a run was a file's first or ran under a lowered clock is
    no flag and has words of its own on the page."""
    row = device_row(f, d, {}, campaign="")
    if row is None:
        return "it holds no speed, or was made with a profiler on"
    if ended := [flag for flag in run_flags.left_out(row) if run_flags.lookup(flag)[1] != run_flags.TEXT]:
        return run_flags.meaning(ended[0])
    if row["backend_registered"] == "false":
        return run_flags.meaning("backend-not-registered")
    check, _, said = (row["text_check"] or "").partition(":")
    if check == "FAIL":
        return "; ".join(["its reply failed the text check", *([run_flags.meaning(said.split(",")[0])] if said else [])])
    return ""


def reply_counts_first_token(d):
    """Does the record's reply speed divide all N tokens by a time that begins at the first of them, which is N - 1 steps? So in the
    Mac and iPhone program for the text tasks of llama.cpp, MLX and Core AI (BenchmarkRunner: tokens / generateTime) and for
    MLX's forced runs, in MLX's Python package (mlx-lm 0.32.2 mlx_lm/generate.py:738-768: n + 1 tokens since the first one, its stop
    token too), in mlx-vlm (0.8.6 mlx_vlm/generate/dispatch.py:1141-1214, the same way), and in ExecuTorch's runner for Gemma 4 (v1.5.1 gemma4_runner.cpp:330-394). For LiteRT-LM's text tasks
    there only where the program timed the reply itself, because the engine had no output cap: every text is a token then, and
    the rate is that of the texts' own times (n texts in n - 1 gaps). llama-cli b8999 does it too (server-context.cpp:441-442;
    b11469 and later count the steps), but its records hold no count of tokens, so they stay as they are.
    Not so where llama.cpp's or MLX's reply ended by its stop token: the step that made that token is in the time and the token is
    not in the count, so N tokens stand over N steps (LlamaCppRuntime.swift:290-320, Evaluate.swift:3106-3146)."""
    m, runtime, task = d.get("metrics", {}), d.get("runtime") or "", d.get("task") or ""
    rate, tokens, wall = (m.get(k) for k in ("decodeTokensPerSecond", "generatedTokenCount", "decodeTokensPerSecondWallClock"))
    if not (rate and tokens and tokens > 1) or task.startswith("endurance"):
        return False
    if runtime.startswith("mlx") and (d.get("provenance") or {}).get("harness") == "next/run.py":
        return False        # the programs of next/programs count the steps themselves
    if platform_of(d) in ("mac", "ios"):
        if runtime.startswith("llama.cpp-drafter-"):  # llama-server already divides N - 1 by the time between tokens
            return False
        if runtime.startswith("litert-lm"):
            return bool(wall) and tokens == m.get("streamedChunkCount") and abs(rate * (tokens - 1) / tokens / wall - 1) < 1e-3
        if m.get("stopReason") == "stop" and runtime.startswith(("mlx-swift", "llama.cpp")):
            return False
        return runtime.startswith(("mlx-swift", "mlx-lm", "mlx-vlm")) or bool(wall) and runtime.startswith(("llama.cpp", "core-ai"))
    return (d.get("conditions") or {}).get("executorchRunner") == "gemma4_e2e_runner"


def holds_a_text_back(version):
    """Does this LiteRT-LM hand over every text one step late, and the last two together where the limit ends the reply? From v0.17.0 on (support/tokenizer/
    buffered_streaming_detokenizer.cc, ProcessStep: "lag by 1 step", and runtime/core/tasks.cc: break, then Flush). v0.16.0 has neither."""
    release = re.match(r"v?0\.(\d+)", version or "")
    return bool(version) and not (release and int(release[1]) < 17)


def reply_by_our_clock(d, version=None):
    """LiteRT-LM's reply speed from the times of its texts, which our Mac and iPhone program takes of every runtime alike: the steps between the first text and the
    last over their time. As (least, value, most); None where nobody took them. version: the engine's, where the record names another one than it ran.
    The program's own number is one step for each text after the first. Where the engine ended the reply at the limit, its last text came at once after the one before
    (holds_a_text_back), so there is a step less. A reply that ended by its stop token has no such pair, nor one that our program ended itself: there the engine's
    clock is that of the texts, and nothing is counted before the first of them.
    A token that gave no text (an opening think tag, 2 tokens in Qwen3; a stop token) changes nothing outside the texts. The engine's own clock says whether it
    was there: it runs over all steps. Where it was not, or that is not sure, the number lies between the texts' rate and the tokens' rate."""
    m = d.get("metrics", {})
    rate, tokens, wall, texts = (m.get(k) for k in ("decodeTokensPerSecond", "generatedTokenCount", "decodeTokensPerSecondWallClock",
                                                    "streamedChunkCount"))
    if (not (d.get("runtime") or "").startswith("litert-lm") or platform_of(d) not in ("mac", "ios") or not (rate and tokens and wall and texts)
            or not 1 < texts <= tokens or (d.get("task") or "").startswith("endurance")):
        return None
    span, stopped = (texts - 1) / wall, m.get("stopReason") == "stop"
    late = not stopped and tokens / rate - span >= 1.5 / wall and holds_a_text_back(version or d.get("engineVersion"))     # by its own clock the engine made more steps than the texts show
    steps = texts - 1 - late
    if not steps:
        return None
    outside = (tokens / rate - span) * steps / span     # steps the engine counted outside the texts' time
    if texts == tokens or outside >= tokens - steps - .5:
        return (steps / span,) * 3
    most = (tokens - (2 if late or stopped else 1)) / span
    return steps / span, min(max(rate, steps / span), most), most


def core_ai_export_of(d):
    """The sha256 of the export that a Core AI run opened (`conditions.openedFiles`), None where the record names none, or several.
    A model id names a recipe, and Apple's exporter does not write the same bytes twice: without this an export that nobody else
    has counts as the public one of its name. An export that is not published has "-" as its repository and file."""
    opened = (d.get("conditions") or {}).get("openedFiles")
    if not (d.get("runtime") or "").startswith("core-ai") or not isinstance(opened, list) or len(opened) != 1 or not isinstance(opened[0], dict):
        return None
    sha = opened[0].get("sha256")
    return sha if isinstance(sha, str) and re.fullmatch("[0-9a-f]{64}", sha) else None


def device_row(f, d, screens, campaign=None, raw_dirs=None):
    """One device-runs.csv row of the record d stored at f, or None for a record without metrics;
    screens caches each campaign dir's text_screen.json (text_screen_of). raw_dirs: build_device's
    --raw-dir dirs (None = this tree's results/raw), which name the source and campaign columns
    (_source_and_campaign). campaign: the column's value when f is not under this tree
    (scripts/session_check.py reads a session's records into rows for render_leaderboard.arm_row,
    prefill-drop). A DDP lab unit's record (device.ddp, android/ddp/record.py) gets the device
    "<modelIdentifier> (DDP <catalog id>)", never the attached phone's identifier."""
    m, dev, model = d.get("metrics", {}), d.get("device", {}), d.get("model", {})
    if not m or (d.get("conditions") or {}).get("profiling"):  # a run with a profiler on is no speed result (./bench profile)
        return None
    session = session_flags(f, screens, raw_dirs)
    if run_flags.INCOMPLETE in session:
        # Keep the row and its explanation, but no measurements for derived columns.
        m = {}
        d = dict(d, metrics=m)
    cpu_capped, cpu_max_freq = cpu_cap_of(d)
    cpu_mask, cpu_threads = cpu_setup_of(d)
    counted, beside = (llama_bench_rates_of(f, d) if m else {}), beside_of(f, d)
    late, (first_step, first_step_warm, first_step_max) = first_text_late(d), first_step_of(f, d)
    text_check = text_check_of(d, text_screen_of(f, screens, raw_dirs=raw_dirs))
    flags, stamp = stored_reply.run_flags_of(f, d) + reply_fell_of(f, d, raw_dirs=raw_dirs), m.get("harnessStamp")
    if text_prompt(d) and TEXT_PROMPT not in (stamp or ""):
        stamp = (stamp or "") + TEXT_PROMPT
    # the runner's own check, where it has one, compares whole lines only and counts no prompt tokens
    text_check = stored_reply.verdict(text_check, flags, lambda: stored_reply.restates_the_request(stored_reply.stored(f, d)[1] or "", d.get("task")))
    flags = session + flags
    source, found = _source_and_campaign(f, raw_dirs)
    prompt_tokens, gen_tokens, prompt_from, reply_from = lengths_of(f, d)
    engine_cache, engine_cache_from = engine_cache_of(f, d)
    if campaign is None:
        campaign = found
    version = corrected_engine(campaign, platform_of(d), d.get("runtime") or "", d.get("engineVersion"))[0]
    gpu_counter = (((d.get("conditions") or {}).get("gpuMemory") or {}).get("counter")
                   if m.get("memoryPeakGpuMB") is not None else None)
    if run_flags.PROMPT_CLOCK_EARLY in flags:
        # the fix of that clock left the stamp as it was, and a series is compared within one stamp only
        stamp = f"{stamp or ''}+{run_flags.PROMPT_CLOCK_EARLY}"
    conditions = d.get("conditions") or {}
    cold = m.get("coldRun")
    if cold in (None, "") and platform_of(d) == "android" and conditions.get("ddp"):
        # A lab launch starts cold. Only its later passes are warm.
        cold = not conditions.get("countedPass") or str(conditions.get("iterationIndex") or 1) == "1"
    split = conditions.get("mlxPrefillSplit")
    if split and (m.get("promptTokenCount") or 0) > 1024:
        # the same for the chunks in which MLX reads a long prompt: at most 1,024 tokens, and 1,023 since 2026-12-23
        stamp = f"{stamp or ''}+mlx-chunk-{max(map(int, split.split('+')))}"
    if conditions.get("openclFaGmem"):
        # and for llama.cpp's attention in the phone's on-chip memory: with it and without it are two programs, and the step between
        # them is no spread of one
        stamp = f"{stamp or ''}+onchip-attention"
    resident, loaded = resident_median_of(f, d)
    return {
        "source": source,
        "campaign": campaign,
        "platform": platform_of(d),
        "timestamp": d.get("timestamp"),
        "runtime": record_arm(d),
        "schema_version": d.get("schemaVersion"),
        "engine_version": version,
        "engine_stamped": d.get("engineVersion"),
        "engine_artifact": d.get("engineArtifact"),
        "model_id": model.get("id"),
        "model_file": os.path.basename(str(model.get("file") or model.get("primaryFile") or "")) or None,
        "quantization": current_label(model.get("quantization")),
        "task": d.get("task"),
        # the version of the task's prompt text (2026-10-19, prompts/text/versions.tsv): the 1K
        # task's text changed under its id, and a series across two versions is never compared
        "prompt_version": prompt_version_of(d),
        "harness_stamp": stamp,
        # a llama-bench record's rates: the repetition that counts, not the mean (same-pass-rule; bench_pass below)
        "decode_tps": counted.get("decode", m.get("decodeTokensPerSecond")),
        "decode_tps_wall": m.get("decodeTokensPerSecondWallClock"),
        # the runners of MLX's Python package write the prompt speed under the package's own word
        "prefill_tps": counted.get("prefill", m.get("promptTokensPerSecond", m.get("prefillTokensPerSecond") if d.get("runtime") == "mlx-lm" else None)),
        "prompt_tokens": prompt_tokens,
        "gen_tokens": gen_tokens,
        "ttft_ms": None if late else m.get("firstTokenLatencyMS"),
        "mem_footprint_median_mb": m.get("memoryMedianMB"),
        "mem_resident_median_mb": resident,
        "energy_j_per_tok": m.get("energyJoulesPerToken"),
        "thermal_initial": m.get("initialThermalState"),
        "thermal_final": m.get("finalThermalState"),
        "battery_state": dev.get("batteryState"),
        "cold_run": cold,
        # of a launch that does its task several times, the one that built the engine's caches is out with all of its
        # passes: it loaded and compiled in another state than the others (conditions.launchFirstEver, cold-warm-split)
        # an Android launch that built the engine's file cache says so for all its passes in conditions.engineCache, and metrics.firstEver
        # may be blank there. Not asked on a Mac: its runner removes LiteRT-LM's caches after every launch, so every launch builds them
        "first_ever": first_ever_of(f, d),
        # KV allocation the run was configured with (2026-09-18): the
        # long-context column measures one cell at several allocations,
        # and a derived row without this axis would pool them.
        "context_tokens": context_tokens_of(d, m),
        "device": (f"{dev.get('modelIdentifier')} (DDP {dev['ddp'].get('deviceId')})"
                   if isinstance(dev.get("ddp"), dict) else
                   DEVICE_ALIASES.get(dev.get("modelIdentifier"), dev.get("modelIdentifier"))),
        "os_version": dev.get("systemVersion"),
        # what an update of the system changes where its version stays, appended last (2026-12-24)
        "security_patch": dev.get("securityPatch"),
        "os_build": device_system.build_of(dev, f),
        # peak memory (2026-10-06), appended so every earlier column keeps
        # its position: the phys_footprint high-water of the Apple sampler
        # (the field is named "during decode"; its window is the whole
        # generation, load excluded) and the resident high-water each
        # writer records (methodology/memory.md "Peak memory")
        "mem_footprint_peak_mb": m.get("memoryPeakDuringDecodeMB"),
        "mem_resident_peak_mb": m.get("memoryPeakResidentMB"),
        # the decoded-text verdict (2026-10-06), appended last like the peaks:
        # a FAIL run is a row, never a measurement (text-check-rule); a Mac / iPhone
        # run's from its dir's text_screen.json (2026-10-19); set right by what the stored reply shows
        # (2026-12-23, stored_reply.verdict)
        "text_check": text_check,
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
        "cpu_cap_start_drop_pct": cpu_cap_start_drop_of(d, f),
        # what the record says went wrong with the run, as flags (2026-12-23), and what its stored reply says
        # (2026-12-23): scripts/run_flags.py says which of them leave it out of every number
        "run_flags": ",".join(flags),
        # a llama-bench record (2026-12-23), appended last: which repetition its two rates are, in words, and
        # the means of its repetitions; empty on every other row
        "bench_pass": counted.get("pass"),
        "prefill_tps_mean": counted.get("prefillMean"),
        "decode_tps_mean": counted.get("decodeMean"),
        # which content of a file that is replaced under the same name (2026-12-23), where the record has it
        "model_sha256": record_conditions.model_sha256(d, f) or core_ai_export_of(d),
        # how large the model file is, in megabytes, where the record says it (2026-12-23): an order asks whether it heats the machine
        "model_disk_mb": model.get("onDiskSizeMB") or (round(model["bytes"] / 1e6, 1) if isinstance(model.get("bytes"), (int, float)) else None),
        "model_bytes": model.get("onDiskSizeBytes") or model.get("sizeBytes") or model.get("bytes") or size_by_sha256(model.get("sha256")),
        "mem_peak_since_start_mb": peak_since_start_of(d),
        # which of its two values is the memory of this run: MIDDLE = the steady one (a Mac's and an iPhone's sampler begins after the load),
        # "" = the peak; and whether a phone's GPU found its compiled programs. Two that differ in one of these are never compared
        "mem_way": MIDDLE if loaded or m.get("memoryMedianMB") else "",
        "mem_state": gpu_programs_of(f, d),
        # LiteRT-LM's first output token after the prompt (2026-12-23), appended last: ttft_ms is the engine's own
        # number there, which adds a mean decode step and measures nothing
        "first_step_ms": first_step,
        "first_step_warm_ms": first_step_warm,
        "first_step_max_ms": first_step_max,
        "ttft_left_out": late or None,
        # a text launch that does its task several times: its last pass and this row's own (2026-12-23, conditions.countedPass
        # and iterationIndex; bench_common.launch_rows says which passes a number reads); both empty on a record that does
        # not name the last pass
        "counted_pass": (d.get("conditions") or {}).get("countedPass"),
        "launch_pass": (d["conditions"].get("iterationIndex") if (d.get("conditions") or {}).get("countedPass") else None),
        # the place of the run's launch in its job or campaign, from 1 (2026-12-23), appended last, where the record has it:
        # two releases that run one after the other are compared in both orders
        "launch_index": (d.get("conditions") or {}).get("launchIndex"),
        # what the engine had done in its process before this pass, as the runner wrote it (2026-12-23); empty
        # where the record does not say
        "pass_state": (d.get("conditions") or {}).get("passState"),
        # What the clock of a text task spans.
        "ttft_clock": first_token_clock(d, platform_of(d)),
        # other programs beside the launch, in cores (2026-12-23; Windows, Mac, Linux): a number of the row, never a reason to leave it out
        "beside_cores": beside[0], "beside_read": beside[1],
        # the same of the whole machine, less the engine, and the GPU's time for others in % (Mac). Both are numbers of the row alone
        "beside_host_cores": beside_host_of(d), "beside_gpu_pct": beside_gpu_of(d),
        # how the bench started the engine on a phone's cores (2026-12-23): an order there asks for the same (_phone_cpu_unlike)
        "cpu_mask": cpu_mask, "cpu_threads": cpu_threads,
        # the GPU memory of an Android GPU launch (2026-12-23), appended last, behind the name of the counter it was read
        # with: the counters do not include the same things
        "gpu_mem_counter": gpu_counter,
        "gpu_mem_peak_mb": m.get("memoryPeakGpuMB") if gpu_counter else None,
        "gpu_mem_not_resident_mb": m.get("memoryGpuNotInResidentMB") if gpu_counter else None,
        # which library did the arithmetic of a LiteRT-LM run on the CPU, by its log or by the source of its version (2026-12-23); empty on
        # every other row. A run that kept no log can get its answer from another run of the same file (cpu_library.fill)
        "cpu_library": cpu_library.of_record(f, d, version),
        # where prompt_tokens and gen_tokens come from when they are not the record's own: lengths_of
        "prompt_tokens_from": prompt_from,
        "gen_tokens_from": reply_from,
        # from the start of the engine's program to the first word of its first pass, by the wall clock
        "start_to_first_word_ms": m.get("startToFirstWordMS"),
        # why the whole session does not count (SESSION.json "admitted": false), empty where it does: a clone without the raw
        # records has no other word on it
        "session_rejected": session_rejected_of(f, screens),
        # what the launch did with the engine's file cache, by the line of its log that the second one names: engine_cache_of
        "engine_cache": engine_cache,
        "engine_cache_from": engine_cache_from,
        # llama-bench: the reply speed of the repetition right before the one that counts (2026-12-23): did the device slow down in between?
        "decode_tps_before": counted.get("decodeBefore"),
        # llama-bench on a computer: the three repetitions whose middle one prefill_tps and decode_tps are (2026-12-24)
        "prefill_tps_counted": " ".join(map(str, counted.get("prefillOf") or [])) or None,
        "decode_tps_counted": " ".join(map(str, counted.get("decodeOf") or [])) or None,
        # what the bench set for the engine: threads, batch, rest ... (2026-12-23); same_way.py reads it
        "run_settings": same_way.settings_of(d, picks_its_cores(d)),
        # how ttft_ms came about, appended last: filled when all rows are there (with_first_tokens)
        "ttft_how": None, "ttft_least_ms": None, "ttft_most_ms": None, "ttft_engine_ms": None,
        # the reply speed as every runtime's steps after the first token give it (prompt_clock.reply_columns); here only
        # whether the record's rate counts the first token too, and the part of LiteRT-LM's first step that its clock holds
        "first_step_in_reply_ms": step_in_reply_of(f, d),
        "reply_tps": counted.get("decode", m.get("decodeTokensPerSecond")) * (1 - 1 / m["generatedTokenCount"]) if reply_counts_first_token(d) else None,
        "reply_least_tps": None, "reply_most_tps": None,
        # from the handing over of the question to the start of the clock that the record's own first token was read by, appended last
        "ttft_before_ms": before_its_clock(f, d),
        "beside": two_forms_of(f, d, screens, raw_dirs=raw_dirs),
        # "first" / "again": the runner made this row twice in one night, and all its launches count (2026-12-24)
        "made_again": made_again(f),
        **(dict(zip(("reply_least_tps", "reply_tps", "reply_most_tps"), ours)) if (ours := reply_by_our_clock(d, version)) else {}),
    }


def with_first_tokens(rows):
    """The rows with LiteRT-LM's time to the first token as it was measured, else called an estimate, with its two ends
    (prompt_clock.first_token_columns), and with the reply speed of the steps after it (reply_columns). It takes all rows of a summary: the longest first step on record in a session that counts bounds an estimate.
    A row kept from a summary that has the columns stays as it is."""
    import prompt_clock
    from render_leaderboard import logical_model, pass_state
    read = [as_csv_row(r) for r in rows]
    steps = functools.lru_cache(maxsize=None)(lambda: prompt_clock.FirstSteps(of_sessions_that_count(read), pass_state, logical_model))
    return [clear_over_budget_reply_limits(
                r if text.get("ttft_how") else {**r, **prompt_clock.first_token_columns(text, steps),
                                              **prompt_clock.reply_columns(text, steps)})
            for r, text in zip(rows, read)]


def launch_pass_rows(row, f, d):
    """[row] of a record that is one pass or one run; of the record d at f that is one launch with its passes inside it
    (conditions.launchPasses: the 1,024 / 256 task on Windows from 2026-12-23) one row for each pass, in the form the text
    launches have, so that bench_common.launch_rows makes the launch's number of them. The record's own metrics hold that number
    already, for a reader of single records. What is wrong with the launch (run_flags) stands on every pass.
    LiteRT-LM's first step is the one that the log has for this pass. llama-bench's repetitions are rows of their own here, so none
    names the others (prefill_tps_counted, decode_tps_counted), and the reply repetition that has no row (decode_tps_before) stands
    on the first."""
    passes = (d.get("conditions") or {}).get("launchPasses") or []
    steps = _passes_of(f, d)[0] if passes and (d.get("runtime") or "").startswith("litert-lm") else []

    def step(n):
        return steps[n - 1] if n <= len(steps) else {}
    return [row] if not passes else [
        {**row, "prefill_tps": p.get("promptTokensPerSecond"), "decode_tps": p.get("decodeTokensPerSecond"),
         "ttft_ms": p.get("firstTokenLatencyMS"), "cold_run": p["pass"] == 1,
         "counted_pass": passes[-1]["pass"], "launch_pass": p["pass"], "first_step_ms": step(p["pass"]).get("firstStepMS"),
         "first_step_max_ms": p.get("firstStepAtMostMS", row.get("first_step_max_ms")),
         "first_step_warm_ms": step(max(p["pass"], 2)).get("firstStepMS"), "first_step_in_reply_ms": step(p["pass"]).get("firstStepInReplyMS"),
         "prefill_tps_counted": None, "decode_tps_counted": None,
         "decode_tps_before": row.get("decode_tps_before") if p is passes[0] else None} for p in passes]


def as_csv_row(row):
    """A device_row as a reader of device-runs.csv gets it back: csv.DictWriter writes str(value) and
    None as ''. render_leaderboard.arm_row compares first_ever and cold_run as strings.
    Convert in-memory rows too so a Boolean cache flag cannot slip into a speed median."""
    return {k: "" if v is None else str(v) for k, v in row.items()}


def mark_first_ever_launches(rows):
    """Set first_ever on every pass of an Android text launch whose first pass built the engine's caches (2026-12-23).

    The launch loaded and compiled in another state than the others, so none of its passes is a run of the cell. The records of our own
    phones mark the first pass alone (metrics.firstEver). Each pass is a file of its own there, and the passes of one launch share the
    cell and the time. A record that names its counted pass says it itself, on every pass (launchFirstEver, device_row), and the
    engines' own benchmark entry (native-benchmark-*) keeps its marks. rows: device_row dicts or the committed summary's rows, whose
    values are text; changed in place."""
    def launch(r):
        return tuple(r.get(k) or "" for k in ("campaign", "device", "runtime", "engine_version", "model_id", "model_file", "task", "context_tokens", "timestamp"))
    text = [r for r in rows if r["platform"] == "android" and r["timestamp"] and not r.get("counted_pass")
            and not (r["task"] or "").startswith("native-benchmark-")]
    built = {launch(r) for r in text if str(r["first_ever"]) == "True"}
    for r in text:
        if launch(r) in built:
            r["first_ever"] = "True" if isinstance(r["first_ever"], str) else True      # arm_row compares the text of a row that was in a file
    mark_launches_that_began_hot(rows)      # the other mark that a launch can only get beside the others of its row


def mark_the_models_word(rows):
    """Where every engine that ran a model on one prompt, two at least, answered with the same word over and over, the model does it and
    no engine is at fault: those runs count (run_flags.BY_THE_MODEL). One reply with more words, with whatever file of the model, on
    whatever device, and it is the engine's doing again: its beginning is enough, and so is one in another language than the question.
    rows: device_row dicts, changed in place."""
    stuck, fine = {}, set()
    for r in rows:
        flags, asked = (r["run_flags"] or "").split(","), (logical_model(r["model_id"] or ""), r["task"], r["prompt_version"])
        if run_flags.BY_THE_MODEL in flags:       # a row of the committed summary, decided anew with the others
            flags = [run_flags.ONE_WORD if f == run_flags.BY_THE_MODEL else f for f in flags]
            r["run_flags"], r["text_check"] = ",".join(flags), "FAIL:" + run_flags.ONE_WORD
        if r.get("session_rejected") or run_flags.WITHDRAWN in flags or run_flags.INCOMPLETE in flags:
            continue
        if run_flags.ONE_WORD in flags:
            stuck.setdefault(asked, []).append(r)
        elif ((r["text_check"] or "").startswith(("PASS", "MARKED:" + run_flags.BEGINNING))
              or set(run_flags.LANGUAGE) & set(flags)
              or (not r["text_check"] and (r["task"] or "").startswith(stored_reply.TASKS) and stored_reply.NOT_WHOLE not in flags)):
            fine.add(asked)
    for asked, runs in stuck.items():
        if asked not in fine and len({engine_of(plain_arm(r["runtime"])) for r in runs}) > 1:
            for r in runs:
                r["run_flags"] = ",".join(run_flags.BY_THE_MODEL if f == run_flags.ONE_WORD else f for f in r["run_flags"].split(","))
                left = [f for f in r["text_check"].partition(":")[2].split(",") if f != run_flags.ONE_WORD]
                r["text_check"] = "FAIL:" + ",".join(left) if left else "PASS"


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


def with_record(row, key):
    """A row with the name of its record in its file (source_record) and its last columns at the end, as in DEVICE_FIELDS."""
    last = {name: row.pop(name) for name in ("security_patch", "os_build") if name in row}
    return {**row, "source_record": key, **last}


def is_engine_trial(record):
    """A row with an explicit trial setting stays out of results/summary and of the tables of ./bench page."""
    return bool((record.get("conditions") or {}).get("settings"))


def build_device(raw_dirs=None, out_dir=None, every=False):
    """Public device-runs.csv: ordinary device rows under this tree's results/raw
    or the --raw-dir dirs, written into results/summary or --out-dir. `every`: with the
    campaigns that are in no table (comparison_campaign_of), for a reader of its own."""
    target_out = OUT if out_dir is None else out_dir
    os.makedirs(target_out, exist_ok=True)
    rows = committed_rows(left_out_records(ROOT)) if raw_dirs is None else []
    screens = {}    # campaign dir -> its text_screen.json (text_screen_of)
    for f, d, key in iter_device_records(raw_dirs=raw_dirs, with_source_key=True, exclude_comparisons=not every):
        if is_engine_trial(d):
            continue
        row = device_row(f, d, screens, raw_dirs=raw_dirs)
        if row is not None:
            rows += launch_pass_rows(with_record(row, key), f, d)
    mark_first_ever_launches(rows)
    cpu_library.fill(rows)
    mark_the_models_word(rows)
    rows.sort(key=lambda r: (r["campaign"], r["timestamp"] or ""))
    rows = with_first_tokens(rows)
    path = os.path.join(target_out, "device-runs.csv")
    fields = list(rows[0].keys()) if rows else DEVICE_FIELDS
    with atomic_write(path, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=fields)
        w.writeheader(); w.writerows(rows)
    for text in run_flags.unknown((r["source"], run_flags.row_flags(r)) for r in rows):
        print(f"WARN {text}")
    return path, len(rows)


def build_beside_failures(device_runs, out_dir):
    """beside-failures.csv from the rows of the device-runs.csv just written and the campaigns' FAILURES.txt."""
    with open(device_runs, newline="") as fh:
        rows = list(csv.DictReader(fh))
    left_out, committed = left_out_records(ROOT), ""
    if left_out:
        shown = subprocess.run(["git", "-C", ROOT, "show", f"HEAD:results/summary/{beside_failures.NAME}"], stdout=subprocess.PIPE,
                               stderr=subprocess.DEVNULL)
        committed = shown.stdout.decode("utf-8")        # empty in a checkout from before this file
    found = beside_failures.build(ROOT, rows, committed, left_out)
    path = os.path.join(out_dir, beside_failures.NAME)
    with atomic_write(path, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=beside_failures.FIELDS)
        w.writeheader(); w.writerows(found)
    return path, len(found)


# The word of history.csv in place of those in the reports. The rule that gave them no longer exists, and today's (./bench digest) compares a
# version only with runs made before it, of which results/raw holds none for these pairs.
NOT_DECIDED = "not decided by today's rule"


def build_history(out_dir=None):
    """Flatten results/regression-reports/*/verdicts.json into history.csv: both numbers of each pair of versions and the difference between
    them. The committed verdicts.json files are the canon; this is derived. Their verdicts are not repeated here (NOT_DECIDED)."""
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
                "report": report, "mode": v.get("mode"), "verdict": NOT_DECIDED,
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
    # other folders' records have no campaigns here to read
    bp, bn = build_beside_failures(dp, target_out) if args.raw_dir is None else (None, 0)
    with open(dp, encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))
    _, pn = same_way.write_own_past(rows, target_out)
    hp, hn = build_history(out_dir=target_out)
    own = args.raw_dir is None and args.out_dir is None    # this repository's summary, not one of somebody's runs
    table = ""
    for folder, (without, runs) in beside_unread(rows).items() if own else ():
        print(f"WARNING {folder}: {without} of {runs} runs have no line in devices/beside-counted.tsv, so what ran beside them is known from the look "
              "before the start alone, and an order can be missing for that", file=sys.stderr)
    if own:
        import coverage_table    # here, not at the top: the names it shows come from the pages' code, which imports this file
        with open(dp, newline="") as rows:
            table = coverage_table.section(csv.DictReader(rows)) + "\n## What the files hold\n\n"
        former = os.path.join(target_out, "coverage.md")    # the table was a file of its own on 2026-12-23
        if os.path.exists(former):
            os.remove(former)
    readme = os.path.join(target_out, "README.md")
    with atomic_write(readme, "w", encoding="utf-8") as fh:
        fh.write(
            "# results/summary — derived, machine-readable accumulation\n\n"
            "Generated by `scripts/build_summary.py` from `results/quality/` and the\n"
            "committed `app-path*/` device records. Raw logs stay canonical; this layer is\n"
            "for querying, regression tracking, and leaderboard export — regenerate any\n"
            f"time with `python3 scripts/build_summary.py`.\n\n"
            f"- `quality.csv` — {qn} GSM8K report rows (all historical schema variants normalized)\n"
            f"- `device-runs.csv` — {dn} per-run device records (speed / memory / energy cells)\n"
            f"- `own-past.json` — for {pn} cells, which of a runtime's own runs may be compared with each other, and why the others may not\n"
            f"- `{beside_failures.NAME}` (omitted with `--raw-dir`) — {bn} rows of a newer release that failed beside a pinned run that counts\n"
            f"  (`scripts/beside_failures.py`; what a phone's campaign says of it, in fixed words)\n"
            f"- `history.csv` — {hn} pairs of numbers of an older and a newer version, flattened from\n"
            "  `results/regression-reports/*/verdicts.json`. No verdict: the rule that gave them is gone, and today's\n"
            "  compares a version only with runs made before it, of which `results/raw` holds none for these pairs\n\n"
            + table +
            "Engine version is absent from pre-v1 rows (see the gap audit). Builds from\n"
            "2026-08-13 onward stamp `engineVersion`/`engineArtifact` into every device row\n"
            "(`stamp_engine_pins.sh` -> bundled engine-pins.json -> BenchmarkResult),\n"
            "surfaced here as `engine_version`/`engine_artifact`; new writers must emit\n"
            "`schema/result.v1.json`.\n\n"
            "`security_patch` (Android) and `os_build` (the last two columns, 2026-12-24) say with `os_version` which system the\n"
            "device ran, empty where nobody wrote it down (`scripts/device_system.py`). Two rows from before and after an update of a\n"
            "device's system say nothing about a runtime: `same_way.same_system` answers it with `yes`, `no` or `not recorded`.\n\n"
            "Peak memory (the two columns after `os_version` in `device-runs.csv`, 2026-10-06):\n"
            "`mem_footprint_peak_mb` = `memoryPeakDuringDecodeMB`, the phys_footprint\n"
            "high-water of the Apple sampler (every 100 ms over the whole generation, load\n"
            "excluded); `mem_resident_peak_mb` = `memoryPeakResidentMB`, the resident\n"
            "high-water as each writer records it (Android `run_cell.py`: the largest VmHWM\n"
            "read of the launch). Android `run_cell.py` reads VmHWM on every launch only\n"
            "from 2026-10-06; its earlier rows carry a peak only from the\n"
            "`BENCH_STRICT_SMOKE=1` sessions. `mem_resident_median_mb` of an Android row is the\n"
            "middle of the reads between the end of the model's load and the last token, taken\n"
            "from the run's stored log (2026-12-23; the record's `memoryMedianResidentMB` has the\n"
            "load and the exit inside, and stays). Definitions and windows:\n"
            "`methodology/memory.md` \"Peak memory\".\n\n"
            "`engine_version` is the engine the row ran on; `engine_stamped` (after it, 2026-10-19) the record's own\n"
            "`engineVersion`. They differ only for the Mac LiteRT-LM rows of the 2026-10-12..10-19 dashboard sessions, whose\n"
            "yardstick loaded the v0.16.0 dylib while the pins file stamped v0.18.0 (bench_common.corrected_engine).\n"
            "`model_file` (after `model_id`, 2026-10-19) is the artifact file the run loaded (the record's `model.file`, or\n"
            "`model.primaryFile` on the Apple native path; empty before): one model id can ship several files, and the\n"
            "session checker keys the prompt-token history by it (quant-label-rule: the recipe is visible in every row).\n"
            "`quantization` is the record's label in the words used now (`bench_common.current_label`); a record keeps its own.\n"
            "`prompt_version` (after `task`, 2026-10-19) is the version of the task's prompt text (the record's\n"
            "`conditions.promptVersion`, `prompts/text/versions.tsv`), empty where the record names none:\n"
            "`long-context-1024-gen256` reads `noref-2026-10-19` from the filler tail on, empty before (the \"passage above\"\n"
            "tail); `long-context-2048-gen256-noref` reads `noref-2026-10-12` from 2026-10-19 on, empty before with the same\n"
            "text. The session checker keys the prompt-token history by it, and a regression series across two versions is\n"
            "marked, never compared (`scripts/regression_watch.py` prompt_changed; `docs/dashboard-cells-v1.md` \"1K task tail\").\n"
            "`text_check` (after the peaks, 2026-10-06) is the record's `conditions.textCheck`:\n"
            "`PASS`, `MARKED:<flags>`, `FAIL:<flags>`, or empty where the run's decoded text was not checked; a\n"
            "`FAIL` run stays a row here and in raw but pools into no number\n"
            "(`render_leaderboard.arm_row`; `methodology/fairness-rules.md` text-check-rule).\n"
            "A Mac or iPhone record carries no `conditions.textCheck`: its `text_check` comes from\n"
            "the campaign dir's `text_screen.json` (2026-10-19), the session checker's screen of each\n"
            "run's reply (`scripts/session_check.py`): `FAIL:<rules>` (`reply-empty`, `reply-loop`,\n"
            "`reply-off-task`) or `PASS:screen` per record id, empty for a run the file does not name.\n"
            "Unlike the Android runner's check, written into the record at capture time from the\n"
            "stored decoded text, the screen runs on the session's dir before its commit and is kept\n"
            "beside the records (the same lexical tests, `android/bench/parsers.text_integrity`,\n"
            "and the loop test). Since 2026-12-23 the stored reply sets either verdict right (`scripts/stored_reply.py`):\n"
            "`FAIL:reply-without-its-prompt`, `FAIL:reply-broken` and `FAIL:reply-one-word` give no number; `MARKED:reply-repeats-itself` and\n"
            "`MARKED:reply-off-task` give one that stands with the reason beside it and is in no order. The screen cannot call a\n"
            "reply off the question by its beginning, and where the record keeps no more nobody can: `FAIL:reply-not-checked`,\n"
            "no number.\n"
            "Where that beginning restates the request, the number stands: `MARKED:reply-read-by-its-beginning`.\n\n"
            "`cpu_capped` / `cpu_max_freq` (after `text_check`, 2026-10-07) are the CPU frequency\n"
            "cap the Android runner read during the run: `cpu_capped` = `true` when a cpufreq\n"
            "policy of the engine's CPUs sat below its hardware maximum (the record's\n"
            "`protocolFlags` carry `cpu-capped`), `false` when the caps were read and none was\n"
            "below, empty where they were not read; `cpu_max_freq` = `p<N> <min>/<hw>` MHz per\n"
            "policy (`conditions.cpuMaxFreqMHz`). A `true` run stays a row here and in raw; it\n"
            "pools into no number when `cpu_cap_drop_pct` is above the line\n"
            "(`render_leaderboard.CPU_CAP_MAX_DROP_PCT`, 15) and pools, counted, when it is at or\n"
            "below it (`render_leaderboard.arm_row`; `methodology/fairness-rules.md` cpu-cap-rule). On a\n"
            "long-input task (a fixed input of 1,024 tokens or more; a `native-benchmark-*` run only from the\n"
            "engine release on that §13 names) and on the Android NPU and GPU arms it pools, counted, at any fall.\n\n"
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
            "it, counted, when it is not (`methodology/fairness-rules.md` cpu-cap-rule); the long-input and\n"
            "accelerator-arm runs above pool whatever this column says.\n\n"
            "`run_flags` (after `cpu_cap_start_drop_pct`, 2026-12-23) is the run's flags, comma-separated: the record's\n"
            "`conditions.protocolFlags`, and what other fields say about how it ended (`engine-exit-<n>`, `stop-<reason>`,\n"
            "`status-failed`, `endurance-<status>`, a `native-benchmark-<P>x<D>` run's other token counts). The table in\n"
            "`scripts/run_flags.py` says which of them end the run: such a run stays a row here and in raw but pools into no number (`render_leaderboard.arm_row`;\n"
            "`methodology/fairness-rules.md` run-ended-rule). So does a run with a flag the table does not know. A run with\n"
            "`prompt-clock-early` counts, but its `prefill_tps` does not: llama.cpp in the Mac and iPhone app before\n"
            "2026-12-05 22:27 UTC, every task but `native-benchmark-*`. Its `harness_stamp` ends with the same words, so no\n"
            "series is compared across the fix of that clock.\n\n"
            "The `harness_stamp` of an MLX `native-benchmark-<P>x<D>` run of more than 1,024 tokens ends with the largest chunk in\n"
            "which its prompt was read (`+mlx-chunk-1024`, from the record's `conditions.mlxPrefillSplit`). The chunks changed on\n"
            "2026-12-23 and the program's own stamp did not. No median holds two of them and no series is compared across them.\n\n"
            "The `harness_stamp` of a llama.cpp run whose attention was in the phone's on-chip memory (`conditions.openclFaGmem`) ends\n"
            "with `+onchip-attention`, so it is never pooled with a run without it, and no spread is counted between the two.\n\n"
            "The flags named `reply-*` are read off the stored reply of a text task when this file is built (2026-12-23,\n"
            "`scripts/stored_reply.py`). `reply-without-its-prompt`, `reply-broken` and `reply-one-word` (the same word over and over):\n"
            "the run pools into no number. `reply-one-word-by-the-model`: every engine that ran the model does it, so the run counts.\n"
            "`reply-repeats-itself`, `reply-off-task` and `reply-not-an-answer` (a person read it): the run counts, every table says\n"
            "so beside its number, and no order is\n"
            "read from it. `reply-stopped-58-of-256`: the reply ended before its token budget; the same holds for its decode\n"
            "speed, and for that of `reply-over-492-of-128`, a reply past its token budget. `reply-in-chinese` and `reply-in-portuguese`: a coherent reply to an English question, said beside the number, which\n"
            "keeps its order. `reply-not-kept-whole`: the record keeps only the beginning of the reply (the first 200 characters, most\n"
            "often), so nobody can check it. Of these an answer about an image and a\n"
            "transcript of speech can only get `reply-broken`. A single letter or number can be a complete reply.\n\n"
            "One flag comes from a list of runs whose text was read, not from a check: `reply-does-not-fit-its-input`, for whole\n"
            "words that do not fit the recording or the image. `results/failures-found-by-reading.tsv` says what is wrong with each\n"
            "of these runs and where its record shows it. They pool into no number.\n\n"
            "`bench_pass` / `prefill_tps_mean` / `decode_tps_mean` (after `run_flags`, 2026-12-23) are filled on\n"
            "llama-bench rows only (Android and Windows `llama.cpp*`, `native-benchmark-<P>x<D>`): which repetition\n"
            "`prefill_tps` and `decode_tps` are (`prefill 1 of 5; decode 2 of 5` on a phone, `prefill middle of 1 to 3 of 5; decode middle of\n"
            "2 to 4 of 5` on a computer, `only 1 of 2` there where a launch made too few), and the means of the repetitions,\n"
            "which the two columns held until then. The repetitions come from the record or, on a record of before\n"
            "2026-12-23, from its log; where the log has none, the mean stays and `bench_pass` says so\n"
            "(`decode mean, no log`); a decode launch of one repetition reads `decode first of 1`, and neither pools with\n"
            "counted runs (`render_leaderboard.arm_row`). `after 5 prompt passes` marks the records whose two tests\n"
            "shared one launch (`methodology/fairness-rules.md` same-pass-rule). `decode_tps_before` (2026-12-23) is the reply\n"
            "speed of the repetition right before the one that counts: a device that slowed down in between shows there\n"
            "(`render_leaderboard.arm_row`, `slowed`). `prefill_tps_counted` and `decode_tps_counted` (2026-12-24) are the three\n"
            "repetitions whose middle one the speed of a computer's row is, in order. A launch still gives one number. Where the record\n"
            "has the passes (`conditions.launchPasses`), each is a row and the two are empty.\n\n"
            "`model_sha256` (after `decode_tps_mean`, 2026-12-23) is the sha256 of the model file where the record has one: the\n"
            "Android runner writes it, the Mac and iPhone runners add it in form 2 where available. Files replaced under the same name are told apart by it.\n"
            "`model_disk_mb` (2026-12-23) is the size of the model file in megabytes where the record has it (`model.onDiskSizeMB` or `model.bytes`), often\n"
            "rounded. An order reads it for a file that `models/artifact-bytes.json` does not name: one of 12 GB or more heats the machine.\n\n"
            "`session_rejected` (2026-12-23) is why the whole session of a run does not count: the reason in its SESSION.json where that says\n"
            "`\"admitted\": false`, empty for every session that counts. A clone without\n"
            "`results/raw` knows it only from here.\n\n"
            "`counted_pass` and `launch_pass` (2026-12-23) are filled on a text launch that does its task several times: the\n"
            "launch's last pass, and the pass of this row. The first pass is the cold number. Of four or five passes the launch's\n"
            "number is the middle one of passes 2 to 4, for the prompt speed, the reply speed and the first token each; every other\n"
            "pass is in no number. A cell of launches of fewer passes reads the first one (`bench_common.launch_rows`,\n"
            "`methodology/fairness-rules.md` cold-warm-split). On a phone a launch makes two, and `counted_pass` names the second,\n"
            "which is the number. `start_to_first_word_ms`, on the first pass of a phone's launch: the wall clock from the start of\n"
            "the engine's program to the first word, loading inside. A `native-benchmark-*` launch on Windows is one record from\n"
            "2026-12-23 on and has a row for each of its passes all the same (`conditions.launchPasses`).\n\n"
            "`run_settings` (before `source_record`, 2026-12-23) is what the bench set for the engine, as far as the record says it:\n"
            "`program=llama-bench; threads=4; ubatch=512`. An option that is not there ran at the engine's own default. `picked=2-5/f0`:\n"
            "LiteRT-LM bound itself to these cores, under this mask of ours (it does on Google's chips). `gpu library` says how the GPU\n"
            "library of an Android build came in: `prebuilt-dynamic` = Google's own file, loaded at run time, `static-source` = compiled in, as\n"
            "the source of v0.19.0 does it. `sampler` gives the recorded file setting (`conditions.sampler` or `conditions.nativeSampler`). **Two rows of one runtime\n"
            "say something about the runtime only where they were measured in the same way**: the same `harness_stamp`, `prompt_version`,\n"
            "`run_settings`, `cpu_mask` and `context_tokens`, the same pass of a launch (`pass_state`, `counted_pass`, `cold_run`), and the same file\n"
            "of the release (`b13368` and `b13368-snapdragon` are two files of one llama.cpp release). Else the bench changed something\n"
            "between them, not the runtime (`scripts/same_way.py`, which every comparison here over time or versions asks).\n"
            "`own-past.json` holds its answer for every two runs of a cell; `same_way.may_compare` reads it.\n\n"
            "`pass_state` (before `source_record`, 2026-12-23) is the record's `conditions.passState`: what the engine\n"
            "had done in its process before the pass (`first pass`, `after a start-up run`, `after a full pass`,\n"
            "`new engine in a used process`); empty on every record that does not say.\n\n"
            "`ttft_clock` (before `source_record`, 2026-12-23): what `ttft_ms` spans on Windows, the Mac and the iPhone.\n"
            "The Windows package times the call to the first token when available, otherwise to first text.\n"
            "`call to first text`: the program's clock from its call to the first text of the reply. `prompt pass\n"
            "and first pick`: ONNX Runtime's Mac records before that day, without the chat template, the tokenizer and the\n"
            "generator's creation. Empty: not said. One median holds one clock (`render_leaderboard.arm_row`).\n\n"
            "`cpu_mask` and `cpu_threads` (2026-12-23), Android rows only: the core mask the bench started the engine with\n"
            "(`none`, or hexadecimal: `f0` = cores 4 to 7) and the number of threads in its command (`default` = the command names\n"
            "none). `, ran on 0-3` after the mask: an engine that never picks its cores was held on others than the mask gives.\n"
            "`, picked 2-5`: LiteRT-LM chose these cores itself (it does on Google's chips), so the mask did not count and is not compared.\n"
            "Empty = not recorded. An order on a phone's CPU asks for the same mask on both sides and for the engine's own number\n"
            "of threads (`render_leaderboard.THREADS`).\n"
            "Since 2026-12-24 `cpu_threads` also stands on the CPU rows of a Mac, a Windows PC and a Linux PC whose record names it: what other\n"
            "programs beside a launch can have cost goes by it (`devices/beside-cost.tsv`).\n\n"
            "`cpu_library` (before `source_record`, 2026-12-23), LiteRT-LM on the CPU only: which library did the arithmetic, XNNPACK or\n"
            "its successor YNNPACK. `xnnpack` or `ynnpack`: that one alone. `both`: YNNPACK first, XNNPACK what is left. Behind it the\n"
            "operations they took of the graph that writes the answer, where the log has them: `both 1921/2091 113/312` = YNNPACK 1,921\n"
            "of 2,091, then XNNPACK 113 of the 312 nodes left. `ynnpack-on`: YNNPACK was on, and the log does not say how much it took.\n"
            "The value comes from the run's log, else from the source of its version: up to v0.20.2 XNNPACK unless a run asks for\n"
            "YNNPACK, and since v0.21.0 the engine chooses by the model file (`scripts/cpu_library.py` names the lines). `not recorded`:\n"
            "neither says it.\n\n"
            "Memory in three places (written only on the Mac, by `BenchmarkRunner` and the yardstick's LiteRT-LM,\n"
            "MLX and llama.cpp native paths; empty on rows from an older binary and on every other writer): `mem_total_*` =\n"
            "`memory{Median,Peak}TotalMB`, the sampler's total that counts each page once (phys_footprint +\n"
            "mapped file pages in the page table + the pages in RAM of the regions that look wrapped by the GPU,\n"
            "minus their measured overlaps with the first two); `mem_external_*` =\n"
            "`memory{Median,Peak}ExternalMB`, the mapped file pages in the page table;\n"
            "`mem_overlap_at_total_peak_mb` = the overlaps subtracted at the total's peak\n"
            "(`memoryAtTotalPeak.overlapMB`). Definitions: `methodology/memory.md` \"Three places and a total\".\n\n"
            "`model_bytes` (after `model_sha256`, 2026-12-23) is the size of the model file on the device's disk, where the record has\n"
            "it: what tells two contents of a replaced file apart on Windows, whose records hold no sha256. A record without a size gets\n"
            "the one that `models/artifact-bytes.json` lists under \"sizes\" for the same sha256.\n"
            "\n"
            "`mem_peak_since_start_mb` (after `model_bytes`, 2026-12-23) is the most memory the run's process held since it started,\n"
            "the loading of the model included, in MiB; empty where the record does not hold it (methodology/memory.md, \"The\n"
            "highest value since the start\").\n"
            "\n"
            "`mem_way`, `mem_state` (after `mem_peak_since_start_mb`, 2026-12-24): `middle` = the memory of the row is its steady value, the\n"
            "middle of the reads between the end of the load and the last token; empty = no such reads, so its peak. `mem_state`: did a\n"
            "launch of LiteRT-LM on a phone's GPU find its compiled GPU programs? `cache`, `compiled`, `partly`; empty = not in the log, or no\n"
            "question of the runtime. Two numbers that differ in one of the two are not compared (methodology/memory.md).\n"
            "\n"
            "`first_step_ms`, `first_step_warm_ms`, `first_step_max_ms` (after `mem_state`, 2026-12-23), LiteRT-LM\n"
            "rows only: the time from the end of the prompt's clock to the first output token. `first_step_ms`: this run's,\n"
            "measured. `first_step_warm_ms`: after a warm-up, from the second pass of the same process. Both from the stored\n"
            "logs of Android and Windows runs, v0.21.0 and later. `first_step_max_ms`: at most, on the Mac and iPhone, up to\n"
            "the first streamed text. The Windows package gives a bound for each pass. `methodology/measurement.md` \"TTFT\".\n"
            "A llama.cpp row of `./bench compare` on Linux or Windows has in `first_step_max_ms` how much longer its request took than the\n"
            "engine's own times for the prompt and the reply.\n"
            "`ttft_left_out`: why `ttft_ms` and `first_step_max_ms` are empty although the record holds a number: it is 0, or the first\n"
            "text came far later than the first token (LiteRT-LM text tasks on the Mac and iPhone).\n"
            "`ttft_how`: `timed` = a clock stopped at the first token (or at the first text), `estimate` = nobody timed it.\n"
            "Without a timed call, LiteRT-LM reports the prompt time plus one mean decode step. Where the first step\n"
            "of the run is on record, `ttft_ms` is the prompt's time and that step; else it is an estimate with a first step chosen as\n"
            "for the prompt speed (`methodology/first-steps.tsv`; LiteRT-LM's own sum where nobody ever timed one), and\n"
            "`ttft_least_ms` and `ttft_most_ms` say how far it can be off (no `ttft_most_ms`: not known). `ttft_engine_ms`: the\n"
            "engine's sum on both kinds of row. Compare two versions of LiteRT-LM by that column: older ones have no first step on record.\n"
            "`reply_tps`: the steps after the first output token over the time of those steps, one rule for every runtime\n"
            "(`methodology/measurement.md` \"Decode tok/s\"). `decode_tps` stays what the record holds. `reply_least_tps` and\n"
            "`reply_most_tps` stand where LiteRT-LM's first step, which its reply clock holds, is not known to the millisecond, and are empty if the reply exceeded its task budget.\n"
            "`first_step_in_reply_ms`: the part of the first step that is sure to lie inside that clock.\n"
            "`made_again` (2026-12-24): of a row that the runner made twice in one night, because its first launches lay too far apart, began\n"
            "warm or failed, `first` for a launch of the first time and `again` for a repeated one; empty on every other row. All of them\n"
            "count, but for one that began on a hot device while another began free (`began-hot` in `run_flags`). So a record that the runner\n"
            "set aside before it made the row again is a row here (Android `*.json.attempt1`, iPhone `device-jsonl-flagged/`, Mac `*.jsonl.attempt1`).\n"
            "One that was set aside by hand is not (`scripts/build_summary.py`, made_again).\n"
            "`ttft_before_ms` (Android): from the handing over of the question to the start of the engine's own clock. `ttft_ms` holds it,\n"
            "`ttft_engine_ms` does not.\n\n"
            "`launch_index` (before `source_record`, 2026-12-23) is the place of the run's launch in its job or campaign, from 1,\n"
            "where the record has it (`conditions.launchIndex`). It says which of two releases ran first on a phone.\n\n"
            "`gpu_mem_counter`, `gpu_mem_peak_mb`, `gpu_mem_not_resident_mb` (before `source_record`, 2026-12-23): the GPU\n"
            "memory of the engine's process, Android GPU rows run with `BENCH_GPU_MEMORY=1` only. The first names the counter\n"
            "(the record's `conditions.gpuMemory.counter`); a number is never shown or compared without it, because the counters\n"
            "do not include the same things. `gpu_mem_peak_mb` = `memoryPeakGpuMB`, never added to `mem_resident_peak_mb`: a part\n"
            "of it can be in both. `gpu_mem_not_resident_mb` = `memoryGpuNotInResidentMB`, the part that is not. All three are\n"
            "empty where there is no number; the record says why. `methodology/android.md` \"GPU memory and VmRSS\".\n\n"
            f"{KNOWN_WRONG_HEAD}\n\n" + "".join(f"- {line}\n" for line in KNOWN_WRONG) + "\n"
            "`beside` is the word after `forms=` in the set of runs' own list (`SITTING.cells` or `list.cells`). It marks the runs that compare two forms of a runtime.\n"
            "Neither form fills a cell. The field is empty for every other run.\n\n"
            "`beside_cores` (before `source_record`, 2026-12-23), Windows, Mac and Linux rows: how many cores other programs kept busy\n"
            "beside the launch, and `beside_read` what says it. `counted passes`: on average while the counted passes ran\n"
            "(`devices/beside-counted.tsv` or `beside-counted.tsv` in the set's folder, a log of a Mac with one line a second; for seconds\n"
            "that it misses the larger of its average and the look before the start). `before the start`: one look just before the launch\n"
            "(Mac and Linux). `before and after` (Windows): the larger of one second before it and one second after it. In a Mac's list only\n"
            "programs at 20 % of a core or more are counted. Empty: not on record, which is not zero.\n"
            "`beside_host_cores` and `beside_gpu_pct` are empty, which is not zero, where the record has no such reading: no `pass` and no `launch` in\n"
            "`conditions.hostLoad`, or in `conditions.hostGpu`. A look before the launch alone does not fill them. `beside_host_cores` (Mac): the time of all processors less the engine's own, for the pass, or for a launch\n"
            "that makes one pass and ends (`conditions.hostLoad`). On a Mac's CPU the order reads this number as\n"
            "`beside_cores` (`whole machine`). `beside_gpu_pct`: how long a Mac's GPU worked for other programs, in % of the pass or of the launch, at least\n"
            "(`conditions.hostGpu`); from `render_leaderboard.BESIDE_GPU_PCT` on the number of a GPU row is in no order.\n\n"
            "`prompt_tokens_from`, `gen_tokens_from` (before `source_record`, 2026-12-23): where `prompt_tokens` and `gen_tokens` come\n"
            "from; empty = the record itself. Filled on llama.cpp's text runs on Android and Windows, where the record has no lengths.\n"
            "`the run's log`: `llama-cli` printed the number in this run (GPU and NPU).\n"
            "`counted later`: the prompt's length was not read from this run, whose log has no count (CPU). The same build counted the\n"
            "same text with the same model file afterwards: `models/llama-prompt-tokens.tsv` (sha256 of the file and of the text,\n"
            "thinking on or off, the builds).\n"
            "`counted from the stored reply`: the reply's length was not read from this run either. The whole reply stands in its\n"
            "log, and the tokenizer of the same model file read that text again: `models/llama-reply-tokens.tsv` (sha256 of the\n"
            "file and of the reply). Such a count can be a few tokens off, because a text can be cut into tokens in more than one\n"
            "way; a count above the task's limit is the limit, where `llama-cli` stops. A log without the whole reply gives none. A\n"
            "table that uses such a length says \"counted\".\n"
            "No record is changed. Newer GPU and NPU runs write both numbers themselves, as do CPU runs with a timing log (Snapdragon or `BENCH_LLAMA_LENGTHS=1`).\n\n"

            "What changed between two versions: `./bench digest` for speed and memory, `scripts/regression_diff.py quality` for GSM8K\n"
            "scores (joined on tag).\n"
        )
    print(f"wrote {qp} ({qn} rows)")
    print(f"wrote {dp} ({dn} rows)")
    if bp:
        print(f"wrote {bp} ({bn} rows)")
    print(f"wrote {hp} ({hn} rows)")
    print(f"wrote {readme}")


if __name__ == "__main__":
    main()

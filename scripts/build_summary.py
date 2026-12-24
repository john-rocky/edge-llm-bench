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
  results/summary/beside-failures.csv (omitted with --raw-dir)
  results/summary/history.csv
  results/summary/own-past.json
  results/summary/README.md

Stdlib only. Idempotent. New writers should emit schema/result.v1.json natively;
this script is the bridge for pre-v1 records.
"""
import argparse, csv, functools, glob, hashlib, io, json, os, re, subprocess, sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "android", "bench"))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
from bench_common import (GET_ALL_RECORDS, arm_of_record, plain_arm, KNOWN_WRONG, KNOWN_WRONG_HEAD, logical_model, engine_of, atomic_write, corrected_engine,  # noqa: E402
                          current_label, left_out_records)
import cpu_library  # noqa: E402
import beside_failures  # noqa: E402
import device_system  # noqa: E402
import lab_pairs  # noqa: E402
import list_copy  # noqa: E402
import run_flags  # noqa: E402
import same_way  # noqa: E402
import stored_reply  # noqa: E402
from parsers import llama_timings, RE_LLAMA_BRACKET, is_llama_bench_record, llama_bench_counted  # noqa: E402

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
                    session = json.load(fh)
                cache[key] = None if session.get("admitted", True) else " ".join(
                    str(session.get("reason") or session.get("verdict") or "no reason given").split())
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


def session_withdrawn(f, cache, raw_dirs=None):
    """Whether the session of a record file was withdrawn after it was published (scripts/withdraw.py): its SESSION.json says so.
    Read once per campaign dir, kept beside text_screen_of's."""
    d = campaign_dir_of(f, raw_dirs=raw_dirs)
    if d is None:
        return False
    if (d, "withdrawn") not in cache:
        try:
            with open(os.path.join(d, "SESSION.json"), encoding="utf-8") as fh:
                session = json.load(fh)
        except (OSError, ValueError):
            session = None
        cache[d, "withdrawn"] = isinstance(session, dict) and isinstance(session.get("withdrawn"), dict)
    return cache[d, "withdrawn"]


def first_token_clock(d, platform):
    """What `firstTokenLatencyMS` of a Mac or iPhone text record spans: the clock the record names, else the one its program
    had. None on every other record. ExecuTorch's runner opens its window at the call (the tokenizer is in it) and closes it
    where the first token is picked, right before its text; its unit is 1 ms, so it is the same clock."""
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
    except (OSError, ValueError, KeyError, AttributeError):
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
    cpufreq policy in MHz, e.g. "p0 1704/1704 p4 1418/2367 p8 2914/2914". A capped run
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


def cpu_cap_start_drop_of(d):
    """How far the clock ceiling of the engine's CPUs was already capped at launch start:
    the largest (1 - start / hw) x 100 over the engine's cpufreq policies when
    conditions.cpuMaxFreqMHz records `start`, else "" (pre-start records)."""
    return _cpu_cap_drop(d, "start")


def picks_its_cores(d):
    """LiteRT-LM binds its own threads to cores on Google's chips, and nowhere else. No other engine here does."""
    return (d.get("runtime") or "").startswith("litert-lm") and str((d.get("device") or {}).get("soc") or "").startswith("Tensor")


THREAD_FLAG = re.compile(r"(?:^|\s)(?:-t|--threads|--num_threads|--num_cpu_threads|--cpu_threads)[ =](-?\d+)")


def cpu_setup_of(d):
    """(cpu_mask, cpu_threads) of an Android record: how the bench started the engine on the phone's cores.
    cpu_mask: the core mask of conditions.cpuAffinity, "f0" or "none"; "" when the record does not say. An engine that never binds
    itself (picks_its_cores) and yet ran on other cores than that gives (cpusAllowedList) was bound by somebody else, and
    the cores follow: "none, ran on 0-3". One that does bind itself chose them: "none, picked 4-8", and then our mask did not count.
    cpu_threads: the number in the command, or in each launch's; else what the engine said it took (cpuThreads); "default" when a
    command names none; "" when the record has neither. Two launches that differ give both: "1 / 4".
    "not recorded" in place of "": the runner that wrote the record names both (conditions.cpuSetupForm), and here it is missing."""
    c = d.get("conditions")
    if platform_of(d) != "android" or not isinstance(c, dict):
        return "", ""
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


def beside_cores_of(d):
    """How many cores other programs kept busy beside a launch. A Mac's record names each other program that took 20 % of a core or
    more just before the launch (conditions.busyOthers, mac_host_busy.py): their sum, so 0 where it names none. Linux, and the
    weekly run on a Mac: the cores in use just before it (busyCoresBeforeLaunch; run_linux_cpu.py, cloud_week/this_mac.py), which
    counts the programs too that one look does not find. Windows: the larger of two reads of one second, just before the
    engine started and just after it had ended (conditions.hostBefore and hostAfter, cpuBusyPercent, windows/run_job.ps1), times
    the PC's logical processors (the ones conditions.hostCpu lists). What ran during the launch cannot be told from the
    engine's own work. A run of two engine launches (conditions.launches) takes the largest of all its reads. None where a
    read or the number of processors is not on record: that is not a quiet PC."""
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
    cores = []
    for one in launches or [c]:
        processors = [k for k in (one.get("hostCpu") or {}).get("busyPercent") or {} if k != "_Total"]
        for when in ("hostBefore", "hostAfter"):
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
    "model_sha256", "model_disk_mb",
    "first_step_ms", "first_step_warm_ms", "first_step_max_ms", "ttft_left_out", "counted_pass", "launch_pass", "launch_index",
    "pass_state", "ttft_clock", "beside_cores", "cpu_mask", "cpu_threads",
    "gpu_mem_counter", "gpu_mem_peak_mb", "gpu_mem_not_resident_mb", "cpu_library", "prompt_tokens_from", "gen_tokens_from",
    "start_to_first_word_ms", "session_rejected", "run_settings", "source_record", "security_patch", "os_build",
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
        if not isinstance(d, dict):  # a file cut short can still be valid JSON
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
        except (ValueError, AttributeError):  # not JSON, not text, or a line that is no object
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


@functools.lru_cache(maxsize=8)     # the iterations of one launch share its log
def _log_first_steps(path):
    from parsers import litert_first_steps
    with open(path, encoding="utf-8", errors="replace") as fh:
        return litert_first_steps(fh.read())


HELD_TOKENS, LATE_STEPS, STOOD_STILL_MS = 50, 50, 60_000


def first_text_late(d):
    """Why a record's time to first token is none, in words; "" where it may stand. A time of 0 ms is no time: no text was handed
    over in the run (4 records of gemma-3-270m, v0.18.0, iPhone 17 Pro). The first text of a LiteRT-LM text task on the Mac or
    iPhone can also come so late that it says nothing about the first token.
    Three signs, each far from every other record (2,928 records to 2026-12-23):
    - text held back: tokens picked but not handed over one by one (generatedTokenCount - streamedChunkCount). Qwen3-1.7B in
      v0.16.0 has 401 and 476 of them (16 records), every other record fewer than 20;
    - a later pass whose first text comes more than 50 mean steps after the prompt: MiniCPM5-1B in v0.16.0, 71 to 74 steps on
      both devices. No other later pass is above 30. A first pass can wait that long for its start-up, so it keeps its time;
    - more than a minute after the prompt: the program stood still (3 records, about 600 s; the next longest wait is 9 s)."""
    m = d.get("metrics", {})
    if m.get("firstTokenLatencyMS") == 0:
        return "no first text was recorded"
    if (platform_of(d) not in ("mac", "ios") or not (d.get("runtime") or "").startswith("litert-lm")
            or (d.get("task") or "").startswith(("native-", "endurance"))):
        return ""
    first, tokens, prompt, decode = (m.get(k) for k in ("firstTokenLatencyMS", "promptTokenCount", "promptTokensPerSecond", "decodeTokensPerSecond"))
    if not (first and tokens and prompt and decode):
        return ""
    made, pieces, late = m.get("generatedTokenCount"), m.get("streamedChunkCount"), first - tokens / prompt * 1e3
    if late > STOOD_STILL_MS:
        return f"first text {late / 1e3:.0f} s after the prompt: the program stood still"
    if made and pieces and made - pieces >= HELD_TOKENS:
        return f"first text held back: {made - pieces} of {made} tokens came without a text of their own"
    if not m.get("coldRun") and late * decode / 1e3 > LATE_STEPS:
        return f"first text held back: it came {late * decode / 1e3:.0f} average reply steps after the prompt"
    return ""


@functools.lru_cache(maxsize=8)
def _log_wrote_cache(path):
    with open(path, encoding="utf-8", errors="replace") as fh:
        return any("XNNPack weight cache: written to" in line or "XNNPack weight cache build for" in line for line in fh)


def wrote_cache(f, d):
    """Did an Android launch of LiteRT-LM on the CPU write its weight cache? By the engine's own lines in the run's stored log: 192 launches
    to 2026-12-23 have them and a record without the mark (metrics.firstEver missing or false)."""
    log = (d.get("provenance") or {}).get("rawLog")
    if not log or platform_of(d) != "android" or not (d.get("runtime") or "").startswith("litert-lm-cpu"):
        return False
    path = os.path.join(os.path.dirname(f), log)
    return os.path.isfile(path) and _log_wrote_cache(path)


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


def first_step_of(f, d):
    """(this run's, after a warm-up, at most) milliseconds from the end of a LiteRT-LM run's prompt clock to its first
    output token, each None where the run has no such number. The first two are measured, on Android and Windows, and read
    from the run's stored log (no record is changed). After a warm-up = the second iteration of the same process, for the
    record of the first one, and the record's own iteration for any later one. At most, on the Mac, the iPhone and Linux: the
    program's own clock to the first streamed text, which the engine hands over after the token, or the engine's clock
    of this pass alone, where the opening of the conversation may still be in it (firstStepAtMostMS; the programs take the
    earlier passes of an engine that stayed loaded off before they write it). For llama.cpp: request_beyond."""
    m = d.get("metrics", {})
    if not (d.get("runtime") or "").startswith("litert-lm"):
        return None, None, request_beyond(d)
    if platform_of(d) in ("android", "windows"):
        log = (d.get("provenance") or {}).get("rawLog")
        path = log and next((p for p in (os.path.join(os.path.dirname(f), log), os.path.join(ROOT, log)) if os.path.isfile(p)), None)
        steps = [s.get("firstStepMS") for s in _log_first_steps(path)] if path else []
        # a launch with one record holds the warm-up and the measured iteration, and the record is the last one's
        at = (d.get("conditions") or {}).get("iterationIndex") or len(steps)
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


@functools.lru_cache(maxsize=1)
def _reply_limits():
    """{task: how many tokens its reply may have}, of the text tasks."""
    with open(os.path.join(ROOT, "prompts", "text", "budgets.tsv"), encoding="utf-8") as fh:
        return {words[0]: int(words[1]) for words in map(str.split, fh) if len(words) == 2 and words[1].isdigit()}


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


def device_row(f, d, screens, campaign=None, raw_dirs=None):
    """One device-runs.csv row of the record d stored at f, or None for a record without metrics;
    screens caches each campaign dir's text_screen.json (text_screen_of). raw_dirs: build_device's
    --raw-dir dirs (None = this tree's results/raw), which name the source and campaign columns
    (_source_and_campaign). campaign: the column's value when f is not under this tree
    (scripts/session_check.py reads a sitting's records into rows for render_leaderboard.arm_row,
    prefill-drop). A DDP lab unit's record (device.ddp, android/ddp/record.py) gets the device
    "<modelIdentifier> (DDP <catalog id>)", never the attached phone's identifier."""
    m, dev, model = d.get("metrics", {}), d.get("device", {}), d.get("model", {})
    if not m or (d.get("conditions") or {}).get("profiling"):  # a run with a profiler on is no speed result (./bench profile)
        return None
    cpu_capped, cpu_max_freq = cpu_cap_of(d)
    cpu_mask, cpu_threads = cpu_setup_of(d)
    counted = llama_bench_rates_of(f, d)
    late, (first_step, first_step_warm, first_step_max) = first_text_late(d), first_step_of(f, d)
    text_check = text_check_of(d, text_screen_of(f, screens, raw_dirs=raw_dirs))
    flags, stamp = stored_reply.run_flags_of(f, d) + reply_fell_of(f, d, raw_dirs=raw_dirs), m.get("harnessStamp")
    # the runner's own check, where it has one, compares whole lines only and counts no prompt tokens
    text_check = stored_reply.verdict(text_check, flags, lambda: stored_reply.restates_the_request(stored_reply.stored(f, d)[1] or "", d.get("task")))
    if session_withdrawn(f, screens, raw_dirs):
        flags = [run_flags.WITHDRAWN, *flags]
    source, found = _source_and_campaign(f, raw_dirs)
    prompt_tokens, gen_tokens, prompt_from, reply_from = lengths_of(f, d)
    if campaign is None:
        campaign = found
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
    return {
        "source": source,
        "campaign": campaign,
        "platform": platform_of(d),
        "timestamp": d.get("timestamp"),
        "runtime": arm_of_record(d),
        "schema_version": d.get("schemaVersion"),
        "engine_version": corrected_engine(campaign, platform_of(d), d.get("runtime") or "", d.get("engineVersion"))[0],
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
        "prefill_tps": counted.get("prefill", m.get("promptTokensPerSecond")),
        "prompt_tokens": prompt_tokens,
        "gen_tokens": gen_tokens,
        "ttft_ms": None if late else m.get("firstTokenLatencyMS"),
        "mem_footprint_median_mb": m.get("memoryMedianMB"),
        "mem_resident_median_mb": m.get("memoryMedianResidentMB"),
        "energy_j_per_tok": m.get("energyJoulesPerToken"),
        "thermal_initial": m.get("initialThermalState"),
        "thermal_final": m.get("finalThermalState"),
        "battery_state": dev.get("batteryState"),
        "cold_run": cold,
        # of a launch that does its task several times, the one that built the engine's caches is out with all of its
        # passes: it loaded and compiled in another state than the others (conditions.launchFirstEver, cold-warm-split)
        # an Android launch that built the engine's file cache says so for all its passes in conditions.engineCache, and metrics.firstEver
        # may be blank there. Not asked on a Mac: its runner removes LiteRT-LM's caches after every launch, so every launch builds them
        "first_ever": True if (d.get("conditions") or {}).get("launchFirstEver")
        or platform_of(d) == "android" and (lab_pairs.built_cache(d) or wrote_cache(f, d)) else m.get("firstEver"),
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
        "cpu_cap_start_drop_pct": cpu_cap_start_drop_of(d),
        # what the record says went wrong with the run, as flags (2026-12-23), and what its stored reply says
        # (2026-12-23): scripts/run_flags.py says which of them leave it out of every number
        "run_flags": ",".join(flags),
        # a llama-bench record (2026-12-23), appended last: which repetition its two rates are, in words, and
        # the means of its repetitions; empty on every other row
        "bench_pass": counted.get("pass"),
        "prefill_tps_mean": counted.get("prefillMean"),
        "decode_tps_mean": counted.get("decodeMean"),
        # which content of a file that is replaced under the same name (2026-12-23), where the record has it
        "model_sha256": model.get("sha256"),
        # how large the model file is, in megabytes, where the record says it (2026-12-23): an order asks whether it heats the machine
        "model_disk_mb": model.get("onDiskSizeMB"),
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
        # what ttft_ms spans on a text task of the Mac and the iPhone (2026-12-23); empty on every other row
        "ttft_clock": first_token_clock(d, platform_of(d)),
        # other programs beside the launch, in cores (2026-12-23; Windows, Mac, Linux): a number of the row, never a reason to leave it out
        "beside_cores": beside_cores_of(d),
        # how the bench started the engine on a phone's cores (2026-12-23): an order there asks for the same (_phone_cpu_unlike)
        "cpu_mask": cpu_mask, "cpu_threads": cpu_threads,
        # the GPU memory of an Android GPU launch (2026-12-23), appended last, behind the name of the counter it was read
        # with: the counters do not include the same things
        "gpu_mem_counter": gpu_counter,
        "gpu_mem_peak_mb": m.get("memoryPeakGpuMB") if gpu_counter else None,
        "gpu_mem_not_resident_mb": m.get("memoryGpuNotInResidentMB") if gpu_counter else None,
        # which library did the arithmetic of a LiteRT-LM run on the CPU, by its log or by the source of its version (2026-12-23); empty on
        # every other row. A run that kept no log can get its answer from another run of the same file (cpu_library.fill)
        "cpu_library": cpu_library.of_record(f, d, corrected_engine(campaign, platform_of(d), d.get("runtime") or "", d.get("engineVersion"))[0]),
        # where prompt_tokens and gen_tokens come from when they are not the record's own: lengths_of
        "prompt_tokens_from": prompt_from,
        "gen_tokens_from": reply_from,
        # from the start of the engine's program to the first word of its first pass, by the wall clock
        "start_to_first_word_ms": m.get("startToFirstWordMS"),
        # why the whole session does not count (SESSION.json "admitted": false), empty where it does: a clone without the raw
        # records has no other word on it
        "session_rejected": session_rejected_of(f, screens),
        # what the bench set for the engine: threads, batch, rest ... (2026-12-23); same_way.py reads it
        "run_settings": same_way.settings_of(d, picks_its_cores(d)),
    }


def launch_pass_rows(row, d):
    """[row] of a record that is one pass or one run; of a record that is one launch with its passes inside it
    (conditions.launchPasses: the 1,024 / 256 task on Windows from 2026-12-23) one row for each pass, in the form the text
    launches have, so that bench_common.launch_rows makes the launch's number of them. The record's own metrics hold that number
    already, for a reader of single records. What is wrong with the launch (run_flags) stands on every pass."""
    passes = (d.get("conditions") or {}).get("launchPasses") or []
    return [row] if not passes else [
        {**row, "prefill_tps": p.get("promptTokensPerSecond"), "decode_tps": p.get("decodeTokensPerSecond"),
         "ttft_ms": p.get("firstTokenLatencyMS"), "cold_run": p["pass"] == 1,
         "counted_pass": passes[-1]["pass"], "launch_pass": p["pass"]} for p in passes]


def as_csv_row(row):
    """A device_row as a reader of device-runs.csv gets it back: csv.DictWriter writes str(value) and
    None as ''. render_leaderboard.arm_row compares those strings (first_ever "True", cold_run "True" /
    "False"), so a row that never went through the file comes through here first: a bool True is not
    "True" (2026-11-05: prefill-drop pooled a firstEver run, read 96.7 tok/s where the page read 78.18,
    and passed a 28.7 % fall)."""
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
        if r.get("session_rejected") or run_flags.WITHDRAWN in flags:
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


def build_device(raw_dirs=None, out_dir=None, every=False):
    """Public device-runs.csv: ordinary device rows under this tree's results/raw
    or the --raw-dir dirs, written into results/summary or --out-dir. `every`: with the
    campaigns that are in no table (comparison_campaign_of), for a reader of its own."""
    target_out = OUT if out_dir is None else out_dir
    os.makedirs(target_out, exist_ok=True)
    rows = committed_rows(left_out_records(ROOT)) if raw_dirs is None else []
    screens = {}    # campaign dir -> its text_screen.json (text_screen_of)
    for f, d, key in iter_device_records(raw_dirs=raw_dirs, with_source_key=True, exclude_comparisons=not every):
        row = device_row(f, d, screens, raw_dirs=raw_dirs)
        if row is not None:
            rows += launch_pass_rows(with_record(row, key), d)
    mark_first_ever_launches(rows)
    cpu_library.fill(rows)
    mark_the_models_word(rows)
    rows.sort(key=lambda r: (r["campaign"], r["timestamp"] or ""))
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
        _, pn = same_way.write_own_past(list(csv.DictReader(fh)), target_out)
    hp, hn = build_history(out_dir=target_out)
    own = args.raw_dir is None and args.out_dir is None    # this repository's summary, not one of somebody's runs
    table = ""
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
            "`BENCH_STRICT_SMOKE=1` sittings. Definitions and windows:\n"
            "`methodology/memory.md` \"Peak memory\".\n\n"
            "`engine_version` is the engine the row ran on; `engine_stamped` (after it, 2026-10-19) the record's own\n"
            "`engineVersion`. They differ only for the Mac LiteRT-LM rows of the 2026-10-12..10-19 dashboard sittings, whose\n"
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
            "stored decoded text, the screen runs on the sitting's dir before its commit and is kept\n"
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
            "`prefill_tps` and `decode_tps` are (`prefill 1 of 5; decode 2 of 5`), and the means of the repetitions,\n"
            "which the two columns held until then. The repetitions come from the record or, on a record of before\n"
            "2026-12-23, from its log; where the log has none, the mean stays and `bench_pass` says so\n"
            "(`decode mean, no log`); a decode launch of one repetition reads `decode first of 1`, and neither pools with\n"
            "counted runs (`render_leaderboard.arm_row`). `after 5 prompt passes` marks the records whose two tests\n"
            "shared one launch (`methodology/fairness-rules.md` same-pass-rule).\n\n"
            "`model_sha256` (after `decode_tps_mean`, 2026-12-23) is the sha256 of the model file where the record has one: the\n"
            "Android runner writes it, the Mac and iPhone runners add it in form 2 where available. Files replaced under the same name are told apart by it.\n"
            "`model_disk_mb` (2026-12-23) is the size of the model file in megabytes where the record has it (`model.onDiskSizeMB`), often\n"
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
            "the source of v0.19.0 does it. **Two rows of one runtime\n"
            "say something about the runtime only where they were measured in the same way**: the same `harness_stamp`, `prompt_version`,\n"
            "`run_settings`, `cpu_mask` and `context_tokens`, the same pass of a launch (`pass_state`, `counted_pass`, `cold_run`), and the same file\n"
            "of the release (`b13368` and `b13368-snapdragon` are two files of one llama.cpp release). Else the bench changed something\n"
            "between them, not the runtime (`scripts/same_way.py`, which every comparison here over time or versions asks).\n"
            "`own-past.json` holds its answer for every two runs of a cell; `same_way.may_compare` reads it.\n\n"
            "`pass_state` (before `source_record`, 2026-12-23) is the record's `conditions.passState`: what the engine\n"
            "had done in its process before the pass (`first pass`, `after a start-up run`, `after a full pass`,\n"
            "`new engine in a used process`); empty on every record that does not say.\n\n"
            "`ttft_clock` (before `source_record`, 2026-12-23): what `ttft_ms` spans on a text task of the Mac and the\n"
            "iPhone. `call to first text`: the program's clock from its call to the first text of the reply. `prompt pass\n"
            "and first pick`: ONNX Runtime's Mac records before that day, without the chat template, the tokenizer and the\n"
            "generator's creation. Empty: not said. One median holds one clock (`render_leaderboard.arm_row`).\n\n"
            "`cpu_mask` and `cpu_threads` (2026-12-23), Android rows only: the core mask the bench started the engine with\n"
            "(`none`, or hexadecimal: `f0` = cores 4 to 7) and the number of threads in its command (`default` = the command names\n"
            "none). `, ran on 0-3` after the mask: an engine that never picks its cores was held on others than the mask gives.\n"
            "`, picked 4-8`: LiteRT-LM chose these cores itself (it does on Google's chips), so the mask did not count and is not compared.\n"
            "Empty = not recorded. An order on a phone's CPU asks for the same mask on both sides and for the engine's own number\n"
            "of threads (`render_leaderboard.THREADS`).\n\n"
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
            "`first_step_ms`, `first_step_warm_ms`, `first_step_max_ms` (after `model_sha256`, 2026-12-23), LiteRT-LM\n"
            "rows only: the time from the end of the prompt's clock to the first output token. `first_step_ms`: this run's,\n"
            "measured. `first_step_warm_ms`: after a warm-up, from the second pass of the same process. Both from the stored\n"
            "logs of Android and Windows runs, v0.21.0 and later. `first_step_max_ms`: at most, on the Mac and iPhone, up to\n"
            "the first streamed text. `ttft_ms` of a row whose number the engine wrote is no such time: it adds one mean\n"
            "decode step to the prompt. No record is changed. `methodology/measurement.md` \"TTFT\".\n"
            "A llama.cpp row of `./bench compare` on Linux or Windows has in `first_step_max_ms` how much longer its request took than the\n"
            "engine's own times for the prompt and the reply.\n"
            "`ttft_left_out`: why `ttft_ms` and `first_step_max_ms` are empty although the record holds a number: it is 0, or the first\n"
            "text came far later than the first token (LiteRT-LM text tasks on the Mac and iPhone).\n\n"
            "`launch_index` (before `source_record`, 2026-12-23) is the place of the run's launch in its job or campaign, from 1,\n"
            "where the record has it (`conditions.launchIndex`). It says which of two releases ran first on a phone.\n\n"
            "`gpu_mem_counter`, `gpu_mem_peak_mb`, `gpu_mem_not_resident_mb` (before `source_record`, 2026-12-23): the GPU\n"
            "memory of the engine's process, Android GPU rows run with `BENCH_GPU_MEMORY=1` only. The first names the counter\n"
            "(the record's `conditions.gpuMemory.counter`); a number is never shown or compared without it, because the counters\n"
            "do not include the same things. `gpu_mem_peak_mb` = `memoryPeakGpuMB`, never added to `mem_resident_peak_mb`: a part\n"
            "of it can be in both. `gpu_mem_not_resident_mb` = `memoryGpuNotInResidentMB`, the part that is not. All three are\n"
            "empty where there is no number; the record says why. `methodology/android.md` \"GPU memory and VmRSS\".\n\n"
            f"{KNOWN_WRONG_HEAD}\n\n" + "".join(f"- {line}\n" for line in KNOWN_WRONG) + "\n"
            "`beside_cores` (before `source_record`, 2026-12-23), Windows, Mac and Linux rows: how many cores other programs kept busy\n"
            "beside the launch. Windows: the larger of one second before it and one second after it. Mac and Linux: just before it (Mac:\n"
            "the programs at 20 % of a core or more). Empty: not on record, which is not zero.\n\n"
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

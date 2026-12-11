#!/usr/bin/env python3
"""Check a two-arm comparison against its records and write a traceable table.

Paths in the report are relative to the campaign. JSONL records also have a
line number. A missing witness and a contrary witness are separate findings,
even within a single rule. --pins adds entries in android/engine-pins.json
format. For newest-release, use the greatest release tag in that registry.

The Android reservation witness is conditions.deviceReservation.{startedAt,endedAt}.
device.serial is compared with the environment key in the definition.
model.bytes and model.bits describe the captured file. A bits manifest
relative to the pair file can supply {model_sha256, groups, source} if its
bytes match manifest_sha256. Score files carry {model_sha256, yardstick,
score, n}. See pairs/README.md for capture bindings and acceptance scope.
"""
import argparse
import datetime as dt
import hashlib
import json
import os
import re
import statistics
import sys
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction
from pathlib import Path

from bench_common import atomic_write
from build_summary import cpu_cap_drop_of, cpu_cap_of
import cell_gate
from render_leaderboard import shallow_cap

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "android/bench"))
from parsers import (DEVICE_BACKEND, litert_gpu_accelerator, litert_native_counts,
                     llama_backend_registered, llama_backend_lines, parse_llama_cli)

METRICS = {"prefill": "promptTokensPerSecond", "decode": "decodeTokensPerSecond"}
THERMAL_STATES = {"nominal", "fair", "serious", "critical", "light", "moderate", "severe", "emergency", "shutdown"}
BATTERY_STATES = {"charging", "unplugged", "full"}
SHA = re.compile(r"[0-9a-f]{64}")


def unique_keys(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, "repeated JSON key")
        result[key] = value
    return result


def invalid_constant(value):
    raise ValueError("non-finite JSON number")


def decode_json(data):
    return json.loads(data, parse_float=Decimal, parse_constant=invalid_constant,
                      object_pairs_hook=unique_keys)


def read_json(path):
    return decode_json(path.read_bytes())


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    with atomic_write(path) as f:
        json.dump(value, f, indent=2, default=str, allow_nan=False)
        f.write("\n")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def number(value):
    return type(value) in (int, Decimal, float) and Decimal(str(value)).is_finite()


def missing(value):
    if isinstance(value, str):
        return not value.strip() or bool(re.fullmatch(r"(?:engine-default|template-default|llama-bench-managed|unrecorded|"
                                 r"unknown|n/a(?:\s*\(.*\))?)", value.strip(), re.I))
    return value is None


def identifier(value):
    return isinstance(value, str) and not missing(value)


def require(test, message):
    if not test:
        raise ValueError(message)


def validate(pair):
    def keys(obj, allowed):
        require(isinstance(obj, dict) and not (obj.keys() - set(allowed)), "unexpected pair key or object")

    keys(pair, "arms basis device accuracy bits audience held held_reason accepted ignore_runtimes".split())
    arms, b = pair["arms"], pair["basis"]
    names = [arm["runtime"] for arm in arms]
    keys(b, ("prefill_tokens decode_tokens context_tokens input sampler chat_template thinking regime runs "
             "order cooldown_s max_gap_s max_spread_pct sitting_tolerance_pct").split())
    keys(b["input"], ("kind", "file", "sha256"))
    keys(pair["device"], ("modelIdentifier", "serial_key"))
    for arm in arms:
        keys(arm, ("runtime", "file", "backend", "version", "build"))
        keys(arm["file"], ("name", "bytes", "sha256"))
        if isinstance(arm["version"], dict):
            keys(arm["version"], ("fixed", "why"))
    bits = pair.get("bits") or {}
    keys(bits, names)
    for spec in bits.values():
        keys(spec, ("manifest", "manifest_sha256", "source", "groups"))
    accuracy = pair.get("accuracy") or {}
    keys(accuracy, ("reference", "max_loss", "arms", "yardstick"))
    scores = accuracy.get("arms") or {}
    keys(scores, names)
    for spec in [accuracy.get("reference"), *scores.values()]:
        if spec is not None:
            keys(spec, ("score", "n", "source", "yardstick", "path", "sha256"))
    for mark in pair.get("accepted", []):
        keys(mark, ("slug", "arm", "file_sha256", "audience", "expires", "reason", "decided_by"))
    ignores = pair.get("ignore_runtimes", {})
    require(isinstance(ignores, dict) and all(k not in names and isinstance(v, str) and not missing(v)
                                              for k, v in ignores.items()), "invalid ignore_runtimes")
    require(all(identifier(name) for name in names), "invalid runtime id")
    require(type(pair.get("accepted", [])) is list, "accepted must be a list")
    require(len(arms) == len({a["runtime"] for a in arms}) == 2, "expected two distinct runtimes")
    require(pair["audience"] in ("team", "public", "internal"), "unknown audience")
    require(type(pair["held"]) is bool and (not pair["held"] or pair["held_reason"].strip()),
            "held needs a boolean and a reason")
    require(b["regime"] in ("warm", "cold") and b["order"] == "alternate", "invalid regime or order")
    for k in ("prefill_tokens", "decode_tokens", "context_tokens", "runs"):
        require(type(b[k]) is int and b[k] > 0, f"invalid {k}")
    for k in ("max_spread_pct", "cooldown_s", "max_gap_s"):
        require(number(b[k]) and b[k] >= 0, f"invalid {k}")
    require(b["max_gap_s"] >= b["cooldown_s"], "gap limit shorter than cooldown")
    require(b["input"]["kind"] in ("prompt", "synthetic"), "invalid input kind")
    if b["input"]["kind"] == "prompt":
        require(SHA.fullmatch(b["input"]["sha256"]) and b["input"]["file"], "missing prompt identity")
        require(identifier(b.get("sampler")) and identifier(b.get("chat_template")) and type(b.get("thinking")) is bool,
                "missing sampler, chat template or thinking setting")
    tolerance = b.get("sitting_tolerance_pct")
    require(missing(tolerance) or number(tolerance) and tolerance >= 0, "invalid sitting tolerance")
    require(identifier(pair["device"]["modelIdentifier"]) and re.fullmatch(r"[A-Z][A-Z0-9_]*_SERIAL",
            pair["device"]["serial_key"]), "device needs a model and a serial environment key")
    for a in arms:
        v, f = a["version"], a["file"]
        require(v == "newest-release" or (identifier(v["fixed"]) and identifier(v["why"])), "fixed version needs a reason")
        require(SHA.fullmatch(f["sha256"]) and identifier(f["name"]) and type(f["bytes"]) is int and f["bytes"] > 0,
                "invalid model file identity")
        require(identifier(a["backend"]), "missing backend")
        require("build" not in a or identifier(a["build"]), "invalid engine build")


@dataclass
class Run:
    data: dict
    path: str
    sha256: str
    log: str
    log_path: str
    log_sha256: str
    sitting: int
    file_sha256: str = ""

    @property
    def arm(self):
        return self.data["runtime"]

    def reference(self):
        path, sep, line = self.path.rpartition("#")
        if sep and path.endswith(".jsonl") and line.isdecimal():
            return {"sitting": self.sitting, "path": path, "line": int(line),
                    "sha256": self.file_sha256, "record_sha256": self.sha256}
        return {"sitting": self.sitting, "path": self.path, "sha256": self.sha256}


def load_runs(campaign, arms, sitting, audit, ignored):
    require(campaign.is_dir(), f"missing campaign {campaign}")
    runs = []
    for path in sorted(campaign.rglob("*")):
        parts = path.relative_to(campaign).parts
        if any("flagged" in p or ".attempt" in p for p in parts) or path.suffix not in (".json", ".jsonl"):
            continue
        data = path.read_bytes()
        lines = path.suffix == ".jsonl"
        file_sha = digest(data)
        for i, raw in enumerate(data.splitlines() if lines else [data], 1):
            if not raw.strip():
                continue
            r = decode_json(raw)
            if not isinstance(r, dict) or (r.get("runtime") not in arms and r.get("schemaVersion") != 1):
                continue
            rel = path.relative_to(campaign).as_posix() + (f"#{i}" if lines else "")
            require(type(r.get("schemaVersion")) is int and r["schemaVersion"] == 1,
                    f"{rel}: expected schemaVersion 1")
            if r.get("runtime") not in arms:
                if r.get("runtime") not in ignored:
                    foreign = Run(r, rel, digest(raw), "", "", "", sitting)
                    audit.add("foreign-record", foreign, "runtime", r.get("runtime"), arms, False)
                continue
            for key in ("model", "conditions", "device", "metrics", "accuracy", "provenance"):
                require(key not in r or isinstance(r[key], dict), f"{rel}: invalid {key} block")
            log_ref = (r.get("provenance") or {}).get("rawLog")
            log = (path.parent / (log_ref or path.with_suffix(".log").name)).resolve()
            if log_ref and not log.is_file():
                # Older imported records may name a repo-relative raw log.
                prefix = f"results/raw/{campaign.name}/"
                if log_ref.startswith(prefix):
                    log = (campaign / log_ref[len(prefix):]).resolve()
                elif Path(log_ref).name == log_ref and (campaign / log_ref).is_file():
                    log = (campaign / log_ref).resolve()
            require(log.is_relative_to(campaign.resolve()), f"{rel}: raw log outside campaign")
            log_data = log.read_bytes() if log.is_file() else b""
            runs.append(Run(r, rel, digest(raw) if lines else file_sha, log_data.decode(errors="replace"),
                            log.relative_to(campaign.resolve()).as_posix(), digest(log_data) if log_data else "",
                            sitting, file_sha))
    return runs


class Audit:
    def __init__(self):
        self.checks = defaultdict(list)

    def add(self, slug, runs, field, value, expected, ok, *, log=False, required=False):
        if isinstance(runs, Run):
            runs = [runs]
        status = "UNWITNESSED" if ok is None else "PASS" if ok else "MISMATCH"
        entry = {"records": [r.path for r in runs], "sittings": [r.sitting for r in runs],
                 "arms": sorted({r.arm for r in runs}), "field": field, "value": value,
                 "expected": expected, "status": status}
        if log:
            entry["logs"] = [r.log_path for r in runs]
        if required:
            entry["required"] = True
        self.checks[slug].append(entry)

    def inapplicable(self, slug, run, field):
        self.checks[slug].append({"records": [run.path], "sittings": [run.sitting],
                                  "arms": [run.arm], "field": field, "status": "N/A"})

    def equal(self, slug, run, field, value, expected, **kwargs):
        unknown = missing(value) or missing(expected)
        if type(expected) is bool:
            unknown |= type(value) is not bool
        elif number(expected):
            unknown |= not number(value)
        elif isinstance(expected, str):
            unknown |= not isinstance(value, str)
        same = value == expected
        self.add(slug, run, field, value, expected, None if unknown else same, **kwargs)


def family(arm):
    return arm["runtime"].removesuffix("-gpu").removesuffix("-cpu").removesuffix("-npu")


def engine_pin(arm, registry):
    name = family(arm)
    pins = registry.get(name, {})
    version = arm["version"]
    if version == "newest-release":
        releases = []
        for build, pin in pins.items():
            tag = pin.get("engine_version") or pin.get("requested_tag")
            pattern = r"b(\d+)(?:-snapdragon)?" if name == "llama.cpp" else r"v?(\d+)\.(\d+)\.(\d+)"
            m = re.fullmatch(pattern, tag or "")
            if m:
                releases.append((tuple(map(int, m.groups())), tag))
        tag = max(releases)[1] if releases else None
    else:
        tag = version["fixed"]
    build = arm.get("build") or tag
    pin = pins.get(build, {})
    official = pin.get("engine_version") or pin.get("requested_tag")
    key = "llama_bench_sha256" if name == "llama.cpp" else "litert_lm_advanced_main_sha256"
    return tag, build, official, pin.get(key)


def check_llama_counts(audit, run, field, tests, expected, *, log=False):
    fields = ("n_prompt", "n_gen", "n_depth")
    if len(tests) != len(expected):
        audit.add("tokens-off", run, field + " test count", len(tests), len(expected),
                  False if len(tests) > len(expected) else None, log=log)
    for i, (test, counts) in enumerate(zip(tests, expected), 1):
        for key, count in zip(fields, counts):
            audit.equal("tokens-off", run, f"{field} test {i} {key}", test.get(key), count, log=log)


def llama_tests(chunk):
    # A status line before the JSON can contain brackets of its own.
    opening = re.search(r"(?m)^\s*\[\s*$", chunk)
    start = opening.start() if opening else chunk.find("[")
    if start < 0:
        return [{}]
    payload = chunk[start:].lstrip()
    try:
        tests, end = json.JSONDecoder(parse_float=Decimal, object_pairs_hook=unique_keys,
                                      parse_constant=invalid_constant).raw_decode(payload)
        if isinstance(tests, list) and not re.search(r'"(?:n_prompt|n_gen|n_depth)"\s*:', payload[end:]):
            return [test if isinstance(test, dict) else {} for test in tests]
    except ValueError:
        pass
    # A broken array still carries evidence. Recover readable scalar fields in
    # test order. An extra empty test would fabricate a count mismatch, so
    # report the syntax failure separately from the recovered observations.
    recovered = []
    for fragment in payload.split("{")[1:]:
        fields = {}
        for match in re.finditer(r'"(n_prompt|n_gen|n_depth|devices|backends|n_gpu_layers)"\s*:\s*', fragment):
            try:
                value, _ = json.JSONDecoder(parse_float=Decimal, parse_constant=invalid_constant).raw_decode(
                    fragment[match.end():])
            except ValueError:
                continue
            if match[1] in fields:
                raise ValueError("ambiguous llama-bench field")
            fields[match[1]] = value
        recovered.append(fields)
    return [dict(test, _malformed=True) for test in recovered or [{}]]


def check_protocol(audit, run, arm, basis):
    r = run.data
    c, m = r.get("conditions", {}), r.get("metrics", {})
    eq = audit.equal
    pre, dec = basis["prefill_tokens"], basis["decode_tokens"]
    eq("tokens-off", run, "metrics.promptTokenCount", m.get("promptTokenCount"), pre)
    eq("tokens-off", run, "metrics.generatedTokenCount", m.get("generatedTokenCount"), dec)
    contexts = [(key, v) for key, v in (
        ("conditions.contextTokens", c.get("contextTokens")),
        ("metrics.contextTokensConfigured", m.get("contextTokensConfigured"))) if v is not None]
    for key, value in contexts or [("conditions.contextTokens", None)]:
        eq("context-off", run, key, value, basis["context_tokens"])
    if basis["input"]["kind"] == "synthetic":
        for slug, field in (("sampler-off", "conditions.sampler"), ("template-off", "chat template and thinking"),
                            ("text-off", "conditions.textCheck.status"), ("input-digest", "provenance.promptSha256")):
            audit.inapplicable(slug, run, field)
    else:
        eq("sampler-off", run, "conditions.sampler", c.get("sampler"), basis["sampler"])
        eq("template-off", run, "conditions.chatTemplate", c.get("chatTemplate"), basis["chat_template"])
        eq("template-off", run, "conditions.thinking", c.get("thinking"), basis["thinking"])
        text_check = c.get("textCheck")
        status = text_check.get("status") if isinstance(text_check, dict) else text_check
        eq("text-off", run, "conditions.textCheck.status", status, "PASS")

    synthetic = False
    cli_lines = llama_backend_lines(run.log) if family(arm) == "llama.cpp" else []
    if (cli_lines and basis["input"]["kind"] == "prompt" and
            not re.search(r'"(?:n_prompt|n_gen)"\s*:|^===LAUNCH ', run.log, re.M)):
        device = arm["backend"]
        buffer = {"GPUOpenCL": "OpenCL", "HTP0": "HTP0"}.get(device)
        audit.add("backend-off", run, "llama-cli device and layer offload", cli_lines, device,
                  llama_backend_registered(cli_lines, device, buffer, "llama-cli"), log=True)
        perf = parse_llama_cli(run.log)
        for key, expected in (("promptTokenCount", pre), ("generatedTokenCount", dec)):
            if key in perf:
                eq("tokens-off", run, "llama-cli " + key, perf[key], expected, log=True)
    elif family(arm) == "llama.cpp":
        phases = re.split(r"(?m)^===LAUNCH \d+/\d+ \w+===\s*$", run.log)
        tests = []
        for chunk in phases:
            if chunk.strip():
                tests.extend(llama_tests(chunk))
        if any(test.get("_malformed") for test in tests):
            for slug in ("tokens-off", "backend-off"):
                audit.add(slug, run, "llama-bench JSON syntax", None, "readable tests", None, log=True)
        want = [(pre, 0, 0), (0, dec, pre)]
        check_llama_counts(audit, run, "llama-bench", tests, want, log=True)
        for launch in c.get("launches", []):
            if "llamaBenchTests" in launch:
                phase = launch.get("phase")
                target = [want[0]] if phase == "prefill" else [want[1]] if phase == "decode" else []
                check_llama_counts(audit, run, f"conditions.launches.{phase}.llamaBenchTests",
                                  launch["llamaBenchTests"], target)
        for value in re.findall(r'"build_number"\s*:\s*(\d+)\b', run.log):
            build = re.fullmatch(r"b(\d+)(?:-snapdragon)?", r.get("engineVersion") or "")
            eq("engine-off", run, "llama-bench build_number", value, build[1] if build else None, log=True)
        for filename in re.findall(r'"model_filename"\s*:\s*"([^"]+)"', run.log):
            eq("file-sha", run, "llama-bench model_filename", Path(filename).name, arm["file"]["name"], log=True)
        device = arm["backend"]
        for i, test in enumerate(tests or [{}], 1):
            backend = {k: test.get(k) for k in ("devices", "backends", "n_gpu_layers")}
            field = f"llama-bench test {i}"
            if all(not missing(v) for v in backend.values()):
                ok = device in DEVICE_BACKEND and llama_backend_registered([], device, "", "llama-bench", [test])
                audit.add("backend-off", run, field, backend, device, ok, log=True)
            else:
                eq("backend-off", run, field + " device", backend["devices"], device, log=True)
                eq("backend-off", run, field + " GPU layers", backend["n_gpu_layers"], 99, log=True)
                names = backend["backends"]
                audit.add("backend-off", run, field + " registered backends", names, DEVICE_BACKEND.get(device),
                          None if not identifier(names) else DEVICE_BACKEND.get(device) in names.split(","), log=True)
        synthetic = any(number(t.get("n_prompt")) or number(t.get("n_gen")) for t in tests)
    elif family(arm) == "litert-lm":
        counts = litert_native_counts(run.log, pre, dec)
        if basis["input"]["kind"] == "synthetic" or counts["prefillTurns"]:
            for key, expected in (("prefillTokens", pre), ("decodeTokens", dec)):
                eq("tokens-off", run, "BenchmarkInfo " + key, counts[key] or None, [expected], log=True)
        for ctx in re.findall(r"(?m)^\s*max_tokens: (\d+)\s*$", run.log):
            eq("context-off", run, "engine max_tokens", int(ctx), basis["context_tokens"], log=True)
        kind, line = litert_gpu_accelerator(run.log)
        for chosen in re.findall(r"Choose backend: (\S+)", run.log) or [None]:
            eq("backend-off", run, "Choose backend", chosen, "gpu", log=True)
        audit.add("backend-off", run, "GPU accelerator registration", line, arm["backend"],
                  kind == arm["backend"] if line else None, log=True)
        synthetic = bool(counts["prefillTurns"] and re.search(r"(?:^|\s)--benchmark(?:\s|$)",
                                                               c.get("engineCommand", "")))
    else:
        raise ValueError(f"unsupported engine family: {family(arm)}")

    observed_kind = c.get("inputKind")
    prompt_sha = r.get("provenance", {}).get("promptSha256")
    if synthetic:
        eq("input-off", run, "native benchmark input", "synthetic", basis["input"]["kind"], log=True)
    if observed_kind or not synthetic:
        eq("input-off", run, "conditions.inputKind", observed_kind or ("prompt" if not missing(prompt_sha) else None),
           basis["input"]["kind"])
    if basis["input"]["kind"] == "prompt":
        eq("input-digest", run, "provenance.promptFile", r.get("provenance", {}).get("promptFile"),
           basis["input"]["file"])
        eq("input-digest", run, "provenance.promptSha256", prompt_sha, basis["input"]["sha256"])


def instant(value):
    if not isinstance(value, str):
        return None
    try:
        parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is not None:
            return parsed
    except ValueError:
        pass
    return None


def check_run(audit, run, arm, pair, registry):
    b, r = pair["basis"], run.data
    m, c, dev = (r.get(k, {}) for k in ("metrics", "conditions", "device"))
    model = r.get("model", {})
    eq = audit.equal
    check_protocol(audit, run, arm, b)
    tag, build, official, sha = engine_pin(arm, registry)
    for field, value, expected in [("engineVersion", r.get("engineVersion"), tag),
                                   ("conditions.engineBuild", c.get("engineBuild"), build),
                                   ("registry release", official, tag),
                                   ("engineArtifact / registry binary sha256", r.get("engineArtifact"), sha)]:
        eq("engine-off", run, field, value, expected)
    for field, value, expected in [
            ("model.file", model.get("file"), arm["file"]["name"]),
            ("model.sha256", model.get("sha256"), arm["file"]["sha256"]),
            ("model.bytes", model.get("bytes"), arm["file"]["bytes"]),
            ("provenance.modelShaSource", r.get("provenance", {}).get("modelShaSource"), "device")]:
        eq("file-sha", run, field, value, expected)
    eq("device-off", run, "device.modelIdentifier", dev.get("modelIdentifier"), pair["device"]["modelIdentifier"])
    serial = dev.get("serial")
    wanted = os.environ.get(pair["device"]["serial_key"])
    audit.add("device-off", run, "device.serial / " + pair["device"]["serial_key"],
              digest(str(serial).encode()) if serial else None, "resolved serial (SHA-256)",
              serial == wanted if not missing(serial) and not missing(wanted) else None)
    if not missing(m.get("firstEver")):
        eq("regime-mixed", run, "metrics.firstEver", m["firstEver"], False)
    for key in ("initialThermalState", "finalThermalState"):
        state = m.get(key)
        known = isinstance(state, str) and state in THERMAL_STATES
        audit.add("power", run, "metrics." + key, state, "nominal", state == "nominal" if known else None)

    clocks_read = c.get("cpuMaxFreqMHz") or {}
    require(isinstance(clocks_read, dict) and all(
        isinstance(policy, dict) and all(number(policy[k]) and policy[k] > 0
                                         for k in ("min", "hw") if k in policy and policy[k] is not None)
        for policy in clocks_read.values()), "invalid CPU clock reading")
    flags = c.get("protocolFlags", [])
    require(isinstance(flags, list) and all(isinstance(v, str) for v in flags), "invalid protocol flags")
    flag, clocks = cpu_cap_of(r)
    drop = cpu_cap_drop_of(r)
    pools = shallow_cap({"runtime": run.arm, "cpu_capped": flag, "cpu_cap_drop_pct": drop})
    audit.add("capped", run, "CPU clock ceilings", {"flag": flag, "MHz": clocks, "drop_pct": drop},
              "pools under cpu-cap-rule", (flag == "false" or pools) if flag and drop else None)
    for key in METRICS.values():
        v = m.get(key)
        audit.add("spread", run, "metrics." + key, v, "positive finite rate",
                  number(v) and v > 0 if not missing(v) else None, required=True)
    if c.get("exitCode") is not None:
        eq("failed-run", run, "conditions.exitCode", c["exitCode"], 0, required=True)


def check_sitting(audit, runs, arms, b):
    intervals = []
    for arm in arms:
        group = [r for r in runs if r.arm == arm]
        audit.add("not-one-sitting", group, arm + " run count", len(group), b["runs"],
                  len(group) == b["runs"], required=not group)
    for r in runs:
        c = r.data.get("conditions", {})
        stamp, elapsed = r.data.get("timestamp"), c.get("elapsedSeconds")
        end = instant(stamp)
        valid = end is not None and number(elapsed) and elapsed >= 0
        audit.add("not-one-sitting", r, "timestamp / conditions.elapsedSeconds", [stamp, elapsed],
                  "dated capture interval", valid if not missing(stamp) and not missing(elapsed) else None)
        window = c.get("deviceReservation") or {}
        lo, hi = instant(window.get("startedAt")), instant(window.get("endedAt"))
        start = end - dt.timedelta(seconds=float(elapsed)) if valid else None
        audit.add("out-of-band", r, "conditions.deviceReservation", window or None, "reservation covers run",
                  lo <= start <= end <= hi if start and lo and hi else None)
        if not valid:
            audit.add("overlap", r, "capture interval", [stamp, elapsed], "known interval", None)
        if start:
            intervals.append((start, end, r))
    intervals.sort(key=lambda item: item[0])
    for (_, previous_end, prev), (start, end, cur) in zip(intervals, intervals[1:]):
        gap = (start - previous_end).total_seconds()
        pair = [prev, cur]
        audit.add("overlap", pair, "idle seconds", gap, ">= 0", gap >= 0)
        audit.add("not-one-sitting", pair, "arm order", [prev.arm, cur.arm], "alternate", prev.arm != cur.arm)
        if gap >= 0:
            audit.add("not-one-sitting", pair, "idle seconds", gap, [b["cooldown_s"], b["max_gap_s"]],
                      b["cooldown_s"] <= gap <= b["max_gap_s"])


def compare_bits(audit, run, actual, expected):
    field = "model.bits or manifest groups"
    if not isinstance(actual, dict) or not isinstance(expected, dict) or not actual or not expected:
        audit.add("bits-unmatched", run, field, actual, expected, None)
        return
    for key in sorted(actual.keys() | expected.keys()):
        audit.equal("bits-unmatched", run, f"{field}.{key}", actual.get(key), expected.get(key))


def pinned_json(spec, path_key, hash_key, directory):
    path, expected = spec.get(path_key), spec.get(hash_key)
    if not isinstance(path, str) or not path or not isinstance(expected, str) or not SHA.fullmatch(expected):
        return None
    try:
        raw = (directory / path).read_bytes()
        if digest(raw) == expected:
            obj = decode_json(raw)
            if isinstance(obj, dict):
                return obj
    except (OSError, ValueError):
        pass
    return None


def valid_groups(groups):
    return isinstance(groups, dict) and bool(groups) and all(
        name and number(width) and width > 0 for name, width in groups.items())


def check_bits(audit, groups, pair, directory):
    declared = {}
    observed = defaultdict(lambda: defaultdict(list))
    for name, runs in groups.items():
        spec = (pair.get("bits") or {}).get(name, {})
        manifest = pinned_json(spec, "manifest", "manifest_sha256", directory)
        # Older manifests called the model digest sha256. If both spellings
        # are present they must identify the same model.
        model_hashes = [v for k, v in (manifest or {}).items() if k in ("sha256", "model_sha256")]
        widths = spec.get("groups") or (manifest or {}).get("groups")
        declared[name] = widths if valid_groups(widths) else {}
        for r in runs:
            model = r.data.get("model", {})
            actual = model.get("bits")
            if actual is None:
                bound = (manifest is not None and isinstance(model.get("sha256"), str)
                         and SHA.fullmatch(model["sha256"]) and model_hashes
                         and all(v == model["sha256"] for v in model_hashes))
                actual = manifest.get("groups") if bound else None
            if not valid_groups(actual) or not declared[name]:
                audit.add("bits-unmatched", r, "model.bits or pinned model manifest", actual, widths, None)
            elif model.get("bits") is not None or spec.get("groups") is not None:
                compare_bits(audit, r, actual, declared[name])
            if valid_groups(actual):
                for group, width in actual.items():
                    observed[group][width].append(r)
        source = spec.get("source") or (manifest or {}).get("source")
        audit.add("bits-unmatched", runs, "bits source", source, "tensor-group source",
                  True if isinstance(source, str) and not missing(source) else None)

    all_runs = [r for runs in groups.values() for r in runs]
    a, b = declared
    for key in sorted(declared[a].keys() | declared[b].keys()):
        av, bv = declared[a].get(key), declared[b].get(key)
        related = groups[a] if missing(av) else groups[b] if missing(bv) else all_runs
        audit.equal("bits-unmatched", related, f"declared tensor group {key} ({a} / {b})", av, bv)
    # Cross-check the records when a width is absent from either declaration.
    # With both declarations present, per-record equality and the cross-arm
    # declaration comparison above already test these same widths.
    for group, widths in observed.items():
        if len(widths) > 1 and (group not in declared[a] or group not in declared[b]):
            audit.add("bits-unmatched", [r for records in widths.values() for r in records],
                      "recorded tensor group " + group, sorted(widths), "same width", False)


def score_file(spec, directory):
    obj = pinned_json(spec, "path", "sha256", directory)
    if obj is None:
        return None
    score, n, yardstick, sha = (obj.get(k) for k in ("score", "n", "yardstick", "model_sha256"))
    if (type(score) is int and type(n) is int and n > 0 and 0 <= score <= n and
            isinstance(yardstick, str) and not missing(yardstick) and isinstance(sha, str) and SHA.fullmatch(sha)):
        return obj
    return None


def check_accuracy(audit, groups, accuracy, directory):
    ref_spec = accuracy.get("reference") or {}
    reference = score_file(ref_spec, directory)
    limit = accuracy.get("max_loss")
    all_runs = [r for group in groups.values() for r in group]
    valid_limit = type(limit) is int and limit >= 0
    audit.add("accuracy-limit", all_runs, "accuracy.max_loss", limit, "nonnegative loss limit",
              True if valid_limit else None)
    cohorts = {"yardstick": set(), "n": set()}
    for name, runs in groups.items():
        spec = (accuracy.get("arms") or {}).get(name) or {}
        arm_score = score_file(spec, directory)
        for r in runs:
            actual = r.data.get("accuracy", {})
            # The unquantized reference is a different model. Its identity must
            # come from the capture, just as the arm score is bound to model.sha256.
            ref_sha = actual.get("reference_model_sha256")
            model_sha = r.data.get("model", {}).get("sha256")
            ref_ok = reference is not None and reference["model_sha256"] == ref_sha
            arm_ok = arm_score is not None and arm_score["model_sha256"] == model_sha
            for slug, field, ok, source, evidence, expected_sha in (
                    ("accuracy-limit", "reference", ref_ok, ref_spec, reference, ref_sha),
                    ("accuracy-missing", "arm", arm_ok, spec, arm_score, model_sha)):
                audit.add(slug, r, field + " score file",
                          {"path": source.get("path"), "sha256": source.get("sha256"), "content": evidence},
                          expected_sha, True if ok else None)
                if ok:
                    for key in cohorts:
                        cohorts[key].add(evidence[key])
                    for key in ("yardstick", "score", "n"):
                        if source.get(key) is not None:
                            audit.equal("accuracy-apart", r, field + " declaration." + key, evidence[key], source[key])
            if not arm_ok:
                continue
            for key in ("yardstick", "score", "n"):
                value = actual.get(key)
                valid = identifier(value) if key == "yardstick" else type(value) is int
                audit.equal("accuracy-apart" if valid else "accuracy-missing",
                            r, "accuracy." + key, value if valid else None, arm_score[key])
            if (ref_ok and valid_limit and reference["n"] == arm_score["n"]
                    and reference["yardstick"] == arm_score["yardstick"]):
                loss = reference["score"] - arm_score["score"]
                audit.add("accuracy-apart", r, "reference score minus arm score", loss, limit, loss <= limit)
    if cohorts["yardstick"] and identifier(accuracy.get("yardstick")):
        cohorts["yardstick"].add(accuracy["yardstick"])
    for key, witnessed in cohorts.items():
        if witnessed:
            audit.add("accuracy-apart", all_runs, "score file " + key, sorted(witnessed),
                      "same across scores", len(witnessed) == 1)


def safe_decision_text(text):
    if not isinstance(text, str) or not text.strip():
        return False
    # Only complete, valid calendar dates may contain digits in free text.
    for match in DATE.finditer(text):
        try:
            dt.date.fromisoformat(match[0])
        except ValueError:
            return False
    return not any(c.isnumeric() for c in DATE.sub("", text))


def mark_problem(mark, audience, arm_hashes):
    if not all(safe_decision_text(mark.get(k)) for k in ("reason", "decided_by")):
        return "unsafe decision text"
    expiry = mark.get("expires")
    if not isinstance(expiry, str) or not DATE.fullmatch(expiry):
        return "invalid expiry"
    if dt.date.fromisoformat(expiry) < dt.date.today():
        return "expired"
    if audience not in ("internal", "public", "team") or mark.get("audience") != audience:
        return "different audience"
    sha = mark.get("file_sha256")
    if not isinstance(sha, str) or not SHA.fullmatch(sha) or arm_hashes.get(mark.get("arm")) != {sha}:
        return "different or unwitnessed model file SHA-256"
    return None


def apply_decisions(pair, audit, runs):
    declared = {arm["runtime"]: arm["file"]["sha256"] for arm in pair["arms"]}
    recorded = defaultdict(set)
    for r in runs:
        recorded[r.arm].add(r.data.get("model", {}).get("sha256"))
    decisions, ignored = {}, []
    for mark in pair.get("accepted", []):
        slug, arm = mark["slug"], mark["arm"]
        if slug not in audit.checks or arm not in declared:
            ignored.append("ignored acceptance: unknown slug or arm")
            continue
        why = mark_problem(mark, pair["audience"], recorded)
        if not why and mark.get("file_sha256") != declared[arm]:
            why = "different declared model file SHA-256"
        key = slug, arm
        if why:
            ignored.append(f"ignored acceptance {slug} on {arm}: {why}")
        else:
            require(key not in decisions, "duplicate acceptance")
            decisions[key] = mark
    blocked, findings, used = set(), set(), set()
    for slug, entries in audit.checks.items():
        contrary = {arm for e in entries if e["status"] == "MISMATCH" for arm in e["arms"]}
        for entry in entries:
            status = entry["status"]
            if status == "PASS":
                continue
            label = f"{status}:{slug}"
            findings.add(label)
            keys = {(slug, arm) for arm in entry["arms"]}
            if (status == "UNWITNESSED" and not entry.get("required") and keys and keys <= decisions.keys()
                    and contrary.isdisjoint(entry["arms"])):
                used.update(keys)
                entry["accepted"] = True
            elif status != "N/A":
                blocked.add(label)
    for slug, arm in sorted(decisions.keys() - used):
        ignored.append(f"ignored acceptance {slug} on {arm}: no eligible UNWITNESSED finding")
    return {"findings": sorted(findings), "blocked": sorted(blocked), "marks": [decisions[k] for k in sorted(used)],
            "ignored": ignored, "verdict": "NO NUMBER (" + ", ".join(sorted(blocked)) + ")" if blocked else "OK"}


def spread_pct(values):
    # Same formula as the warm-decode spread in cell_gate.main, on exact values.
    median = statistics.median(values)
    return (max(values) - min(values)) / median * 100 if median else 0


def check_spread(audit, group, limit):
    rates = cell_gate.decodes([r.data for r in group], warm_only=False)
    if not rates or len(rates) != len(group) or not all(number(x) and x > 0 for x in rates):
        return  # check_run identifies each absent or invalid metric
    # Use the gate's spread on exact fractions. Any excess, even less than
    # 1e-9 percentage points, is above the limit. Equality is admissible.
    spread = spread_pct([Fraction(v) for v in rates])
    audit.add("spread", group, "cell_gate decode spread", {"rates": rates, "spread_pct": str(spread)},
              {"max_spread_pct": limit}, spread <= Fraction(limit))


def check_conditions(audit, runs, basis):
    states = set()
    regimes = defaultdict(list)
    for r in runs:
        battery = r.data.get("device", {}).get("batteryState")
        known = isinstance(battery, str) and battery in BATTERY_STATES
        audit.add("power", r, "device.batteryState", battery, "witnessed state",
                  True if known else None)
        if known:
            states.add(battery)
        cold = r.data.get("metrics", {}).get("coldRun")
        if type(cold) is not bool:
            audit.add("regime-mixed", r, "metrics.coldRun", cold, "boolean", None)
        regime = "cold" if cold is True else "warm" if cold is False else "unknown"
        regimes[r.arm].append((r.path, regime))
    if states:
        audit.add("power", runs, "battery states across counted runs", sorted(states), "same state", len(states) == 1)
    observed = {regime for arm in regimes.values() for _, regime in arm if regime != "unknown"}
    if observed:
        audit.add("regime-mixed", runs, "regime per run", regimes, basis["regime"], observed == {basis["regime"]})


def compare_sittings(audit, sittings, pair):
    basis = pair["basis"]
    runs = [r for sitting in sittings for r in sitting]
    tolerance = basis.get("sitting_tolerance_pct")
    if pair["audience"] != "internal":
        if len(sittings) < 2:
            audit.add("one-sitting-only", runs, "campaign count", len(sittings), "at least two sittings", None,
                      required=True)
        if missing(tolerance):
            audit.add("sittings-apart", runs, "basis.sitting_tolerance_pct", tolerance,
                      "declared percentage", None, required=True)
    if len(sittings) < 2:
        return
    # Copies or subdivisions of the same device reservation cannot witness a second sitting.
    previous = []
    for sitting in sittings:
        holds = []
        for r in sitting:
            hold = r.data.get("conditions", {}).get("deviceReservation") or {}
            lo, hi = instant(hold.get("startedAt")), instant(hold.get("endedAt"))
            if lo and hi:
                holds.append((lo, hi, hold.get("id"), r))
        for lo, hi, identifier, r in holds:
            for other_lo, other_hi, other_id, other in previous:
                if (identifier and identifier == other_id) or (lo < other_hi and other_lo < hi):
                    audit.add("not-one-sitting", [other, r], "device reservations across campaigns",
                              [other.data["conditions"]["deviceReservation"], r.data["conditions"]["deviceReservation"]],
                              "distinct sittings", False)
                    break
        previous.extend(holds)
    if missing(tolerance):
        return
    for arm in pair["arms"]:
        for field in METRICS.values():
            medians = []
            for sitting in sittings:
                rates = [r.data.get("metrics", {}).get(field) for r in sitting if r.arm == arm["runtime"]]
                if not rates or not all(number(v) and v > 0 for v in rates):
                    break  # Missing rates or records have their own blocking finding.
                medians.append(statistics.median(map(Fraction, rates)))
            if len(medians) == len(sittings):
                spread = (max(medians) - min(medians)) * 100 / statistics.median(medians)
                audit.add("sittings-apart", [r for r in runs if r.arm == arm["runtime"]], field,
                          {"medians": list(map(str, medians)), "spread_pct": str(spread)}, tolerance,
                          spread <= Fraction(tolerance))


def check_duplicates(audit, sittings):
    seen = {}
    for runs in sittings:
        for run in runs:
            stamp = instant(run.data.get("timestamp"))
            for field, key in (("runtime and timestamp", (run.arm, stamp) if stamp else None),
                               ("record sha256", run.sha256), ("raw log sha256", run.log_sha256),
                               ("run id", run.data.get("id"))):
                if key:
                    prev = seen.setdefault((field, key), run)
                    if prev is not run:
                        audit.add("duplicate-run", [prev, run], field, str(key), "distinct captures", False)


def check(pair, directory, sittings, registry, audit):
    arms = {a["runtime"]: a for a in pair["arms"]}
    check_duplicates(audit, sittings)
    if pair["basis"]["input"]["kind"] == "prompt":
        prompt = pair["basis"]["input"]
        path = directory / prompt["file"]
        try:
            sha = digest(path.read_bytes())
        except OSError:
            sha = None
        audit.equal("input-digest", [r for runs in sittings for r in runs], "prompt file digest", sha, prompt["sha256"])
    for runs in sittings:
        groups = {k: [r for r in runs if r.arm == k] for k in arms}
        for r in runs:
            check_run(audit, r, arms[r.arm], pair, registry)
        check_conditions(audit, runs, pair["basis"])
        check_sitting(audit, runs, arms, pair["basis"])
        for group in groups.values():
            check_spread(audit, group, pair["basis"]["max_spread_pct"])
        check_bits(audit, groups, pair, directory)
        check_accuracy(audit, groups, pair.get("accuracy") or {}, directory)
    compare_sittings(audit, sittings, pair)
    return dict(apply_decisions(pair, audit, [r for runs in sittings for r in runs]), checks=audit.checks,
                records=[dict(r.reference(), runtime=r.arm, model_sha256=r.data.get("model", {}).get("sha256"),
                              log=r.log_path, log_sha256=r.log_sha256)
                         for sitting in sittings for r in sitting])


def printed(value):
    """Two decimal places, round half up, from an exact nonnegative fraction."""
    hundredths = int(value * 100 + Fraction(1, 2))
    return f"{hundredths // 100}.{hundredths % 100:02d}"


def table_values(runs, arms):
    """arm_row selects regimes and filters trials. Here admission applies to the
    entire declared pair and its exact record set, including explicit waivers.
    Fraction preserves JSON decimal inputs through the median and division."""
    result = []
    for metric, field in METRICS.items():
        medians = []
        for arm in arms:
            group = [r for r in runs if r.arm == arm]
            median = statistics.median(Fraction(r.data["metrics"][field]) for r in group)
            medians.append(median)
            result.append({"metric": metric, "arm": arm, "unit": "tok/s", "unrounded": str(median),
                           "printed": printed(median), "records": [r.reference() for r in group],
                           "function": "pair.table_values"})
        ratio = medians[0] / medians[1]
        result.append({"metric": metric, "arm": "A/B", "unit": "x", "unrounded": str(ratio),
                       "printed": printed(ratio) + "x", "records": [r.reference() for r in runs],
                       "function": "pair.table_values"})
    return result


# Consume a whole numeric expression before classifying it. Otherwise both
# halves of an unsupported expression could independently match allowed values.
NUMBER = r"[+\-−]?(?:(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]+)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?"
RATIO_WORDS = {"twice": 2, "double": 2, "half": Fraction(1, 2)}
RATE_UNIT = r"(?:tok(?:en)?s?|t)\s*(?:/\s*|\s+per\s+)s(?:ec(?:ond)?s?)?\b"
EXPRESSION = re.compile(
    r"\b(?:twice|half|double)\b|"
    r"(?:[x×]\s*)?[+\-−]?\.?\d[\w]*"
    r"(?:(?:[^\w\s|]+|[^\S\r\n]+|[ \t]+[^\w\s|]+[ \t]*)(?=[+\-−]?\d)[+\-−]?\d\w*)*"
    rf"(?:\s*(?:[%％×]|x\b|times\b|{RATE_UNIT}))?", re.I)
MEASURE = re.compile(rf"(?:(?P<prefix>[x×])\s*)?(?P<number>{NUMBER})(?:\s*(?P<unit>%|x|×|times|{RATE_UNIT}))?", re.I)
DATE = re.compile(r"(?<![\w.+−-])[0-9]{4}-[0-9]{2}-[0-9]{2}(?!\w|[.,]\d)")


def tokens(text):
    cursor = 0
    for m in EXPRESSION.finditer(text):
        for char in text[cursor:m.start()]:
            if char.isnumeric():
                yield char, None, "unparsed-number"
        cursor = m.end()
        raw = m[0]
        if raw.lower() in RATIO_WORDS:
            yield raw, RATIO_WORDS[raw.lower()], "x"
            continue
        match = MEASURE.fullmatch(raw)
        if (not match or (match["prefix"] and match["unit"]) or
                (m.start() and text[m.start() - 1].isalnum())):
            yield raw, None, "unparsed-number"
            continue
        unit = (match["unit"] or match["prefix"] or "").lower()
        value = Fraction(match["number"].replace(",", "").replace("−", "-"))
        yield raw, value, "x" if unit in ("times", "×") else unit
    for char in text[cursor:]:
        if char.isnumeric():
            yield char, None, "unparsed-number"


def row_kind(pair):
    return "synthetic-protocol" if pair["basis"]["input"]["kind"] == "synthetic" else "real-text"


def table(pair, path, sittings, report, out):
    held = pair["held"]
    runs = [r for sitting in sittings for r in sitting]
    arms = [a["runtime"] for a in pair["arms"]]
    verdict = "HELD" if held else report["verdict"]
    values = []
    kind = row_kind(pair)
    audience = pair["audience"]
    if audience == "internal" and len(sittings) == 1:
        audience += ", one sitting"
    if verdict == "OK":
        rows = [f"| Sitting | Metric | A ({arms[0]}), tok/s | B ({arms[1]}), tok/s | A/B |",
                "| --- | --- | ---: | ---: | ---: |"]
        cohorts = [(f"Sitting {i}", sitting) for i, sitting in enumerate(sittings, 1)] if len(sittings) > 1 else []
        for label, cohort in [*cohorts, ("Pooled", runs)]:
            cells = table_values(cohort, arms)
            values.extend(dict(v, cohort=label) for v in cells)
            for i in range(0, len(cells), 3):
                row = cells[i:i + 3]
                rows.append("| " + " | ".join([label, row[0]["metric"].title()] + [v["printed"] for v in row]) + " |")
    elif held:
        rows = ["| Verdict |", "| --- |", "| HELD |"]
    else:
        rows = ["| Runtime A | Runtime B | Verdict |", "| --- | --- | --- |",
                f"| {arms[0]} | {arms[1]} | {verdict} |"]
    rows[:0] = [f"row_kind: {kind} ({audience}, {pair['basis']['regime']} requested)", ""]
    charging = [r for r in runs if r.data.get("device", {}).get("batteryState") == "charging"]
    if charging and not held:
        rows.extend(["", "* Battery state recorded as charging on " + ", ".join(sorted({r.arm for r in charging})) + "."])
    caps = [e for e in report["checks"]["capped"] if e["status"] == "PASS" and e["value"]["flag"] == "true"]
    if verdict == "OK" and caps:
        capped_arms = sorted({name for e in caps for name in e["arms"]})
        rows.extend(["", "* CPU clock cap counted on " + ", ".join(capped_arms) + "."])
    marks = [] if held else report["marks"]
    if marks:
        rows.append("")
        for m in marks:
            reason = " ".join(m["reason"].splitlines())
            rows.append(f"* Accepted UNWITNESSED:{m['slug']} on {m['arm']} — {reason} ({m['decided_by']})")
    builds = set()
    for r in runs:
        for s in (r.data.get("engineVersion"), r.data.get("conditions", {}).get("engineBuild")):
            if isinstance(s, str) and s:
                builds.add(s)
                for n in re.findall(r"\bb(\d+)\b", s):
                    builds.update((n, "b" + n))
    # Runtime names are literal identifiers, never quotable rates.
    labels = [("runtime", a, [r for r in runs if r.arm == a]) for a in arms] if verdict == "OK" else []
    for key, label, group in labels:
        for raw in re.findall(r"[0-9]+", label):
            values.append({"metric": key, "literal": label, "unit": "", "unrounded": raw,
                           "printed": raw, "function": "pair.table", "records": [r.reference() for r in group]})
    markdown = "\n".join(rows) + "\n"
    scopes = sorted({(slug, arm) for slug, entries in report["checks"].items()
                     for entry in entries if entry.get("accepted") for arm in entry["arms"]})
    prov = {"verdict": verdict, "row_kind": kind, "audience": pair["audience"], "arms": arms,
            "campaigns": report.get("campaigns", []), "findings": report.get("findings", []),
            "table_sha256": digest(markdown.encode()), "pair": {"file": path.name, "sha256": digest(path.read_bytes())},
            "records": report["records"], "marks": marks, "accepted_scopes": scopes, "builds": sorted(builds),
            "counted_caps": caps if verdict == "OK" else [],
            "rounding": "half up to two decimal places; unrounded values are exact fractions",
            "values": values}
    out.mkdir(parents=True, exist_ok=True)
    write_json(out / "provenance.json", prov)
    with atomic_write(out / "TABLE.md") as f:
        f.write(markdown)
    return verdict


def label_identifier(value):
    return (isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", value)
            and not MEASURE.fullmatch(value) and value.lower() not in RATIO_WORDS)


def omit_literal(text, literal):
    pattern = (r"(?<![\w.,:+×−-])" + re.escape(literal)
               + rf"(?!\w|[.,]\d|\s*(?:[%％×]|x\b|times\b|{RATE_UNIT}))")
    return re.sub(pattern, " ", text, flags=re.I)


def quote_check(text, provenance, allow, claim):
    if claim == "real-text" and provenance.get("row_kind") != "real-text":
        print("A real-text claim requires real-text provenance.")
        return 1
    allowed = set()
    if provenance["verdict"] == "OK":
        recorded = defaultdict(set)
        for record in provenance.get("records", []):
            recorded[record["runtime"]].add(record.get("model_sha256"))
        marks = provenance.get("marks", [])
        scopes = {(m["slug"], m["arm"]) for m in marks}
        expected = {tuple(s) for s in provenance.get("accepted_scopes", [])}
        if scopes != expected or len(marks) != len(expected):
            print("unusable acceptance: incomplete scope")
            return 1
        for mark in marks:
            why = mark_problem(mark, provenance.get("audience"), recorded)
            if why:
                print(f"unusable acceptance: {why}")
                return 1
        for entry in provenance.get("values", []):
            if entry["metric"] not in METRICS:
                continue
            if re.fullmatch(r"Sitting [1-9][0-9]*", entry.get("cohort", "")):
                text = omit_literal(text, entry["cohort"])
            unit = "x" if entry["unit"] == "x" else ""
            allowed.add((Fraction(printed(Fraction(entry["unrounded"]))), unit))
    for arm in provenance.get("arms", []):
        if label_identifier(arm):
            text = omit_literal(text, arm)
    integers = set()
    for item in allow:
        if DATE.fullmatch(item):
            dt.date.fromisoformat(item)
        elif (item not in ("1024", "256", "2048") and
              (item not in provenance.get("builds", []) or not (item.isdecimal() or label_identifier(item)))):
            raise ValueError("invalid allow-list entry")
        if item.isdecimal():
            integers.update((item, f"{int(item):,}"))
        else:
            text = omit_literal(text, item)
    bad = False
    for raw, value, unit in tokens(text):
        if not unit and raw in integers:
            continue
        if re.fullmatch(RATE_UNIT, unit, re.I):
            unit = ""
        if value is None or (value, unit) not in allowed:
            print(f"{'unparsed-number' if value is None else 'untraced'}: {raw}")
            bad = True
    if not bad:
        print("OK")
    return int(bad)


def table_directory(pair_path, out):
    return out or ROOT / "results/pairs" / pair_path.name.removesuffix(".pair.json")


def revoke_table(out):
    message = "| Verdict |\n| --- |\n| NO NUMBER (invalid-input) |\n"
    invalid = {"verdict": "NO NUMBER (invalid-input)", "values": [], "builds": [],
               "table_sha256": digest(message.encode())}
    for filename, content in (("provenance.json", json.dumps(invalid) + "\n"), ("TABLE.md", message)):
        dest = out / filename
        try:
            out.mkdir(parents=True, exist_ok=True)
            with atomic_write(dest) as f:
                f.write(content)
        except OSError:
            # Always attempt both files, even if one destination is unusable.
            try:
                dest.unlink(missing_ok=True)
            except OSError as cleanup_error:
                # A read-only directory can still contain writable regular files.
                try:
                    if not dest.is_file() or dest.is_symlink():
                        raise cleanup_error
                    with open(dest, "w", opener=lambda p, f: os.open(p, f | os.O_NOFOLLOW)) as f:
                        f.write(content)
                except OSError as e:
                    print(f"cannot revoke {filename}: {e}", file=sys.stderr)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="pair", description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    for cmd in ("check", "table"):
        p = sub.add_parser(cmd)
        p.add_argument("pair", type=Path)
        p.add_argument("campaign", type=Path, nargs="+")
        p.add_argument("--pins", type=Path, help="additional Android engine pin entries")
        if cmd == "check":
            p.add_argument("--json", type=Path)
        else:
            p.add_argument("--out", type=Path, help="default: results/pairs/<pair name>")
    q = sub.add_parser("quote-check")
    q.add_argument("text", type=Path)
    q.add_argument("provenance", type=Path)
    q.add_argument("--claim", choices=("real-text", "protocol"), default="protocol")
    q.add_argument("--allow", nargs="+", action="extend", default=[], metavar="LITERAL",
                   help="whole ISO dates, protocol token counts, or witnessed build names")
    argv = sys.argv[1:] if argv is None else argv
    try:
        args = parser.parse_args(argv)
    except SystemExit as e:
        if e.code and argv[:1] == ["table"]:
            # Even a usage error can target a directory containing a previous OK.
            target = argparse.ArgumentParser(add_help=False)
            target.add_argument("--out", type=Path, nargs="?")
            target.add_argument("--pins", nargs="?")
            target.add_argument("pair", type=Path, nargs="?")
            partial, _ = target.parse_known_args(argv[1:])
            if partial.out or partial.pair:
                revoke_table(table_directory(partial.pair, partial.out))
        raise
    try:
        if args.cmd == "quote-check":
            provenance = read_json(args.provenance)
            sibling = args.provenance.with_name("TABLE.md")
            if sibling.exists() and "table_sha256" in provenance:
                require(provenance["table_sha256"] == digest(sibling.read_text().encode()),
                        "TABLE.md does not match provenance")
            return quote_check(args.text.read_text(), provenance, args.allow, args.claim)
        pair = read_json(args.pair)
        validate(pair)
        if args.cmd == "table" and pair["held"]:
            out = table_directory(args.pair, args.out)
            report = {"verdict": "HELD", "records": [], "marks": [], "checks": {"capped": []}}
            print(table(pair, args.pair, [], report, out))
            return 1
        registry = read_json(ROOT / "android/engine-pins.json")
        if args.pins:
            for name, entries in read_json(args.pins).items():
                pins = registry.setdefault(name, {})
                for build, entry in entries.items():
                    require(build not in pins or entry == pins[build], f"conflicting pin: {name} {build}")
                    pins[build] = entry
        campaigns = list(dict.fromkeys(c.resolve() for c in args.campaign))
        audit = Audit()
        arms = [a["runtime"] for a in pair["arms"]]
        sittings = [load_runs(c, arms, i, audit, pair.get("ignore_runtimes", {}))
                    for i, c in enumerate(campaigns, 1)]
        report = check(pair, args.pair.parent, sittings, registry, audit)
        report.update(row_kind=row_kind(pair), campaigns=[{"sitting": i, "directory": c.name}
                                                          for i, c in enumerate(campaigns, 1)])
        if args.cmd == "table":
            out = table_directory(args.pair, args.out)
            verdict = table(pair, args.pair, sittings, report, out)
        else:
            verdict = "HELD" if pair["held"] else report["verdict"]
            if args.json:
                payload = dict(report, verdict=verdict)
                if verdict != "OK":
                    payload["diagnostic_not_quotable"] = {k: payload.pop(k) for k in ("checks", "records")}
                    payload["values"] = []
                write_json(args.json, payload)
        print(verdict)
        for finding in report["findings"]:
            print(finding)
        for entry in report["checks"]["regime-mixed"]:
            if entry["field"] == "regime per run" and entry["status"] == "MISMATCH":
                print("MISMATCH:regime-mixed", json.dumps({
                    arm: [regime for _, regime in runs] for arm, runs in entry["value"].items()}))
        for entry in report["checks"]["bits-unmatched"]:
            if (entry["status"] != "PASS" and entry["field"].startswith("declared tensor group ")
                    and safe_decision_text(entry["field"])):
                print(f"{entry['status']}:bits-unmatched {entry['field']}")
        for mark in report["marks"]:
            print(f"accepted UNWITNESSED:{mark['slug']} on {mark['arm']}: {mark['reason']} ({mark['decided_by']})")
        for message in report["ignored"]:
            print(message)
        return int(verdict != "OK")
    except (OSError, ValueError, KeyError, TypeError, ArithmeticError, AttributeError) as e:
        # Reusing an output directory for a bad campaign must revoke its old row.
        invalid = {"verdict": "NO NUMBER (invalid-input)", "error": str(e), "values": [], "builds": []}
        if args.cmd == "table":
            revoke_table(table_directory(args.pair, args.out))
        elif args.cmd == "check" and args.json:
            write_json(args.json, invalid)
        print(f"NO NUMBER (invalid-input): {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""Check a two-arm comparison against its records and write a traceable table.

Paths in the report are relative to the campaign. JSONL records also have a
line number. A missing witness and a contrary witness are separate findings,
even within a single rule. --pins adds entries in android/engine-pins.json
format. Plan binds release freshness to a dated upstream snapshot.

The Android reservation witness is conditions.deviceReservation.{startedAt,endedAt}.
device.serialSha256 is compared with the SHA-256 of the planned serial, or of
the environment key in the definition. A raw device.serial is not a witness.
model.bytes and model.bits describe the captured file. A bits manifest
relative to the pair file can supply {model_sha256, groups, source} if its
bytes match manifest_sha256. Score files carry {model_sha256, yardstick,
score, n}. basis.noise is the A-vs-A spread per metric with its pinned source
file; a ratio inside it is printed "(within noise)" and quote-check refuses a
draft that states a difference there. A llama-bench record's context is P + D
(its per-test cache), checked against the basis context, not equal to it.
See pairs/README.md for capture bindings and acceptance scope.
"""
from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import hashlib
import json
import os
import re
import shlex
import socket
import stat
import statistics
import subprocess
import sys
import tempfile
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction
from pathlib import Path

import release_watch
import validate_cells
from bench_common import other_pass
from build_summary import cpu_cap_drop_of, cpu_cap_of
import cell_gate
from render_leaderboard import shallow_cap
import run_flags
import stored_reply

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "android/bench"))
from parsers import (DEVICE_BACKEND, LLAMA_BENCH_CONTEXT_BASIS, litert_gpu_accelerator, litert_native_counts,
                     llama_backend_registered, llama_backend_lines, llama_bench_counted, parse_litert_iterations,
                     parse_llama_cli)

METRICS = {"prefill": "promptTokensPerSecond", "decode": "decodeTokensPerSecond"}
# basis.noise: the A-vs-A spread on the same device (the same build on both arms), one percentage per
# metric in METRICS, and the pinned file it was read from (relative to the pair). check_noise.
NOISE_KEYS = ("decode_pct", "prefill_pct", "source", "sha256")
NOISE_PCT = {metric: metric + "_pct" for metric in METRICS}
# check_protocol's context rule for a llama-bench record, in the report's field names.
LLAMA_BENCH_CACHE_RULE = "llama-bench sizes its cache per test: P + D"
# run_cell.py WARM_ITERATIONS: --regime warm = a warmup iteration, then the measured one.
WARM_ITERATIONS = 2
THERMAL_STATES = {"nominal", "fair", "serious", "critical", "light", "moderate", "severe", "emergency", "shutdown"}
BATTERY_STATES = {"charging", "unplugged", "full"}
SHA = re.compile(r"[0-9a-f]{64}")
INPUT_ERRORS = (OSError, ValueError, KeyError, TypeError, ArithmeticError, AttributeError, RecursionError)


FETCH_ERRORS = INPUT_ERRORS + (subprocess.SubprocessError,)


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


def digest(data):
    return hashlib.sha256(data).hexdigest()


def evidence_digest(document):
    payload = {k: v for k, v in document.items() if k != "evidence_sha256"}
    return digest(json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str,
                             allow_nan=False).encode())


def verify_decision(document, checks, marks, audience, hashes):
    """Derive approval from the individual findings and their exact waiver scopes."""
    decisions = {(mark["slug"], mark["arm"]) for mark in marks}
    for mark in marks:
        problem = mark_problem(mark, audience, hashes)
        require(not problem, f"unusable acceptance: {problem}")
    findings, blocked, used = set(), set(), set()
    require(checks, "missing approval checks")
    for slug, entries in checks.items():
        for entry in entries:
            status = entry["status"]
            require(status in ("PASS", "N/A", "MISMATCH", "UNWITNESSED"), "invalid finding status")
            if status != "PASS":
                finding = f"{status}:{slug}"
                findings.add(finding)
                if status == "UNWITNESSED" and not entry.get("required") and entry.get("accepted"):
                    keys = {(slug, rt) for rt in entry["arms"]}
                    require(keys and keys <= decisions, "unusable acceptance: incomplete scope")
                    used.update(keys)
                elif status != "N/A":
                    blocked.add(finding)
    require(used == decisions and len(used) == len(marks), "unusable acceptance: incomplete scope")
    require(sorted(findings) == document["findings"] and sorted(blocked) == document["blocked"],
            "findings contradict approval")
    expected = "NO NUMBER (" + ", ".join(sorted(blocked)) + ")" if blocked else "OK"
    require(document["verdict"] == expected, "findings contradict verdict")


def resolved_path(path):
    path = Path(path)
    try:
        # Newer pathlib treats a loop as an unresolved suffix in non-strict mode.
        try:
            return path.resolve(strict=True)
        except FileNotFoundError:
            return path.resolve()
    except (OSError, RuntimeError) as error:
        raise ValueError(f"cannot resolve {path}: {error}") from error


def relative_path(path, directory):
    return os.path.relpath(resolved_path(path), resolved_path(directory))


def source_reference(path, directory):
    # Resolve directory aliases while keeping the basename the runner opens.
    return str(Path(relative_path(path.parent, directory)) / path.name)


def same_path(left, right):
    left, right = resolved_path(left), resolved_path(right)
    if left.exists() and right.exists():
        return left.samefile(right)
    return str(left).casefold() == str(right).casefold()


def distinct_paths(paths):
    result = []
    for path in paths:
        if not any(same_path(path, other) for other in result):
            result.append(path)
    return result


def validate_plan(plan, plan_path, pair, path, pair_sha, registry=None, lock=None):
    require(plan.get("verdict") == "OK" and not pair["held"], "plan verdict is not OK")
    require(plan["pair_id"].casefold() == pair_id(path).casefold() and plan["pair_sha256"] == pair_sha,
            "different plan definition")
    require(same_path(plan_path.parent / plan["definition_file"], path), "different plan definition path")
    require_complete(plan_path.parent, "plan.json")
    require(same_path(plan_path, plan_path.parent / "plan.json"), "different plan file")
    require(path.samefile(report_marker(plan_path.parent)["definition_realpath"]),
            "different plan definition path")
    require(identifier(plan.get("device_serial")), "missing planned device serial")
    names = {a["runtime"] for a in pair["arms"]}
    require(set(plan["resolved"]) == names, "different plan arm set")
    hashes = {a["runtime"]: {a["file"]["sha256"]} for a in pair["arms"]}
    verify_decision(plan, plan["checks"], plan["marks"], pair["audience"], hashes)
    require(all(mark in pair.get("accepted", []) for mark in plan["marks"]), "unknown plan waiver")
    require(evidence_digest(plan) == plan["evidence_sha256"], "edited plan")
    max_age = pair["basis"].get("upstream_max_age_h", 24)
    if pair["audience"] != "internal":
        stamp = instant(plan["created_at"])
        require(stamp and 0 <= (dt.datetime.now(dt.timezone.utc) - stamp).total_seconds() <= max_age * 3600,
                "plan outside allowed age")
    require(plan["snapshot_file"] == SNAPSHOT, "plan needs a snapshot in its home")
    snapshot = home_snapshot(plan_path.parent, path)
    require(snapshot.sha256 == plan["upstream_sha256"], "upstream snapshot changed")
    verify_files(plan_path.parent, plan["evidence_files"])
    for arm in pair["arms"]:
        rt = arm["runtime"]
        pin = plan["resolved"][rt]
        require(pin["policy"] == arm["version"] and pin["file"] == arm["file"]["name"]
                and pin["model_sha256"] == arm["file"]["sha256"], "different resolved model or policy")
        observation = snapshot.observations.get(rt)
        observed_tag = observation.get("tag") if isinstance(observation, dict) else None
        require(pin["upstream_tag"] == observed_tag, "different resolved observation")
        if registry is not None:
            current = current_build(arm, registry, lock, platform_of(pair))
            allowed = {current}
            if arm["version"] == "newest-release" and observed_tag and current:
                allowed.add(variant_build(current, observed_tag))
            require(pin["build"] in allowed, "different resolved build variant")
            expected = resolve(arm, pin["build"], registry, lock, pair)
            require(all(pin[k] == v for k, v in expected.items()), "resolved build differs from registry")
        state, reason = freshness(pin, observation, max_age)
        require(state == pin["state"] and state != "version-stale", reason or "resolved release changed")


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

    keys(pair, "arms basis device accuracy bits audience held held_reason reservation_held_until accepted ignore_runtimes reference".split())
    arms, b = pair["arms"], pair["basis"]
    names = [arm["runtime"] for arm in arms]
    keys(b, ("prefill_tokens decode_tokens context_tokens input sampler chat_template thinking regime runs "
             "order cooldown_s max_gap_s max_spread_pct sitting_tolerance_pct upstream_max_age_h noise").split())
    keys(b["input"], ("kind", "file", "sha256"))
    if b.get("noise") is not None:
        # Only the shape is a definition error. Unusable spreads or an unpinned file are a required
        # UNWITNESSED:noise-unwitnessed finding (check_noise), as unusable score files are findings.
        keys(b["noise"], NOISE_KEYS)
    keys(pair["device"], ("modelIdentifier", "serial_key", "platform"))
    for arm in arms:
        keys(arm, ("runtime", "file", "backend", "version", "build", "model_id", "reference_sha256", "channel"))
        keys(arm["file"], ("name", "bytes", "sha256", "path_key"))
        if isinstance(arm["version"], dict):
            keys(arm["version"], ("fixed", "why"))
    if pair.get("reference") is not None:
        ref = pair["reference"]
        keys(ref, ("what", "url_or_id", "sha256"))
        require(identifier(ref.get("what")) and identifier(ref.get("url_or_id"))
                and SHA.fullmatch(ref.get("sha256", "")), "invalid reference")
    max_age = b.get("upstream_max_age_h", 24)
    require(number(max_age) and max_age > 0, "invalid upstream_max_age_h")
    require(platform_of(pair) in ("android", "mac", "ios"), "unsupported matrix platform")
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
    require(pair["audience"] in ("shared", "public", "internal"), "unknown audience")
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
        require(a.get("channel", "stable") in ("stable", "nightly"), "invalid release channel")
        require(label_identifier(a["runtime"]), "invalid runtime label")
        if isinstance(v, dict):
            require(safe_version(v["fixed"]), "invalid fixed release label")
            require(safe_prose(v["why"], [v["fixed"]]), "unsafe fixed-version reason")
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
    reply_flags: tuple = ()     # what its stored reply says (stored_reply.flags)

    @property
    def arm(self):
        return self.data["runtime"]

    def reference(self):
        path, sep, line = self.path.rpartition("#")
        if sep and path.endswith(".jsonl") and line.isdecimal():
            return {"sitting": self.sitting, "path": path, "line": int(line),
                    "sha256": self.file_sha256, "record_sha256": self.sha256}
        return {"sitting": self.sitting, "path": self.path, "sha256": self.sha256}


def capture_paths(campaign):
    def fail(error):
        raise error

    def included(name):
        return "flagged" not in name and ".attempt" not in name

    for folder, dirs, files in os.walk(campaign, onerror=fail):
        dirs[:] = sorted(d for d in dirs if included(d))
        directory = Path(folder)
        entries = {}
        home = next((d for d in (directory, *directory.parents) if (d / OWNERSHIP).exists()), directory)
        try:
            entries = inventory(home)
        except INPUT_ERRORS as error:
            print(f"NOTE: {directory}: {error}")
        for name in sorted(files):
            if included(name) and Path(name).suffix in (".json", ".jsonl"):
                path = directory / name
                if owned_hash(path, entries.get(receipt_name(path, entries, home))):
                    continue
                yield path


def load_runs(campaign, arms, sitting, audit, ignored):
    require(campaign.is_dir(), f"missing campaign {campaign}")
    runs = []
    captures = audit.campaign_files[campaign] = {}
    for path in sorted(capture_paths(campaign)):
        data = path.read_bytes()
        lines = path.suffix == ".jsonl"
        file_sha = digest(data)
        captures[path.relative_to(campaign).as_posix()] = file_sha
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
            log = path.parent / (log_ref or path.with_suffix(".log").name)
            if log_ref and not log.is_file():
                # Older imported records may name a repo-relative raw log.
                prefix = f"results/raw/{campaign.name}/"
                if log_ref.startswith(prefix):
                    log = campaign / log_ref[len(prefix):]
                elif Path(log_ref).name == log_ref and (campaign / log_ref).is_file():
                    log = campaign / log_ref
            require(log.resolve().is_relative_to(campaign.resolve()), f"{rel}: raw log outside campaign")
            log_data = log.read_bytes() if log.is_file() else b""
            audit.witness(path, file_sha)
            if log.is_file():
                audit.witness(log, digest(log_data))
            log_text = log_data.decode(errors="replace")
            counted = llama_bench_counted(r, log_text or None)
            if counted:  # the repetition the summary counts, never the mean of five (same-pass-rule)
                r.setdefault("metrics", {}).update({field: Decimal(str(counted[metric]))
                                                    for metric, field in METRICS.items() if counted[metric] is not None})
            runs.append(Run(r, rel, digest(raw) if lines else file_sha, log_text,
                            log.resolve().relative_to(campaign.resolve()).as_posix(), digest(log_data) if log_data else "",
                            sitting, file_sha, tuple(stored_reply.flags(str(path), r))))
    return runs


@dataclass
class PlanArm:
    arm: str
    data: dict


class Audit:
    def __init__(self):
        self.checks = defaultdict(list)
        self.files = {}
        self.campaign_files = {}

    def witness(self, path, sha):
        source = path.parent.resolve() / path.name
        prior = self.files.setdefault((source, path.resolve()), sha)
        require(prior == sha, f"MISMATCH:evidence-changed {path}")

    def receipts(self, directory):
        receipts = []
        for (source, path), sha in sorted(self.files.items()):
            receipt = {"path": relative_path(path, directory), "sha256": sha}
            if source != path:
                receipt["source"] = source_reference(source, directory)
            receipts.append(receipt)
        return receipts

    def add(self, slug, runs, field, value, expected, ok, *, log=False, required=False):
        if isinstance(runs, (Run, PlanArm)):
            runs = [runs]
        status = "UNWITNESSED" if ok is None else "PASS" if ok else "MISMATCH"
        entry = {"records": [r.path for r in runs if isinstance(r, Run)],
                 "sittings": [r.sitting for r in runs if isinstance(r, Run)],
                 "arms": sorted({r.arm for r in runs}), "field": field, "value": value,
                 "expected": expected, "status": status}
        if log:
            entry["logs"] = [r.log_path for r in runs]
        if required:
            entry["required"] = True
        self.checks[slug].append(entry)

    def inapplicable(self, slug, run, field):
        self.checks[slug].append({"records": [run.path] if isinstance(run, Run) else [],
                                  "sittings": [run.sitting] if isinstance(run, Run) else [],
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
    # llama-bench takes no context size: it sizes its KV cache per test as n_prompt + n_gen + n_depth,
    # and run_cell.py records that value with conditions.contextTokensBasis = LLAMA_BENCH_CONTEXT_BASIS
    # (run_cell.py llama_bench_context: P + D for the two-launch native-benchmark-<P>x<D> run, whose
    # decode launch is -p 0 -n D -d P). It can never equal basis.context_tokens (the basis' fixed
    # context, which LiteRT-LM honors with --max_num_tokens), so for such a record the rule is: the recorded
    # value is P + D, and P + D fits in basis.context_tokens. The field names say so in the report and
    # table() discloses the smaller cache. Every other record keeps the exact equality.
    llama_bench = (family(arm) == "llama.cpp" and basis["input"]["kind"] == "synthetic"
                   and c.get("contextTokensBasis") == LLAMA_BENCH_CONTEXT_BASIS)
    for key, value in contexts or [("conditions.contextTokens", None)]:
        if llama_bench:
            eq("context-off", run, f"{key} ({LLAMA_BENCH_CACHE_RULE})", value, pre + dec)
        else:
            eq("context-off", run, key, value, basis["context_tokens"])
    if llama_bench:
        audit.add("context-off", run, f"P + D within basis.context_tokens ({LLAMA_BENCH_CACHE_RULE})",
                  pre + dec, {"at_most": basis["context_tokens"]}, pre + dec <= basis["context_tokens"])
        counted = llama_bench_counted(r, run.log or None)
        if counted:  # load_runs took the rates from there; a mean or a first repetition alone is not it (same-pass-rule)
            audit.add("regime-mixed", run, "the repetition its rates are", counted["pass"], "the one that counts",
                      None if other_pass(counted["pass"]) else True, log=True)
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
        if basis["regime"] == "warm" and basis["input"]["kind"] == "synthetic":
            # metrics.coldRun false is the runner's word (check_conditions). The warm native-benchmark
            # form (run_cell.py --regime warm) leaves its own witness: one process, two BenchmarkInfo
            # blocks (the warmup and the measured iteration; the Aggregated block is cut) and
            # conditions.regime "warm". The counts above read the last block, the measured one.
            iterations = len(parse_litert_iterations(run.log))
            eq("regime-mixed", run, "BenchmarkInfo iterations (warmup, measured)", iterations or None,
               WARM_ITERATIONS, log=True)
            eq("regime-mixed", run, "conditions.regime", c.get("regime"), "warm")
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
    if (arm.get("planned_model_id") and r.get("provenance", {}).get("harness") == "android/bench/run_cell.py"):
        mid = arm["planned_model_id"]
        eq("plan-off", run, "model.id", model.get("id"), mid, required=True)
        captured_name = mid.replace("/", "_") + "_" + arm["file"]["name"]
        arm = dict(arm, file=dict(arm["file"], name=captured_name))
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
    serial = dev.get("serialSha256")
    # Only a digest is shown or compared, so a raw serial never reaches a report.
    serial = serial if isinstance(serial, str) and SHA.fullmatch(serial) else None
    wanted = pair.get("planned_serial") or os.environ.get(pair["device"]["serial_key"])
    audit.add("device-off", run, "device.serialSha256 / " + pair["device"]["serial_key"],
              serial, "resolved serial (SHA-256)",
              serial == digest(wanted.encode()) if serial and not missing(wanted) else None,
              required="planned_serial" in pair)
    if "planned_serial" in pair or not missing(m.get("firstEver")):
        eq("regime-mixed", run, "metrics.firstEver", m.get("firstEver"), False,
           required="planned_serial" in pair)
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
    pools = shallow_cap({"runtime": run.arm, "platform": platform_of(pair), "task": r.get("task"), "engine_version": r.get("engineVersion"),
                         "cpu_capped": flag, "cpu_cap_drop_pct": drop})
    audit.add("capped", run, "CPU clock ceilings", {"flag": flag, "MHz": clocks, "drop_pct": drop},
              "pools under cpu-cap-rule", (flag == "false" or pools) if flag and drop else None)
    # the exit code has its own line below, and token counts the record holds without a flag are tokens-off
    ended = [name for name in run_flags.flags_of(r) if not run_flags.counts(name)
             and (c.get("exitCode") is None or name != f"engine-exit-{c['exitCode']}")
             and (name in flags or name not in run_flags.COUNT_FLAGS)]
    ended += stored_reply.why(run.reply_flags) + run_flags.parts_words([run_flags.flags_of(r)])
    # Stricter than the tables, which keep an order where every engine repeats itself: a ratio is quoted alone, without the
    # words that stand beside a number there. The number of another build's CPU library is in no comparison at all
    audit.add("failed-run", run, "flags that end the run (run_flags.py), and what speaks against its reply", ended, [], not ended)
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


def pinned_json(spec, path_key, hash_key, directory, audit):
    path, expected = spec.get(path_key), spec.get(hash_key)
    if not isinstance(path, str) or not path or not isinstance(expected, str) or not SHA.fullmatch(expected):
        return None
    try:
        raw = (directory / path).read_bytes()
        if digest(raw) == expected:
            obj = decode_json(raw)
            if isinstance(obj, dict):
                audit.witness(directory / path, expected)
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
        manifest = pinned_json(spec, "manifest", "manifest_sha256", directory, audit)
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


def score_file(spec, directory, audit):
    obj = pinned_json(spec, "path", "sha256", directory, audit)
    if obj is None:
        return None
    score, n, yardstick, sha = (obj.get(k) for k in ("score", "n", "yardstick", "model_sha256"))
    if (type(score) is int and type(n) is int and n > 0 and 0 <= score <= n and
            isinstance(yardstick, str) and not missing(yardstick) and isinstance(sha, str) and SHA.fullmatch(sha)):
        return obj
    return None


def check_accuracy(audit, groups, accuracy, directory, *, planning=False):
    ref_spec = accuracy.get("reference") or {}
    reference = score_file(ref_spec, directory, audit)
    limit = accuracy.get("max_loss")
    all_runs = [r for group in groups.values() for r in group]
    valid_limit = type(limit) is int and limit >= 0
    audit.add("accuracy-limit", all_runs, "accuracy.max_loss", limit, "nonnegative loss limit",
              True if valid_limit else None)
    cohorts = {"yardstick": set(), "n": set()}
    for name, runs in groups.items():
        spec = (accuracy.get("arms") or {}).get(name) or {}
        arm_score = score_file(spec, directory, audit)
        for r in runs:
            actual = r.data.get("accuracy", {})
            # The unquantized reference is a different model. Its identity must
            # come from the capture, just as the arm score is bound to model.sha256.
            ref_sha = (reference or {}).get("model_sha256") if planning else actual.get("reference_model_sha256")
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
            for key in (() if planning else ("yardstick", "score", "n")):
                value = actual.get(key)
                valid = identifier(value) if key == "yardstick" else type(value) is int
                audit.equal("accuracy-apart" if valid else "accuracy-missing",
                            r, "accuracy." + key, value if valid else None, arm_score[key])
            if (ref_ok and valid_limit and reference["n"] == arm_score["n"]
                    and reference["yardstick"] == arm_score["yardstick"]):
                loss = reference["score"] - arm_score["score"]
                audit.add("accuracy-limit" if planning else "accuracy-apart", r, "reference score minus arm score", loss, limit, loss <= limit)
    if cohorts["yardstick"] and identifier(accuracy.get("yardstick")):
        cohorts["yardstick"].add(accuracy["yardstick"])
    for key, witnessed in cohorts.items():
        if witnessed:
            audit.add("accuracy-apart", all_runs, "score file " + key, sorted(witnessed),
                      "same across scores", len(witnessed) == 1)


def check_noise(audit, pair, directory, subjects):
    """basis.noise, the rule: measure alternately, know the noise, state only differences
    larger than it. The A-vs-A spread is the width a ratio must leave before it says anything.
    A shared or public row without it gets no number (a required UNWITNESSED:noise-missing); an
    internal row may go without. A declared noise needs both spreads above zero and its source
    file pinned by sha256, as score files are (pinned_json's rule), else a required
    UNWITNESSED:noise-unwitnessed. Returns {metric: Fraction percent} for table(), or None."""
    noise = pair["basis"].get("noise")
    if noise is None:
        if pair["audience"] != "internal":
            audit.add("noise-missing", subjects, "basis.noise", None,
                      "A-vs-A spread on this device (decode_pct, prefill_pct, source, sha256)", None, required=True)
        return None
    widths = {metric: noise.get(key) for metric, key in NOISE_PCT.items()}
    positive = all(number(v) and v > 0 for v in widths.values())
    path, sha = noise.get("source"), noise.get("sha256")
    pinned = False
    if isinstance(path, str) and path and isinstance(sha, str) and SHA.fullmatch(sha):
        try:
            pinned = digest((directory / path).read_bytes()) == sha
        except (OSError, ValueError):  # a missing file, or a path the OS refuses (a NUL byte)
            pinned = False
        if pinned:
            audit.witness(directory / path, sha)
    audit.add("noise-unwitnessed", subjects, "basis.noise",
              {"decode_pct": widths["decode"], "prefill_pct": widths["prefill"], "source": path, "sha256": sha},
              "positive spreads and a source file with this sha256", True if positive and pinned else None,
              required=True)
    return {metric: Fraction(str(v)) for metric, v in widths.items()} if positive and pinned else None


def safe_decision_text(text):
    if not isinstance(text, str) or not text.strip():
        return False
    # Only complete, valid calendar dates may contain digits in free text.
    for match in DATE.finditer(text):
        try:
            dt.date.fromisoformat(match[0])
        except ValueError:
            return False
    prose = DATE.sub("", text)
    number_word = (r"\b(?:zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|"
                   r"(?:thir|four|fif|six|seven|eigh|nine)teen|twenty|thirty|forty|fifty|sixty|"
                   r"seventy|eighty|ninety|hundred|thousand|million|billion|trillion)\b")
    ratio = re.search(r"\b(?:twice|double|half|triple|percent|x[- ]times)\b", prose, re.I)
    comparison = re.search(r"\b(?:faster|slower|times|fold)\b", prose, re.I) and re.search(number_word, prose, re.I)
    return not ratio and not comparison and not any(c.isnumeric() for c in prose)


def safe_prose(text, versions=()):
    if not isinstance(text, str) or not text.strip() or any(c in text for c in "\r\n|"):
        return False
    for tag in versions:
        if safe_version(tag):
            text = omit_literal(text, tag, exact=True).strip()
    return safe_decision_text(text or "release") and not list(tokens(DATE.sub(" ", text)))


def safe_version(value):
    return isinstance(value, str) and (tag_order(release_tag(value)) is not None or
                                       re.fullmatch(r"[0-9]+(?:\.[0-9]+)+", value) is not None or
                                       label_identifier(value) and safe_decision_text(value))


def mark_problem(mark, audience, arm_hashes):
    if not all(safe_decision_text(mark.get(k)) for k in ("reason", "decided_by")):
        return "unsafe decision text"
    expiry = mark.get("expires")
    if not isinstance(expiry, str) or not DATE.fullmatch(expiry):
        return "invalid expiry"
    if dt.date.fromisoformat(expiry) < dt.date.today():
        return "expired"
    if audience not in ("internal", "public", "shared") or mark.get("audience") != audience:
        return "different audience"
    sha = mark.get("file_sha256")
    if not isinstance(sha, str) or not SHA.fullmatch(sha) or arm_hashes.get(mark.get("arm")) != {sha}:
        return "different or unwitnessed model file SHA-256"
    return None


def apply_decisions(pair, audit, runs, witnessed=None):
    declared = {arm["runtime"]: arm["file"]["sha256"] for arm in pair["arms"]}
    recorded = witnessed
    if recorded is None:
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
        reservations = []
        for r in sitting:
            reservation = r.data.get("conditions", {}).get("deviceReservation") or {}
            lo, hi = instant(reservation.get("startedAt")), instant(reservation.get("endedAt"))
            if lo and hi:
                reservations.append((lo, hi, reservation.get("id"), r))
        for lo, hi, identifier, r in reservations:
            for other_lo, other_hi, other_id, other in previous:
                if (identifier and identifier == other_id) or (lo < other_hi and other_lo < hi):
                    audit.add("not-one-sitting", [other, r], "device reservations across campaigns",
                              [other.data["conditions"]["deviceReservation"], r.data["conditions"]["deviceReservation"]],
                              "distinct sittings", False)
                    break
        previous.extend(reservations)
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
            audit.witness(path, sha)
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
    check_noise(audit, pair, directory, [r for runs in sittings for r in runs])
    compare_sittings(audit, sittings, pair)
    return dict(apply_decisions(pair, audit, [r for runs in sittings for r in runs]), checks=audit.checks,
                records=[dict(r.reference(), runtime=r.arm, model_sha256=r.data.get("model", {}).get("sha256"),
                              log=r.log_path, log_sha256=r.log_sha256)
                         for sitting in sittings for r in sitting])


def printed(value):
    """Two decimal places, round half up, from an exact nonnegative fraction."""
    hundredths = int(value * 100 + Fraction(1, 2))
    return f"{hundredths // 100}.{hundredths % 100:02d}"


WITHIN_NOISE = " (within noise)"


def noise_widths(pair):
    """basis.noise as {metric: Fraction percent}, None when the pair declares none. table() reads it
    only for an OK row, where check_noise has already required both spreads and the pinned file."""
    noise = pair["basis"].get("noise")
    return None if noise is None else {metric: Fraction(str(noise[key])) for metric, key in NOISE_PCT.items()}


def ratio_printed(entry):
    """The printed A/B cell: two decimals, x, and the within-noise mark when the ratio is inside it."""
    return printed(Fraction(entry["unrounded"])) + "x" + (WITHIN_NOISE if entry.get("within_noise") else "")


def table_values(runs, arms, noise=None):
    """arm_row selects regimes and filters trials. Here admission applies to the
    entire declared pair and its exact record set, including explicit waivers.
    Fraction preserves JSON decimal inputs through the median and division.
    noise = noise_widths(pair): an A/B ratio whose distance from 1, in percent, is at most that
    metric's A-vs-A spread is within noise (equality counts as within: no difference larger than
    the noise was measured). The entry says within_noise true or false; null when no noise was
    declared (an internal row only, check_noise)."""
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
        entry = {"metric": metric, "arm": "A/B", "unit": "x", "unrounded": str(ratio),
                 "records": [r.reference() for r in runs], "function": "pair.table_values",
                 "within_noise": None if noise is None else abs(ratio - 1) * 100 <= noise[metric]}
        if noise is not None:
            entry["noise_pct"] = str(noise[metric])
        entry["printed"] = ratio_printed(entry)
        result.append(entry)
    return result


# Consume a whole numeric expression before classifying it. Otherwise both
# halves of an unsupported expression could independently match allowed values.
NUMBER = r"[+\-−]?(?:(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]+)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?"
RATIO_WORDS = {"twice": 2, "double": 2, "triple": 3, "half": Fraction(1, 2)}
RATE_UNIT = r"(?:tok(?:en)?s?|t)\s*(?:/\s*|\s+per\s+)s(?:ec(?:ond)?s?)?\b"
EXPRESSION = re.compile(
    r"\b(?:twice|half|double|triple)\b|"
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


def table(pair, path, sittings, report, out, validate_only=False):
    held = pair["held"]
    runs = [r for sitting in sittings for r in sitting]
    arms = [a["runtime"] for a in pair["arms"]]
    verdict = "HELD" if held else report["verdict"]
    values = []
    kind = row_kind(pair)
    audience = pair["audience"]
    if audience == "internal" and len(sittings) == 1:
        audience += ", one sitting"
    noise = noise_widths(pair) if verdict == "OK" else None
    if verdict == "OK":
        rows = [f"| Sitting | Metric | A ({arms[0]}), tok/s | B ({arms[1]}), tok/s | A/B |",
                "| --- | --- | ---: | ---: | ---: |"]
        cohorts = [(f"Sitting {i}", sitting) for i, sitting in enumerate(sittings, 1)] if len(sittings) > 1 else []
        for label, cohort in [*cohorts, ("Pooled", runs)]:
            cells = table_values(cohort, arms, noise)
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
    labels = recorded_labels(arms, runs) if verdict == "OK" else {}
    if not held:
        label_rows = []
        for arm in pair["arms"]:
            rt = arm["runtime"]
            label = labels.get(rt, {})
            if label:
                version = label.get("version")
                require(version is None or safe_version(version), "unsafe record version label")
                filename = label.get("file")
                basename = arm["file"]["name"]
                model_id = (report.get("resolved", {}).get(rt) or {}).get("model_id")
                allowed_names = {basename}
                if model_id:
                    allowed_names.add(model_id.replace("/", "_") + "_" + basename)
                require(filename is None or (file_label(filename) and filename in allowed_names),
                        "unsafe record file label")
                shown_file = file_span(filename) if filename else "unwitnessed"
                label_rows.append(f"| {rt} | {label.get('version', 'unwitnessed')} | {shown_file} |")
            if verdict == "OK" and isinstance(arm["version"], dict):
                rows.append(f"* {rt} fixed: {arm['version']['why']}")
            if report.get("resolved", {}).get(rt, {}).get("state") == "asset-pending":
                rows.append(f"* {rt}: tag seen, artifact pending; using previous pin.")
        if label_rows:
            rows.extend(["", "| Runtime | Version | File |", "| --- | --- | --- |", *label_rows])
        for item in report.get("stale", []):
            rows.append(f"* STALE: {item['runtime']} shows {item['shown']}; newest is {item['newest']}.")
    charging = [r for r in runs if r.data.get("device", {}).get("batteryState") == "charging"]
    if charging and not held:
        rows.extend(["", "* Battery state recorded as charging on " + ", ".join(sorted({r.arm for r in charging})) + "."])
    caps = [e for e in report["checks"]["capped"] if e["status"] == "PASS" and e["value"]["flag"] == "true"]
    if verdict == "OK" and caps:
        capped_arms = sorted({name for e in caps for name in e["arms"]})
        rows.extend(["", "* CPU clock cap counted on " + ", ".join(capped_arms) + "."])
    # check_protocol's llama-bench context rule passed an arm whose cache was P + D, not the basis
    # context: the table says so in words (no digits, so the table stays quotable as a whole) and the
    # provenance carries the numbers (context_disclosure).
    context_disclosure = []
    if not held:
        for rt in arms:
            recorded = sorted({r.data.get("conditions", {}).get("contextTokens") for r in runs if r.arm == rt
                               and r.data.get("conditions", {}).get("contextTokensBasis") == LLAMA_BENCH_CONTEXT_BASIS},
                              key=str)
            if recorded:
                context_disclosure.append({
                    "arm": rt, "rule": LLAMA_BENCH_CACHE_RULE, "recorded_context_tokens": recorded,
                    "prefill_plus_decode": pair["basis"]["prefill_tokens"] + pair["basis"]["decode_tokens"],
                    "basis_context_tokens": pair["basis"]["context_tokens"]})
                rows.extend(["", f"* {rt} ran llama-bench, which sizes its cache per test: prefill plus decode "
                                 "tokens (P + D), not the basis context the other arm was given."])
    if noise is not None:
        rows.extend(["", "* A ratio within the A-vs-A noise measured on this device is marked (within noise): "
                         "it states no difference."])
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
    runtime_labels = [("runtime", a, [r for r in runs if r.arm == a]) for a in arms] if verdict == "OK" else []
    for key, label, group in runtime_labels:
        for raw in re.findall(r"[0-9]+", label):
            values.append({"metric": key, "literal": label, "unit": "", "unrounded": raw,
                           "printed": raw, "function": "pair.table", "records": [r.reference() for r in group]})
    markdown = "\n".join(rows) + "\n"
    scopes = sorted({(slug, arm) for slug, entries in report["checks"].items()
                     for entry in entries if entry.get("accepted") for arm in entry["arms"]})
    ident = pair_id(path)
    require(file_hash(path) == report["pair_sha256"], "definition changed during table audit")
    for entry in values:
        if entry["metric"] in METRICS:
            ratio = entry["arm"] == "A/B"
            entry["key"] = {"pair": ident, "arm": arms[0] if ratio else entry["arm"],
                            "metric": ("ratio." if ratio else "") + entry["metric"]}
    literals = [{"pair": ident, "arm": rt, "metric": k, "text": v}
                for rt, label in labels.items() for k, v in label.items()]
    checks = {slug: [{k: entry[k] for k in ("status", "arms", "accepted", "required") if k in entry}
                     for entry in entries] for slug, entries in report["checks"].items()}
    prov = {"checks": checks, "evidence_files": report.get("evidence_files", []), "blocked": report.get("blocked", []), "literals": literals,
            "definition_file": relative_path(path, out), "verdict": verdict, "row_kind": kind,
            "audience": pair["audience"], "arms": arms,
            "campaigns": report.get("campaigns", []), "findings": report.get("findings", []),
            "table_sha256": digest(markdown.encode()), "pair": {"file": path.name, "sha256": report["pair_sha256"]},
            "records": report["records"], "marks": marks, "accepted_scopes": scopes, "builds": sorted(builds),
            "counted_caps": caps if verdict == "OK" else [],
            "rounding": "half up to two decimal places; unrounded values are exact fractions",
            "values": values, "labels": labels, "policies": {a["runtime"]: a["version"] for a in pair["arms"]} if verdict == "OK" else {},
            "upstream_max_age_h": pair["basis"].get("upstream_max_age_h", 24), "stale": report.get("stale", []),
            "reference": pair.get("reference"), "plan_sha256": report.get("plan_sha256"),
            "upstream_sha256": report.get("upstream_sha256"),
            "noise": ({k: str(v) if number(v) else v for k, v in pair["basis"]["noise"].items()}
                      if pair["basis"].get("noise") is not None else None),
            "context_disclosure": context_disclosure}
    if report.get("plan_path"):
        prov["plan_file"] = relative_path(report["plan_path"], out)
    prov["targets"] = {a["runtime"]: release_target(a, pair, {})[1:] for a in pair["arms"]}
    if verdict == "OK":
        markdown += value_binding(prov) + "\n"
        prov["table_sha256"] = digest(markdown.encode())
        verify_campaigns(prov["campaigns"])
        verify_files(ROOT if validate_only else out, prov["evidence_files"])
    prov["evidence_sha256"] = evidence_digest(prov)
    retained = ["plan.json"] if report.get("plan_path") and same_path(report["plan_path"], out / "plan.json") and verdict == "OK" else []
    if not validate_only:
        try:
            publish_report(out, {"TABLE.md": markdown, "provenance.json": json_text(prov)}, path,
                           report["pair_sha256"], retained=retained)
        except INPUT_ERRORS:
            retire_outputs(out, path)
            raise
    return verdict


def file_label(value):
    return (identifier(value) and value.isprintable() and Path(value).name == value
            and value not in (".", "..") and "\\" not in value
            and not MEASURE.fullmatch(value.strip()) and value.strip().lower() not in RATIO_WORDS)


def file_span(filename):
    # A longer Markdown delimiter keeps embedded backticks literal.
    delimiter = "`" * (1 + max((len(run) for run in re.findall(r"`+", filename)), default=0))
    content = filename.replace("|", r"\|")
    if "`" in filename or filename.endswith(" "):
        content = " " + content + " "
    return delimiter + content + delimiter


def label_identifier(value):
    return (isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", value)
            and not MEASURE.fullmatch(value) and value.lower() not in RATIO_WORDS)


def omit_literal(text, literal, *, exact=False):
    spelling = "(?-i:" + re.escape(literal) + ")" if exact else re.escape(literal)
    pattern = (r"(?<![\w.,:+×−-])" + spelling
               + rf"(?!\w|[.,]\d|\s*(?:[%％×]|x\b|times\b|{RATE_UNIT}))")
    return re.sub(pattern, " ", text, flags=re.I)


def omit_file(text, filename):
    # The delimiter bounds the complete code span, independently of the
    # surrounding prose. Table cells escape a pipe in the displayed basename.
    literal = re.escape(filename)
    # Markdown renders each line ending inside a code span as one space.
    space = r"(?: |(?:\r\n?|\n)(?![ \t]*(?:\r|\n)))"
    spellings = (filename, filename.replace("|", r"\|"))
    contents = "(?:" + "|".join(re.escape(name).replace(r"\ ", space) for name in spellings) + ")"
    span = rf"(?<!`)(?P<ticks>`+)(?!`)(?:{contents}|{space}{contents}{space})(?P=ticks)(?!`)"
    text = re.sub(span, " ", text)
    return re.sub(r"(?<![\w.,:/+`×−-])(?-i:" + literal + ")"
                  + rf"(?![\w`/+−-]|\.+\w|,\d|\s*(?:[%％×]|x\b|times\b|{RATE_UNIT}))", " ", text, flags=re.I)


def within_noise(entry):
    """An A/B entry's within-noise state, recomputed from its own exact ratio and noise_pct (the
    provenance's within_noise must agree): None when the row declared no noise."""
    pct = entry.get("noise_pct")
    if pct is None:
        return None
    return abs(Fraction(entry["unrounded"]) - 1) * 100 <= Fraction(pct)


# What states a difference in a draft, besides a quoted ratio (noise_quotes): the comparison words
# and a percentage. A sentence that names a metric (METRIC_WORDS) speaks of that metric; one that
# names none speaks of both.
DIFFERENCE = re.compile(r"\b(?:faster|slower|quicker|speed-?ups?|slow-?downs?|percent|higher|lower|ahead|behind|"
                        r"beats?|outperform\w*|better|worse|leads?|advantage|improv\w*)\b|[%％]", re.I)
METRIC_WORDS = {"prefill": re.compile(r"\b(?:prefill\w*|prompt)\b", re.I),
                "decode": re.compile(r"\b(?:decod\w*|generat\w*)\b", re.I)}


def noise_quotes(text, values):
    """Ratio expressions in text (tokens' own grammar) whose value is one of `values`, the printed
    ratios that are within noise, quoted without the table's own mark after them."""
    found = []
    for m in EXPRESSION.finditer(text) if values else ():
        raw = m[0]
        if raw.lower() in RATIO_WORDS:
            value, unit = RATIO_WORDS[raw.lower()], "x"
        else:
            match = MEASURE.fullmatch(raw)
            if not match or (match["prefix"] and match["unit"]) or (m.start() and text[m.start() - 1].isalnum()):
                continue  # tokens() reports it as an unparsed number
            unit = (match["unit"] or match["prefix"] or "").lower()
            unit = "x" if unit in ("times", "×") else unit
            value = Fraction(match["number"].replace(",", "").replace("−", "-"))
        if unit == "x" and value in values and not re.match(r"[ \t]*\(within noise\)", text[m.end():]):
            found.append(raw)
    return found


def noise_claims(text, metrics):
    """(metric, sentence) for each sentence that states a difference (DIFFERENCE) about a metric
    whose pooled ratio is within noise."""
    claims = []
    for sentence in re.split(r"(?<=[.!?])\s+|\n", text) if metrics else ():
        if DIFFERENCE.search(sentence):
            named = {metric for metric, words in METRIC_WORDS.items() if words.search(sentence)} or set(METRICS)
            claims.extend((metric, sentence.strip()) for metric in sorted(named & metrics))
    return claims


def value_binding(provenance):
    bound = {k: provenance[k] for k in ("pair", "arms", "values", "labels", "literals")}
    return "<!-- pair values " + evidence_digest(bound) + " -->"


def quote_check(text, provenance, allow, claim, *, literals=()):
    if claim == "real-text" and provenance.get("row_kind") != "real-text":
        print("A real-text claim requires real-text provenance.")
        return 1
    exact_table = digest(text.encode()) == provenance.get("table_sha256")
    if exact_table:
        if provenance["verdict"] == "OK":
            text = text.removesuffix(value_binding(provenance) + "\n")
        literals = [item["text"] for item in provenance.get("literals", [])]
    files = {item["text"] for item in provenance.get("literals", []) if item["metric"] == "file"}
    for filename in sorted(files, key=len, reverse=True):
        text = omit_file(text, filename)
    allowed = set()
    # The noise rule: a ratio inside the A-vs-A noise states no difference. Its printed value may be
    # quoted only with the table's own mark, and no sentence may call that metric faster or slower.
    noisy, clean, noisy_metrics = set(), set(), set()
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
            if unit == "x":
                within = within_noise(entry)
                if entry.get("within_noise") != within:
                    print("inconsistent noise mark: regenerate with pair table")
                    return 1
                (noisy if within else clean).add(Fraction(printed(Fraction(entry["unrounded"]))))
                if within and entry.get("cohort", "Pooled") == "Pooled":
                    noisy_metrics.add(entry["metric"])
    listed = {item["text"] for item in provenance.get("literals", []) if item["metric"] != "file"}
    for literal in literals:
        if literal in listed and identifier(literal):
            text = omit_literal(text, literal, exact=True)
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
    # A printed ratio that any within-noise entry prints is refused, even when an entry outside the
    # noise prints the same value: the draft cannot show which metric it means.
    for raw in noise_quotes(text, noisy):
        print(f"within-noise: {raw}")
        bad = True
    # The table's own prose (a fixed-version reason, an acceptance reason) is the definition's
    # words, not a claim about the rates; its ratios still carry the mark noise_quotes reads.
    for metric, sentence in noise_claims(text, set() if exact_table else noisy_metrics):
        print(f"within-noise: {metric}: {sentence}")
        bad = True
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


def pair_id(path):
    name = re.sub(r"(?:\.pair)?\.json$", "", path.name, flags=re.I)
    require(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", name), "invalid pair id")
    return name


def platform_of(pair):
    model = pair["device"]["modelIdentifier"].lower()
    default = "ios" if model.startswith(("iphone", "ipad")) else "mac" if model.startswith("mac") else "android"
    return pair["device"].get("platform", default)


def registry_document(path, audit):
    raw = path.read_bytes()
    if audit is not None:
        audit.witness(path, digest(raw))
    return decode_json(raw)


def load_registry(extra, audit=None):
    registry = registry_document(ROOT / "android/engine-pins.json", audit)
    if extra:
        for name, entries in registry_document(extra, audit).items():
            pins = registry.setdefault(name, {})
            for build, entry in entries.items():
                require(build not in pins or entry == pins[build], f"conflicting pin: {name} {build}")
                pins[build] = entry
    return registry


def read_digest(path):
    if path is None:
        return {}, None
    try:
        mode = path.stat().st_mode
    except (FileNotFoundError, NotADirectoryError):
        return {}, None
    require(stat.S_ISREG(mode), f"expected regular file: {path}")
    raw = path.read_bytes()
    return decode_json(raw), digest(raw)


@dataclass(frozen=True)
class Snapshot:
    path: Path
    observations: dict
    sha256: str | None

    @classmethod
    def load(cls, path):
        observations, sha = read_digest(path)
        require(isinstance(observations, dict), "invalid upstream snapshot")
        return cls(path, observations, sha)


def release_tag(value):
    # The Android registry distinguishes side builds of one upstream tag.
    match = re.fullmatch(r"(b\d+|v?\d+\.\d+\.\d+)(?:-(?:snapdragon|pregpu))?", value or "")
    return match[1] if match else value


def variant_build(build, tag):
    """Use the upstream release with the same local registry variant."""
    base = release_tag(build)
    suffix = build[len(base):] if build and base else ""
    return release_tag(tag) + suffix


def platform_registry(pair, android, lock):
    platform = platform_of(pair)
    if platform == "android":
        return android
    registry = {}
    for arm in pair["arms"]:
        name = family(arm)
        entry = lock.get(lock_name(arm), {})
        platform_pin = entry.get(platform, {})
        tag = platform_pin.get("tag")
        if not tag:
            continue
        # Apple captures stamp the checksum of the distributed engine binary.
        checksums = {platform_pin["artifact_sha256"]} if platform_pin.get("artifact_sha256") else set()
        if name == "litert-lm":
            artifact = apple_litert_asset(platform)
            for capture in entry.get("captures", {}).values():
                sha = capture.get("artifacts", {}).get(artifact)
                if capture.get("tag") == tag and sha:
                    checksums.add(sha.removeprefix("sha256:"))
        registry[name] = {tag: dict(platform_pin, engine_version=tag,
                                    artifact_sha256=checksums.pop() if len(checksums) == 1 else None)}
    return registry


def lock_name(arm):
    name = family(arm)
    return {"core-ai": "coreai-models", "mlx-swift": "mlx-swift-lm"}.get(name, name)


def apple_litert_asset(platform):
    return "CLiteRTLM_mac.xcframework.zip" if platform == "mac" else "CLiteRTLM.xcframework.zip"


def current_build(arm, registry, lock, platform):
    if arm.get("build"):
        return arm["build"]
    if arm["version"] != "newest-release":
        return arm["version"]["fixed"]
    entry = lock.get(lock_name(arm), {})
    if platform == "android":
        build = registry.get("android_pins", {}).get(family(arm))
        if build:
            return build
    return entry.get(platform, {}).get("tag") or entry.get("tag") or entry.get("default_tag")


def resolve(arm, build, registry, lock, pair):
    # Preserve the build variant and the exact version that a capture must stamp.
    name, platform = family(arm), platform_of(pair)
    entry = registry.get(name, {}).get(build, {})
    version = arm["version"]
    tag = version["fixed"] if isinstance(version, dict) else (
        entry.get("engine_version") or entry.get("requested_tag") or build)
    pinned = dict(arm, version={"fixed": tag}, build=build)
    _, _, official, binary = engine_pin(pinned, {name: {build: entry}})
    if platform in ("ios", "mac"):
        # platform_registry collected the explicitly tagged platform artifact.
        official, binary = entry.get("tag"), entry.get("artifact_sha256")
    _, channel, target = release_target(arm, pair, lock)
    return {"channel": channel, "target_artifact": target, "version": tag, "build": build,
            "registry_version": official, "binary_sha256": binary,
            "model_sha256": arm["file"]["sha256"], "file": arm["file"]["name"], "policy": version,
            "model_id": arm.get("model_id") or Path(arm["file"]["name"]).stem}


def tag_order(tag):
    """A comparable key for upstream selection, freshness and stale marks."""
    if not isinstance(tag, str):
        return None
    tag = release_tag(tag)
    build = re.fullmatch(r"b([0-9]+)(?:-([A-Za-z0-9]+(?:[.-][A-Za-z0-9]+)*))?", tag)
    if build:
        family_key, numbers, suffix = "build", (int(build[1]),), build[2] or ""
    else:
        version = re.fullmatch(r"v?([0-9]+)\.([0-9]+)\.([0-9]+)(?:[-.]?((?:rc|dev|nightly)"
                               r"(?:[.-]?[0-9]+(?:[.-][0-9]+)*)?))?", tag)
        if not version:
            return None
        family_key, numbers, suffix = "version", tuple(map(int, version.groups()[:3])), version[4] or ""
    preview = re.fullmatch(r"(dev|nightly|rc)(?:[.-]?([0-9]+(?:[.-][0-9]+)*))?", suffix)
    if preview:
        rank = {"dev": 0, "nightly": 1, "rc": 2}[preview[1]]
    else:
        rank = -1 if suffix else 3
    # Other suffixed builds are previews too. Compare numeric suffix components numerically.
    detail = tuple((1, int(part)) if part.isdigit() else (0, part)
                   for part in re.findall(r"[0-9]+|[A-Za-z]+", suffix))
    return family_key, numbers, rank, detail, suffix


def freshness(pin, observation, max_age):
    if isinstance(pin["policy"], dict):
        return "fixed", ""
    if not isinstance(observation, dict):
        return "unwitnessed", "malformed release observation"
    now = dt.datetime.now(dt.timezone.utc)
    fetched, published = (instant(observation.get(k)) for k in ("fetched_at", "published_at"))
    tag = observation.get("tag")
    before, after = tag_order(release_tag(pin["version"])), tag_order(tag)
    if not after:
        return "unwitnessed", "missing or invalid upstream tag"
    if not fetched or not 0 <= (now - fetched).total_seconds() <= max_age * 3600:
        return "unwitnessed", "missing, future or expired fetch time"
    if not published or published > now:
        return "unwitnessed", "missing or future publication time"
    if observation.get("channel") != pin["channel"]:
        return "unwitnessed", "different release channel"
    if observation.get("target_artifact") != pin["target_artifact"].replace("{tag}", tag):
        return "unwitnessed", "different target artifact"
    if type(observation.get("artifact_available")) is not bool:
        return "unwitnessed", "missing artifact availability"
    if not before or before[0] != after[0]:
        return "unwitnessed", "missing or incomparable pinned version"
    if after < before:
        return "unwitnessed", "upstream tag is lower than the pin"
    if pin["channel"] != "nightly" and after[2] < 3:
        return "unwitnessed", "prerelease on stable channel"
    if not observation["artifact_available"]:
        return "asset-pending", ""
    return ("up-to-date" if before == after else "version-stale"), ""


def model_path(arm, paths, files_dir):
    spec = arm["file"]
    name = spec["name"]
    require(Path(name).name == name and name not in (".", ".."), "model file needs a basename")
    if files_dir:
        return files_dir / name
    value = paths.get(spec.get("path_key", name))
    if not value:
        return None
    path = ROOT / Path(value).expanduser()
    return path / name if path.is_dir() else path


def file_hash(path):
    sha = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            sha.update(chunk)
    return sha.hexdigest()


def check_file(audit, subject, spec, path):
    if path is None or not path.is_file():
        audit.add("file-sha", subject, "local model file", None, spec["name"], None)
        return
    audit.equal("file-sha", subject, "file.name", path.name, spec["name"])
    size = path.stat().st_size
    audit.equal("file-sha", subject, "file.bytes", size, spec["bytes"])
    if size == spec["bytes"]:
        actual = file_hash(path)
        audit.equal("file-sha", subject, "file.sha256", actual, spec["sha256"])
        return actual


def matrix_task(basis, directory, audit, subjects):
    prompt = basis["input"]
    if prompt["kind"] == "synthetic":
        for subject in subjects:
            audit.inapplicable("input-missing", subject, "synthetic input")
        return f"native-benchmark-{basis['prefill_tokens']}x{basis['decode_tokens']}"
    path = directory / prompt["file"]
    actual = file_hash(path) if path.is_file() else None
    audit.equal("input-missing", subjects, "prompt file sha256", actual, prompt["sha256"])
    # The matrix runner opens the canonical prompt for a task by name.
    if actual:
        audit.witness(path, actual)
        for candidate in sorted((ROOT / "prompts/text").glob("*.txt")):
            if file_hash(candidate) == actual:
                return candidate.stem
        audit.add("input-missing", subjects, "matrix prompt", path.name, "canonical task with this digest", None,
                  required=True)
    return None


def matrix_row(pair, arm, pin, model, task):
    basis, rt, platform = pair["basis"], family(arm), platform_of(pair)
    require(model is not None and task and pin["build"], "matrix needs a file path, task and build")
    require(platform != "ios" or basis["runs"] == 1, "iOS matrix cannot alternate repeated runs in one campaign")
    opts = {"runs": 1 if platform == "mac" else basis["runs"], "cooldown": basis["cooldown_s"], "context-tokens": basis["context_tokens"],
            "file": source_reference(model, ROOT)}
    if basis["input"]["kind"] == "prompt":
        if platform == "mac":
            budgets = dict(line.split() for line in (ROOT / "prompts/text/budgets.tsv").read_text().splitlines())
            require(int(budgets.get(task, 0)) == basis["decode_tokens"], "Mac task has a different decode budget")
        else:
            opts["max-tokens"] = basis["decode_tokens"]
    if platform == "android" and rt in ("litert-lm", "llama.cpp", "executorch"):
        opts["engine-build"] = pin["build"]
    backend = arm["runtime"].removeprefix(rt + "-")
    if backend in ("gpu", "npu", "cpu") and (rt, platform, backend) != ("llama.cpp", "android", "cpu"):
        opts["backend"] = backend
    if (platform, rt, basis["input"]["kind"], basis["regime"]) == ("android", "litert-lm", "synthetic", "warm"):
        # run_campaign.py passes it as run_cell.py --regime warm (a warmup iteration, then the measured
        # one, in one process); a cold basis adds nothing, so cold rows keep their bytes
        opts["regime"] = "warm"
    model_id = pin["model_id"]
    fields = [platform, rt, model_id, task, *(f"{k}={v}" for k, v in opts.items())]
    require(all(re.fullmatch(r"[a-zA-Z0-9._/=+:-]+", x) for x in fields), "unrepresentable cells token")
    return " ".join(fields)


@contextlib.contextmanager
def output_lock(out):
    import fcntl
    fd = os.open(out, os.O_RDONLY)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
        except OSError as error:
            raise OSError(f"cannot lock {out}: {error}") from error
        yield
    finally:
        os.close(fd)


def safe_destination(path):
    """Keep tracked files, their containing trees and repository metadata read-only."""
    root = resolved_path(ROOT)
    for dest in (Path(os.path.abspath(path)), resolved_path(path)):
        for parent in (dest, *dest.parents):
            if same_path(parent, root):
                rel = dest.relative_to(parent)
                break
        else:
            continue
        parts = tuple(p.casefold() for p in rel.parts)
        if parts[:2] == ("results", "pairs"):
            continue
        require(parts and parts[0] != ".git", f"protected destination: {path}")
        git = ["git", "-C", str(root)]
        has_head = subprocess.run([*git, "rev-parse", "--verify", "--quiet", "HEAD"],
                                  capture_output=True).returncode == 0
        history = ["--with-tree=HEAD"] if has_head else []
        tracked = subprocess.run([*git, "ls-files", *history, "-z", "--",
                                  ":(icase,literal)" + rel.parts[0]], capture_output=True)
        require(tracked.returncode == 0, f"cannot check tracked destination: {path}")
        require(not tracked.stdout, f"protected destination: {path}")
    return path


REPORT_FILES = ("QUEUE.txt", "PLAN.md", "plan.json", "provenance.json", "TABLE.md")
COMPLETE = "COMPLETE"
SNAPSHOT = "releases.snapshot.json"
OWNERSHIP = ".pair-writes"
INCOMPLETE = "retired or incomplete output: run pair plan / pair table again"


def standalone_destination(path):
    safe_destination(path)
    reserved = (*REPORT_FILES, "STALE.json", COMPLETE, SNAPSHOT, OWNERSHIP)
    names = {n.casefold() for n in reserved}
    require(all(candidate.name.casefold() not in names
                and not candidate.name.casefold().startswith(OWNERSHIP + ".")
                and candidate.suffix.casefold() != ".cells" for candidate in (path, resolved_path(path)))
            and not any(same_path(path, path.parent / n) for n in reserved),
            f"reserved pair output: {path}")
    return path


def metadata(path, kind):
    """Missing metadata grants no rights. Never follow a link or open a special file."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    require(stat.S_ISREG(info.st_mode), f"unmanaged output: {path}")
    try:
        raw = path.read_bytes()
        data = decode_json(raw)
        require(isinstance(data, dict) and data.get("format") == kind, "unknown format")
        require(data.get("inode") == [info.st_dev, info.st_ino], "inode differs or was never recorded")
        if path.name == OWNERSHIP:
            manifest_receipt(path, digest(raw), info)
        else:
            entry = inventory(path.parent).get(COMPLETE, {})
            require(entry.get("sha256") == digest(raw) and entry.get("inode") == data["inode"]
                    and entry.get("owner") == "report:" + str(data.get("definition_realpath")),
                    "marker differs from its receipt")
    except INPUT_ERRORS as error:
        raise ValueError(f"unmanaged output {path}: {error}") from error
    return data


def report_marker(out):
    marker = metadata(out / COMPLETE, "pair-complete-v1")
    if marker is None:
        return None
    files = marker.get("files")
    source = marker.get("definition_realpath")
    problem = f"malformed marker: {out / COMPLETE}"
    require(isinstance(source, str) and Path(source).is_absolute()
            and identifier(marker.get("definition_file"))
            and isinstance(marker.get("pair_sha256"), str) and SHA.fullmatch(marker["pair_sha256"]), problem)
    cells = pair_id(Path(marker["definition_file"])) + ".cells"
    require(isinstance(files, dict) and files.keys() <= {*REPORT_FILES, cells}
            and ("plan.json" in files or "provenance.json" in files)
            and all(isinstance(sha, str) and SHA.fullmatch(sha) for sha in files.values())
            and ("QUEUE.txt" not in files or {"plan.json", cells} <= files.keys())
            and ("provenance.json" not in files or "TABLE.md" in files), problem)
    return marker


def marker_for(marker, definition):
    source = Path(marker["definition_realpath"])
    return source == resolved_path(definition) or (source.is_file() and definition.is_file() and source.samefile(definition))


def retire_outputs(out, definition):
    path = out / COMPLETE
    version = file_version(path)
    marker = report_marker(out)
    if marker and marker_for(marker, definition):
        require(file_version(path) == version, f"marker changed during retirement: {path}")
        path.unlink()


def check_home(out, definition):
    safe_destination(out)
    common = resolved_path(ROOT / "results/pairs")
    require(resolved_path(out) not in (common, *common.parents), f"shared directory cannot be a pair home: {out}")
    # A second home inside an existing one would give two pairs the same subtree.
    for parent in dict.fromkeys((*out.absolute().parents, *resolved_path(out).parents)):
        require(all(file_version(parent / name) is None for name in (OWNERSHIP, COMPLETE)),
                f"inside a pair home: {parent}")
    marker = report_marker(out)
    entries = inventory(out)
    if marker:
        require(marker_for(marker, definition), f"{out} belongs to another definition")
    if entries:
        source = str(resolved_path(definition))
        for name, entry in entries.items():
            kind = entry["owner"].partition(":")[0]
            require(same_owner(entry["owner"], kind + ":" + source), f"unowned output: {out / name}")
    elif not marker and out.exists():
        first = next(out.iterdir(), None)
        require(first is None, f"non-empty directory without a pair manifest: {first}")


@contextlib.contextmanager
def home_lock(out, definition):
    check_home(out, definition)
    out.mkdir(parents=True, exist_ok=True)
    with contextlib.ExitStack() as stack:
        try:
            stack.enter_context(output_lock(out))
        except OSError:
            retire_outputs(out, definition)
            raise
        check_home(out, definition)
        yield


def committed_files(directory):
    marker = report_marker(directory)
    if marker and definition_current(marker):
        for name, sha in marker["files"].items():
            path = directory / name
            if path.is_symlink() or not path.is_file() or file_hash(path) != sha:
                return {}
        return marker["files"]
    return {}


def require_complete(directory, member):
    try:
        files = committed_files(directory)
    except INPUT_ERRORS as error:
        raise ValueError(f"{INCOMPLETE} ({directory}: {error})") from error
    require(member in files, f"{INCOMPLETE} ({directory / member})")


def inventory(directory):
    path = directory / OWNERSHIP
    data = metadata(path, "pair-writes-v1")
    if data is None:
        return {}
    entries = data.get("files")
    problem = f"malformed ownership manifest: {path}"
    require(isinstance(entries, dict), problem)
    for name, entry in entries.items():
        require(name and not Path(name).is_absolute() and ".." not in Path(name).parts
                and str(Path(name)) == name and isinstance(entry, dict)
                and identifier(entry.get("owner")), problem)
        sha, pending = entry.get("sha256"), entry.get("pending")
        require(sha is not None or pending is not None, problem)
        if sha is not None:
            inode = entry.get("inode")
            require(isinstance(sha, str) and SHA.fullmatch(sha) and isinstance(inode, list)
                    and len(inode) == 2 and all(type(i) is int for i in inode), problem)
        if pending is not None:
            require(isinstance(pending, list) and len(pending) == 3 and isinstance(pending[0], str)
                    and SHA.fullmatch(pending[0]) and all(type(i) is int for i in pending[1:]), problem)
    return entries


def owned_hash(path, entry):
    if entry and not path.is_symlink() and path.is_file():
        info = path.stat()
        sha = file_hash(path)
        inode = [info.st_dev, info.st_ino]
        if (sha == entry.get("sha256") and entry.get("inode") == inode) or entry.get("pending") == [sha, *inode]:
            return sha
    return None


def receipt_name(path, entries, home=None):
    home = home or path.parent
    key = str(path.relative_to(home))
    if key not in entries and path.exists():
        for name in entries:
            recorded = home / name
            if (name.casefold() == key.casefold() and recorded.exists() and recorded.samefile(path)
                    and recorded.parent.samefile(path.parent)):
                # A case-sensitive directory can contain two distinct entries for
                # the same inode. A receipt grants no rights to the second name.
                spellings = [p for p in path.parent.iterdir() if p.name.casefold() == path.name.casefold()]
                if len(spellings) == 1:
                    return name
    return key


def same_owner(recorded, owner):
    kind, _, source = owner.partition(":")
    if recorded == owner:
        return True
    if kind in ("report", "stale", "snapshot", "check-result", "filled-draft") and recorded and recorded.startswith(kind + ":"):
        original = Path(recorded.partition(":")[2])
        return original.is_file() and Path(source).is_file() and original.samefile(source)
    return False


def report_inventory(out, owner, entries):
    marker = report_marker(out)
    require(not marker or marker_for(marker, Path(owner.removeprefix("report:"))), f"unowned report marker: {out / COMPLETE}")
    present = set()
    names = {n.casefold() for n in REPORT_FILES}
    for path in sorted(out.iterdir()):
        if path.name.casefold() in names or path.suffix.casefold() == ".cells":
            present.add(path.name)
            entry = entries.get(receipt_name(path, entries), {})
            require(same_owner(entry.get("owner"), owner) and owned_hash(path, entry),
                    f"unowned report file: {path} (expected the recorded owner, contents and inode)")
    return present


def file_version(path):
    try:
        info = path.lstat()
        return (info.st_dev, info.st_ino, info.st_ctime_ns)
    except FileNotFoundError:
        return None


@contextlib.contextmanager
def staged_file(directory, data):
    with tempfile.NamedTemporaryFile(dir=directory, delete=False) as handle:
        path = Path(handle.name)
        try:
            if isinstance(data, dict):
                info = os.fstat(handle.fileno())
                data = json_text(dict(data, inode=[info.st_dev, info.st_ino])).encode()
            handle.write(data)
            handle.flush()
            yield path
        finally:
            try:
                if os.path.samestat(path.lstat(), os.fstat(handle.fileno())):
                    require(file_hash(path) == digest(data), f"changed staging file: {path}")
                    path.unlink()
            except FileNotFoundError:
                pass  # Installing a replacement moved the temporary file.


def install(staged, destination, previous):
    if previous is None:
        os.link(staged, destination)  # exclusive create, even if another file just appeared
    else:
        require(file_version(destination) == previous, f"output changed during write: {destination}")
        os.replace(staged, destination)


def manifest_receipt(path, sha, info):
    # The digest in the second name seals the exact manifest bytes. A hard
    # link binds that receipt to this generation even across an interrupted write.
    receipt = path.with_name(OWNERSHIP + "." + sha)
    version = file_version(receipt)
    require(version and version[:2] == (info.st_dev, info.st_ino),
            f"unowned manifest: {path} (expected receipt {receipt.name} for its contents and inode)")
    return receipt


def install_manifest(staged, dest, previous):
    if previous is not None:
        old_sha = file_hash(dest)
        info = dest.lstat()
        manifest_receipt(dest, old_sha, info)
    os.link(staged, dest.with_name(OWNERSHIP + "." + file_hash(staged)))
    install(staged, dest, previous)
    if previous is not None:
        receipt = manifest_receipt(dest, old_sha, info)
        require(file_hash(receipt) == old_sha, f"changed manifest receipt: {receipt}")
        receipt.unlink()


def install_files(out, files, owner, *, marker=None):
    """Install under the directory lock. An interrupted write can recognize its
    installed temporary inode without claiming a file it only intended to create.
    """
    check_home(out, Path(owner.partition(":")[2]))
    versions = {name: file_version(out / name) for name in (*files, OWNERSHIP)}
    entries = inventory(out)
    if marker is not None:
        report_inventory(out, owner, entries)
    with contextlib.ExitStack() as stack:
        staged = {}
        completed = entries.copy()
        for filename, content in files.items():
            dest = out / filename
            previous = None
            if versions[filename] is not None:
                recorded = receipt_name(dest, entries, out)
                entry = entries.get(recorded, {})
                if same_owner(entry.get("owner"), owner):
                    previous = owned_hash(dest, entry)
                require(previous, f"unowned output file: {dest} (expected the recorded owner, contents and inode)")
                if recorded != filename:
                    del entries[recorded], completed[recorded]
            data = content if isinstance(content, bytes) else content.encode()
            sha = digest(data)
            staged[filename] = stack.enter_context(staged_file(out, data))
            info = staged[filename].stat()
            inode = [info.st_dev, info.st_ino]
            entries[filename] = {"owner": owner, "pending": [sha, *inode]}
            if previous:
                entries[filename].update(sha256=previous, inode=list(versions[filename][:2]))
            completed[filename] = {"owner": owner, "sha256": sha, "inode": inode}

        def stage_inventory(records):
            data = {"format": "pair-writes-v1", "files": records}
            return stack.enter_context(staged_file(out, data))

        if marker is not None:
            staged[COMPLETE] = stack.enter_context(staged_file(out, marker))
            info = staged[COMPLETE].stat()
            completed[COMPLETE] = {"owner": owner, "sha256": file_hash(staged[COMPLETE]),
                                   "inode": [info.st_dev, info.st_ino]}
        pending = stage_inventory(entries)
        receipt = stage_inventory(completed)
        receipt_path = out / OWNERSHIP
        if marker is not None:
            retire_outputs(out, Path(marker["definition_realpath"]))
        install_manifest(pending, receipt_path, versions[OWNERSHIP])
        installed_version = file_version(receipt_path)
        require(inventory(out) == entries, f"ownership manifest changed during write: {receipt_path}")
        for filename in files:
            dest = out / filename
            dest.parent.mkdir(parents=True, exist_ok=True)
            install(staged[filename], dest, versions[filename])
        install_manifest(receipt, receipt_path, installed_version)
        if marker is not None:
            install(staged[COMPLETE], out / COMPLETE, None)


def publish_report(out, files, definition, pair_sha, *, retained=()):
    source = str(resolved_path(definition))
    hashes = {name: digest(content.encode()) for name, content in files.items()}
    if retained:
        previous = committed_files(out)
        for name in retained:
            require(name in previous, INCOMPLETE)
            hashes[name] = previous[name]
    marker = {"format": "pair-complete-v1", "definition_file": str(definition),
              "definition_realpath": source, "pair_sha256": pair_sha, "files": hashes}
    install_files(out, files, "report:" + source, marker=marker)


def json_text(obj):
    return json.dumps(obj, indent=2, default=str, allow_nan=False) + "\n"


def write_text(path, text, owner, home=None):
    home = home or path.parent
    install_files(home, {str(path.relative_to(home)): text}, owner)


def home_file(home, path):
    require(path.name not in ("", ".", ".."), f"expected an output filename: {path}")
    if path.parent == Path("."):
        path = home / path
    parent = resolved_path(path.parent)
    require(parent.is_relative_to(resolved_path(home)) and not path.is_symlink(),
            f"output outside the pair home or a symbolic link: {path}")
    dest = home / parent.relative_to(resolved_path(home)) / path.name
    standalone_destination(dest)
    for directory in dest.parents:
        if directory == home:
            break
        standalone_destination(directory)
        require(all(file_version(directory / n) is None for n in (COMPLETE, OWNERSHIP)),
                f"output inside another pair home: {directory}")
    return dest


# The regular Android campaign interleaves one launch per visit (run_campaign.py:662-671).
# run_cell.py:1774-1777,1804-1807 stamps native and CLI regimes. With a context limit,
# LiteRT-LM prompt visits emit both iterations (run_cell.py:776-778,2069-2080).
# A LiteRT-LM native-benchmark row is cold by default (one measured iteration in a fresh process)
# and warm with cells regime=warm (run_cell.py --regime warm: --num_iterations=2, one record from
# iteration 2; matrix_row writes the option), so its synthetic entry is the set of regimes it can
# honor. Only its cpu / gpu arms have the warm form (run_cell.warm_capable; runner_environment).
RUNNER_REGIMES = {
    ("android", "litert-lm"): {"synthetic": ("cold", "warm"), "prompt": "cold and warm"},
    ("android", "llama.cpp"): {"synthetic": "warm", "prompt": "cold"},
}
WARM_BACKENDS = ("cpu", "gpu")
# run_campaign.py:80,209-210 and bench_matrix_iphone.sh:58,184 select the device.
DEVICE_VARIABLE = {"android": "BENCH_ANDROID_SERIAL", "ios": "BENCH_UDID"}


# Android's run_cell.py writes model.bytes, device.serialSha256, metrics.firstEver
# (true or false) and an integer context for llama-bench. It writes
# conditions.deviceReservation only when BENCH_RESERVATION is set, and accuracy.*
# only when BENCH_ACCURACY_WITNESS is set and scores the model (pairs/README.md).
# Preflight does not read those variables; check and table report absent fields.
# Its LiteRT-LM and llama.cpp prompt captures omit the fields below.
PROMPT_MISSING = ("provenance.promptFile", "provenance.promptSha256")
# bench_matrix_iphone.sh:291-310,382-438 imports catalog/app records. Neither
# that launcher nor the app's BenchmarkResult.swift binds a local file or reservation.
APPLE_MISSING = ("model.file", "model.bytes", "model.sha256", "provenance.modelShaSource",
                 "device.serialSha256", "conditions.deviceReservation", "conditions.engineBuild",
                 "conditions.cpuMaxFreqMHz", "conditions.elapsedSeconds", "metrics.firstEver=false",
                 "accuracy.reference_model_sha256",
                 "accuracy.yardstick", "accuracy.score", "accuracy.n")
RUNNER_MISSING = {
    ("android", "llama.cpp"): {"synthetic": (), "prompt": PROMPT_MISSING},
    ("android", "litert-lm"): {"synthetic": (), "prompt": (
        *PROMPT_MISSING, "conditions.sampler", "conditions.chatTemplate", "conditions.thinking")},
    ("ios", "llama.cpp"): {"synthetic": APPLE_MISSING, "prompt": (*APPLE_MISSING, *PROMPT_MISSING)},
    ("ios", "litert-lm"): {"synthetic": APPLE_MISSING, "prompt": (*APPLE_MISSING, *PROMPT_MISSING)},
}


def runner_environment(pair, subjects, audit, resolved, registry, pins_path):
    basis, platform = pair["basis"], platform_of(pair)
    for arm, subject in zip(pair["arms"], subjects):
        missing_fields = RUNNER_MISSING.get((platform, family(arm)), {}).get(
            basis["input"]["kind"], ("unverified record writer",))
        if missing_fields:
            audit.add("runner-witness-missing", subject, ", ".join(missing_fields), None,
                      list(missing_fields), None, required=True)
        regime = RUNNER_REGIMES.get((platform, family(arm)), {}).get(basis["input"]["kind"])
        if (isinstance(regime, tuple) and family(arm) == "litert-lm"
                and arm["runtime"].removeprefix("litert-lm-") not in WARM_BACKENDS):
            regime = "cold"  # the NPU build has no warm form (run_cell.py refuses --regime warm there)
        honored = regime if isinstance(regime, tuple) else (regime,)
        if platform == "ios":
            # bench_matrix_iphone.sh:382-438 forwards the catalog ID and ignores file=.
            audit.add("runner-cannot-honor", subject, "launcher ignores model file",
                      "catalog model", arm["file"]["name"], False)
        elif basis["regime"] not in honored:
            audit.add("runner-cannot-honor", subject, "runner regime", regime, basis["regime"], False)
        elif family(arm) == "llama.cpp" and basis["input"]["kind"] == "prompt":
            # run_cell.py:323-324,1625 stamps the launched binary. Stage one checks the bench SHA.
            pin = resolved[arm["runtime"]]
            cli = registry.get("llama.cpp", {}).get(pin["build"], {}).get("llama_cli_sha256")
            audit.equal("runner-cannot-honor", subject, "launched CLI / required bench binary",
                        cli, pin["binary_sha256"], required=True)
        if (platform, family(arm), basis["input"]["kind"]) == ("android", "llama.cpp", "synthetic"):
            # run_cell.py records P + D for this arm whatever context-tokens= says (llama-bench sizes
            # its cache per test); check_protocol passes it when P + D fits the basis context. A basis
            # it cannot fit fails here, before any phone time.
            span = basis["prefill_tokens"] + basis["decode_tokens"]
            audit.add("context-off", subject, f"P + D within basis.context_tokens ({LLAMA_BENCH_CACHE_RULE})",
                      span, {"at_most": basis["context_tokens"]}, span <= basis["context_tokens"])
    key = pair["device"]["serial_key"]
    serial = os.environ.get(key)
    variable = DEVICE_VARIABLE.get(platform)
    if not variable or missing(serial) or not re.fullmatch(r"[A-Za-z0-9._:-]+", serial):
        audit.add("device-off", subjects, "queue device selection", None, key, None, required=True)
        return {}
    # ROUNDS selects a different campaign loop (run_campaign.py:468,566).
    environment = {variable: serial}
    if pins_path:
        # run_cell.py:298-315 reads supplementary builds through BENCH_EXTRA_PINS.
        extra = read_json(pins_path)
        tracked = read_json(ROOT / "android/engine-pins.json")
        overlap = any(k in tracked.get(rt, {}) for rt, pins in extra.items() for k in pins)
        additions = any(k not in tracked.get(rt, {}) for rt, pins in extra.items() for k in pins)
        if additions and (overlap or "android_pins" in extra):
            audit.add("runner-cannot-honor", subjects, "supplementary registry",
                      "conflicting registry layout", "new engine build labels only", False)
        elif additions:
            environment["BENCH_EXTRA_PINS"] = relative_path(pins_path, ROOT)
    return environment


def make_plan(pair, path, pair_sha, out, snapshot, registry, lock, args, builds=None, *, current=None):
    ident = pair_id(path)
    audit = Audit()
    groups, models, resolved, witnessed = {}, {}, {}, {}
    paths_file = ROOT / "ops/local-paths.json"
    paths = read_json(paths_file) if paths_file.is_file() and not args.files_dir else {}
    for arm in pair["arms"]:
        rt, spec = arm["runtime"], arm["file"]
        subject = PlanArm(rt, {"model": {"sha256": spec["sha256"]}})
        groups[rt] = [subject]
        models[rt] = model_path(arm, paths, args.files_dir)
        witnessed[rt] = {check_file(audit, subject, spec, models[rt])}
        build = (builds or {}).get(rt) or current_build(arm, registry, lock, platform_of(pair))
        pin = resolve(arm, build, registry, lock, pair)
        if arm["version"] == "newest-release":
            maximum = engine_pin(arm, registry)[0]
            audit.equal("engine-off", subject, "registry maximum release", pin["version"], maximum, required=True)
        upstream = snapshot.observations.get(rt, {})
        state, reason = freshness(pin, upstream, pair["basis"].get("upstream_max_age_h", 24))
        resolved[rt] = dict(pin, state=state, upstream_tag=upstream.get("tag") if isinstance(upstream, dict) else None)
        audit.add("version-stale", subject, reason or "pinned / upstream release", pin["version"], resolved[rt]["upstream_tag"],
                  None if state == "unwitnessed" else state != "version-stale")
        audit.add("binary-witness", subject, "registry binary sha256", pin["binary_sha256"], build,
                  True if SHA.fullmatch(pin["binary_sha256"] or "") else None)
        audit.equal("binary-witness", subject, "registry release", pin["registry_version"], pin["version"])
        if "reference_sha256" in arm:
            audit.equal("reference-off", subject, "reference sha256", arm["reference_sha256"],
                        (pair.get("reference") or {}).get("sha256"))
    subjects = [g[0] for g in groups.values()]
    task = matrix_task(pair["basis"], path.parent, audit, subjects)
    check_bits(audit, groups, pair, path.parent)
    check_accuracy(audit, groups, pair.get("accuracy") or {}, path.parent, planning=True)
    check_noise(audit, pair, path.parent, subjects)
    if pair["audience"] != "internal" and missing(pair["basis"].get("sitting_tolerance_pct")):
        audit.add("sittings-apart", subjects, "sitting tolerance", None, "declared percentage", None, required=True)
    versions = {rt: pin["version"] for rt, pin in resolved.items()}
    for item in stale_for(out, versions):
        audit.add("version-stale", groups[item["runtime"]], "STALE.json", item["shown"], item["newest"], False)
    environment = runner_environment(pair, subjects, audit, resolved, registry, args.pins)
    decision = apply_decisions(pair, audit, subjects, witnessed)
    cells = out / (ident + ".cells")
    if not decision["blocked"] and not pair["held"]:
        try:
            rows = [matrix_row(pair, arm, resolved[arm["runtime"]], models[arm["runtime"]], task)
                    for arm in pair["arms"]]
            content = "\n".join(rows) + "\n"
            # existing_queue already verified these bytes under the directory lock.
            candidate = (contextlib.nullcontext(cells) if current and current["cells_sha256"] == digest(content.encode())
                         else staged_file(out, content.encode()))
            with candidate as candidate_file:
                errors, _ = validate_cells.validate_file(str(candidate_file))
                require(not errors, "\n".join(errors))
        except ValueError as error:
            audit.add("matrix-off", subjects, "matrix definition", str(error), "executable cells", False)
            decision = apply_decisions(pair, audit, subjects, witnessed)
    plan = dict(decision, pair_id=ident, pair_sha256=pair_sha, reference=pair.get("reference"), resolved=resolved,
                upstream_sha256=snapshot.sha256, checks=audit.checks)
    plan.update(created_at=dt.datetime.now(dt.timezone.utc).isoformat(),
                snapshot_file=relative_path(snapshot.path, out), definition_file=relative_path(path, out),
                pins_file=relative_path(args.pins, out) if args.pins else None, evidence_files=audit.receipts(out),
                device_serial=environment.get(DEVICE_VARIABLE.get(platform_of(pair))),
                runner_env=environment,
                model_files={rt: relative_path(model, out) for rt, model in models.items() if model},
                model_sources={rt: source_reference(model, out) for rt, model in models.items()
                               if model and model.is_symlink()})
    if pair["held"]:
        plan["verdict"] = "HELD"
    lines = [f"# Plan for {ident}", "", plan["verdict"]]
    for rt, pin in resolved.items():
        note = pin["policy"]["why"] if pin["state"] == "fixed" else pin["state"]
        if note == "asset-pending":
            note = "asset-pending: tag seen, artifact pending; keeping previous pin"
        tags = [v if safe_version(v) else "unwitnessed" for v in (pin["build"], pin["version"], pin["upstream_tag"])]
        lines.append(f"{rt}: build {tags[0]}, version {tags[1]}, upstream {tags[2]} ({note})")
    for slug, entries in audit.checks.items():
        for entry in entries:
            if entry["status"] != "PASS":
                mark = " (accepted)" if entry.get("accepted") else ""
                if slug == "runner-witness-missing":
                    field = entry["field"]  # Field names come from the capability table.
                else:
                    field = entry["field"] if safe_prose(entry["field"]) else "see plan.json"
                lines.append(f"{entry['status']}:{slug} {', '.join(entry['arms'])} {field}{mark}")
    files = {"PLAN.md": "\n".join(lines) + "\n"}
    if plan["verdict"] == "OK":
        # Keep the approved bytes (and any table bound to them) when the complete
        # preflight and generated cells still describe exactly the same queue.
        if current and current["cells_sha256"] == digest(content.encode()):
            comparable = {key: current.get(key) for key in plan}
            if evidence_digest(dict(plan, created_at=current["created_at"])) == evidence_digest(comparable):
                return current
        campaign = f"pair-{ident}-{digest((evidence_digest(plan) + content).encode())[:16]}"
        command = ["./bench", "matrix", relative_path(cells, ROOT), "--campaign", campaign]
        queue = shlex.join(["./bench", "pair", "run-cell-guard", relative_path(out / "plan.json", ROOT),
                            "--", *command]) + "\n"
        require(len(queue.splitlines()) == 1, "cannot express queue as one command line")
        plan.update(cells_sha256=digest(content.encode()), queue_sha256=digest(queue.encode()), command=command)
    plan["evidence_sha256"] = evidence_digest(plan)
    files["plan.json"] = json_text(plan)
    if plan["verdict"] == "OK":
        files[cells.name] = content
        files["QUEUE.txt"] = queue
    publish_report(out, files, path, pair_sha)
    return plan


def run_cell_guard(args):
    out = args.plan.parent
    try:
        require(same_path(args.plan, out / "plan.json"), "MISMATCH:plan-off plan path")
        with output_lock(out):
            require_complete(out, "QUEUE.txt")
            plan = read_json(args.plan)
            definition = out / plan["definition_file"]
            ident = pair_id(definition)
            pair, pair_sha = read_digest(definition)
            validate(pair)
            pins = out / plan["pins_file"] if plan["pins_file"] else None
            lock = read_json(ROOT / "environment.lock.json")["arms"]
            registry = platform_registry(pair, load_registry(pins), lock)
            validate_plan(plan, args.plan, pair, definition, pair_sha, registry, lock)
            require("QUEUE.txt" in committed_files(out) and file_hash(out / "QUEUE.txt") == plan["queue_sha256"],
                    "MISMATCH:plan-off queue")
            command = args.command[1:] if args.command[:1] == ["--"] else args.command
            require(command == plan["command"] and command[:2] == ["./bench", "matrix"],
                    "MISMATCH:plan-off matrix command")
            require(same_path(ROOT / command[2], out / (ident + ".cells")) and
                    file_hash(ROOT / command[2]) == plan["cells_sha256"], "MISMATCH:plan-off cells")
            versions = {rt: pin["version"] for rt, pin in plan["resolved"].items()}
            require(not stale_for(out, versions), "MISMATCH:version-stale")
            for arm in pair["arms"]:
                rt = arm["runtime"]
                if arm["version"] == "newest-release":
                    require(versions[rt] == engine_pin(arm, registry)[0], "MISMATCH:engine-off registry maximum")
                model = out / plan["model_files"][rt]
                source = out / plan.get("model_sources", {}).get(rt, plan["model_files"][rt])
                require(model.is_file() and source.is_file(), f"UNWITNESSED:file-sha {rt}")
                require(same_path(model, source), f"MISMATCH:file-sha {rt}")
                require(model.stat().st_size == arm["file"]["bytes"] and file_hash(model) == arm["file"]["sha256"],
                        f"MISMATCH:file-sha {rt}")
            environment = os.environ.copy()
            for key in ("ROUNDS", "BENCH_EXTRA_PINS"):
                environment.pop(key, None)
            environment.update(plan["runner_env"])
            require(environment[DEVICE_VARIABLE[platform_of(pair)]] == plan["device_serial"], "MISMATCH:device-off")
            os.chdir(ROOT)
            return os.execve("./bench", command, environment)
    except INPUT_ERRORS as error:
        finding = str(error)
        if not finding.startswith(("MISMATCH:", "UNWITNESSED:")):
            finding = "MISMATCH:plan-off " + finding
        print(f"queue refused: {finding}", file=sys.stderr)
        return 3


def release_target(arm, pair, lock):
    name, platform = family(arm), platform_of(pair)
    source = lock.get(lock_name(arm), {}).get("source", "")
    repo = source.removeprefix("https://github.com/")
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo):
        repo = None
    channel = "nightly" if arm.get("channel") == "nightly" else "release"
    if name == "litert-lm" and platform in ("mac", "ios"):
        return repo, channel, apple_litert_asset(platform)
    if name != "llama.cpp":
        return repo, channel, "source"
    if platform == "android":
        side = arm["runtime"].endswith(("-gpu", "-npu")) or (arm.get("build") or "").endswith("-snapdragon")
        target = "llama-{tag}-bin-android-arm64-snapdragon.tar.gz" if side else release_watch.LLAMA_ASSETS[1]
    else:
        target = release_watch.LLAMA_ASSETS[0]  # the Apple harness links the xcframework
    return repo, "nightly" if channel == "nightly" else "b-build", target


def fetch_releases(command):
    # A read-only API request, its time limit on the network client itself.
    raw = subprocess.check_output(command, stderr=subprocess.DEVNULL, timeout=30)
    return decode_json(raw)


def collect_snapshot(pair, lock, offline, cache):
    result = {}
    for arm in pair["arms"]:
        if arm["version"] != "newest-release":
            continue
        rt = arm["runtime"]
        require(re.fullmatch(r"[\w.-]+", rt), "invalid release runtime")
        repo, channel, target = release_target(arm, pair, lock)
        source = offline / (rt + ".json") if offline else repo
        command = ["gh", "api", f"repos/{repo}/releases?per_page=40"]
        require(source is not None, f"unknown release source for {rt}")
        if source not in cache:
            try:
                cache[source] = read_json(source) if offline else {
                    "releases": fetch_releases(command), "fetched_at": dt.datetime.now(dt.timezone.utc).isoformat(),
                    "fetch_host": socket.gethostname(), "fetch_command": command}
            except FETCH_ERRORS:
                cache[source] = None
        saved = cache[source]
        if not isinstance(saved, dict):
            continue
        releases, fetched = saved.get("releases"), saved.get("fetched_at")
        replay = {}
        if offline:
            replay = {"read_host": socket.gethostname(), "read_command": ["pair", "watch", "--offline", str(offline)]}
        if not isinstance(releases, list) or not instant(fetched):
            continue
        candidates = []
        for row in releases:
            require(isinstance(row, dict), f"malformed release for {rt}")
            tag = row.get("tag_name")
            require(all(isinstance(row.get(key, False), bool) for key in ("draft", "prerelease")),
                    f"malformed release flags for {rt}")
            if row.get("draft") or (row.get("prerelease") and (tag is None or isinstance(tag, str) and not tag.strip())):
                continue
            require(identifier(tag), f"malformed release tag for {rt}")
            order = tag_order(tag)
            if not order or (family({"runtime": rt}) == "llama.cpp") != (order[0] == "build"):
                continue
            # GitHub marks even the normal unsuffixed llama.cpp builds prerelease.
            if channel != "nightly" and (order[2] < 3 or channel == "release" and row.get("prerelease")):
                continue
            published = instant(row.get("published_at"))
            require(published, f"malformed release for {rt}")
            assets = row.get("assets", [])
            require(isinstance(assets, list) and all(
                isinstance(asset, dict) and identifier(asset.get("name")) and identifier(asset.get("state", "uploaded"))
                for asset in assets), f"malformed release assets for {rt}")
            require(row.get("tarball_url") is None or isinstance(row["tarball_url"], str),
                    f"malformed release source for {rt}")
            candidates.append((published, order, row))
        latest = max(candidates, key=lambda entry: entry[:2])[2] if candidates else {}
        tag = latest.get("tag_name")
        artifact = target.replace("{tag}", tag) if tag else target
        assets = latest.get("assets", [])
        available = (bool(latest.get("tarball_url")) if target == "source" else
                     any(asset["name"] == artifact
                         and asset.get("state", "uploaded") == "uploaded" for asset in assets))
        result[rt] = {"channel": channel, "target_artifact": artifact, "tag": tag,
                      "published_at": latest.get("published_at"), "artifact_available": available,
                      "fetched_at": fetched, "fetch_host": saved.get("fetch_host"),
                      "fetch_command": saved.get("fetch_command"), **replay}
    return result


def stale_entries(mark):
    require(isinstance(mark, dict), "malformed STALE.json")
    also = mark.get("also", [])
    require(isinstance(also, list), "malformed STALE.json entries")
    entries = [mark, *also]
    for item in entries:
        require(isinstance(item, dict) and set(item) <= {"runtime", "shown", "newest", "seen_at", "also", "recorded"}
                and label_identifier(item.get("runtime"))
                and safe_prose(item["runtime"]) and isinstance(item.get("shown"), str) and isinstance(item.get("newest"), str)
                and instant(item.get("seen_at")), "malformed STALE.json entry")
        shown, newest = tag_order(release_tag(item["shown"])), tag_order(item["newest"])
        require(shown and newest and shown[0] == newest[0] and shown < newest, "invalid STALE.json release order")
        require(item is mark or "also" not in item, "nested STALE.json entries")
        if "recorded" in item:
            require(release_tag(item["recorded"]) == release_tag(item["newest"]), "invalid STALE.json recorded version")
    require(len({item["runtime"] for item in entries}) == len(entries), "duplicate STALE.json runtime")
    return entries


def stale_for(directory, versions):
    path = directory / "STALE.json"
    stale = []
    if path.exists() or path.is_symlink():
        for item in stale_entries(read_json(path)):
            rt = item["runtime"]
            require(rt in versions, "unknown STALE.json runtime")
            if release_tag(versions[rt]) != release_tag(item["newest"]):
                stale.append(item)
    return stale


def watch_pair(out, pair, path, pair_sha, snapshot, registry, lock, args, previous, row, queue_valid):
    mark_path = out / "STALE.json"
    marked = {item["runtime"]: item for item in stale_entries(read_json(mark_path))} if mark_path.exists() else {}
    require(marked.keys() <= {a["runtime"] for a in pair["arms"]}, "unknown STALE.json runtime")
    builds, changes, attention, stale = {}, [], [], []
    mark_changed = False
    for arm in pair["arms"]:
        if arm["version"] != "newest-release":
            continue
        rt, platform = arm["runtime"], platform_of(pair)
        old = current_build(arm, registry, lock, platform)
        pin = resolve(arm, old, registry, lock, pair)
        release = snapshot.observations[rt]
        state, reason = freshness(pin, release, pair["basis"].get("upstream_max_age_h", 24))
        newest = release["tag"]
        confirmed = (row.get(rt) or {}).get("version")
        last = marked.get(rt, {})
        if confirmed and release_tag(confirmed) == release_tag(last.get("newest")) and confirmed != last.get("recorded"):
            # Preserve completion after retiring the old table, including for later watch invocations.
            last["recorded"] = confirmed
            mark_changed = True
        shown = confirmed or last.get("recorded") or last.get("shown")
        if not shown and previous.get(rt, {}).get("artifact_available") and state == "up-to-date":
            shown = previous[rt].get("tag")
        shown = shown or pin["version"]
        high_water = [tag_order(t) for t in (last.get("newest"), release_tag(shown)) if tag_order(t)]
        if tag_order(newest) and any(k > tag_order(newest) for k in high_water):
            attention.append(f"UNWITNESSED:version-stale {rt} (release predates shown or marked version)")
            continue
        if state != "unwitnessed" and newest and shown and release_tag(shown) != release_tag(newest):
            stale.append(dict(runtime=rt, shown=shown, newest=newest, seen_at=release["fetched_at"]))
        if pair["held"]:
            continue
        if state == "asset-pending":
            attention.append(f"asset-pending {rt} {newest} {release['target_artifact']}")
            continue
        if state == "unwitnessed" and (reason != "missing or incomparable pinned version" or pin["version"]):
            attention.append(f"UNWITNESSED:version-stale {rt} ({reason})")
            continue
        if platform == "ios" and (state != "up-to-date" or release_tag(shown) != release_tag(newest)):
            attention.append(f"needs-signing {rt} {newest}")
            continue
        # Only a registered build with the same variant can replace the old one.
        build = old
        if state != "up-to-date":
            build = variant_build(old, newest)
        new_pin = resolve(arm, build, registry, lock, pair)
        if (not SHA.fullmatch(new_pin["binary_sha256"] or "") or not new_pin["registry_version"]
                or release_tag(new_pin["registry_version"]) != release_tag(newest)):
            attention.append(f"build-needed {rt} {newest}")
        else:
            builds[rt] = build
        if rt in builds and release_tag(shown) != release_tag(newest):
            changes.append(f"{rt} {shown or old} -> {newest}")
    if stale or mark_changed:
        updated = {item["runtime"] for item in stale}
        for item in marked.values():
            if item["runtime"] not in updated:
                stale.append({k: v for k, v in item.items() if k != "also"})
        mark = dict(stale[0])
        if len(stale) > 1:
            mark["also"] = stale[1:]
        write_text(mark_path, json_text(mark), "stale:" + str(resolved_path(path)))
    if pair["held"]:
        retire_outputs(out, path)
        until = instant(pair.get("reservation_held_until"))
        if until and until > dt.datetime.now(dt.timezone.utc):
            return 0, "held " + pair["held_reason"]
        return 4, "UNWITNESSED:reservation-expired-or-missing"
    if attention:
        retire_outputs(out, path)
        return 4, ", ".join(attention)
    if not changes and queue_valid is None:
        return 0, "up-to-date"
    if not changes and not queue_valid:
        retire_outputs(out, path)
        return 4, "invalid existing queue or plan"
    current = queue_valid if not changes else None
    plan = make_plan(pair, path, pair_sha, out, snapshot, registry, lock, args, builds, current=current)
    if plan["verdict"] != "OK":
        state = "retake-needed " + ", ".join(changes) if changes else "existing queue retired"
        return 4, state + " (plan blocked: " + ", ".join(plan["blocked"]) + ")"
    if not changes:
        return 0, "up-to-date"
    return 3, "retake-needed " + ", ".join(changes)


def definition_current(marker):
    path = Path(marker["definition_realpath"])
    try:
        if any(p.is_symlink() for p in (path, *path.parents)):
            return False
        pair, sha = read_digest(path)
        if sha is not None:
            validate(pair)
        return sha == marker["pair_sha256"]
    except (FileNotFoundError, NotADirectoryError):
        return False


def check_watch_metadata(directory, definition=None):
    entries = inventory(directory)
    mark = directory / "STALE.json"
    if mark.exists() or mark.is_symlink():
        entry = entries.get(receipt_name(mark, entries), {})
        owner = entry.get("owner", "")
        require(owner.startswith("stale:") and (definition is None or same_owner(owner, "stale:" + str(definition)))
                and owned_hash(mark, entry), f"unowned stale mark: {mark}")
        try:
            stale_entries(read_json(mark))
        except INPUT_ERRORS as error:
            raise ValueError(f"invalid stale mark {mark}: {error}") from error


def watched_labels(out, path, pair_sha):
    prov = provenance_input(out / "provenance.json")
    require(prov["pair"]["sha256"] == pair_sha and same_path(out / prov["definition_file"], path),
            f"different table definition: {out}")
    return prov["labels"] if prov["verdict"] == "OK" else {}


def same_release_snapshot(previous, observations, pair):
    fields = ("channel", "target_artifact", "tag", "published_at", "artifact_available")
    now = dt.datetime.now(dt.timezone.utc)
    max_age = pair["basis"].get("upstream_max_age_h", 24) * 3600
    for arm in pair["arms"]:
        if arm["version"] == "newest-release":
            rt = arm["runtime"]
            old, new = previous.get(rt), observations.get(rt)
            if not isinstance(old, dict) or not isinstance(new, dict) or any(old.get(k) != new.get(k) for k in fields):
                return False
            for entry in (old, new):
                fetched = instant(entry.get("fetched_at"))
                if not fetched or not 0 <= (now - fetched).total_seconds() <= max_age:
                    return False
    return True


def home_snapshot(out, definition):
    path = out / SNAPSHOT
    if file_version(path) is not None:
        entry = inventory(out).get(SNAPSHOT, {})
        require(same_owner(entry.get("owner"), "snapshot:" + str(resolved_path(definition))) and owned_hash(path, entry),
                f"unowned output file: {path} (expected the recorded owner, contents and inode)")
    return Snapshot.load(path)


def store_snapshot(out, definition, raw):
    observations = decode_json(raw)
    require(isinstance(observations, dict), "invalid upstream snapshot")
    previous = home_snapshot(out, definition)
    sha = digest(raw)
    if sha != previous.sha256:
        write_text(out / SNAPSHOT, raw, "snapshot:" + str(resolved_path(definition)))
    return Snapshot(out / SNAPSHOT, observations, sha)


def existing_queue(out, path, pair, sha, registry, lock):
    marker = report_marker(out)
    if marker and "QUEUE.txt" in marker["files"]:
        try:
            prior = read_json(out / "plan.json")
            validate_plan(prior, out / "plan.json", pair, path, sha, registry, lock)
            require(file_hash(out / "QUEUE.txt") == prior["queue_sha256"] and
                    file_hash(out / (pair_id(path) + ".cells")) == prior["cells_sha256"], "queue changed")
            return prior
        except INPUT_ERRORS:
            return False
    return None


def watch_home(out, path, pair, sha, observations, registry, lock, args):
    require(file_hash(path) == sha, "definition changed during fetch")
    check_watch_metadata(out, path)
    present = report_inventory(out, "report:" + str(resolved_path(path)), inventory(out))
    marker = report_marker(out)
    if present or marker:
        require(committed_files(out), INCOMPLETE)
    missing = [a["runtime"] for a in pair["arms"]
               if a["version"] == "newest-release" and a["runtime"] not in observations]
    require(not missing, "UNWITNESSED:version-stale (incomplete release fetch: " + ", ".join(missing) + ")")
    row = {}
    if marker and "provenance.json" in marker["files"]:
        try:
            row = watched_labels(out, path, sha)
        except INPUT_ERRORS as error:
            raise ValueError(f"stale table: {error}") from error
    pins = platform_registry(pair, registry, lock)
    queue = existing_queue(out, path, pair, sha, pins, lock)
    previous = home_snapshot(out, path)
    snapshot = previous
    if not previous.sha256 or not same_release_snapshot(previous.observations, observations, pair):
        snapshot = store_snapshot(out, path, json_text(observations).encode())
    rc, message = watch_pair(out, pair, path, sha, snapshot, pins, lock, args,
                             previous.observations, row, queue)
    if rc == 0 and row and not pair["held"] and previous.sha256 != snapshot.sha256:
        watched_labels(out, path, sha)
    return rc, message


def watch(args):
    if args.pair:
        paths = [args.pair]
    else:
        require(args.pairs_dir.is_dir(), f"missing pairs directory {args.pairs_dir}")
        paths = sorted(p for p in args.pairs_dir.iterdir() if p.name.casefold().endswith(".pair.json"))
    require(not args.out or len(paths) == 1, "--out needs one pair")
    registry = load_registry(args.pins)
    lock = read_json(ROOT / "environment.lock.json")["arms"]
    cache = {}
    status = 0
    for path in paths:
        try:
            out = table_directory(path, args.out)
            check_home(out, path)
            try:
                pair, sha = read_digest(path)
                validate(pair)
                observations = collect_snapshot(pair, lock, args.offline, cache)
            except INPUT_ERRORS:
                if out.is_dir():
                    with home_lock(out, path):
                        retire_outputs(out, path)
                raise
            with home_lock(out, path):
                try:
                    rc, message = watch_home(out, path, pair, sha, observations, registry, lock, args)
                    print(f"{pair_id(path)}: {message}")
                    status = max(status, rc)
                except INPUT_ERRORS:
                    retire_outputs(out, path)
                    raise
        except INPUT_ERRORS as error:
            print(f"NOTE: {path}: invalid-input: {error}")
            status = 4
    return status


def new_pair(args):
    ident = args.id
    require(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]*", ident), "invalid pair id")
    # Standard json preserves fractional basis settings as JSON numbers when copied.
    pair = json.loads(args.source.read_bytes(), object_pairs_hook=unique_keys, parse_constant=invalid_constant)
    validate(pair)
    by_name = {a["runtime"]: a for a in pair["arms"]}
    changed = set()
    for spec in args.arm_file:
        rt, sep, value = spec.partition("=")
        require(sep and rt in by_name and rt not in changed, f"unknown or repeated arm: {rt}")
        name, sha, size = value.split(",")
        require(name == Path(name).name and name not in (".", ".."), "model file needs a basename")
        by_name[rt]["file"] = {"name": name, "bytes": int(size), "sha256": sha}
        changed.add(rt)
    for arm in pair["arms"]:
        arm.pop("reference_sha256", None)
    pair.update(bits=None, accuracy=None, reference=None, accepted=[])
    pair["basis"]["sitting_tolerance_pct"] = None
    # The A-vs-A noise belongs to the builds and files it was measured with: a new pair measures its own.
    pair["basis"].pop("noise", None)
    folder = ROOT / "pairs/local"
    prompt = pair["basis"]["input"]
    if prompt["kind"] == "prompt":
        prompt["file"] = relative_path(args.source.parent / prompt["file"], folder)
    validate(pair)
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / (ident + ".pair.json")
    with staged_file(folder, json_text(pair).encode()) as staged:
        os.link(staged, dest)  # atomic create, including concurrent attempts
    print(dest)
    for rt, arm in by_name.items():
        print(f"accuracy-pending {rt}: score file")
        ext = Path(arm["file"]["name"]).suffix.lower()
        state = "accuracy-pending" if ext in (".gguf", ".litertlm") else "format-unsupported"
        print(f"{state} {rt}: tensor manifest ({ext})")
    print("accuracy-pending: reference score file")
    print("noise-pending: A-vs-A spread on the device (basis.noise)")
    print("owner-decision: max_loss\nowner-decision: sitting tolerance")
    return 0


def bind_plan(pair, pair_sha, path, plan_path, audit, runs, registry, lock):
    """Bind counted records to the preflight decision, including any waivers."""
    plan, plan_sha = read_digest(plan_path)
    bound = dict(pair)
    meta = {"plan_sha256": plan_sha, "upstream_sha256": plan.get("upstream_sha256"), "resolved": {}}
    if plan_sha is None:
        require(plan_path is None, f"MISMATCH:plan-off missing plan: {plan_path}")
        if pair["audience"] != "internal":
            audit.add("plan-missing", runs, "plan.json", None, "approved plan", None, required=True)
        return bound, meta
    pins = plan.get("resolved", {})
    try:
        validate_plan(plan, plan_path, pair, path, pair_sha, registry, lock)
    except INPUT_ERRORS as error:
        raise ValueError(f"MISMATCH:plan-off {error}") from error
    bound["planned_serial"] = plan["device_serial"]
    meta["plan_path"] = plan_path
    meta["resolved"] = pins
    bound["arms"] = []
    for arm in pair["arms"]:
        rt = arm["runtime"]
        pin = pins[rt]
        checks = [r for r in runs if r.arm == rt]
        if arm["version"] == "newest-release":
            arm = dict(arm, build=pin["build"])
        if platform_of(pair) == "android":
            arm = dict(arm, planned_model_id=pin["model_id"])
        bound["arms"].append(arm)
        for run in checks:
            for key, actual in (("version", run.data.get("engineVersion")),
                                ("build", run.data.get("conditions", {}).get("engineBuild")),
                                ("model_sha256", run.data.get("model", {}).get("sha256"))):
                audit.equal("plan-off", run, key, actual, pin[key], required=True)
            if pin.get("binary_sha256"):
                audit.equal("plan-off", run, "binary_sha256", run.data.get("engineArtifact"),
                            pin["binary_sha256"], required=True)
    # Reapply the pair's decisions at table time, using only actual record
    # digests for their scope. This also propagates the expiry to fill.
    for mark in plan["marks"]:
        audit.add(mark["slug"], [r for r in runs if r.arm == mark["arm"]], "accepted in plan", None,
                  "preflight evidence", None)
    return bound, meta


def recorded_labels(arms, runs):
    labels = {}
    for arm in arms:
        group = [r for r in runs if r.arm == arm]
        label = {}
        for key, values in (("version", [r.data.get("engineVersion") for r in group]),
                            ("file", [r.data.get("model", {}).get("file") for r in group])):
            if values and identifier(values[0]) and all(v == values[0] for v in values):
                label[key] = values[0]
        labels[arm] = label
    return labels


def verify_campaigns(campaigns):
    for campaign in campaigns:
        require("files" in campaign, "missing campaign evidence: run pair table again")
        require("source" in campaign and "realpath" in campaign, "missing campaign paths: run pair table again")
        root = Path(campaign["source"])
        require(root.is_absolute(), "missing campaign source path: run pair table again")
        physical = Path(campaign["realpath"])
        require(physical.is_dir() and not any(p.is_symlink() for p in (physical, *physical.parents))
                and root.is_dir() and root.samefile(physical),
                f"MISMATCH:evidence-changed {root}: campaign path now points elsewhere: run pair table again")
        expected = campaign["files"]
        try:
            current = {p.relative_to(root).as_posix() for p in capture_paths(root)}
            for name in sorted(current | expected.keys()):
                require(name in current and name in expected and file_hash(root / name) == expected[name],
                        f"MISMATCH:evidence-changed {root / name}: run pair table again")
        except OSError as error:
            raise ValueError(f"MISMATCH:evidence-changed {error.filename or root}: run pair table again") from error


def verify_files(directory, receipts):
    for receipt in receipts:
        path = directory / receipt["path"]
        require(path.is_file(), f"UNWITNESSED:evidence-missing {path}")
        if "source" in receipt:
            source = directory / receipt["source"]
            require(source.is_file(), f"UNWITNESSED:evidence-missing {source}")
            require(same_path(source, path), f"MISMATCH:evidence-changed {source}")
        require(file_hash(path) == receipt["sha256"], f"MISMATCH:evidence-changed {path}")


def provenance_input(path):
    require(same_path(path, path.parent / "provenance.json"), "regenerate with pair table")
    require_complete(path.parent, "provenance.json")
    prov = read_json(path)
    require("checks" in prov and "evidence_files" in prov, "regenerate with pair table")
    require(prov.get("audience") in ("internal", "shared", "public"), "invalid provenance audience")
    hashes = defaultdict(set)
    for record in prov["records"]:
        hashes[record["runtime"]].add(record.get("model_sha256"))
    if prov["verdict"] == "HELD":
        require(not prov["values"] and not prov["marks"], "invalid held row")
    else:
        verify_decision(prov, prov["checks"], prov["marks"], prov["audience"], hashes)
    require(prov.get("evidence_sha256") == evidence_digest(prov), "edited provenance")
    verify_campaigns(prov["campaigns"])
    verify_files(path.parent, prov["evidence_files"])
    table_bytes = path.with_name("TABLE.md").read_bytes()
    require(digest(table_bytes) == prov["table_sha256"], "TABLE.md does not match provenance")
    if prov["verdict"] == "OK":
        require(table_bytes.endswith((value_binding(prov) + "\n").encode()), "table values differ from provenance")
    pair_file = path.parent / prov["definition_file"]
    require(pair_file.samefile(report_marker(path.parent)["definition_realpath"]), "definition changed")
    pair, pair_sha = read_digest(pair_file)
    require(pair_sha == prov["pair"]["sha256"] and pair["audience"] == prov["audience"], "definition changed")
    if prov["audience"] != "internal" or prov.get("plan_sha256"):
        require(prov.get("plan_sha256") and prov.get("plan_file"), "missing plan digest or path")
        require(prov["plan_file"] == "plan.json", "plan outside the pair home: run pair table again")
        plan_path = path.parent / prov["plan_file"]
        plan, sha = read_digest(plan_path)
        require(sha == prov["plan_sha256"], "approved plan missing or changed")
        validate_plan(plan, plan_path, pair, pair_file, pair_sha)
        require(plan["upstream_sha256"] == prov["upstream_sha256"], "different snapshot digest")
    return prov


def hole_key(expression, ident, arms):
    # The explicit three-field spelling also represents otherwise ambiguous dotted names.
    if "|" in expression:
        parts = expression.split("|")
        require(len(parts) == 3 and parts[0] == ident and parts[1] in arms, "unknown structured pair hole")
        return tuple(parts)
    # Match arm boundaries first. A literal arm ending in '.ratio' is distinct
    # from its prefix; reject the legacy spelling if it has two interpretations.
    require(expression.startswith(ident + "."), f"unknown pair in hole: {expression}")
    tail = expression[len(ident) + 1:]
    matches = [(ident, arm, tail[len(arm) + 1:]) for arm in arms if tail.startswith(arm + ".")
               and tail[len(arm) + 1:] in ("prefill", "decode", "ratio.prefill", "ratio.decode", "version", "file")]
    require(len(matches) == 1, f"unknown or ambiguous pair hole: {expression}")
    return matches[0]


def fill(args, prov, stale):
    require(prov["verdict"] == "OK", "fill requires an OK row")
    ident = pair_id(Path(prov["pair"]["file"]))
    kind = {"synthetic-protocol": "protocol", "real-text": "real-text"}[prov["row_kind"]]
    require(args.claim in (None, kind), f"{args.claim} claim requires matching provenance")
    labels = prov.get("labels", {})
    versions = {rt: label.get("version") for rt, label in labels.items()}
    stale = stale or prov.get("stale", [])
    require(not stale or prov["audience"] == "internal", "STALE: retake required")
    if args.fresh:
        require("policies" in prov, "freshness requires provenance with release policies")
        snapshot, _ = read_digest((args.upstream or args.provenance.parent / SNAPSHOT) if args.fresh is True else args.fresh)
        for rt in prov["arms"]:
            pin = {"version": versions.get(rt), "policy": prov["policies"][rt]}
            pin["channel"], pin["target_artifact"] = prov["targets"][rt]
            state, _ = freshness(pin, snapshot.get(rt), Decimal(str(prov["upstream_max_age_h"])))
            require(state in ("up-to-date", "fixed", "asset-pending"), f"{rt}: {state}")
    holes = {}
    for literal in prov["literals"]:
        key = (literal["pair"], literal["arm"], literal["metric"])
        require(key not in holes and labels[key[1]][key[2]] == literal["text"], "inconsistent literal")
        holes[key] = literal["text"]
    for value in prov["values"]:
        if value.get("cohort") != "Pooled" or value["metric"] not in METRICS:
            continue
        key = tuple(value["key"][k] for k in ("pair", "arm", "metric"))
        require(key not in holes, "duplicate value key")
        # A ratio hole carries the table's within-noise mark with it (table_values, ratio_printed).
        expected = ratio_printed(value) if value["unit"] == "x" else printed(Fraction(value["unrounded"]))
        require(value["printed"] == expected and (value["unit"] != "x" or value.get("within_noise") == within_noise(value)),
                "inconsistent printed table value")
        holes[key] = value["printed"]
    pattern = re.compile(r"\[\[pair:([^\[\]\n]+)\]\]")
    template = args.template.read_text()
    remainder = pattern.sub(" ", template)
    require("[[pair:" not in remainder, "malformed pair hole")
    files = {item["text"] for item in prov["literals"] if item["metric"] == "file"}
    for filename in sorted(files, key=len, reverse=True):
        remainder = omit_file(remainder, filename)
    for rt in prov["arms"]:
        if label_identifier(rt):
            remainder = omit_literal(remainder, rt)
    require(not list(tokens(remainder)), "typed number in template: use a pair hole")

    def substitute(match):
        key = hole_key(match[1], ident, prov["arms"])
        require(key in holes, f"unknown or unwitnessed pair hole: {match[1]}")
        return holes[key]

    filled = pattern.sub(substitute, template)
    if stale:
        filled = "Stale comparison.\n" + filled
    if quote_check(filled, prov, [], kind, literals=[item["text"] for item in prov["literals"]]):
        return 1
    definition = args.provenance.parent / prov["definition_file"]
    write_text(args.out, filled, "filled-draft:" + str(resolved_path(definition)), args.provenance.parent)
    return 0


def table_directory(pair_path, out):
    ident = pair_id(pair_path)
    return out or ROOT / "results/pairs" / ident


def plan_inputs(args):
    pair, sha = read_digest(args.pair)
    require(sha, f"missing pair definition: {args.pair}")
    validate(pair)
    lock = read_json(ROOT / "environment.lock.json")["arms"]
    registry = platform_registry(pair, load_registry(args.pins), lock)
    return pair, sha, registry, lock


def record_command(args, *, validate_only=False):
    pair, pair_sha = read_digest(args.pair)
    validate(pair)
    if args.plan:
        require_complete(args.plan.parent, "plan.json")
        require(args.plan.is_file() and args.plan.samefile(args.plan.parent / "plan.json"),
                f"MISMATCH:plan-off different plan file: {args.plan}")
    if args.cmd == "table" and pair["held"]:
        require(not args.plan, "MISMATCH:plan-off held pair cannot use an approved plan")
        out = args.out
        stale_for(out, {a["runtime"]: None for a in pair["arms"]})
        report = {"pair_sha256": pair_sha, "verdict": "HELD", "records": [], "marks": [], "checks": {"capped": []}}
        verdict = table(pair, args.pair, [], report, out, validate_only)
        if not validate_only:
            print(verdict)
        return 1
    audit = Audit()
    registry = load_registry(args.pins, audit)
    lock = registry_document(ROOT / "environment.lock.json", audit)["arms"] if args.plan else {}
    sources = [(source, resolved_path(source)) for source in args.campaign]
    campaigns = distinct_paths([physical for _, physical in sources])
    arms = [a["runtime"] for a in pair["arms"]]
    sittings = [load_runs(c, arms, i, audit, pair.get("ignore_runtimes", {}))
                for i, c in enumerate(campaigns, 1)]
    runs = [r for sitting in sittings for r in sitting]
    plan_registry = platform_registry(pair, registry, lock) if args.plan else registry
    bound, meta = bind_plan(pair, pair_sha, args.pair, args.plan, audit, runs, plan_registry, lock)
    labels = recorded_labels(arms, runs)
    stale = stale_for(args.out, {rt: labels[rt].get("version") for rt in arms})
    if stale and pair["audience"] != "internal":
        audit.add("version-stale", runs, "STALE.json", stale, "current row", False)
    report = check(bound, args.pair.parent, sittings, registry, audit)
    report.update(meta, stale=stale, pair_sha256=pair_sha)
    report.update(row_kind=row_kind(pair), campaigns=[{"sitting": i, "directory": c.name}
                                                      for i, c in enumerate(campaigns, 1)])
    if args.cmd == "table":
        out = args.out
        report["evidence_files"] = audit.receipts(ROOT if validate_only else out)
        report["campaigns"] = [
            dict(sitting=i, directory=relative_path(campaign, out), source=str(source.absolute()),
                 realpath=str(campaign), files=audit.campaign_files[campaign])
            for i, campaign in enumerate(campaigns, 1)
            for source, physical in sources if same_path(physical, campaign)
        ]
        verdict = table(pair, args.pair, sittings, report, out, validate_only)
    else:
        verdict = "HELD" if pair["held"] else report["verdict"]
        if args.json and not validate_only:
            payload = dict(report, verdict=verdict)
            if verdict != "OK":
                payload["diagnostic_not_quotable"] = {k: payload.pop(k) for k in ("checks", "records")}
                payload["values"] = []
            write_text(args.json, json_text(payload), "check-result:" + str(resolved_path(args.pair)), args.out)
    if validate_only:
        return int(verdict != "OK")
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


def main(argv=None):
    parser = argparse.ArgumentParser(prog="pair", description=__doc__, allow_abbrev=False)
    sub = parser.add_subparsers(dest="cmd", required=True)
    for cmd in ("check", "table"):
        p = sub.add_parser(cmd)
        p.add_argument("pair", type=Path)
        p.add_argument("campaign", type=Path, nargs="+")
        p.add_argument("--pins", type=Path, help="additional Android engine pin entries")
        p.add_argument("--plan", type=Path)
        if cmd == "check":
            p.add_argument("--json", type=Path)
        p.add_argument("--out", type=Path, help="pair home (default: results/pairs/<pair name>)")
    p = sub.add_parser("plan")
    p.add_argument("pair", type=Path)
    p.add_argument("--out", type=Path)
    p.add_argument("--snapshot", "--upstream", type=Path, help="read-only release snapshot to copy into the pair home")
    g = sub.add_parser("run-cell-guard")
    g.add_argument("plan", type=Path)
    g.add_argument("command", nargs=argparse.REMAINDER)
    w = sub.add_parser("watch")
    w.add_argument("pair", nargs="?", type=Path)
    w.add_argument("--out", type=Path)
    w.add_argument("--pairs-dir", type=Path, default=ROOT / "pairs/local")
    w.add_argument("--offline", type=Path)
    for command in (p, w):
        command.add_argument("--pins", type=Path)
        command.add_argument("--files-dir", type=Path)
    f = sub.add_parser("fill")
    f.add_argument("template", type=Path)
    f.add_argument("provenance", type=Path)
    f.add_argument("--out", type=Path, required=True)
    f.add_argument("--claim", choices=("real-text", "protocol"))
    f.add_argument("--fresh", nargs="?", const=True, type=Path, metavar="SNAPSHOT")
    f.add_argument("--upstream", type=Path)
    n = sub.add_parser("new")
    n.add_argument("id")
    n.add_argument("--from", dest="source", type=Path, required=True)
    n.add_argument("--arm-file", action="extend", nargs="+", default=[])
    q = sub.add_parser("quote-check")
    q.add_argument("text", type=Path)
    q.add_argument("provenance", type=Path)
    q.add_argument("--claim", choices=("real-text", "protocol"), default="protocol")
    q.add_argument("--allow", nargs="+", action="extend", default=[], metavar="LITERAL",
                   help="whole ISO dates, protocol token counts, or witnessed build names")
    for command in sub.choices.values():
        command.allow_abbrev = False
    argv = sys.argv[1:] if argv is None else argv
    try:
        args = parser.parse_args(argv)
        if args.cmd == "run-cell-guard":
            return run_cell_guard(args)
        if args.cmd == "watch":
            return watch(args)
        if args.cmd == "new":
            return new_pair(args)
        if args.cmd in ("fill", "quote-check"):
            out = args.provenance.parent
            require(out.is_dir(), INCOMPLETE)
            with output_lock(out):
                prov = provenance_input(args.provenance)
                versions = {rt: prov.get("labels", {}).get(rt, {}).get("version") for rt in prov["arms"]}
                stale = stale_for(out, versions)
                require(not stale or prov["audience"] == "internal", "STALE: retake required")
                if args.cmd == "fill":
                    check_home(out, out / prov["definition_file"])
                    args.out = home_file(out, args.out)
                    return fill(args, prov, stale)
                return quote_check(args.text.read_text(), prov, args.allow, args.claim)
        out = args.out = table_directory(args.pair, args.out)
        if args.cmd in ("check", "table"):
            if args.plan:
                require(same_path(args.plan.parent, out), "MISMATCH:plan-off plan outside the pair home")
            if args.cmd == "check" and args.json:
                args.json = home_file(out, args.json)
            elif not out.is_dir():
                if args.cmd == "check":
                    return record_command(args)
                record_command(args, validate_only=True)
            with home_lock(out, args.pair):
                try:
                    return record_command(args)
                except INPUT_ERRORS as error:
                    if args.cmd == "check" and args.json:
                        payload = {"verdict": "NO NUMBER (invalid-input)", "error": str(error), "values": [], "builds": []}
                        write_text(args.json, json_text(payload), "check-result:" + str(resolved_path(args.pair)), out)
                    raise
        pair, pair_sha, registry, lock = plan_inputs(args)
        raw = None
        if args.snapshot:
            require(args.snapshot.is_file(), f"missing release snapshot: {args.snapshot}")
            if resolved_path(args.snapshot).parent == resolved_path(out) and not same_path(args.snapshot, out / SNAPSHOT):
                standalone_destination(args.snapshot)
            raw = args.snapshot.read_bytes()
            require(isinstance(decode_json(raw), dict), "invalid upstream snapshot")
        with home_lock(out, args.pair):
            try:
                require(file_hash(args.pair) == pair_sha, "definition changed during planning")
                report_inventory(out, "report:" + str(resolved_path(args.pair)), inventory(out))
                snapshot = home_snapshot(out, args.pair)
                if raw is not None or snapshot.sha256 is None:
                    snapshot = store_snapshot(out, args.pair, raw if raw is not None else b"{}\n")
                plan = make_plan(pair, args.pair, pair_sha, out, snapshot, registry, lock, args)
                print((out / "PLAN.md").read_text(), end="")
                return int(plan["verdict"] != "OK")
            except INPUT_ERRORS:
                retire_outputs(out, args.pair)
                raise
    except INPUT_ERRORS as error:
        print(f"NO NUMBER (invalid-input): {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

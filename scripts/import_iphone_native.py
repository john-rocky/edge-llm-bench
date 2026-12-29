#!/usr/bin/env python3
"""Reconcile attached-iPhone native launches with ResultStore files and console lines."""
import argparse
import csv
import json
import math
import os
import uuid
from collections import Counter, defaultdict
from pathlib import Path

import record_conditions
from bench_common import TEXT_PROMPT, text_prompt
from import_native_benchmark import ONE_ENGINE, family_of, parse, to_schema_v1

INSTRUMENT = {
    "llama.cpp": "llama.cpp LlamaCppRuntime.nativeBenchmark",
    "mlx-swift": "mlx-swift MLXRuntime.nativeBenchmark",
    "litert-lm": "litert-lm native benchmark()",
}
STATIC_DEVICE = ("modelIdentifier", "systemName", "systemVersion", "physicalMemoryMB",
                 "processorCount", "buildConfiguration")


def read_records(campaign):
    records = []
    for path in sorted((campaign / "device-jsonl").glob("*.json")):
        try:
            row = json.loads(path.read_text())
            if isinstance(row, dict) and row.get("schemaVersion") == 1:
                records.append((path, row))
        except (OSError, ValueError) as exc:
            print(f"{path}: {exc}")
    return records


def console_name(arm, model, task):
    stem = f"{arm}_{model}_{task}".replace(".", "_").replace("/", "_")
    return f"console_{stem}.txt"


def read_launches(campaign):
    # Older ledgers did not name the console, and interleaved both LiteRT backends
    # in the same file. ok counts lines appended by this launch, including a short one.
    offsets = Counter()
    launches = []
    positions = Counter()
    with (campaign / "native_launches.tsv").open() as ledger:
        for row in csv.reader(ledger, delimiter="\t"):
            start, end, arm, model, task, runs, ok, _ = row[:8]
            family = arm.removesuffix("-cpu")
            if family not in INSTRUMENT:
                continue
            legacy = len(row) == 8 and family == "litert-lm"
            log = row[8] if len(row) > 8 else console_name(family if legacy else arm, model, task)
            positions[log] += int(ok) > 0
            launches.append((start, end, arm, model, task, int(runs), int(ok),
                             log, offsets[log], legacy, positions[log]))
            offsets[log] += int(ok)
    return launches


def fallback_identity(records, arm, model, device_id, catalog):
    # All sources are in this campaign. More than one device or engine build
    # without an unambiguous identity leaves a gap instead of picking the latest.
    same_arm = [(p, r) for p, r in records if r.get("runtime") == arm
                and (r.get("device") or {}).get("modelIdentifier") == device_id]
    pins = {(r["engineVersion"], r.get("engineArtifact")) for _, r in same_arm if r.get("engineVersion")}
    device = {"modelIdentifier": device_id} if device_id else {}
    for key in STATIC_DEVICE:
        values = {r["device"][key] for _, r in same_arm if key in r["device"]}
        if len(values) == 1:
            device[key] = values.pop()
    template = {"runtime": arm, "device": device, "model": {"id": model}}
    if len(pins) == 1:
        template["engineVersion"], template["engineArtifact"] = pins.pop()
    models = [r["model"] for _, r in same_arm if r.get("model", {}).get("id") == model]
    if not models:
        models = [m for m in catalog.get(arm.removesuffix("-cpu"), [])
                  if isinstance(m, dict) and m.get("id") == model]
    for key in ("primaryFile", "quantization"):
        values = {m[key] for m in models if m.get(key)}
        if len(values) == 1:
            template["model"][key] = values.pop()
    return template, [p.name for p, _ in same_arm]


def reconcile(campaign, last=False, catalog=None):
    records = read_records(campaign)
    ids = {r["device"]["modelIdentifier"] for _, r in records if (r.get("device") or {}).get("modelIdentifier")}
    session = campaign / "SESSION.json"
    device_id = json.loads(session.read_text()).get("device_identifier") if session.exists() else None
    if not device_id and len(ids) == 1:
        device_id = next(iter(ids))
    launches = read_launches(campaign)
    consoles = {}
    for start, end, arm, model, task, runs, ok, log, offset, legacy, position in (launches[-1:] if last else launches):
        label = f"{start} {arm} {model} {task}"
        # ResultStore's timestamp is UTC ISO8601 at whole-second precision.
        # Require the cell, launch interval, and per-call index; counts for
        # unrelated or earlier captures cannot satisfy a missing run.
        text = log.endswith("_prompt-text.txt")
        present, peers = set(), []
        for _, row in records:
            conditions = row.get("conditions", {})
            run = conditions.get("run")
            if (row.get("runtime") == arm and row.get("model", {}).get("id") == model
                    and row.get("task") == task and text_prompt(row) == text and start <= row.get("timestamp", "") <= end
                    and (not device_id or row.get("device", {}).get("modelIdentifier") == device_id)
                    and conditions.get("runs") == runs and isinstance(run, int) and 1 <= run <= runs):
                present.add(run)
                peers.append(row)
        print(f"NATIVE_PULL {label} records={len(present)}/{runs} missing={runs - len(present)}")
        path = campaign / log
        if path not in consoles:
            consoles[path] = list(parse(path)) if path.is_file() else []
        rows = consoles[path][offset:offset + ok]
        by_run = defaultdict(list)
        for i, rec in enumerate(rows, offset + 1):
            f = rec["fields"]
            # a line without runtime= is LiteRT-LM's on the GPU (the builds before 2026-11, import_native_benchmark.py)
            if (family_of(rec) == arm and rec["model"] == model
                    and (TEXT_PROMPT in (f.get("harness") or "")) == text
                    and task == f"native-benchmark-{rec['prefill_cfg']}x{rec['decode_cfg']}"
                    and f.get("runs") == str(runs) and f.get("run", "").isdigit()):
                by_run[int(f["run"])].append((i, rec))

        like, identity_sources = fallback_identity(records, arm, model, device_id, catalog or {})
        # Only siblings of this launch can attest to the bytes the missing call used.
        identities = {(r["model"].get("hfRepoId"), record_conditions.file_name(r),
                       r.get("modelRevision"), r["model"].get("sha256")) for r in peers}
        if device_id and len(identities) == 1:
            repo, filename, revision, digest = identities.pop()
            if repo:
                like["model"]["hfRepoId"] = repo
            if filename:
                like["model"]["primaryFile"] = filename
            if revision:
                like["modelRevision"] = revision
            if digest:
                like["model"]["sha256"] = digest
        family = arm.removesuffix("-cpu")
        entry = "--litert-native-benchmark" if legacy else f"--task {task}"
        instrument = f"{INSTRUMENT[family]} via BenchmarkApp {entry}"
        for run in range(1, runs + 1):
            lines = by_run[run]
            if len(lines) != 1:
                if run not in present:
                    print(f"NATIVE_IMPORT_PENDING {label} run={run} matching_console_lines={len(lines)}")
                continue
            i, rec = lines[0]
            name = f"native_{path.stem.removeprefix('console_')}_{i}.json"
            admitted = campaign / "app-path-native" / name
            incomplete = campaign / "native-incomplete" / name
            if run in present:
                # A later pull can recover the app's original. Retire only the
                # console fallback for this exact line, leaving one postable record.
                admitted.unlink(missing_ok=True)
                incomplete.unlink(missing_ok=True)
                continue
            if ONE_ENGINE in rec["fields"].get("harness", ""):  # as BenchmarkApp.swift words it
                instrument = instrument.replace("native benchmark()", "forced benchmark on one engine")
            row = to_schema_v1(rec, Path(log), like, start, position, instrument)
            row["id"] = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{device_id}/{label}/{log}/{i}")).upper()
            row["provenance"].update(consoleLine=rec["line"], identityRecords=identity_sources)
            if family == "mlx-swift":
                # The attached app prints none of the Mac CLI-only MLX conditions.
                row["conditions"] = {k: v for k, v in row["conditions"].items()
                                     if k in ("instrument", "launchIndex", "run", "runs", "passState")}
            for key in ("engineVersion", "engineArtifact"):
                if row[key] is None:
                    del row[key]
            if row["model"].get("file") is None:
                row["model"].pop("file", None)
            identity = ((row["model"]["sha256"], "same launch") if row["model"].get("sha256")
                        else record_conditions.on_the_hub(row))
            record_conditions.add_machine(row)
            record_conditions.fill(row, None, None, *identity)
            gaps = [key for key, value in (("engineVersion", row.get("engineVersion")),
                    ("model.quantization", row["model"].get("quantization")),
                    ("device.modelIdentifier", device_id)) if not value]
            measured = row["metrics"]
            for key, field in (("promptTokenCount", "prefill_tokens"), ("generatedTokenCount", "decode_tokens"),
                               ("promptTokensPerSecond", "prefill_tok_s"), ("decodeTokensPerSecond", "decode_tok_s"),
                               ("coldRun", "cold")):
                value = measured.get(key)
                raw = rec["fields"].get(field, "")
                if key == "coldRun":
                    valid = raw in ("0", "1")
                elif key.endswith("Count"):
                    valid = raw.isdigit() and int(raw) > 0
                else:
                    valid = value is not None and math.isfinite(value) and value > 0
                if not valid:
                    gaps.append(key)
                    measured.pop(key, None)
            target, other = (incomplete, admitted) if gaps else (admitted, incomplete)
            if gaps:
                row["provenance"]["missingFields"] = gaps
            target.parent.mkdir(exist_ok=True)
            staging = target.with_suffix(".tmp")
            staging.write_text(json.dumps(row, indent=2, sort_keys=True) + "\n")
            staging.replace(target)
            other.unlink(missing_ok=True)
            print(f"{'NATIVE_IMPORT_PENDING' if gaps else 'NATIVE_IMPORTED'} {label} run={run} "
                  f"{target.relative_to(campaign)}" + (f" missing={','.join(gaps)}" if gaps else ""))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("campaign", type=Path)
    parser.add_argument("--last", action="store_true", help="check the just-finished launch")
    parser.add_argument("--catalog", type=Path, default=os.environ.get("CATALOG_JSON"))
    args = parser.parse_args()
    catalog = json.loads(args.catalog.read_text()) if args.catalog else {}
    reconcile(args.campaign, args.last, catalog.get("models", catalog))

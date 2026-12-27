#!/usr/bin/env python3
"""Compare the LiteRT-LM CPU settings and GPU within a sitting of a phone's YNNPACK on/off list."""
import argparse
import csv
import json
import math
import re
import sys
from collections import defaultdict
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal
from pathlib import Path
from statistics import median

from build_summary import cpu_set, first_ever_of, text_check_of
from bench_common import file_is
import list_copy
import published_devices
import run_flags
import stored_reply
from validate_cells import parse_line

ROOT = Path(__file__).resolve().parents[1]
ARMS = {"litert-lm-cpu": "on", "litert-lm-cpu-ynnpack": "on", "litert-lm-cpu-xnnpack": "off", "litert-lm-gpu": "gpu"}
SIDES = ("on", "off", "gpu")
PURPOSE = "ynnpack-onoff"
TERMINAL_WORDS = {"crashes", "answer repeats itself", "answer check failed"}
CRASH_FLAGS = {f"engine-exit-{128 + signal}" for signal in (4, 6, 7, 8, 11)}      # the engine's own signals; 137 and 143 are a launch that was ended
LIST = re.compile(r"ynnpack-onoff-v1-(?P<phone>\w+)-(?P<tag>[\w.-]+)-android\.cells")
IDENTITY = ("device", "model_id", "model_file", "engine_version", "campaign")
METRICS = ("prefill", "decode")
STATS = ("median", "min", "max")
FIELDS = [*IDENTITY, "engine_artifact", "task", "context_tokens"]
for side in SIDES:
    FIELDS += [f"{side}_launches"] + [f"{side}_{m}_{stat}" for m in METRICS for stat in STATS]
FIELDS += ["on_word", "off_word", "ratio_prefill", "ratio_decode", "why_no_ratio",
           "file_bytes", "file_sha256", "day", "rest_seconds", "start_limit_c", "on_start_clock_pct", "off_start_clock_pct", "gpu_word"]


def repeats(text):
    """Look for consecutive copies at the end of the answer."""
    tail = text.strip().casefold()[-8192:]
    previous, _, last_line = tail.rpartition("\n")
    if (last_line.lstrip().startswith("|") or last_line.count(" | ") >= 2 or "\t" in last_line
            or 0 < last_line.count(",") == previous.rsplit("\n", 1)[-1].count(",")):
        return False

    parts = re.split(r"(?<!\S)([0-9]{1,3})[.)](?=\s|$)", tail)
    numbers = list(map(int, parts[1::2]))
    items = [" ".join(item.split()).rstrip(".!?…") for item in parts[2::2]]
    for copies in (4, 3, 2):
        if len(items) < copies:
            continue
        recent = numbers[-copies:]
        steps = {b - a for a, b in zip(recent, recent[1:])}
        if steps not in ({0}, {1}):
            continue
        *whole, last = items[-copies:]
        first = whole[0]
        if copies == 4 and not any(items[-4:]):
            return True
        # Two complete equal items can be deliberate. A cut copy must show the same words.
        if (any(c.isalpha() for c in first) and all(item == first for item in whole)
                and last and first.startswith(last)
                and (copies >= 3 or last != first and len(last.split()) >= 3)):
            return True

    for end in dict.fromkeys((" " + tail, " " + tail.rstrip(".!?…"))):
        for size in range(1, len(end) // 3 + 1):
            piece = end[-size:]
            copies = 4 if piece.isalpha() and size <= 3 else 3
            if end.endswith(piece * copies) and any(c.isalpha() for c in piece):
                lines = (piece * copies).splitlines()
                if len(lines) == 1 or not any(re.match(r"\s*(?:[-*+] |\d+[.)] |\|)", line) for line in lines):
                    return True
    return False


def read_object(path):
    try:
        return mapping(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return {}


def answer_word(rows):
    if any(CRASH_FLAGS & set(run_flags.row_flags(row)) for row in rows):
        return "answer not on record"      # a good reply beside a crash proves nothing; "crashes" is said by the speed launches, comparison() below
    words = set()
    for row in rows:
        flags = run_flags.row_flags(row)
        check, _, reasons = (row.get("text_check") or "").partition(":")
        reply = row.get("reply")
        if any(flag.startswith("engine-exit-") and flag != "engine-exit-0" for flag in flags):
            continue      # ended from outside: no reply
        if (any(run_flags.SAME.get(flag, flag) == run_flags.REPEATS for flag in [*flags, *reasons.split(",")])
              or reply and repeats(reply)):
            words.add("answer repeats itself")
        elif check == "FAIL":
            words.add("answer check failed")
        elif check in ("PASS", "MARKED") or reply and reply.strip():
            words.add("")
    return next((word for word in ("answer repeats itself", "answer check failed", "") if word in words),
                "answer not on record")


def written(value, places="0.01", rounding=ROUND_HALF_UP):
    return str(Decimal(value).quantize(Decimal(places), rounding))


def number(value):
    try:
        n = float(value)
        return n if math.isfinite(n) else None
    except (TypeError, ValueError, OverflowError):
        return None


def second_pass(row):
    if (row.get("cold_run") or "").lower() == "true":
        return False
    if row.get("launch_pass") or row.get("counted_pass"):
        return row.get("launch_pass") == row.get("counted_pass") == "2"
    # The Android warm native runner has always saved just its measured iteration.
    return "__warm_" in Path(row.get("source") or "").name


def launches(rows):
    found = {}
    for i, row in enumerate(rows):
        if (row.get("first_ever") == "True" or not second_pass(row)
                or {"warm-start", "start-temperature-unread"} & set(run_flags.row_flags(row))
                or row.get("start_limit_c") is not None and row.get("start_temperature_c") is None
                or run_flags.left_out(row)):
            continue
        rates = [number(row.get(f"{metric}_tps")) for metric in METRICS]
        if all(rate is not None and rate > 0 for rate in rates):
            source = row.get("source")
            launch = row.get("launch_index") or ((source, row.get("source_record")) if source else i)
            found.setdefault(launch, (row, rates))
    return list(found.values())


def one(values):
    values = set(values)
    return next(iter(values)) if len(values) == 1 else None


def comparison(identity, cell, speed, answers, group, problems=()):
    artifact, task, context = cell
    result = dict(zip(IDENTITY, identity), engine_artifact=artifact, task=task, context_tokens=context)
    pools = {side: launches(rows) for side, rows in speed.items()}
    crashed = {side for side, rows in speed.items()
               if len(rows) > 1 and all(CRASH_FLAGS & set(run_flags.row_flags(row)) for row in rows)}
    words = {side: "crashes" if side in crashed else answer_word(answers.get(side, [])) for side in ("on", "off")}
    medians = {}
    counted = {}
    for side in SIDES:
        samples = pools.get(side, []) if not words.get(side) else []
        counted[side] = [row for row, _ in samples]
        result[f"{side}_launches"] = len(samples) if speed.get(side) and not words.get(side) else ""
        for metric, rates in zip(METRICS, zip(*(rates for _, rates in samples))):
            rates = [Decimal(str(rate)) for rate in rates]
            medians[side, metric] = median(rates)
            for stat, value in zip(STATS, (medians[side, metric], min(rates), max(rates))):
                result[f"{side}_{metric}_{stat}"] = written(value)
    result.update({f"{side}_word": word for side, word in words.items()})
    if "gpu" in crashed:
        result["gpu_word"] = "crashes"

    reasons = list(problems) or [f"{side}: {word}" for side, word in words.items() if word]
    if any(not row.get("round_number") for rows in counted.values() for row in rows):
        reasons.append("one side was measured again on its own")
    for side in ("on", "off"):
        if not problems and side not in crashed and len(pools.get(side, ())) < 2:
            reasons.append(f"{side}: fewer than two launches")
    cpu = [row for side in ("on", "off") for row in counted[side]]
    clocks = {number(row.get("cpu_cap_pass_start_drop_pct")) for row in cpu}
    rests = {row.get("rest_seconds") for row in cpu}
    limits = {row.get("start_limit_c") for row in cpu}
    result["file_sha256"] = one(r.get("model_sha256") for r in group)
    result["file_bytes"] = one(r.get("model_bytes") for r in group) if result["file_sha256"] else None
    result["day"] = min((r.get("day") or r["timestamp"][:10] for r in group if r.get("day") or r.get("timestamp")), default="")
    result["rest_seconds"] = one(rests)
    result["start_limit_c"] = one(limits)
    for side in ("on", "off"):
        drops = [number(r.get("cpu_cap_pass_start_drop_pct")) for r in counted[side]]
        result[f"{side}_start_clock_pct"] = written(100 - Decimal(str(max(drops))), "0.1", ROUND_DOWN) if drops and None not in drops else ""
    if None in clocks:
        reasons.append("second-pass clock missing")
    if any(clock is not None and clock > 5 for clock in clocks):
        reasons.append("second-pass clock below 95%")
    if None in rests:
        reasons.append("pass rest missing")
    if len(rests - {None}) > 1:
        reasons.append("pass rests differ")
    if None in limits:
        reasons.append("start-temperature limit missing")
    if len(limits - {None}) > 1:
        reasons.append("start-temperature limits differ")
    if not reasons and all((side, METRICS[0]) in medians for side in ("on", "off")):
        for metric in METRICS:
            on, off = (Decimal(result[f"{side}_{metric}_median"]) for side in ("on", "off"))
            result[f"ratio_{metric}"] = written(on / off)      # of the two numbers in the row, so a reader gets the same
    for side, rows in speed.items():
        if side not in crashed and len(pools[side]) < (1 if side == "gpu" else 2) and any(r.get("first_ever") == "True" for r in rows):
            reasons.append(f"{side}: cache-building launch left out")
    if not medians and any(result[f"{side}_launches"] == 0 for side in SIDES):
        return dict(zip(IDENTITY, identity), day=result["day"], why_no_ratio="; ".join(["no counted speed launches", *reasons]),
                    **{key: word for key, word in result.items() if key.endswith("_word") and word in TERMINAL_WORDS})
    result["why_no_ratio"] = "; ".join(reasons)
    return result


def mapping(value):
    return value if isinstance(value, dict) else {}


def string(value):
    return value if isinstance(value, str) else ""


def reading(value):
    return value if type(value) is int or (type(value) is float and math.isfinite(value)) else None


def pass_clock_drop(conditions):
    cpus = cpu_set(string(conditions.get("cpusAllowedList")))
    affinity = string(conditions.get("cpuAffinity")).split()
    if not cpus and len(affinity) == 2 and affinity[0] == "taskset" and re.fullmatch(r"[a-fA-F0-9]{1,16}", affinity[1]):
        mask = int(affinity[1], 16)
        cpus = {cpu for cpu in range(mask.bit_length()) if mask & (1 << cpu)}
    drops = []
    for policy in map(mapping, mapping(conditions.get("cpuMaxFreqPassMHz")).values()):
        related = cpu_set(string(policy.get("cpus")))
        start, hw = reading(policy.get("start")), reading(policy.get("hw"))
        if start is not None and start > 0 and hw and hw > 0 and (not cpus or not related or cpus & related):
            high = Decimal(str(hw))
            drops.append((high - Decimal(str(min(start, hw)))) * 100 / high)
    return max(drops, default=None)


def measurements(row, source, record, session):
    conditions = mapping(record.get("conditions"))
    model = mapping(record.get("model"))
    metrics = mapping(record.get("metrics"))
    counts = {k: reading(metrics.get(k)) for k in ("promptTokenCount", "generatedTokenCount")}
    runtime = string(record.get("runtime"))
    task = string(record.get("task"))
    context = conditions.get("contextTokens")
    gate = mapping(conditions.get("startTemperature"))
    limit = reading(gate.get("gateC"))
    temp = reading(gate.get("startC")) if gate else reading(conditions.get("startTemperature"))
    protocol = conditions.get("protocolFlags")
    flags = run_flags.flags_of({
        "runtime": runtime, "task": task, "status": string(record.get("status")) or None,
        "conditions": {"protocolFlags": [f for f in protocol if isinstance(f, str)] if isinstance(protocol, list) else [],
                       "exitCode": reading(conditions.get("exitCode")) and int(conditions["exitCode"])},
        "metrics": dict(counts, exitCode=reading(metrics.get("exitCode")), stopReason=string(metrics.get("stopReason"))),
    })
    if gate.get("warmStart") is True or limit is not None and temp is not None and temp > limit:
        flags.append("warm-start")
    reply, check = None, ""
    if task.startswith(run_flags.TEXT_TASKS):
        iteration = reading(conditions.get("iterationIndex"))
        provenance = {k: string(v) for k, v in mapping(record.get("provenance")).items()}
        reply_fields = {**record, "id": string(record.get("id")), "task": task, "provenance": provenance,
                        "runtime": runtime, "parameters": {"maxTokens": reading(mapping(record.get("parameters")).get("maxTokens"))},
                        "metrics": counts,
                        "outputSample": string(record.get("outputSample")) or None,
                        "conditions": {"countedPass": reading(conditions.get("countedPass")),
                                       "iterationIndex": iteration if type(iteration) is int and iteration > 0 else None,
                                       "outputTokenBudget": reading(conditions.get("outputTokenBudget"))}}
        checked = mapping(conditions.get("textCheck"))
        said = checked.get("flags")
        check = text_check_of({"conditions": {"textCheck": {"status": string(checked.get("status")),
                               "flags": [s for s in said if isinstance(s, str)] if isinstance(said, list) else []}}})
        try:
            _, text, whole = stored_reply.stored(source, reply_fields)
            found = stored_reply.flags(source, reply_fields)
            check = stored_reply.verdict(check, found, lambda: stored_reply.restates_the_request(text or "", task))
            flags.extend(found)
        except ValueError:
            text, whole = None, False
        reply = text if whole else None
    counted = reading(conditions.get("countedPass"))
    if reading(mapping(conditions.get("nativeBenchmark")).get("measuredIteration")) == 2 and counted is None:
        counted, iteration = 2, 2
    else:
        iteration = reading(conditions.get("iterationIndex")) if counted is not None else None
    return dict(row, runtime=runtime, device=string(mapping(record.get("device")).get("modelIdentifier")),
                engine_version=string(record.get("engineVersion")), engine_artifact=string(record.get("engineArtifact")),
                model_id=string(model.get("id")), model_file=Path(string(model.get("file")) or string(model.get("primaryFile"))).name,
                model_sha256=string(model.get("sha256")), model_bytes=next(
                    (model[k] for k in ("onDiskSizeBytes", "sizeBytes", "bytes") if type(model.get(k)) is int and model[k] > 0), None),
                task=task, context_tokens=context if type(context) in (str, int) else None,
                day=string(session.get("started"))[:10], timestamp=string(record.get("timestamp")),
                cold_run=str(metrics["coldRun"]) if type(metrics.get("coldRun")) is bool else "",
                counted_pass=f"{counted:g}" if counted is not None else "", launch_pass=f"{iteration:g}" if iteration is not None else "",
                launch_index=reading(conditions.get("launchIndex")), round_number=reading(mapping(conditions.get("roundPlace")).get("round")),
                start_limit_c=limit, start_temperature_c=temp,
                cpu_cap_pass_start_drop_pct=pass_clock_drop(conditions), rest_seconds=reading(conditions.get("restBeforeSecondPassSeconds")),
                reply=reply, text_check=check, run_flags=",".join(flags))


def list_rows(root, path):
    path = root / path
    try:
        return list_copy.rows_of(path) if path.is_relative_to(root) and ".." not in path.parts else []
    except (OSError, UnicodeError):
        return []


def row_key(line):
    """Keep the row's identity across pin moves."""
    try:
        platform, engine, model, task, opts = parse_line(line.split("#", 1)[0].strip())
    except ValueError:
        return None
    if (platform, engine) == ("android", "litert-lm"):
        return model, opts.get("file", ""), task, *(opts.get(k) for k in ("backend", "ynnpack", "regime", "context-tokens"))


def models_of(path):
    return {key[:2] for line in list_copy.rows_of(path) if (key := row_key(line)) and key[1]}


def sittings(root, phone=None):
    """The job marks each phase before it captures any records for that phase."""
    for path in (root / "results/raw").glob("*/compare.json"):
        meta = read_object(path)
        name = LIST.fullmatch(string(meta.get("list")))
        if (meta.get("purpose") == PURPOSE and name and name["phone"] == meta.get("phone")
                and (phone is None or name["phone"] == phone) and string(meta.get("version"))):
            yield path.parent, meta


def payload(folder):
    return folder.name.removesuffix("-android").removesuffix("-anchor")


def attempts(root, phone, version):
    by_list = defaultdict(set)
    for folder, meta in sittings(root, phone):
        if meta["version"] == version and read_object(folder / "SESSION.json").get("phase") == "payload":
            by_list[meta["list"]].add(payload(folder))
    return by_list


def rows_of(folder, session, models):
    camp = f"results/raw/{folder.name}"
    seen = set()
    for path in sorted(folder.glob("app-path-android/*.json")):
        record = read_object(path)
        metrics = mapping(record.get("metrics"))
        if string(record.get("runtime")) not in ARMS or not metrics:
            continue
        uid = string(record.get("id"))
        if uid and uid in seen:
            continue
        seen.add(uid)
        device = mapping(record.get("device"))
        if session.get("device_identifier") and device.get("modelIdentifier") != session["device_identifier"]:
            continue
        witness = dict(record, platform="android", conditions=mapping(record.get("conditions")),
                       device={k: string(device.get(k)) for k in ("systemName", "modelIdentifier")},
                       provenance={"rawLog": string(mapping(record.get("provenance")).get("rawLog"))})
        row = dict(campaign=camp, source=f"{camp}/{path.relative_to(folder)}",
                   first_ever=str(first_ever_of(str(path), witness)), prefill_tps=reading(metrics.get("promptTokensPerSecond")),
                   decode_tps=reading(metrics.get("decodeTokensPerSecond")))
        model = measurements(row, path, record, session)
        if any(model["model_id"] == repo and file_is(model["model_file"], (name,)) for repo, name in models):
            yield model


def side_reason(session, result, side):
    model, file = result["model_id"], result["model_file"]
    for note in session.get("not_run") or []:
        key = row_key(string(mapping(note).get("row")))
        if (key and key[0] == model and file_is(file, (key[1],)) and key[2].startswith("native-benchmark-")
                and (key[3] if key[3] == "gpu" else {"1": "on", "0": "off"}.get(key[4])) == side
                and (not result.get("context_tokens") or key[-1] == str(result["context_tokens"]))):
            said, why = string(note.get("said")), string(note.get("why"))
            return "its build is not on the phone" if why == "no-tool" and said in ("", "no record") else said or why.replace("-", " ")
    return ""


def sitting_report(folder, meta, lists_root):
    session = read_object(folder / "SESSION.json")
    if session.get("admitted") is not True or session.get("device_key") != meta["phone"] or session.get("withdrawn"):
        return
    path = lists_root / "matrices" / meta["list"]
    if not path.is_file():
        return
    models = models_of(path)
    if session.get("phase") == "payload":
        for _, result, _ in compare(list(rows_of(folder, session, models))):
            for side in SIDES:
                if not result.get(f"{side}_launches"):
                    word = side_reason(session, result, side)
                    if side == "gpu" and not result.get("gpu_word"):
                        result[f"{side}_word"] = word or "no GPU number in this set of runs"
                    elif word and result.get(f"{side}_word") not in TERMINAL_WORDS:
                        result[f"{side}_word"] = word
            yield result
            models = {(model, file) for model, file in models
                      if model != result["model_id"] or not file_is(result["model_file"], (file,))}
    for model, file in sorted(models):
        why = "only anchor results were saved" if session.get("phase") == "anchor" else "no readable payload records"
        row = dict(campaign=f"results/raw/{folder.name}", device=string(session.get("device_identifier")),
                   model_id=model, model_file=file, day=string(session.get("started"))[:10], why_no_ratio=why)
        if session.get("phase") == "payload":
            row.update({f"{side}_word": word for side in SIDES if (word := side_reason(session, row, side))})
        yield row


def measured(root, lists_root, phone, version):
    """Lists with two counted launches or a terminal word on every side of one completed payload."""
    found = set()
    for folder, meta in sittings(root, phone):
        path = lists_root / "matrices" / meta["list"]
        if (meta["version"] != version or meta["list"] in found or folder.name.endswith("-anchor-android")
                or not path.is_file()):
            continue
        session = read_object(folder / "SESSION.json")
        if (session.get("phase") != "payload" or session.get("verdict") != "COMPLETED"
                or session.get("device_lost") or session.get("runner_exit") not in (0, None)):
            continue
        models = models_of(path)
        covered = set()
        for row in sitting_report(folder, meta, lists_root):
            if row.get("engine_version") == version and all((row.get(f"{side}_launches") or 0) >= 2 or
                    row.get(f"{side}_word") in TERMINAL_WORDS for side in SIDES):
                covered.update((model, file) for model, file in models
                               if row["model_id"] == model and file_is(row["model_file"], (file,)))
        if models and covered == models:
            found.add(meta["list"])
    return found


def reports(root, campaigns, lists_root=None, *, published=False):
    lists_root = root if lists_root is None else lists_root
    unpublished = published_devices.pattern() if published else None
    for folder, meta in sorted(sittings(root)):
        camp = f"results/raw/{folder.name}"
        if campaigns and camp not in campaigns and folder.name not in campaigns:
            continue
        if unpublished and unpublished.search(meta["phone"]):
            continue
        if folder.name.endswith("-anchor-android") and (folder.parent / f"{payload(folder)}-android" / "SESSION.json").is_file():
            continue
        yield from sitting_report(folder, meta, lists_root)


def compare(rows):
    groups = defaultdict(list)
    for row in rows:
        if row.get("runtime") in ARMS and row.get("model_file") and row.get("campaign"):
            groups[tuple(row.get(key) or "" for key in IDENTITY if key != "engine_version")].append(row)
    for (device, model, file, campaign), group in sorted(groups.items()):
        identity = device, model, file, one(r.get("engine_version") for r in group), campaign
        speed, answers = defaultdict(list), defaultdict(list)
        for r in group:
            side = ARMS[r["runtime"]]
            task = r.get("task") or ""
            if task.startswith("native-benchmark-"):
                speed[side].append(r)
            elif side != "gpu" and task.startswith(run_flags.TEXT_TASKS):
                answers[side].append(r)

        cpu = speed["on"] + speed["off"]
        cell = tuple(one(r.get(k) for r in cpu) for k in ("engine_artifact", "task", "context_tokens"))
        artifact, task, context = cell
        problems = []
        if not one(r.get("model_sha256") for r in group):
            problems.append("model file hashes differ or are missing")
            speed.clear()
        if not identity[3]:
            problems.append("engine versions differ or are missing")
            speed.clear()
        if cpu and not all(cell):
            problems.append("CPU launches differ in program, task or context")
            speed.pop("on", None)
            speed.pop("off", None)
        elif not cpu:
            problems.append("no CPU speed rows")
        elif not speed["on"] or not speed["off"]:
            if not problems:
                problems.append(f"missing CPU {'on' if not speed['on'] else 'off'} speed rows")
        if speed["gpu"] and not one(r.get("engine_artifact") for r in speed["gpu"]):
            problems.append("GPU programs differ or are missing")
            speed.pop("gpu")
        if task and context:
            speed["gpu"] = [r for r in speed["gpu"] if (r.get("task"), r.get("context_tokens")) == (task, context)]
        elif len({(r.get("task"), r.get("context_tokens")) for r in speed["gpu"]}) > 1:
            problems.append("GPU tasks or contexts differ")
            speed.pop("gpu")
        for side, replies in answers.items():
            if artifact and any(r.get("engine_artifact") != artifact for r in replies):
                problems.append(f"{side}: answer program differs")
                speed.pop(side, None)
        answers = {side: [r for r in rows if (r.get("engine_artifact"), r.get("context_tokens")) == (artifact, context)]
                   for side, rows in answers.items()}
        yield identity, comparison(identity, cell, speed, answers, group, problems), "; ".join(problems)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--campaign", action="append", default=[], help="campaign path or its final directory name")
    ap.add_argument("--other-checkout", type=Path, help="read results from this checkout as well")
    ap.add_argument("--out", type=Path, help="write the CSV to this file")
    args = ap.parse_args(argv)
    found = list(reports(ROOT, args.campaign, published=True))
    if args.other_checkout:
        other = args.other_checkout.expanduser().resolve()
        if not (other / "results/raw").is_dir():
            ap.error(f"{other}: no results/raw directory")
        if args.out and args.out.resolve().is_relative_to(ROOT.resolve()):
            ap.error("write the combined report outside this checkout")
        extra = list(reports(other, args.campaign, ROOT))
        there = {row["campaign"] for row in extra}
        found = [row for row in found if row["campaign"] not in there] + extra
    found.sort(key=lambda r: tuple(r.get(k) or "" for k in IDENTITY if k != "engine_version"))
    failed = False
    for name in dict.fromkeys(args.campaign):
        if not any(name in (r["campaign"], Path(r["campaign"]).name) for r in found):
            print(f"{name}: no admitted YNNPACK on/off list rows", file=sys.stderr)
            failed = True
    out = args.out.open("w", encoding="utf-8", newline="") if args.out else sys.stdout
    try:
        writer = csv.DictWriter(out, FIELDS)
        writer.writeheader()
        writer.writerows(found)
    finally:
        if args.out:
            out.close()
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())

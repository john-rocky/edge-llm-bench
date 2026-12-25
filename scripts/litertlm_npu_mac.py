#!/usr/bin/env python3
"""One Mac litert-lm backend=npu cell, using LiteRT-LM's Apple CoreAI dispatch.

Run with LITERTLM_NPU_PYTHON through bench_matrix_mac.sh (docs/coreai-arm-v1.md).
One process per cell, one schema-v1 line per run. Exit 75 means missing inputs.
"""
import argparse
from engine_settings import settings
from contextlib import contextmanager, ExitStack
import datetime as dt
import hashlib
import importlib.metadata
import json
import math
import os
from pathlib import Path
import re
import sys
import time
import traceback
import uuid

import measured_files
import program_names
from asr_rtf_mac import device_info, host_snapshot, sha256
from gen_task_prompts import PROMPTS, VERSIONS, native_text
from import_native_benchmark import ONE_ENGINE
import stored_reply

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "android" / "bench"))
from parsers import text_integrity  # noqa: E402  (the screen the ORT Mac long-context runs carry)
MODEL = "litert-community/gemma-4-E2B-it-litert-lm"
FILE = "gemma-4-E2B-it_coreai_4k.litertlm"
REVISION = "c6a1202a829ddd234650c1adaebfa7215c935c8b"
SHA256 = "b2fd0e7f8e1c13ff99b4046b1d6184595e8ad607c71ad8dba1b46f08c858293e"
CONTEXT = 4096
TEXT = "long-context-1024-gen256"
SHORT = "short-chat"
NATIVE = "native-benchmark-1024x256"
# Task -> fewest and most prompt tokens of a valid run. The short prompt is 47 characters and a chat template: 20 tokens with Gemma 4.
PROMPT_TOKENS = {TEXT: (1000, CONTEXT), SHORT: (10, 100)}
RUNTIME = "litert-lm-npu"
PACKAGES = {"litert-lm": "0.21.0", "ai-edge-litert-sdk-apple-coreai": "2.5.0"}
# The decoder section is an uncompiled Core AI program (main.mlirb) whose table names every weight block with its size.
QUANT = ("INT4 (int4 in the large decoder matrices and the output head, int8 in the per-layer projections, 16-bit scales; "
         "prefer_activation_type fp16, embedding INT2, per-layer embedding INT4)")
STAMP = "litert-lm-npu-mac-v1"
DISPATCH = "Initializing Apple CoreAI Dispatch backend"
DELEGATE = "DispatchDelegate::Initialize "
PREFILL = re.compile(r'Detected NPU prefill size: ([1-9]\d*) \(signature "(prefill_\1)"\)\.$')
# liblitert-lm.dylib 0.21.0 has no message for an NPU graph moved to the CPU; its
# CPU fallback wordings are for other paths. A run that logs one still fails.
# CPU sampling is only the token pick, not the model.
FALLBACK = re.compile(r"fall(?:ing)?\s*back to (?:the )?CPU(?! sampling)", re.I)


def model_path():
    """The pinned content in the Hub cache, under whatever commit it is here; the pinned commit's path when it is not."""
    hub = measured_files.hub_dir()
    found = measured_files.find(MODEL, FILE, sha256=SHA256, hub=hub)
    return Path(found.path or os.path.join(measured_files.repo_dir(MODEL, hub), "snapshots", REVISION, FILE))


def rel(path):
    return os.path.relpath(path, REPO)


def hide_home(value):
    home = str(Path.home().resolve())
    return "~" if value == home else value.replace(home + os.sep, "~/")


@contextmanager
def capture_log(path):
    """Capture the native library's file descriptors, including C++ stderr."""
    sys.stdout.flush()
    sys.stderr.flush()
    with path.open("wb") as log, ExitStack() as stack:
        for fd in (1, 2):
            saved = os.dup(fd)
            stack.callback(os.close, saved)
            stack.callback(os.dup2, saved, fd)
            os.dup2(log.fileno(), fd)
        with path.open(errors="replace") as reader:
            yield reader
    # LiteRT echoes the absolute cache path and Python warnings name the script.
    # session_check scans the log alongside the JSONL.
    raw = path.read_bytes()
    clean = raw.replace(os.fsencode(Path.home().resolve()) + b"/", b"~/")
    if clean != raw:
        path.write_bytes(clean)


def read_evidence(log, dispatch, engine_lines):
    # The dispatch API initializes once per process. Each new engine must supply
    # its own delegate lines, even if the compiled model came from the cache.
    sys.stdout.flush()
    sys.stderr.flush()
    for line in log:
        line = line.rstrip()
        message = line.rsplit("] ", 1)[-1]
        if message == DISPATCH:
            dispatch = [line]
        elif message.startswith(DELEGATE) or PREFILL.fullmatch(message) or FALLBACK.search(line):
            engine_lines.append(line)
    return dispatch, engine_lines


def cache_built(cache_dir):
    # LiteRT-LM 0.21.0 writes the compiled Core AI model as
    # litert_coreai_cache_<hash>/main.aimodel/. Any other entry, or an empty
    # bundle, is not a built cache.
    for entry in cache_dir.iterdir():
        bundle = entry / "main.aimodel"
        if entry.name.startswith("litert_coreai_cache_") and bundle.is_dir() and any(bundle.iterdir()):
            return True
    return False


def backend_registered(dispatch, engine_lines):
    # The prefill signature is the engine's chunk size, not the prompt length.
    prefills = {m.group(2) for line in engine_lines if (m := PREFILL.search(line))}
    initialized = {line.split(DELEGATE, 1)[1] for line in engine_lines if DELEGATE in line}
    fallback = any(FALLBACK.search(line) for line in engine_lines)
    return bool(dispatch and prefills) and {"decode", *prefills} <= initialized and not fallback


def first_step_at_most(opened, sent, info):
    """Milliseconds from the end of a pass's prompt to its first token, at most; None without the counters. `opened`: our
    clock right after the engine's opening, from whose start the engine counts to the first token; `sent`: right before
    the pass. The same arithmetic as the app's (EngineOpening.firstStepAtMost); the conversation opens after `sent`."""
    span, opening = getattr(info, "init_to_first_token_time_in_second", 0), info.init_time_in_second
    if not (span > opening > 0 and info.last_prefill_tokens_per_second > 0):
        return None
    step = opened - opening + span - sent - info.last_prefill_token_count / info.last_prefill_tokens_per_second
    return step * 1000 if step > 0 else None


def benchmark(bench, metrics, opened):
    # one pass in a session of its own, on the engine `bench` keeps while its context is open
    sent = time.perf_counter()
    info = bench.run()
    if (step := first_step_at_most(opened, sent, info)) is not None:
        metrics["firstStepAtMostMS"] = step
    if "engineCreateSeconds" in metrics:  # the engine repeats its load time in every pass
        if not math.isfinite(info.init_time_in_second) or info.init_time_in_second < 0:
            raise ValueError("invalid native init time")
        metrics["engineInitSeconds"] = info.init_time_in_second
    metrics["firstTokenLatencyMS"] = info.time_to_first_token_in_second * 1000
    return info


def budget(task):
    return 256 if task == NATIVE else PROMPTS[task][1]


def generate(lm, engine, metrics, task, record):
    turn = settings("conversation", lm, budget(task), "mac")
    record.update(turn.record)
    # the app's clock: from its call, which opens the conversation, to the first text (a chunk can come without any)
    start = time.perf_counter()
    with engine.create_conversation(**turn.options) as conv:
        metrics["conversationMS"] = (time.perf_counter() - start) * 1000
        parts = []
        for chunk in conv.send_message_stream(PROMPTS[task][0]):
            text = str(chunk)
            if text and "firstTokenLatencyMS" not in metrics:
                metrics["firstTokenLatencyMS"] = (time.perf_counter() - start) * 1000
            parts.append(text)
        return conv.get_benchmark_info(), "".join(parts)


def read_metrics(info, metrics, task):
    # BenchmarkInfo counts tokens. A streamed chunk need not be one token.
    counts = info.last_prefill_token_count, info.last_decode_token_count
    if not all(type(n) is int and n > 0 for n in counts):
        raise ValueError(f"invalid token counts {counts}")
    metrics.update(promptTokenCount=counts[0], generatedTokenCount=counts[1])
    valid_counts = counts == (1024, 256) if task == NATIVE else PROMPT_TOKENS[task][0] <= counts[0] <= PROMPT_TOKENS[task][1]
    if not valid_counts or counts[1] > budget(task) or sum(counts) > CONTEXT:
        raise ValueError(f"unexpected token counts {counts}")
    rates = {"promptTokensPerSecond": info.last_prefill_tokens_per_second,
             "decodeTokensPerSecond": info.last_decode_tokens_per_second}
    for key, value in {**rates, "firstTokenLatencyMS": metrics.get("firstTokenLatencyMS")}.items():
        if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
            raise ValueError(f"invalid {key}: {value}")
    metrics.update(rates)


def start_record(args, k, model, device, log_path):
    native = args.task == NATIVE
    before = host_snapshot()
    # until 2026-12-23 every native-benchmark pass built a new engine
    stamp = STAMP + ONE_ENGINE if native else STAMP
    if getattr(args, "native_prompt", None) == "text":
        stamp += "+text-prompt"
    metrics = {"coldRun": k == 1, "firstEver": k == 1 and args.first_ever,
               "contextTokensConfigured": CONTEXT, "harnessStamp": stamp,
               "initialThermalState": before["thermal"]}
    conditions = {"backend": "npu", "contextTokens": CONTEXT, "contextBudget": CONTEXT,
                  "maxOutputTokens": budget(args.task), "outputTokenBudget": budget(args.task), "speculativeDecoding": False,
                  "runIndex": k, "runsInProcess": args.runs, "warm": k > 1,
                  "regime": "cold" if k == 1 else "warm", "pauseBetweenRunsSeconds": args.pause,
                  # LiteRT-LM's NPU executor runs each signature once at load (v0.21.0
                  # llm_litert_npu_compiled_model_executor.cc, WarmupInference)
                  "passState": "after a start-up run" if k == 1 else "after a full pass",
                  "cacheDir": hide_home(str(args.cache_dir)), "engineReused": k > 1}
    if not native:
        conditions["firstTokenClock"] = "call to first text"
    provenance = {"harness": "scripts/litertlm_npu_mac.py", "campaign": rel(args.output.parent),
                  "rawLog": rel(log_path), "enginePid": os.getpid(), "packages": PACKAGES,
                  "USE_OS_COREAI": os.environ["USE_OS_COREAI"], "hostBefore": before}
    record = {"schemaVersion": 1, "id": str(uuid.uuid4()),
              "timestamp": dt.datetime.now(dt.timezone.utc).isoformat(),
              "runtime": RUNTIME, "engineVersion": PACKAGES["litert-lm"],
              "engineArtifact": "ai-edge-litert-sdk-apple-coreai " + PACKAGES["ai-edge-litert-sdk-apple-coreai"],
              "model": model, "task": args.task, "device": device, "metrics": metrics,
              "harnessStamp": stamp, "conditions": conditions, "provenance": provenance}
    if native:
        if getattr(args, "native_prompt", None) == "text":
            conditions["nativePrompt"] = "text"
        conditions["nativeBenchmark"] = {"prefillTokens": 1024, "decodeTokens": 256}
    else:
        conditions.update(sampler="greedy", thinking=False)
        if args.task in VERSIONS:
            conditions["promptVersion"] = VERSIONS[args.task]
        provenance.update(promptSource="scripts/gen_task_prompts.py",
                          promptSha256=hashlib.sha256(PROMPTS[args.task][0].encode()).hexdigest())
    return record


def run_cell(args, path):
    native = args.task == NATIVE
    logs = args.output.parent / "litertlm-npu-logs"
    logs.mkdir(parents=True, exist_ok=True)
    log_path = logs / f"{args.output.stem}_{uuid.uuid4().hex}.log"
    args.cache_dir = args.cache_dir.expanduser().resolve()
    device = device_info()
    model = {"id": MODEL, "file": FILE, "hfRevision": REVISION, "sha256": SHA256,
             "bytes": path.stat().st_size, "quantization": QUANT}
    dispatch, engine_lines = [], []
    engine = None
    failures = []
    with capture_log(log_path) as log, ExitStack() as stack:
        import litert_lm as lm

        for k in range(1, args.runs + 1):
            if k > 1 and args.pause:
                time.sleep(args.pause)
            record = start_record(args, k, model, device, log_path)
            metrics, conditions = record["metrics"], record["conditions"]
            errors = []
            repetition = False
            try:
                if engine is None:
                    engine_lines = []
                    # The SDK reports caching enabled but no per-load hit counter.
                    args.cache_dir.mkdir(parents=True, exist_ok=True)
                    hit = cache_built(args.cache_dir)
                    conditions.update(cachePopulatedBefore=hit, cacheHit=hit)
                    metrics["firstEver"] = metrics["firstEver"] or not hit
                    plan = settings("package", lm, "npu", CONTEXT, str(args.cache_dir), api="mac",
                                    prefill=1024 if native else None, decode=256,
                                    prompt=native_text(1024) if conditions.get("nativePrompt") else None)
                    start = time.perf_counter()
                    if native:
                        engine = stack.enter_context(lm.Benchmark(str(path), **plan.options))
                        engine._get_or_create_engine()  # entering a Benchmark does not load it
                    else:
                        engine = stack.enter_context(lm.Engine(str(path), **plan.options))
                    opened = time.perf_counter()
                    metrics["engineCreateSeconds"] = opened - start
                conditions["engineSettings"] = dict(plan.record)
                if native:
                    info = benchmark(engine, metrics, opened)
                else:
                    info, text = generate(lm, engine, metrics, args.task, conditions["engineSettings"])
                    decoded = logs / f"{log_path.stem}_run{k}.decoded.txt"
                    decoded.write_text(text)
                    record["provenance"]["decodedText"] = rel(decoded)
                    record["outputSample"] = text[:200]
                    if not text.strip():
                        errors.append("empty reply")
                    # Every text run carries its own verdict: a record with textCheck turns
                    # the session's reply screen off for the whole cell.
                    verdict = text_integrity(text)
                    if stored_reply.repeats(text) and "text-repetition-loop" not in verdict["flags"]:
                        verdict["flags"].append("text-repetition-loop")
                        verdict["status"] = "FAIL"
                        verdict["method"] += " + stored_reply.repeats, the whole reply"
                    conditions["textCheck"] = verdict
                    repetition = verdict["status"] == "FAIL"
                read_metrics(info, metrics, args.task)
            except Exception as exc:
                traceback.print_exc()
                errors.append(f"{type(exc).__name__}: {exc}")
            after = host_snapshot()
            metrics["finalThermalState"] = after["thermal"]
            record["provenance"]["hostAfter"] = after
            dispatch, engine_lines = read_evidence(log, dispatch, engine_lines)
            conditions["backendRegistered"] = dispatch + engine_lines
            if not backend_registered(dispatch, engine_lines):
                conditions["protocolFlags"] = ["backend-not-registered"]
                errors.append("missing Apple CoreAI dispatch, decode or matching prefill delegate evidence")
            record["status"] = "failed" if errors or repetition else "ok"
            if errors:
                record["failureDetail"] = hide_home("; ".join(errors))
                for key in ("decodeTokensPerSecond", "promptTokensPerSecond", "firstTokenLatencyMS"):
                    metrics.pop(key, None)
            elif repetition:
                # Keep rates and finish the capture so the gate sees DEGENERATE,
                # never DEAD or SHORT. textCheck excludes this run from pools.
                record["failureDetail"] = ",".join(conditions["textCheck"]["flags"])
            with args.output.open("a") as out:
                out.write(json.dumps(record, ensure_ascii=True, allow_nan=False) + "\n")
            if record["status"] == "failed":
                failures.append(f"run {k}: {record['failureDetail']}")
            if errors:
                break
    print(f"{'FAILED' if failures else 'OK'} {RUNTIME} {args.task} {k}/{args.runs} runs, log {rel(log_path)}")
    for failure in failures:
        print(failure, file=sys.stderr)
    return 1 if failures else 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--model-id", choices=[MODEL], required=True)
    ap.add_argument("--file", choices=[FILE], required=True)
    ap.add_argument("--revision", choices=[REVISION], required=True)
    ap.add_argument("--backend", choices=["npu"], required=True)
    ap.add_argument("--context-tokens", type=int, choices=[CONTEXT], required=True)
    ap.add_argument("--task", choices=[SHORT, TEXT, NATIVE], required=True)
    ap.add_argument("--runs", type=int, default=1)
    ap.add_argument("--pause", type=float, default=0)
    ap.add_argument("--first-ever", action="store_true")
    ap.add_argument("--cache-dir", type=Path, default=Path(os.environ.get(
        "LITERTLM_NPU_CACHE_DIR", Path.home() / ".cache/edge-llm-bench/litert-lm-npu" / REVISION)))
    ap.add_argument("--output", type=Path, required=True)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--check", action="store_true", help="check staging and package versions before cooldown")
    ap.add_argument("--native-prompt", choices=("text", "fill"))
    args = ap.parse_args(argv)
    if args.native_prompt and args.task != NATIVE:
        ap.error("--native-prompt requires a native benchmark")
    program_names.log_beside(Path(args.output).parent)
    if args.runs < 1 or not math.isfinite(args.pause) or args.pause < 0:
        ap.error("runs must be positive and pause nonnegative")
    path = model_path()
    if args.dry_run:
        print(f"DRY-RUN {RUNTIME} {args.task} runs={args.runs} context-tokens={CONTEXT} "
              f"model={path} staged={path.is_file()} cache={args.cache_dir} -> {args.output}")
        return 0
    if not path.is_file():
        print(f"SKIPPED {RUNTIME} {MODEL} {args.task} reason=model-file-not-staged ({path})")
        return 75
    os.environ["USE_OS_COREAI"] = "1"
    for package, expected in PACKAGES.items():
        try:
            actual = importlib.metadata.version(package)
        except importlib.metadata.PackageNotFoundError:
            print(f"SKIPPED {RUNTIME} {MODEL} {args.task} reason=missing-package ({package})")
            return 75
        if actual != expected:
            ap.error(f"expected {package} {expected}, found {actual}")
    if args.check:
        return 0
    digest = sha256(path)
    if digest != SHA256:
        ap.error(f"{path} sha256 {digest} does not match {SHA256}")
    return run_cell(args, path)


if __name__ == "__main__":
    sys.exit(main())

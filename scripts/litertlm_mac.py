#!/usr/bin/env python3
"""One Mac GPU launch of the registered LiteRT-LM Python package. All inputs are local."""
import argparse
import importlib.metadata
import json
import math
import os
from pathlib import Path
import platform
import struct
import sys
import time

from bench_common import DRAFTER_MODES, TEXT_KINDS
from engine_settings import settings
from litertlm_npu_mac import capture_log
import measured_files
import mlxlm_mac as mac
from mlxlm_mac import NotStaged
import model_bits
from validate_cells import litert_python_error

RUNTIME = "litert-lm-python"
PACKAGE = "litert-lm-api"
LIBRARY = "litert_lm/liblitert-lm.dylib"
STAMP = "litert-lm-python-mac-v1"


def check_environment(entry):
    """Check the code and library the interpreter would load, without importing them."""
    versions = mac.installed_versions([PACKAGE])
    version = versions[PACKAGE]
    if platform.python_version() != entry["python"]:
        raise NotStaged(f"need Python {entry['python']}, found {platform.python_version()}")
    if not version or version != entry["packages"].get(PACKAGE) or "v" + version != entry["engine_version"]:
        raise NotStaged(f"need {PACKAGE} {entry['engine_version']}, found {version}")
    if not mac.imported_from_distribution("litert_lm", PACKAGE):
        raise NotStaged(f"import litert_lm does not load the installed {PACKAGE}")
    spec = entry.get("engine_libraries", {}).get(LIBRARY)
    path = Path(importlib.metadata.distribution(PACKAGE).locate_file(LIBRARY))
    if not spec or not path.is_file() or path.stat().st_size != spec.get("bytes") or mac.sha256(path) != spec.get("sha256"):
        raise NotStaged(f"missing or wrong engine library {LIBRARY}")
    return dict(versions, python=platform.python_version()), {LIBRARY: spec["sha256"]}


def gpu_artisan(sections):
    """litert_lm_cli.model.is_gpu_artisan_model: the first Artisan text decoder decides."""
    for section in sections:
        items = section["items"]
        if items.get("model_type", "").lower() == model_bits.ARTISAN_SECTION:
            constraint = items.get("backend_constraint")
            return not constraint or any(b.strip().lower().startswith("gpu") for b in constraint.split(","))
    return False


def model_file(args):
    path = Path(measured_files.repo_dir(args.model_id)) / "snapshots" / args.revision / args.file
    if not path.is_file() or not path.stat().st_size:
        raise NotStaged(f"model file missing at {args.revision}: {args.file}")
    known = measured_files.content_at(args.model_id, args.file, args.revision)
    digest = measured_files.blob_sha256(path) or mac.sha256(path)
    if known and (known["sha256"] != digest or known.get("bytes") not in (None, path.stat().st_size)):
        raise NotStaged(f"{args.file} does not match {args.revision}")
    sections, helper = [], None     # like the command, leave the option unset on an unreadable header
    try:
        with model_bits.local_files([path]) as (src,):
            sections = model_bits.litertlm_sections(src)
            helper = args.drafter and model_bits.litertlm_helper(src, sections)
    except (KeyError, OSError, ValueError, struct.error, OverflowError):
        pass
    if args.drafter and not helper:
        raise NotStaged(f"no embedded helper in {args.file}")
    ring = gpu_artisan(sections)
    return path, digest, ring


def task_inputs(task, context):
    """BenchmarkRunner.prepareContext for text. Fixed lengths must fit into the context together, or the reply is cut."""
    if task.startswith("native-benchmark-"):
        prompt, budget = map(int, task.split("-")[-1].split("x"))
        return None, prompt, budget, context or max(2048, prompt + budget)
    text, budget = mac.task_text(task), mac.task_budget(task)
    estimate = 2048 if task == "short-chat" else len(text) // 3 + 16 + budget + 512
    return text, None, budget, max(256, context or estimate)


def ask(lm, engine, ctx, text):
    turn = settings("conversation", lm, ctx["budget"], "mac-gpu", ctx["thinking"])
    ctx["engineSettings"].update(turn.record)
    with engine.create_conversation(**turn.options) as chat:
        pieces, first, last, stats, reason = [], None, None, None, None
        start = time.perf_counter()
        for message in chat.send_message_stream(text):
            piece = "".join(c.get("text", "") for c in message.get("content") or [])
            piece += "".join(value for _, value in sorted((message.get("channels") or {}).items()))
            if piece:
                last = time.perf_counter() - start
                if first is None:
                    first = last
                pieces.append(piece)
            stats = getattr(message, "executor_stats", None) or stats
            reason = getattr(message, "finish_reason", None) or reason
        return chat.get_benchmark_info(), "".join(pieces), dict(first_text_s=first, stats=stats, chunks=len(pieces), last=last, reason=reason)


def finish(answer, counted, tic):
    info, text, res = answer
    res.update(prompt_tokens=info.last_prefill_token_count, generation_tokens=info.last_decode_token_count,
               prompt_tps=info.last_prefill_tokens_per_second, generation_tps=info.last_decode_tokens_per_second)
    if text is None:     # Benchmark has no text stream or callback
        res.update(first_text_s=info.time_to_first_token_in_second, load=info.init_time_in_second)
    return res, text, None


def record(args, ctx, index, res, text, first_stop, wall, before, after):
    plan = ctx["engineSettings"]
    native = "prefill_tokens" in plan
    flags = []
    metrics = {"contextTokensConfigured": plan["max_num_tokens"], "firstEver": False, "wallSeconds": wall}
    for key, field in (("prompt_tokens", "promptTokenCount"), ("generation_tokens", "generatedTokenCount"),
                       ("prompt_tps", "promptTokensPerSecond"), ("generation_tps", "decodeTokensPerSecond"),
                       ("first_text_s", "firstTokenLatencyMS")):
        value = res.get(key)
        if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
            if not flags:
                flags.append(f"iteration-{index + 1}-incomplete-metrics")
        else:
            metrics[field] = value * 1000 if key == "first_text_s" else value
    if res.get("invalid_decode"):
        flags.append("invalid-decode")
    metrics["prefillTokensPerSecond"] = metrics.get("promptTokensPerSecond")
    n = metrics.get("generatedTokenCount", 0)
    if native:
        if res["prompt_tokens"] != plan["prefill_tokens"]:
            flags.append("prompt-token-count-mismatch")
        if n != ctx["budget"]:
            flags.append("decode-token-count-mismatch")
        if index == 0:
            ctx["load_seconds"] = res.get("load")
            if ctx.get("load_in_pass"):
                ctx = dict(ctx, memory_basis=mac.FOOTPRINT_BASIS.replace(
                    "from prompt to last token", "until the last token. This pass includes model loading in memory and wall time"))
        text = None
    else:
        # The app's separate wall clock counts gaps between texts. One text can hold several tokens.
        first, chunks = res.get("first_text_s"), res.get("chunks", 0)
        if first and metrics.get("promptTokenCount"):
            metrics["promptTokensPerSecondWallClock"] = metrics["promptTokenCount"] / first
            metrics["streamedChunkCount"] = chunks
            if chunks > 1 and res["last"] > first:
                metrics["decodeTokensPerSecondWallClock"] = (chunks - 1) / (res["last"] - first)
        if n > ctx["budget"]:
            flags.append("output-budget-exceeded")
        if res.get("reason") == "max_tokens":  # context window filled, not the normal output cap
            flags.append("context-budget-exceeded")
            metrics["stopReason"] = "max_length"
        elif res.get("reason") != "stop":
            flags.append("stop-error")
            metrics["stopReason"] = "error"
        elif n:
            metrics["stopReason"] = "length" if n >= ctx["budget"] else "stop"
    conditions = dict(run=index + 1, runs=args.runs, contextTokens=plan["max_num_tokens"],
                      useRingbuffersLocalAttention=plan.get("use_ringbuffers_local_attention", False),
                      stopTokensIgnored=native,
                      firstTokenClock="BenchmarkInfo.time_to_first_token_in_second" if native else "call to first text",
                      sampler="model file" if native else "greedy")
    if not native:
        conditions["thinking"] = "template-default" if ctx["thinking"] is None else ctx["thinking"]
    if args.drafter:
        conditions["speculativeDecoding"] = args.drafter != "off"
    stats = res["stats"].metrics if res.get("stats") else {}
    rounds, guessed = stats.get("mtp_rounds"), stats.get("mtp_num_draft_tokens")
    if args.drafter == "on" and not guessed:
        flags.append("drafter-did-not-run")
    if args.drafter in (None, "off") and guessed:
        flags.append("drafter-ran-unasked")
    if guessed is not None:
        report = {"where": "inside", "guessedTokens": guessed}
        if (accepted := stats.get("mtp_num_accepted_tokens")) is not None:
            report["acceptedTokens"] = accepted
            if guessed:
                report["acceptedPct"] = round(100 * accepted / guessed, 1)
        if rounds and (emitted := stats.get("mtp_emitted_tokens")) is not None:
            report["tokensPerRound"] = round(emitted / rounds, 2)
        conditions["drafter"] = report
    stamp = STAMP + ("+litert-one-engine" if native else "-first-text")
    return mac.pass_record(args, ctx, index, res, text, wall, before, after, metrics, flags, conditions, stamp, ctx["memory_basis"])


def run(args, version, versions, libraries, path, digest, ring, inputs):
    import litert_lm as lm

    text, prompt, budget, context = inputs
    plan = settings(RUNTIME, lm, context, ring, args.drafter, prompt, budget)
    log_path = args.output.with_suffix(".log")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    bits = mac.REPO / "models/file-bits.json"
    body = json.loads(bits.read_text()).get(digest, {}).get("groups", {}).get("body", {}) if bits.exists() else {}
    ctx = dict(engineSettings=plan.record, budget=budget, engine_version=version, pinned_version=version,
               engines=versions, libraries=libraries, artifact=f"{PACKAGE} {versions[PACKAGE]} ({LIBRARY} sha256:{libraries[LIBRARY]})",
               folder=path, weights=[{"name": path.name, "bytes": path.stat().st_size}],
               model=dict(hfRepoId=args.model_id, onDiskSizeBytes=path.stat().st_size, sha256=digest),
               quantization=", ".join(body.get("forms", {})) or "unrecorded", chat_template="builtin",
               thinking=False if args.drafter or args.task in TEXT_KINDS else mac.told_to_think(args.model_id),
               prompt_version=mac.prompt_version(args.task), device=mac.device_info(), log=log_path,
               harness="scripts/litertlm_mac.py", memory_basis=mac.FOOTPRINT_BASIS,
               definitions="LiteRT-LM BenchmarkInfo last prefill and last decode of a fresh conversation or benchmark run")
    start = time.perf_counter()
    engine = lm.Benchmark(str(path), **plan.options) if prompt else lm.Engine(str(path), **plan.options)
    with engine:
        if prompt:
            preload = getattr(engine, "_get_or_create_engine", None)
            if callable(preload):
                preload()
            else:
                ctx["load_in_pass"] = True
        ctx["load_seconds"] = round(time.perf_counter() - start, 3)

        number = 0

        def generate():
            nonlocal number
            number += 1
            while log_path.with_suffix(f".{number}.native.log").exists():
                number += 1
            with capture_log(log_path.with_suffix(f".{number}.native.log")) as native:
                info, reply, res = (engine.run(), None, {}) if prompt else ask(lm, engine, ctx, text)
                res["invalid_decode"] = "Invalid decode and sample result" in native.read()
                return info, reply, res

        with log_path.open("a", encoding="utf-8") as log:
            return mac.passes(args, ctx, log, generate, finish, record, first_in_runs=True)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    mac.pass_arguments(ap, 3, DRAFTER_MODES)
    ap.add_argument("--package", choices=[RUNTIME], default=RUNTIME)
    ap.add_argument("--file")
    ap.add_argument("--revision")
    ap.add_argument("--context-tokens", type=int)
    ap.add_argument("--lock", type=Path, default=mac.REPO / "environment.lock.json")
    ap.add_argument("--print-python", action="store_true")
    args = ap.parse_args(argv)
    try:
        entry, version = mac.load_entry(args.lock, None, "", RUNTIME)
        if args.print_python:
            print(os.environ.get("LITERTLM_PYTHON") or Path(entry["venv"]).expanduser() / "bin/python")
            return 0
        if not (args.model_id and args.task and args.output):
            ap.error("--model-id, --task and --output are required")
        if why := litert_python_error(args.model_id, args.task, args.file, args.revision):
            ap.error(why)
        if args.runs < 1 or args.pause or args.context_tokens is not None and args.context_tokens < 1:
            ap.error("positive runs and context required, no pause between runs")
        if args.drafter_file or args.drafter and args.task.startswith("native-"):
            ap.error("drafter requires a text task and a helper inside the file")
        versions, libraries = check_environment(entry)
        path, digest, ring = model_file(args)
        inputs = task_inputs(args.task, args.context_tokens)
        if args.dry_run:
            print(f"DRY-RUN {RUNTIME} {version} {args.model_id} {args.task} runs={args.runs} "
                  f"context={inputs[3]} ringbuffers={ring} -> {args.output}")
            return 0
    except (NotStaged, OSError) as e:
        print(f"NOT STAGED {RUNTIME}: {e}", file=sys.stderr)
        return mac.EXIT_NOT_STAGED
    mac.pass_output(args)
    return run(args, version, versions, libraries, path, digest, ring, inputs)


if __name__ == "__main__":
    sys.exit(main())

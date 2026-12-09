#!/usr/bin/env python3
"""Run one Qwen4 dashboard cell on the registered oMLX build. --check never loads an engine."""
import argparse
import asyncio
from collections.abc import Mapping
from datetime import datetime, timezone
from hashlib import sha256
from importlib import metadata
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
import tempfile
import threading
from time import perf_counter
from urllib.parse import unquote, urlsplit
import uuid

REPO = Path(__file__).resolve().parents[1]
STAMP = "omlx-mac-v1"
TASKS = ("short-chat", "long-context-1024-gen256")


def installed_revision(distribution):
    source = json.loads(distribution.read_text("direct_url.json") or "{}")
    if source.get("dir_info", {}).get("editable"):
        url = urlsplit(source["url"])
        if url.scheme != "file" or url.netloc:
            raise ValueError("expected a local editable oMLX checkout")
        return subprocess.check_output(["git", "-C", unquote(url.path), "rev-parse", "HEAD"], text=True).strip()
    return source.get("vcs_info", {}).get("commit_id")


def check_inputs(args):
    builds = json.loads((REPO / "environment.lock.json").read_text())["mac_side_builds"]
    pin = builds.get(args.engine_build, {}).get("arms", {}).get("omlx")
    if not pin:
        raise ValueError(f"unregistered oMLX build {args.engine_build}")
    dist = metadata.distribution("omlx")
    observed = {"version": dist.version, "revision": installed_revision(dist), "mlx": metadata.version("mlx")}
    for key, value in observed.items():
        if value != pin[key]:
            raise ValueError(f"oMLX {key}: observed {value}, registry requires {pin[key]}")
    freeze = subprocess.check_output([sys.executable, "-m", "pip", "--no-cache-dir", "freeze"])
    observed["freezeSha256"] = sha256(freeze).hexdigest()
    if observed["freezeSha256"] != pin["freeze_sha256"]:
        raise ValueError(f"oMLX freeze sha256: observed {observed['freezeSha256']}, registry requires {pin['freeze_sha256']}")
    model = pin["model"]
    if args.model_id != model["id"]:
        raise ValueError(f"{args.engine_build} expects {model['id']}")
    revision = (args.model_dir / "REVISION").read_text().strip()
    config_sha = sha256((args.model_dir / "config.json").read_bytes()).hexdigest()
    if revision != model["hfRevision"] or config_sha != model["config_sha256"]:
        raise ValueError("staged model REVISION or quantization config differs from the registry")
    index = json.loads((args.model_dir / "model.safetensors.index.json").read_text())
    shards = set(index["weight_map"].values())
    if not shards or any(not (args.model_dir / name).is_file() for name in shards):
        raise ValueError("incomplete staged model")
    return observed, model


async def generate(engine, prompt, budget, context):
    # Match the wall clock in BenchmarkRunner: include template processing, stop
    # at the last delivered text chunk, exclude stream teardown from decode.
    start = perf_counter()
    ids = engine.tokenizer.apply_chat_template([{"role": "user", "content": prompt}],
                                                tokenize=True, add_generation_prompt=True)
    if isinstance(ids, Mapping):
        ids = ids["input_ids"]
    if not ids or not all(isinstance(i, int) for i in ids) or len(ids) + budget > context:
        raise ValueError(f"templated prompt ({len(ids)} ids) and output budget {budget} must fit context {context}")
    request_start = perf_counter()
    first = last = first_chunk = last_chunk = None
    count = chunks = 0
    final = None
    async for event in engine.stream_generate(prompt=list(ids), max_tokens=budget, temperature=0.0,
                                              top_p=1.0, ignore_eos=False, skip_cache_store=True):
        if event.new_text:
            last_chunk = perf_counter()
            if first_chunk is None:
                first_chunk = last_chunk
            chunks += 1
        if event.completion_tokens < count or event.completion_tokens > budget:
            raise ValueError("invalid oMLX completion count")
        if event.completion_tokens > count:
            # A stream update may carry several tokens. Use the producer's
            # endpoints and cumulative count, independent of consumer batching.
            if first is None:
                first = event.generated_at
            last = event.generated_until
            count = event.completion_tokens
        final = event
    end = perf_counter()
    if final is None or not final.finished or final.finish_reason not in ("stop", "length"):
        raise ValueError("incomplete oMLX generation")
    if final.prompt_tokens != len(ids) or final.cached_tokens or (final.finish_reason == "length" and count != budget):
        raise ValueError(f"unexpected oMLX counts: prompt={final.prompt_tokens} cached={final.cached_tokens} generated={count}")
    if (count < 1 or first is None or last is None or not request_start < first <= last <= end
            or (count > 1 and last == first) or first_chunk is None or not final.text.strip()):
        raise ValueError("missing oMLX response text, token count or timestamps")
    metrics = {
        "promptTokenCount": len(ids), "generatedTokenCount": count, "streamedChunkCount": chunks,
        "firstTokenLatencyMS": (first_chunk - start) * 1000, "stopReason": final.finish_reason,
        "totalGenerationTimeSeconds": end - start,
        "prefillMS": (first - request_start) * 1000,
        "promptTokensPerSecond": len(ids) / (first - request_start),
        "promptTokensPerSecondWallClock": len(ids) / (first_chunk - start),
    }
    if count > 1:
        metrics["decodeSeconds"] = last - first
        metrics["decodeTokensPerSecond"] = (count - 1) / metrics["decodeSeconds"]
    if chunks > 1 and last_chunk > first_chunk:
        metrics["decodeTokensPerSecondWallClock"] = (chunks - 1) / (last_chunk - first_chunk)
    return final.text, metrics


async def capture(args, engine, observed, model, load_s, prompt, budget, context):
    from jsonschema import Draft7Validator, FormatChecker
    from ortgenai_mac import device_info, pid_rusage, process_info, prompt_version, text_verdict

    validator = Draft7Validator(json.loads((REPO / "schema/result.v1.json").read_text()), format_checker=FormatChecker())
    device = device_info()
    device["buildConfiguration"] = "oMLX (Python venv)"
    version = prompt_version(args.task)
    campaign = args.output.parent
    decoded_dir = campaign / "omlx-logs"
    decoded_dir.mkdir(parents=True, exist_ok=True)
    for index in range(1, args.runs + 1):
        thermal, low_power = process_info()
        cold = index == 1
        metrics = {"coldRun": cold, "harnessStamp": STAMP, "contextTokensConfigured": context,
                   "initialThermalState": thermal}
        if cold:
            metrics["loadTimeSeconds"] = load_s
        conditions = {"runIndex": index, "runs": args.runs, "warm": not cold, "sampler": "greedy",
                      "temperature": 0.0, "topP": 1.0, "mtpEnabled": False, "maxOutputTokens": budget,
                      "thinking": "template-default", "contextBudget": context, "lowPowerMode": low_power}
        if version:
            conditions["promptVersion"] = version
        rec = {"schemaVersion": 1, "id": str(uuid.uuid4()), "timestamp": datetime.now(timezone.utc).isoformat(),
               "runtime": "omlx", "harnessStamp": STAMP, "engineVersion": f"{observed['version']} [engine-build={args.engine_build}]",
               "engineArtifact": f"oMLX@{observed['revision']} + MLX {observed['mlx']}, venv freeze sha256:{observed['freezeSha256']}",
               "device": device, "task": args.task, "conditions": conditions, "metrics": metrics,
               "model": {key: model[key] for key in ("id", "hfRevision", "quantization")},
               "provenance": {"campaign": campaign.name, "engine": "oMLX", **observed,
                              "engineClass": type(engine).__name__, "configSha256": model["config_sha256"],
                              "promptSha256": sha256(prompt.encode()).hexdigest()}}
        footprints = []
        stop = threading.Event()

        def sample():
            while True:
                usage = pid_rusage(os.getpid())
                if usage is not None:
                    footprints.append(usage.ri_phys_footprint / (1 << 20))
                if stop.wait(0.1):
                    return

        sampler = threading.Thread(target=sample)
        sampler.start()
        try:
            try:
                text, counters = await generate(engine, prompt, budget, context)
            finally:
                stop.set()
                sampler.join()
            metrics.update(counters)
            decoded = decoded_dir / f"{rec['id']}.decoded.txt"
            decoded.write_text(text, encoding="utf-8")
            rec["provenance"]["decodedText"] = str(decoded.relative_to(campaign))
            rec["outputSample"] = text[:200]
            verdict = text_verdict(args.task, text)
            if verdict:
                conditions["textCheck"] = verdict
                if verdict["status"] != "PASS":
                    raise ValueError(f"text check: {verdict['flags']}")
            rec["status"] = "ok"
        except Exception as exc:
            rec.update(status="failed", failureDetail=str(exc))
            conditions.setdefault("textCheck", {"status": "FAIL", "flags": ["generation-failed"]})
        if footprints:
            metrics.update(memoryMedianMB=statistics.median(footprints), memoryPeakDuringDecodeMB=max(footprints),
                           memorySampleCount=len(footprints))
        metrics["finalThermalState"] = process_info()[0]
        validator.validate(rec)
        with args.output.open("a", encoding="utf-8") as out:
            out.write(json.dumps(rec, ensure_ascii=False, allow_nan=False) + "\n")
        print(f"{rec['status']} {args.task} run {index}/{args.runs}: {metrics.get('generatedTokenCount', 0)} tokens",
              flush=True)
        if rec["status"] != "ok":
            raise RuntimeError(rec["failureDetail"])


async def run(args, observed, model):
    from omlx._torch_stub import install
    install()
    from omlx.engine_pool import EnginePool
    from omlx.model_settings import ModelSettingsManager
    from omlx.engine.vlm import VLMBatchedEngine
    from ortgenai_mac import task_input

    prompt, budget = task_input(args.task)
    # BenchmarkRunner's default estimate for short-chat; dynamic KV grows on demand.
    default_context = 2048 if args.task == "long-context-1024-gen256" else len(prompt) // 3 + 16 + budget + 512
    context = args.context_tokens or default_context
    with tempfile.TemporaryDirectory(prefix="omlx-settings-") as base:
        manager = ModelSettingsManager(Path(base))
        pool = EnginePool()
        pool._settings_manager = manager
        try:
            pool.discover_models([str(args.model_dir.parent)], [])
            matches = [key for key, entry in pool._entries.items() if Path(entry.model_path).resolve() == args.model_dir]
            if len(matches) != 1:
                raise ValueError(f"oMLX did not discover the staged model unambiguously: {matches}")
            key, = matches
            settings = manager.get_settings(key)
            settings.trust_remote_code = True
            settings.mtp_enabled = False
            settings.vlm_mtp_enabled = False
            settings.max_context_window = context
            manager.set_settings(key, settings)
            pool.apply_settings_overrides(manager)
            start = perf_counter()
            engine = await pool.get_engine(key, force_lm=False)
            load_s = perf_counter() - start
            if not isinstance(engine, VLMBatchedEngine):
                raise ValueError(f"expected VLMBatchedEngine, loaded {type(engine).__name__}")
            effective = engine._model_settings
            if effective is None or effective.mtp_enabled or effective.vlm_mtp_enabled:
                raise ValueError("loaded engine does not confirm MTP off")
            await capture(args, engine, observed, model, load_s, prompt, budget, context)
        finally:
            await pool.shutdown()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--engine-build", required=True)
    parser.add_argument("--model-id", required=True)
    parser.add_argument("--model-dir", type=Path, required=True, help="local staged model with its REVISION file")
    parser.add_argument("--task", required=True, choices=TASKS)
    parser.add_argument("--runs", type=int, default=4)
    parser.add_argument("--context-tokens", type=int)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--check", action="store_true", help="verify package and model metadata only")
    args = parser.parse_args()
    args.model_dir = args.model_dir.resolve()
    if args.runs < 1 or (args.context_tokens is not None and args.context_tokens < 1):
        parser.error("runs and context-tokens must be positive")
    if not args.check and args.output is None:
        parser.error("capture needs --output")
    try:
        observed, model = check_inputs(args)
        print(f"Verified oMLX {observed['version']}@{observed['revision']} + MLX {observed['mlx']}, "
              f"freeze sha256:{observed['freezeSha256']}, {model['id']}@{model['hfRevision']}", flush=True)
        if not args.check:
            asyncio.run(run(args, observed, model))
    except (OSError, ValueError, metadata.PackageNotFoundError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f"refusing oMLX: {exc}\n")


if __name__ == "__main__":
    main()

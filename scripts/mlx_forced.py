#!/usr/bin/env python3
"""The forced prefill / decode task with MLX's Python package: one process, one load, N passes, one record a pass.

  <venv>/bin/python mlx_forced.py --bench <bench checkout> --model-id mlx-community/Qwen3-0.6B-4bit \\
      --revision <40-hex> --spec 1024x256 --runs 4 --output <campaign dir>/<file>.jsonl [--check]

The bench's own Python arm (scripts/mlxlm_mac.py) has the text tasks only. This file adds the forced task and takes the
rest from there: which environment is registered, the check of the versions and of the libraries' sha256, the folder of the
model, the facts about the Mac. The work is mlx_lm's own benchmark loop (stream_generate with the stop tokens emptied, the
package's prompt step of 2,048), with two differences: the token ids are the ones of our app's MLX arm (SplitMix64, seed 0)
and not mx.random's, and the first pass is a record too (passState "first pass") and no silent warm-up.

mlx_lm's clock: the prompt ends when the first output token is there; the reply rate is 256 tokens over the time after it,
as our app counts it for MLX (for llama.cpp the app counts 255 over that time, 0.4 % less).

--check looks at the environment and the folder and loads nothing. Exit: 0 fine, 1 a pass failed, 75 not staged.
"""
import argparse
import ast
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shlex
import sys
import time
import uuid

STAMP = "mlx-lm-mac-forced-v1-2026-12-23"
STEP = 2048
HOME = str(Path.home())
MASK = (1 << 64) - 1
GAMMA = 0x9E3779B97F4A7C15


def app_ids(count, vocab, seed=0):
    """The ids of the app's forced task: SplitMix64, one step before each draw."""
    state = (seed + GAMMA) & MASK
    out = []
    for _ in range(count):
        state = (state + GAMMA) & MASK
        z = state
        z = ((z ^ (z >> 30)) * 0xBF58476D1CE4E5B9) & MASK
        z = ((z ^ (z >> 27)) * 0x94D049BB133111EB) & MASK
        out.append((z ^ (z >> 31)) % vocab)
    return out


def record(arm, args, ctx, run, res, before, after):
    from engine_settings import MLX_SDPA_STAMP
    from run_flags import COUNT_FLAGS
    prefill, decode = ctx["spec"]
    threshold = ctx["engineSettings"].get("MLX_SDPA_D512_MIN_KL")
    stamp = STAMP + (MLX_SDPA_STAMP + threshold if threshold is not None else "")
    flags = []
    if res["prompt_tokens"] != prefill:
        flags.append(COUNT_FLAGS[0])
    if res["tokens"] != decode:
        flags.append(COUNT_FLAGS[1])
    prompt_s = res["prompt_tokens"] / res["prompt_tps"]
    libs, have = ctx["libraries"], ctx["engines"]
    return {
        "schemaVersion": 1, "id": str(uuid.uuid4()),
        "timestamp": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "runtime": arm.RUNTIME, "engineVersion": ctx["engine_version"],
        "engineArtifact": f"mlx {have['mlx']} + mlx-metal {have['mlx-metal']} + mlx-lm {have['mlx-lm']} "
                          f"(libmlx.dylib sha256:{libs.get('mlx/lib/libmlx.dylib', '?')})",
        "model": {"id": args.model_id, "quantization": ctx["quantization"], "file": ctx["place"],
                  "hfRepoId": args.model_id, "hfRevision": args.revision},
        "task": f"native-benchmark-{prefill}x{decode}", "device": ctx["device"],
        "metrics": {
            "coldRun": run == 1, "prefillTokensPerSecond": res["prompt_tps"], "decodeTokensPerSecond": res["generation_tps"],
            "promptTokenCount": res["prompt_tokens"], "generatedTokenCount": res["tokens"],
            "firstTokenLatencyMS": 1000.0 * prompt_s, "loadTimeSeconds": ctx["load_s"] if run == 1 else 0,
            "memoryPeakAllocatedMB": res["peak"] / 1e6, "wallSeconds": round(res["wall"], 3),
            "initialThermalState": before["thermal"], "finalThermalState": after["thermal"], "harnessStamp": stamp},
        "conditions": {
            "passState": "first pass" if run == 1 else "after a full pass", "runIndex": run, "warm": run > 1,
            "regime": "warm" if run > 1 else "cold", "warmupGenerations": 0,
            "instrument": "mlx_lm.stream_generate, forced ids (SplitMix64 seed 0, as the app's MLX arm)",
            "sampler": "greedy (mlx_lm stream_generate default sampler, temperature 0)", "stopTokensIgnored": True,
            "engineSettings": ctx["engineSettings"], "maxOutputTokens": decode, "prefillStepSize": STEP, "mlxPrefillSplit": res["split"],
            "gpuAccelerator": "MLX Metal", "engines": have, "engineLibraries": libs,
            "pythonExecutable": sys.executable.replace(HOME, "~"), "pythonVersion": platform.python_version(),
            "versionSlot": "beside" if args.beside else "pinned", "pinnedVersion": ctx["pinned_version"],
            "thermalInitial": before["thermal"], "thermalFinal": after["thermal"],
            "loadAverage": before["loadAverage"][0], "loadAverages": before["loadAverage"],
            "cpuSpeedLimit": before["cpuSpeedLimit"], "launchWallSeconds": round(res["wall"], 3),
            "modelLoadSeconds": ctx["load_s"],
            **({"busyOthers": before["others"]} if before.get("others") is not None else {}),
            **({"protocolFlags": flags} if flags else {})},
        "harnessStamp": stamp,
        "provenance": {"harness": "mlx_forced.py with scripts/mlxlm_mac.py", "campaign": args.output.parent.name,
                       "command": shlex.join(["python", Path(__file__).name] + [a.replace(HOME, "~") for a in sys.argv[1:]]), "definitions": arm.DEFINITIONS,
                       "memoryBasis": arm.MEMORY_BASIS, "modelFolder": ctx["place"], "modelWeights": ctx["weights"],
                       "replyIdsSHA256": res["reply_sha"], "vocabSize": ctx["vocab"], "seed": 0,
                       "hostBefore": before, "hostAfter": after},
        "status": "failed" if flags else "ok"}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--bench", type=Path, required=True)
    ap.add_argument("--model-id", required=True)
    ap.add_argument("--revision", required=True)
    ap.add_argument("--spec", default="1024x256")
    ap.add_argument("--runs", type=int, default=4)
    ap.add_argument("--output", type=Path, required=True)
    ap.add_argument("--beside", default="", help="a newer release of ops/beside-pins.json in place of the pin")
    ap.add_argument("--check", action="store_true")
    args = ap.parse_args()
    if args.runs < 1:
        ap.error("--runs: 1 or more")
    if not re.fullmatch(r"[1-9]\d*x[1-9]\d*", args.spec):
        ap.error("--spec: the tokens read and written, as in 1024x256")
    if not (args.bench / "scripts" / "mlxlm_mac.py").is_file():
        ap.error(f"--bench: {args.bench} is no checkout of this repository")
    args.output = args.output.resolve()
    spec = tuple(int(n) for n in args.spec.split("x"))
    sys.path.insert(0, str(args.bench.resolve() / "scripts"))
    from engine_settings import settings
    plan = settings("mlx", spec[1], STEP, model_id=args.model_id)
    os.environ.update(plan.env)  # Checking the distribution can import mlx.
    import mlxlm_mac as arm
    try:
        entry, pinned_version = arm.load_entry(arm.REPO / "environment.lock.json", arm.REPO / "ops" / "beside-pins.json", args.beside)
        versions, libraries = arm.check_environment(entry)
        folder, weights = arm.model_folder(args.model_id, None, args.revision)
    except arm.NotStaged as e:
        print(f"NOT STAGED mlx-lm {args.model_id}: {e}", file=sys.stderr)
        return arm.EXIT_NOT_STAGED
    config = json.loads((folder / "config.json").read_text())
    kind = (config.get("model_type") or "").replace("-", "_")
    # mlx_lm maps a few names onto another model file (utils.MODEL_REMAPPING, read here without importing the package)
    for node in ast.parse((arm.site_root() / "mlx_lm" / "utils.py").read_text()).body:
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "MODEL_REMAPPING":
            kind = ast.literal_eval(node.value).get(kind, kind)
    if not (arm.site_root() / "mlx_lm" / "models" / f"{kind}.py").is_file():
        print(f"NOT STAGED mlx-lm {args.model_id}: mlx_lm {versions['mlx-lm']} has no model file for {kind!r}", file=sys.stderr)
        return arm.EXIT_NOT_STAGED
    if args.check:
        print(f"CHECK mlx-lm {args.model_id} {args.spec} runs={args.runs} mlx={versions['mlx']} mlx-lm={versions['mlx-lm']} "
              f"step={STEP} folder={folder}")
        return 0

    import mlx.core as mx
    from mlx_lm import load, stream_generate
    vocab = config.get("vocab_size") or config["text_config"]["vocab_size"]
    ids = app_ids(spec[0], vocab)
    t0 = time.perf_counter()
    model, tokenizer = load(str(folder))
    load_s = round(time.perf_counter() - t0, 3)
    tokenizer._eos_token_ids = set(plan.record["_eos_token_ids"])    # as mlx_lm's benchmark does: no early stop
    ctx = {"spec": spec, "engineSettings": plan.record, "engine_version": entry["engine_version"],
           "engines": dict(versions, python=platform.python_version()), "libraries": libraries, "pinned_version": pinned_version,
           "place": f"{args.model_id}/{args.revision}",      # no path of this Mac in a record: the repository and its commit
           "weights": [{"name": p.name, "bytes": p.stat().st_size} for p in weights],
           "quantization": arm.quantization_label(config), "device": arm.device_info(), "load_s": load_s, "vocab": vocab}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    bad = False
    before = arm.host_snapshot()
    for run in range(1, args.runs + 1):
        mx.reset_peak_memory()
        cuts, tokens, last = [], [], None
        tic = time.perf_counter()
        for last in stream_generate(model, tokenizer, ids, **plan.options,
                                    prompt_progress_callback=lambda done, total: cuts.append(done)):
            tokens.append(last.token)
        wall = time.perf_counter() - tic
        if last is None:
            print(f"mlx-lm: run={run} gave no token", file=sys.stderr)
            return 1
        after = arm.host_snapshot()
        res = {"prompt_tokens": last.prompt_tokens, "prompt_tps": last.prompt_tps, "generation_tps": last.generation_tps,
               "tokens": len(tokens), "wall": wall, "peak": mx.get_peak_memory(),
               "split": "+".join(str(b - a) for a, b in zip(cuts, cuts[1:]) if b > a),
               "reply_sha": hashlib.sha256(json.dumps(tokens).encode()).hexdigest()}
        rec = record(arm, args, ctx, run, res, before, after)
        arm.write_record(rec, args.output)      # the one place for it: no home folder in a record
        print(f"mlx-lm: run={run} prompt={res['prompt_tps']:.1f} reply={res['generation_tps']:.1f} tok/s "
              f"split={res['split']} status={rec['status']}", flush=True)
        bad = bad or rec["status"] != "ok"
        before = after
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())

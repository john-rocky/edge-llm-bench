"""One process of LiteRT-LM through Google's Windows package litert-lm-api: one engine, one JSON line for each pass.

It lies on the PC beside the unpacked wheel (<engines>\\google-<version>\\: the .whl, package\\, this file) and is started
by run_job.ps1. The first line, LITERTLM_PACKAGE, says what runs: the wheel, the library, the settings. Then one
LITERTLM_RUN line for each pass, the mark and the names of scripts/litertlm_package_bench.py (Linux).

--prefill P --decode D: the package's own benchmark (litert_lm.Benchmark), the counts forced.
--chat FILE: the text of FILE as one user message in a new conversation for each pass.
Everything that is not passed is the package's default: --threads=default passes no count, --ynnpack auto passes nothing.
The job supplies a private CPU weight cache for each model. GPU launches leave caching off.
"""
import argparse
import dataclasses
import glob
import hashlib
import json
import os
import platform
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
PACKAGE = os.path.join(HERE, "package")
sys.path.insert(0, PACKAGE)
sys.dont_write_bytecode = True
sys.path.append(os.path.join(HERE, "..", "scripts"))
from engine_settings import settings  # noqa: E402
from litertlm_timing import chat_times  # noqa: E402


def sha256(path):
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def one_message(engine, ready, text, budget, turn):
    """The benchmark info of one turn, with the answer and the seconds to its first token and first text."""
    with engine.create_conversation(**turn.options) as talk:
        pieces, channels, first, start = [], set(), None, time.perf_counter()
        stats = None
        for piece in talk.send_message_stream(text):
            first = first if first is not None else time.perf_counter() - start
            stats = getattr(piece, "executor_stats", None) or stats
            channels.update(piece.channels)
            pieces += [*piece.channels.values(), str(piece)]
        info = chat_times(talk, ready, start, first)
    if stats and isinstance(stats.metrics, dict):
        info.update({k: v for k, v in stats.metrics.items() if k.startswith("mtp_")})
    return dict(info, max_output_tokens=budget,
                reached_max_output=info["last_decode_token_count"] >= budget, channels=sorted(channels), answer="".join(pieces))


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--model", required=True)
    parser.add_argument("--backend", choices=("cpu", "gpu"), required=True)
    parser.add_argument("--threads", default="default", help="a number, or default: nothing is passed")
    parser.add_argument("--ynnpack", choices=("auto", "on", "off"), default="auto")
    parser.add_argument("--context", type=int, required=True)
    parser.add_argument("--passes", type=int, required=True)
    parser.add_argument("--prefill", type=int)
    parser.add_argument("--native-prompt-file")
    parser.add_argument("--decode", type=int)
    parser.add_argument("--chat")
    parser.add_argument("--drafter", choices=("off", "on", "adaptive"))
    parser.add_argument("--max-output", type=int, default=128)
    parser.add_argument("--cache-dir")
    args = parser.parse_args()
    if (args.backend == "cpu") != bool(args.cache_dir):
        parser.error("--cache-dir is required on the CPU and only there")
    if bool(args.chat) == bool(args.prefill and args.decode):
        parser.error("either --chat or --prefill and --decode")
    if args.drafter and not args.chat:
        parser.error("--drafter needs --chat")
    threads = None if args.threads == "default" else int(args.threads)
    if args.backend == "gpu" and (threads is not None or args.ynnpack != "auto"):
        parser.error("--threads and --ynnpack are for the CPU")

    wheels = glob.glob(os.path.join(HERE, "*.whl"))
    library = os.path.join(PACKAGE, "litert_lm", "litert-lm.dll")
    print("LITERTLM_PACKAGE " + json.dumps({
        "wheel": [{"name": os.path.basename(w), "sha256": sha256(w)} for w in wheels],
        "library": {"name": os.path.basename(library), "sha256": sha256(library)},
        "python": platform.python_version(), "model": os.path.basename(args.model), "backend": args.backend,
        "threads": args.threads if threads is None else threads, "ynnpack": args.ynnpack, "context": args.context,
        "passes": args.passes, "prefill": args.prefill, "decode": args.decode,
        "chat": os.path.basename(args.chat) if args.chat else None}), flush=True)

    import litert_lm
    # Only at this level the engine names the GPU, and the library each part of the model runs on.
    litert_lm.set_min_log_severity(litert_lm.LogSeverity.VERBOSE)
    prompt = None
    if args.native_prompt_file:
        with open(args.native_prompt_file, encoding="utf-8") as f:
            prompt = f.read()
    plan = settings("package", litert_lm, args.backend, args.context, args.cache_dir, threads,
                    args.ynnpack, args.prefill, args.decode, api="windows", prompt=prompt, drafter=args.drafter)
    if args.chat:
        with open(args.chat, encoding="utf-8") as f:
            text = f.read()
        engine = litert_lm.Engine(args.model, **plan.options)
        ready = time.perf_counter()
        turn = settings("conversation", litert_lm, args.max_output, "mac-gpu" if args.drafter else "stream",
                        False if args.drafter else None)
        plan.record.update(turn.record)
        run = lambda: one_message(engine, ready, text, args.max_output, turn)
    else:
        engine = litert_lm.Benchmark(args.model, **plan.options)
        run = lambda: dataclasses.asdict(engine.run())
    with engine:
        for number in range(1, args.passes + 1):
            print("LITERTLM_RUN " + json.dumps({"pass": number, **run(), "engineSettings": plan.record}), flush=True)


if __name__ == "__main__":
    main()

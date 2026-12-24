#!/usr/bin/env python3
"""One process of LiteRT-LM's Python package, one JSON line per run: its own benchmark (--prefill), or a chat reply (--prompt).

`litert-lm benchmark` of the same package calls the benchmark class (litert_lm.Benchmark), but prints only the average of
its runs and the token counts it was asked for. Here each run prints the counts and speeds the engine reports. The engine
is created once: run 1 is cold, the later runs are warm. No weight cache is read or written. The engine counts from its
own start to each run's first token, so a benchmark run also says how long after the engine's opening it began (after_open_in_second).

A chat reply is one message in a new conversation on that engine, with the model file's own chat template and sampler. A
conversation of one message has one prompt pass, the whole prompt with its template, and the package's "last prefill" is that
pass. Each reply says how many passes the engine counted (prefill_turns); linux_launch.py refuses a reply with another number
than one. (The benchmark class with a prompt text adds the template's end as a pass of its own and reports that one.)

The first token of a reply is on the engine's clock, which starts with its loading: laid on this program's clock, it is timed
from the call. The first text comes later where the engine holds pieces back (Qwen3's <think> and the line break behind it) and
is timed for itself. The engine's own time to first token is an estimate and is not used.

linux_launch.py and run_linux_cpu.py put the verified, unpacked package on PYTHONPATH and read the lines that start with LITERTLM_RUN.
"""
import argparse
import ctypes
import dataclasses
import json
import time

import litert_lm

MARK = "LITERTLM_RUN "


def prefill_turns(conversation):
    """The prompt passes the engine counted: the package reads the number too, but does not hand it on."""
    from litert_lm import _ffi
    lib = conversation._lib
    info = _ffi.create_checked(lib, "litert_lm_conversation_get_benchmark_info", conversation._ptr)
    try:
        return _ffi.get_checked(lib, "litert_lm_benchmark_info_get_num_prefill_turns", ctypes.c_size_t, info)
    finally:
        lib.litert_lm_benchmark_info_delete(info)


def benchmark(engine, opened):
    """One run of the benchmark -> the engine's counts and speeds, the seconds from its opening to this run's begin."""
    sent = time.perf_counter()
    return dict(dataclasses.asdict(engine.run()), after_open_in_second=sent - opened)


def chat(engine, ready, prompt, budget, thinking=None):
    """One reply -> the engine's counts and speeds, the seconds to the first token and to the first piece of text, the reply with
    what the model thought. ready: when the engine had been loaded, on this program's clock. thinking: what the model's chat template
    is told, None = nothing."""
    told = {} if thinking is None else dict(thinking_config=litert_lm.interfaces.ThinkingConfig(enable_thinking=thinking))
    with engine.create_conversation(max_output_tokens=budget, **told) as conversation:
        pieces, first, start = [], None, time.perf_counter()
        for piece in conversation.send_message_stream(prompt):
            first = first or time.perf_counter() - start
            pieces += [*piece.channels.values(), str(piece)]
        info = dataclasses.asdict(conversation.get_benchmark_info())
        token = ready - info["init_time_in_second"] + info["init_to_first_token_time_in_second"] - start
        return dict(info, prefill_turns=prefill_turns(conversation), first_token_in_second=token, first_text_in_second=first,
                    reply="".join(pieces))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", required=True)
    for name in ("threads", "context", "decode", "runs"):
        parser.add_argument(f"--{name}", type=int, required=True)
    task = parser.add_mutually_exclusive_group(required=True)
    task.add_argument("--prefill", type=int, help="the benchmark: so many prompt tokens, --decode reply tokens")
    task.add_argument("--prompt", help="a chat message, answered with at most --decode tokens")
    parser.add_argument("--thinking", choices=("true", "false"), help="told to the chat template with --prompt; without it nothing is")
    args = parser.parse_args()
    # The lines that name the delegate each part of the model runs on are printed at this level only.
    litert_lm.set_min_log_severity(litert_lm.LogSeverity.VERBOSE)
    # The last setting: no helper model guesses ahead. A conversation takes it from its engine.
    options = dict(backend=litert_lm.interfaces.CPU(thread_count=args.threads), max_num_tokens=args.context, cache_dir=":nocache",
                   speculative_decoding_config=litert_lm.SpeculativeDecodingConfig(mode=litert_lm.SpeculativeDecodingMode.OFF))
    if args.prompt:
        engine = litert_lm.Engine(args.model, **options, enable_benchmark=True)
        ready = time.perf_counter()
        run = lambda: chat(engine, ready, args.prompt, args.decode, args.thinking and args.thinking == "true")
    else:
        engine = litert_lm.Benchmark(args.model, prefill_tokens=args.prefill, decode_tokens=args.decode, **options)
        run = lambda: benchmark(engine, opened)
    with engine:
        if not args.prompt:
            engine._get_or_create_engine()  # entering a Benchmark does not load it
            opened = time.perf_counter()
        for _ in range(args.runs):
            print(MARK + json.dumps(run()), flush=True)


if __name__ == "__main__":
    main()

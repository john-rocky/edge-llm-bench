#!/usr/bin/env python3
"""One process of LiteRT-LM through its Python package, one JSON line per run: its own benchmark, or a chat reply (--prompt or --prompt-file).

`litert-lm benchmark` of the same package calls the benchmark class (litert_lm.Benchmark), but prints only the average of
its runs and the token counts it was asked for. Here each run prints the counts and speeds the engine reports. The engine
is created once: run 1 is cold, the later runs are warm. The CPU keeps its weight cache. The launch that writes it does not count. The engine counts from its
own start to each run's first token, so a benchmark run also says how long after the engine's opening it began (after_open_in_second).

With --prompt, a chat reply is one message in a new conversation on that engine, with the model file's own chat template and sampler. A
conversation of one message has one prompt pass, the whole prompt with its template, and the package's "last prefill" is that
pass. Each reply says how many passes the engine counted (prefill_turns); linux_launch.py refuses a reply with another number
than one. (The benchmark class with a prompt text adds the template's end as a pass of its own and reports that one.)

The first token of a reply is on the engine's clock, which starts with its loading: laid on this program's clock, it is timed
from the call. The first text comes later where the engine holds pieces back (Qwen3's <think> and the line break behind it) and
is timed for itself. The engine's own time to first token is an estimate and is not used.

With --prompt-file each run is a new conversation of the package's chat API with that one message, sampled as the
model file says, and its line holds the reply too. The package's own summary gives the speed of the last prefill turn
only, and an engine can add a short turn after the reply. The prompt is the first turn, so the counts and speeds here are
that turn's, read through the same C functions the package reads them with.

With --ask it asks behind the runs the four short questions of answer_check.py, the way that script does (greedy, thinking off), and
prints one line that starts with LITERTLM_ANSWERS: each text with its number of tokens, or why there are none. Nothing is
timed after the runs.

On Windows each line also has what the processor did during its run (windows_pc.processor_times).

linux_launch.py, run_linux_cpu.py and run_windows_pc.py put the verified, unpacked package on PYTHONPATH and read the lines that start
with LITERTLM_RUN.
"""
import argparse
import ctypes
import dataclasses
import json
from pathlib import Path
import time

import litert_lm

import windows_pc

MARK, ANSWERS = "LITERTLM_RUN ", "LITERTLM_ANSWERS "


def alone():
    """No second model guesses the next tokens for the large one."""
    return litert_lm.SpeculativeDecodingConfig(mode=litert_lm.SpeculativeDecodingMode.OFF)


def first_turn(chat):
    """The numbers of a conversation's first prefill and first decode turn, under the names of BenchmarkInfo."""
    from litert_lm import _ffi
    info = _ffi.create_checked(chat._lib, "litert_lm_conversation_get_benchmark_info", chat._ptr)
    try:
        def read(name, kind, *where):
            return _ffi.get_checked(chat._lib, f"litert_lm_benchmark_info_get_{name}", kind, info, *where)
        found = {"time_to_first_token_in_second": read("time_to_first_token", ctypes.c_double),
                 "init_time_in_second": read("total_init_time_in_second", ctypes.c_double),
                 "init_to_first_token_time_in_second": read("init_to_first_token_time_in_second", ctypes.c_double)}
        for turn in ("prefill", "decode"):
            found[f"{turn}_turns"] = read(f"num_{turn}_turns", ctypes.c_size_t)
            if not found[f"{turn}_turns"]:
                raise SystemExit(f"the engine reported no {turn} turn")
            found[f"last_{turn}_token_count"] = read(f"{turn}_token_count_at", ctypes.c_size_t, 0)
            found[f"last_{turn}_tokens_per_second"] = read(f"{turn}_tokens_per_sec_at", ctypes.c_double, 0)
        return found
    finally:
        chat._lib.litert_lm_benchmark_info_delete(info)


def replies(args, backend):
    """One reply per run to the prompt, each in a conversation of its own."""
    prompt = Path(args.prompt_file).read_text(encoding="utf-8") if args.prompt_file is not None else args.prompt
    context = None if args.thinking is None else {"enable_thinking": args.thinking in ("on", "true")}
    engine = litert_lm.Engine(args.model, backend=backend, max_num_tokens=args.context, cache_dir=args.cache_dir,
                              enable_benchmark=True, speculative_decoding_config=alone())
    ready = time.perf_counter()
    with engine:
        opened = time.perf_counter()
        for _ in range(args.runs):
            if args.prompt is not None:
                yield chat(engine, ready, prompt, args.decode, None if context is None else context["enable_thinking"])
                continue
            with engine.create_conversation(max_output_tokens=args.decode, extra_context=context) as conversation:
                began = time.perf_counter()
                message = conversation.send_message(prompt)
                seconds = time.perf_counter() - began
                # A thinking model's thoughts come in a channel of their own. They are part of what it wrote.
                reply = "".join([*message.channels.values(), str(message.contents)])
                yield dict(first_turn(conversation), reply=reply, seconds=seconds, after_open_in_second=began - opened)
        if args.ask:
            print_answers(engine)


def print_answers(engine):
    try:
        answers = list(short_answers(engine))
    except Exception as exc:  # the runs before it stay; whoever reads the line gets the reason
        answers = f"{type(exc).__name__}: {exc}"
    print(ANSWERS + json.dumps(answers), flush=True)


def short_answers(engine):
    import answer_check
    for question, _ in answer_check.QUESTIONS:
        with engine.create_conversation(sampler_config=litert_lm.SamplerConfig(top_k=1, temperature=0.0),
                                        max_output_tokens=answer_check.LIMIT,
                                        extra_context={"enable_thinking": False}) as chat:
            text = str(chat.send_message(question).contents)
            yield text, first_turn(chat)["last_decode_token_count"]


def benchmark(args, backend):
    """The package's own benchmark, once per run."""
    with litert_lm.Benchmark(args.model, backend=backend, prefill_tokens=args.prefill, decode_tokens=args.decode,
                             max_num_tokens=args.context, cache_dir=args.cache_dir, speculative_decoding_config=alone()) as engine:
        engine._get_or_create_engine()  # entering a Benchmark does not load it
        opened = time.perf_counter()
        for _ in range(args.runs):
            began = time.perf_counter()
            info = engine.run()
            yield dict(dataclasses.asdict(info), seconds=time.perf_counter() - began, after_open_in_second=began - opened)
    if args.ask:  # a Benchmark holds no conversation
        with litert_lm.Engine(args.model, backend=backend, max_num_tokens=args.context, cache_dir=args.cache_dir,
                              enable_benchmark=True, speculative_decoding_config=alone()) as engine:
            print_answers(engine)


def prefill_turns(conversation):
    """The prompt passes the engine counted: the package reads the number too, but does not hand it on."""
    from litert_lm import _ffi
    lib = conversation._lib
    info = _ffi.create_checked(lib, "litert_lm_conversation_get_benchmark_info", conversation._ptr)
    try:
        return _ffi.get_checked(lib, "litert_lm_benchmark_info_get_num_prefill_turns", ctypes.c_size_t, info)
    finally:
        lib.litert_lm_benchmark_info_delete(info)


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
    parser.add_argument("--cache-dir", help="the CPU weight cache folder for this package and model")
    parser.add_argument("--backend", choices=("cpu", "gpu"), default="cpu")
    parser.add_argument("--threads", type=int, help="CPU threads (cpu; default: the engine's own number)")
    what = parser.add_mutually_exclusive_group(required=True)
    what.add_argument("--prefill", type=int, help="the benchmark: this many synthetic prompt tokens")
    what.add_argument("--prompt-file", help="a text prompt, answered through the chat API")
    what.add_argument("--prompt", help="a chat message, answered with at most --decode tokens")
    parser.add_argument("--thinking", choices=("on", "off", "true", "false"), help="told to the chat template (default: the template's own)")
    parser.add_argument("--ask", action="store_true", help="also ask the four short questions, behind the runs")
    for name in ("context", "decode", "runs"):
        parser.add_argument(f"--{name}", type=int, required=True)
    args = parser.parse_args()
    if args.backend == "gpu":
        args.cache_dir = ":nocache"
    elif not args.cache_dir:
        parser.error("the CPU needs --cache-dir")
    # The lines that name the delegate each part of the model runs on are printed at this level only.
    litert_lm.set_min_log_severity(litert_lm.LogSeverity.VERBOSE)
    backend = (litert_lm.interfaces.GPU() if args.backend == "gpu" else
               litert_lm.interfaces.CPU(thread_count=args.threads))
    before = windows_pc.processor_times()
    for row in (replies if args.prompt_file is not None or args.prompt is not None else benchmark)(args, backend):
        after = windows_pc.processor_times()
        print(MARK + json.dumps(dict(row, processor=[before, after]) if after else row), flush=True)
        before = after


if __name__ == "__main__":
    main()

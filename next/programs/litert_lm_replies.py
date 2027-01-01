"""Ask a model several times in one start of LiteRT-LM's Python package and print each reply as it comes.

    python3 litert_lm_replies.py FILE --prompt-file FILE --tokens N --replies N [--backend cpu|gpu] [--threads N] [--context N]
                                 [--draft on|off] [--thinking true|false] [--rest SECONDS] [--cache-dir FOLDER]

The Python is the one that the package lives in. Every reply stands behind a line "<<< reply N >>>", and one line of JSON behind it
holds what the engine says of it: prompt_tokens, reply_tokens, prefill_tps, decode_tps, and first_s and ended_s, the seconds from the
question to the first token and to the end of the reply. Outside the engine we time the first and last text and the end of the stream.
The engine's log goes to standard error.

Each question starts a new conversation. The engine can keep its files on disk when given a cache folder.
The question goes through the chat template of the file, and the sampler is the file's own."""
import argparse
import ctypes
import json
import sys
import time

import litert_lm


def say(text):
    sys.stdout.buffer.write(text.encode("utf-8", "replace"))
    sys.stdout.buffer.flush()


def turns(conversation):
    """[(tokens, tokens per second)] of what the engine read. The first is the question. Behind a reply it can read a short turn more, and the
    package's own summary holds the last one alone."""
    info_of, value_of = "litert_lm_conversation_get_benchmark_info", "litert_lm_benchmark_info_get_"
    try:
        from litert_lm import _ffi
        lib = conversation._lib
        checked = hasattr(_ffi, "get_checked")      # from 0.19.0 on a call gives a status, and its value through a pointer
        info = _ffi.create_checked(lib, info_of, conversation._ptr) if checked else getattr(lib, info_of)(conversation._ptr)
    except (ImportError, AttributeError):       # not one of the packages that are known. No speed is better than that of another turn
        return [(None, None)]
    try:
        def get(name, kind, *where):
            return _ffi.get_checked(lib, value_of + name, kind, info, *where) if checked else getattr(lib, value_of + name)(info, *where)
        return [(get("prefill_token_count_at", ctypes.c_size_t, n), get("prefill_tokens_per_sec_at", ctypes.c_double, n))
                for n in range(get("num_prefill_turns", ctypes.c_size_t))]
    finally:
        lib.litert_lm_benchmark_info_delete(info)


def benchmark(a, backend, draft, question):
    prompt = {"prompt": question} if question else {}
    with litert_lm.Benchmark(a.file, backend=backend, max_num_tokens=a.context, cache_dir=a.cache_dir,
                             prefill_tokens=a.prompt_tokens, decode_tokens=a.tokens, **draft, **prompt) as engine:
        engine._get_or_create_engine()       # Entering a Benchmark leaves the model unloaded.
        opened = time.perf_counter()
        for n in range(1, a.replies + 1):
            if n > 1 and a.rest: time.sleep(a.rest)
            say(f"<<< reply {n} >>>\n")
            asked = time.perf_counter()
            info = engine.run()
            elapsed = time.perf_counter() - asked
            since = getattr(info, "init_to_first_token_time_in_second", None)
            first = opened - info.init_time_in_second + since - asked if since and info.init_time_in_second else None
            say(json.dumps(dict(prompt_tokens=info.last_prefill_token_count, reply_tokens=info.last_decode_token_count,
                                prefill_tps=info.last_prefill_tokens_per_second, decode_tps=info.last_decode_tokens_per_second,
                                first_s=first, ended_s=elapsed, outside=dict(end_ms=1000 * elapsed))) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter, allow_abbrev=False)
    parser.add_argument("file")
    parser.add_argument("--prompt-file")
    parser.add_argument("--prompt-tokens", type=int)
    parser.add_argument("--cache-dir")
    parser.add_argument("--tokens", type=int, default=128)
    parser.add_argument("--replies", type=int, default=1)
    parser.add_argument("--rest", type=float, default=0)
    parser.add_argument("--backend", choices=("cpu", "gpu"), default="cpu")
    parser.add_argument("--threads", type=int)
    parser.add_argument("--context", type=int, help="tokens to keep room for")
    parser.add_argument("--draft", choices=("on", "off"), default="off", help="the draft model inside the file")
    parser.add_argument("--thinking", choices=("true", "false"))
    a = parser.parse_args()
    question = None
    if a.prompt_file:
        with open(a.prompt_file, encoding="utf-8", newline="") as file:
            question = file.read()
    elif not a.prompt_tokens:
        parser.error("Give --prompt-file or --prompt-tokens")
    litert_lm.set_min_log_severity(litert_lm.LogSeverity.VERBOSE)       # says on which processor each part of the model runs
    backend = litert_lm.Backend.GPU() if a.backend == "gpu" else litert_lm.Backend.CPU(thread_count=a.threads)
    if hasattr(litert_lm, "SpeculativeDecodingConfig"):
        draft = {"speculative_decoding_config": litert_lm.SpeculativeDecodingConfig(mode=getattr(litert_lm.SpeculativeDecodingMode, a.draft.upper()))}
    else:       # until 0.18
        draft = {"enable_speculative_decoding": a.draft == "on"}
    if a.prompt_tokens:
        return benchmark(a, backend, draft, question)
    engine = litert_lm.Engine(a.file, backend=backend, max_num_tokens=a.context, cache_dir=a.cache_dir or ":nocache", enable_benchmark=True, **draft)
    loaded = time.perf_counter()
    thinking = None if a.thinking is None else litert_lm.ThinkingConfig(enable_thinking=a.thinking == "true")
    with engine:
        for n in range(1, a.replies + 1):
            if n > 1 and a.rest: time.sleep(a.rest)
            say(f"<<< reply {n} >>>\n")
            with engine.create_conversation(max_output_tokens=a.tokens, thinking_config=thinking) as conversation:
                stream = getattr(conversation, "send_message_stream", None) or conversation.send_message_async      # its name until 0.20
                texts = pieces = 0
                asked = time.perf_counter()
                for piece in stream(question):
                    text = "".join([*piece.channels.values(), str(piece)])        # a model's thoughts come in a channel of their own
                    if text or texts: pieces += 1       # one without text between two others is a step of the engine too
                    if text:
                        last_text = time.perf_counter() - asked
                        if not texts: first_text = last_text
                        texts = pieces
                        say(text)
                ended = time.perf_counter() - asked
                told = conversation.get_benchmark_info()
                (count, speed), *again = turns(conversation)
            # The engine tells the first token on its own clock, which began when it began to load. Its time for loading ends where ours does,
            # while a part of a tenth of a second goes by here before it begins. A time of 0 was not taken.
            since = getattr(told, "init_to_first_token_time_in_second", None)
            first = loaded - told.init_time_in_second + since - asked if since and told.init_time_in_second else None
            info = dict(prompt_tokens=count, reply_tokens=told.last_decode_token_count, prefill_tps=speed, decode_tps=told.last_decode_tokens_per_second,
                        first_s=first, ended_s=ended - sum(n / rate for n, rate in again if rate))
            if texts:
                info["outside"] = dict(first_text_ms=1000 * first_text, last_text_ms=1000 * last_text, texts=texts, end_ms=1000 * ended)
            say("\n" + json.dumps(info) + "\n")


if __name__ == "__main__":
    main()

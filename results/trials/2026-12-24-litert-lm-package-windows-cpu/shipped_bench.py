"""One process of the Windows package litert-lm-api 0.21.0 on the CPU. It prints one line for each pass.
--long: the package's own benchmark, 1,024 tokens in, 256 out. --chat <file>: that text as one message in a new conversation, at most 128 tokens out.
--library own|off|on: the engine's own choice (nothing passed) / enable_ynnpack=False / enable_ynnpack=True. No number of threads is given; the context is 2,048."""
import argparse
import dataclasses
import json
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "package"))      # the unpacked wheel, in the folder "package" beside this script
sys.dont_write_bytecode = True
import litert_lm  # noqa: E402

MARK = "SHIPPED_PASS "


def chat(engine, text):
    with engine.create_conversation(max_output_tokens=128) as talk:
        pieces, first, start = [], None, time.perf_counter()
        for piece in talk.send_message_stream(text):
            first = first or time.perf_counter() - start
            pieces += [*piece.channels.values(), str(piece)]
        return dict(dataclasses.asdict(talk.get_benchmark_info()), first_text_in_second=first, answer="".join(pieces))


p = argparse.ArgumentParser()
p.add_argument("--model", required=True); p.add_argument("--library", choices=("own", "off", "on"), default="own"); p.add_argument("--passes", type=int, default=5)
p.add_argument("--long", action="store_true"); p.add_argument("--chat")
a = p.parse_args()
litert_lm.set_min_log_severity(litert_lm.LogSeverity.VERBOSE)      # only at this level the engine names the library that takes each part of the model
options = dict(backend=litert_lm.interfaces.CPU(), max_num_tokens=2048, cache_dir=":nocache",
               **{"own": {}, "off": {"enable_ynnpack": False}, "on": {"enable_ynnpack": True}}[a.library])
if a.long:
    engine = litert_lm.Benchmark(a.model, prefill_tokens=1024, decode_tokens=256, **options)
    run = lambda: dataclasses.asdict(engine.run())
else:
    text = open(a.chat, encoding="utf-8").read()
    engine = litert_lm.Engine(a.model, enable_benchmark=True, **options)
    run = lambda: chat(engine, text)
with engine:
    for _ in range(a.passes):
        print(MARK + json.dumps(run()), flush=True)

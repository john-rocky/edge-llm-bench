#!/usr/bin/env python3
"""One process of LiteRT-LM's own benchmark through its Python package, one JSON line per run.

`litert-lm benchmark` of the same package calls this class (litert_lm.Benchmark), but prints only the average of its
runs and the token counts it was asked for. Here each run prints the counts and speeds the engine reports. The engine
is created once: run 1 is cold, the later runs are warm. No weight cache is read or written. The engine counts from its
own start to each run's first token, so a run also says how long after the engine's opening it began (after_open_in_second).

run_linux_cpu.py puts the verified, unpacked package on PYTHONPATH and reads the lines that start with LITERTLM_RUN.
"""
import argparse
import dataclasses
import json
import time

import litert_lm

MARK = "LITERTLM_RUN "


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", required=True)
    for name in ("threads", "context", "prefill", "decode", "runs"):
        parser.add_argument(f"--{name}", type=int, required=True)
    args = parser.parse_args()
    # The lines that name the delegate each part of the model runs on are printed at this level only.
    litert_lm.set_min_log_severity(litert_lm.LogSeverity.VERBOSE)
    benchmark = litert_lm.Benchmark(args.model, backend=litert_lm.interfaces.CPU(thread_count=args.threads),
                                    prefill_tokens=args.prefill, decode_tokens=args.decode,
                                    max_num_tokens=args.context, cache_dir=":nocache",
                                    speculative_decoding_config=litert_lm.SpeculativeDecodingConfig(
                                        mode=litert_lm.SpeculativeDecodingMode.OFF))
    with benchmark:
        benchmark._get_or_create_engine()  # entering a Benchmark does not load it
        opened = time.perf_counter()
        for _ in range(args.runs):
            sent = time.perf_counter()
            info = benchmark.run()
            print(MARK + json.dumps({**dataclasses.asdict(info), "after_open_in_second": sent - opened}), flush=True)


if __name__ == "__main__":
    main()

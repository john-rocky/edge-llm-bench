#!/usr/bin/env python3
"""bench_calls.py <the arguments of the released `litert-lm` command>

The released `litert-lm` command line, unchanged, plus one printed line per benchmark call.

Why: `litert-lm benchmark` prints only the mean of its `--runs` calls. This wrapper shows each call. It replaces
`litert_lm.benchmark.Benchmark.run` by a function that calls the original and then prints what it returned:

  CALL <n> prefill_tok_s=<f> decode_tok_s=<f> ttft_s=<f> init_s=<f> init_to_first_token_s=<f>
           prefill_tokens=<i> decode_tokens=<i> wall_s=<f>          (one line)

Nothing else differs from running the CLI: the same entry point (`litert_lm_cli.main.main`), the same arguments,
the same engine construction, one engine per launch and one new session per call. The speeds are measured inside
the runtime and returned by it; the added work is one print after a call has returned. A failure of the print
never fails a call (it prints `CALL <n> print_failed ...` and returns the result), so the CLI's own result lines
are always there.

With `--runs 3` and no `--skip-warmup` a launch makes four calls: CALL 1 is the CLI's warm-up call (the engine is
created inside it, so it carries the init time), CALL 2 to 4 are the ones the CLI averages.

  bench_calls.py --selfcheck   imports only: prints `CALLS_OK litert-lm <version>` (no model is loaded)
  bench_calls.py --selftest    the wrapper around a fake call: prints two CALL lines and `SELFTEST_OK`
"""
import sys
import time

FIELDS = (("prefill_tok_s", "last_prefill_tokens_per_second", "%.3f"),
          ("decode_tok_s", "last_decode_tokens_per_second", "%.3f"),
          ("ttft_s", "time_to_first_token_in_second", "%.4f"),
          ("init_s", "init_time_in_second", "%.4f"),
          ("init_to_first_token_s", "init_to_first_token_time_in_second", "%.4f"),
          ("prefill_tokens", "last_prefill_token_count", "%d"),
          ("decode_tokens", "last_decode_token_count", "%d"))
_calls = 0


def wrap(orig):
    def run(self, *args, **kwargs):
        global _calls
        t0 = time.monotonic()
        info = orig(self, *args, **kwargs)
        wall = time.monotonic() - t0
        _calls += 1
        try:
            parts = ["%s=%s" % (name, fmt % getattr(info, attr)) for name, attr, fmt in FIELDS]
            print("CALL %d %s wall_s=%.3f" % (_calls, " ".join(parts), wall), flush=True)
        except Exception as e:  # noqa: BLE001  (the print must never fail a measured call)
            print("CALL %d print_failed %r" % (_calls, e), flush=True)
        return info
    return run


def main_wrapped():
    from importlib.metadata import version
    import litert_lm.benchmark as lb
    from litert_lm_cli.main import main
    if not callable(getattr(lb.Benchmark, "run", None)):
        print("CALLS_FAIL litert_lm.benchmark.Benchmark has no run()", flush=True)
        return 4
    if sys.argv[1:2] == ["--selfcheck"]:
        print("CALLS_OK litert-lm %s" % version("litert-lm"), flush=True)
        return 0
    lb.Benchmark.run = wrap(lb.Benchmark.run)
    sys.argv[0] = "litert-lm"
    return main()


def selftest():
    class Info:
        last_prefill_tokens_per_second = 1234.5678
        last_decode_tokens_per_second = 98.7654
        time_to_first_token_in_second = 0.1234
        init_time_in_second = 1.5
        init_to_first_token_time_in_second = 0.0
        last_prefill_token_count = 1024
        last_decode_token_count = 256

    class Broken:
        pass

    seen = []
    run = wrap(lambda self: seen.append(self) or Info())
    assert isinstance(run("x"), Info) and seen == ["x"]
    bad = wrap(lambda self: Broken())
    assert isinstance(bad("y"), Broken)          # prints print_failed, still returns the result
    print("SELFTEST_OK calls=%d" % _calls, flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(selftest() if sys.argv[1:2] == ["--selftest"] else main_wrapped())

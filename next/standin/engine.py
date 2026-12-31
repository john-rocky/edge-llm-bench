"""example-engine counts whitespace-separated words as tokens.

For a model of M MiB at B bits, reply tokens/second are
    800 * 2/(1+M) * 4/B * processor * cache * draft * (1+FASTER/100) * noise
processor = 2 for GPU, else 1 + 0.25*(threads-1) with one thread by default.
8bit cache multiplies by 1.2 and a draft by 1.5, otherwise each is 1.
noise = random.Random(seed).uniform(0.99, 1.01), default seed 0.
Prompt speed is four times reply speed. First token takes a load of
80 ms (including interpreter startup), prompt time and one reply step.
"""
import time

# Account for interpreter startup before the first import.
START = time.perf_counter() - time.process_time()

import argparse
import json
import os
from pathlib import Path
import random
import sys

VERSION = "0.1"
FASTER = 0
MIB = 1024 * 1024
WORDS = ("Local AI runs on your phone and answers questions without sending your "
         "words to the cloud. You can use it offline too.").split()


class Options(argparse.ArgumentParser):
    def error(self, message):
        sys.exit(f"engine.py:1: {message}. Try python engine.py --help")


def positive(value):
    if int(value) < 1:
        raise argparse.ArgumentTypeError("expected a positive integer, try 1")
    return int(value)


def read_model(path):
    try:
        with path.open("rb") as f:
            header = f.readline(4096).decode("utf-8")
            magic, bits, size, name = header.rstrip().split(" ", 3)
            if (magic == "example-engine" and header.endswith("\n") and int(bits) > 0
                    and path.stat().st_size == int(size) * MIB):
                while chunk := f.read(MIB):
                    if chunk != bytes(len(chunk)):
                        raise ValueError
                return int(bits), int(size), name
    except (ValueError, OSError):
        pass
    sys.exit(f'{path}:1: invalid model. Try python engine.py --make-model "{path}" '
             '--bits 4 --megabytes 1 --name "Example 2B"')


def trouble():
    mode, _, target = os.getenv("STANDIN_TROUBLE", "").partition("@")
    if target:
        if not os.getenv("STANDIN_COUNT"):
            sys.exit("engine.py:1: missing counter. Set STANDIN_COUNT=count.txt")
        path = Path(os.environ["STANDIN_COUNT"])
        count = 1 + int(path.read_text(encoding="utf-8").strip() or 0) if path.exists() else 1
        path.write_text(str(count), encoding="utf-8")
        if str(count) != target:
            return ""
    return mode


def wait_until(deadline):
    left = deadline - time.perf_counter()
    if left > 0:
        time.sleep(left)


def run(a):
    bits, size, name = read_model(a.m)
    if a.draft:
        read_model(a.draft)
    prompt = len(a.f.read_text(encoding="utf-8").split())
    mode = trouble()
    load = 0.08
    cache = a.m.with_name(a.m.name + ".cache")
    cold = mode == "slow-start" and not cache.exists()
    if cold:
        load *= 10
    rate = 800 * 2 / (1 + size) * 4 / bits * (2 if a.gpu else 1 + .25 * (a.threads - 1))
    rate *= (1.2 if a.cache else 1) * (1.5 if a.draft else 1)
    rate *= (1 + FASTER / 100) * random.Random(a.seed).uniform(.99, 1.01)
    count = a.n // 2 if mode == "short" else a.n
    log = a.style == "text" and mode != "no-numbers"
    if log:
        print(f"example-engine {VERSION}\nI Loading {name} ({bits} bit) on "
              f"{'GPU' if a.gpu else 'CPU'}", file=sys.stderr, flush=True)
    wait_until(START + load)
    if cold:
        cache.touch()
    if log:
        print(f"I Load time: {load * 1000:.2f} ms", file=sys.stderr, flush=True)
    wait_until(time.perf_counter() + (prompt / 4 + 1) / rate)
    first = time.perf_counter()
    ttft = (first - START) * 1000
    out = sys.stdout.buffer
    if a.style == "json":
        out.write(b'{"reply":"')
    for i in range(count):
        wait_until(first + i / rate)
        word = WORDS[0 if mode == "garbage" else i % len(WORDS)].encode("utf-8")
        if mode == "not-utf8" and i == 0:
            word = b"L\xffcal"
        out.write(word)
        if i + 1 < count:
            out.write(b" ")
        out.flush()
        if mode == "crash" and i + 1 == max(1, count // 2):
            sys.exit(139)
        if mode == "hang":
            while True:
                time.sleep(3600)

    p, r, t = ("input", "output", "initial") if mode == "other-words" else ("prompt", "reply", "first")
    if a.style == "json":
        stats = {} if mode == "no-numbers" else {
            "load_ms": load * 1000, t + "_ms": round(ttft, 3),
            p + "_tokens": prompt, p + "_tps": round(rate * 4, 3),
            r + "_tokens": count, r + "_tps": round(rate, 3)}
        out.write(b'", ' + json.dumps(stats).encode("utf-8")[1:] if stats else b'"}')
    out.write(b"\n")
    out.flush()
    if log:
        print(f"example-engine timings:\n  Time to {t} token: {ttft:.3f} ms\n"
              f"  {p} eval time = {250 * prompt / rate:.3f} ms / {prompt} tokens "
              f"({4 * rate:.3f} tokens per second)\n"
              f"  {r} eval time = {1000 * count / rate:.3f} ms / {count} tokens "
              f"({rate:.3f} tokens per second)", file=sys.stderr)


def main():
    parser = Options(allow_abbrev=False)
    parser.add_argument("--version", action="version", version="example-engine " + VERSION)
    parser.add_argument("--make-model", type=Path)
    parser.add_argument("--bits", type=positive, default=4)
    parser.add_argument("--megabytes", type=positive, default=1)
    parser.add_argument("--name", default="Example 2B")
    parser.add_argument("-m", type=Path)
    parser.add_argument("-f", type=Path)
    parser.add_argument("-n", type=positive)
    parser.add_argument("--gpu", action="store_true")
    parser.add_argument("--threads", type=positive, default=1)
    parser.add_argument("--cache", choices=["8bit"])
    parser.add_argument("--draft", type=Path)
    parser.add_argument("--style", choices=["text", "json", "quiet"], default="text")
    parser.add_argument("--seed", type=int, default=0)
    a = parser.parse_args()
    if a.make_model:
        header = f"example-engine {a.bits} {a.megabytes} {a.name}\n".encode("utf-8")
        if not a.name.strip() or len(header) > 4096 or len(header.splitlines()) != 1:
            sys.exit('engine.py:1: invalid model name. Try --name "Example 2B"')
        with a.make_model.open("wb") as f:
            f.write(header)
            f.truncate(a.megabytes * MIB)
    elif a.m and a.f and a.n:
        run(a)
    else:
        sys.exit("engine.py:1: missing input. Try python engine.py -m model -f prompt -n 16")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError) as error:
        sys.exit(f"engine.py:1: {error}. Try python engine.py --help")

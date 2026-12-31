#!/usr/bin/env python3
"""Compare LiteRT-LM measurements from the runtime entry and the Android log parser. Run python3 next/tools/beside_today.py [LOG ...]

Without a name every stored phone log of LiteRT-LM is read twice: as next/run.py reads it, with next/lists/runtimes/litert-lm.json, and by
android/bench/parsers.py with the rule of scripts/prompt_clock.py. The engine stops its own prompt clock one step before the first token of
the reply, so this shows whether that step is still counted. Ends with 1 where a number lies more than 1 % off, is timed in one of the two alone,
or where one of the two misses a reply. An old log written with fewer messages than next/run.py asks for does not say where a reply begins:
these are counted and not compared."""
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = map(str, (ROOT / "next", ROOT / "android/bench", ROOT / "android", ROOT / "scripts"))
import engines
import parsers

TURN = "%s Turn 1: Processed (\\d+) tokens in (\\S+) duration"
NEAR = .01


def today(text):
    """Yield measure-to-(value, timed) maps, or None for missing first-step or turn data. A None flag accepts either method."""
    text = parsers.cut_aggregated(text)
    for step, block in zip(parsers.litert_first_steps(text), text.split("BenchmarkInfo:")[1:]):
        turns = [re.search(TURN % name, block) for name in ("Prefill", "Decode")]
        if not step.get("firstStepMS") or "firstStepInReplyMS" not in step or None in turns:
            yield None
            continue
        (prompt, read), (reply, write) = ((int(turn[1]), parsers._absl_ms(turn[2])) for turn in turns)
        middling, inside = write / reply, step["firstStepInReplyMS"]
        first = inside if inside >= middling / 2 else middling
        # Half a middling step is where a time ends and an estimate begins. Next to it the digits of the printed speeds decide.
        timed = None if abs(inside / middling - .5) < .05 else first == inside
        found = {"prefill_tps": (1000 * prompt / (read + first), timed),
                 "ttft_ms": (read + step["firstStepMS"] + step.get("conversationMS", 0), True)}
        if reply > 1:
            found["decode_tps"] = (1000 * (reply - 1) / (write - first), timed)
        yield found


def now(entry, log):
    """The same from the entry. A stored log holds the output and the messages in one text, some without the reply's."""
    anew = re.compile(entry["replies"]["each"].encode(), re.MULTILINE)
    at = [log.rfind(b"\n", 0, m.start()) + 1 for m in anew.finditer(log)]       # with the time that begins the line
    for start, end in zip(at, at[1:] + [len(log)]):
        measures = engines.reads(entry, b"", log[start:end], log=log)[0]
        yield {key: (value["v"], False) if isinstance(value, dict) else (value, True) for key, value in measures.items()}


def compare(entry, paths):
    """(replies compared, replies without that clock, logs that say too little, sentences about what differs)"""
    count = without = short = 0
    apart = []
    for path in paths:
        log = path.read_bytes()
        begun, olds, news = log.count(b"] Running single-turn conversation"), list(today(log.decode("utf-8", "replace"))), list(now(entry, log))
        if olds and b"] Creating conversation" not in log:
            short += 1
            continue
        olds += [None] * (sum(map(bool, news)) - len(olds))       # what began and was cut off has no numbers in either
        if len(news) < max(begun, len(olds)):
            apart.append(f"{path.name}: {begun} replies started. The Android list has {len(olds)} entries including gaps. The runtime entry found {len(news)}.")
        for n, (old, new) in enumerate(zip(olds, news), 1):
            if old is None:
                without += 1
                apart += [f"{path.name}: reply {n}: The runtime entry reports a timing for {key} but the Android parser does not."
                          for key in ("prefill_tps", "ttft_ms", "decode_tps") if new.get(key, (0, False))[1]]
                continue
            count += 1
            for key, (value, timed) in old.items():
                got, same = new.get(key, (0, None))
                if timed is not None and same != timed or abs(got / value - 1) > NEAR:
                    apart.append(f"{path.name}: reply {n}: {key} is {format(got, '.6g') if key in new else 'missing'}{', not timed' if same is False else ''}. The Android parser reports {value:.6g}{', not timed' if timed is False else ''}")
    return count, without, short, apart


def main(argv=None):
    paths = [Path(name) for name in (sys.argv[1:] if argv is None else argv)]
    if not paths:
        names = subprocess.run(["git", "-C", str(ROOT), "ls-files", "-z", "results/raw"], stdout=subprocess.PIPE, check=True).stdout.decode()
        paths = [ROOT / name for name in names.split("\0") if name.endswith(".log") and "litert-lm" in name]
    entry = engines.on(engines.load(ROOT / "next/lists/runtimes/litert-lm.json").entries["litert-lm"], "android-arm64")
    count, without, short, apart = compare(entry, paths)
    print("\n".join(apart[:20]))
    print(f"{count} replies in {len(paths)} logs read twice, {len(apart)} differ; "
          f"{without} replies without a clock of their first step, {short} logs that do not say where a reply begins")
    return 1 if apart or not count else 0


if __name__ == "__main__":
    sys.exit(main())

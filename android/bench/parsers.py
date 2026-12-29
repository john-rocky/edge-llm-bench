"""Parsers for the Android engine CLIs' console output.

Formats verified against the v0.16.0 sources (runtime/framework/io_types.cc
BenchmarkInfo operator<<) and llama.cpp b8999. Absent metrics stay absent —
never derived, never defaulted (a fabricated field is worse than a hole).

LiteRT-LM's BenchmarkInfo per path and release (RE_BENCHMARK_INFO, cut_aggregated;
fixtures in testdata/litert-lm):
  short-chat, litert_lm_main, v0.16.0 and v0.18.0: one "BenchmarkInfo:" at column zero
    (std::cout), the reply streamed before it, no aggregate.
  short-chat, advanced_main, v0.21.0: one glog-prefixed marker after the printed
    thought and reply and a multiline "Captured model output:" echo.
  1K, advanced_main --num_iterations=2, v0.16.0: "BenchmarkInfo:" at column zero per
    iteration (NoPrefix), each after the reply that iteration printed.
  1K, v0.18.0: the marker on a glog line ("I0000 … litert_lm_lib.cc:429] BenchmarkInfo:",
    the rest NoPrefix) per iteration; before it the reply, then the same reply again on a
    glog line ("litert_lm_lib.cc:179] Captured model output: …"); after the last iteration
    "litert_lm_lib.cc:584] Aggregated BenchmarkInfo (median of 2 iterations):" with the same
    labels — not an iteration and never a metric source.
  protocol, advanced_main --benchmark_prefill_tokens=1024 --benchmark_decode_tokens=256,
    v0.16.0: one column-zero marker, no reply; v0.18.0 (from litert_lm_lib.cc, not yet
    measured): one glog-prefixed marker, no reply, no echo, no aggregate (it is printed
    only for more than one iteration).
"""
import hashlib
import json
import math
import os
import re
import shlex
import statistics

# litert_lm_main --benchmark / task mode (io_types.cc)
RE_TTFT = re.compile(r"Time to first token: ([\d.]+) s")
RE_PREFILL = re.compile(r"Prefill Speed: ([\d.]+) tokens/sec")
RE_DECODE = re.compile(r"Decode Speed: ([\d.]+) tokens/sec")
# real v0.16.0 device output: "Prefill Turn 1: Processed 20 tokens in 764.48ms duration."
RE_PREFILL_TOKENS = re.compile(r"Prefill Turn \d+: Processed (\d+) tokens")
# the prompt's own turn and the speed line right after it (before any later turn)
RE_PREFILL_TURN1 = re.compile(r"Prefill Turn 1: Processed (\d+) tokens[^\n]*\n(?:(?!\s*Prefill Turn)[^\n]*\n)*?"
                              r"\s*Prefill Speed: ([\d.]+) tokens/sec")
RE_DECODE_TURN1 = re.compile(r"Decode Turn 1: Processed \d+ tokens[^\n]*\n(?:(?!\s*Decode Turn)[^\n]*\n)*?"
                             r"\s*Decode Speed: ([\d.]+) tokens/sec")
RE_DECODE_TOKENS = re.compile(r"Decode Turn \d+: Processed (\d+) tokens")
RE_PEAK_MEM = re.compile(r"[Pp]eak memory.*?([\d.]+) *(MB|GB|bytes)")
# BenchmarkInfo's first line, at column zero (v0.16.0) or after a glog prefix (v0.18.0
# advanced_main: "I0000 00:00:1791995755.386647   10550 litert_lm_lib.cc:429] BenchmarkInfo:")
GLOG_PREFIX = r"(?:[IWEF]\d{4} [^\n]*\] )?"
RE_BENCHMARK_INFO = re.compile(r"(?m)^" + GLOG_PREFIX + r"BenchmarkInfo:\s*$")
# v0.18.0 advanced_main's median over its iterations, after the last one, with the
# per-iteration labels (litert_lm_lib.cc LogAggregatedMetrics)
RE_AGGREGATED_BENCHMARK_INFO = re.compile(r"(?m)^" + GLOG_PREFIX + r"Aggregated BenchmarkInfo\b")
# v0.18.0 advanced_main's second copy of the printed reply (litert_lm_lib.cc
# CheckExpectedOutput: "I0000 … litert_lm_lib.cc:179] Captured model output: <reply>")
RE_CAPTURED_OUTPUT = re.compile(r"(?m)^[IWEF]\d{4} [^\n]*\] Captured model output: ")

# v0.21.0: one clock from the start of the engine's opening to the end of the first decode step
# (io_types.cc:456-463, printed to 0.01 s), and what places it in the run: the engine's opening,
# the prompt's turn, and two log lines with a time of their own
RE_INIT_TO_FIRST = re.compile(r"Init to first token: ([\d.]+) s")
RE_INIT_TOTAL = re.compile(r"Init Total: ([\d.]+) ms")
RE_PREFILL_TIME = re.compile(r"Prefill Turn 1: Processed \d+ tokens in (\S+) duration")
RE_DECODE_TIME = re.compile(r"Decode Turn 1: Processed \d+ tokens in (\S+) duration")
RE_LATER_PREFILL_TIME = re.compile(r"Prefill Turn (?:[2-9]|\d\d+): Processed \d+ tokens in (\S+) duration")
RE_DURATION_PART = re.compile(r"([\d.]+)(ms|us|ns|h|m|s)")
RE_GLOG_TIME = re.compile(r"[IWEF]\d{4} \d\d:\d\d:(\d{6,}\.\d+)")
LINE_OPENING = "] Creating engine"
LINE_RUNNING = "] Running single-turn conversation"
LINE_CREATING = "] Creating conversation"

# llama-cli perf lines. The bracket summary "[ Prompt: 217.7 t/s | Generation: 20.6 t/s ]" of the
# -st mode has the two rates and no token counts. The counts stand in the log, which a launch with
# -lv 4 prints: "prompt eval time = … / 19 tokens", "eval time = … / 128 tokens". A log without
# them leaves the counts out.
RE_LLAMA_BRACKET = re.compile(
    r"\[ Prompt: ([\d.]+) t/s \| Generation: ([\d.]+) t/s \]")
RE_LLAMA_PROMPT = re.compile(
    r"prompt eval time =\s*[\d.]+ ms /\s*(\d{1,10}) tokens.*?([\d.]+) tokens per second")
RE_LLAMA_EVAL = re.compile(
    r"(?<!prompt )eval time =\s*[\d.]+ ms /\s*(\d{1,10}) (?:tokens|runs).*?([\d.]+) tokens per second")


def _last_float(rx, text):
    hits = rx.findall(text)
    return float(hits[-1]) if hits else None


def cut_aggregated(text):
    """The console before an Aggregated BenchmarkInfo block (v0.18.0): its median carries
    the per-iteration labels, so a last-hit regex past it reads the median as a run."""
    agg = RE_AGGREGATED_BENCHMARK_INFO.search(text)
    return text[:agg.start()] if agg else text


def _absl_ms(text):
    """An absl::Duration as the engine prints it ("764.48ms", "1.92s", "1m2.5s") -> milliseconds."""
    unit = {"h": 3.6e6, "m": 6e4, "s": 1e3, "ms": 1.0, "us": 1e-3, "ns": 1e-6}
    return sum(float(n) * unit[u] for n, u in RE_DURATION_PART.findall(text))


def _logged_at(text, at):
    """The time in seconds of the glog line that holds position `at`; None without such a line."""
    if at < 0:
        return None
    times = RE_GLOG_TIME.findall(text, text.rfind("\n", 0, at) + 1, at)
    return float(times[-1]) if times else None


def litert_first_steps(text):
    """How long the first output token took after the prompt, per BenchmarkInfo of a LiteRT-LM console: a list of
    {} | {"firstStepMS"} | {"firstStepMS", "firstStepInReplyMS"}, in the order of parse_litert_iterations. "conversationMS" beside them:
    how long the conversation took to open before the question went in, by the times of the two log lines.

    "Time to first token" is no measurement: the engine adds one MEAN decode step to the prompt's time
    (runtime/engine/io_types.cc:370-380 at v0.21.0; the same in v0.19.0 and v0.20.2). In a new process on a phone's GPU
    the first step holds the sampler's one-time set-up and takes many times the mean one; in a later iteration of the
    same process it does not.

    Measured, from v0.21.0 on: "Init to first token" counts from the engine's opening to the end of the
    first decode step, on one clock. Less the time from the opening to the start of the conversation (the two log lines'
    own times) and the prompt's turn. The value also holds what the engine does between the two (splitting the text into
    tokens, copying a recurrent state). Printed to 0.01 s, so one run is right to 5 ms. Without the two lines' times:
    less "Init Total" and the prompt's turn, on the first iteration only, which then also holds the opening of the
    conversation. An older console has no such clock and gives {}.

    So the value is right for the time from the start of the conversation to the first token. Added to the prompt's own
    clock it is an upper bound: a part of it lies outside the decode's clock too, before the prompt or after it, and the log
    does not say which. On the Galaxy S26 GPU this includes 0.1 s for Qwen3.5-0.8B in text tasks."""
    text = cut_aggregated(text)
    marks = list(RE_BENCHMARK_INFO.finditer(text))
    opened = _logged_at(text, text.find(LINE_OPENING))
    out, start = [], 0
    for i, mark in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(text)
        block = text[mark.end():end]
        running = _logged_at(text, text.rfind(LINE_RUNNING, start, mark.start()))
        prompt, clock, total = RE_PREFILL_TIME.search(block), RE_INIT_TO_FIRST.search(block), RE_INIT_TOTAL.search(block)
        step = 0
        if prompt and clock and None not in (opened, running):
            step = (opened + float(clock.group(1)) - running) * 1e3 - _absl_ms(prompt.group(1))
        elif prompt and clock and total and i == 0:
            step = float(clock.group(1)) * 1e3 - float(total.group(1)) - _absl_ms(prompt.group(1))
        out.append({"firstStepMS": round(step, 3)} if step > 0 else {})
        created = _logged_at(text, text.rfind(LINE_CREATING, start, mark.start()))
        if None not in (created, running) and running >= created:
            out[-1]["conversationMS"] = round((running - created) * 1e3, 3)
        # the part of it that the reply's clock is sure to hold: that clock started no later than its length before this line,
        # less the prompt turns that follow the reply (after one with a thinking part the engine reads it again without that part)
        reply, printed = RE_DECODE_TIME.search(block), _logged_at(text, mark.end())
        if step > 0 and reply and clock and None not in (opened, printed):
            inside = ((opened + float(clock.group(1)) - printed) * 1e3 + _absl_ms(reply.group(1))
                      + sum(map(_absl_ms, RE_LATER_PREFILL_TIME.findall(block))))
            out[-1]["firstStepInReplyMS"] = round(min(max(inside, 0), step), 3)
        start = mark.end()
    return out


# What every LiteRT-LM CPU launch prints that builds XNNPACK's weight cache; one that finds the cache prints
# "XNNPack weight cache loaded from" instead, never both (the stored phone logs, v0.15.0 to v0.21.0).
WEIGHT_CACHE_BUILD = "XNNPack weight cache build for"


def builds_weight_cache(runtime, console):
    """True when a LiteRT-LM CPU launch's own log says that it built the model's weight cache: a cache-build
    run, not a cold run of the cell (cold-warm-split). runtime is the recorded one ("litert-lm-cpu",
    "litert-lm-cpu-ynnpack"); every other runtime's log says nothing about it. The numbers differ either way:
    Qwen3 0.6B short-chat on the Galaxy S26 (2026-12-22) read 105 tok/s of prompt and 190 ms to the first token
    on the launch that built the cache, 47 to 50 tok/s and 380 to 410 ms on the two that loaded it."""
    return runtime.startswith("litert-lm-cpu") and WEIGHT_CACHE_BUILD in console




RE_VMRSS = re.compile(r"(?m)^VmRSS:\s+(\d+) kB")
ENGINE_OUTPUT_LINE = "===ENGINE_OUTPUT==="
# run_cell.sampler_shell: the first read comes 1 s after the launch and the search for the engine's process, each next one after
# 0.5 s and the reading itself (from launches of 20 reads or more, by the times in LiteRT-LM's own log, 2026-12-23)
RSS_FIRST_READ_S = 1.1
RSS_READ_EVERY_S = {"SM-S942Q": 0.511}
RSS_READ_EVERY_OTHER_S = 0.53
RE_ET_LOG_TIME = re.compile(r"(?m)^[IWE] (\d\d):(\d\d):(\d\d\.\d+) executorch:[^\n]*(RSS after loading model|Model loaded successfully|"
                            r"RSS after finishing text generation)")
RE_GEMMA4_GENERATION = re.compile(r"(?m)^\s*Generation:\s+([\d.]+) s ")


RE_OPENCL_CONTEXT = re.compile("OpenCL-based API|Initializing OpenCL")


def _work_window(text):
    """(the end of the model's load, the end of the reply) of one launch in seconds after its start, from the engine's own
    clocks, None where its output does not say: LiteRT-LM's "Init Total" and the times of its log lines; ONNX Runtime GenAI's
    load, generator, first token and decode; ExecuTorch's log times (its Gemma 4 runner prints how long the generation took).
    llama.cpp prints no time of its load."""
    init = RE_INIT_TOTAL.search(text)
    if init:
        start, marks = RE_GLOG_TIME.search(text), list(RE_BENCHMARK_INFO.finditer(cut_aggregated(text)))
        end = RE_GLOG_TIME.match(marks[-1].group()) if marks else None
        return float(init.group(1)) / 1e3, float(end.group(1)) - float(start.group(1)) if end else None
    ort = RE_ORTGENAI.search(text)
    if ort:
        said = {k: _number(v) for k, _, v in (part.partition("=") for part in ort.group(1).split())}
        clocks = [said.get(k) for k in ("load_ms", "generator_ms", "ttft_ms", "decode_ms_total")]
        if all(isinstance(x, (int, float)) for x in clocks):
            return sum(clocks[:2]) / 1e3, sum(clocks) / 1e3
    at = {m.group(4): int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3)) for m in RE_ET_LOG_TIME.finditer(text)}
    loaded = at.get("RSS after loading model", at.get("Model loaded successfully"))
    if loaded is not None:
        made = RE_GEMMA4_GENERATION.search(text)
        return loaded, at.get("RSS after finishing text generation", loaded + float(made.group(1)) if made else None)
    return None, None


def gpu_programs(console):
    """Did a launch of LiteRT-LM on a phone's GPU find its compiled GPU programs? "cache" = all of them came from the engine's file,
    "compiled" = none did, "partly", "" = the console does not say it (no OpenCL). What compiles stays in the memory of the launch, so the
    same version can hold two amounts (methodology/memory.md)."""
    made = len(RE_OPENCL_CONTEXT.findall(console))
    found = console.count("InferenceContext from serialized data")
    return "" if not made else "compiled" if not found else "cache" if found >= made else "partly"


def rss_after_load_mb(console, device, reply_s=None):
    """The middle VmRSS read (MiB) of an Android launch among those taken after the model's load and before the end of its
    last reply; None where the console holds no read, or nothing says where the load ends.

    run_cell.run_once keeps the middle of ALL its reads, from 1 s after the launch to the exit. In a short run most of them
    fall into the load, and on a phone's GPU some launches stay for a minute after the last token. The reads carry no time of
    their own, so read i counts as taken RSS_FIRST_READ_S + i x RSS_READ_EVERY_S after the launch, and one within a quarter of a
    step of an end of the window is left out. The window: _work_window. An engine that does not print the end of its load
    (llama.cpp): the last `reply_s` seconds of the launch, `reply_s` = its own time for the reply, and for the
    prompt where the record counts its tokens (for llama-bench: its timed samples), so no part of the load is inside; in LiteRT-LM's runs, which print it, the two ways agree
    within 5 % in all but a few (2026-12-23). A window that holds no read gives the read nearest to its middle. A console of
    two launches (llama-bench on a phone's GPU or NPU): the reads of both windows together. Of two middle reads the higher one: a
    read that the load or the exit still touches is only ever too low."""
    every = RSS_READ_EVERY_S.get(device, RSS_READ_EVERY_OTHER_S)
    parts, kept = console.split(ENGINE_OUTPUT_LINE), []
    if len(parts) == 1:
        parts *= 2      # the consoles of 2026-08-17: the reads stand between the engine's own lines
    for before, after in zip(parts, parts[1:]):
        reads = [int(kb) for kb in RE_VMRSS.findall(before)]
        if not reads:
            continue
        at = [RSS_FIRST_READ_S + i * every for i in range(len(reads))]
        loaded, done = _work_window(after)
        if loaded is None:
            samples = [json.loads(x) for x in re.findall(r'"samples_ns": (\[[^\]]*\])', after)]
            worked = sum(map(sum, samples)) / 1e9 if samples else reply_s
            if not worked:
                return None
            loaded = at[-1] + every / 2 - worked
        if done is None:
            done = at[-1] + every / 2
        inside = [kb for kb, t in zip(reads, at) if loaded + every / 4 <= t <= done - every / 4]
        middle = (loaded + done) / 2
        kept += inside or [min(zip(reads, at), key=lambda x: abs(x[1] - middle))[0]]
    return statistics.median_high(kept) / 1024 if kept else None


def _recorded_steps(text):
    """litert_first_steps as a record holds them: firstStepMS alone. The summary reads the part in the reply's clock from the log."""
    return [{k: v for k, v in step.items() if k == "firstStepMS"} for step in litert_first_steps(text)]


def parse_litert(text):
    """LiteRT-LM console -> metrics dict (BenchmarkResult field names), from the
    per-call BenchmarkInfo only (never the Aggregated block).

    firstTokenLatencyMS is the engine's printed "Time to first token", which it computes (the prompt's
    time plus one mean decode step); the measured first step is litert_first_steps'.

    The prompt is Prefill Turn 1. A build that prints more prefill turns in one BenchmarkInfo
    (LiteRT-LM main@b7c40ea81 on the 1K task: "Prefill Turn 1: Processed 1355 tokens … 1919.14
    tokens/sec" then "Prefill Turn 2: Processed 2 tokens … 23.10 tokens/sec", the second after the
    reply, outside the TTFT; main@16ab5491's litert_lm_main the same on short-chat) reads Turn 1's
    count and speed; before 2026-10-20 the parser summed the counts and kept the last speed, which
    on those builds was the short turn's. A one-turn console reads the same either way."""
    text = cut_aggregated(text)
    first_steps = _recorded_steps(text)
    blocks = RE_BENCHMARK_INFO.split(text)
    if len(blocks) > 1:
        text = blocks[-1]
    m = {}
    ttft = _last_float(RE_TTFT, text)
    if ttft is not None:
        m["firstTokenLatencyMS"] = ttft * 1000
    turn1 = RE_PREFILL_TURN1.search(text)
    prefill = (float(turn1.group(2)) if turn1 and turn1.group(2) is not None
               else _last_float(RE_PREFILL, text))
    if prefill is not None:
        m["promptTokensPerSecond"] = prefill
    decode_turn1 = RE_DECODE_TURN1.search(text)
    decode = float(decode_turn1.group(1)) if decode_turn1 else _last_float(RE_DECODE, text)
    if decode is not None:
        m["decodeTokensPerSecond"] = decode
    pt = RE_PREFILL_TOKENS.findall(text)
    if turn1:
        m["promptTokenCount"] = int(turn1.group(1))
    elif pt:
        m["promptTokenCount"] = sum(int(x) for x in pt)
    dt = RE_DECODE_TOKENS.findall(text)
    if dt:
        m["generatedTokenCount"] = sum(int(x) for x in dt)
    peak = RE_PEAK_MEM.search(text)
    if peak:
        val, unit = float(peak.group(1)), peak.group(2)
        mb = val * 1024 if unit == "GB" else val / (1024 * 1024) if unit == "bytes" else val
        m["memoryPeakEngineReportedMB"] = mb
    return {**m, **(first_steps[-1] if first_steps else {})}


RE_PREFILL_TURN_ANY = re.compile(r"Prefill Turn (\d+): Processed (\d+) tokens")
RE_DECODE_TURN_ANY = re.compile(r"Decode Turn (\d+): Processed (\d+) tokens")


def litert_native_counts(text, want_prefill, want_decode):
    """A LiteRT-LM native-benchmark-<P>x<D> launch's own counts, from its last BenchmarkInfo (never
    the Aggregated block): the prefill turns and their tokens, the decode turns and theirs. The
    cell asks for one prefill turn of P tokens and one decode turn of D tokens; flags:
    native-count-line-missing (no BenchmarkInfo), prefill-turns-not-one, prompt-token-count-mismatch
    (the prefill tokens summed != P), decode-token-count-mismatch (not one decode turn of D tokens).
    A turn is the engine's: on the NPU it is one Prefill call, which the executor splits over the
    bundle's prefill signatures (one call of prefill_1024 for 1,024 ids when that is the only one)."""
    text = cut_aggregated(text)
    blocks = RE_BENCHMARK_INFO.split(text)
    block = blocks[-1] if len(blocks) > 1 else ""
    pre = [int(n) for _, n in RE_PREFILL_TURN_ANY.findall(block)]
    dec = [int(n) for _, n in RE_DECODE_TURN_ANY.findall(block)]
    flags = []
    if not block:
        flags.append("native-count-line-missing")
    if len(pre) != 1:
        flags.append("prefill-turns-not-one")
    if sum(pre) != want_prefill:
        flags.append("prompt-token-count-mismatch")
    if dec != [want_decode]:
        flags.append("decode-token-count-mismatch")
    return {"prefillTurns": len(pre), "prefillTokens": pre, "decodeTurns": len(dec), "decodeTokens": dec,
            "flags": flags}


def parse_litert_iterations(text):
    """One BenchmarkInfo per fresh Conversation in advanced_main's loop.

    The marker is at column zero (v0.16.0 NoPrefix) or on a glog line (v0.18.0);
    v0.18.0's Aggregated block after the last iteration is not one (cut_aggregated).
    Never feed the whole multi-iteration log to parse_litert: it sums counts.
    A missing marker is missing evidence, not a fabricated generation.
    """
    return [{**parse_litert(block), **first} for block, first in
            zip(RE_BENCHMARK_INFO.split(cut_aggregated(text))[1:], _recorded_steps(text))]


# What the engines print of a helper model that guesses the next tokens, after each reply and only where it guessed: LiteRT-LM a block of its
# BenchmarkInfo (v0.21.0 runtime/engine/io_types.cc), llama.cpp a line at verbosity 4 (b13368 tools/server/server-context.cpp), whose
# "mean len" is the tokens a round added to the reply, as LiteRT-LM's "Tokens per round" is
RE_MTP = re.compile(
    r"(?m)^[ \t]*Speculative Decoding \(MTP\):[ \t]*$"
    r"(?:\n[ \t]+Rounds:.*)?\n[ \t]+Acceptance rate:[^(\n]*\((\d{1,10}) of (\d{1,10}) drafted tokens\).*"
    r"\n[ \t]+Tokens per round:[ \t]*(\d+(?:\.\d+)?)(?=\s|$)")
RE_ACCEPTANCE = re.compile(
    r"slot print_timing:[^\n]*?\| task \d+ \|\s*draft acceptance = [\d.]+ "
    r"\(\s*(\d{1,10}) accepted /\s*(\d{1,10}) generated\), mean len =\s*(\d+(?:\.\d+)?)(?=\s|$)")


def drafted(text):
    """Read engine evidence only. A second reply follows the first BenchmarkInfo."""
    server = re.search(r"(?m)^===TWO_PASS server log===\r?$", text)
    pattern = RE_ACCEPTANCE
    blocks = [text]
    if server:
        before, log = text[:server.start()], text[server.end():]
        count = len(re.findall(r"^===TWO_PASS pass \d+ start ", before, re.M))
        tasks = {}
        for match in re.finditer(r"slot print_timing:.*?\| task (\d+) \| .*", log):
            tasks.setdefault(match[1], []).append(match[0])
        blocks = ["\n".join(lines) for lines in tasks.values()]
        if not blocks or len(blocks) != count:
            blocks = [""] * max(1, count) + [log]
    elif RE_BENCHMARK_INFO.search(text):
        pattern = RE_MTP
        blocks = [block.partition(LINE_RUNNING)[0] for block in
                  RE_BENCHMARK_INFO.split(cut_aggregated(text))[1:]]
    out = []
    for block in blocks:
        match = pattern.search(block)
        if not match or not int(match[2]):
            out.append(None)
            continue
        out.append(draft_stats(int(match[1]), int(match[2]), float(match[3])))
    return out or [None]


def draft_stats(accepted, guessed, length):
    return {"guessedTokens": guessed, "acceptedTokens": accepted,
            "acceptedPct": round(100 * accepted / guessed, 1), "tokensPerRound": length}


def drafter_flags(drafts, drafter):
    """An adaptive launch can switch off its helper at any point."""
    if drafter == "on":
        return [] if all(drafts) else ["drafter-did-not-run"]
    return ["drafter-ran-unasked"] if drafter != "adaptive" and any(drafts) else []


def pass_flags(n, metrics, context_tokens, budget):
    """What is missing or out of bounds in pass n of a prompt launch."""
    flags = []
    required = ("promptTokenCount", "generatedTokenCount",
                "promptTokensPerSecond", "decodeTokensPerSecond")
    if any(k not in metrics or not math.isfinite(metrics[k]) or metrics[k] <= 0 for k in required):
        flags.append(f"iteration-{n}-incomplete-metrics")
    if metrics.get("generatedTokenCount", 0) > budget:
        flags.append(f"iteration-{n}-output-budget-exceeded")
    if context_tokens is not None and (
            metrics.get("promptTokenCount", 0) + metrics.get("generatedTokenCount", 0) > context_tokens):
        flags.append(f"iteration-{n}-context-budget-exceeded")
    return flags


def context_prompt_results(text, context_tokens, budget, passes=None):
    """Check an advanced_main prompt launch: `passes` iterations; without it one on
    the bundle default, two with an explicit context allocation.

    Raw output (including decoded text and the settings dump) remains stored
    verbatim by run_cell. Flags are retained on every record of the launch.
    """
    iterations = parse_litert_iterations(text)
    witnesses = [int(v) for v in re.findall(r"\bmax_tokens:\s*(\d+)", text)]
    invalid = len(re.findall(r"Invalid decode", text, re.IGNORECASE))
    flags = []
    expected = passes or (2 if context_tokens is not None else 1)
    if len(iterations) != expected:
        flags.append(f"benchmark-iteration-count-{len(iterations)}-expected-{expected}")
    if context_tokens is not None:
        if not witnesses:
            flags.append("allocation-witness-missing")
        elif any(v != context_tokens for v in witnesses):
            flags.append("allocation-witness-mismatch")
    if invalid:
        flags.append("invalid-decode")
    for i, m in enumerate(iterations, 1):
        flags += pass_flags(i, m, context_tokens, budget)
    return iterations, {"allocationWitnessTokens": witnesses,
                        "invalidDecodeCount": invalid, "protocolFlags": flags}


def context_prompt_texts(text):
    """Printed responses before each BenchmarkInfo, using the R3/R4 boundaries.

    Preserve whitespace-only output. The region includes CLI separator newlines;
    character counts are not token counts. This extracts text, not engine rates.
    v0.18.0 logs the reply once more after printing it ("Captured model output: …", see
    the module doc); that copy is the text there, the printed one with its log lines is not.
    """
    outputs = []
    text = cut_aggregated(text)
    for start in re.finditer(r"^.* Running single-turn conversation\s*$", text, re.M):
        stop = RE_BENCHMARK_INFO.search(text[start.end():])
        if not stop:
            continue
        end = start.end() + stop.start()
        prefix = text[start.end():end]
        echo = list(RE_CAPTURED_OUTPUT.finditer(prefix))
        if echo:
            offset = echo[-1].end()
        elif "[thought]" in prefix:
            offset = prefix.index("[thought]")
        else:
            traces = list(re.finditer(r"^external/[^\n]+:\d+[ \t]*$", prefix, re.M))
            logs = list(re.finditer(r"^[IWEF]\d{4} [^\n]*\n", prefix, re.M))
            offset = traces[-1].end() if traces else logs[-1].end() if logs else 0
        value = prefix[offset:]
        outputs.append(value.strip() if value.strip() else value)
    return outputs


RE_CHINESE = re.compile(r"[\u4e00-\u9fff]")
RE_KANA = re.compile(r"[\u3041-\u3096\u30a1-\u30fa\u30fc]")
RE_JAPANESE = re.compile(r"[\u3005\u3041-\u3096\u30a1-\u30fa\u30fc\u4e00-\u9fff]")
RE_OTHER_WORD = re.compile(r"[^\W\d_\u3005\u3041-\u30ff\u4e00-\u9fff]+")
WRONG_LANGUAGE = "reply-wrong-language"


def japanese_letters(text):
    """The Japanese characters of a reply that has more of them than words of other languages, else none. Some models write
    their thoughts in English first, and a word takes about as many tokens as a character."""
    letters = RE_JAPANESE.findall(text)
    return letters if len(letters) > len(RE_OTHER_WORD.findall(text)) else []


def text_integrity(value, *, check_topic=True, japanese=False):
    """Automated screen; retained full text is also reviewed after the sitting."""
    # Each Japanese character can be a piece of a word. Check runs of characters too,
    # since a loop can fill a whole reply without a line break.
    if japanese:
        value = value.rpartition("</think>")[2]     # the reply, not the thoughts before it
    letters = japanese_letters(value) if japanese else []
    words = letters or re.findall(r"[A-Za-z]+", value.lower())
    chars = "".join(letters)
    passages = [chars[i:i + 6] for i in range(len(chars) - 5)] if len(chars) >= 32 else []
    alnum = sum(ch.isalnum() for ch in value)
    terms = bool(re.search(r"on.device|phone|local|cloud|offline|privacy|\bai\b", value, re.I))
    lines = [line.strip() for line in value.splitlines() if line.strip()]
    repeats = max((lines.count(line) for line in set(lines)), default=0)
    flags = []
    if alnum < 32 or len(set(words)) < 10:
        flags.append("text-empty-or-degenerate")
    if japanese and "text-empty-or-degenerate" not in flags and 5 * len(RE_KANA.findall(chars)) <= len(chars):     # Chinese has no kana
        flags.append(WRONG_LANGUAGE)
    if check_topic and not japanese and not terms:
        flags.append("text-off-task-screen")
    if (len(lines) >= 4 and repeats / len(lines) > 0.5) or (passages and 2 * len(set(passages)) < len(passages)):
        flags.append("text-repetition-loop")
    return {"status": "FAIL" if flags else "PASS", "alphanumericCount": alnum,
            "distinctWords": len(set(words)), "taskTerms": terms,
            "flags": flags, "method": "r3-r4-response-boundary + lexical screen; full text retained"}


def llama_timings(text):
    """Performance lines from llama.cpp, without user or model prose."""
    bracket = RE_LLAMA_BRACKET.search(text)
    if bracket:
        # A timing tag can be glued to the last word of the reply.
        text = "\n".join(re.findall(
            r"(?:slot print_timing:[^\n]*?\| task \d+ \||llama_perf_context_print:)[^\n]*", text))
    return bracket, RE_LLAMA_PROMPT.search(text), RE_LLAMA_EVAL.search(text)


def parse_llama_cli(text):
    """llama-cli perf print -> metrics dict. No TTFT (absent, not derived). The rates are the bracket
    summary's where it was printed; the lengths of the prompt and of the reply are the log's."""
    b, prompt, reply = llama_timings(text)
    m = {}
    for hit, count, rate in (
            (prompt, "promptTokenCount", "promptTokensPerSecond"),
            (reply, "generatedTokenCount", "decodeTokensPerSecond")):
        if hit:
            m[count] = int(hit[1])
            if not b:
                m[rate] = float(hit[2])
    if b:
        m["promptTokensPerSecond"] = float(b.group(1))
        m["decodeTokensPerSecond"] = float(b.group(2))
    return m




# ---------------------------------------------------------------- llama-server, several passes in one process
# same-state-rule (methodology/fairness-rules.md): the first full pass of a text task never counts. llama-cli cannot make a
# second one (its next turn reads the text from the prompt cache), so the text tasks send the same request twice to one
# llama-server with its prompt cache off. llama-cli starts the same server code in its own process and sends it this request.

# llama.cpp's sampler. The two flags the text tasks have always had: temperature 0. What no flag names comes from the GGUF file
# or is llama.cpp's own (LFM3 1.7B's file names a repeat penalty of 1.1; without --top-k 1 a list of 40 or more is sorted first).
LLAMA_SAMPLER_FLAGS = "--temp 0 --top-p 1"
# The single most likely token and no other work for it, in place of them (run_cell.SAMPLER_TOP_1, off): the request repeats
# what the flags say (llama_server_request).
LLAMA_GREEDY_FLAGS = "--temp 0 --top-k 1 --repeat-penalty 1.0"
# llama-server's flags beside the arm's own (threads, context, device, the sampler): one slot, as llama-cli runs it; no
# prompt cache, so a second pass computes every token again; no context shift; and none of the copies of the state llama.cpp
# saves inside the prompt for later turns of Gemma 4, Qwen3.5 and LFM models (--ctx-checkpoints), which no turn here reads.
LLAMA_SERVER_FLAGS = "-np 1 --no-cache-prompt --cache-ram 0 --ctx-checkpoints 0 --no-context-shift"


def llama_server_request(prompt, thinking=None, stream=True, top_1=False, budget=None, *, plan=False):
    """The body of POST /v1/chat/completions for one text task: what llama-cli -st -f <file> sends (b13368
    tools/cli/cli-context.cpp generate_completion), plus "cache_prompt": false, so that no pass reuses another's tokens.
    `prompt` = the prompt file's text; llama-cli drops one newline at its end when it reads the file and one more before it
    sends the turn. thinking = True / False hands the chat template enable_thinking (llama-cli's --chat-template-kwargs does
    the same to every request); None leaves the template's default. The sampler and the token budget are the server's flags, as
    they are llama-cli's: neither tool names them in the request, and both take what no flag names from the model file. top_1 puts
    LLAMA_GREEDY_FLAGS' three values into the request besides. stream=False asks for one JSON answer instead of the events
    llama-cli reads."""
    from engine_settings import settings
    body = settings("request", "matrix", prompt, budget, thinking, stream, top_1)
    return body if plan else body.options


def llama_server_http(body):
    """The whole HTTP request of a body, as bytes, for a client that only copies a file into a socket (a phone has no curl).
    The server closes the connection after its answer, which is how that client knows the answer is complete."""
    data = json.dumps(body, ensure_ascii=False).encode()
    return (b"POST /v1/chat/completions HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Type: application/json\r\n"
            b"Content-Length: %d\r\nConnection: close\r\n\r\n" % len(data)) + data


def parse_llama_server(answer, *, draft=None):
    """One answer of llama-server, events (stream) or one JSON object, with or without its HTTP headers -> (metrics, reply,
    flags).

    The clocks are the engine's own `timings`, the ones llama-cli's "[ Prompt: … | Generation: … ]" line prints: prompt
    tok/s = prompt_n / prompt_ms, from the start of the prompt to the first token (the first token is sampled from the
    prompt's last batch), so firstTokenLatencyMS = prompt_ms; decode tok/s = (predicted_n - 1) / predicted_ms. In a stream
    the last event holds the final counts. The reply is the reasoning and the answer, both, as the text check reads them.
    flags: server-answer-missing (no timings), server-error, prompt-cache-used (cache_n: tokens this pass did not compute),
    prompt-truncated, server-answer-incomplete (a stream without its last event)."""
    metrics, flags, reasoning, content, timings, finish = {}, [], [], [], None, None
    # only \n ends a line of the stream: a reply may hold characters str.splitlines takes for line ends
    events = [line[len("data: "):] for line in answer.split("\n") if line.startswith("data: ")]
    done = not events or events[-1].strip() == "[DONE]"
    objects = [e for e in events if e.strip() != "[DONE]"]
    if not events:
        start = answer.find("{")
        objects = [answer[start:answer.rfind("}") + 1]] if start >= 0 else []
    for text in objects:
        try:
            item = json.loads(text)
        except ValueError:
            done = False
            continue
        if "error" in item:
            flags.append("server-error")
        timings = item.get("timings") or timings
        if item.get("truncated"):
            flags.append("prompt-truncated")
        for choice in item.get("choices") or []:
            part = choice.get("delta") or choice.get("message") or {}
            reasoning.append(part.get("reasoning_content") or "")
            content.append(part.get("content") or "")
            finish = choice.get("finish_reason") or finish
    if timings:
        if draft is not None:
            draft.update(guessedTokens=timings.get("draft_n", 0), acceptedTokens=timings.get("draft_n_accepted", 0))
        metrics = {"promptTokenCount": timings["prompt_n"], "generatedTokenCount": timings["predicted_n"],
                   "promptTokensPerSecond": timings["prompt_per_second"],
                   "decodeTokensPerSecond": timings["predicted_per_second"],
                   "firstTokenLatencyMS": timings["prompt_ms"]}
        if finish:
            metrics["stopReason"] = finish
        if timings.get("cache_n"):
            flags.append("prompt-cache-used")
    elif "server-error" not in flags:
        flags.append("server-answer-missing")
    if timings and not (done and finish):
        flags.append("server-answer-incomplete")
    thought, said = "".join(reasoning), "".join(content)
    return metrics, "\n".join(part for part in (thought, said) if part).strip(), flags


RE_TWO_PASS = re.compile(r"^===TWO_PASS (launch|ready|pass|answer|server log|stopped) ?(.*?)(?:===)?$")


def llama_two_pass_gave_up(console):
    """What android/bench/llama_two_pass.sh waited for in vain until its own limit, "" when it ended in any other way."""
    why = parse_llama_two_pass(console)[1]["why"]
    return why if re.search(r" (?:was not complete after|was not ready after|did not say where it listens within) \d+ s$", why) else ""


def parse_llama_two_pass(console, *, drafts=None):
    """The console of android/bench/llama_two_pass.sh -> (passes, launch).

    passes = one {"metrics", "reply", "flags", "startedAt", "endedAt"} per pass the script began, in order. launch =
    {"startedAt", "readyAt", "firstWordAt": when the first visible text of pass 1 reached the client, "stopped": the server's
    exit code or None, "why": "ok" or what went wrong, "log": the server's log}; the times are epoch seconds of the phone. A pass without a complete answer keeps its place with its flags: a missing pass is missing evidence, never filled from the other one."""
    launch = {"startedAt": None, "readyAt": None, "firstWordAt": None, "stopped": None, "why": "the launch was cut", "log": ""}
    passes, texts, log, into = [], {}, [], None
    for line in console.split("\n"):
        line = line.rstrip("\r")
        mark = RE_TWO_PASS.match(line)
        if not mark:
            if into is not None:
                into.append(line)
            continue
        kind, rest = mark.groups()
        words = rest.split()
        into = None
        if kind == "launch":
            launch["startedAt"] = float(words[0])
        elif kind == "ready":
            launch["readyAt"] = float(words[0])
        elif kind == "pass" and words[1] == "start":
            passes.append({"metrics": {}, "reply": "", "flags": [], "startedAt": float(words[2]), "endedAt": None})
        elif kind == "pass" and words[1] == "word":
            launch["firstWordAt"] = float(words[2])
        elif kind == "pass" and words[1] == "end":
            passes[int(words[0]) - 1]["endedAt"] = float(words[2])
        elif kind == "answer":
            into = texts.setdefault(int(words[0]), [])
        elif kind == "server log":
            into = log
        elif kind == "stopped":
            launch["stopped"] = int(words[0]) if words[0].lstrip("-").isdigit() else None
            launch["why"] = " ".join(words[1:])
    for n, one in enumerate(passes, 1):
        counts = {}
        one["metrics"], one["reply"], one["flags"] = parse_llama_server("\n".join(texts.get(n, [])), draft=counts)
        if drafts is not None and counts.get("guessedTokens") and n <= len(drafts):
            # The response has the counts even when the log lacks the mean length.
            drafts[n - 1] = draft_stats(counts["acceptedTokens"], counts["guessedTokens"],
                                        (drafts[n - 1] or {}).get("tokensPerRound"))
    launch["log"] = "\n".join(log)
    return passes, launch


def llama_two_pass_results(console, context_tokens, budget, expected=2, *, drafts=None):
    """A llama_two_pass.sh launch in the form context_prompt_results gives LiteRT-LM's two iterations -> (iterations, checks,
    passes, launch); passes and launch as parse_llama_two_pass. expected: the passes the launch was asked for. Flags: benchmark-iteration-count-…, iteration-<n>-<what
    parse_llama_server or pass_flags says>, prompt-tokens-differ-between-passes, two-pass-launch-failed."""
    passes, launch = parse_llama_two_pass(console, drafts=drafts)
    invalid = len(re.findall(r"Invalid decode", console, re.IGNORECASE))
    flags = [] if launch["why"] == "ok" else ["two-pass-launch-failed"]
    if len(passes) != expected:
        flags.append(f"benchmark-iteration-count-{len(passes)}-expected-{expected}")
    for n, one in enumerate(passes, 1):
        flags += [f"iteration-{n}-{flag}" for flag in one["flags"]]
        flags += pass_flags(n, one["metrics"], context_tokens, budget)
    if len({one["metrics"].get("promptTokenCount") for one in passes}) > 1:
        flags.append("prompt-tokens-differ-between-passes")
    if invalid:
        flags.append("invalid-decode")
    return [one["metrics"] for one in passes], {"invalidDecodeCount": invalid, "protocolFlags": flags}, passes, launch


RE_ORTGENAI = re.compile(r"^ORTGENAI (.*)$", re.M)
RE_ORTGENAI_LIBS = re.compile(r"^ORTGENAI_LIBS (.*)$", re.M)
RE_ORTGENAI_OUTPUT = re.compile(r"\[OUTPUT BEGIN\](.*?)\[OUTPUT END\]", re.S)
ORTGENAI_STOP = {"eos": "stop", "budget": "length", "max_length": "max_length"}


def _number(value):
    try:
        return int(value)
    except ValueError:
        try:
            return float(value)
        except ValueError:
            return value


def parse_ortgenai(text):
    """ortgenai_run console (android/ortgenai/ortgenai_run.cpp output contract) ->
    (metrics, report, libraries, decoded text).

    report = every key=value of the ORTGENAI line, numbers as numbers and unknown keys
    kept (the record carries it whole); libraries = the ORTGENAI_LIBS paths; decoded
    text = the [OUTPUT BEGIN]..[OUTPUT END] span, None when the run printed none.
    metrics use BenchmarkResult names: prompt tok/s = prompt_tokens / prefill_ms (the
    AppendTokenSequences wall clock), TTFT = ttft_ms, decode = the line's decode_tps
    ((gen_tokens - 1) / decode_ms_total), stopReason eos -> stop, budget -> length.
    Absent keys stay absent."""
    m = RE_ORTGENAI.search(text)
    if not m:
        return {}, {}, [], None
    report = {}
    for item in m.group(1).split():
        key, sep, value = item.partition("=")
        if sep:
            report[key] = _number(value)
    metrics = {}
    if isinstance(report.get("prompt_tokens"), int):
        metrics["promptTokenCount"] = report["prompt_tokens"]
    if isinstance(report.get("gen_tokens"), int):
        metrics["generatedTokenCount"] = report["gen_tokens"]
    prefill = report.get("prefill_ms")
    if isinstance(prefill, (int, float)) and prefill > 0 and "promptTokenCount" in metrics:
        metrics["promptTokensPerSecond"] = metrics["promptTokenCount"] / prefill * 1000.0
    if isinstance(report.get("ttft_ms"), (int, float)):
        metrics["firstTokenLatencyMS"] = float(report["ttft_ms"])
    if isinstance(report.get("decode_tps"), (int, float)):
        metrics["decodeTokensPerSecond"] = float(report["decode_tps"])
    if report.get("stop") in ORTGENAI_STOP:
        metrics["stopReason"] = ORTGENAI_STOP[report["stop"]]
    libs = RE_ORTGENAI_LIBS.search(text)
    out = RE_ORTGENAI_OUTPUT.search(text)
    return metrics, report, (libs.group(1).split() if libs else []), (out.group(1) if out else None)


RE_ORTGENAI_PASS = re.compile(r"^ORTGENAI_PASS (.*)$", re.M)
RE_ORTGENAI_PASSES_END = re.compile(r"^ORTGENAI_PASSES_END ", re.M)
RE_FIRST_TOKEN_AT = re.compile(r"^(?:ORTGENAI_PASS|ET_PASS_END) pass=1 .*\bfirst_token_at=(\d+\.\d+)", re.M)


def own_pass_first_token_at(console):
    """When pass 1 had its first token (epoch seconds), of a launch of the bench's own several-pass programs, else None."""
    at = RE_FIRST_TOKEN_AT.search(console)
    return float(at.group(1)) if at else None


def _key_values(line):
    """"a=1 b=2.5 c=x" -> {"a": 1, "b": 2.5, "c": "x"}."""
    return {key: _number(value) for key, sep, value in (item.partition("=") for item in line.split()) if sep}


def _several_pass_results(passes, launch, console, context_tokens, budget, expected):
    """What ortgenai_two_pass_results and executorch_two_pass_results share: the checks over the passes of one launch, in the
    form context_prompt_results gives LiteRT-LM's iterations -> (iterations, checks, passes, launch). Flags:
    two-pass-launch-failed (the program's last line is missing), benchmark-iteration-count-…, iteration-<n>-<the pass's own
    flag, or what pass_flags says>, prompt-tokens-differ-between-passes."""
    invalid = len(re.findall(r"Invalid decode", console, re.IGNORECASE))
    flags = [] if launch["why"] == "ok" else ["two-pass-launch-failed"]
    if len(passes) != expected:
        flags.append(f"benchmark-iteration-count-{len(passes)}-expected-{expected}")
    for n, one in enumerate(passes, 1):
        flags += [f"iteration-{n}-{flag}" for flag in one["flags"]]
        flags += pass_flags(n, one["metrics"], context_tokens, budget)
    if len({one["metrics"].get("promptTokenCount") for one in passes}) > 1:
        flags.append("prompt-tokens-differ-between-passes")
    if invalid:
        flags.append("invalid-decode")
    return [one["metrics"] for one in passes], {"invalidDecodeCount": invalid, "protocolFlags": flags}, passes, launch


def parse_ortgenai_passes(console):
    """The console of ortgenai_run --passes N (N > 1; android/ortgenai/ortgenai_run.cpp) -> (passes, launch).

    passes = one {"metrics", "reply", "flags", "startedAt", "firstTokenAt", "endedAt", "report", "libraries"} per pass the
    program finished, in order; metrics, report and libraries as parse_ortgenai reads them. launch = {"startedAt": the
    program's start, "readyAt": the model loaded, "firstWordAt": pass 1's first token, "why": "ok", or "the launch was cut"
    without the program's last line}. Times are epoch seconds. A pass's flag not-from-an-empty-cache: its sequence holds
    other tokens than its own prompt and reply (GenAI does not append the EOS it stops at)."""
    marks = list(RE_ORTGENAI_PASS.finditer(console))
    end = RE_ORTGENAI_PASSES_END.search(console)
    launch = {"startedAt": None, "readyAt": None, "firstWordAt": None, "why": "ok" if end else "the launch was cut"}
    passes = []
    for n, mark in enumerate(marks):
        times = _key_values(mark.group(1))
        until = marks[n + 1].start() if n + 1 < len(marks) else end.start() if end else len(console)
        metrics, report, libraries, reply = parse_ortgenai(console[mark.end():until])
        flags = []
        own = report.get("prompt_tokens", 0) + report.get("gen_tokens", 0) - (report.get("stop") == "eos")
        if report and report.get("seq_tokens") != own:
            flags.append("not-from-an-empty-cache")
        # the generator is made after the question is there and before the clock starts; the prompt is cut into tokens once, before pass 1
        first = [report.get(k) for k in ("generator_ms", "ttft_ms")]
        passes.append({"metrics": metrics, "reply": reply or "", "flags": flags, "startedAt": times.get("started_at"),
                       "questionToFirstTokenMS": round(sum(first), 3) if None not in first else None,
                       "firstTokenAt": times.get("first_token_at"), "endedAt": times.get("ended_at"), "report": report,
                       "libraries": libraries})
        if n == 0:
            launch.update(startedAt=times.get("process_started_at"), readyAt=times.get("loaded_at"),
                          firstWordAt=times.get("first_token_at"))
    return passes, launch


def ortgenai_two_pass_results(console, context_tokens, budget, expected=2):
    """An ortgenai_run --passes launch -> (iterations, checks, passes, launch) (_several_pass_results), plus the flag
    allocation-witness-mismatch: a pass whose max_length is not the cell's context."""
    passes, launch = parse_ortgenai_passes(console)
    results = _several_pass_results(passes, launch, console, context_tokens, budget, expected)
    if context_tokens is not None and any(one["report"].get("max_length", context_tokens) != context_tokens for one in passes):
        results[1]["protocolFlags"].append("allocation-witness-mismatch")
    return results


RE_MB_HEAD = re.compile(
    r"^Batch size: (\d+), prompt tokens: (\d+), tokens to generate: (\d+)\s*$", re.M)
RE_MB_BLOCK = re.compile(
    r"^(Prompt processing \(time to first token\)|Token generation|Token sampling):\s*\n"
    r"\s*avg \(us\):\s*(\S+)\s*\n\s*avg \(tokens/s\):\s*(\S+)\s*\n\s*p50 \(us\):\s*(\S+)\s*\n"
    r"\s*stddev \(us\):\s*(\S+)\s*\n\s*n:\s*(\d+) \* (\d+) token\(s\)", re.M)
RE_MB_LATENCY = re.compile(r"^(Model|Tokenizer|Generator) Creation Latency: ([0-9.eE+-]+) ms", re.M)
RE_MB_PEAK = re.compile(r"^Peak working set size: (\d+) bytes", re.M)
RE_MB_WARMUP = re.compile(r"^First Warmup AppendTokenSequences Latency: ([0-9.eE+-]+) ms", re.M)  # "N/A" with -w 0
MB_BLOCKS = {"Prompt processing (time to first token)": "prefill", "Token generation": "decode",
             "Token sampling": "sampling"}


def parse_ortgenai_model_benchmark(text, want_prefill, want_decode, warmups=0):
    """ONNX Runtime GenAI's upstream model_benchmark (benchmark/c v0.17.0 main.cpp, unchanged)
    run as one measured iteration (-r 1) after `warmups` unmeasured ones of the same P and D
    (-w; same-state-rule) -> (metrics, report, flags). Its statistics cover the measured iteration
    alone; the prompt latency of the first warm-up (report first_warmup_prefill_ms) is what shows
    that one ran.

    The tool's own lines are the counts: `prompt tokens: P` (the ids it appended), the
    `Prompt processing` block `n: 1 * P token(s)` (one AppendTokenSequences call of P ids =
    one prefill), `Token sampling` `n: 1 * 1` (the first GenerateNextToken, a pick from the
    prefill logits, no forward pass) and `Token generation` `n: D-1 * 1` (each a forward pass +
    a pick); generated tokens = sampling + generation steps. min_length = P + D (main.cpp
    MakeGeneratorParams) keeps EOS from ending the loop, so a short count means the generator
    stopped for another reason. metrics use the record names: prompt tok/s = the tool's
    prefill tokens/s (P / the AppendTokenSequences wall clock), TTFT = that call + the first
    GenerateNextToken, decode tok/s = the tool's `Token generation` tokens/s ((D - 1) / their
    summed wall clock), load = Model Creation Latency. flags name every count that is not
    the cell's (prompt-token-count-mismatch, decode-token-count-mismatch, prefill-calls-not-one,
    warmup-mismatch: a warm-up in the log and none asked for, or the reverse,
    model-benchmark-output-missing)."""
    report, flags = {}, []
    head = RE_MB_HEAD.search(text)
    blocks = {}
    for m in RE_MB_BLOCK.finditer(text):
        blocks[MB_BLOCKS[m.group(1)]] = {"avg_us": _number(m.group(2)), "avg_tps": _number(m.group(3)),
                                         "p50_us": _number(m.group(4)), "stddev_us": _number(m.group(5)),
                                         "n": int(m.group(6)), "tokens_per_measurement": int(m.group(7))}
    for m in RE_MB_LATENCY.finditer(text):
        report[f"{m.group(1).lower()}_creation_ms"] = _number(m.group(2))
    peak = RE_MB_PEAK.search(text)
    if peak:
        report["peak_working_set_bytes"] = int(peak.group(1))
    warmed = RE_MB_WARMUP.search(text)
    if warmed:
        report["first_warmup_prefill_ms"] = _number(warmed.group(1))
    if not head or set(blocks) != set(MB_BLOCKS.values()):
        return {}, report, ["model-benchmark-output-missing"]
    batch, prompt_tokens, to_generate = (int(g) for g in head.groups())
    report.update(batch_size=batch, prompt_tokens=prompt_tokens, tokens_to_generate=to_generate,
                  **{f"{k}_{f}": v for k, b in blocks.items() for f, v in b.items()})
    pre, dec, samp = blocks["prefill"], blocks["decode"], blocks["sampling"]
    prefill_calls = pre["n"]
    appended = pre["tokens_per_measurement"] // batch if batch else 0
    generated = samp["n"] * samp["tokens_per_measurement"] + dec["n"] * dec["tokens_per_measurement"]
    report.update(prefill_calls=prefill_calls, prefill_tokens_per_call=appended,
                  decode_forward_steps=dec["n"], sampled_from_prefill=samp["n"],
                  generated_tokens=generated)
    if prefill_calls != 1:
        flags.append("prefill-calls-not-one")
    if bool(warmed) != bool(warmups):
        flags.append("warmup-mismatch")
    if prompt_tokens != want_prefill or appended != want_prefill:
        flags.append("prompt-token-count-mismatch")
    if to_generate != want_decode or generated != want_decode:
        flags.append("decode-token-count-mismatch")
    metrics = {"promptTokenCount": appended, "generatedTokenCount": generated}
    if isinstance(pre["avg_tps"], (int, float)):
        metrics["promptTokensPerSecond"] = float(pre["avg_tps"])
    if isinstance(pre["avg_us"], (int, float)) and isinstance(samp["avg_us"], (int, float)):
        metrics["firstTokenLatencyMS"] = (pre["avg_us"] + samp["avg_us"]) / 1000.0
    if isinstance(dec["avg_tps"], (int, float)):
        metrics["decodeTokensPerSecond"] = float(dec["avg_tps"])
    if isinstance(report.get("model_creation_ms"), (int, float)):
        metrics["loadTimeSeconds"] = report["model_creation_ms"] / 1000.0
    return metrics, report, flags


# conditions.contextTokensBasis of a llama-bench record (android/bench/run_cell.py writes it beside
# conditions.contextTokens = llama_bench_context's value). llama-bench sizes its KV cache per test as
# n_prompt + n_gen + n_depth, so a two-launch native-benchmark-<P>x<D> run records P + D (the decode
# launch's -p 0 -n D -d P); scripts/pair.py check_protocol reads the same string to apply its
# "llama-bench sizes its cache per test: P + D" context rule. One definition for both readers.
LLAMA_BENCH_CONTEXT_BASIS = "llama-bench n_prompt + n_gen + n_depth (largest test)"


# same-pass-rule (methodology/fairness-rules.md): the repetition of a llama-bench test whose rate counts,
# by phase: the first with one whole pass before it. llama-bench warms up with the whole prompt, so the prompt's is
# repetition 1; for the generation it warms up with one token, so repetition 1 is the pass before and 2 counts.
# The runners stop llama-bench there (run_cell.llama_bench_counts: -r), and the reader of the stored records takes
# the same one from the log of a record of five (llama_bench_counted). None = the mean of the repetitions,
# llama-bench's default five: the form before 2026-12-23.
LLAMA_BENCH_COUNTED_PASS = {"prefill": 1, "decode": 2}
# On the Mac, Linux and Windows the number of a launch is the middle one of its passes 2 to 4, for every engine. llama-bench's
# passes 2 to 4 are its prompt repetitions 1 to 3 and its reply repetitions 2 to 4. A phone rests before its counted pass, so
# there it stays the one repetition above.
LLAMA_BENCH_MIDDLE_OF = {"prefill": (1, 3), "decode": (2, 4)}
# conditions.sampler of every llama-bench record (run_cell.engine_command): what tells one from the Mac and iPhone
# runner's own llama.cpp benchmark of the same task
LLAMA_BENCH_SAMPLER = "n/a (llama-bench)"


OPENCL_PROGRESS = r"(?:[\d.]+ [A-Z] )?[ \t\b./|\\-]*"
OPENCL_CACHE_LINE = re.compile(
    rf"^{OPENCL_PROGRESS}ggml_opencl: (?:cache (?:HIT|MISS|SAVE|REJ) +\[|fa_cache (?:HIT|MISS) ms=|compiling kernel_)[^\r\n]*\r?$",
    re.M)


def parse_llama_bench_json(text):
    """llama-bench -o json -> list of per-test dicts {kind, avg_ts, n_prompt, n_gen, n_depth,
    stddev_ts, samples_ts} plus the fields that say where the tests ran (BENCH_DEVICE_FIELDS).
    samples_ts = the rate of each repetition, in order (avg_ts is their mean). n_depth =
    the context llama-bench filled before the test's timer (-d; 0 without it, None from a
    build whose JSON has no such field).

    The array is the block from the first line that is exactly "[" to the last line that
    is exactly "]" — llama-bench's json printer writes both alone. A side build's backend
    lines before it carry brackets of their own (b11469's Hexagon registry logs
    "FASTRPC_GET_DOMAINS[0]: …"), which the first-"[" slice, kept as the fallback, would
    take for the array's start."""
    # Cache diagnostics go to stderr, which can arrive between lines of the JSON on stdout.
    text = OPENCL_CACHE_LINE.sub("", text)
    lines = text.splitlines()
    start = next((i for i, line in enumerate(lines) if line.strip() == "["), None)
    end = next((i for i in range(len(lines) - 1, -1, -1) if lines[i].strip() == "]"), None)
    if start is not None and end is not None and end > start:
        data = json.loads("\n".join(lines[start:end + 1]))
    else:
        data = json.loads(text[text.index("["):text.rindex("]") + 1])
    out = []
    for t in data:
        kind = "prefill" if t.get("n_prompt", 0) > 0 and t.get("n_gen", 0) == 0 else "decode"
        out.append({"kind": kind, "avg_ts": t.get("avg_ts"),
                    "n_prompt": t.get("n_prompt"), "n_gen": t.get("n_gen"),
                    "n_depth": t.get("n_depth"), "stddev_ts": t.get("stddev_ts"),
                    "samples_ts": t.get("samples_ts"),
                    **{k: t.get(k) for k in BENCH_DEVICE_FIELDS}})
    return out


def llama_bench_takes_the_middle(record):
    """Whether a record's llama-bench number is the middle one of three repetitions (LLAMA_BENCH_MIDDLE_OF): on every computer, on no phone."""
    system = (record.get("device") or {}).get("systemName") or record.get("platform") or ""
    return str(system).lower().startswith(("mac", "linux", "windows"))


def llama_bench_middle_of(test):
    """The rates of the repetitions whose middle one counts on a computer, in order; [] where the launch made fewer."""
    first, last = LLAMA_BENCH_MIDDLE_OF["prefill" if test.get("n_gen") == 0 else "decode"]
    samples = test.get("samples_ts") or []
    return samples[first - 1:last] if len(samples) >= last else []


def llama_bench_rate(test, middle=False):
    """One llama-bench test -> (the rate that counts, which repetition it is in words): the repetition
    LLAMA_BENCH_COUNTED_PASS names for its phase, "2 of 5". Where that repetition is not there: "first of 1"
    for a test of one repetition, else "mean of 5" (bench_common.other_pass reads these words). A test of one
    repetition reads avg_ts, the same rate with more digits.
    middle (llama_bench_takes_the_middle): the middle one of LLAMA_BENCH_MIDDLE_OF's three instead, "middle of 2 to 4 of 5". A
    launch that made fewer keeps the one repetition, and the words say so: "only 2 of 3"."""
    samples, phase = test.get("samples_ts") or [], "prefill" if test.get("n_gen") == 0 else "decode"
    k = LLAMA_BENCH_COUNTED_PASS[phase]
    if middle and k and llama_bench_middle_of(test):
        first, last = LLAMA_BENCH_MIDDLE_OF[phase]
        return statistics.median(llama_bench_middle_of(test)), f"middle of {first} to {last} of {len(samples)}"
    if k and k <= len(samples):
        return (samples[k - 1] if len(samples) > 1 else test.get("avg_ts")), f"{'only ' if middle else ''}{k} of {len(samples)}"
    if k and len(samples) == 1:
        return test.get("avg_ts"), "first of 1"
    return test.get("avg_ts"), f"mean of {len(samples) or 'unknown'}"


def llama_bench_before(test):
    """The rate of the repetition right before the one that counts, or before the first of the three whose middle one counts; None
    where there is none (the prompt's first repetition counts)."""
    samples, k = test.get("samples_ts") or [], LLAMA_BENCH_COUNTED_PASS["prefill" if test.get("n_gen") == 0 else "decode"]
    return samples[k - 2] if k and 2 <= k <= len(samples) else None


def is_llama_bench_record(record):
    """Whether a stored record holds a llama-bench run (Android and Windows, native-benchmark-<P>x<D>)."""
    return (str(record.get("runtime") or "").startswith("llama.cpp")
            and str(record.get("task") or "").startswith("native-benchmark-")
            and (record.get("conditions") or {}).get("sampler") == LLAMA_BENCH_SAMPLER)


def llama_bench_counted(record, log):
    """The rates a stored llama-bench record counts (same-pass-rule), read without touching the record ->
    {"prefill", "decode", "prefillMean", "decodeMean", "decodeBefore", "prefillOf", "decodeOf", "pass"}; None for any other
    record. prefillOf, decodeOf: the repetitions whose middle one the rate is (llama_bench_takes_the_middle), [] on a phone.

    The record's metrics hold the mean of five repetitions in every record before 2026-12-23, and the counted
    repetition since, with each launch's samples_ts in conditions.launches[].llamaBenchTests. The repetitions come
    from there, else from log = the text of provenance.rawLog (None: it cannot be read), whose JSON is one array per
    launch (two launches under their ===LAUNCH lines, or October's one launch with both tests in one array). The
    test has to be the record's: its counts, and its mean or any one of its repetitions equal to the record's rate,
    whatever LLAMA_BENCH_COUNTED_PASS said when the record was made. Without such a test the record's own rate stays,
    and "pass" says why: "prefill 1 of 5; decode mean, no log". A decode test that shared its launch with the prompt
    test came after all of that test's repetitions, and "pass" says that too: "decode 2 of 5 after 5 prompt passes".

    A record that holds the passes of its launch (conditions.launchPasses: Windows, five passes for both engines) has the
    middle one of passes 2 to 4 as its rate already. One repetition of the five has that very rate, so it is not looked for."""
    if not is_llama_bench_record(record):
        return None
    metrics = record.get("metrics") or {}
    tests = [t for launch in (record.get("conditions") or {}).get("launches") or []
             for t in launch.get("llamaBenchTests") or []]
    if (record.get("conditions") or {}).get("launchPasses"):
        means = {"prefill" if t.get("n_gen") == 0 else "decode": t.get("avg_ts") for t in tests}
        return {"prefill": metrics.get("promptTokensPerSecond"), "decode": metrics.get("decodeTokensPerSecond"),
                "decodeBefore": next((llama_bench_before(t) for t in tests if t.get("n_gen")), None),
                "prefillMean": means.get("prefill"), "decodeMean": means.get("decode"), "pass": "middle one of passes 2 to 4"}
    why = "no such test in the record"
    if not tests or not all(t.get("samples_ts") for t in tests):
        tests, why = [], "no log" if log is None else "no such test in the log"
        for chunk in re.split(r"(?m)^===LAUNCH \d+/\d+ \w+===$", log or ""):
            try:
                launch = parse_llama_bench_json(chunk)
            except (ValueError, AttributeError, TypeError):
                continue  # a launch that failed, or its log cut short: no test of its own
            prompts = sum(len(t.get("samples_ts") or []) for t in launch if t.get("n_gen") == 0)
            tests += [{**t, "after": f" after {prompts} prompt passes" if prompts and t.get("n_gen") else ""}
                      for t in launch]
    out, words, middle = {}, [], llama_bench_takes_the_middle(record)
    for phase, rate_key, count_key in (("prefill", "promptTokensPerSecond", "promptTokenCount"),
                                       ("decode", "decodeTokensPerSecond", "generatedTokenCount")):
        own, count = metrics.get(rate_key), metrics.get(count_key)
        out[phase], out[phase + "Mean"], out[phase + "Of"] = own, own, []
        if own is None:
            continue  # a launch without a rate: none is made up from its log
        want = (count, 0) if phase == "prefill" else (0, count)
        read = [(t["avg_ts"], *llama_bench_rate(t, middle), t.get("after", ""), llama_bench_before(t), llama_bench_middle_of(t) if middle else [])
                for t in tests
                if (t.get("n_prompt"), t.get("n_gen")) == want and t.get("avg_ts")
                and any(math.isclose(float(own), v, rel_tol=1e-4) for v in (t["avg_ts"], *(t.get("samples_ts") or [])))]
        if len(read) == 1:
            out[phase + "Mean"], out[phase], which, after, out[phase + "Before"], out[phase + "Of"] = read[0]
            words.append(f"{phase} {which}{after}")
        else:
            words.append(f"{phase} mean, {why}")
    out.pop("prefillBefore", None)
    return {**out, "pass": "; ".join(words)}


def llama_bench_launch_test(tests, phase, want_prefill, want_decode):
    """One launch of a llama.cpp native-benchmark-<P>x<D> run (android/bench/run_cell.py: the
    prefill launch -p P -n 0, the decode launch -p 0 -n D -d P), read against its own JSON tests
    (parse_llama_bench_json) -> (the test the launch was started for, or None; flags). The
    prefill launch: one test of P prompt tokens, none generated, at depth 0 (or no depth field);
    else prompt-token-count-mismatch. The decode launch: one test of D generated tokens and no
    prompt ones, else decode-token-count-mismatch; at depth P, else decode-depth-mismatch (a
    decode timed on another context than the prefill's)."""
    if phase == "prefill":
        hit = [t for t in tests if t.get("n_prompt") == want_prefill and t.get("n_gen") == 0
               and not t.get("n_depth")]
        flags = [] if len(tests) == 1 and hit else ["prompt-token-count-mismatch"]
    elif phase == "decode":
        hit = [t for t in tests if t.get("n_prompt") == 0 and t.get("n_gen") == want_decode]
        flags = ([] if len(tests) == 1 and hit else ["decode-token-count-mismatch"])
        if not flags and hit[0].get("n_depth") != want_prefill:
            flags = ["decode-depth-mismatch"]
    else:
        raise ValueError(f"llama-bench launch {phase!r}: prefill or decode")
    return (hit[0] if hit and not flags else None), flags


# llama-bench's JSON fields that say where its tests ran: `devices` = the device the tests
# ran on (HTP0 / GPUOpenCL), `backends` = every backend the build registered (not the one
# used), `gpu_info`, and the settings that shape the run on it
BENCH_DEVICE_FIELDS = ("devices", "backends", "gpu_info", "n_gpu_layers", "flash_attn", "n_ubatch")


def llama_bench_device_lines(tests):
    """A llama-bench launch's conditions.backendRegistered: its JSON's BENCH_DEVICE_FIELDS,
    one line per distinct set across its tests ("llama-bench json: {...}"). The fields are
    the witness; the backend init lines before the JSON only say what the build loaded."""
    out = []
    for t in tests or []:
        line = "llama-bench json: " + json.dumps({k: t.get(k) for k in BENCH_DEVICE_FIELDS})
        if line not in out:
            out.append(line)
    return out


# llama.cpp side builds (run_cell.engine_command with engine-build=): the chat tool's own
# lines that say which device a launch registered and used, in their b11469 forms (2026-10-07
# S26 smoke at -lv 4; ggml-hexagon.cpp, ggml-opencl.cpp, src/llama.cpp, src/llama-model.cpp):
#   ggml-hex: Hexagon Arch version v81, DMA64 enabled            (Hexagon registry)
#   ggml_opencl: device: 'QUALCOMM Adreno(TM) 840 (OpenCL 3.0 Adreno(TM) 840)'   (OpenCL registry)
#   ggml_opencl: OpenCL driver: OpenCL 3.0 QUALCOMM build: 0842.19.8 Compiler E031.50.19.18
#   ggml_opencl: kernel cache enabled at '<engines dir>/<tag>/clcache'
#   llama_prepare_model_devices: using device HTP0 (Hexagon) (unknown id) - 0 MiB free
#   load_tensors: offloaded 29/29 layers to GPU
#   load_tensors:         HTP0 model buffer size =   406.58 MiB   (also CPU / OpenCL)
# The build loads both backends whichever device runs, so the registry lines of both appear.
# The Windows CUDA release asset (scripts/run_windows_matrix.py, backend=cuda) adds its registry's device lines and
# the kernels the build carries (b11721's CUDA 13.4 asset on the RTX 5080 Laptop, 2026-11-07):
#   ggml_cuda_init: found 1 CUDA devices (Total VRAM: 16302 MiB):
#     Device 0: NVIDIA GeForce RTX 5080 Laptop GPU, compute capability 12.0, VMM: yes, VRAM: 16302 MiB
#   common_param: system_info: n_threads = 16 (n_threads_batch = 16) / 16 | CUDA : ARCHS = 750,800,860,890,900,1200,1210 | ...
# A -lv 4 line carries a "<m>.<s>.<ms>.<us> <level> " prefix; the match starts after it.
BACKEND_LINE_PATTERNS = (
    re.compile(r"ggml-hex: Hexagon Arch version v\d+, DMA64 (?:enabled|disabled)"),
    re.compile(r"ggml_opencl: device: '[^']+'"),
    re.compile(r"ggml_opencl: OpenCL driver: .+"),
    re.compile(r"ggml_opencl: kernel cache enabled at '[^']*'"),
    re.compile(r"ggml_cuda_init: found \d+ CUDA devices"),
    re.compile(r"Device \d+: [^,]+, compute capability \d+\.\d+"),
    re.compile(r"CUDA : ARCHS = [\d,]+"),
    re.compile(r"\w+: using device \S+ \(.*"),
    re.compile(r"\w+: offloaded \d+/\d+ layers to GPU"),
    re.compile(r"\w+:\s+\S+ model buffer size =\s*[\d.]+ MiB"),
)
# the backend each device belongs to, as llama-bench's `backends` field names it (Vulkan0 and CUDA0: the Windows
# release assets, scripts/run_windows_matrix.py)
DEVICE_BACKEND = {"HTP0": "HTP", "GPUOpenCL": "OpenCL", "Vulkan0": "Vulkan", "CUDA0": "CUDA"}


# llama.cpp's compute parts, the libggml-<name>-*.so files it looks for by itself when it starts (ggml-backend-reg.cpp):
#   load_backend: loaded CPU backend from /data/local/tmp/llmbench/engines/b13368/lib/libggml-cpu-android_armv9.2_2.so
# It takes the file with the highest score of the tool's own folder and the current one. llama-bench prints the line on every
# launch; llama-cli from b10903 on does not at its default log level. So the sampler of the launch (run_cell.sampler_shell)
# writes the CPU part it finds in the process's memory map, above the output, the last line being the one that holds:
#   CPUPART /data/local/tmp/llmbench/engines/b13368/lib/libggml-cpu-android_armv9.2_2.so
# The Snapdragon file is linked to its parts and starts with them: it prints nothing, and its map names its own
# libggml-cpu.so.
ENGINE_PART = re.compile(r"\bloaded (\S+) backend from (\S+)")
MAPPED_CPU_PART = re.compile(r"^CPUPART (.+)$", re.M)
ENGINE_FOLDER = "/data/local/tmp/llmbench"


def llama_launches(text):
    """The launches of a llama.cpp run's log. A llama-bench run is two in one log, each under its ===LAUNCH line with
    sampler lines and an output of its own."""
    launches = re.split(r"^===LAUNCH .*$", text or "", flags=re.M)
    return launches[1:] or launches


def llama_looks(text):
    """For each launch: whether its sampler found the CPU part in the process's memory map (the CPUPART line)."""
    return [bool(MAPPED_CPU_PART.search(launch.partition("===ENGINE_OUTPUT===")[0])) for launch in llama_launches(text)]


def llama_launch_parts(text):
    """The parts each launch of a llama.cpp run names, one list per launch: "<part> <file>", each once."""
    out = []
    for launch in llama_launches(text):
        sampled, _, _ = launch.partition("===ENGINE_OUTPUT===")
        parts = [f"CPU {path}" for line in MAPPED_CPU_PART.findall(sampled)[-1:] for path in line.split()]
        out.append(list(dict.fromkeys(parts + [" ".join(part) for part in ENGINE_PART.findall(launch)])))
    return out


def llama_engine_parts(text):
    """conditions.engineParts of a llama.cpp run: every part its launches name, each once."""
    return list(dict.fromkeys(part for launch in llama_launch_parts(text) for part in launch))


def llama_part_elsewhere(parts, build):
    """Why these parts are not the build's own, None when they are. build: conditions.engineBuild (its files lie in
    engines/<build>/lib, on a Developer Device Platform unit in its bin too), None for the pinned build, whose files lie in
    ENGINE_FOLDER itself. The folder is compared whole: one build's name can begin another's."""
    own = [f"{ENGINE_FOLDER}/engines/{build}/{folder}" for folder in ("lib", "bin")] if build else [ENGINE_FOLDER]
    for part in parts:
        name, _, path = part.partition(" ")
        folder = path.rpartition("/")[0]
        if folder not in own:
            return (f"llama.cpp took its {name} part from {folder}, which is not the folder of "
                    f"{build or 'the pinned build'}: another build computed, or may have")
    return None


def llama_cpu_part_unsaid(parts):
    """Whether a launch does not name the CPU part it ran with: then nobody knows it, right or wrong."""
    return not any(part.startswith("CPU ") for part in parts)


# What llama.cpp says when it has found no CPU part: every one in the release's folder answered that it does not run here
NO_CPU_PART = re.compile(r"no backends are loaded|CPU backend is not loaded|no CPU backend found|failed to initialize CPU backend")


def llama_part_flags(text, exit_code, build, version, beside=False, lab=False):
    """(run flags, sentence) of a llama.cpp run whose parts are not its build's (scripts/run_flags.py: its number stands with that
    reason beside it, in no order), ([], None) of every other run.
    beside: a row beside the pinned build's, whose folder is on the phone too. lab: on a lab phone, where no log has
    shown yet that the look into the running program works: a part that is not named is a remark there, and the run counts."""
    launches = llama_launch_parts(text)
    # llama-bench names its RPC part also where it finds no CPU part
    if exit_code != 0 and all(map(llama_cpu_part_unsaid, launches)) and NO_CPU_PART.search(text or ""):
        return ["no-cpu-part-for-this-phone"], f"llama.cpp {version} carries no CPU part for this phone, so the launch ended"
    for parts, looked in zip(launches, llama_looks(text)):
        if str(build).endswith("-snapdragon") and not looked:
            continue    # a log from before the look: that part was loaded and not used, the file computes with the one it starts with
        why = llama_part_elsewhere(parts, build)
        if why:
            other = re.search(rf" {re.escape(ENGINE_FOLDER)}/engines/([^/ ]+)/", why)
            return [f"engine-part-of-another-build-{other[1]}" if other else "engine-part-of-another-build"], why
    if beside and exit_code == 0 and any(map(llama_cpu_part_unsaid, launches)):
        return ["engine-part-unread" if lab else "engine-part-not-said"], f"a launch does not say from which folder {build} took its CPU part"
    return [], None


def llama_backend_lines(text):
    """The engine output's device lines (BACKEND_LINE_PATTERNS), in order, each once, runs
    of blanks folded — what conditions.backendRegistered carries for a chat launch. Absent
    lines stay absent."""
    out = []
    for line in text.split("===ENGINE_OUTPUT===", 1)[-1].splitlines():
        for rx in BACKEND_LINE_PATTERNS:
            m = rx.search(line)
            if m:
                found = re.sub(r"\s+", " ", m.group(0).strip())
                if found not in out:
                    out.append(found)
                break
    return out


# where a launch keeps its weights, its KV cache and its graphs' working memory (written at -lv 4)
BUFFER_LINE = re.compile(r"\w+:\s+(\S+)\s+(model|KV|RS|compute|output) buffer size =\s*[\d.]+ MiB")


def llama_cpu_only(text, tool, bench_tests=None):
    """(lines, stayed) of a CPU launch of a file that brings a GPU's and an NPU's backend too. stayed = True: nothing left the
    CPU; False: the engine names another place; None: not known, because the lines are not there (another release can word them
    in another way). The chat tools: every buffer the engine names is a CPU one, those of the weights and of the graphs among
    them. The line "offloaded 0/29 layers to GPU" is no evidence, it repeats the flag: a file without a GPU writes 29/29.
    llama-bench, whose llama log is silenced: every JSON test names no device and 0 layers."""
    if tool == "llama-bench":
        said = [(t.get("devices"), t.get("n_gpu_layers")) for t in bench_tests or []]
        away = any(device not in (None, "none") or layers not in (None, 0) for device, layers in said)
        return llama_bench_device_lines(bench_tests), False if away else True if said and set(said) == {("none", 0)} else None
    found = {re.sub(r"\s+", " ", m.group(0)): (m[1], m[2]) for m in BUFFER_LINE.finditer(text.split("===ENGINE_OUTPUT===", 1)[-1])}
    if not all(where.startswith("CPU") for where, _ in found.values()):
        return list(found), False
    return list(found), True if {"model", "compute"} <= {what for _, what in found.values()} else None


def llama_backend_registered(lines, device, buffer, tool, bench_tests=None):
    """Did this launch run on `device` (HTP0 / GPUOpenCL)? The chat tool: llama's own
    `using device <device>` line, a model buffer of that device (`buffer`: HTP0 / OpenCL)
    and every layer offloaded (N/N in each offloaded line). llama-bench, whose llama log is
    silenced: every JSON test names the device, -ngl 99 and the device's backend among the
    registered ones. Anything less is a launch that may have run elsewhere."""
    if tool == "llama-bench":
        return bool(bench_tests) and all(
            t.get("devices") == device and t.get("n_gpu_layers") == 99
            and DEVICE_BACKEND[device] in str(t.get("backends") or "").split(",") for t in bench_tests)
    used = any(re.search(rf": using device {re.escape(device)} \(", line) for line in lines)
    weights = any(re.search(rf": {re.escape(buffer)} model buffer size = ", line) for line in lines)
    offloaded = [m.groups() for line in lines for m in [re.search(r"offloaded (\d+)/(\d+) layers", line)] if m]
    return used and weights and bool(offloaded) and all(n == total for n, total in offloaded)


# LiteRT-LM on the NPU (run_cell.engine_command, a side build with engine-build=): the
# engine's own lines that say which backend a launch chose and registered and what the
# Qualcomm dispatch took, in the forms of the self-built litert_lm_advanced_main of
# 2026-08-21 on the Galaxy S26 (the NPU logs of 2026-08-23 to 2026-10-03, outside this
# repo; LiteRT-LM main b12c62c7 runtime/engine/litert_lm_lib.cc for the settings echo):
#   I0000 00:00:1787447197.028690   26280 litert_lm_lib.cc:499] Choose backend: npu
#   I0000 00:00:1787447197.028842   26280 litert_lm_lib.cc:652] executor_settings: backend: NPU
#   use_hw_cache_update_for_npu: false            (the settings echo, one per line)
#   litert_dispatch_lib_dir: /data/local/tmp/llmbench/engines/<tag>
#   INFO: [accelerator_registry.cc:54] RegisterAccelerator: ptr=0xb400007b8f206890, name=NpuAccelerator
#   INFO: [npu_registry.cc:30] NPU accelerator registered.
#   INFO: [litert_dispatch.cc:159] Loading shared library: <dir>/libLiteRtDispatch_Qualcomm.so
#   INFO: [compiler_plugin.cc:260] Loaded plugin at: <dir>/libLiteRtCompilerPlugin_Qualcomm.so  (JIT)
#     BackendType              : Htp(2)          (the dispatch's ::qnn::Options table)
#   VERBOSE: Replacing 1 out of 1 node(s) with delegate (DispatchDelegate) node, yielding 1 partitions for subgraph 0 (prefill_128).
#   INFO: [litert_dispatch_device_context.cc:248] Creating new QNN context for bytecode 0x797af997b0 (size 282300416)
# LiteRT creates its environment several times per launch and only the first registers the
# NPU: the later ones log "NPU accelerator could not be loaded and registered" on a healthy
# run, so that warning is not read. Addresses read as <addr>, so a build's lines are the
# same on every launch.
LITERT_NPU_LINE_PATTERNS = (
    re.compile(r"Choose backend: \w+"),
    re.compile(r"executor_settings: backend: \w+"),
    re.compile(r"^use_hw_cache_update_for_npu: \w+"),
    re.compile(r"^litert_dispatch_lib_dir: .*"),
    re.compile(r"RegisterAccelerator: ptr=\w+, name=NpuAccelerator"),
    re.compile(r"NPU accelerator registered\."),
    re.compile(r"Loading shared library: \S*LiteRtDispatch\S*"),
    re.compile(r"Loaded plugin at: \S+"),
    re.compile(r"\bBackendType\s+: \S+"),
    re.compile(r"Replacing \d+ out of \d+ node\(s\) with delegate \(DispatchDelegate\) node.*"),
    # an ahead-of-time bundle: its QNN context binary's SDK against the QNN libraries the
    # dispatch loaded (LiteRT litert/vendors/qualcomm/context_binary_info.cc: equal, older or
    # newer; a newer binary fails to load)
    re.compile(r"Context binary SDK version matches current SDK: \S+"),
    re.compile(r"Context binary \([\d.]+\) is (?:older|newer) than the current SDK \([\d.]+\)"),
    re.compile(r"Creating new QNN context for bytecode \w+ \(size \d+\)"),
    # the Intel dispatch on Windows (LiteRT-LM v0.19.0, litert/vendors/intel_openvino):
    #   INFO: [litert_dispatch.cc:208] Loading shared library: C:/.../LiteRtDispatch.dll
    #   INFO: [.../dispatch/invocation_context.cc:297] OpenVINO partition '(unnamed)' using device: NPU
    #   INFO: [.../openvino_version_info.cc:279] [OpenVINO Dispatch] Runtime version: OpenVINO 2026.4.1-...
    #   INFO: [.../openvino_version_info.cc:128] [OpenVINO Dispatch]   Device 'NPU' full name: Intel(R) AI Boost
    re.compile(r"OpenVINO partition '[^']*' using device: \w+"),
    re.compile(r"\[OpenVINO Dispatch\]\s+Runtime version: .+"),
    re.compile(r"\[OpenVINO Dispatch\]\s+Device 'NPU' (?:full name|Level Zero / NPU driver version|NPU compiler version): .+"),
)


RE_OPENVINO_ON_NPU = re.compile(r"OpenVINO partition '[^']*' using device: NPU$")


def litert_npu_lines(text):
    """The engine output's NPU lines (LITERT_NPU_LINE_PATTERNS), in order, each once, runs of
    blanks folded, addresses as <addr> — conditions.backendRegistered of a LiteRT-LM NPU
    launch. Absent lines stay absent."""
    out = []
    for line in text.split("===ENGINE_OUTPUT===", 1)[-1].splitlines():
        for rx in LITERT_NPU_LINE_PATTERNS:
            m = rx.search(line)
            if m:
                found = re.sub(r"\b0x[0-9a-fA-F]+\b", "<addr>", re.sub(r"\s+", " ", m.group(0).strip()))
                # Windows prints a pointer without its 0x
                found = re.sub(r"\bptr=[0-9A-Fa-f]+", "ptr=<addr>", found)
                if found not in out:
                    out.append(found)
                break
    return out


# A LiteRT-LM cpu / gpu side build's lines (cells backend=cpu|gpu engine-build=<tag>; the forms of
# main@b7c40ea81 on the Galaxy S26, 2026-10-14):
#   I0000 00:00:1792039861.215478   13129 litert_lm_lib.cc:654] Choose backend: gpu
#   max_tokens: 2048                                   (the settings echo)
#   enable_ynnpack: 0
#   INFO: [accelerator_registry.cc:54] RegisterAccelerator: ptr=0xb400006f35c090c0, name=LiteRT GPU
#   INFO: [gpu_registry.cc:138] Dynamically loaded GPU accelerator(libLiteRtGpuAccelerator.so) registered.
#   INFO: [cpu_registry.cc:73] XNNPACK CPU accelerator registered.
#   VERBOSE: Replacing 436 out of 436 node(s) with delegate (LITERT_CL) node, yielding 1 partitions for subgraph 0 (prefill_128).
# The delegation lines are kept for the model's own signatures (prefill_* / decode*), not for the
# composites' inner subgraphs (odml.rms_norm.impl_31 …). LiteRT registers every accelerator whatever
# the backend (a CPU launch registers the GPU one too), so a registration line says nothing about
# where the model ran; a delegation line does. A build with YNNPACK registers it whether the launch
# asks for it or not (ynnpack_accelerator.cc declines when the option is off): what shows YNNPACK ran
# is its per-op lines (tflite/delegates/ynnpack/*.cc, the tensors it hands back) and its partitions.
LITERT_SIDE_LINE_PATTERNS = (
    re.compile(r"Choose backend: \w+"),
    re.compile(r"^max_tokens: \d+"),
    re.compile(r"^enable_ynnpack: \w+"),
    re.compile(r"RegisterAccelerator: ptr=\w+, name=.+"),
    re.compile(r"Dynamically loaded GPU accelerator\(\S+\) registered\."),
    re.compile(r"Statically linked GPU accelerator registered\."),
    # WebGPU's choice among the adapters (Windows: "Selected adapter: NVIDIA GeForce RTX 5080 Laptop GPU,
    # arch=blackwell, vendor=nvidia, backend=Direct3D 12, adapterType=Discrete GPU")
    re.compile(r"Selected adapter: .+"),
    re.compile(r"[XY]NNPACK CPU accelerator registered\."),
)
RE_YNNPACK_OP = re.compile(r"^(?:ERROR|INFO|WARNING|VERBOSE): (?:\S+/)?delegates/ynnpack/\S+?\.cc(?::\d+)?:?(?=\s|$)")
RE_DELEGATION = re.compile(
    r"^(?:VERBOSE|INFO): Replacing [1-9]\d* out of [1-9]\d* node\(s\) with delegate \((\S+)\) node, "
    r"yielding [1-9]\d* partitions? for subgraph \d+(?: \([^()]*\))?\.?$")
RE_SIDE_DELEGATE = re.compile(r"with delegate \((\S+)\) node.*\((?:prefill\w*|decode\w*)\)")
CPU_DELEGATES = ("TfLiteXNNPackDelegate", "YNNPackDelegate")


def _litert_evidence(text):
    """(distinct lines for backendRegistered, YNNPACK line counts, CPU kernels) of one launch. The whole output is
    read: the engine compiles some signatures only when a prefill first needs them, in a later iteration too. The
    lines' own form keeps a prompt or reply out."""
    out, compiling, xnnpack = [], False, False
    counts = {"ops": 0, "partitions": 0}
    for line in text.split("===ENGINE_OUTPUT===", 1)[-1].splitlines():
        if RE_YNNPACK_OP.match(line):
            compiling = True
            counts["ops"] += 1
            continue
        delegation = RE_DELEGATION.match(line)
        if delegation:
            compiling = True
            if delegation[1] == "YNNPackDelegate":
                counts["partitions"] += 1
            elif delegation[1] == "TfLiteXNNPackDelegate":
                xnnpack = True
            signature = line.split(": ", 1)[1]
            if RE_SIDE_DELEGATE.search(signature) and signature not in out:
                out.append(signature)
            continue
        for rx in LITERT_SIDE_LINE_PATTERNS:
            m = rx.search(line)
            if m:
                if compiling and m.group(0).startswith("enable_ynnpack: "):
                    break
                found = re.sub(r"\b0x[0-9a-fA-F]+\b", "<addr>", re.sub(r"\s+", " ", m.group(0).strip()))
                # Windows prints a pointer without its 0x
                found = re.sub(r"\bptr=[0-9A-Fa-f]+", "ptr=<addr>", found)
                if found not in out:
                    out.append(found)
                break
    kernels = "ynnpack" if counts["partitions"] else "xnnpack" if xnnpack else "unknown"
    return out, counts, kernels


def litert_side_lines(text):
    """Distinct settings, accelerator and signature lines in engine order, addresses as <addr>."""
    return _litert_evidence(text)[0]


# Where a LiteRT-LM GPU launch's GPU accelerator came from (2026-11-03): the engine's own
# registration line (gpu_registry.cc). The forms on the Galaxy S26:
#   INFO: [gpu_registry.cc:121] Statically linked GPU accelerator registered.        (v0.19.0, 2026-11-02)
#   INFO: [gpu_registry.cc:138] Dynamically loaded GPU accelerator(libLiteRtGpuAccelerator.so) registered.
#                                (main@b7c40ea81 2026-10-20, v0.18.0 2026-10-26, v0.19.0-pregpu 2026-11-03)
# The Android engines here are android/bin builds of android/scripts/build_litert_lm_main.sh: a
# statically linked accelerator is the one bazel compiled from the open-source tree (its default
# since 2026-10-23; GPU prefill 0.3-0.6x of Google's on the same phone and file), a dynamically
# loaded libLiteRtGpuAccelerator.so is the tag's
# prebuilt/android_arm64 file (Google's build; the witness checks its sha against the pins entry's
# so_files). Google's PyPI wheel prints the static line too: the value names this harness's builds,
# not what the line means everywhere.
#   INFO: [gpu_registry.cc:146] Dynamically loaded GPU accelerator(libLiteRtClGlAccelerator.so) registered.
#                                (v0.20.0-pregpu: the v0.20.0 tag ships no prebuilt GPU accelerator; its
#                                litertlm-android AAR depends on com.google.ai.edge.litert:litert-gpu:2.4.0, whose
#                                libLiteRtClGlAccelerator.so is the build's, android/scripts/build_litert_lm_main.sh
#                                LITERTLM_GPU_ACCELERATOR_SO; the witness checks it as it checks the other file)
GPU_ACCELERATOR_PREBUILT = "prebuilt-dynamic"
GPU_ACCELERATOR_FILE = "libLiteRtGpuAccelerator.so"
GPU_ACCELERATOR_FILES = (GPU_ACCELERATOR_FILE, "libLiteRtClGlAccelerator.so")
GPU_ACCELERATOR_LINES = (
    ("prebuilt-dynamic", re.compile(r"Dynamically loaded GPU accelerator\((\S+)\) registered")),
    ("static-source", re.compile(r"Statically linked GPU accelerator registered")),
)


def litert_gpu_accelerator(text):
    """(conditions.gpuAccelerator, conditions.gpuAcceleratorLine) of a LiteRT-LM GPU launch from its
    engine output: "prebuilt-dynamic" with the line that dynamically loaded libLiteRtGpuAccelerator.so
    or libLiteRtClGlAccelerator.so (GPU_ACCELERATOR_FILES: the Google-built files the builds here put
    beside the tools), "static-source" with the Statically linked line, else "unknown": neither line (no log, another
    log level, a build that prints neither, a load that failed), both, or another file loaded. The
    line is the first one found, blanks folded (both lines joined by " | "; None when there is none)."""
    found = {}
    for line in (text or "").split("===ENGINE_OUTPUT===", 1)[-1].splitlines():
        for value, rx in GPU_ACCELERATOR_LINES:
            m = rx.search(line)
            if m and value not in found:
                found[value] = (re.sub(r"\s+", " ", line.strip()), m.groups()[0] if m.groups() else None)
    if len(found) != 1:
        return "unknown", " | ".join(line for line, _ in found.values()) or None
    (value, (line, loaded)), = found.items()
    if value == GPU_ACCELERATOR_PREBUILT and loaded not in GPU_ACCELERATOR_FILES:
        return "unknown", line
    return value, line


GPU_GRAPH = re.compile(r"Initializing \w+-based API from serialized data")  # once for every graph the engine sets up on the GPU
GPU_GRAPH_CACHED = "Initialized InferenceContext from serialized data"       # after it, where that graph came ready from the cache


def litert_gpu_programs(text):
    """conditions.gpuPrograms of a LiteRT-LM launch on a phone's GPU, from its engine output: did it compile the GPU programs of the
    model's graphs, or did it take them from the cache file that an earlier launch had written?
    {"state": "compiled" (every graph), "cache" (every graph from the file) or "partly", "graphs": how many graphs the engine set
    up on the GPU, "fromCache": how many of them came from the file}; None where the log does not say (a build or a log level without
    these lines, a launch that ended before them). GPU_GRAPH alone says nothing of the cache, although it speaks of serialized
    data: a launch that compiles prints it too. metrics.firstEver, the first launch of a model, does not say it either."""
    out = (text or "").split("===ENGINE_OUTPUT===", 1)[-1]
    graphs, cached = len(GPU_GRAPH.findall(out)), out.count(GPU_GRAPH_CACHED)
    if not graphs or cached > graphs:
        return None
    return {"state": "compiled" if not cached else "cache" if cached == graphs else "partly", "graphs": graphs, "fromCache": cached}


def ynnpack_counts(text):
    """Counts of YNNPACK per-op lines and lines reporting positive partitions."""
    return _litert_evidence(text)[1]


def ynnpack_mode(lines):
    """The engine's own echo of its YNNPACK setting ("enable_ynnpack: <value>" among litert_side_lines): "0" /
    "1" up to LiteRT-LM v0.20, "auto" / "true" / "false" from v0.21.0, None when it printed none. auto is
    v0.21.0's default: the engine takes YNNPACK by itself for some models (not Gemma, not on iOS, and only a
    model with SDPA ops and no fused SDPA cache update), so a launch without the flag can run on it."""
    for ln in lines:
        if ln.startswith("enable_ynnpack: "):
            return ln.split(": ", 1)[1]
    return None


def litert_backend_conditions(text, backend, ynnpack, side=True):
    """Keep the flag passed, the engine echo and the delegate evidence separate."""
    lines, counts, kernels = _litert_evidence(text)
    check = side or ynnpack is not None
    cond = {"backendRegistered": lines} if check else {}
    if backend == "cpu":
        cond.update(ynnpackMode=ynnpack_mode(lines), ynnpackLines=counts, cpuKernels=kernels,
                    ynnpackRequested={None: "default", True: "on", False: "off"}[ynnpack])
        if check:
            cond["enableYnnpack"] = ynnpack is True
    if check:
        off = litert_side_off_device(lines, backend, ynnpack is True, counts, explicit_off=ynnpack is False)
        if off:
            cond["backendOffReason"] = off
    return cond


def litert_side_off_device(lines, backend, ynnpack, counts, *, explicit_off=False):
    """Why a LiteRT-LM cpu / gpu side-build launch did not run where its arm says, or None. Read on
    positive evidence only (litert_lm_main short-chat launches print neither the backend choice nor
    the delegation on v0.18.0, so an absent line flags nothing): another backend chosen; on gpu, a
    model signature taken by a CPU delegate. CPU overrides must match YNNPACK's lines.
    Without a flag only an auto echo permits those lines."""
    chose = [ln.split(": ", 1)[1] for ln in lines if ln.startswith("Choose backend: ")]
    if chose and chose[-1] != backend:
        return f"chose backend {chose[-1]}"
    if backend == "gpu":
        # the embedding-lookup subgraphs (decode_embedder, prefill_per_layer_embedder_<n>: a table
        # gather and a few casts) run on the CPU delegate by design in every GPU export; only the
        # decoder's signatures say where the model ran (2026-12-09: an own Gemma 4 E2B export whose
        # decoder took LITERT_CL in full was flagged by its per-layer embedder)
        cpu = sorted({m.group(1) for ln in lines for m in [RE_SIDE_DELEGATE.search(ln)]
                      if m and m.group(1) in CPU_DELEGATES and "embedder" not in ln})
        return f"a signature on {', '.join(cpu)}" if cpu else None
    seen = counts["ops"] + counts["partitions"]
    if ynnpack and not seen:
        return "no YNNPACK line"
    if explicit_off and seen:
        return f"{seen} YNNPACK lines with --enable_ynnpack=false"
    if not ynnpack and seen and ynnpack_mode(lines) != "auto":
        return f"{seen} YNNPACK lines without --enable_ynnpack"
    return None


def litert_npu_registered(lines):
    """Did this LiteRT-LM launch run on the NPU? It chose the npu backend, LiteRT registered
    its NPU accelerator, and the dispatch delegate took at least one of the model's subgraphs
    (an NPU that registers while the model runs on XNNPACK — a bundle with nothing compiled
    for this NPU — shows no DispatchDelegate line; the Intel dispatch on Windows logs the device
    its partition took instead). Anything less is a launch that may have run elsewhere."""
    return ("Choose backend: npu" in lines
            and any(ln.endswith("name=NpuAccelerator") or ln == "NPU accelerator registered." for ln in lines)
            and any("with delegate (DispatchDelegate)" in ln or RE_OPENVINO_ON_NPU.search(ln) for ln in lines))


# the lines a LiteRT-LM launch logs among its printed reply: absl's ("W0000 00:00:1787447197.923067
# 26280 tasks.cc:572] …", on its own line or glued to the end of a streamed token), the
# "=== Source Location Trace: ===" block under one and its file:line entries, LiteRT's and
# TFLite's own ("INFO: […]", "VERBOSE: …"), and the QNN libraries' ("[1] graph_prepare.cc:208::…")
RE_ABSL_LOG = re.compile(r"[IWEF]\d{4} \d\d:\d\d:\d+\.\d+\s+\d+ \S+:\d+\] .*$")
RE_LITERT_LOG_LINE = re.compile(
    r"^(?:(?:INFO|WARNING|ERROR|VERBOSE|DEBUG): .*"
    r"|=== Source Location Trace: ===\s*"
    r"|(?:\./|external/)\S+:\d+\s*"
    r"|\[\d+\] (?:\S+\.(?:cc|cpp|h):\d+:|Qnn\w* <\w>).*)$")


def litert_reply(text):
    """The reply a litert_lm_advanced_main single-turn launch printed, for the text check (a
    LiteRT-LM side build's prompt launch: --benchmark with the real prompt, --async=false, so
    the reply comes in one piece after the engine's logs): the output after its "Running
    single-turn conversation" log line up to "BenchmarkInfo:" (or the end, when that never
    came), with the log lines taken out (RE_ABSL_LOG, RE_LITERT_LOG_LINE), from "[thought]"
    on when the reply has a thinking channel. Reasoning and answer both stay, as printed. ""
    when nothing was printed."""
    out = text.split("===ENGINE_OUTPUT===", 1)[-1]
    start = re.search(r"^.* Running single-turn conversation\s*$", out, re.M)
    if not start:
        return ""
    out = out[start.end():]
    stop = RE_BENCHMARK_INFO.search(out)
    out = out[:stop.start()] if stop else out
    # The echo can span several lines and omits the thought markers.
    out = RE_CAPTURED_OUTPUT.split(out, maxsplit=1)[0]
    kept = []
    for line in out.splitlines():
        if RE_LITERT_LOG_LINE.match(line):
            continue
        cut = RE_ABSL_LOG.sub("", line)
        if cut or not RE_ABSL_LOG.search(line):
            kept.append(cut)
    value = "\n".join(kept)
    if "[thought]" in value:
        value = value[value.index("[thought]"):]
    return value.strip() if value.strip() else value


def litert_replies(text):
    """litert_reply of every pass of a launch, in order."""
    out = text.split("===ENGINE_OUTPUT===", 1)[-1]
    starts = [m.start() for m in re.finditer(r"(?m)^.* Running single-turn conversation\s*$", out)]
    return [litert_reply(out[a:b]) for a, b in zip(starts, starts[1:] + [len(out)])]


# the log time of a line, epoch seconds: "I0000 00:00:1797973908.893924   31686 litert_lm_lib.cc:1612] …"
RE_LITERT_PASS_START = re.compile(r"(?m)^[IWEF]\d{4} \d\d:\d\d:(\d+\.\d+) .*\] Running single-turn conversation\s*$")
RE_LITERT_PASS_END = re.compile(r"(?m)^[IWEF]\d{4} \d\d:\d\d:(\d+\.\d+) .*\] BenchmarkInfo:\s*$")
RE_LITERT_INIT = re.compile(r"(?m)^\s*- Init Total: ([\d.]+) ms")


def litert_pass_times(text):
    """[(start, end)] of a launch's passes, epoch seconds from the engine's own log lines; None for a time its log does not
    carry (before v0.18.0 the end). A pass lies between its conversation's start and its BenchmarkInfo; the rest
    --sleep_between_iterations asks for comes after that and before the next start."""
    out = cut_aggregated(text)
    starts = list(RE_LITERT_PASS_START.finditer(out))
    times = []
    for m, after in zip(starts, starts[1:] + [None]):
        end = RE_LITERT_PASS_END.search(out, m.end(), after.start() if after else len(out))
        times.append((float(m[1]), float(end[1]) if end else None))
    return times


RE_LITERT_ENGINE_START = re.compile(r"(?m)^[IWEF]\d{4} \d\d:\d\d:(\d+\.\d+) .*\] Creating engine\s*$")
RE_LITERT_FIRST_TOKEN = re.compile(r"(?m)^\s*Init to first token: ([\d.]+) s")


def litert_first_token_at(text):
    """When a launch's first pass had its first token, epoch seconds: the time the engine began to load, and its own clock from
    there to that token ("Init to first token", from v0.21.0 on, in steps of 10 ms). None for a log without either."""
    start, first = RE_LITERT_ENGINE_START.search(text), RE_LITERT_FIRST_TOKEN.search(text)
    return float(start[1]) + float(first[1]) if start and first else None


def litert_load_seconds(text):
    """Seconds LiteRT-LM took to load the model and build the engine (its "Init Total"), or None."""
    m = RE_LITERT_INIT.search(text)
    return float(m[1]) / 1000 if m else None


# a llama.cpp log line as -lv 4 prints it: "<m>.<s>.<ms>.<us> <I|W|D|E> " and the message
RE_LLAMA_LOG = re.compile(r"\d+\.\d+\.\d+\.\d+ [IWDE] .*$")


def llama_cli_reply(text, prompt=None):
    """The reply a llama-cli single-turn launch printed, for the text check: after its echo
    of the prompt ("> <prompt>", or the first 500 bytes and " ... (truncated)" — b11469
    tools/cli/cli-ui.h) up to the "[ Prompt: … ]" line, with the log lines a -lv 4 launch
    interleaves taken out (a whole log line goes; one glued to the end of a reply line is cut
    off it). Reasoning and answer both stay, as printed. "" when nothing follows the echo."""
    out = text.split("===ENGINE_OUTPUT===", 1)[-1]
    stop = RE_LLAMA_BRACKET.search(out)
    out = out[:stop.start()] if stop else out
    start = -1
    if prompt:
        raw = prompt.encode()
        shown = prompt if len(raw) <= 500 else raw[:500].decode(errors="ignore") + " ... (truncated)"
        at = out.find("> " + shown)
        if at >= 0:
            start = at + len("> " + shown)
    if start < 0:
        echo = re.search(r"(?m)^> .*$", out)
        start = echo.end() if echo else len(out)
    kept = []
    for line in out[start:].splitlines():
        cut = RE_LLAMA_LOG.sub("", line)
        if cut or not RE_LLAMA_LOG.search(line):
            kept.append(cut)
    value = "\n".join(kept)
    return value.strip() if value.strip() else value


# ---------------------------------------------------------------- ExecuTorch
# The ExecuTorch arm (docs/executorch-arm-v1.md): an own export of each model with the
# ExecuTorch tag's own exporter, run by the tag's own C++ runner for its model family —
# llama_main (examples/models/llama) for Qwen 3, gemma4_e2e_runner (examples/models/gemma4)
# for Gemma 4 — on Android (android/bench/run_cell.py) and on the Mac
# (scripts/executorch_mac.py). Both writers read the runners' consoles and the staged
# inputs here; executorch_inputs is the one function of this module that reads files.
#   llama_main: stdout = the prompt echo, the generated text, "\n" and one
#     "PyTorchObserver {json}" line (extension/llm/runner/stats.h print_report)
#   gemma4_e2e_runner: stdout = the generated text and "\n"; stderr ends with its
#     "=== Gemma 4 Performance Report ===" (runner/gemma4_stats.h report())
#   stderr also holds ET_LOG lines when the build logs (the Android builds do; the Mac
#   stock Release build compiles them out).

EXECUTORCH_STATS_PREFIX = "PyTorchObserver "
GEMMA4_REPORT_HEAD = "=== Gemma 4 Performance Report ==="
# provenance.definitions of every executorch record, verbatim, per runner
EXECUTORCH_DEFINITIONS = {
    "llama_main": (
        "prefill tok/s = prompt_tokens / (prompt_eval_end_ms - inference_start_ms) * 1000. The window "
        "opens before the runner tokenizes the prompt (TextLLMRunner::generate sets inference_start_ms, "
        "then encodes), so prefill includes tokenization.\n"
        "TTFT ms = first_token_ms - inference_start_ms = the same window (first_token_ms is taken when "
        "prefill returns, before the first token is decoded to text).\n"
        "decode tok/s = generated_tokens / (inference_end_ms - prompt_eval_end_ms) * 1000, "
        "generated_tokens = tokens of the decode loop; the reply has one more token, the one prefill "
        "sampled.\n"
        "cold = one generation in a fresh llama_main process (no --warmup). warm = llama_main --warmup: "
        "one unmeasured generation of the same prompt and max_new_tokens in the same process, stats and "
        "KV position reset, the second generation measured.\n"
        "Clock: integer milliseconds (extension/llm/runner/util.h time_in_ms)."),
    "gemma4_e2e_runner": (
        "prefill tok/s = prompt tokens / prefill ms * 1000, prefill = the one text_decoder forward over "
        "the prompt (Gemma4Runner::generate_text opens the window after it has tokenized the prompt, so "
        "prefill excludes tokenization).\n"
        "TTFT ms = the same prefill window (Gemma4Stats::time_to_first_token_ms, text only).\n"
        "decode tok/s = generated tokens / generation ms * 1000, generation = from after the first token "
        "is sampled from the prefill logits to the end of the decode loop (Gemma4Runner::decode_loop); "
        "generated tokens = every token of the reply, the prefill-sampled one included, so the window "
        "holds one forward pass fewer than the count.\n"
        "cold = one generation in a fresh gemma4_e2e_runner process; the runner has no warmup option, so "
        "there is no warm regime.\n"
        "Clock: std::chrono::steady_clock; the report prints ms with one decimal under 1 s and seconds "
        "with two decimals from 1 s on (10 ms resolution)."),
    "et_native_bench": (
        "native-benchmark-<P>x<D> row (scripts/executorch/native_bench/et_native_bench.cpp over the tag's "
        "runner components, the ones llama_main builds): P token ids, no text, in one TextPrefiller::prefill "
        "call, the first token sampled from its logits (greedy), then D - 1 decode steps with ignore_eos.\n"
        "prefill tok/s = prompt_tokens / (prompt_eval_end_ms - inference_start_ms) * 1000: the prefill call "
        "and the first token's sampling; no tokenization (there is no text).\n"
        "TTFT ms = first_token_ms - inference_start_ms = the same window.\n"
        "decode tok/s = the stats line's generated_tokens (the decode loop's D - 1 steps) / "
        "(inference_end_ms - prompt_eval_end_ms) * 1000, as llama_main's; generatedTokenCount = D, the "
        "prefill-sampled token included (nativeBenchmark: sampledFromPrefill 1 + decodeForwardSteps D - 1).\n"
        "cold = one generation in a fresh et_native_bench process (no warmup). warm (conditions.regime) = et_native_warm "
        "--warmup (scripts/executorch/native_bench, the same source): the same prefill and the same number of steps once before, in the same process, from position 0 again.\n"
        "Clock: integer milliseconds (extension/llm/runner/util.h time_in_ms)."),
}
# cells recipe= alias -> the record's model.quantization label (quant-label-rule), the runner
# of its model family and the recipe.json facts the label states: executorch_inputs refuses an
# artifact whose recipe.json says otherwise. A model whose export is not established has no alias.
EXECUTORCH_RECIPES = {
    # export_llm with examples/models/qwen3/config/qwen3_xnnpack_q8da4w.yaml, unchanged: no
    # group_size in the yaml = v1.5.1 quantize.py's 128 (export log block_size=(1, 128)),
    # use_hqq on, every Linear incl. the output projection, embedding_quantize 8,0
    "et1.5.1-xnnpack-8da4w-g128-emb8": {
        "runner": "llama_main", "executorch": "1.5.1",
        "label": ("8da4w: int8 dynamic per-token asymmetric activations x int4 symmetric weights, "
                  "group 128, HQQ scale-only (every Linear incl. lm_head); embedding int8 per-row "
                  "(embedding_byte); fp32 compute and KV cache; own export, ExecuTorch 1.5.1"),
        "yaml": {"qmode": "8da4w", "embedding_quantize": "8,0", "group_size": None,
                 "dtype_override": "fp32"},
    },
    # the same yaml at the bits of the other runtimes' 4-bit files: group_size 32 and embedding_quantize 4,32
    "et1.5.1-xnnpack-8da4w-g32-emb4": {
        "runner": "llama_main", "executorch": "1.5.1",
        "label": ("8da4w: int8 dynamic per-token asymmetric activations x int4 symmetric weights, "
                  "group 32, HQQ scale-only (every Linear incl. lm_head); embedding int4, group 32; "
                  "fp32 compute and KV cache; own export, ExecuTorch 1.5.1"),
        "yaml": {"qmode": "8da4w", "embedding_quantize": "4,32", "group_size": "32",
                 "dtype_override": "fp32"},
    },
    # examples/models/gemma4/export_gemma4.py --quantize 8da4w+emb8 --no-audio --no-vision:
    # quant_utils.apply_linear_quantization -> extension/llm/export/quantize.py 8da4w =
    # Int8DynamicActivationIntxWeightConfig(int4, PerGroup(128), hqq_scale_only) with
    # skip_incompatible_shapes; apply_embedding_quantization = EmbeddingQuantHandler(8 bit,
    # group None); the exporter's defaults as the recipe.json records them
    "et1.5.1-gemma4-xnnpack-8da4w-g128-emb8": {
        "runner": "gemma4_e2e_runner", "executorch": "1.5.1",
        "label": ("8da4w+emb8 (export_gemma4.py): int8 dynamic activations x int4 weights, group 128, "
                  "HQQ scale-only on the Linear layers (a Linear whose input width is not a multiple "
                  "of 128 stays unquantized); embeddings int8 per-row; fp32 compute and KV cache; "
                  "text decoder only; own export, ExecuTorch 1.5.1"),
        "args": {"quantize": "8da4w+emb8", "no_audio": True, "no_vision": True},
        "defaults": {"group_size": 128, "dtype": "float32", "quantize_kv_cache": False},
    },
    # the Qwen 3 yaml above lowered to another delegate by export_llm overrides
    # (scripts/executorch/export_qwen3.py --set; the recipe.json's export_args are what "args"
    # checks, None = the key is not overridden, the yaml's value stands). export_llama_lib takes
    # the xnnpack branch first, so xnnpack is turned off.
    # MLX: no handler for 8da4w's dynamic activation quantization (that export stops at
    # "Missing out variants: torchao::choose_qparams_affine ..."), so 4w = torchao
    # IntxWeightOnlyConfig int4 symmetric PerGroup(128) (the 4w default is 256), hqq_scale_only,
    # every Linear; the yaml's embedding_quantize 8,0 stays outside the delegate
    "et1.5.1-mlx-4w-g128-emb8": {
        "runner": "llama_main", "executorch": "1.5.1",
        "label": ("4w: int4 symmetric weight-only, group 128, HQQ scale-only (every Linear incl. "
                  "lm_head), fp32 activations; embedding int8 per-row (embedding_byte, outside the "
                  "delegate); fp32 compute and KV cache; MLX delegate; own export, ExecuTorch 1.5.1"),
        "args": {"backend.xnnpack.enabled": False, "backend.mlx.enabled": True,
                 "quantization.qmode": "4w", "quantization.group_size": 128,
                 "quantization.embedding_quantize": None, "model.dtype_override": None},
    },
    # The LFM2 MLX example uses bf16 and groups of 64. The Qwen3 export sets
    # its own BOS and EOS IDs and a context of 2048. The token table stays bf16 in MLX.
    "et1.5.1-mlx-4w-g64-bf16": {
        "runner": "llama_main", "executorch": "1.5.1",
        "label": ("4w: int4 symmetric weight-only, group 64, HQQ scale-only (every Linear incl. "
                  "lm_head); embedding bf16, not quantized, inside the delegate; bf16 compute and KV "
                  "cache; MLX delegate; own export with ExecuTorch's LFM2 recipe (lfm2_mlx_4w.yaml) "
                  "used on Qwen 3, ExecuTorch 1.5.1"),
        "backend": "mlx",
        "config_yaml_path": "examples/models/lfm2/config/lfm2_mlx_4w.yaml",
        "yaml": {"qmode": "4w", "embedding_quantize": None, "group_size": "64",
                 "dtype_override": "bf16"},
    },
    # Vulkan takes the yaml's 8da4w as it is (et_vk.linear_dq8ca_q4gsw in the export log)
    "et1.5.1-vulkan-8da4w-g128-emb8": {
        "runner": "llama_main", "executorch": "1.5.1",
        "label": ("8da4w: int8 dynamic per-token asymmetric activations x int4 symmetric weights, "
                  "group 128, HQQ scale-only (every Linear incl. lm_head); embedding int8 per-row "
                  "(embedding_byte, outside the delegate); fp32 compute and KV cache; Vulkan delegate; "
                  "own export, ExecuTorch 1.5.1"),
        "args": {"backend.xnnpack.enabled": False, "backend.vulkan.enabled": True,
                 "quantization.qmode": None, "quantization.group_size": None,
                 "quantization.embedding_quantize": None, "model.dtype_override": None},
    },
}


def executorch_recipes():
    """EXECUTORCH_RECIPES plus the aliases of BENCH_EXTRA_RECIPES, read at lookup time.

    BENCH_EXTRA_RECIPES names a JSON file {alias: {runner, executorch, label, yaml|args|defaults}}.
    A YAML recipe checks the backend it names and defaults to xnnpack. The file only adds
    aliases. Each entry needs a runner, an executorch version and a label."""
    path = os.environ.get("BENCH_EXTRA_RECIPES")
    if not path:
        return EXECUTORCH_RECIPES
    with open(path) as fh:
        more = json.load(fh)
    merged = dict(EXECUTORCH_RECIPES)
    for alias, entry in more.items():
        if alias.startswith("_"):
            continue
        if alias in EXECUTORCH_RECIPES:
            raise SystemExit(f"BENCH_EXTRA_RECIPES {path}: recipe alias {alias!r} is already in "
                             "parsers.EXECUTORCH_RECIPES (the extra recipes only add aliases)")
        if not (isinstance(entry, dict) and all(isinstance(entry.get(k), str)
                                                for k in ("runner", "executorch", "label"))):
            raise SystemExit(f"BENCH_EXTRA_RECIPES {path}: recipe alias {alias!r} needs runner, "
                             "executorch and label (parsers.EXECUTORCH_RECIPES layout)")
        merged[alias] = entry
    return merged


EXECUTORCH_SAMPLER = "greedy (--temperature 0: argmax)"
# the forced-count harness of native-benchmark-<P>x<D> rows (Qwen 3 exports: llama_main's components)
EXECUTORCH_NATIVE_RUNNER = "et_native_bench"
EXECUTORCH_NATIVE_SAMPLER = "greedy (et_native_bench: argmax, temperature 0)"
RE_ET_NATIVE_WARMUP = re.compile(r"^ET_NATIVE_BENCH_WARMUP prefill_tokens=(\d+) prefill_ms=(\d+) decode_steps=(\d+) decode_ms=(\d+)$", re.M)
RE_ET_NATIVE = re.compile(r"^ET_NATIVE_BENCH_(OK|COUNT_MISMATCH) (.*)$", re.M)
RE_ET_THREADS = re.compile(r"(?:Resetting threadpool with num threads =|Setting threadpool to) (\d+)")
RE_ET_METADATA = re.compile(r"Metadata: (\w+) = (-?\d+)")
RE_ET_RSS = re.compile(r"RSS after (loading model|prompt prefill|finishing text generation): ([\d.]+) MiB")
RE_ET_MAX_NEW = re.compile(r"Max new tokens resolved: (\d+), given pos_ (\d+), "
                           r"num_prompt_tokens (\d+), max_context_len (\d+)")
RE_ET_REACHED = re.compile(r"Max new tokens (\d+) reached!")
RE_ET_ERROR = re.compile(r"^E \d\d:\d\d:\d\d\.\d+ executorch:.*$", re.M)
ET_RSS_KEYS = {"loading model": "rssAfterLoadMiB", "prompt prefill": "rssAfterPrefillMiB",
               "finishing text generation": "rssAfterGenerationMiB"}
RE_G4_LINE = re.compile(r"^\s+(Model load|Prefill|Generation|TTFT|Total):\s+([\d.]+) (ms|s)"
                        r"(?: \((\d+) tokens, ([\d.]+) tok/s\))?\s*$", re.M)
RE_G4_MEMORY = re.compile(r"^\s+Memory \((load|peak)\):\s+([\d.]+) MB\s*$", re.M)
# a report line: two spaces, a label, a colon ("  Prefill:           101.3 ms (20 tokens, 197 tok/s)")
RE_G4_REPORT_LINE = re.compile(r"^  [A-Z][\w ()]*:\s")


def executorch_runner_for(name):
    """The runner of a model family, from a model id or artifact name: llama_main for
    Qwen 3, gemma4_e2e_runner for Gemma 4, None for anything else (no rule = no launch)."""
    low = os.path.basename(name).lower()
    if re.search(r"gemma-?4", low):
        return "gemma4_e2e_runner"
    if re.search(r"qwen3(?:[._][58])?[-_]", low):
        return "llama_main"
    return None


def executorch_recipe_runner(recipe):
    """The runner a recipe.json's exporter feeds: export_gemma4.py -> gemma4_e2e_runner,
    export_llm with a Qwen 3 config -> llama_main, else None."""
    exporter = (recipe.get("exporter") or {}).get("tree_path") or ""
    if exporter.endswith("examples/models/gemma4/export_gemma4.py"):
        return "gemma4_e2e_runner"
    if (str(recipe.get("model_class") or "").startswith("qwen3")
            or str(recipe.get("config_yaml_path") or "").startswith("examples/models/qwen3/")):
        return "llama_main"
    return None


def _yaml_value(cfg, key):
    hit = re.search(rf"^\s*{key}:\s*(.+?)\s*$", cfg, re.M)
    return hit.group(1).strip("'\"") if hit else None


def executorch_recipe_problems(alias, recipe):
    """What makes a staged artifact's recipe.json disagree with the cells' recipe= alias
    (EXECUTORCH_RECIPES) -> [problem, ...]; [] = the label applies. recipe = the
    <stem>.recipe.json dict the export wrote beside the .pte."""
    want = executorch_recipes().get(alias)
    if want is None:
        return [f"recipe alias {alias!r} has no label (parsers.EXECUTORCH_RECIPES, BENCH_EXTRA_RECIPES)"]
    problems = []
    if str(recipe.get("executorch")) != want["executorch"]:
        problems.append(f"recipe.json executorch {recipe.get('executorch')!r} != {want['executorch']!r}")
    runner = executorch_recipe_runner(recipe)
    if runner != want["runner"]:
        problems.append(f"recipe.json feeds runner {runner!r}, the alias names {want['runner']!r}")
    if "yaml" in want:
        cfg = recipe.get("resolved_config_yaml") or recipe.get("config_yaml") or ""
        for key, value in want["yaml"].items():
            if _yaml_value(cfg, key) != value:
                problems.append(f"recipe.json {key} {_yaml_value(cfg, key)!r} != {value!r}")
        backend = want.get("backend", "xnnpack")
        if not re.search(rf"^\s*{backend}:\s*\n\s*enabled:\s*[Tt]rue", cfg, re.M):
            problems.append(f"recipe.json config does not enable the {backend} backend")
    for section in ("args", "defaults"):
        got = recipe.get("export_args" if section == "args" else "exporter_defaults_in_effect") or {}
        for key, value in want.get(section, {}).items():
            if got.get(key) != value:
                problems.append(f"recipe.json {section} {key} {got.get(key)!r} != {value!r}")
    return problems


def executorch_context_tokens(recipe):
    """The KV allocation fixed at export -> (tokens or None, where the recipe.json says it):
    export_llm's export.max_context_length, export_gemma4.py's --max_seq_len."""
    cfg = recipe.get("resolved_config_yaml") or recipe.get("config_yaml") or ""
    value = _yaml_value(cfg, "max_context_length")
    if value and value.isdigit():
        return int(value), "recipe.json export.max_context_length"
    value = (recipe.get("export_args") or {}).get("max_seq_len")
    if isinstance(value, int) and not isinstance(value, bool):
        return value, "recipe.json export_args.max_seq_len"
    return None, "not in recipe.json"


def parse_executorch(stdout, stderr="", prompt=None):
    """llama_main's stdout and stderr -> {"runner", "metrics", "stats", "statsLine", "text",
    "textExtraction", "log", "engineErrors", "flags"}.

    metrics use BenchmarkResult names, recomputed from the stats line's integer-ms
    timestamps (EXECUTORCH_DEFINITIONS); a rate whose window is 0 ms stays absent, as
    the stats line leaves it out. The line's own prefill_token_per_sec /
    decode_token_per_sec only check the recomputation (flag stats-rate-mismatch).
    text = stdout after the echoed prompt, cut before "\nPyTorchObserver "; an echo
    that is not the prompt leaves text None (flag echo-mismatch) — never a guessed cut.
    log = what the runner logged (thread pool size, the .pte metadata, the RSS
    lines: getrusage ru_maxrss on Linux, 0 where unsupported)."""
    out = {"runner": "llama_main", "metrics": {}, "stats": None, "statsLine": None, "text": None,
           "textExtraction": "not checked (no prompt given)", "log": _executorch_log(stderr),
           "engineErrors": RE_ET_ERROR.findall(stderr or ""), "flags": []}
    lines = [ln for ln in stdout.splitlines() if ln.startswith(EXECUTORCH_STATS_PREFIX)]
    if len(lines) != 1:
        out["flags"].append(f"stats-line-count-{len(lines)}")
    if lines:
        out["statsLine"] = lines[-1]
        try:
            out["stats"] = json.loads(lines[-1][len(EXECUTORCH_STATS_PREFIX):])
        except ValueError:
            out["flags"].append("stats-line-unparsable")
    s = out["stats"] or {}

    def num(key):
        v = s.get(key)
        return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None

    m = out["metrics"]
    start, prefill_end, end = num("inference_start_ms"), num("prompt_eval_end_ms"), num("inference_end_ms")
    prompt_tokens, generated = num("prompt_tokens"), num("generated_tokens")
    if prompt_tokens is not None:
        m["promptTokenCount"] = int(prompt_tokens)
    if generated is not None:
        m["generatedTokenCount"] = int(generated)
    if None not in (start, prefill_end, prompt_tokens) and prefill_end - start > 0:
        m["promptTokensPerSecond"] = prompt_tokens / (prefill_end - start) * 1000
    if None not in (prefill_end, end, generated) and end - prefill_end > 0:
        m["decodeTokensPerSecond"] = generated / (end - prefill_end) * 1000
    first = num("first_token_ms")
    if start and first and first >= start:
        m["firstTokenLatencyMS"] = first - start
    load_start, load_end = num("model_load_start_ms"), num("model_load_end_ms")
    if load_start and load_end and load_end >= load_start:
        m["loadTimeSeconds"] = (load_end - load_start) / 1000
    for ours, theirs in (("promptTokensPerSecond", "prefill_token_per_sec"),
                         ("decodeTokensPerSecond", "decode_token_per_sec")):
        reported = num(theirs)
        # the stats line prints 6 significant digits (std::stringstream default)
        if (reported is None) != (ours not in m) or (
                reported is not None and abs(m[ours] - reported) > 1e-5 * max(1.0, abs(reported))):
            out["flags"].append("stats-rate-mismatch")
            break
    if prompt is not None:
        if stdout.startswith(prompt):
            body = stdout[len(prompt):]
            cut = body.rfind("\n" + EXECUTORCH_STATS_PREFIX)
            out["text"] = body[:cut] if cut >= 0 else body
            out["textExtraction"] = "stdout minus the echoed prompt, cut before '\\nPyTorchObserver '"
        else:
            out["textExtraction"] = "FAILED: stdout does not start with the prompt echo"
            out["flags"].append("echo-mismatch")
    return out


def _executorch_log(stderr):
    log = {}
    threads = RE_ET_THREADS.findall(stderr or "")
    if threads:
        log["cpuThreads"] = int(threads[-1])
    for key, value in RE_ET_METADATA.findall(stderr or ""):
        log.setdefault("metadata", {})[key] = int(value)
    for which, value in RE_ET_RSS.findall(stderr or ""):
        log[ET_RSS_KEYS[which]] = float(value)
    resolved = RE_ET_MAX_NEW.findall(stderr or "")
    if resolved:
        log["maxNewTokensResolved"] = int(resolved[-1][0])
    reached = RE_ET_REACHED.findall(stderr or "")
    if reached:
        log["maxNewTokensReached"] = int(reached[-1])
    return log


def parse_et_native_bench(stdout, stderr, want_prefill, want_decode, warm=False):
    """et_native_bench's stdout and stderr (a native-benchmark-<P>x<D> launch) -> parse_executorch's
    dict (runner et_native_bench, the stats line's metrics, the log) plus "native": the counts its
    ET_NATIVE_BENCH line states. generatedTokenCount becomes D's count (the prefill-sampled token +
    the decode loop's steps); the decode rate stays the stats line's (the loop's steps over its window).
    flags add native-count-line-missing, prompt-token-count-mismatch (the call's tokens or the stats
    line's prompt_tokens != P), decode-token-count-mismatch (the tokens after the prompt != D, or the
    loop's steps != D - 1) and prefill-not-one-forward (the export chunked or stepped the prefill).
    warm = a launch with --warmup: "warmup" = the pass before the timed one, and without its line the launch is flagged
    warmup-iteration-missing."""
    out = parse_executorch(stdout, stderr)
    out["runner"] = EXECUTORCH_NATIVE_RUNNER
    out["textExtraction"] = "none: a native-benchmark row prints no text (token ids in, counts out)"
    lines = RE_ET_NATIVE.findall(stdout or "")
    flags, m = out["flags"], out["metrics"]
    if len(lines) != 1:
        flags.append("native-count-line-missing" if not lines else f"native-count-line-count-{len(lines)}")
    native = {}
    if lines:
        verdict, rest = lines[-1]
        for key, value in re.findall(r"(\w+)=(\S+)", rest):
            native[key] = int(value) if re.fullmatch(r"-?\d+", value) else value
        native["verdict"] = verdict
        out["nativeLine"] = f"ET_NATIVE_BENCH_{verdict} {rest}"
    out["native"] = native
    before = RE_ET_NATIVE_WARMUP.findall(stdout or "")
    out["warm"] = warm
    markers = (stdout or "").count("ET_NATIVE_BENCH_WARMUP")
    if (warm and markers == len(before) == 1 and lines
            and stdout.index("ET_NATIVE_BENCH_WARMUP") < stdout.index(out["nativeLine"])):
        p_n, p_ms, d_n, d_ms = map(int, before[0])
        if (p_n, d_n) == (want_prefill, want_decode - 1) and p_ms and d_ms:
            out["warmup"] = {"promptTokenCount": p_n, "promptTokensPerSecond": p_n / p_ms * 1000,
                             "generatedTokenCount": d_n + 1, "decodeTokensPerSecond": d_n / d_ms * 1000}
    if warm and "warmup" not in out:
        flags.append("warmup-mismatch" if markers else "warmup-iteration-missing")
    elif markers and not warm:
        flags.append("warmup-iteration-not-asked-for")
    stats_prompt = m.get("promptTokenCount")
    if native.get("prefill_tokens") != want_prefill or (stats_prompt is not None and stats_prompt != want_prefill):
        flags.append("prompt-token-count-mismatch")
    steps = (out["stats"] or {}).get("generated_tokens")
    if native.get("generated_tokens") != want_decode or native.get("decode_forward_steps") != want_decode - 1 \
            or (steps is not None and steps != want_decode - 1):
        flags.append("decode-token-count-mismatch")
    if native and native.get("prefill_forwards") != 1:
        flags.append("prefill-not-one-forward")
    if "generated_tokens" in native:
        m["generatedTokenCount"] = native["generated_tokens"]
    return out


def parse_gemma4_runner(stdout, stderr=""):
    """gemma4_e2e_runner's stdout and stderr -> the dict parse_executorch returns, from its
    "=== Gemma 4 Performance Report ===" (statsReport, verbatim) instead of a stats line.

    The report prints rounded times (ms with one decimal under 1 s, else seconds with two)
    and rates with none: metrics are the counts over the printed times, and a printed rate
    outside what the rounding allows flags stats-rate-mismatch. text = stdout minus the
    newline the runner ends it with (no prompt echo)."""
    out = {"runner": "gemma4_e2e_runner", "metrics": {}, "stats": {}, "statsReport": None,
           "text": stdout[:-1] if stdout.endswith("\n") else stdout,
           "textExtraction": "stdout minus the final newline (std::endl after the token stream)",
           "log": _executorch_log(stderr), "engineErrors": RE_ET_ERROR.findall(stderr or ""),
           "flags": []}
    at = (stderr or "").rfind(GEMMA4_REPORT_HEAD)
    if at < 0:
        out["flags"].append("stats-report-missing")
        return out
    block = [GEMMA4_REPORT_HEAD]
    for line in stderr[at + len(GEMMA4_REPORT_HEAD):].split("\n")[1:]:
        if not RE_G4_REPORT_LINE.match(line):
            break
        block.append(line)
    out["statsReport"] = "\n".join(block)
    report = "\n".join(block[1:])
    stats = out["stats"]
    for name, value, unit, tokens, rate in RE_G4_LINE.findall(report):
        key = name.lower().replace(" ", "_")
        stats[key + "_ms"] = float(value) * (1000 if unit == "s" else 1)
        stats[key + "_resolution_ms"] = 10.0 if unit == "s" else 0.1
        if tokens:
            stats[key + "_tokens"] = int(tokens)
            stats[key + "_tok_per_s_printed"] = float(rate)
    for which, value in RE_G4_MEMORY.findall(report):
        stats[f"memory_{which}_mb"] = float(value)
    m = out["metrics"]
    for phase, count_key, rate_key in (("prefill", "promptTokenCount", "promptTokensPerSecond"),
                                       ("generation", "generatedTokenCount", "decodeTokensPerSecond")):
        tokens, ms = stats.get(phase + "_tokens"), stats.get(phase + "_ms")
        if tokens is None or not ms:
            continue
        m[count_key] = tokens
        m[rate_key] = tokens / ms * 1000
        half = stats[phase + "_resolution_ms"] / 2
        low, high = tokens / (ms + half) * 1000, tokens / max(ms - half, 1e-9) * 1000
        printed = stats[phase + "_tok_per_s_printed"]
        if not (low - 0.5 <= printed <= high + 0.5):
            out["flags"].append("stats-rate-mismatch")
    if "ttft_ms" in stats:
        m["firstTokenLatencyMS"] = stats["ttft_ms"]
    if "model_load_ms" in stats:
        m["loadTimeSeconds"] = stats["model_load_ms"] / 1000
    if "promptTokenCount" not in m or "generatedTokenCount" not in m:
        out["flags"].append("stats-report-incomplete")
    return out


# The program that makes several passes over the library of a maker's one-pass program (android/executorch/); its output between
# two ET_PASS lines is that of the maker's program, so the same function reads each pass. et_native_warm: a warm-up pass before
# the timed one of the 1,024 / 256 row (regime warm).
EXECUTORCH_PASS_PROGRAMS = {"llama_main": "et_llama_passes", "gemma4_e2e_runner": "et_gemma4_passes",
                            EXECUTORCH_NATIVE_RUNNER: "et_native_warm"}


def _pass_definitions(runner, program):
    """Keep the library's rate definitions. The pass program controls the reset and reports its own times."""
    rates, clock = EXECUTORCH_DEFINITIONS[runner].split("cold = ", 1)
    if runner == "gemma4_e2e_runner":
        clock = f"Clock: std::chrono::steady_clock; {program} prints the library's times unrounded, and those are taken."
    else:
        clock = clock.splitlines()[-1]
    return (rates + f"cold = pass 1 of an {program} process, the first after the model is loaded. warm = a later pass of "
            "that process: the whole prompt again on the loaded model, from an empty cache (android/executorch/passes.h). Every pass "
            "is measured.\nquestionToFirstTokenMS = from the generate call to the first token, the prompt's tokenization included.\n" + clock)


EXECUTORCH_DEFINITIONS.update({program: _pass_definitions(runner, program)
                              for runner, program in EXECUTORCH_PASS_PROGRAMS.items() if runner != EXECUTORCH_NATIVE_RUNNER})


def native_program(regime):
    return EXECUTORCH_PASS_PROGRAMS[EXECUTORCH_NATIVE_RUNNER] if regime == "warm" else EXECUTORCH_NATIVE_RUNNER


RE_ET_PASS = re.compile(r"^ET_PASS (.*)\n", re.M)
RE_ET_PASS_END = re.compile(r"^ET_PASS_END (.*)$", re.M)
RE_ET_PASSES_END = re.compile(r"^ET_PASSES_END ", re.M)


def _executorch_blocks(stream):
    """One output stream of a several-pass program -> (what stands before pass 1, [(ET_PASS's values, the pass's output,
    ET_PASS_END's values or None: the pass did not end)])."""
    marks = list(RE_ET_PASS.finditer(stream))
    blocks = []
    for n, mark in enumerate(marks):
        text = stream[mark.end():marks[n + 1].start() if n + 1 < len(marks) else len(stream)]
        end = RE_ET_PASS_END.search(text)
        blocks.append((_key_values(mark.group(1)), text[:end.start()] if end else text,
                       _key_values(end.group(1)) if end else None))
    return stream[:marks[0].start()] if marks else stream, blocks


def parse_executorch_passes(stdout, stderr, runner, prompt=None, logged=True):
    """stdout and stderr of et_llama_passes or et_gemma4_passes with --passes N (N > 1); runner = the maker's program it stands
    for -> (passes, launch), as parse_ortgenai_passes. Each pass has "parsed": parse_executorch's or parse_gemma4_runner's dict
    of its own part of the two streams (the log before pass 1, threads and metadata, belongs to every pass), and metrics from it;
    et_gemma4_passes prints its times unrounded and those are taken. A pass's flags: not-from-an-empty-cache (the library's
    log: the positions filled after the prompt are not the prompt's tokens), empty-cache-witness-missing (no such line; not asked
    for with logged=False, a build without the library's log, as the Mac's release build)."""
    _, said = _executorch_blocks(stdout)
    before, log_blocks = _executorch_blocks(stderr)
    launch = {"startedAt": said[0][0].get("process_started_at") if said else None, "readyAt": None, "firstWordAt": None,
              "why": "ok" if RE_ET_PASSES_END.search(stdout) else "the launch was cut"}
    passes = []
    for n, (_, text, end) in enumerate(said):
        log = before + (log_blocks[n][1] if n < len(log_blocks) else "")
        parsed = parse_executorch(text, log, prompt) if runner == "llama_main" else parse_gemma4_runner(text, log)
        metrics, flags = dict(parsed["metrics"]), []
        times = end or {}
        if runner == "llama_main" and logged:
            filled = RE_ET_MAX_NEW.findall(log)
            if not filled:
                flags.append("empty-cache-witness-missing")
            elif filled[-1][1] != filled[-1][2]:
                flags.append("not-from-an-empty-cache")
        for rate, tokens, ms in (("promptTokensPerSecond", "prompt_tokens", "prefill_ms"),
                                 ("decodeTokensPerSecond", "generated_tokens", "generation_ms")):
            if times.get(ms) and tokens in times:
                metrics[rate] = times[tokens] / times[ms] * 1000
        if times.get("prefill_ms"):
            metrics["firstTokenLatencyMS"] = times["prefill_ms"]
        first = [times.get(k) for k in ("started_at", "first_token_at")]     # the call and the first token, the tokenizer between them
        passes.append({"metrics": metrics, "reply": parsed["text"] or "", "flags": flags + parsed["flags"], "parsed": parsed,
                       "questionToFirstTokenMS": round((first[1] - first[0]) * 1000, 3) if None not in first else None,
                       "startedAt": times.get("started_at"), "firstTokenAt": times.get("first_token_at"),
                       "endedAt": times.get("ended_at")})
    if passes:
        launch["firstWordAt"] = passes[0]["firstTokenAt"]
        load = passes[0]["metrics"].get("loadTimeSeconds")
        launch["readyAt"] = launch["startedAt"] + load if None not in (load, launch["startedAt"]) else None
    return passes, launch


def executorch_two_pass_results(stdout, stderr, runner, prompt, context_tokens, budget, expected=2, logged=True):
    """An et_llama_passes or et_gemma4_passes launch -> (iterations, checks, passes, launch) (_several_pass_results)."""
    passes, launch = parse_executorch_passes(stdout, stderr, runner, prompt, logged)
    return _several_pass_results(passes, launch, stdout, context_tokens, budget, expected)


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def executorch_files(repo_root):
    """The public files that can be staged locally, keyed by their .pte stem."""
    with open(os.path.join(repo_root, "models", "executorch-files.json"), encoding="utf-8") as fh:
        return json.load(fh)


def _executorch_fetch_hint(pte, repo_root):
    name = os.path.basename(pte).removesuffix(".pte")
    try:
        public = name in executorch_files(repo_root)
    except (OSError, ValueError):
        public = False
    if not public:
        return ""
    directory = shlex.quote(os.path.dirname(pte) or ".")
    return f". Stage it with: ET_MODEL_DIR={directory} python3 scripts/executorch/fetch_models.py {shlex.quote(name)}"


def executorch_published_recipe(named, pte_file, facts, tokenizer_file=None):
    """Recipe facts shared by local staging and the cloud week's pinned Qwen 3 files."""
    context = re.search(r"-ctx(\d+)\.pte$", pte_file)
    if not context:
        raise ValueError(f"{pte_file}: its name does not end in -ctx<N>.pte, the allocation of the export")
    config = f"export:\n  max_context_length: {context[1]}\n"
    yaml = facts.get("yaml", {})
    if yaml:
        backend = facts.get("backend", "xnnpack")
        config += f"backend:\n  {backend}:\n    enabled: true\n"
        if yaml.get("dtype_override") is not None:
            config += f"model:\n  dtype_override: {yaml['dtype_override']}\n"
        config += "quantization:\n" + "".join(f"  {key}: {value}\n" for key, value in yaml.items()
                                               if key != "dtype_override" and value is not None)
    where = f"{named['repo']}@{named['revision']}"
    recipe = {"recipeVersion": 1, "ownExport": True, "executorch": facts["executorch"],
              "note": "Recipe facts from the pinned public-file entry and its recipe alias.",
              "config_yaml_path": facts.get("config_yaml_path", "examples/models/qwen3/config/qwen3_xnnpack_q8da4w.yaml"),
              "resolved_config_yaml": config,
              "exporter": {"tree_path": "extension/llm/export/export_llm"},
              "checkpoint": {"hf_repo": named["made_from"]["repo"], "revision": named["made_from"]["revision"]},
              "pte": pte_file, "pte_sha256": named["sha256"], "pte_bytes": named.get("bytes"),
              "tokenizer": {**named["tokenizer"], "file": tokenizer_file or named["tokenizer"]["file"]},
              "published": f"{where}/{named['file']}"}
    if "model_class" in named:
        recipe["model_class"] = named["model_class"]
    return recipe


def executorch_listed(named, pte_file, task, alias):
    """executorch_inputs of a public .pte this computer need not hold: named = its entry in a list's .files.json
    (scripts/model_list.py writes it), which gives the sha256 of the file and of its tokenizer. The recipe is the
    alias's; how the file was made stands beside it on the Hub (HOW_MADE.md). A row with a prompt needs one rendered
    here, so only the native-benchmark rows can run this way."""
    facts, native = executorch_recipes().get(alias), re.fullmatch(r"native-benchmark-(\d+)x(\d+)", task)
    if facts is None:
        raise ValueError(f"recipe alias {alias!r} has no label (parsers.EXECUTORCH_RECIPES, BENCH_EXTRA_RECIPES)")
    if not native or facts["runner"] != "llama_main" or executorch_runner_for(pte_file) != "llama_main":
        raise ValueError(f"{pte_file}: a file named by the list runs native-benchmark rows of Qwen 3 exports only")
    recipe = executorch_published_recipe(named, pte_file, facts)
    context, _ = executorch_context_tokens(recipe)
    return {"pte": pte_file, "pteSha256": recipe["pte_sha256"], "recipePath": named["how"]["file"],
            "recipeSha256": named["how"]["sha256"], "recipe": None, "alias": alias, "label": facts["label"],
            "runner": EXECUTORCH_NATIVE_RUNNER, "tokenizer": recipe["tokenizer"]["file"],
            "tokenizerSha256": recipe["tokenizer"]["sha256"], "prompt": None, "promptSha256": None, "promptText": None,
            "promptManifest": None, "contextTokens": context, "contextSource": "the file's name",
            "native": (int(native[1]), int(native[2])), "hfRepo": recipe["checkpoint"]["hf_repo"],
            "hfRevision": recipe["checkpoint"]["revision"], "exporter": f"{recipe['exporter']['tree_path']} ({named['how']['file']})",
            "published": recipe["published"]}


def executorch_inputs(model_dir, pte_file, task, alias, repo_root):
    """The host-side inputs of one executorch cell, checked: the .pte (cells file=, under
    model_dir unless absolute), its <stem>.recipe.json (the .pte's sha256 and the recipe=
    alias's facts), the tokenizer it names (sha256) and the prompt the runner reads —
    llama_main a prompt rendered once on the host with the model's chat template
    (<stem>.prompts/<task>.chat.txt and prompts.json beside the .pte, written by
    scripts/executorch/make_prompts.py), gemma4_e2e_runner the repository prompt itself
    (prompts/text/<task>.txt; the runner applies its own turn template).
    -> dict; raises ValueError naming what to stage when something is missing or disagrees."""
    pte = os.path.expanduser(pte_file)
    if not os.path.isabs(pte):
        pte = os.path.join(model_dir, pte)
    if not os.path.isfile(pte):
        raise ValueError(f"{pte} is not staged (ET_MODEL_DIR={model_dir}; docs/executorch-arm-v1.md)"
                         + _executorch_fetch_hint(pte, repo_root))
    stem = pte[:-len(".pte")] if pte.endswith(".pte") else pte
    recipe_path = stem + ".recipe.json"
    if not os.path.isfile(recipe_path):
        hint = _executorch_fetch_hint(pte, repo_root)
        raise ValueError(f"{recipe_path} is missing" + (hint or ": the export writes it beside the .pte"))
    with open(recipe_path) as fh:
        recipe = json.load(fh)
    problems = executorch_recipe_problems(alias, recipe)
    if problems:
        raise ValueError(f"{os.path.basename(recipe_path)} vs recipe={alias}: " + "; ".join(problems))
    recipes = executorch_recipes()
    runner = recipes[alias]["runner"]
    if executorch_runner_for(pte) != runner:
        raise ValueError(f"{os.path.basename(pte)}: the name's model family runs "
                         f"{executorch_runner_for(pte)!r}, the recipe {runner!r}")
    pte_sha = _sha256(pte)
    if recipe.get("pte_sha256") != pte_sha:
        raise ValueError(f"{os.path.basename(pte)} sha256 {pte_sha} != its recipe.json pte_sha256 "
                         f"{recipe.get('pte_sha256')}")
    tok_named = (recipe.get("tokenizer") or {}).get("file") or ""
    tokenizer = os.path.join(os.path.dirname(pte), os.path.basename(tok_named))
    if not tok_named or not os.path.isfile(tokenizer):
        raise ValueError(f"tokenizer {os.path.basename(tok_named) or '?'} is not staged beside {pte}"
                         + _executorch_fetch_hint(pte, repo_root))
    tokenizer_sha = _sha256(tokenizer)
    if tokenizer_sha != (recipe.get("tokenizer") or {}).get("sha256"):
        raise ValueError(f"{tokenizer} sha256 {tokenizer_sha} != the recipe.json's")
    checkpoint = recipe.get("checkpoint") or {}
    manifest = None
    native = re.fullmatch(r"native-benchmark-(\d+)x(\d+)", task)
    if native:
        # forced counts from token ids: the harness over llama_main's components, no prompt file
        if runner != "llama_main":
            raise ValueError(f"{task} runs {EXECUTORCH_NATIVE_RUNNER} over llama_main's runner components: "
                             f"Qwen 3 exports only (this recipe feeds {runner})")
        runner = EXECUTORCH_NATIVE_RUNNER
        prompt = prompt_text = prompt_sha = None
    elif runner == "llama_main":
        prompts_dir = stem + ".prompts"
        prompt = os.path.join(prompts_dir, f"{task}.chat.txt")
        listing = os.path.join(prompts_dir, "prompts.json")
        render = (f"<python with transformers> scripts/executorch/make_prompts.py --snapshot "
                  f"{checkpoint.get('snapshot', '<the HF snapshot of the checkpoint>')} --suffix chat "
                  f"--out-dir {prompts_dir}")
        if not (os.path.isfile(prompt) and os.path.isfile(listing)):
            raise ValueError(f"{prompt} is not rendered; stage it with: {render}")
        with open(listing) as fh:
            rendered = json.load(fh)
        entry = (rendered.get("tasks") or {}).get(task) or {}
        if checkpoint.get("revision") and checkpoint["revision"] not in str(rendered.get("snapshot")):
            raise ValueError(f"{listing} was rendered from {rendered.get('snapshot')}, not the "
                             f"checkpoint revision {checkpoint['revision']}; re-render: {render}")
        # rendered from the repository prompt as it is now: a task text that changed under its id
        # (prompts/text/versions.tsv; the 1K task on 2026-10-19) would otherwise run the old text
        source = os.path.join(repo_root, "prompts", "text", f"{task}.txt")
        if entry.get("sourceSha256") != _sha256(source):
            raise ValueError(f"{prompt} was rendered from another prompts/text/{task}.txt (prompts.json "
                             f"sourceSha256 {entry.get('sourceSha256')}, the file now {_sha256(source)}); "
                             f"re-render: {render}")
        manifest = {"call": rendered.get("call"), "transformers": rendered.get("transformers"),
                    "snapshot": rendered.get("snapshot"), "hostPromptTokens": entry.get("hostPromptTokens"),
                    "renderedSha256": entry.get("renderedSha256")}
    else:
        prompt = os.path.join(repo_root, "prompts", "text", f"{task}.txt")
    if prompt:
        with open(prompt, encoding="utf-8") as fh:
            prompt_text = fh.read()
        prompt_sha = hashlib.sha256(prompt_text.encode()).hexdigest()
    if manifest and manifest["renderedSha256"] != prompt_sha:
        raise ValueError(f"{prompt} sha256 {prompt_sha} != prompts.json renderedSha256 (edited after rendering)")
    with open(recipe_path, "rb") as fh:
        recipe_sha = hashlib.sha256(fh.read()).hexdigest()
    context, context_source = executorch_context_tokens(recipe)
    return {"pte": pte, "pteSha256": pte_sha, "recipePath": recipe_path, "recipeSha256": recipe_sha,
            "recipe": recipe, "alias": alias, "label": recipes[alias]["label"],
            "runner": runner, "tokenizer": tokenizer, "tokenizerSha256": tokenizer_sha,
            "prompt": prompt, "promptSha256": prompt_sha, "promptText": prompt_text,
            "promptManifest": manifest, "contextTokens": context, "contextSource": context_source,
            "native": (int(native.group(1)), int(native.group(2))) if native else None,
            "hfRepo": checkpoint.get("hf_repo"), "hfRevision": checkpoint.get("revision"),
            **({"published": recipe["published"]} if recipe.get("published") else {}),
            "exporter": ((recipe.get("exporter") or {}).get("tree_path")
                         or "extension/llm/export/export_llm (" + str(recipe.get("config_yaml_path")) + ")")}


def executorch_record_fields(parsed, inputs, budget, declared_context=None, cpu_threads=None):
    """What an executorch record carries beyond the runner's harness, the same on Android
    and the Mac -> {"metrics", "model", "conditions", "provenance", "text", "flags"}.
    flags = the parser's, plus prompt-token-count-mismatch (llama_main's count against the
    host tokenizer's), output-budget-exceeded, context-budget-exceeded,
    allocation-witness-mismatch (the cell's context-tokens= against the run's allocation) and
    cpu-threads-mismatch (cpu_threads = the count passed as --cpu_threads; the runner logged another)."""
    runner, log, m = parsed["runner"], parsed["log"], dict(parsed["metrics"])
    flags = list(parsed["flags"])
    if runner == EXECUTORCH_NATIVE_RUNNER:
        witness = (log.get("metadata") or {}).get("get_max_context_len")
        context = witness if witness is not None else inputs["contextTokens"]
        context_source = ("runner log (Metadata: get_max_context_len)" if witness is not None
                          else inputs["contextSource"])
        engine_peak = log.get("rssAfterGenerationMiB")
        reply = m.get("generatedTokenCount")
        chat = "none: token ids into the prefill, no text and no chat template (native-benchmark row)"
        thinking = "n/a (no text)"
    elif runner == "llama_main":
        witness = (log.get("metadata") or {}).get("get_max_context_len")
        context = witness if witness is not None else inputs["contextTokens"]
        context_source = ("runner log (Metadata: get_max_context_len)" if witness is not None
                          else inputs["contextSource"])
        engine_peak = log.get("rssAfterGenerationMiB")
        reply = m.get("generatedTokenCount", 0) + 1 if "generatedTokenCount" in m else None
        host = (inputs.get("promptManifest") or {}).get("hostPromptTokens")
        if host is not None and m.get("promptTokenCount") is not None and host != m["promptTokenCount"]:
            flags.append("prompt-token-count-mismatch")
        manifest = inputs.get("promptManifest") or {}
        switch = re.search(r"enable_thinking=(?:True|False)", manifest.get("call") or "")
        chat = ("host chat template: HF apply_chat_template(add_generation_prompt=True), template "
                f"{switch[0] if switch else 'defaults'} (transformers {manifest.get('transformers')}, "
                f"{inputs.get('hfRepo')}@{str(inputs.get('hfRevision'))[:12]}); llama_main "
                "--prompt_file, num_bos 0")
        thinking = ("model default: the chat template rendered without enable_thinking (Qwen 3: "
                    "thinking on); reasoning tokens count against the same budget")
        if switch:
            thinking = f"the chat template rendered with {switch[0]}; reasoning tokens count against the same budget"
    else:
        context, context_source = inputs["contextTokens"], (
            inputs["contextSource"] + "; the .pte has no metadata method (no get_max_context_len): "
            "its KV cache buffers were read as [1, 1, 2048, …] when the export was inspected")
        engine_peak = parsed["stats"].get("memory_peak_mb")
        reply = m.get("generatedTokenCount")
        chat = ("gemma4_e2e_runner's built-in turn template (Gemma4Runner::build_input_ids: BOS, "
                "turn start, 'user\\n', the prompt, turn end, '\\n', turn start, 'model\\n'); "
                "--prompt = prompts/text/<task>.txt")
        thinking = ("the runner's built-in template has no thinking control; reasoning tokens, if "
                    "any, count against the same budget")
    if engine_peak:
        m["memoryPeakEngineReportedMB"] = engine_peak
    if reply is not None and budget and reply > budget:
        flags.append("output-budget-exceeded")
    if context and m.get("promptTokenCount", 0) + (reply or 0) > context:
        flags.append("context-budget-exceeded")
    if declared_context and context and int(declared_context) != int(context):
        flags.append("allocation-witness-mismatch")
    if cpu_threads and log.get("cpuThreads") != cpu_threads:
        flags.append("cpu-threads-mismatch")
    conditions = {"executorchRunner": runner,
                  "sampler": EXECUTORCH_NATIVE_SAMPLER if runner == EXECUTORCH_NATIVE_RUNNER else EXECUTORCH_SAMPLER,
                  "maxOutputTokens": budget, "chatMode": chat, "thinkingPolicy": thinking,
                  "cpuThreadsPolicy": (f"asked for: --cpu_threads={cpu_threads}" if cpu_threads else
                                       "engine heuristic (--cpu_threads -1: cpuinfo get_num_performant_cores)"),
                  "contextSource": context_source}
    if context:
        conditions.update(contextBudget=int(context), contextTokens=int(context))
    if "cpuThreads" in log:
        conditions["cpuThreads"] = log["cpuThreads"]
    if runner == "gemma4_e2e_runner":
        conditions["runnerDefaults"] = "--enable_workspace_sharing true (XNNPACK workspace sharing + weight cache)"
    if runner == EXECUTORCH_NATIVE_RUNNER:
        nb = parsed.get("native") or {}
        want_p, want_d = inputs["native"]
        program = EXECUTORCH_PASS_PROGRAMS[runner] if parsed.get("warm") else runner
        conditions["nativeBenchmark"] = {
            "tool": f"{program} (scripts/executorch/native_bench, over the tag's runner components)",
            "requestedPrefillTokens": want_p, "requestedDecodeTokens": want_d,
            "loggedPromptTokens": nb.get("prefill_tokens"), "prefillCalls": nb.get("prefill_calls"),
            "prefillChunks": nb.get("prefill_chunks"), "prefillForwards": nb.get("prefill_forwards"),
            "sampledFromPrefill": nb.get("sampled_from_prefill"),
            "decodeForwardSteps": nb.get("decode_forward_steps"), "generatedTokens": nb.get("generated_tokens"),
            "promptSource": (f"SplitMix64 token ids (seed {nb.get('seed')}) below get_vocab_size "
                             f"{nb.get('vocab')}, no text"),
            "tokenIdsHead": [int(x) for x in str(nb.get("ids_head", "")).split(",") if x.isdigit()],
            "decodeStop": "TextTokenGenerator ignore_eos: only the count ends it",
            "exportShape": {k: nb.get(k) for k in ("max_seq_len", "max_context_len", "enable_dynamic_shape",
                                                   "use_kv_cache")},
            "countsMatch": nb.get("verdict") == "OK" and not any(
                f in flags for f in ("prompt-token-count-mismatch", "decode-token-count-mismatch",
                                     "native-count-line-missing"))}
        if parsed.get("warm"):  # asked for; a launch without the warm-up line is flagged
            conditions.update(regime="warm", passProgram=program)
            if "warmup" in parsed:
                conditions["warmupIteration"] = parsed["warmup"]
    provenance = {"definitions": EXECUTORCH_DEFINITIONS[runner],
                  "recipe": os.path.basename(inputs["recipePath"]), "recipeSha256": inputs["recipeSha256"],
                  "recipeAlias": inputs["alias"], "exporter": inputs["exporter"],
                  "modelProvenance": (f"made for this bench with the ExecuTorch tag's own exporter: {inputs['published']}"
                                      if inputs.get("published") else
                                      "own export with the ExecuTorch tag's own exporter (recipe.json "
                                      "beside the .pte); not a published artifact"),
                  "promptFile": (None if not inputs["prompt"]
                                 else inputs["prompt"] if runner == "gemma4_e2e_runner"
                                 else os.path.join(os.path.basename(os.path.dirname(inputs["prompt"])),
                                                   os.path.basename(inputs["prompt"]))),
                  "promptSha256": inputs["promptSha256"],
                  "tokenizer": os.path.basename(inputs["tokenizer"]),
                  "tokenizerSha256": inputs["tokenizerSha256"],
                  "textExtraction": parsed["textExtraction"]}
    if runner == "gemma4_e2e_runner":
        provenance["promptFile"] = f"prompts/text/{os.path.basename(inputs['prompt'])}"
        provenance["statsReport"] = parsed.get("statsReport")
    else:
        provenance["statsLine"] = parsed.get("statsLine")
        provenance["promptRender"] = inputs.get("promptManifest")
    if runner == EXECUTORCH_NATIVE_RUNNER:
        provenance["nativeLine"] = parsed.get("nativeLine")
    if parsed["engineErrors"]:
        provenance["engineErrors"] = parsed["engineErrors"]
    model = {"quantization": inputs["label"], "sha256": inputs["pteSha256"],
             "file": os.path.basename(inputs["pte"])}
    if inputs.get("hfRevision"):
        model["hfRevision"] = inputs["hfRevision"]
    return {"metrics": m, "model": model, "conditions": conditions, "provenance": provenance,
            "text": parsed["text"], "flags": flags}

"""What an engine's own timers say -> milliseconds per operation, prompt and decode apart.

LiteRT-LM (`--enable_profiling`; read in its source at v0.21.0 and LiteRT e12b78b3):
  - one table, printed once after the decode. It adds up everything since the engine started: the prompt AND every decode
    step (runtime/profiler.cc GetProfileSummary). The rows of XNNPACK operations do not say which of the two they belong
    to: the delegate reports a position in its own graph and no subgraph (xnnpack_delegate.cc AddEventsToProfiler), so the
    same position in the prompt's graph, in the decode graph and in every layer is one row.
    -> two launches that differ only in the number of generated tokens. Their difference is decode, the rest is prompt.
  - the buffer holds 512 * 1024 events, then the engine prints "Dropping ProfileBuffer event" once and the later steps are
    missing. -> legs.LONG is short enough; a launch that still printed the line is not used.
  - YNNPACK has no timers of its own (its delegate does not set PerOperatorProfiling): each of its partitions is one row.
    -> the page says so and leads with the functions.
  - time between two operations (sampling, copies, handing work to a delegate, the timers themselves) is in no row.
    -> it is shown as a row of its own, so that the parts add up to the time the same launch measured.

llama.cpp's CPU and Metal backends have no timers; its Vulkan backend has (`GGML_VK_PERF_LOGGER=1`), OpenCL's are a build option.
"""
import math
import re

SUMMARY = re.compile(r"^\s*(\S.*?)\s+(\d+)\s+([0-9.]+)\s+([0-9.]+)%\s+([0-9.]+)%\s+([0-9.]+)\s+(\d+)\s*$")
TOTAL = re.compile(r"Timings \(microseconds\): count=\d+ curr=(\d+)")
TURN = re.compile(r"(Prefill|Decode) Turn (\d+): Processed (\d+) tokens in (\S+) duration")
DURATION = re.compile(r"([0-9.]+)(h|ms|us|ns|m|s)")
UNIT_MS = {"h": 3.6e6, "m": 6e4, "s": 1e3, "ms": 1.0, "us": 1e-3, "ns": 1e-6}
DROPPED = "Dropping ProfileBuffer event"
# rows whose time already holds the rows of what they ran
CONTAINER = re.compile(r"^(LITERT_[A-Z_]+|STABLEHLO_COMPOSITE|WHILE|IF|CALL|CALL_ONCE)$")
BETWEEN = "between the operations"


class NoTimers(Exception):
    """The launch printed no usable table; the message says why."""


def duration_ms(text):
    """An absl::Duration as printed: 1m2.5s, 16.653891406s, 850.2ms."""
    parts = DURATION.findall(text)
    if not parts or "".join(a + b for a, b in parts) != text:
        raise ValueError(f"not a duration: {text!r}")
    return math.fsum(float(a) * UNIT_MS[b] for a, b in parts)     # sum() adds up fractions in another way since Python 3.12


def turns(text):
    """{"prefill": (tokens, ms), "decode": (tokens, ms)} of the first turn of the last BenchmarkInfo, and "after": the
    same of a second prompt turn, which some models get once the answer is done: 2 to about 400 tokens for Qwen3, the whole
    prompt again for LFM3 1.7B and LFM3-VL 2B (v0.21.0)."""
    block = text.split("Aggregated BenchmarkInfo")[0].split("BenchmarkInfo:")[-1]
    out = {}
    for kind, turn, tokens, spent in TURN.findall(block):
        if turn == "1":
            out[kind.lower()] = (int(tokens), duration_ms(spent))
        elif kind == "Prefill":
            count, ms = out.get("after", (0, 0.0))
            out["after"] = (count + int(tokens), ms + duration_ms(spent))
    return out


def table(text):
    """({operation: (ms, times called)}, {container: ms}) of a launch's "Summary by node type"."""
    lines = text.splitlines()
    start = next((i for i, line in enumerate(lines) if "Summary by node type" in line), None)
    total = TOTAL.search(text)
    if start is None or not total:
        raise NoTimers("the launch printed no operation table")
    whole = int(total.group(1)) / 1000
    parts, containers = {}, {}
    for line in lines[start + 1:]:
        if line.startswith("=====") or line.startswith("Timings"):
            break
        m = SUMMARY.match(line)
        if m:
            name, share, calls = m.group(1), float(m.group(4)), int(m.group(7))
            # the share has five digits of the exact total; the printed average is rounded to a microsecond
            (containers if CONTAINER.match(name) else parts)[name] = (share * whole / 100, calls)
    if not parts and not containers:
        raise NoTimers("the operation table is empty")
    if not parts:
        parts, containers = containers, {}
    return parts, {k: v[0] for k, v in containers.items()}


def litert(short, long):
    """Two launches' output -> {"prefill": phase, "decode": phase}. phase = {wall, parts: {name: ms}, calls: {name: n},
    tokens}; decode is per token, prefill is the whole prompt."""
    for name, text in (("short", short), ("long", long)):
        if DROPPED in text:
            raise NoTimers(f"the {name} launch filled the engine's profile buffer; its later steps are missing")
    a, inside_a = table(short)
    b, inside_b = table(long)
    ta, tb = turns(short), turns(long)
    if "decode" not in ta or "decode" not in tb or "prefill" not in ta:
        raise NoTimers("a launch printed no prompt or decode time")
    steps = tb["decode"][0] - ta["decode"][0]
    if steps < 8:
        raise NoTimers(f"the two launches differ by {steps} generated tokens (the reply ended early); at least 8 are needed")
    # The table was read after the last turn, so an operation's time in a launch is its part of every prompt turn and of the launch's
    # own tokens: a = part * prompt_a + short * step, b = part * prompt_b + long * step. The two prompts never take the same time.
    zero, none = (0.0, 0), (0, 0.0)
    first, after, after_b = ta["prefill"][1], ta.get("after", none), tb.get("after", none)
    slower = (tb["prefill"][1] + after_b[1]) / (first + after[1]) if "prefill" in tb and first else 1.0
    decode, prefill = {}, {}
    calls = {"decode": {}, "prefill": {}}
    for name in sorted(set(a) | set(b)):
        (ms_a, n_a), (ms_b, n_b) = a.get(name, zero), b.get(name, zero)
        decode[name] = (ms_b - slower * ms_a) / (tb["decode"][0] - slower * ta["decode"][0])
        calls["decode"][name] = (n_b - n_a) / steps
        prefill[name] = ms_a - ta["decode"][0] * decode[name]
        calls["prefill"][name] = round(n_a - ta["decode"][0] * calls["decode"][name])
    # the row's prompt is the first turn: each operation keeps that turn's share of the time; how often it ran in it alone is not known
    if after[0] != after_b[0]:
        calls["decode"] = dict.fromkeys(decode)
    if after[1]:
        prefill = {name: ms * first / (first + after[1]) for name, ms in prefill.items()}
        calls["prefill"] = dict.fromkeys(prefill)
    wall = {"decode": (tb["decode"][1] - ta["decode"][1]) / steps, "prefill": first}
    out = {}
    for phase, parts in (("prefill", prefill), ("decode", decode)):
        floor = 1e-4 * wall[phase]
        kept = {k: v for k, v in parts.items() if v > floor}
        out[phase] = {"wall": wall[phase], "tokens": ta["prefill"][0] if phase == "prefill" else steps, "parts": kept,
                      "calls": {k: calls[phase][k] for k in kept}, "between": wall[phase] - math.fsum(parts.values())}
    out["prefill"]["after"] = {"tokens": after[0], "ms": after[1]}
    out["containers"] = sorted(set(inside_a) | set(inside_b))
    return out

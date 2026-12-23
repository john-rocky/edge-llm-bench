"""Samples of a running program -> where the time of prompt and decode went, per function.

Four sources, one form. A sample is (time in ns or None, thread id, thread name, weight, frames); frames run from the
outermost caller to the function that was running, each (function, file).
  simpleperf  `simpleperf report-sample --protobuf --show-callchain` (Android; cmd_report_sample.proto, version 1)
  perf        `perf script -F comm,tid,time,period,ip,sym,dso` (Linux)
  Instruments the table `xctrace export` writes for its Time Profiler (macOS with Xcode)
  sample      `sample <pid> <seconds>` (macOS): a tree of counts without times, one slice after another
"""
import collections
import functools
import re
import struct
import xml.etree.ElementTree as ET

Sample = collections.namedtuple("Sample", "time tid thread weight frames")
UNKNOWN = "[no name]"
KERNEL = "[kernel]"
LABEL = re.compile(r"^(label|loop|\.?L)(_\w+)*_?\d*$")


class NoSamples(Exception):
    """The profiler recorded nothing usable; the message says why."""


def settled(frames):
    """A stack as a reader needs it. Kernel addresses, which a phone does not name, become one frame; a label inside an
    assembly kernel belongs to the function around it; the check a wait loop calls is the wait."""
    out = []
    for name, file in frames:
        if file.startswith("[kernel") or file.endswith(".ko"):
            if out and out[-1][0] == KERNEL:
                continue
            name = KERNEL
        out.append((name, file))
    while len(out) > 1 and (LABEL.match(out[-1][0]) or (bare(out[-1][0]) == "slinky::function_ref::get_impl" and bare(out[-2][0]).endswith("::wait_for"))):
        out.pop()
    return tuple(out)


# ---- simpleperf ------------------------------------------------------------------------------------------------------

def _varint(data, at):
    value = shift = 0
    while True:
        byte = data[at]
        at += 1
        value |= (byte & 0x7F) << shift
        if byte < 0x80:
            return value, at
        shift += 7


def _fields(data):
    """(field number, value) of one protobuf message; a nested message or a string is bytes."""
    at, end = 0, len(data)
    while at < end:
        key, at = _varint(data, at)
        wire = key & 7
        if wire == 0:
            value, at = _varint(data, at)
        elif wire == 2:
            size, at = _varint(data, at)
            value, at = data[at:at + size], at + size
        elif wire == 1:
            value, at = data[at:at + 8], at + 8
        elif wire == 5:
            value, at = data[at:at + 4], at + 4
        else:
            raise NoSamples(f"the sample file has a field of wire type {wire}")
        yield key >> 3, value


def _signed32(value):
    value &= 0xFFFFFFFF
    return value - (1 << 32) if value >> 31 else value


def simpleperf(data):
    """(samples, {"event", "lost", "recorded"}) of a report-sample file."""
    if data[:10] != b"SIMPLEPERF" or struct.unpack_from("<H", data, 10)[0] != 1:
        raise NoSamples("not a simpleperf sample file of version 1")
    raw, files, threads = [], {}, {}
    info = {"event": None, "lost": 0, "recorded": 0}
    at = 12
    while at + 4 <= len(data):
        size = struct.unpack_from("<I", data, at)[0]
        at += 4
        if size == 0:
            break
        for kind, body in _fields(data[at:at + size]):
            if kind == 1:
                when = tid = count = 0
                chain = []
                for field, value in _fields(body):
                    if field == 1:
                        when = value
                    elif field == 2:
                        tid = value
                    elif field == 3:
                        chain.append(value)      # read once per place in the code, below
                    elif field == 4:
                        count = value
                raw.append((when, tid, count, chain))
            elif kind == 2:
                lost = dict(_fields(body))
                info["recorded"], info["lost"] = lost.get(1, 0), lost.get(2, 0)
            elif kind == 3:
                number, path, symbols = 0, "", []
                for field, value in _fields(body):
                    if field == 1:
                        number = value
                    elif field == 2:
                        path = value.decode(errors="replace")
                    elif field == 3:
                        symbols.append(value.decode(errors="replace"))
                files[number] = (path, symbols)
            elif kind == 4:
                thread = dict(_fields(body))
                threads[thread.get(1, 0)] = thread.get(3, b"").decode(errors="replace")
            elif kind == 5:
                names = [value.decode(errors="replace") for field, value in _fields(body) if field == 1]
                info["event"] = names[0] if names else None
        at += size
    @functools.cache
    def frame(entry):
        entry = dict(_fields(entry))
        symbol = _signed32(entry.get(3, 0))
        path, symbols = files.get(entry.get(2, 0), ("", []))
        name = symbols[symbol] if 0 <= symbol < len(symbols) else f"{UNKNOWN} +0x{entry.get(1, 0):x}"
        return name, path.rsplit("/", 1)[-1]
    @functools.cache
    def stack(chain):
        return settled(tuple(map(frame, reversed(chain))))
    samples = [Sample(when, tid, threads.get(tid, ""), count, stack(tuple(chain))) for when, tid, count, chain in raw]
    if not samples:
        raise NoSamples("simpleperf recorded no sample")
    samples.sort(key=lambda s: s.time)
    return samples, info


# ---- perf ------------------------------------------------------------------------------------------------------------

PERF_HEAD = re.compile(r"^(\S.*?)\s+(\d+)\s+(?:\[\d+\]\s+)?(\d+\.\d+):\s+(\d+)\s*(\S*?):?\s*$")
PERF_FRAME = re.compile(r"^\s+([0-9a-f]+)\s+(.*?)\s+\((.*)\)\s*$")


def perf(text):
    samples, info = [], {"event": None, "lost": 0, "recorded": 0}
    head, frames = None, []

    def close():
        if head:
            samples.append(Sample(int(float(head[2]) * 1e9), int(head[1]), head[0], int(head[3]), tuple(reversed(frames))))

    for line in text.splitlines():
        if not line.strip():
            close()
            head, frames = None, []
            continue
        m = PERF_FRAME.match(line)
        if m and head:
            name = re.sub(r"\+0x[0-9a-f]+$", "", m.group(2))
            frames.append((UNKNOWN + " +0x" + m.group(1) if name == "[unknown]" else name, m.group(3).rsplit("/", 1)[-1]))
            continue
        m = PERF_HEAD.match(line)
        if m:
            close()
            head, frames = m.groups(), []
            info["event"] = info["event"] or m.group(5) or None
    close()
    if not samples:
        raise NoSamples("perf recorded no sample")
    info["recorded"] = len(samples)
    samples.sort(key=lambda s: s.time)
    return samples, info


# ---- Instruments' Time Profiler --------------------------------------------------------------------------------------

def time_profile(data):
    """The table `xctrace export` writes for the schema time-profile: a row per millisecond a thread ran."""
    ids, samples = {}, []

    def real(element):
        ref = element.get("ref")
        return ids[ref] if ref is not None else element

    def frames_of(element):
        for child in real(element):
            if child.tag == "frame":
                yield real(child)
            elif child.tag == "backtrace":
                yield from frames_of(child)
    try:
        root = ET.fromstring(data)
    except ET.ParseError as e:
        raise NoSamples(f"not a table of Instruments ({e})")
    for element in root.iter():
        if element.get("id") is not None:
            ids[element.get("id")] = element
    columns = [c.findtext("mnemonic") for c in root.iter("col")]
    for row in root.iter("row"):
        cell = dict(zip(columns, (real(c) for c in row)))
        thread = cell["thread"]
        tid = next((real(c).text for c in thread if c.tag == "tid"), None)
        frames = []
        for f in frames_of(cell["stack"]) if "stack" in cell else ():
            binary = next((real(c).get("name") for c in f if c.tag == "binary"), "")
            name = f.get("name") or ""
            frames.append((name if name and not name.startswith("0x") else f"{UNKNOWN} {name or f.get('addr', '')}".strip(), binary or ""))
        samples.append(Sample(int(cell["time"].text), int(tid or 0), (thread.get("fmt") or "").split("  ")[0], int(cell["weight"].text), tuple(reversed(frames))))
    if not samples:
        raise NoSamples("Instruments recorded no sample")
    samples.sort(key=lambda s: s.time)
    return samples, {"event": "time profile", "lost": 0, "recorded": len(samples)}


# ---- macOS sample ----------------------------------------------------------------------------------------------------

SAMPLE_ROW = re.compile(r"^([\s+!:|]*)(\d+) (.*)$")
SAMPLE_NAME = re.compile(r"^(.*?)  \(in ([^)]*)\)")


def macos_sample(text, tick_ns=1_000_000):
    """One slice of `sample`. It counts every thread at every tick, running or not, so waiting is in the stacks."""
    body = text.split("Call graph:", 1)
    if len(body) < 2:
        raise NoSamples("sample printed no call graph")
    samples = []
    path = []   # [(column, count, count of children seen, frame)]
    thread = (0, "")

    def leave(column):
        while path and path[-1][0] >= column:
            _, count, below, _ = path[-1]
            own = count - below
            if own > 0 and len(path) > 1:
                samples.append(Sample(None, thread[0], thread[1], own * tick_ns, tuple(p[3] for p in path[1:])))
            path.pop()

    for line in body[1].splitlines()[1:]:
        if not line.strip() or line.startswith("Total number in stack"):
            break
        m = SAMPLE_ROW.match(line)
        if not m:
            continue
        column, count, rest = len(m.group(1)), int(m.group(2)), m.group(3)
        leave(column)
        if path:
            path[-1][2] += count
        else:
            t = re.match(r"Thread_(\d+)(?::? *(.*))?", rest)
            thread = (int(t.group(1)), (t.group(2) or "").strip()) if t else (0, rest)
        n = SAMPLE_NAME.match(rest)
        path.append([column, count, 0, (n.group(1), n.group(2)) if n else (rest.split("  ")[0], "")])
    leave(-1)
    if not samples:
        raise NoSamples("sample recorded nothing")
    return samples, {"event": "wall clock", "lost": 0, "recorded": sum(s.weight for s in samples) // tick_ns}


# ---- prompt and decode -----------------------------------------------------------------------------------------------

def sample_slices(text):
    """Reports of `sample`, a second each, one after another. A report has no time in it: each gets the second it is, and
    within it the thread that names a phase (Prefill, Decode) says which; a second with both goes to the longer one."""
    samples, info = [], {"event": "wall clock", "lost": 0, "recorded": 0}
    at = 0
    for part in text.split("\f"):
        try:
            one, what = macos_sample(part)
        except NoSamples:
            continue
        phases = {}
        for s in one:
            if mark(s):
                phases[mark(s)] = phases.get(mark(s), 0) + s.weight
        phase = max(phases, key=phases.get) if phases else None
        for s in one:
            if mark(s) in (None, phase):
                samples.append(s._replace(time=at))
        info["recorded"] += what["recorded"]
        at += 1_000_000_000
    if not samples:
        raise NoSamples("sample recorded nothing")
    return samples, info


@functools.cache
def bare(name):
    """A C++ function's name without template and call arguments: litert::lm::Tasks::Decode."""
    if name.startswith("[") and not name.startswith("[linker]"):
        return name
    name = re.sub(r"\)(\s*(const|volatile|&&?))+$", ")", name.replace("(anonymous namespace)", "{anon}").replace("operator()", "{call}"))
    out, depth = [], 0
    for char in name:
        if char in "<(":
            depth += 1
        elif char in ">)":
            depth = max(0, depth - 1)
        elif depth == 0:
            out.append(char)
    return "".join(out).strip().split(" ")[-1] if out else name


NAMES, DURATIONS = "names on the stacks", "the engine's own durations, back from its last computation"
MARK = re.compile(r"(?:^|::)(Prefill|Decode)\w*$")


def mark(sample):
    """The phase the outermost Prefill or Decode function on this stack names, or None."""
    return _mark(sample.frames)


@functools.cache
def _mark(frames):
    for name, _ in frames:
        if "refill" in name or "ecode" in name:
            m = MARK.search(bare(name))
            if m:
                return "prefill" if m.group(1) == "Prefill" else "decode"
    return None


CALLS_GRAPH = re.compile(r"\b(llama_decode|llama_context::decode|ggml_backend_sched_graph_compute\w*|ggml_backend_graph_compute\w*)")


def caller(samples):
    """The thread that runs the prompt and the decode and hands out the work: what it takes is the time the user waits."""
    for belongs in (mark, lambda s: any(CALLS_GRAPH.search(name) for name, _ in s.frames), lambda s: True):
        count = collections.Counter()
        for s in samples:
            if belongs(s):
                count[s.tid] += s.weight
        if count:
            return count.most_common(1)[0][0]
    return None


def windows(samples, measured, tool_threads=("simpleperf", "sh", "timeout", "taskset")):
    """({"prefill": (start, end), "decode": (start, end)} in ns, how it was found).

    measured: {"prefill": ms, "decode": ms} as the engine printed them. The stacks of the calling thread name the phase in
    LiteRT-LM. Where no function name says it (llama.cpp calls one function for both), the engine's own two durations are
    laid back from the last sample inside its compute function."""
    marks = [(s.time, phase) for s, phase in ((s, mark(s)) for s in samples) if phase]
    decode = [t for t, phase in marks if phase == "decode"]
    prefill = [t for t, phase in marks if phase == "prefill"]
    if decode and prefill:
        end = max(decode)
        last_prompt = max((t for t in prefill if t < end), default=min(prefill))
        start = min(t for t in decode if t > last_prompt)
        before = [t for t in prefill if t < start]
        return {"prefill": (_run_start(before), start), "decode": (start, end)}, NAMES
    if decode or prefill:
        only, times = ("decode", decode) if decode else ("prefill", prefill)
        return {only: (_run_start(times), max(times))}, NAMES
    busy = [s.time for s in samples if s.thread not in tool_threads and any(COMPUTE.search(n) for n, _ in s.frames)]
    busy = busy or [s.time for s in samples if s.thread not in tool_threads]
    if not busy:
        raise NoSamples("no sample of the engine's own threads")
    end, out = max(busy), {}
    for phase in ("decode", "prefill"):
        if measured.get(phase):
            out[phase] = (end - int(measured[phase] * 1e6), end)
            end = out[phase][0]
    if not out:
        raise NoSamples("neither the stacks nor the engine's output say when prompt and decode ran")
    return out, DURATIONS


COMPUTE = re.compile(r"ggml_graph_compute|ggml_compute_forward|xnn_|ynn|pthreadpool")


def _run_start(times, gap=1_000_000_000):
    """The start of the last unbroken run: an engine may touch the same function once while it loads."""
    times = sorted(times)
    start = times[-1]
    for t in reversed(times):
        if start - t > gap:
            break
        start = t
    return start


def inside(samples, window):
    return [s for s in samples if window[0] <= s.time <= window[1]]

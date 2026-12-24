"""What the launches left behind -> profile.json and profile.html.

Every table is made so that its rows add up to a time that was measured:
  operations  the engine's own timers. On the CPU they are held against the time of the launch they come from, and what lies
              between two operations is a row. On a GPU each kernel is submitted alone while it is timed, which makes that
              launch several times slower than the row; the kernels' own times are held against the launch without timers.
  functions   samples of every thread. The thread that gives the answer is the table: its time in the phase is the time the
              user waits, and what it did not spend running is a row ("not running"). What the other threads did
              meanwhile stands beside it.
The check beside each table says how far its rows are from the engine's own measurement of the phase.
"""
import collections
import functools
import gzip
import json
import math
import os
import re
import statistics
import sys

import orders
import read_ops
import read_stacks
import words
from page import render
from rows import ROOT, device_name

sys.path.insert(0, os.path.join(ROOT, "android", "bench"))
import parsers  # noqa: E402

PHASES = ("prefill", "decode")
IDLE, IDLE_OR_MISSING = "not running", "not running, or in a sample that is missing"
IDLE_ON_GPU = "not running, which includes waiting for the GPU"
WITH_ATTENTION = "matrix multiplication, attention included"
CLOSE = 0.05
LLAMA_TIME = re.compile(r"(prompt )?eval time =\s*([\d.]+) ms /\s*(\d+) (?:tokens|runs)")
TOOLS = ("simpleperf", "sh", "timeout", "taskset")


# a sampler's file -> its reader
STACKS = {".samples.gz": read_stacks.simpleperf, ".perf.txt.gz": lambda data: read_stacks.perf(data.decode(errors="replace")),
          ".sample.txt.gz": lambda data: read_stacks.sample_slices(data.decode(errors="replace"))}


def from_file(path, reader):
    with gzip.open(path, "rb") as fh:
        return reader(fh.read())


def output_of(text):
    """(what the engine printed, its exit code) of a launch's log."""
    body = text.split("===ENGINE_OUTPUT===\n", 1)[-1]
    body, _, tail = body.rpartition("\nEXIT_CODE=")
    code = re.match(r"-?\d+", tail)
    return body, int(code.group()) if code else None


def speeds(runtime, text, phase=None):
    """{"prefill": {tps, tokens, ms}, "decode": {...}} as the engine measured them."""
    out = {}
    if runtime == "litert-lm":
        for name, (tokens, ms) in read_ops.turns(text).items():
            if name == "after":
                continue
            out[name] = {"tokens": tokens, "ms": ms, "tps": tokens / ms * 1000 if ms else None}
        return out
    if phase:
        for test in parsers.parse_llama_bench_json(text):
            tokens = test["n_prompt"] if test["kind"] == "prefill" else test["n_gen"]
            if test["kind"] == phase and test["avg_ts"]:
                rate = float(parsers.llama_bench_rate(test)[0])     # the repetition that counts, as in the row
                out[phase] = {"tokens": tokens, "tps": rate, "ms": tokens / rate * 1000}
        return out
    for prompt, ms, tokens in LLAMA_TIME.findall(text):
        if float(ms) and int(tokens):
            out["prefill" if prompt else "decode"] = {"tokens": int(tokens), "ms": float(ms), "tps": int(tokens) / float(ms) * 1000}
    if not out:
        m = parsers.parse_llama_cli(text)
        for name, tps in (("prefill", "promptTokensPerSecond"), ("decode", "decodeTokensPerSecond")):
            if m.get(tps):
                out[name] = {"tokens": None, "tps": m[tps], "ms": None}
    return out


def capped(text):
    """The CPU clusters whose allowed clock was below the chip's own maximum before or after the launch."""
    low = {}
    for name, now, top in re.findall(r"(policy\d+)=(\d+)/(\d+)", "\n".join(re.findall(r"^STATE .*$", text, re.M))):
        if int(now) < int(top):
            low[name] = min(low.get(name, 1.0), int(now) / int(top))
    return low


def grouped(parts, kind, total):
    """[{words, ms, share, items: [{name, ms, share, calls}]}], largest first."""
    groups = {}
    for item in parts:
        g = groups.setdefault(item["words"], {"words": item["words"], "ms": 0.0, "items": []})
        g["ms"] += item["ms"]
        g["items"].append({k: v for k, v in item.items() if k != "words"})
    for g in groups.values():
        g["share"] = g["ms"] / total
        g["items"].sort(key=lambda i: -i["ms"])
        for i in g["items"]:
            i["share"] = i["ms"] / total
    return sorted(groups.values(), key=lambda g: -g["ms"])


def operations(side, launches, control):
    """{phase: table} from the engine's own timers, or raises NoTimers."""
    timers = {leg["tokens"]: leg for leg in launches if leg["kind"] == "timers" and leg["side"] == side["key"]}
    if len(timers) < 2:
        raise read_ops.NoTimers("this engine prints no time per operation for this backend")
    short, long = (timers[k] for k in sorted(timers))
    for leg in (short, long):
        if leg["exit"] != 0:
            raise read_ops.NoTimers(f"the launch with the engine's timers ended with exit code {leg['exit']}")
    read = read_ops.litert(short["output"], long["output"])
    out = {}
    for phase in PHASES:
        p = read[phase]
        tokens = p["tokens"] if phase == "prefill" else 1
        measured, against = p["wall"], "the launch the times come from"
        if side["backend"] == "gpu" and control.get(phase):
            measured = control[phase]["ms"] / (1 if phase == "prefill" else control[phase]["tokens"])
            against = "the launch without timers"
        items = [{"name": n.removeprefix("Delegate/"), "ms": ms, "calls": p["calls"][n], "words": words.of_operation(n)}
                 for n, ms in p["parts"].items()]
        covered = math.fsum(i["ms"] for i in items)
        gap = measured - covered
        if gap > 0:
            items.append({"name": "sampling, copies, handing work over, the timers themselves", "ms": gap, "calls": None,
                          "words": read_ops.BETWEEN})
        after = p.get("after") or {}
        out[phase] = {"after": after if after.get("ms") else None, "ms": measured, "tokens": tokens, "per": "prompt" if phase == "prefill" else "token",
                      "covered": covered / measured, "against": against, "groups": grouped(items, "operations", max(measured, covered)),
                      "timedMs": p["wall"]}
    return out


def functions(side, launches, control):
    """({phase: table}, {phase: flame tree}, notes) from the sampled launches, or raises NoSamples."""
    legs = [leg for leg in launches if leg["kind"] == "functions" and leg["side"] == side["key"]]
    if not legs:
        raise read_stacks.NoSamples("no launch was sampled")
    tables, flames, notes = {}, {}, []
    for leg in legs:
        if not leg.get("samples") or leg.get("why"):
            raise read_stacks.NoSamples(leg.get("why") or "the sampler left no file")
        samples, info = leg["samples"]()
        measured = {k: v["ms"] for k, v in leg["speeds"].items() if v.get("ms")}
        taken = leg.get("taken") or info["recorded"] + info["lost"]
        missing = taken - info["recorded"] > 0.02 * taken
        idle = IDLE_ON_GPU if side["backend"] == "gpu" else IDLE_OR_MISSING if missing else IDLE
        if missing:
            notes.append(f"{side['label']}: {taken - info['recorded']:,} of the launch's {taken:,} samples are missing in the sampler's report "
                         f"(broken call chains, or lost); their time is inside the row \"{idle}\".")
        found, how = read_stacks.windows(samples, measured, TOOLS)
        for phase, window in found.items():
            if leg["phase"] and phase != leg["phase"]:
                continue
            table, flame = phase_table(read_stacks.inside(samples, window), window, info["event"],
                                       leg["speeds"].get(phase), phase, cores_of(leg.get("mask")), how, idle)
            tables[phase], flames[phase] = table, flame
    if not tables:
        raise read_stacks.NoSamples("no sample fell into the prompt or the decode")
    return tables, flames, notes


def pct(share):
    return f"{100 * share:.0f} %"


def cores_of(mask):
    """How many cores a launch may use, from its `taskset` mask; None = every core."""
    return bin(int(mask, 16)).count("1") if mask and re.fullmatch(r"[0-9a-fA-F]+", mask) else None


def phase_table(samples, window, event, speed, phase, cores, how, idle_words=IDLE):
    """One phase of one launch: the calling thread's time, which is the time the user waits, and what the other threads did
    meanwhile. An event that counts cycles knows no idle time; the thread's samples are then spread over the phase."""
    samples = [s for s in samples if s.thread not in TOOLS]
    span = window[1] - window[0]
    timed = (event or "").split(":")[0] in ("cpu-clock", "task-clock", "wall clock", "time profile")
    main = read_stacks.caller(samples)
    ran = collections.Counter()
    for s in samples:
        ran[s.tid] += s.weight
    scale = 1e-6 if timed or not ran[main] else span / ran[main] / 1e6      # weight -> ms of the phase
    tokens = speed["tokens"] if speed and speed.get("tokens") else None
    divide = tokens if phase == "decode" and tokens else 1
    leaf, via, ops = collections.Counter(), {}, collections.Counter()
    others, waits = collections.Counter(), set()
    for s in samples:
        name, file = s.frames[-1] if s.frames else (read_stacks.UNKNOWN, "")
        key = (read_stacks.bare(name), file)
        if words.of_function(*key) == words.WAIT:
            waits.add(key[0])
        if s.tid != main:
            others[words.of_function(*key)] += s.weight
            continue
        leaf[key] += s.weight
        if len(s.frames) > 1:
            via.setdefault(key, collections.Counter())[s.frames[-2][0]] += s.weight
        op = words.ggml_operation(s.frames, read_stacks.bare)
        if op:
            ops[op] += s.weight
    items = [{"name": n, "file": f, "ms": w * scale / divide, "calls": None, "words": words.of_function(n, f),
              "from": read_stacks.bare(via[n, f].most_common(1)[0][0]) if (n, f) in via else ""} for (n, f), w in leaf.items()]
    seen = ran[main] * scale
    idle = span / 1e6 - seen
    if timed and idle > 0:
        items.append({"name": "", "file": "", "ms": idle / divide, "calls": None, "words": idle_words})
    whole = max(span / 1e6, seen) / divide
    # the other threads share the cores the launch may use with the calling thread; two pools can have more threads than that
    helpers = [t for t, w in ran.items() if t != main and w * scale >= 0.02 * span / 1e6]
    room = min(len(helpers), cores - 1) if cores else len(helpers)
    worked = sum(w for name, w in others.items() if name != words.WAIT) * scale
    table = {"ms": whole, "tokens": tokens, "per": "token" if phase == "decode" and tokens else "prompt" if phase == "prefill" else "answer",
             "covered": span / 1e6 / speed["ms"] if speed and speed.get("ms") else None, "against": "the engine's own time", "how": how,
             "running": seen / divide / whole, "event": event, "samples": len(samples), "groups": grouped(items, "functions", whole),
             "unnamed": sum(w for (n, _), w in leaf.items() if n.startswith(read_stacks.UNKNOWN)) / ran[main] if ran[main] else 0.0,
             "others": {"threads": len(helpers), "cores": room, "worked": worked / (room * span / 1e6) if room else None,
                        "groups": [{"words": name, "share": w * scale / (room * span / 1e6)} for name, w in others.most_common(6)] if room else []}}
    table["waits"] = sorted(waits)
    if ops:
        table["ggml"] = [{"name": n, "ms": w * scale / divide, "share": w * scale / divide / whole} for n, w in ops.most_common()]
    return table, flame_tree(samples, main)


def flame_tree(samples, main, smallest=0.002):
    """{n: name, f: file, v: share of the phase's samples, c: children}; what is under `smallest` of the whole is cut."""
    root = {"n": "all threads", "f": "", "w": 0, "k": {}}
    for s in samples:
        node = root
        node["w"] += s.weight
        group = ("the thread that gives the answer" if s.tid == main else "the other threads", "")
        for short, file in [group] + [(read_stacks.bare(name), file) for name, file in s.frames]:
            node = node["k"].setdefault((short, file), {"n": short, "f": file, "w": 0, "k": {}})
            node["w"] += s.weight
    total = root["w"]

    def cut(node):
        kids = [cut(k) for k in sorted(node["k"].values(), key=lambda k: -k["w"]) if k["w"] >= smallest * total]
        out = {"n": node["n"], "v": round(node["w"] / total, 5) if total else 0}
        if node["f"]:
            out["f"] = node["f"]
        if kids:
            out["c"] = kids
        return out
    return cut(root)


def one_name(first, other):
    """{group: the name it takes beside the other table}, for groups that one side splits and the other does not."""
    a, b = ({g["words"] for g in t["groups"]} for t in (first, other))
    idle = [name for name in (IDLE_OR_MISSING, IDLE_ON_GPU, IDLE) if name in a | b]
    out = dict.fromkeys(idle, idle[0]) if idle else {}
    if (words.ATTENTION in a) != (words.ATTENTION in b) and words.MATMUL in a & b:
        # llama.cpp multiplies queries, keys and values inside a function of its own, LiteRT-LM with the kernels of every other product
        out.update({words.ATTENTION: WITH_ATTENTION, words.MATMUL: WITH_ATTENTION})
    return out


def differences(first, other, key):
    """[{name, words, a, b, diff}] of two tables in ms, the largest difference first."""
    renamed = one_name(first, other)

    def total(table):
        out = {}
        for g in table["groups"]:
            group = renamed.get(g["words"], g["words"])
            for name, ms in [(group, g["ms"])] if key == "groups" else [(i["name"] or group, i["ms"]) for i in g["items"]]:
                out[name, group] = out.get((name, group), 0.0) + ms
        return out
    a, b = total(first), total(other)
    rows = [{"name": k[0], "words": k[1], "a": a.get(k, 0.0), "b": b.get(k, 0.0), "diff": b.get(k, 0.0) - a.get(k, 0.0)}
            for k in set(a) | set(b)]
    return sorted(rows, key=lambda r: (-abs(r["diff"]), r["name"], r["words"]))      # the same files give the same page


def leading(side):
    """The table the first line reads from: the operations on a GPU, where the functions only show the CPU's side of the
    work; the functions on a CPU, where they also show waiting, and what an engine without timers does."""
    order = ("operations", "functions") if side["backend"] == "gpu" else ("functions", "operations")
    for kind in order:
        if side[kind].get("decode"):
            return kind
    return None


def headline(side):
    """(the first line of the page, the names behind it)."""
    kind = leading(side)
    if not kind:
        return "No profile: neither the engine's timers nor the sampler left a usable result. The notes say why.", ""
    group = side[kind]["decode"]["groups"][0]
    whose = "the decode time of the thread that gives the answer" if kind == "functions" else "decode time, by the engine's own timers,"
    first = f"{round(100 * group['share'])} % of {whose} is spent {'' if group['words'].split()[0].endswith('ing') else 'in '}{group['words']}."
    named = [i for i in group["items"] if i["name"] and i["share"] >= 0.01][:3] if group["words"] != read_ops.BETWEEN else []
    return first, "Mostly, as shares of the same time: " + ", ".join(f"{i['name']} ({round(100 * i['share'])} %)" for i in named) + "." if named else ""


def load(out):
    with open(os.path.join(out, "legs.json"), encoding="utf-8") as fh:
        plan = json.load(fh)
    with open(os.path.join(out, "row.json"), encoding="utf-8") as fh:
        row = json.load(fh)
    phone = os.path.join(out, "phone")
    sides = {s["key"]: s for s in plan["sides"]}
    for leg in plan["legs"]:
        path = os.path.join(phone, leg["name"] + ".log")
        text = ""
        if os.path.isfile(path):
            with open(path, encoding="utf-8", errors="replace") as fh:
                text = fh.read()
        leg["output"], leg["exit"] = output_of(text)
        leg["capped"] = capped(text)
        leg["started"] = orders.started(text)
        leg["speeds"] = {}
        side = sides[leg["side"]]
        if leg["exit"] == 0 and side["runtime"] == "litert-lm" and "ynnpack" in side:
            off = parsers.litert_backend_conditions(leg["output"], side["backend"], side["ynnpack"]).get("backendOffReason")
            if off:
                leg["why"], leg["exit"] = f"the engine did not run where the row did ({off})", None
        if leg["exit"] == 0:
            try:
                leg["speeds"] = speeds(side["runtime"], leg["output"], leg["phase"])
            except (ValueError, KeyError):
                pass
        said = os.path.join(phone, leg["name"] + ".record.txt")
        if os.path.isfile(said):
            with open(said, encoding="utf-8", errors="replace") as fh:
                lines = fh.read()
            counts = re.search(r"Samples recorded: ([\d,]+).*?\. Samples lost: ([\d,]+)", lines)
            ended = re.search(r"child process (?:exited with exit code (\d+)|was terminated by signal (.+))", lines)
            if ended and not leg.get("why"):       # simpleperf itself ends with 0 all the same
                leg["why"] = "the engine under the sampler ended with " + (f"exit code {ended[1]}" if ended[1] else f"the signal {ended[2].strip()}")
            leg["taken"] = sum(int(n.replace(",", "")) for n in counts.groups()) if counts else None
        given = os.path.join(phone, leg["name"] + ".speeds.json")
        if os.path.isfile(given):
            with open(given, encoding="utf-8") as fh:
                leg["speeds"] = json.load(fh)
        for suffix, reader in STACKS.items():
            samples = os.path.join(phone, leg["name"] + suffix)
            if os.path.isfile(samples) and os.path.getsize(samples) > 40:
                leg["samples"] = functools.partial(from_file, samples, reader)
        skipped = os.path.join(phone, leg["name"] + ".skipped")
        if os.path.isfile(skipped):
            with open(skipped, encoding="utf-8") as fh:
                why = fh.read().strip()
            leg["why"] = {"budget": "the time limit was reached before it started", "simpleperf": "simpleperf records nothing for this user on this phone"}.get(why, why)
        elif not text:
            leg["why"] = "it left no log"
        elif leg["exit"] != 0 and not leg.get("why"):
            leg["why"] = f"exit code {leg['exit']}"
        elif not leg.get("why") and leg["kind"] != "warm" and (leg["phase"] or "decode") not in leg["speeds"]:
            leg["why"] = "the engine printed no speeds"
    unit = {}
    path = os.path.join(phone, "unit.txt")
    if os.path.isfile(path):
        with open(path, encoding="utf-8", errors="replace") as fh:
            unit = dict(line.rstrip("\n").split(": ", 1) for line in fh if ": " in line)
    return row, plan["sides"], plan["legs"], unit


def typical(launches):
    """{phase: speed} of launches of one kind: of the two that differ in length the longer, of equal ones the median."""
    out = {}
    for phase in PHASES:
        got = [s[phase] for s in launches if phase in s]
        longest = max((s["tokens"] or 0 for s in got), default=0)
        got = [s for s in got if (s["tokens"] or 0) == longest]
        if got:
            tps = statistics.median(s["tps"] for s in got)
            out[phase] = {"tokens": got[0]["tokens"], "tps": tps, "ms": longest / tps * 1000 if longest else None}
    return out


def analyse(row, sides, launches, unit):
    notes, complete = [], True
    for side in sides:
        mine = [leg for leg in launches if leg["side"] == side["key"]]
        side["speeds"] = {}
        for kind in ("control", "timers", "functions"):
            side["speeds"][kind] = typical([leg["speeds"] for leg in mine if leg["kind"] == kind])
        control = side["speeds"]["control"]
        here, own = mine[0].get("mask") if mine else None, (side.get("cores") or "").removeprefix("taskset ")
        if here and own and here != own:       # one page, one set of cores: the first row's
            says = {"none": "without a core mask"}
            notes.append(f"{side['label']}: its own row was measured {says.get(own, 'on the cores ' + own)}, and it ran {says.get(here, 'on the cores ' + here)} here, "
                         "as the first row did.")
        for leg in mine:
            if leg.get("why"):
                notes.append(f"{side['label']}: the launch {leg['name']} has no result: {leg['why']}.")
                complete = False
            low = {k: v for k, v in leg["capped"].items() if v < 0.98}
            if low and leg["kind"] != "warm":
                notes.append(f"{side['label']}: during {leg['name']} the phone held its clocks down (" +
                             ", ".join(f"{k} at {pct(v)} of its maximum" for k, v in sorted(low.items())) + ").")
        side["operations"], side["functions"], side["flames"] = {}, {}, {}
        try:
            side["operations"] = operations(side, mine, control)
        except read_ops.NoTimers as e:
            notes.append(f"{side['label']}, per operation: {e}.")
            # LiteRT-LM's library for a computer has no such timers at all: nothing is missing there
            complete = complete and not (side["runtime"] == "litert-lm" and row["record"]["device"].get("systemName") == "Android")
        try:
            side["functions"], side["flames"], more = functions(side, mine, control)
            notes += more
        except read_stacks.NoSamples as e:
            notes.append(f"{side['label']}, per function: {e}.")
            complete = False
        for kind in ("operations", "functions"):
            for phase, table in side[kind].items():
                where = f"{side['label']}, {'prompt' if phase == 'prefill' else 'decode'} per {kind[:-1]}"
                if table["covered"] is None:
                    notes.append(f"{where}: the engine printed no time to hold the sum against.")
                elif kind == "operations":
                    off = 1 - table["covered"]
                    if off > CLOSE:
                        notes.append(f"{where}: the engine's timers cover {pct(table['covered'])} of {table['against']}; the rest is the row \"{read_ops.BETWEEN}\".")
                    elif off < -CLOSE:
                        notes.append(f"{where}: the timed operations add up to {pct(table['covered'])} of {table['against']}: timing makes them slower than they are in the row.")
                elif table["how"] == read_stacks.DURATIONS and table["running"] < 1 - CLOSE and side["backend"] != "gpu":
                    notes.append(f"{where}: no function name says where this phase begins and ends. It was placed by the engine's own durations, and "
                                 f"the thread ran for {pct(table['running'])} of it, so the place may be off.")
                elif abs(1 - table["covered"]) > CLOSE:
                    notes.append(f"{where}: the sampled stretch is {pct(table['covered'])} of the time the engine measured; read its shares with that in mind.")
                if table.get("after"):
                    notes.append(f"{where}: the engine read {table['after']['tokens']:,} more prompt tokens after the answer "
                                 f"({table['after']['ms']:,.0f} ms), in the same table. That time is taken off here, from each operation by its share.")
                if table.get("unnamed", 0) > 0.05:
                    notes.append(f"{where}: {pct(table['unnamed'])} of the samples are in code without function names (a stripped library); the page shows the library.")
        for phase, did in (("decode", "decoded"), ("prefill", "read the prompt")) if side is sides[0] else ():
            was, now = row["stored"].get(phase), control.get(phase, {}).get("tps")
            if was and now and abs(now / was - 1) > 0.1:
                notes.append(f"{side['label']}: the same command {did} at {now:.1f} tokens a second now and at {was:.1f} in the stored row" +
                             (", which counts warm runs; the one of now is the first of its process. " if row["stored"].get("regime") == "warm" else ". ") +
                             "The profile explains the run of now.")
        if side is sides[0] and not row["stored"].get("decode") and row["stored"].get("left_out"):
            notes.append("The stored row has no speed that counts: " + "; ".join(f"{why} ({n} run{'s' if n > 1 else ''})" for why, n in row["stored"]["left_out"].items()) + ".")
        for kind, words_ in (("timers", "the engine's timers"), ("functions", "the sampler")):
            slow, plain = side["speeds"][kind].get("decode", {}).get("tps"), control.get("decode", {}).get("tps")
            if slow and plain:
                side.setdefault("cost", {})[kind] = slow / plain
                if slow / plain < 0.8:
                    notes.append(f"{side['label']}: with {words_} on, decode ran at {pct(slow / plain)} of its speed without.")
    record = row["record"]
    first, names = headline(sides[0])
    result = {"schemaVersion": 1, "conditions": {"profiling": True}, "row": row["name"], "stored": row["stored"],
              "device": device_name(record["device"]["modelIdentifier"]), "lab": row.get("ddp"), "task": record["task"], "unit": unit,
              "sides": sides, "notes": notes, "complete": complete, "headline": first, "names": names, "differences": []}
    for other in sides[1:]:
        entry = {"key": other["key"], "tables": {}, "speeds": {
            phase: orders.between(sides[0], other, launches, phase, record["device"]["modelIdentifier"], row.get("ddp")) for phase in PHASES}}
        for kind in ("functions", "operations"):
            for phase in PHASES:
                a, b = sides[0][kind].get(phase), other[kind].get(phase)
                if a and b and a["per"] == b["per"]:      # milliseconds of a token and of a whole answer are not compared
                    entry["tables"][f"{kind}/{phase}"] = {"groups": differences(a, b, "groups"), "items": differences(a, b, "items")[:40],
                                                          "a": a["ms"], "b": b["ms"], "per": a["per"]}
        result["differences"].append(entry)
    return result


def made(out):
    """(result, {file name: its text}) of a run's folder: always the same from the same files, on any day."""
    row, sides, launches, unit = load(out)
    result = analyse(row, sides, launches, unit)
    for side in result["sides"]:
        side.pop("commands", None)
    result["launches"] = [{k: leg.get(k) for k in ("name", "kind", "side", "phase", "tokens", "command", "exit", "speeds", "capped", "why")}
                          for leg in launches]
    data = json.dumps(result, indent=1) + "\n"
    import where
    result["next"] = where.steps(row["record"], row["stored"], kept=out)      # on the page, not among the run's data
    return result, {"profile.json": data, "profile.html": render(result)}


def build(out):
    result, texts = made(out)
    for name, text in texts.items():
        with open(os.path.join(out, name), "w", encoding="utf-8") as fh:
            fh.write(text)
    return result

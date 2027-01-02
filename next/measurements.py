"""Pass validation, per-launch medians and full-precision watch data."""
import json
import re
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from collections import Counter, defaultdict
from fractions import Fraction
from importlib import import_module
from math import isfinite
from statistics import median
from sys import float_info

F = import_module((__package__ + "." if __package__ else "") + "fields")


CLOCKS = ("timed", "outside", "estimate")
encode = json.JSONEncoder(sort_keys=True, ensure_ascii=False).encode


def middle(xs):
    # Scaling the inputs avoids overflow when both middle values are large.
    xs = list(xs)
    m = median(xs)
    return m if isfinite(m) else median(x / 2 for x in xs) * 2

def valid(x):
    return type(x) in (float, int) and x > 0 and isfinite(x)

def end(x):
    return x is None or (type(x) in (float, int) and x >= 0 and isfinite(x))


fraction = Fraction       # a read keeps its answers, for one reading is taken apart several times (read/summary.py)


def exact(value):
    return value if isinstance(value, Fraction) else fraction(str(value))


def near(value):
    """Two known ends at most 5 percent apart, as far as the page calls two speeds the same: such an estimate can be compared."""
    low, high = value.get("low"), value.get("high")
    return valid(low) and valid(high) and 0 < low <= value["v"] <= high <= low * 1.05


def lower_time(value):
    """The earliest time consistent with one reading."""
    if value:
        return value.get("low") if value["how"] == "estimate" else value["v"]


def bounded_total(value, least=None, most=None):
    """The last text can raise a sum. A limit can rule it out, but cannot supply a duration."""
    if not value or least is not None and most is not None and least > most:
        return None
    low, high = least, most
    if value["how"] == "estimate":
        if value.get("low") is not None:
            low = max(low or 0, value["low"])
        if value.get("high") is not None:
            high = min(high, value["high"]) if high is not None else value["high"]
        if low is not None and high is not None and low > high:
            return None
        value = dict(value, low=low, high=high)
    ms = max(value["v"], low) if low is not None else value["v"]
    if high is not None and ms > high:
        return None
    if value["how"] != "estimate" and ms != value["v"]:
        value = {k: ms if k in ("low", "high") else v for k, v in value.items()}
    return dict(value, v=ms)


def from_rate(first, size, speed):
    """Only values from the same pass share a clock. Throughput reverses the endpoints."""
    if not first or not valid(size) or size < 1:
        return None
    if size == 1:
        return dict(first, made=True)
    if not speed:
        return None

    def duration(a, b):
        t = first.get(a) if first["how"] == "estimate" else first["v"]
        rate = speed.get(b) if speed["how"] == "estimate" else speed["v"]
        if t is None or not rate:
            return None
        ms = exact(t) + (exact(size) - 1) * 1000 / exact(rate)
        return float(ms) if 0 < ms <= float_info.max else None

    how = max(first["how"], speed["how"], key=CLOCKS.index)
    total = dict(v=duration("v", "v"), low=duration("low", "high"), high=duration("high", "low"))
    if total["v"] is not None:
        return dict(total, how=how, made=True)


def clock_reading(v):
    """Unknown ends do not bound a time. Leave the displayed reading alone."""
    if v and v["how"] == "estimate":
        return dict(v, **{k: None for k in ("low", "high") if not valid(v.get(k))})
    return v


def pass_total(p):
    """A missing total can be reconstructed unless the reader found conflicting clocks."""
    if p.get("total_unavailable"):
        return None

    def reading(name):
        v = (p.get("values") or {}).get(name)
        if isinstance(v, dict) and valid(v.get("v")) and v.get("how") in CLOCKS:
            return clock_reading(v)

    first = reading(F.FIRST)
    total = reading(F.TOTAL) or from_rate(first, p.get("reply_tokens"), reading(F.SPEED))
    outside = p.get("outside")
    if not isinstance(outside, dict):
        return total
    start, last, end = (outside.get(k) if valid(outside.get(k)) else None
                        for k in ("first_text_ms", "last_text_ms", "end_ms"))
    if start and last and start > last:
        return None
    least = max(start or 0, last or 0, lower_time(first) or 0) or None
    if end:
        return None if least and least > end else dict(v=end, how="timed")
    return bounded_total(total, least)


def measurements(p):
    vals = {m: v for m, v in (p.get("values") or {}).items() if isinstance(v, dict)
            and valid(v.get("v")) and (v.get("how") in ("timed", "outside") or
            (v.get("how") == "estimate" and all(end(v.get(k)) for k in ("low", "high"))))}
    for m in (F.SPEED, F.PROMPT_SPEED):         # a speed of 0 is an end that nobody knows
        if vals.get(m, {}).get("low") == 0:
            vals[m] = dict(vals[m], low=None)
    vals = {m: {k: x for k, x in v.items() if k != "made" or m == F.TOTAL and x is True} for m, v in vals.items()}
    total = pass_total(p)
    if total:
        vals[F.TOTAL] = total
    else:
        vals.pop(F.TOTAL, None)
    return vals

def summarize(x, measures):
    samples, counted, faults = defaultdict(list), [], Counter()
    for p in x.get("passes") or ():
        if not p or not p.get("counts"):
            continue
        counted.append(p)
        values = measurements(p)
        for m in (p.get("values") or {}).keys() - values.keys():
            if measures is None or m in measures:
                faults[m] += 1
        for m, v in values.items():
            if measures is None or m in measures:
                samples[m, v["how"]].append(v)
    return samples, counted, faults


def warning(counts, need):
    for field, requirement in (("runs", "launches"), ("passes", "passes")):
        target = need.get(requirement, 1)
        if counts[field] < target:
            return f"{counts[field]} of {target} {field}"


def bound(passes, k, pick):
    ends = [p.get(k) for p in passes]
    return None if None in ends else pick(ends)


def ordered(p):
    """The value of a pass by the clock that an order is read from."""
    return p["order"] if valid(p.get("order")) else p["v"]


def spanned(launches, how, read=ordered):
    """From where to where the runs of a number go: the middles of its launches, of one launch its passes. `shown` as they are printed, `low` and `high` with the ends of an estimate."""
    runs = launches if len(launches) > 1 else [[p] for p in launches[0]]
    values = [middle(map(read, ps)) for ps in runs]
    shown = low, high = min(values), max(values)
    if how == "estimate":
        low, high = (bound([{k: bound(ps, k, middle)} for ps in runs], k, pick) for k, pick in (("low", min), ("high", max)))
    return dict(shown=shown, low=low, high=high)


def together(timed, estimates):
    """The passes of both kinds, launch by launch. A value that was timed is an estimate without room."""
    return {i: [dict(p, low=p["v"], high=p["v"]) for p in timed.get(i, ())] + estimates.get(i, []) for i in sorted(timed.keys() | estimates.keys())}


def combined(samples):
    """The values of a number from those of its passes: {(measure, clock): {launch: [value, ...]}}."""
    result = {}
    for m, how in samples:
        if any((m, better) in samples for better in CLOCKS[:CLOCKS.index(how)]):
            continue
        launches = samples[m, how]
        if how == "timed" and (m, "estimate") in samples:           # one clock: the less certain passes name the number
            how, launches = "estimate", together(launches, samples[m, "estimate"])
        launches = list(launches.values())
        passes, values = [p for ps in launches for p in ps], [middle(p["v"] for p in ps) for ps in launches]
        low, high = min(values), max(values)
        if how == "estimate":
            low, high = (bound(passes, k, middle) if m in F.POOLED else bound([{k: bound(ps, k, middle)} for ps in launches], k, middle) for k in ("low", "high"))
        # A partial engine clock cannot be completed with times to visible text.
        missing = any(p.get("no_engine") for p in passes)
        read = (lambda p: p["v"]) if missing else ordered
        result[m] = dict(v=middle([p["v"] for p in passes] if m in F.POOLED else values), low=low, high=high, how=how,
                         runs=len(values), passes=len(passes), span=spanned(launches, how, read))
        if m == F.TOTAL and any(p.get("made") for p in passes):
            result[m]["made"] = True
        if missing:
            result[m]["no_engine"] = True
        elif how != "estimate" and any("order" in p for p in passes):
            low, high = result[m]["span"]["shown"]
            result[m]["order"] = dict(v=middle(middle(map(ordered, ps)) for ps in launches), low=low, high=high)
    return result


def grade(group, machine):
    """How much of what the lists plan on this machine a set ran for its number: 2 = the launches, each with its passes, 1 = fewer, but three passes, 0 = fewer passes.
    Each of the two times of a row that was made twice in one night stands by itself: made again is not more of what was planned."""
    times = [[len(passes) for _, _, passes, _ in t] for t in each_time(group)]
    return max(0 if sum(ps) < 3 else 2 if ps.count(max(ps)) >= machine.get("planned", machine.get("launches", 3)) else 1 for ps in times)


def each_time(group):
    """The launches of a set; of a row that was made twice in one night, those of each of the two times."""
    times = defaultdict(list)
    for entry in group:
        times[entry[0].get("made_again")].append(entry)
    return list(times.values())


def whole(group, need):
    """Has a set all that a number needs in one of the two times that a row was made? Without that it gives its place to one that has, but its number stands and is compared."""
    return any(not warning(dict(runs=len(t), passes=sum(len(passes) for _, _, passes, _ in t)), need) for t in each_time(group))


def in_its_turn(x):
    """Include a launch in the sequence unless it was a retry or failed its set check."""
    return x.get("made_again") != "again" and not x.get("refused")


def turns(launches):
    """Return eligible launch start times, using an empty string for a missing time."""
    return [x.get("start") or "" for x in launches if in_its_turn(x)]


NO_START = timedelta.min
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


@lru_cache(maxsize=4096)
def timestamp(start):
    """Use one instant for recency, launch order and turns, preserving the printed start."""
    try:
        stamp = re.sub("[Zz]$", "+00:00", start)
        if week := re.match(r"^(\d{4})-?W(\d\d)(?:-?(\d))?", stamp):
            day = datetime.fromisocalendar(int(week[1]), int(week[2]), int(week[3] or 1))
            stamp = day.date().isoformat() + stamp[week.end():]
        stamp = re.sub(r"^(\d{4})(\d\d)(\d\d)", r"\1-\2-\3", stamp)
        stamp = re.sub(r"([ Tt])(\d\d)(\d\d)(\d\d)", r"\1\2:\3:\4", stamp)
        stamp = re.sub(r"([ Tt])(\d\d)(\d\d)", r"\1\2:\3", stamp)
        if len(stamp) > 10:
            stamp = re.sub(r"([+-]\d\d)$", r"\1:00", stamp)
            stamp = re.sub(r"([+-]\d\d)(\d\d)$", r"\1:\2", stamp)
        t = datetime.fromisoformat(re.sub(r"[.,](\d+)", lambda m: "." + m[1][:6].ljust(6, "0"), stamp))
        return (t if t.tzinfo else t.replace(tzinfo=timezone.utc)) - EPOCH
    except (ValueError, OverflowError):
        return NO_START


def in_company(numbers, others=()):
    """Check whether runtimes took turns on the same machine, model and task in one set. Also try equal-length suffixes if launch counts differ.
    The others argument includes launches without results that still count in the sequence, such as cache builds."""
    sets, more = defaultdict(dict), defaultdict(set)
    def instants(n):
        return {timestamp(t) for t in n["told"]["turns"] if t} - {NO_START}
    for x in others:
        if x.get("apart") or not in_its_turn(x) or not x.get("start"):
            continue
        side = x.get("runtime"), x.get("program"), (x.get("file") or {}).get("mark"), x.get("release")
        stamp = timestamp(x["start"])
        if stamp == NO_START:
            continue
        sets[x.get("set"), x.get("machine"), x.get("model"), x.get("task")].setdefault(side, set()).add(stamp)
        more[x.get("set"), x.get("machine"), x.get("model"), x.get("task"), side, x.get("context"), encode(x["settings"])].add(stamp)
    for n in numbers:
        side = n["runtime"], n["program"], n["file"]["mark"], n["release"]
        if not n["apart"]:
            sets[n["session"], n["machine"], n["model"], n["task"]].setdefault(side, set()).update(instants(n))
    for n in numbers:
        side = n["runtime"], n["program"], n["file"]["mark"], n["release"]
        mine = sorted({*instants(n), *more[n["session"], n["machine"], n["model"], n["task"], side, n["context"], encode(n["settings"])]})
        beside = sets[n["session"], n["machine"], n["model"], n["task"]]
        n["told"]["in_company"] = not n["apart"] and any(alternate(mine[-k:], sorted(its)[-k:]) for side, its in beside.items() if side[0] != n["runtime"] for k in (0, min(len(mine), len(its))))


def alternate(a, b):
    """Check that each complete pair of starts contains both runtimes and that both orders occur. Simultaneous starts cannot establish an order."""
    if not set(a).isdisjoint(b):
        return False
    sides = [side for _, side in sorted((start, side) for side, starts in enumerate((a, b)) for start in starts)]
    rounds = {tuple(sides[i:i + 2]) for i in range(0, len(sides), 2)}
    return {(0, 1), (1, 0)} <= rounds and not {(0, 0), (1, 1)} & rounds


def told(launches, w):
    """What the list `cautions` asks of a number. A text is that of its newest launch that says it."""
    texts = {}
    for x in reversed(launches):
        for k, text in (x.get("first_token") or {}).items():
            texts.setdefault(k, text)
    own, facts = {}, {}
    for x in launches:
        own.update((encode(e), e) for e in x.get("for_order") or ())
        facts.update((k, v) for k, v in (x.get("order_facts") or {}).items() if k not in facts)
    return dict(first_token=texts, drawn=any(x.get("drawn") for x in launches), empty_context=any(x.get("empty_context") for x in launches),
                own=list(own.values()), facts=facts, repairs={x["before_repair"] for x in launches if x.get("before_repair")}, starts=[x.get("start") or "" for x in launches],
                prompt_tokens=w["prompt_tokens"], reply_tokens=w["reply_tokens"])


def engine_speeds(group, w):
    """Use one clock throughout an estimated number, even for fully timed launches."""
    m = F.PROMPT_SPEED
    beside = [run["values"].pop(m, None) for run in w["launches"]]
    for run, (_, values, passes, _) in zip(w["launches"], group):
        speeds = [v.get("engine") for how in CLOCKS for v in values.get((m, how), ())]
        if speeds and len(speeds) == len(passes) and all(map(valid, speeds)):
            run["values"][m] = middle(speeds)
            w["own"] = [m]
    estimates = (v for _, values, _, _ in group for v in values.get((m, "estimate"), ()))
    if "own" not in w and None not in beside and all(map(near, estimates)):        # no engine clock, and every pass was timed or nearly so
        for run, v in zip(w["launches"], beside):
            run["values"][m] = v


def watch(launches, counted, medians, result, need):
    w = dict(order=launches[0].get("order"), way={}, out={}, launches=medians,
             complete={m: not warning(v, need) for m, v in result.items()})
    if all(x.get("builds") for x in launches):
        w["builds"] = sorted({b for x in launches for b in x["builds"]})
    ways = defaultdict(set)
    for x in launches:
        for k, v in (x.get("way") or {}).items():
            if v is not None:
                ways[k].add(v)
        for k, v in (x.get("out") or {}).items():
            w["out"].setdefault(k, v)
        if x.get("doubt"):
            w.setdefault("doubt", x["doubt"])
        for k in ("guest", "refused", "lab", "false_stamp", "paused"):
            if x.get(k):
                w[k] = True
    w["way"] = {k: " and ".join(sorted(v)) for k, v in ways.items()}
    for k in ("prompt_tokens", "reply_tokens"):
        tokens = [p[k] for p in counted if type(p.get(k)) in (int, float) and isfinite(p[k])]
        w[k] = middle(tokens) if tokens else None
    return w


def origins(known, x):
    order = ("name", "asked", "list", "record")
    for f, origin in (x.get("known") or {}).items():
        if origin:
            known[f] = min(origin, known.get(f, "record"), key=lambda o: order.index(o) if o in order else 2)


def without_an_end(group):
    """Did the engine run on after the last token asked for, in all or in some of the counted passes? Such a number has no whole time:
    one of the other passes alone would stand for fewer passes than its other values do."""
    cut = [bool(p.get("ran_on")) for _, _, passes, _ in group for p in passes]
    if any(cut):
        for _, values, _, _ in group:
            for pair in [k for k in values if k[0] == F.TOTAL]:
                del values[pair]
        return "all" if all(cut) else "some"


def first_text(passes):
    """Only counted passes with a prompt reading can name its clock."""
    clocks = {bool(p.get("first_text")) for p in passes if (p.get("values") or {}).keys() & {F.FIRST, F.PROMPT_SPEED}}
    return clocks == {True}


def votes(values):
    """What a launch says for the comparison of two releases: the middle of its timed passes, or of its estimates of a speed where each lies between two near ends."""
    close = {m: found for (m, how), found in values.items() if how == "estimate" and m.endswith("_tps") and all(map(near, found))}
    timed = {m: found for (m, how), found in values.items() if how == "timed"}
    return {m: middle(p["v"] for p in found) for m, found in {**close, **timed}.items()}


def aggregate(group, ident, machine, answers, measures):
    launches = [x for x, *_ in group]
    first = launches[0]
    n = {f: first.get(f) for f in F.DETAIL}
    mark = first["file"]["mark"]
    checks = answers.get(mark, {})
    description = checks.get("text") or ("checked" if checks.get("ok") else "failed the check")
    need = machine.get("complete") or {}
    need = need.get(first["processor"], need.get("*", {}))
    samples, ran_on = defaultdict(dict), without_an_end(group)
    known, faults, runs, counted = {}, Counter(), [], []
    for i, (x, values, passes, invalid) in enumerate(group):
        counted.extend(passes)
        faults.update(invalid)
        for pair, observations in values.items():
            samples[pair][i] = observations
        runs.append(dict(id=x["id"], start=x.get("start"), values=votes(values)))
        origins(known, x)
    result = combined(samples)
    if first_text(counted): n["first_text"] = True
    w = watch(launches, counted, runs, result, need)
    if result.get(F.PROMPT_SPEED, {}).get("how") == "estimate":
        engine_speeds(group, w)
    sources = [s for x in launches for s in x.get("source") or ()]
    notes = [note for x in launches for note in x.get("notes") or ()]
    notes.extend(f"{measures[m]['label']}: no usable value in {faults[m]} of {len(counted)} passes"
                 for m in measures if faults[m])
    n.update(id=ident, start=launches[-1].get("start"), session=n.pop("set"), known=known,
             runs=len(group), passes=len(counted), reply_tokens=w["reply_tokens"], watch=w, told=dict(told(launches, w), grade=grade(group, machine), whole=whole(group, need), turns=turns(launches), ways=sorted({encode([x.get("ran_as"), x.get("context")]) for x in launches})),
             asides=sorted({a for x in launches for a in x.get("asides") or ()}),
             records=sum(len(x.get("records") or x.get("source") or ()) for x in launches),
              source=next(iter(sources), None), notes=list(dict.fromkeys(notes)),
             answers=description if checks else None, checked=checks.get("ok"), uncompared=bool(checks.get("uncompared")), alone=all(x.get("alone") for x in launches), values=result, required=need)
    n["complete"], n["ran_on"] = not warning(n, need), ran_on
    if any(x.get("bits_told") for x in launches):
        n["labels"] = list(dict.fromkeys(x["bits_label"] for x in launches if x.get("bits_label")))
    return n

def partition(groups):
    for signature, entries in groups.items():
        marks = {x.get("program_mark") for x, *_ in entries if x.get("program_mark")}
        split = len(marks) > 1
        for item in entries:
            mark = item[0].get("program_mark") if split else None
            yield (*signature, mark or ""), item


def invalid_reason(x):
    if x.get("broken"):
        return x["broken"]
    for f in F.REQUIRED:
        if x.get(f) in (None, ""):
            return f"The record does not say its {f}"
    if not x["file"].get("mark"):
        return "The record does not identify the file"
    if not x["passes"]:
        return "No pass on record"
    if not any(p and p.get("counts") for p in x["passes"]):
        return "No pass of it counts: " + ((x["passes"][0] or {}).get("why") or "No usable value")

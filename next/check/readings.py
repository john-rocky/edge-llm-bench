"""Check each pass and combine the readings of the same kind."""
from fractions import Fraction
from math import isfinite
from statistics import median
from sys import float_info


def positive(v):
    return type(v) in (int, float) and v > 0 and isfinite(v)

def present(value):
    # False and zero are observations too.
    return value is not None and value != "" and value != [] and value != {}

def printed(value):
    return float(format(value, ".7g")) if type(value) in (int,float) else value

def endpoint(value, key):
    if key == "v" or value.get("how") != "estimate":
        return value["v"]
    return value.get(key)


def readings(p, measures):
    data = {m:v for m,v in (p.get("values") or {}).items() if isinstance(v,dict) and positive(v.get("v"))}
    for m,v in data.items():
        if "made" in v and (m != "total_ms" or v["made"] is not True):         # only a whole time is added up
            data[m] = {k:x for k,x in v.items() if k != "made"}
    for m in {"decode_tps","prefill_tps"} & data.keys():
        if data[m].get("how") == "estimate":
            for key in ("low","high"):
                if data[m].get(key) is not None and data[m][key] <= 0:
                    data[m] = dict(data[m], **{key:None})
    if p.get("total_unavailable"):
        data.pop("total_ms", None)
    else:
        whole_reply(p, data)
    return data if measures is None else {m:v for m,v in data.items() if m in measures}


def whole_reply(p, data):
    """Use a pass's own time. Only a pass without a decision needs the rate calculation."""
    n, delay, rate = p.get("reply_tokens"), data.get("ttft_ms"), data.get("decode_tps")
    if "total_ms" not in data and positive(n) and n >= 1 and delay and (rate or n == 1):
        rate = rate if n != 1 else {"v": 1}

        def total(d, r):
            dt, speed = endpoint(delay, d), endpoint(rate, r)
            if not positive(dt) or not positive(speed):
                return None
            ms = Fraction(str(dt)) + (Fraction(str(n)) - 1) * 1000 / Fraction(str(speed))
            return float(ms) if ms <= float_info.max else None

        kinds = {v.get("how") for v in (delay,rate)}
        how = "estimate" if "estimate" in kinds else "outside" if "outside" in kinds else "timed"
        if ms := total("v","v"):
            data["total_ms"] = dict(v=ms, low=total("low","high"), high=total("high","low"), how=how, made=True)
    value = data.get("total_ms")
    if value and value.get("how") == "estimate":
        value = data["total_ms"] = dict(value, **{k: None for k in ("low","high") if not positive(value.get(k))})
    outside = p.get("outside")
    if isinstance(outside, dict):
        fit_call(data, value, delay, outside)


def fit_call(data, value, delay, outside):
    """Check a pass supplied directly to the table against its text and return times."""
    start, last, end = (outside.get(k) if positive(outside.get(k)) else None
                        for k in ("first_text_ms", "last_text_ms", "end_ms"))
    earliest = endpoint(delay, "low") if delay else None
    low = max(start or 0, last or 0, earliest if positive(earliest) else 0)
    if (start and last and start > last) or (end and low > end):
        data.pop("total_ms", None)
        return
    if end:
        data["total_ms"] = dict(v=end, how="timed")
        return
    if not value:
        return
    high = None
    if value.get("how") == "estimate":
        low = max(low, value.get("low") or 0)
        high = value.get("high")
        value = dict(value, low=low or None, high=high)
    if high and max(low, value["v"]) > high:
        del data["total_ms"]
    else:
        ms = max(low, value["v"])
        data["total_ms"] = dict(value, v=ms)


def middle(values):
    return None if None in values else median(values)


def summarize(groups, how, memory):
    """Keep launch votes separate from the runs used to test an order."""
    passes = [v for group in groups for v in group]
    votes = [median(v["v"] for v in group) for group in groups]
    value = dict(v=median([v["v"] for v in passes] if memory else votes),
                 how=how, runs=len(groups), passes=len(passes), low=min(votes), high=max(votes))
    # With a single start the passes themselves are the runs.
    runs = groups if len(groups) > 1 else [[v] for v in passes]
    if any(v.get("no_engine") for v in passes):
        value["no_engine"] = True
    if how == "estimate":
        limits = []
        for end, extreme in (("low", min), ("high", max)):
            # An end of the number is made as the number is: the middle of each start, then the middle of these.
            value[end] = middle([endpoint(v, end) for v in passes] if memory else [middle([endpoint(v, end) for v in group]) for group in groups])
            votes_at_end = [middle([endpoint(v, end) for v in run]) for run in runs]
            limits.append(None if None in votes_at_end else extreme(votes_at_end))
        shown = [median(v["v"] for v in run) for run in runs]
    elif value.get("no_engine"):
        shown = [median(v["v"] for v in run) for run in runs]
        limits = min(shown), max(shown)
    else:
        def clock(group):
            return median(v.get("order", v["v"]) for v in group)
        shown = [clock(run) for run in runs]
        limits = min(shown), max(shown)
        if any("order" in v for v in passes):
            value["order"] = dict(v=median(map(clock, groups)), low=limits[0], high=limits[1])
    return value, (*limits, min(shown), max(shown))

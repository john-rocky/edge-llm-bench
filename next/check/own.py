"""Launch evidence used only to ask whether a pair has a stated order."""
from collections import defaultdict, namedtuple
from statistics import median
from .limits import ahead, exact, multiplier

Entry = namedtuple("Entry", "owner text percent unless times sooner fastest")
ACCESS = {"file not public", "whether anybody can download the model file is not known"}


def collect(launches):
    entries, facts = [], {}
    for launch in launches:
        for entry in launch.get("for_order") or ():
            if launch["file"].get("public") is True and entry["says"] in ACCESS:
                continue
            if entry not in entries:
                entries.append(entry)
        for key, value in (launch.get("order_facts") or {}).items():
            facts.setdefault(key, value)
    return entries, facts


def applicable(n, measure, view):
    return (e for e in n.entries if (not e.get("one_day") or view.get("one_day"))
            and measure in e["measures"])


def settled(numbers, measure, view):
    """Compare entire sets of reply warnings, separately for each shown row."""
    rows = defaultdict(list)
    for n in numbers:
        words = {e["says"] for e in applicable(n,measure,view) if e.get("shared")}
        rows[n.row].append((n, words))
    result = set()
    for row in rows.values():
        words = row[0][1]
        if (words and len({n.rt for n,_ in row}) >= 2
                and all(other == words for _,other in row)):
            result.update(n for n,_ in row)
    return result


def step(n, other, steps):
    if (n.x.get("set") == other.x.get("set")
            and all("steady_load" in x.order_facts for x in (n,other))):
        # What ran beside both in turns held both back: the means count, not the most of one.
        load = exact(n.order_facts["steady_load"]) - exact(other.order_facts["steady_load"])
    else:
        load = exact(n.order_facts.get("load", 0))
    return next((p for cores,p in reversed(steps) if exact(cores) <= load), None)


def warmer(n, other, steps):
    """The step for how much warmer a number started than the other, or None where nothing is asked."""
    mine, theirs = ([exact(c) for c in x.order_facts.get("start_c") or ()] for x in (n,other))
    if not mine or not theirs:
        return None
    more = median(mine) - median(theirs)
    # Within the spread of either number the middles say only which launch was the middle one.
    if more <= max(max(starts)-min(starts) for starts in (mine,theirs)):
        return None
    return next((s for s in reversed(steps) if exact(s[0]) <= more), None)


def largest_only(entries):
    """Two entries never raise the best run together: the larger one counts, of two alike the first."""
    best = max((e for e in entries if e.fastest is not None), key=lambda e: exact(e.fastest), default=None)
    return [e for e in entries if e.fastest is None or e is best]


def requests(n, other, lead, role, shared):
    """Keep the strongest request per sentence, in first occurrence order."""
    chosen = {}
    for e in applicable(n,lead.m,lead.view):
        if e.get("as", role) != role:
            continue
        if e.get("shared") and n in shared:
            continue
        if any(other.order_facts.get(k, False) != v for k,v in e.get("against", {}).items()):
            continue
        percent = e.get("percent")
        if isinstance(percent, list):
            percent = step(n, other, percent)
            if percent is None:
                continue
        if lead.high and "sooner" in e:
            continue
        if role == "ahead" and ("fastest" in e or "warmer" in e):
            continue  # Both say how good the number behind could be, and nothing of the one ahead.
        times = e.get("times")
        if "warmer" in e:
            found = warmer(n, other, e["warmer"])
            if found is None:
                continue
            times = found[1]  # Null leaves an entry without a percent, which no lead is enough for.
        text, fastest = e["says"], e.get("fastest")
        # An entry with a percent is asked before one with `fastest`, so neither replaces the other.
        key = text, fastest
        if key in chosen:
            previous = chosen[key].percent
            if previous is None or (percent is not None and percent <= previous):
                continue
        chosen[key] = Entry(n, text, percent, e.get("unless"), times, e.get("sooner"), fastest)
    return largest_only(chosen.values())


def scale(value, factor, high):
    return value * exact(factor) if high else value / exact(factor)


def apply(entries, lead, width):
    """Try removing all occasional loads at once, before asking their limits."""
    conditional = [e for e in entries if e.unless is not None]
    if not conditional or isinstance(lead.factor, str):
        return entries
    values = dict(zip((lead.x,lead.y),lead.values()))
    for n in values:
        # All entries of a number speak of the same launches, so only the largest scales it.
        factors = [exact(e.unless) for e in conditional if e.owner is n]
        if factors:
            values[n] = scale(values[n], max(factors), lead.high)
    if ahead(lead.high, values[lead.x], values[lead.y], multiplier(width)*lead.factor):
        return [e for e in entries if e.unless is None]
    return entries


def moved(value, n, changes, high, best=False):
    """All factors come before the time taken off. `fastest` is a factor of the best run alone."""
    for e in changes:
        if e.owner is n and e.times is not None:
            value = scale(value, e.times, high)
        if e.owner is n and best and e.fastest is not None:
            value = scale(value, e.fastest, high)
    for e in changes:
        if e.owner is n and e.sooner is not None:
            value -= exact(e.sooner)
    return value

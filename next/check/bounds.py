"""Separate individual challenges to a mark from combined doubts and order limits."""
from collections import namedtuple
from decimal import Decimal, ROUND_HALF_UP, localcontext
from math import isfinite
from .limits import ahead, clock, exact, end, ends, label, value_text

ESTIMATE = {"because": "the number shown is an estimate"}
Challenge = namedtuple("Challenge", "doubts losses weak")
CLOCK_MEASURES = {"decode_tps", "prefill_tps", "ttft_ms"}


def reading(line, high):
    return end(line.get("high" if high else "low"), high), line


def farthest(n, m, high, order, lines, condition):
    # A shared condition replaces the ordinary choices on each side that has it.
    choices = [reading(line, high) for line in lines
               if condition is not None and line.get("with") == condition]
    if not choices:
        if order:
            choices.append((ends(n, m, True)[high], None))
        else:
            choices.append((exact(n.values[m]["v"]), None))
            if n.values[m]["how"] == "estimate":
                choices.append((ends(n, m)[high], ESTIMATE))
        choices.extend(reading(line, high) for line in lines if line.get("with") is None)
    return (max if high else min)(choices, key=lambda pair: pair[0])


def sentence(b, m, n, reading, better, prefix):
    """Compare unrounded values to choose the direction. Use the supplied direction only for an unknown bound."""
    value, line = reading
    known, shown = isfinite(value) and value > 0, exact(n.values[m]["v"])
    if known:
        better = (value > shown) == (b.measures[m].get("better") == "high")
    word = b.measures[m].get("improved", "better") if better else b.measures[m].get("worse", "worse")
    if not known:
        what = f"could be {word}"
    elif value == shown:
        what = "as shown"
    elif (text := value_text(b,n,m,value)) == value_text(b,n,m):
        what = f"could be a little {word} than shown"
    else:
        what = f"could be {word}, at {'an estimated ' if line.get('estimated') else ''}{text}"
    who = label(b,n) + ": " if prefix else ""
    return f"{who}{what} ({line['because']})"


def second_only(line):
    """An unconditional factor replaces the line's explicit low and high."""
    return line.get("with") is None and line.get("times") is not None


def seconds_text(seconds):
    with localcontext() as ctx:
        ctx.prec = 2
        ctx.rounding = ROUND_HALF_UP
        return format(Decimal(str(seconds)).normalize(), "f")


def outside(x, m, high):
    """Express the delay at the adverse end so it can compete with list factors."""
    clocks = x.order_facts.get("clocks", {})
    seconds = clocks.get("outside_s")
    if seconds is None or seconds <= 0 or (m == "prefill_tps" and clocks.get("prompt_timed")):
        return
    base = ends(x,m,True)[not high]
    if not isfinite(base) or base <= 0:
        return
    if m == "ttft_ms":
        times = 1 + 1000 * exact(seconds) / base
    elif m in ("prefill_tps","decode_tps"):
        tokens = x.prompt if m == "prefill_tps" else x.reply
        if tokens is None or tokens <= 0:
            return
        times = exact(tokens) / (exact(tokens) + base * exact(seconds))
    else:
        return
    reason = f"{seconds_text(seconds)} s of each call stand in none of its times"
    return dict(times=times, because=reason)


def earlier(x, y, m, high):
    """Only the excess fall of the trailing number can erode the lead."""
    front = x.order_facts.get("clocks", {})
    back = y.order_facts.get("clocks", {})
    fall = exact(back.get("fall", {}).get(m,1))
    other = exact(front.get("fall", {}).get(m,1))
    slowed = exact(back.get("slowed", {}).get(m,1))
    if other <= 0 or slowed <= 0:
        return
    factor = fall / other / slowed
    if factor > 1:
        return dict(times=factor if high else 1 / factor, because="earlier passes were faster")


class Move:
    def __init__(self, line, high, base):
        self.line = line
        self.high = high
        self.base = base

    def apply(self, value):
        times = exact(self.line["times"])
        # A rival scales proportionally. The leader pays the same delay at
        # the adverse end, the centre and each run, even for an estimate.
        if self.base is None or value == self.base:
            return value * times
        if not self.high:
            return value + self.base * (times - 1)
        if not times:
            return 0
        delay_per_token = (1 / times - 1) / self.base
        return value / (1 + value * delay_per_token)


def moves(m, x, y, high):
    """Take only changes that shrink the lead, in the order they are said."""
    chosen = {}
    boost = earlier(x,y,m,high) if m in CLOCK_MEASURES else None
    delay = outside(x,m,high) if m in CLOCK_MEASURES else None
    for n, increase, fact in ((y,high,boost), (x,not high,delay)):
        lines = [line for _,line in n.bounds.get((m,"order"), ()) if second_only(line)]
        if fact:
            lines.append(fact)  # Keep the list's reason on a tie.
        farthest = exact(1)
        for line in lines:
            times = exact(line["times"])
            if (times > farthest if increase else times < farthest):
                base = ends(x,m,True)[not high] if n is x else None
                chosen[n], farthest = Move(line,high,base), times
    return chosen


def moved_words(b, m, changes, y):
    for n,move in changes.items():
        value = move.apply(exact(clock(n,m)))
        yield sentence(b,m,n,(value,move.line),n is y,True)


def alternatives(m, x, y, order):
    key = m, "order" if order else "best"
    entries = ((i, line, n) for n in (x,y) for i,line in n.bounds.get(key, ())
               if order or line.get("takes") != "weak mark"
               if not (order and second_only(line)))
    lines = {x: [], y: []}
    conditions = {None: None}
    for _,line,n in sorted(entries, key=lambda entry: entry[0]):
        lines[n].append(line)
        conditions[line.get("with")] = None
    if order and m == "decode_tps":
        for n in (x,y):
            rate = n.order_facts.get("clocks", {}).get("wall_reply_tps")
            if rate is not None and not any(line.get("with") == "wall clock" for line in lines[n]):
                lines[n].append({"with":"wall clock", "low":rate, "high":rate,
                                 "because":"by the wall clock"})
                conditions["wall clock"] = None
    return lines, conditions


def reasons(b, m, x, y, width, factor, order=False, wall=1):
    """Weaken the leader for order, strengthen the challenger for doubt."""
    lines, conditions = alternatives(m,x,y,order)
    if not any(lines.values()) and (order or all(n.values[m]["how"] != "estimate" for n in (x,y))):
        return []
    high = b.measures[m].get("better") == "high"
    better, worse = (y,x) if order else (x,y)
    said = {}
    for c in conditions:
        readings = {n: farthest(n,m,side,order,lines[n],c)
                    for n,side in ((better,high),(worse,not high))}
        sources = [line for _,line in readings.values() if line]
        if not sources:
            continue
        shared = c is not None and len(sources) == 2 and all(line.get("with") == c for line in sources)
        if order and c is not None and not shared:
            continue        # the order asks a clock only where it timed both
        f = 1 if shared and not order else factor
        scale = max(width,wall) if order and shared and c == "wall clock" else width
        wins = not isinstance(f,str) and ahead(high,readings[x][0],readings[y][0],scale*f)
        if (order and wins) or (not order and not wins):
            continue
        for n,item in readings.items():
            if item[1]:
                said[sentence(b,m,n,item,n is better,order or n is x)] = None
    return list(said)


def open_ends(b, m, n, high):
    value = n.values[m]
    sources = [line for _,line in n.bounds.get((m,"best"), ()) if line.get("takes") != "weak mark"]
    if value["how"] == "estimate":
        sources.insert(0, dict(value, **ESTIMATE))
    for line in sources:
        item = reading(line, not high)
        if not isfinite(item[0]) or (high and item[0] <= 0):
            yield sentence(b,m,n,item,False,False)


def taking(b, m, x, y, width, factor):
    """Only x's own lines can qualify it as a hidden challenger."""
    if isinstance(factor,str):
        return {}
    high = b.measures[m].get("better") == "high"
    best = {}
    target = exact(y.values[m]["v"])
    for _,line in x.bounds.get((m,"best"), ()):
        kind = line.get("takes")
        if kind not in ("mark", "weak mark"):
            continue
        item = reading(line, high)
        if not ahead(high,item[0],target,width*factor):
            continue
        if kind not in best or ahead(high,item[0],best[kind][0],1):
            best[kind] = item
    return best


def challenge(b, m, x, y, width, factor):
    """Can x take y's mark? A weak line must wait for the other pairs."""
    doubts = reasons(b,m,x,y,width,factor)
    high = b.measures[m].get("better") == "high"
    losses = list(open_ends(b,m,y,high))
    best = taking(b,m,x,y,width,factor)
    weak = []
    if "mark" in best:
        losses.append(sentence(b,m,x,best["mark"],True,True))
    elif "weak mark" in best:
        weak.append(sentence(b,m,x,best["weak mark"],True,True))
    return Challenge(doubts, losses, weak)

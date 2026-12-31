"""What a number could be at, by the list `bounds` and by the ends of an estimate, beside the value that is shown: who loses a mark by that, and which order is not stated."""
from collections import defaultdict
from decimal import ROUND_HALF_UP, Decimal
from importlib import import_module
from math import inf, prod

prefix = __package__ + "." if __package__ else ""
F = import_module(prefix + "fields")
output = import_module(prefix + "output")
scoring = import_module(prefix + "scoring")
exact = scoring.exact

MARK, WEAK = "mark", "weak mark"            # what one line takes from another runtime by itself
ESTIMATE = {"because": "the number shown is an estimate"}
WALL = {"because": "by the wall clock", "with": "wall clock", "for": "order"}
EARLIER = "earlier passes were faster"


class Bounds:
    """Index bounds by result, measure and purpose using launch IDs relative to this checkout's results/raw."""
    def __init__(self, table):
        self.table, self.lines, self.places = table, defaultdict(list), {}
        self.doubtful = set()                   # (view, measure, the id of a number) that all lines together put behind another one, a shown or a hidden one
        self.lost, self.doubts = {}, {}         # by a compared pair (scoring.of): {a number: the sentences} for those that lose their mark by it, and for those that all lines together put behind
        for line in (table.lists.get("bounds") or {}).values():
            self.places[line["id"]] = len(self.places)
            if line["launch"] in table.known:
                self.lines[table.known[line["launch"]], line["measure"], line.get("for") or "best"].append(line)

    def measure(self, m):
        return self.table.catalog["measure"][m]

    def high(self, m):
        return self.measure(m)["better"] == "high"

    def label(self, n):
        return self.table.catalog["runtime"][n["runtime"]]["label"]

    def said(self, n, m, what):
        """Combine bounds for this result, excluding weak marks. For rankings, moved handles unconditional multipliers separately."""
        lines = [line for line in self.lines.get((n["id"], m, what), ()) if line.get("takes") != WEAK and not (what == "order" and line.get("times") and not line.get("with"))]
        whole = clocks(n).get("wall_reply_tps") if what == "order" and m == F.SPEED else None
        return lines if whole is None or any(line.get("with") == WALL["with"] for line in lines) else [*lines, dict(WALL, low=whole, high=whole)]

    def end(self, n, m, what, condition, best):
        """(how far a number could be to its better or its worse side, the line that says so, was it measured under the condition). No line where it is the value itself.
        Under a condition the lines that were measured under it stand alone, in the place of the value and of all other lines."""
        top, lines, value = best == self.high(m), self.said(n, m, what), n["values"][m]
        held = [line for line in lines if condition and line.get("with") == condition]
        if what == "order":
            ends = [(scoring.ends(scoring.ordered(value))[-1 if top else 0], None)]
        else:
            ends = [(exact(value["v"]), None), (scoring.ends(value)[-1 if top else 0], ESTIMATE)]
        ends = [] if held else ends
        ends += [(bound(line, top), line) for line in held or [line for line in lines if not line.get("with")]]
        return (*(max if top else min)(ends, key=lambda e: e[0]), bool(held))

    def asked(self, first, second, m, together=False, percents=(), order=False):
        """How many times better each of the two has to be to be ahead: beyond the width and these percents, and what is allowed for the pair. together: both were measured under one condition, nothing is allowed for that."""
        width, both = scoring.shared(self.table, first, second, m, self.table.order_width(first, second, m) if order else None)
        alike = scoring.percent(max(width.get("percent", 0), *percents, 0)) * (1 if together else prod(scoring.percent(line.get("percent", 0)) for line in both))
        return [alike if together else inf if isinstance(limit, str) else alike * limit for limit, _ in scoring.adjustments(self.table, first, second, m)]

    def times(self, m, better, worse):
        x, y = (better, worse) if self.high(m) else (worse, better)
        return inf if x == inf or y <= 0 else x / y

    def scenes(self, first, second, m, what, percents=()):
        """All lines read together: one number at its worse end against another one at its better end, under each condition in which one of the two was measured:
        (how many times the second one is the better one, the factor that it takes to be ahead, the first one's, [(whose, the sentence)])."""
        lines = self.said(first, m, what) + self.said(second, m, what)
        if not lines and (what == "order" or not any(n["values"][m]["how"] == "estimate" for n in (first, second))):
            return
        conditions = dict.fromkeys(line["with"] for line in sorted(lines, key=lambda line: self.places.get(line.get("id"), len(self.places))) if line.get("with"))
        for condition in (None, *conditions):
            (worst, mine, alone), (best, theirs, too) = self.end(first, m, what, condition, False), self.end(second, m, what, condition, True)
            if what == "order" and condition and not (alone and too):           # an order is asked by a clock that timed both, or not at all
                continue
            if mine or theirs:
                asked = self.asked(first, second, m, alone and too and what != "order", percents if condition else (), what == "order")
                yield self.times(m, best, worst), asked[1], asked[0], [(n, self.says(n, m, end, line, n is second)) for n, end, line in ((second, best, theirs), (first, worst, mine)) if line]

    def falls(self, a, b, m):
        """{the id of a number that the other one could be ahead of: the sentences}, all lines read together"""
        found = {}
        for n, other in ((a, b), (b, a)):
            words = [w if who is n else f"{self.label(other)}: {w}" for times, asked, _, said in self.scenes(n, other, m, "best") if times > asked for who, w in said]
            if words:
                found[n["id"]] = list(dict.fromkeys(words))
        return found

    def gone(self, ahead, behind, m, percents=()):
        """The sentences for a lead that is gone once the lines for the order are read. percents: what the lines of `cautions` ask of it; where one clock timed both, the lead by that clock has to be beyond them too."""
        return dict.fromkeys(f"{self.label(who)}: {w}" for times, _, asked, said in self.scenes(ahead, behind, m, "order", percents) if times * asked >= 1 for who, w in said)

    def beaten(self, n, pair):
        """Is n behind in this pair by the numbers that are printed? What a line says of the other one alone is no reason here."""
        return n["id"] in set(scoring.losses(pair)) - self.lost.get(scoring.of(pair), {}).keys()

    def says(self, n, m, end, line, better):
        """Describe the alternative value. Compare unrounded values to determine the direction unless the bound is unknown."""
        measure, value = self.measure(m), n["values"][m]["v"]
        known, shown = end is not None and 0 < end < inf, exact(value)
        if known and end == shown:
            return f"as shown ({line['because']})"
        better = (end > shown) == self.high(m) if known else better
        way = measure.get("improved" if better else "worse") or ("better" if better else "worse")
        if not known:
            return f"could be {way} ({line['because']})"
        printed = output.formatted(end, measure)
        if printed == output.formatted(value, measure):
            return f"could be a little {way} than shown ({line['because']})"
        return f"could be {way}, at {'an estimated ' if line.get('estimated') else ''}{printed} ({line['because']})"

    def left_out(self, ahead, behind, m, end):
        """Return ranking factors for time missing from the leader's clocks and for any extra slowdown in the trailing result's later passes."""
        mine, its, high, found = clocks(ahead), clocks(behind), self.high(m), {}
        if m not in F.BY_PROGRAM:       # Apply clock corrections only to the two speeds and first-token latency.
            return found
        seconds = 0 if m == F.PROMPT_SPEED and mine.get("prompt_timed") else exact(mine.get("outside_s", 0))
        tokens = ahead["told"]["prompt_tokens" if m == F.PROMPT_SPEED else "reply_tokens"]
        if seconds and 0 < end < inf and (tokens or not high):
            times = 1 / (1 + seconds * end / exact(tokens)) if high else 1 + 1000 * seconds / end
            found[ahead["id"]] = times, f"{two_digits(seconds)} s of each call stand in none of its times"
        fall = exact(its.get("fall", {}).get(m, 1)) / exact(mine.get("fall", {}).get(m, 1)) / exact(its.get("slowed", {}).get(m, 1))
        if fall > 1:
            found[behind["id"]] = fall if high else 1 / fall, EARLIER
        return found

    def moved(self, ahead, behind, m, end):
        """Return adjustment functions for the leader and its rival, plus the reasons for the adjustments.
        Combine list and clock evidence. Scale the rival directly and apply the delay inferred at the leader's worst bound to each of its values."""
        found, said, left = [], [], self.left_out(ahead, behind, m, end)
        for n, better in ((behind, True), (ahead, False)):
            up = better == self.high(m)         # only what makes the lead smaller
            lines = [(exact(line["times"]), line) for line in self.lines.get((n["id"], m, "order"), ()) if line.get("times") and not line.get("with")]
            lines += [(times, {"because": because}) for times, because in (left[k] for k in (n["id"],) if k in left)]
            times, line = (max if up else min)(lines, key=lambda e: e[0], default=(1, None))
            if (times > 1) != up:
                times, line = 1, None
            found.insert(0, slower(times, end, self.high(m)) if n is ahead else lambda v, times=times: v * times)
            if line:
                said.append(f"{self.label(n)}: {self.says(n, m, found[0](exact(scoring.ordered(n['values'][m])['v'])), line, better)}")
        return found, said

    def unknown(self, n, m):
        """The sentences of a number whose own worse end nobody knows."""
        side, value = "low" if self.high(m) else "high", n["values"][m]
        known = lambda v: v is not None and (side == "high" or v > 0)
        lines = [ESTIMATE] if value["how"] == "estimate" and not known(value[side]) else []
        lines += [line for line in self.said(n, m, "best") if not known(line.get(side))]
        return [self.says(n, m, None, line, False) for line in lines]

    def taken(self, n, x, m, kind):
        """[the sentence] where one line of x puts it ahead of n by itself, every other value as it is shown. Of several lines the one with the best end."""
        top = self.high(m)
        found = [(bound(line, top), line) for line in self.lines.get((x["id"], m, "best"), ()) if line.get("takes") == kind]
        if found:
            end, line = (max if top else min)(found, key=lambda e: e[0])
            if self.times(m, end, exact(n["values"][m]["v"])) > self.asked(n, x, m)[1]:
                return [f"{self.label(x)}: {self.says(x, m, end, line, True)}"]
        return []

    def withdraw(self, pair, lost):
        """Write into a compared pair who loses its mark by this."""
        self.lost.setdefault(scoring.of(pair), {}).update(lost)
        if lost:
            pair["veto"] = [i for i in (pair["b"], pair["a"]) if i in lost or i in pair.get("veto", ())]

    def lay(self, pair, a, b, m):
        """What a compared pair takes by an open end of a number itself and by one line of the other one."""
        behind = scoring.losses(pair)
        words = {n["id"]: self.unknown(n, m) + self.taken(n, x, m, MARK) for n, x in ((a, b), (b, a)) if n["id"] not in behind}
        self.withdraw(pair, {i: said for i, said in words.items() if said})
        self.doubts[scoring.of(pair)] = found = self.falls(a, b, m)
        self.doubtful.update((pair["view"], m, i) for i in found)

    def taker(self, n, tried, m):
        """The number of another runtime that takes the mark of n, the best one of those that are asked, each with its own width and allowances: by the numbers that are printed,
        else by one line of its own. None: they all leave it."""
        by_line = lambda p, x: scoring.compared(p) and (self.taken(n, x, m, MARK) or (p["view"], m, n["id"]) in self.doubtful and self.taken(n, x, m, WEAK))
        return next((e for e in tried if self.beaten(n, e[0])), None) or next((e for e in tried if by_line(*e)), None)

    def finish(self, pairs, numbers, m):
        """The lines for a doubtful mark, once all pairs of a row are known: they take one that would not hold either with all other lines read together."""
        pairs = [p for p in pairs if scoring.of(p) in self.doubts]
        for p in pairs:
            a, b, behind = numbers[str(p["a"])], numbers[str(p["b"])], scoring.losses(p)
            words = {n["id"]: self.taken(n, x, m, WEAK) for n, x in ((a, b), (b, a)) if (p["view"], m, n["id"]) in self.doubtful and n["id"] not in behind}
            self.withdraw(p, {i: said for i, said in words.items() if said})


def clocks(n):
    """Return the recorded clock adjustments for this result."""
    return n["told"]["facts"].get("clocks", {})


def two_digits(seconds):
    """Round seconds to two significant digits, rounding halfway cases up."""
    v = Decimal(seconds.numerator) / Decimal(seconds.denominator)
    return f"{v.quantize(Decimal(1).scaleb(v.adjusted() - 1), rounding=ROUND_HALF_UP).normalize():f}"


def slower(times, end, high):
    """Infer a fixed delay by scaling the endpoint. Multiply values directly if the endpoint is infinite or a speed endpoint is nonpositive."""
    if times == 1 or end in (inf, -inf) or high and end <= 0:
        return lambda v: v * times
    added = (1 / times - 1) / end if high else end * (times - 1)
    return lambda v: v if v in (inf, -inf) or high and v <= 0 else 1 / (1 / v + added) if high else v + added


def bound(line, top):
    v = line.get("high" if top else "low")
    return exact(v) if v is not None else inf if top else -inf

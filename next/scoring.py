"""Score a set of pairs for one view and measure, in any display scope."""
from collections import defaultdict
from fractions import Fraction
from functools import lru_cache
from importlib import import_module
from itertools import product
from math import inf, prod
import re

F = import_module((__package__ + "." if __package__ else "") + "fields")
UNDECIDED = "an estimate that does not decide it"


def of(pair):
    """What a pair is remembered by."""
    return tuple(pair[k] for k in ("row", "view", "measure", "a", "b"))


def compared(pair):
    """Do the two stand against each other for the marks? An estimate that does not decide their order is no reason against that."""
    return pair["may"] or "for_best" in pair


def losses(pair):
    """The numbers of a pair that cannot be the best. Where only the order is not stated, `for_best` says which side is ahead."""
    side = pair.get("for_best", pair["order"]) if compared(pair) else None
    return {"a": (pair["b"],), "b": (pair["a"],)}.get(side, ()) + tuple(pair.get("veto", ()))


def as_shown(v):
    """A value without the ends of an estimate: the marks go by the numbers shown."""
    return dict(v, how="timed")


def ordered(v):
    """A value by the clock that an order is read from. The marks are read from the printed one."""
    return dict(v, **v["order"]) if "order" in v else v


def restate(table, pair, a, b, m, width):
    """The order of a compared pair where one of the two is ordered by another clock than it is printed by."""
    found = outcomes(table, a, b, m, [], defaultdict(set), read=ordered, width=width)
    order = next(iter(found)) if len(found) == 1 else "open"
    if pair["may"] and order != pair["order"]:
        pair.setdefault("for_best", pair["order"])
        pair.update(order=order, why=UNDECIDED if order == "open" else "")
        if pair["for_best"] == order:
            del pair["for_best"]
    elif pair["why"] == UNDECIDED and order != "open":         # the ends of an estimate leave it open by the printed speed alone
        pair.update(may=True, order=order, why="")
        if pair.get("for_best") == order:
            del pair["for_best"]


def ahead(pair):
    """The number that is ahead by the order of a pair, or by what its order would be without a reason against it."""
    side = pair["order"] if pair["order"] in ("a", "b") else pair.get("for_best")
    return pair.get(side)


def withhold(pair, reason):
    """State no order of a pair for this reason. The marks go on by what `order` was."""
    if pair["order"] != "same":
        pair.setdefault("for_best", pair["order"])
        pair.update(order="open", why="; ".join(filter(None, (pair["why"], reason))))


def winners(pairs, without=None):
    """The numbers that nobody is ahead of. without: {a pair (of): the numbers that lose by it only what the list `bounds` says}, which then does not count."""
    eligible, beaten = set(), set()
    for pair in pairs:
        if compared(pair) and not pair.get("strongest"):
            eligible.update((pair["a"], pair["b"]))
        beaten.update(set(losses(pair)) - set((without or {}).get(of(pair), ())))
    return eligible - beaten


@lru_cache(maxsize=8192, typed=True)
def exact(value):
    return Fraction(str(value))


@lru_cache(maxsize=1024, typed=True)
def percent(x):
    return 1 + exact(x) / 100


def adjustments(table, a, b, m):
    """For each possible winner its multiplier, or the missing evidence, and the lines that give it."""
    x, y = a[F.RESERVED_TOKENS], b[F.RESERVED_TOKENS]
    if x == y:
        return (1, ()), (1, ())
    ratio = exact(max(x, y)) / exact(min(x, y)) if x and y else None

    def line(runtime):
        return table.match("allowances", ratio, fact=F.RESERVED_TOKENS, runtime=runtime,
                           machine=a["machine"], processor=a["processor"], measure=m)

    rules = [line(n["runtime"]) for n in (a, b)]
    free = [r for r in rules if r.get("slower") == r.get("faster") == 0]
    if free:
        return (1, free), (1, free)

    def limit(field, missing):
        values = [(percent(r[field]), r) for r in rules if r.get(field) not in (None, "ratio")]
        if not values:
            return missing if "allowances" in table.lists else F.ALLOWANCES_MISSING, ()
        if field == "slower" and ratio and line("*").get("slower") == "ratio":
            values.append((ratio * exact(line("*").get("ratio_times", 1)), line("*")))
        least = min(value for value, _ in values)
        return least, [r for value, r in values if value == least]

    short = limit("slower", F.COST_UNKNOWN if ratio else F.UNRECORDED)
    long = limit("faster", F.UNMEASURED) if ratio else (1, ())
    return (short, long) if (x or 0) < (y or 0) else (long, short)


def receipt(allowances, width, x, y, high, both, limits):
    """What two shown values were compared with: the limit of the better side, 1 where they are equal."""
    told = dict(width=width.get("percent", 0),
                width_key="/".join(width.get(k, "*") for k in ("machine", "processor", "measure", "task")))
    limit, lines = (1, ()) if x == y else limits[0 if (x > y) == high else 1]
    if isinstance(limit, str):
        return told
    used = () if x == y else (*both, *lines)
    factor = float(format(float(limit * prod(percent(r.get("percent", 0)) for r in both if used)), ".7g"))
    ids = {r.get("id") for r in used}
    return dict(told, factor=int(factor) if factor.is_integer() else factor, by=[i for i in allowances if i in ids])


def ends(v):
    if v["how"] != "estimate":
        return [exact(v["v"])]
    return [exact(v[k]) if v[k] is not None else infinity
            for k, infinity in (("low", -inf), ("high", inf))]


def shared(table, a, b, m, width=None):
    """Return the ranking threshold or default table width, plus allowances for differences in day, unit or system."""
    return width or table.width(a, m), [table.match("allowances", fact=f, machine=a["machine"], processor=a["processor"], measure=m)
                               for f in F.DIFFERENCES if a[f] != b[f]]


def lead(a, b, m):
    """How many times the better one of two shown values is the other."""
    low, high = sorted(exact(n["values"][m]["v"]) for n in (a, b))
    return high / low


def needed(table, a, b, m):
    """How many times better `a` has to be than `b` for an order."""
    width, both = shared(table, a, b, m)
    return prod(percent(line.get("percent", 0)) for line in (width, *both)) * adjustments(table, a, b, m)[0][0]


def outcomes(table, a, b, m, why, effects, told=None, read=lambda v: v, width=None):
    """Compare endpoints at the supplied or default width. Record the mark calculation if told is supplied and a width is known."""
    place, (width, both) = table.width(a, m), shared(table, a, b, m, width)
    if not width and "widths" in table.lists:
        why.append("no width is known")
    factor = prod(percent(line.get("percent", 0)) for line in (width, *both))
    limits = adjustments(table, a, b, m)
    factors = [limit for limit, _ in limits]
    high = table.catalog["measure"][m]["better"] == "high"
    if told is not None and width:
        x, y = (exact(n["values"][m]["v"]) for n in (a, b))
        told.update(receipt(table.lists.get("allowances", {}), place, x, y, high, both, limits))
    results = set()
    for x, y in product(ends(read(a["values"][m])), ends(read(b["values"][m]))):
        if x == y:
            if all(isinstance(f, str) for f in factors):
                for reason in factors:
                    if reason not in why:
                        why.append(reason)
                    for item in (a, b):
                        effects[item["id"]].add(reason)
            results.add("same")
            continue
        side = 0 if (x > y) == high else 1
        limit, n = factors[side], (a, b)[side]
        if limit != 1 and not n[F.RESERVED_TOKENS]:
            effects[n["id"]].add(F.UNRECORDED)
        if isinstance(limit, str):
            if limit not in why:
                why.append(limit)
            if a[F.RESERVED_TOKENS] and b[F.RESERVED_TOKENS]:
                for item in (a, b):
                    effects[item["id"]].add(limit)
            continue
        ahead = max(x, y) > min(x, y) * factor * limit
        results.add("ab"[side] if ahead else "same")
    return results if width else set()


def near(table, a, b, m, at=None):
    """Why no order is stated of two values that a small fixed amount parts, however many percent that is. at: the two values, if not those of the numbers."""
    least = table.width(a, m).get("least", 0)
    if least and any(abs(x - y) <= exact(least) for x, y in ([at] if at else product(ends(ordered(a["values"][m])), ends(ordered(b["values"][m]))))):
        what = "first tokens" if m == F.FIRST else "two"
        return f"the {what} are {least:g} {table.catalog['measure'][m].get('unit', '')} or less apart"


def between_two(pairs, numbers, first):
    """By row and by the two runtimes, what for_page marks where the first runtime of the list is compared with one other alone."""
    sides = defaultdict(list)
    for p in pairs:
        runtimes = frozenset(numbers[str(p[k])]["runtime"] for k in ("a", "b"))
        if "row_b" not in p and first in runtimes:
            sides[p["row"], runtimes].append(p)
    return defaultdict(set, {key: winners(group) for key, group in sides.items()})


def right(n):
    """The counted share of right answers of a file: (9, 11) of a line that begins "9 of 11 right"."""
    found = re.match(r"([0-9]+) of ([0-9]+) right\b", n["answers"] or "")
    return tuple(map(int, found.groups())) if found and int(found[2]) else None


def right_answers(n, pairs, numbers, runtimes):
    """A mark names the rival whose file answers best, once that is more than 5 points better: one that is shown before one that is not."""
    mine, rivals, order = right(n), [], list(runtimes)
    for p in pairs if mine else ():
        if compared(p) and n["id"] in (p["a"], p["b"]) and n["id"] not in losses(p):
            other = numbers[str(p["b"] if p["a"] == n["id"] else p["a"])]
            theirs = right(other)
            if theirs and Fraction(*theirs) - Fraction(*mine) > Fraction(1, 20):
                rivals.append((bool(p.get("strongest")), -Fraction(*theirs), order.index(other["runtime"]), other["id"], theirs))
    if rivals:
        hidden, _, place, _, theirs = min(rivals)
        return "answers right: {} of {}; {}{}: {} of {}".format(*mine, runtimes[order[place]]["label"], ", in a number that is not shown" if hidden else "", *theirs)


def better_uncompared(pairs, numbers, m, high, width, wrong, apart=lambda a, b: False):
    """Only shown rivals in this row can withhold a mark without a comparison, and only those that are better by more than the width of the place. wrong: the ids of those whose value says nothing. apart: whether two numbers say nothing of each other."""
    def optimistic(n):
        value = n["values"][m]
        if value["how"] != "estimate":
            return value["v"]
        bound = value["high" if high else "low"]
        return bound if bound is not None else (inf if high else -inf)

    def better(x, y):
        return x > y if high else x < y

    def beyond(x, y):
        low, high = sorted((x, y))
        return inf in (-low, high) or exact(high) > exact(low) * percent(width)

    rivals = {}
    for p in pairs:
        if compared(p) or p.get("strongest") or "row_b" in p:
            continue
        a, b = (numbers[str(p[k])] for k in ("a", "b"))
        if apart(a, b):
            continue
        x, y = optimistic(a), optimistic(b)
        if x == y or not beyond(x, y):
            continue
        n, rival, value = (b, a, x) if better(x, y) else (a, b, y)
        if rival["id"] in wrong:
            continue
        if n["id"] not in rivals or better(value, rivals[n["id"]][0]):
            # The value as it is shown, or the end of an estimate when only this end is better.
            shown = rival["values"][m]["v"]
            whole = better(shown, n["values"][m]["v"])
            rivals[n["id"]] = value, rival["runtime"], shown if whole else value, whole
    return {i: (shown, runtime, whole) for i, (_, runtime, shown, whole) in rivals.items()}

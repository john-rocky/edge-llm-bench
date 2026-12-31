"""Full precision comparisons and the separate formatting of values for the page."""
from decimal import Decimal, ROUND_HALF_UP, localcontext
from fractions import Fraction
from functools import lru_cache
from math import inf, isfinite


@lru_cache(maxsize=16384)
def exact(v):
    """Use the decimal input, including for ratios that have no finite decimal expansion."""
    return Fraction(str(v)) if isinstance(v,float) else Fraction(v)


@lru_cache(maxsize=512)
def multiplier(percent):
    return 1 + exact(percent) / 100


def clock(n, m):
    value = n.values[m]
    return value.get("order", value)["v"]


def end(value, high):
    if value is None:
        return inf if high else -inf
    return exact(value)


def ends(n, m, order=False):
    value = n.values[m]
    if value["how"] == "estimate":
        return end(value["low"], False), end(value["high"], True)
    v = exact(clock(n,m) if order else value["v"])
    return v, v


def ahead(high, x, y, factor):
    return x > y * factor if high else y > x * factor


def label(b, n):
    return b.catalog["runtimes"][n.rt]["label"]


def digit_count(value):
    return type(value) is int and 0 <= value <= 100


def digit_steps(measure):
    where = f"Measure {measure['id']} digits"
    if "digits" not in measure:
        raise ValueError(f"{where}: missing field")
    digits = measure["digits"]
    if digit_count(digits):
        return [(Fraction(0), digits)]
    if not isinstance(digits, list) or not digits:
        raise ValueError(f"{where}: expected a whole number from 0 to 100 or a list of steps")
    steps = []
    for step in digits:
        if not isinstance(step, list) or len(step) != 2 or type(step[0]) not in (int, float):
            raise ValueError(f"{where}: each step needs a size and a count")
        if not isfinite(step[0]):
            raise ValueError(f"{where}: a step size must be finite")
        size, count = Fraction(str(step[0])), step[1]
        if size < 0 or (steps and size >= steps[-1][0]):
            raise ValueError(f"{where}: step sizes must be nonnegative and strictly decrease")
        if not digit_count(count):
            raise ValueError(f"{where}: each count must be a whole number from 0 to 100")
        steps.append((size, count))
    if steps[-1][0] != 0:
        raise ValueError(f"{where}: the last step must start at 0")
    return steps


def measure_text(v, measure):
    if not isinstance(v, Fraction):
        v = Decimal(str(v))
    magnitude = abs(Fraction(v))
    digits = next(count for size, count in digit_steps(measure) if magnitude >= size)
    with localcontext() as ctx:
        ctx.rounding = ROUND_HALF_UP
        if isinstance(v, Fraction):
            # Clock adjustments can repeat. Keep enough digits beyond the
            # requested places to distinguish a near tie from exact equality.
            ctx.prec = max(ctx.prec, len(str(v.numerator)) + digits + v.denominator.bit_length())
            v = Decimal(v.numerator) / v.denominator
        return f"{v:,.{digits}f}"


def value_text(b, n, m, v=None):
    v = n.values[m]["v"] if v is None else v
    return measure_text(v, b.measures[m])

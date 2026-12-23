"""What launches measured in turns on one device say about two builds, and with what certainty.

A session is one device, one hold: the builds ("arms") launched in turns, so that heat and time fall on all of them
alike. Only builds of one session are ever compared; numbers of two sessions are never put beside each other.

The model of one session: log(tokens per second) = the build's own level + one straight drift over the session + noise.
fit() gives every build's level and the noise that is left. The noise of earlier sessions of the same search on the same
kind of device may be pooled in (it is a spread, not a speed). A difference counts when it is larger than its own
margin at LEVEL and larger than MIN_EFFECT; everything else is "not seen", which is never read as "equal" where it
matters: place() says "unclear" instead.
"""
import functools
import math

LEVEL = 0.99        # two-sided certainty a single difference needs
MIN_EFFECT = 0.02   # log units: a smaller difference is never called one, whatever the noise says
SIDE = 0.5          # share of the whole drop a gap must hold to be followed when the other is not seen, and a commit to be named
GONE = 0.05         # log units: no more launches for a fall that can be no larger than this; what is said of it: Walk.hides
CONTROL = 0.5       # share of the drop first seen that the two ends of a later session must show again


def _beta_fraction(a, b, x):
    """The continued fraction of the incomplete beta function (Lentz)."""
    tiny, c, d = 1e-300, 1.0, 1.0 - (a + b) * x / (a + 1.0)
    d = 1.0 / (d if abs(d) > tiny else tiny)
    h = d
    for m in range(1, 400):
        for num in (m * (b - m) * x / ((a + 2 * m - 1) * (a + 2 * m)),
                    -(a + m) * (a + b + m) * x / ((a + 2 * m) * (a + 2 * m + 1))):
            d = 1.0 + num * d
            d = 1.0 / (d if abs(d) > tiny else tiny)
            c = 1.0 + num / c
            c = c if abs(c) > tiny else tiny
            h *= d * c
        if abs(d * c - 1.0) < 1e-13:
            break
    return h


def t_two_sided(t, df):
    """P(|T| > t) for Student's t with df degrees of freedom."""
    if df <= 0:
        return 1.0
    x, a, b = df / (df + t * t), df / 2.0, 0.5
    if x >= 1.0:
        return 1.0
    front = math.exp(math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b) + a * math.log(x) + b * math.log1p(-x))
    return front * _beta_fraction(a, b, x) / a if x < (a + 1) / (a + b + 2) else 1.0 - front * _beta_fraction(b, a, 1 - x) / b


@functools.lru_cache(maxsize=None)
def t_quantile(level, df):
    """The t with P(|T| > t) = 1 - level."""
    lo, hi = 0.0, 1.0
    while t_two_sided(hi, df) > 1.0 - level:
        hi *= 2.0
        if hi > 1e9:
            return hi
    for _ in range(80):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if t_two_sided(mid, df) > 1.0 - level else (lo, mid)
    return hi


def _inverse(m):
    n = len(m)
    a = [list(row) + [float(i == j) for j in range(n)] for i, row in enumerate(m)]
    for i in range(n):
        p = max(range(i, n), key=lambda r: abs(a[r][i]))
        if abs(a[p][i]) < 1e-12:
            raise ValueError("the launches do not separate the builds from the drift")
        a[i], a[p] = a[p], a[i]
        a[i] = [v / a[i][i] for v in a[i]]
        for r in range(n):
            if r != i:
                a[r] = [v - a[r][i] * w for v, w in zip(a[r], a[i])]
    return [row[n:] for row in a]


class Fit:
    """One session's levels. diff(x, y) -> how much slower y is than x, in log units, with its margin."""

    def __init__(self, arms, coef, cov, s2, df, counts):
        self.arms, self.coef, self.cov, self.s2, self.df, self.counts = arms, coef, cov, s2, df, counts
        self.use(s2, df)

    def use(self, s2, df):
        self.s2_used, self.df_used = max(s2, 1e-8), df

    def pool(self, others):
        """Take in the noise of earlier sessions [(s2, df)]. A session noisier than they were keeps its own."""
        df = sum(d for _, d in others)
        if not df:
            return self
        before = sum(s * d for s, d in others) / df
        if self.s2 <= 3.0 * max(before, 1e-8):
            self.use((before * df + self.s2 * self.df) / (df + self.df), df + self.df)
        return self

    def diff(self, x, y, level=LEVEL):
        i, j = self.arms.index(x), self.arms.index(y)
        d = self.coef[i] - self.coef[j]
        if self.df_used <= 0:
            return d, math.inf
        se = math.sqrt(self.s2_used * (self.cov[i][i] + self.cov[j][j] - 2 * self.cov[i][j]))
        return d, max(t_quantile(level, self.df_used) * se, MIN_EFFECT)

    def level(self, arm):
        """The build's speed at the middle of the session."""
        return math.exp(self.coef[self.arms.index(arm)])

    def noise_pct(self):
        return 100.0 * (math.exp(math.sqrt(self.s2)) - 1.0)


class Together:
    """Several sessions of one question. Each gives its own difference between two builds, read inside it; these differences
    are averaged, a quiet session counting more. Speeds of two sessions are never put beside each other."""

    def __init__(self, fits):
        self.fits, self.s2_used = fits, fits[-1].s2_used

    def diff(self, x, y, level=LEVEL):
        if len(self.fits) == 1:
            return self.fits[0].diff(x, y, level)
        weight, total = 0.0, 0.0
        for f in self.fits:
            i, j = f.arms.index(x), f.arms.index(y)
            w = 1.0 / (f.s2_used * (f.cov[i][i] + f.cov[j][j] - 2 * f.cov[i][j]))
            weight, total = weight + w, total + w * (f.coef[i] - f.coef[j])
        df = self.fits[-1].df_used
        return total / weight, max(t_quantile(level, df) / math.sqrt(weight), MIN_EFFECT) if df > 0 else math.inf


def fit(points):
    """points = [(arm, value)] in launch order (value None = a launch that gave no number; its place still counts)."""
    arms = []
    for arm, value in points:
        if value and arm not in arms:
            arms.append(arm)
    rows = [(arm, float(i), math.log(value)) for i, (arm, value) in enumerate(points) if value]
    if len(arms) < 1 or len(rows) < len(arms) + 2:
        raise ValueError(f"{len(rows)} launches with a number are too few for {len(arms)} builds")
    centre = (len(points) - 1) / 2.0
    k = len(arms) + 1
    design = [[float(arm == a) for a in arms] + [pos - centre] for arm, pos, _ in rows]
    xtx = [[sum(r[i] * r[j] for r in design) for j in range(k)] for i in range(k)]
    cov = _inverse(xtx)
    xty = [sum(r[i] * y for r, (_, _, y) in zip(design, rows)) for i in range(k)]
    coef = [sum(cov[i][j] * xty[j] for j in range(k)) for i in range(k)]
    rss = sum((y - sum(c * v for c, v in zip(coef, r))) ** 2 for r, (_, _, y) in zip(design, rows))
    df = len(rows) - k
    return Fit(arms, coef, cov, rss / df if df else 0.0, df,
               {a: sum(1 for arm, _, _ in rows if arm == a) for a in arms})


def in_turns(order, x, y):
    """Whether builds x and y were really launched in turns: each at least twice, the two changing places at least twice,
    and neither sitting later in the session than the other by more than a fifth of its length on average. A build run
    three times after the others is not in turns with them, whatever the numbers."""
    pos = {a: [i for i, o in enumerate(order) if o == a] for a in (x, y)}
    if x == y or min(len(p) for p in pos.values()) < 2:
        return False
    line = [o for o in order if o in (x, y)]
    changes = sum(1 for a, b in zip(line, line[1:]) if a != b)
    span = max(pos[x] + pos[y]) - min(pos[x] + pos[y])
    apart = abs(sum(pos[x]) / len(pos[x]) - sum(pos[y]) / len(pos[y]))
    return changes >= 2 and apart <= span / 5.0


def turns(arms, rounds):
    """The launch order: each round is the builds forward, then back (old, new, new, old), and every round starts one
    build further on, so a straight drift falls on all of them alike and nobody is always first."""
    out = []
    for r in range(rounds):
        k = r % len(arms)
        row = arms[k:] + arms[:k]
        out += row + row[::-1]
    return out


def returned(f, good, bad, alert=None):
    """Does the drop come back? -> (word, d, margin). word: "back"; "gone" (the second build is faster, or slower by less
    than GONE at most); "smaller" (no fall is seen, and one as large as half of the alert's is excluded: a smaller one is
    not); "unclear"."""
    d, m = f.diff(good, bad)
    if d > m:
        return "back", d, m
    if d < -m or d + m < GONE:
        return "gone", d, m
    return ("smaller" if alert and d + m < 0.5 * alert else "unclear"), d, m


def place(f, low, mid, high, first=None):
    """Between which two builds does the speed change: low (the fast end), mid, high (the slow end)?
    -> (word, facts). "after": between mid and high; "before": between low and mid; "both": on both sides; "unclear":
    this session cannot say; "void": its two ends do not show the drop, so it says nothing about mid."""
    whole, wm = f.diff(low, high)
    a, am = f.diff(low, mid)
    b, bm = f.diff(mid, high)
    facts = {"whole": whole, "wholeMargin": wm, "lowMid": a, "lowMidMargin": am, "midHigh": b, "midHighMargin": bm}
    if whole <= wm or (first and whole < CONTROL * first):
        return "void", facts
    left, right = a > am, b > bm
    if left and right:
        return "both", facts
    # one side is seen and the other is not: that side must also hold the larger part of the drop
    if right and b >= SIDE * whole:
        return "after", facts
    if left and a >= SIDE * whole:
        return "before", facts
    return "unclear", facts


def launches_needed(f, d, fraction=0.5, limit=64):
    """Launches of each build in one session of three builds so that the margin is at most this fraction of the drop d
    (None: more than limit)."""
    if d <= 0:
        return None
    for n in range(2, limit + 1, 2):
        df = max(3 * n - 4, 1)
        if t_quantile(LEVEL, df) * math.sqrt(max(f.s2_used, 1e-8) * 2.0 / n) <= fraction * d:
            return n
    return None


def pct(d):
    """A log difference as the change of the second build against the first, in percent (minus = slower)."""
    return 100.0 * (math.exp(-d) - 1.0)

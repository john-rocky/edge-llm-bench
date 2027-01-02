"""Stable ordering, variant representatives and selection within one scope."""
from collections import defaultdict
from datetime import date, timedelta
from importlib import import_module
import json
import re
from statistics import median_low

prefix = __package__ + "." if __package__ else ""
engines = import_module(prefix + "engines")
same_program = engines.same_program
F = import_module(prefix + "fields")
output = import_module(prefix + "output")
measurements = import_module(prefix + "measurements")
key = json.JSONEncoder(sort_keys=True, ensure_ascii=False).encode

def clock(x):
    return timestamp(x.get("start") or "")

timestamp = measurements.timestamp

def release(n):
    return (1, n["order"]) if n["order"] is not None else (0, n["release_day"] or n["day"])

def later_release(a, b):
    """Is a of a newer release than b? Two programs that count their releases each by itself have no older and no newer one between them."""
    return a["counted_by"] == b["counted_by"] and release(a) > release(b)

def by_program(ns):
    """All numbers of a cell: by the program that counts the releases, those without one last, and the newest release first."""
    return sorted(sorted(ns, key=release, reverse=True), key=lambda n: (n["counted_by"] is None, n["counted_by"] or ""))

def newer_set(a, b):
    left, right = (a["day"], clock(a)), (b["day"], clock(b))
    return left > right or (left == right and (a["session"] or "") < (b["session"] or ""))


def newest_first(ns):
    def tie(n):
        return (n["session"] or "", n["file"]["mark"], n["release"] or "", n["program"] or "",
                key(n["settings"]), n["first_id"])
    return sorted(sorted(ns, key=tie), key=lambda n: (n["day"], clock(n)), reverse=True)

def same_variant(n, other):
    """One file, program, draft and settings. Two releases with a file known by its name alone may have read two files of that name."""
    a, b = (engines.variant_settings(x["program"], x["settings"] or {}) for x in (n, other))
    return (same_program(n, other) and n["file"]["mark"] == other["file"]["mark"]
            and (n["release"] == other["release"] or not n["file"]["mark"].startswith("name:"))
            and key(F.draft_key(n)) == key(F.draft_key(other))
            and all(key(a[k]) == key(b[k]) for k in a.keys() & b.keys()))


ROUND = timedelta(hours=36)     # Allow a gap of up to 36 hours when preferring sets with alternating runtimes.
COMPANY = timedelta(days=35)      # a list of nights comes round within 28 days, and a week more
NEWEST = dict(id="newest", pick="newest")


def one_round(a, b):
    """Is the gap between the last start in one set and the first start in the next at most 36 hours?"""
    spans = [[timestamp(s) for s in n["told"]["starts"]] for n in (a, b)]
    if any(measurements.NO_START in span for span in spans):
        return False
    first, second = sorted([min(s), max(s)] for s in spans)
    return second[0] - first[1] <= ROUND


def same_way(n, o):
    """Two sets of one release and variant that were run in the same way: one of them can stand for the other."""
    return n["release"] == o["release"] and same_variant(n, o) and n["told"]["ways"] == o["told"]["ways"]


def fuller(n, others):
    """Choose among equivalent sets, newest first. Prefer the sets that completed the most planned work.
    Within 36 hours of the newest such set, prefer one that alternated runtimes. Break ties by recency."""
    alike = [n, *others]
    most = max(o["told"]["grade"] for o in alike)
    best = [o for o in alike if o["told"]["grade"] == most]
    of_one_round = [best[0], *(o for o in best[1:] if one_round(o, best[0]))]
    return best[0] if len(of_one_round) == 1 else next((o for o in of_one_round if o["told"]["in_company"]), best[0])


def measured_again(n, o):
    """Is o a later measurement of what n measured, by whatever program: the same release, file, draft and settings, on a later day, with at least as many runs?"""
    a, b = (engines.variant_settings(x["program"], x["settings"] or {}) for x in (n, o))
    # Two programs can spell one release in two ways: 0.21.0 and v0.21.0.
    same_release = o["release"] == n["release"] or n["order"] is not None and o["order"] == n["order"]
    return (o["day"] > n["day"] and o["counted_by"] == n["counted_by"] and same_release and o["file"]["mark"] == n["file"]["mark"]
            and key(F.draft_key(o)) == key(F.draft_key(n)) and engines.settings_alike(a, b) and completeness(o) >= completeness(n) and o["runs"] >= n["runs"])


def completeness(n):
    return n["complete"], n["told"]["whole"]


def representatives(ns, held, view):
    # Missing settings make compatibility non-transitive. Only accepted numbers suppress later ones, and none that is as complete and that a word more would put behind them.
    groups, kept, words = defaultdict(list), set(), {n["id"]: held(n, view) for n in ns}
    def stands_for(a, b):
        return not words[b["id"]] < words[a["id"]] or completeness(a) > completeness(b)
    def repeated(n, group):
        return any(same_variant(n, old) and stands_for(old, n) for old in group)
    for n in sorted(ns, key=lambda n: (*(not part for part in completeness(n)), bool(words[n["id"]]))):
        group = groups[n["release"], n["file"]["mark"], n["program"]]
        if not repeated(n, group):
            n = fuller(n, [o for o in ns if o is not n and o["complete"] and o["told"]["whole"] and n["complete"] and same_way(n, o)
                           and bool(words[o["id"]]) == bool(words[n["id"]]) and stands_for(o, n) and not repeated(o, group)])
            group.append(n)
            kept.add(n["id"])
    return [n for n in ns if n["id"] in kept]


def ranking(reps, measures, tokens):
    lengths = [n["reply_tokens"] for n in reps if n["reply_tokens"]]
    size = tokens or (median_low(lengths) if lengths else None)
    def score(n, m):
        v = n["values"][m]["v"]
        return v if measures[m]["better"] == "low" else -v
    def time(n):
        vs, own = n["values"], n["reply_tokens"]
        if size and own and F.TOTAL in vs and (size == own or F.SPEED in vs):       # the first token on record is the one in the whole time
            return 0, vs[F.TOTAL]["v"] + ((size - own) / vs[F.SPEED]["v"] * 1000 if size != own else 0)
        can_scale = size and F.FIRST in vs and (size == 1 or F.SPEED in vs)
        if can_scale:
            return 0, vs[F.FIRST]["v"] + ((size - 1) / vs[F.SPEED]["v"] * 1000 if size > 1 else 0)
        return (1, tuple((0, score(n, m)) if m in vs else (1,) for m in measures))
    return score, time


def printed_total(n):
    if F.TOTAL in n["values"]:
        return output.rounded(n["values"][F.TOTAL]["v"])


def fastest_time(n, time, task):
    values = n["values"]
    if F.TOTAL in values or F.FIRST in values:
        return time(n)
    # Only task lengths are common to every runtime. Keep estimates after
    # both kinds of timed entries, including those we cannot rescale.
    prompt, reply = task.get("prompt_tokens"), task.get("tokens")
    if prompt and reply and F.PROMPT_SPEED in values and F.SPEED in values:
        return 2, prompt / values[F.PROMPT_SPEED]["v"] + reply / values[F.SPEED]["v"]
    return 3, time(n)[1]


def eligible(ns):
    return [n for n in ns if n["checked"] is not False] or ns


def foremost(ns, held):
    """The numbers that stand behind no other. One stands behind another where it has a word that the other lacks and lacks none that the other has."""
    words = {n["id"]: held(n) for n in ns}
    return [n for n in ns if not any(words[o["id"]] < words[n["id"]] for o in ns)]


def that_stand(pool, shown, behind):
    """Group eligible rivals by measure. A warning that demotes a result in the fastest view usually removes it from consideration.
    Keep demoted results only where shown for that measure. A view may have to show one when all candidates are demoted."""
    kept = {m: [n for n in ns if not behind(n, "fastest") or any(pick.get(m) == n["id"] for pick in shown)] for m, ns in pool.items()}
    return {m: ns for m, ns in kept.items() if ns}


def holding(table, n, v, scoped=False):
    """The words that put a number behind others in this view. scoped: only those whose line names this machine or kind."""
    places = n["machine"], "kind:" + str(table.catalog["machine"][n["machine"]].get("kind"))
    at = lambda w: w.get("machine", "*") if isinstance(w.get("machine", "*"), list) else [w.get("machine", "*")]
    own = lambda w: at(w) != ["*"]
    words = [w for w in table.words(n) if not w.get("measures") and {"*", v} & set(w["views"])]
    # A line for one machine counts as one word, whatever its * stands for.
    return {w["id"] if own(w) else w["word"] for w in words if ({*at(w)} & {*places} if own(w) else not scoped)}


class Choice:
    """Candidates for one runtime, either in the row or within one group."""
    def __init__(self, ns, table):
        self.ns = eligible(ns)
        self.behind, self.held, self.wrong, self.barred = table.behind, table.held, table.wrong, table.barred
        self.table = table
        self.noted = lambda n: output.noted(n, table.words(n), self.measures, table.lists.get("words", {}).values(), "fastest")
        self.measures = table.catalog["measure"]
        self.task = table.catalog["task"][ns[0]["task"]]
        self.split = table.options.get("fastest_by") == "measure"
        self.by_reply = table.options.get("fastest_by") == "reply"
        self.pools = {}
        programs = {n["counted_by"] for n in self.ns} - {None}
        self.programs = sorted(programs) if len(programs) > 1 else []       # those that count their releases apart

    def pool(self, v):
        if v not in self.pools:
            # A machine-specific preference applies even across releases.
            preferred = [n for n in self.ns if not self.held(n, v, scoped=True)]
            reps = representatives(preferred or self.ns, self.held, v)
            def tier(n):
                return n["order"] is not None, n["complete"], n["file"].get("public") is not False
            top = max(map(tier, reps))
            self.pools[v] = ([n for n in reps if tier(n) == top], *ranking(reps, self.measures, self.task.get("tokens")))
        return self.pools[v]

    def history(self):
        """One number of every release that fits the newest one: a complete one before a short one, then one that no word more puts behind another, then the newest."""
        v, found = "newest", {}
        shown = self.newest(v)
        fitting = [n for n in representatives(self.ns, self.held, v) if same_variant(n, shown)]
        for n in sorted(fitting, key=lambda n: [not part for part in completeness(n)]):
            best = [o for o in fitting if o["release"] == n["release"] and completeness(o) == completeness(n)]
            found.setdefault(n["release"], min(foremost(best, lambda o: self.held(o, v)), key=lambda o: bool(self.held(o, v))))
        return list(found.values())

    def newest(self, v, by=None, m=None):
        """The best of the last release, of program by alone if it is given. Where m is given, only what has that measure takes part."""
        time = self.pool(v)[2]
        return min((n for n in self.latest(v, by, m)[0] if by in (None, n["counted_by"])), key=time, default=None)

    def latest(self, v, by=None, m=None):
        """What newest() chooses from, and the sets that stepped aside for a later measurement."""
        pool = self.pool(v)[0]
        latest = [n for n in pool if not any(later_release(o, n) for o in pool)]
        sound = {n["counted_by"] for n in latest if n["checked"] is True}
        # All programs stand beside each other before one is asked for its own. What nobody checked puts nothing behind that was checked.
        front = []
        for known in (True, False):
            alike = [n for n in latest if (n["checked"] is True) == known and (known or n["counted_by"] not in sound) and (m is None or m in n["values"])]
            front += foremost(alike, lambda n: self.held(n, v))
            if by is None and front:
                break
        last = [n for n in front if not any(measured_again(n, o) for o in front)]
        return last, [n for n in front if n not in last]

    def guests(self, m=None):
        """What stands in Fastest without a check, and whatever its words are: the number that Newest shows, and the earlier sets that stepped aside for it there.
        Without them, a faster number would leave both views on the day that its file is measured again."""
        newest = self.newest("newest") if m is None else self.select(NEWEST).get(m)
        if newest is None:
            return []
        by = newest["counted_by"]
        aside = [n for n in self.latest("newest", by, m)[1] if n["counted_by"] == by and n != newest]
        return [n for n in [newest] + aside if n["checked"] is not False]

    def candidates(self, v, by=None, m=None):
        """Return candidates for the whole cell or, where m is given, for that measure. Of program by: those of it that are left once all programs stood beside each other."""
        guests = self.guests(m)
        pool = [n for n in self.pool(v)[0] if n["checked"] is True and (m is None or m in n["values"])]
        pool = newest_first(pool + [n for n in guests if n not in pool])
        front = foremost(pool, lambda n: self.held(n, v))
        found = front + [n for n in guests if n not in front]
        return newest_first([n for n in found if by in (None, n["counted_by"])])

    def strongest(self, v, pool=None, last=None):
        pool = self.candidates(v) if pool is None else pool
        _, score, _ = self.pool(v)
        return {m: min((n for n in pool if m in n["values"]), key=lambda n: ((last or self.wrong)(n, m), score(n, m)))
                for m in self.measures if any(m in n["values"] for n in pool)}

    def opponents(self):
        """The best numbers that the marks of the other runtimes have to stand against, shown or not. A file that nobody checked, a build without a release number and a
        variant that has no complete set take part here, and what the newest view shows does so with its words."""
        v = "fastest"
        pool, (top, *_) = self.candidates(v), self.pool(v)
        pool += [n for i, n in {n["id"]: n for n in self.select(NEWEST).values()}.items() if n not in pool and n["checked"] is not False]
        def tier(n):
            return n["complete"], n["file"].get("public") is not False
        least = tier(top[0])
        ids = {n["id"] for n in pool}
        more = [n for n in representatives(self.ns, self.held, v) if n["id"] not in ids and (tier(n) >= least or tier(n)[1] >= least[1])
                and n["checked"] is not False and not self.behind(n, v)]
        return self.rivals(v, newest_first(pool + more))

    def rivals(self, v, pool):
        """{a measure: the numbers of the pool that can take a mark, the best one first}"""
        _, score, _ = self.pool(v)
        found = {m: sorted((n for n in pool if m in n["values"] and not self.barred(n, m)), key=lambda n: score(n, m)) for m in self.measures}
        return {m: ns for m, ns in found.items() if ns}

    def passed_over(self, shown, spec, ns, others=()):
        """The words of a number that a rule holds back and that is newer or faster than the shown one. others: what the same view shows beside it by other measures."""
        _, _, time = self.pool(spec["id"])
        fast = spec["pick"] == "fastest"
        def blocked(n):
            if n["checked"] is False or (n["order"] is None and shown["order"] is not None):
                return True
            if fast and self.by_reply and self.weak(n) and not self.weak(shown):
                return True
            if not n["complete"] and shown["complete"]:
                return True
            if n["file"].get("public") is False and shown["file"].get("public") is not False:
                return True
            if not fast and (n["counted_by"] != shown["counted_by"] or release(n) < release(shown)):
                return False
            if not n["checked"] and shown["checked"]:
                return True
            return self.held(shown, spec["id"]) < self.held(n, spec["id"])
        def newer(n):
            if n["counted_by"] != shown["counted_by"]:
                return False
            if n["order"] is None or shown["order"] is None:
                return (n["release_day"] or n["day"]) > (shown["release_day"] or shown["day"])
            if release(n) > release(shown):     # failed and incomplete ones have a sentence of their own
                return n["complete"] and n["checked"] is not False
            return release(n) == release(shown) and newer_set(n, shown)
        has = {self.said(w) for place, w in shown["words"] if place != output.PACKAGE}
        unlike = lambda n: [w for place, w in n["words"] if place != output.PACKAGE and self.said(w) not in has]
        candidates = [n for n in ns if n is not shown and not any(n is o for o in others)
                      and (not fast or same_program(n, shown) and not F.pause_differs(n, shown)) and blocked(n) and unlike(n)]
        if fast and self.by_reply and F.SPEED in shown["values"]:
            speeds = {n["id"]: n["values"].get(F.SPEED, {}).get("v", 0) for n in candidates}
            other = max((n for n in candidates if speeds[n["id"]] > shown["values"][F.SPEED]["v"]), key=lambda n: speeds[n["id"]], default=None)
        elif fast:
            other = min((n for n in candidates if time(n)[0] == 0 and time(n) < time(shown)), key=time, default=None)
        else:
            other = next(iter(newest_first([n for n in candidates if newer(n)])), None)
        if other:
            return ("a faster" if fast else "a newer") + " one is not shown: " + ", ".join(unlike(other))

    def said(self, word):
        """What a word says without its numbers: two of one line of the list that differ by a number alone say the same."""
        line = self.table.aside(word).get("id", word)
        return (line, re.sub(r"\d+(?:[.,]\d+)*", "0", word)) if "*" in line else word

    def newer_one(self, shown, v, ns):
        """What is said of the newest set that ran the same way and does not give this number, and why it does not."""
        alike = [n for n in ns if n is not shown and n["complete"] and same_way(n, shown) and newer_set(n, shown)
                 and self.behind(n, v) == self.behind(shown, v) and not self.held(shown, v) < self.held(n, v)]
        if alike and shown["complete"]:
            n = newest_first(alike)[0]
            why = "it has fewer launches or passes" if n["told"]["grade"] < shown["told"]["grade"] else "it was run in another way or not in turns with another runtime"
            return f"a newer set of runs, of {n.get('began') or n['day']}, does not give this number: {why}"

    def quickest(self, pool):
        """The one that writes its reply fastest. A speed that a word calls wrong, or that fewer runs gave than were asked for, stands behind all others.
        Of those that print the same speed, one stands behind another where it has a note more at the head of the table."""
        ranked = sorted((n for n in pool if F.SPEED in n["values"]), key=lambda n: (self.weak(n), -n["values"][F.SPEED]["v"]))       # of two alike the newest
        printed = [(self.weak(n), self.printed(n)) for n in ranked]
        alike = [n for n, p in zip(ranked, printed) if p == printed[0]]
        return next(iter(foremost(alike, self.noted) if len(alike) > 1 else alike), None)

    def printed(self, n):
        """The reply speed as the page prints it, from the value that the page gets. Without a list of measures it is that value."""
        value, measure = output.rounded(n["values"][F.SPEED]["v"]), self.measures[F.SPEED]
        return output.formatted(value, measure) if "digits" in measure else value

    def weak(self, n):
        speed = n["values"].get(F.SPEED)
        return bool(speed) and (self.wrong(n, F.SPEED) or bool(measurements.warning(speed, n["required"])))

    def pick(self, v, fast, by=None, m=None):
        if not fast:
            return self.newest(v, by, m)
        pool = self.candidates(v, by, m)
        if self.by_reply and (n := self.quickest(pool)):
            return n
        # Only the cell's own pick supplies a printed whole time. A program
        # supplying a speed independently need not supply that time too.
        if by is None:
            newest = self.newest("newest")
            limit = printed_total(newest) if newest["checked"] is not False else None
            if limit is not None:
                pool = [n for n in pool if (ms := printed_total(n)) is None or ms <= limit]
        time = self.pool(v)[2]
        return min(pool, key=lambda n: fastest_time(n, time, self.task), default=None)

    def select(self, spec):
        """Map each measure to its selected result. A split fastest view chooses by measure.
        In other views, compare independent programs' picks for each speed and first-token latency within the cell's best class.
        Keep total time and memory with the cell's own result so the total represents a single program."""
        v, fast = spec["id"], spec["pick"] == "fastest"
        if fast and self.split:
            return self.strongest(v)
        own, (_, score, _) = self.pick(v, fast), self.pool(v)
        shown = {m: own for m in self.measures if own and m in own["values"]}
        for m in F.BY_PROGRAM if self.programs else ():
            picks = [n for by in self.programs if (n := self.pick(v, fast, by, m)) and m in n["values"]]
            if fast and self.by_reply and m == F.SPEED:         # all of every program
                picks = [n for n in [self.quickest([n for n in self.candidates(v, m=m) if n["counted_by"]])] if n]
            if picks:           # of two alike the newer one
                alike = [n for n in picks if n["checked"] is True] or picks
                front = foremost(alike, lambda n: self.held(n, v))
                if fast:
                    front += [n for n in alike if n in self.guests(m) and n not in front]
                shown[m] = min(newest_first(front), key=lambda n: (self.wrong(n, m), score(n, m)))
        return {m: shown[m] for m in self.measures if m in shown}


def by_runtime(ns):
    pools = defaultdict(list)
    for n in ns:
        pools[n["runtime"]].append(n)
    return pools


def no_day(ns, apart, listed, several):
    """Why no day is shown: two runtimes never met, or they did where several devices bear one name and a record does not say which it was."""
    met = defaultdict(list)
    for n in ns if several else ():
        if n["runtime"] in listed:
            met[n["day"], key([F.fact(n, f) for f in apart if f != F.DEVICE])].append(n)
    unsaid = any(len({n["runtime"] for n in g}) > 1 and any(n[F.DEVICE] is None for n in g) for g in met.values())
    return F.UNSAID_UNIT if unsaid else F.NO_DAY


def within(ns, spec, several, whole, table):
    """The numbers of a row that can stand in a view, and the choices from them. Where a machine is several devices, a view that keeps these apart takes no number of an unknown one."""
    if not several or not (spec.get("one_day") or F.DEVICE in spec.get("apart", ())):
        return ns, whole
    known = [n for n in ns if n[F.DEVICE] is not None]
    return known, {r: Choice(pool, table) for r, pool in by_runtime(known).items()}


def outdated(ns, stands, table):
    """The numbers of a row that a view of one day does not take, each with the measures that it lacks there: timed in the older way, where the same file and program has one timed as today.
    stands: for each runtime, what the view of the newest numbers shows. Where one of these was timed in the older way, the runtime keeps them all.
    An older way changed every measure of a number, unless the list says which."""
    every = table.catalog["measure"]
    ways = {n["id"]: {m for w in table.words(n) if w["label"] == F.OLDER_WAY for m in w.get("alters", every)} for n in ns if n["asides"]}
    older = lambda n: bool(ways.get(n["id"]))
    own = lambda n: (n["runtime"], n["file"]["mark"], n["counted_by"])
    again = {own(n) for n in ns if not older(n)}
    found = [n for n in ns if older(n) and own(n) in again]
    kept = {r for r, shown in stands.items() if any(map(older, shown))}
    return {n["id"]: ways[n["id"]] for n in found if n["runtime"] not in kept}


def shared_day(ns, apart, listed, left=None, behind=None):
    """The newest day on which two runtimes met, its numbers, and for each runtime the measures that it lacks because its number is one of those in left.
    Such a number counts for no day. Of the day that the others give, it stands with the measures that are right, where its runtime has no other.
    behind: whether this view puts a number behind others. A day on which two runtimes have one that it does not comes first.
    A number of a run that was planned with its runtime alone makes no day, unless the days that others made are more than COMPANY older. It takes part in each."""
    # Filtering representatives first would lose an earlier shared measurement.
    groups, left, late = defaultdict(list), left or {}, {}
    for n in ns:
        groups[n["day"], key([F.fact(n, f) for f in apart])].append(n)
    for at, g in groups.items() if left else ():
        late[at] = by_runtime(n for n in g if n["id"] in left)           # a file that failed its check does not stand in for such a number
        groups[at] = [n for n in g if n["id"] not in left and not (n["runtime"] in late[at] and n["checked"] is False)]
    positions = {n["id"]: i for i, n in enumerate(ns)}

    def priority(g):
        cells = by_runtime(n for n in g if n["runtime"] in listed)
        newest = min(positions[n["id"]] for pool in cells.values() for n in eligible(pool))
        return g[0]["day"], len(cells), -newest

    def met(*but):
        return [at for at, g in groups.items() if len({n["runtime"] for n in g if not any(out(n) for out in but)} & listed.keys()) >= 2]

    free = (behind,) if behind and met(behind) else ()
    alone, candidates = lambda n: n["alone"], met(*free)
    # A day that several made together goes before one of runs alone, also where this view puts its numbers behind others.
    for made in (met(*free, alone), met(alone)):
        if made and date.fromisoformat(max(candidates)[0]) - date.fromisoformat(max(made)[0]) <= COMPANY:
            candidates = made
            break
    at = max(candidates, key=lambda at: priority(groups[at]), default=None)
    if not at:
        return None, [], {}
    others = {n["runtime"] for n in groups[at]}
    lacks = {r: {m for n in pool for m in n["values"] if m in left[n["id"]]} for r, pool in late.get(at, {}).items() if r not in others}
    right = [dict(n, values=values) for r in lacks for n in late[at][r] if (values := {m: x for m, x in n["values"].items() if m not in left[n["id"]]})]
    return at[0], groups[at] + right, lacks

"""Reconstruct the release comparisons from the table checker's launch votes."""
from collections import Counter, defaultdict
from fractions import Fraction
from itertools import product, takewhile
from math import ceil, isclose, isfinite
import re
from statistics import median

from .column import encode
from .evidence import instant
from .rank import same_program
from .readings import kept_apart


def time_of(launch):
    # The watch can distinguish starts within one microsecond.
    digits = re.search(r"\.(\d+)", launch["start"])
    return instant(launch), Fraction("0." + digits[1]) if digits else 0


class Point:
    def __init__(self, number, placed):
        self.id, self.data = number.id, number.data
        self.settings = {k:v for k,v in self.data.get("settings", {}).items() if k in number.settings}
        self.w = w = self.data["watch"]
        order = list(w["order"] or ())
        self.single = len(order) == 1
        while order and not order[-1]:
            order.pop()
        self.version = self.single, tuple(order)
        self.day, self.session = self.data["day"], self.data["session"]
        self.way = w["way"]
        self.row = number.row
        swift = self.data.get("program") == "mlx-swift" and self.way.get("runner") == "next/run.py"
        shown = placed.get(str(self.id), self.data)
        self.label = shown.get("label", self.data["release"]) if swift else self.data["release"]
        self.facts = dict(self.way | self.settings, prompt_tokens=w["prompt_tokens"],
                          builds=" and ".join(w.get("builds", ())) or None)
        draft = self.data.get("draft") or {}
        self.variant = (self.data["file"]["mark"], self.data.get("program"),
                        tuple(draft.get(k) for k in ("mark", "mode", "most")) if draft else None)
        self.runs, self.times = defaultdict(list), defaultdict(list)
        starts = []
        for launch in w["launches"]:
            if launch.get("start"):
                starts.append(time_of(launch))
            for m, v in launch["values"].items():
                self.runs[m].append(v)
                if launch.get("start"):
                    self.times[m].append(starts[-1])
        self.when = self.day, max(starts, default=()), self.session
        self.value = {m:median(v) for m,v in self.runs.items()}


def unknown(x):
    return "unknown" in str(x).split(" and ")


def differs(x, y):
    return x != y and None not in (x,y) and not (unknown(x) or unknown(y))


class Method:
    """A variant, a comparable pair and an unqualified pair are three different tests."""
    def __init__(self, m, rules):
        self.m = m
        lines = [r for r in rules if r["measures"] == "*" or m in r["measures"]]
        self.notes = [r for r in lines if r["does"] == "notes"]
        cuts = {r["fact"] for r in lines if r["does"] == "cuts"}
        self.free = {r["fact"] for r in lines} - cuts
        self.fixed = {r["fact"] for r in lines if r["measures"] == "*" and r["does"] == "cuts"}

    def program(self, a, b):
        return same_program(a, b, self.fixed) and not kept_apart(a.data,b.data,self.m)

    def clock(self, a, b):
        return ((self.m in a.w.get("own", ())) == (self.m in b.w.get("own", ()))
                and not any({"*", self.m} & p.w["out"].keys() for p in (a,b)))

    def same(self, a, b, variant=False, known=False):
        if a.variant != b.variant or any(differs(a.settings[k], b.settings[k]) for k in a.settings.keys() & b.settings.keys()):
            return False
        shared = a.way.keys() & b.way.keys()
        if any(differs(a.way[k], b.way[k]) for k in (shared & self.fixed if variant else shared - self.free)):
            return False
        if variant:
            return True
        # A name alone identifies a file within a set, or for the same release.
        if not known and a.version != b.version and a.session != b.session and a.variant[0].startswith("name:"):
            return False
        m = self.m
        if not self.clock(a,b) or kept_apart(a.data,b.data,m):
            return False
        x,y = a.w["prompt_tokens"], b.w["prompt_tokens"]
        if None not in (x,y) and abs(x-y) > max(2, min(x,y)/100):
            return False
        x,y = a.w["reply_tokens"], b.w["reply_tokens"]
        return m != "decode_tps" or None in (x,y) or max(x,y) <= 2*min(x,y)

    def note(self, a, b):
        for r in self.notes:
            if r.get("one_release") and a.version != b.version or not r.get("one_set", True) and a.session == b.session:
                continue
            x,y = a.facts.get(r["fact"]), b.facts.get(r["fact"])
            if (r["when"] == "differs" and differs(x,y) or r["when"] == "unknown" and (unknown(x) or unknown(y))
                    or r["when"] == "below" and any(v is not None and v < r["below"] for v in (x,y))):
                return r["kind"]


def limits(lines, machine, processor, rt, kind, family, m):
    thin = {(r["machine"],r["processor"]):r["percent"] for r in lines if r.get("use") != "place"}
    limit = next((thin[k,processor] for k in (machine, "kind:"+str(kind), "*") if (k,processor) in thin), None)
    if m == "memory_mb":
        return limit, 5, 3
    sites = [r for r in lines if r.get("use") == "place" and r["task"] == family]
    if not sites:
        return limit, None, 3
    local = [r for r in sites if r["processor"] == processor]
    own = [r for name in (rt, "*") for r in local if r["machine"] == machine and r["runtime"] == name]
    place = max(5, max(r["percent"] for r in (own[:1] or local or sites)))
    return limit, place, place if own and place > 8 else 3


def same_build(a,b):
    return a.version == b.version and (a.w.get("false_stamp") or b.w.get("false_stamp")
                                       or a.w.get("builds") == b.w.get("builds"))


def alternating(a, b, m):
    times = b.times[m], a.times[m]
    if a.session != b.session or min(map(len,times)) < 3:
        return False
    order = [side for _,side in sorted((t,i) for i,ts in enumerate(times) for t in ts)]
    return sum(x != y for x,y in zip(order,order[1:])) >= 3


class Comparisons:
    def __init__(self, key, measure, method, numbers, points, thresholds, peers):
        self.key, self.measure, self.method = key, measure, method
        self.high = measure["better"] == "high"
        self.thin, self.place, self.each = thresholds
        self.m = m = method.m
        self.all, self.points = ([n for n in group if m in n.value] for group in (numbers, points))
        self.samples, self.peers = [], peers
        self.steps, self.turns, self.calls = {}, [], {}
        separate = any(n.variant[1] == "mlx-swift" and n.way.get("runner") == "next/run.py" for n in self.all)
        def comparable(a,b):
            return (not separate or method.program(a,b)) and method.same(a,b)
        # Across sets take the nearest compatible predecessor, preferring one without a warning.
        for i,b in enumerate(self.points):
            prior = None
            for a in self.points[i+1:]:
                if a.session == b.session or a.single != b.single or a.version > b.version or not comparable(a,b):
                    continue
                prior = prior or a
                if not method.note(a,b):
                    prior = a
                    break
            if prior:
                a = prior
                self.steps[a,b] = False
                if same_build(a,b) and method.note(a,b) not in ("system","programs"):
                    pct = self.percent(a,b)
                    if isfinite(pct):
                        self.samples.append(({a.session,b.session}, abs(pct)))
        peers.extend(self.samples)
        # Within a set every compatible older release on the same unit is a comparison.
        sets = defaultdict(list)
        for n in self.all:
            sets[n.session, n.data.get("unit"), n.single].append(n)
        for starts in sets.values():
            for a,b in product(starts, repeat=2):
                if a.version >= b.version or not comparable(a,b):
                    continue
                self.steps[a,b] = alternating(a,b,m)
                if self.steps[a,b]:
                    self.turns.append((a,b))

    def percent(self, a, b):
        x,y = (a,b) if self.high else (b,a)
        return 100 * ((y.value[self.m] - x.value[self.m]) / x.value[self.m])

    def spread(self, a, b):
        for source,samples in (("cell",self.samples), ("device",self.peers)):
            pool = sorted(v for sessions,v in samples if sessions.isdisjoint((a.session,b.session)))
            if len(pool) >= 4:
                return pool[-2 if len(pool) < 10 else ceil(.9*len(pool))-1], source, len(pool)
        return None, None, len(pool)

    def apart(self, a, b):
        x,y = a.runs[self.m], b.runs[self.m]
        return max(x) < min(y) or max(y) < min(x)

    def move(self, a, b):
        return 100 * (Fraction(b.value[self.m]) / Fraction(a.value[self.m]) - 1)

    def clears(self, a, b, limit, floor=5):
        move = self.move(a,b)
        threshold = limit if move > 0 else limit / (1 + limit/100)
        return round(abs(move),1)*10 > ceil(round(10*max(floor,threshold),6))

    def nights(self, n):
        days = defaultdict(list)
        days[n.day].append(n.value[self.m])
        for p in self.points:
            if (p != n and p.version == n.version and self.method.same(p,n)
                    and self.method.note(p,n) in (None, "short prompt")):
                days[p.day].append(p.value[self.m])
        return len(days), [v for day in sorted(days)[-3:] for v in days[day]]

    def evidence(self, a, b):
        m, pct, note = self.m, self.percent(a,b), self.method.note(a,b)
        spread, source, count = self.spread(a,b)
        size = min(len(p.runs[m]) for p in (a,b))
        enough = size >= 3 or size == 2 and self.thin is not None and self.apart(a,b) and self.clears(a,b,self.thin,10)
        changed = False if same_build(a,b) else True if a.version != b.version or a.w.get("builds") and b.w.get("builds") else None
        confirmed, days = False, None
        if changed:
            (na,old), (nb,new) = self.nights(a), self.nights(b)
            days = [na,nb]
            if not note and self.steps.get((a,b)):
                confirmed = self.apart(a,b)
            elif not note and min(days) >= 2 and not (m == "memory_mb" and "gpu programs" in b.way):
                confirmed = all((1 if pct > 0 else -1)*((y/x if self.high else x/y)-1)*100 > max(5,spread or 0)
                                for x,y in product(old,new))
        small = abs(pct) <= max(5,spread or 0)
        ready = changed and enough and spread is not None
        if pct >= -5: drop = None
        elif small: drop = "within-spread"
        elif note: drop = "other-build" if note == "build" else "unconfirmed"
        elif changed is False: drop = "same-build"
        elif not ready: drop = "unjudged"
        else: drop = "regression" if confirmed else "unconfirmed"
        return small, ready and confirmed, (changed, spread, source, count, days, enough, confirmed, drop)

    def call(self, a, b):
        m, pct = self.m, self.percent(a,b)
        if a.version == b.version:
            return "same"
        direction = "slower" if pct < 0 else "faster"
        clean = not self.method.note(a,b)
        if clean and self.steps.get((a,b)) and self.place is not None:
            if not self.clears(a,b,0):
                return "small"
            first = all(p.data.get("conditions",{}).get("reply") == "first" for p in (a,b))
            if (m == "memory_mb" or not first) and self.place < 100 and self.apart(a,b) and self.clears(a,b,self.place):
                return direction
            return "open"
        small, decided, _ = self.evidence(a,b)
        return "small" if small else direction if decided else "open"

    def agreement(self, a, b):
        """One night's evidence for a rise, a fall, little movement or no decision."""
        move = round(self.move(a,b),1)
        if self.apart(a,b) and (abs(move) > 3 if self.each == 3 else self.clears(a,b,self.each)):
            return 1 if move > 0 else -1
        x,y = a.runs[self.m], b.runs[self.m]
        if abs(move) <= 5 and (min(y)*1.05 >= max(x) or max(y) <= min(x)*1.05):
            return 0

    def decide(self, pairs):
        if self.place is None:
            return max(pairs, key=lambda pair:max(p.when for p in pair))
        recent = sorted(pairs, key=lambda pair:min(t for n in pair for t in n.times[self.m]), reverse=True)
        votes = [(pair,vote) for pair in recent if (vote := self.agreement(*pair)) is not None]
        if not votes or not votes[0][1]:
            chosen = recent[0]
            if self.call(*chosen) in ("slower","faster"):
                self.calls[chosen] = "open"
            return chosen
        chosen, vote = votes[0]
        agree = [pair for pair,_ in takewhile(lambda item:item[1] == vote, votes)]
        if len({b.day for a,b in agree}) >= 2:
            self.calls[chosen] = "faster" if (vote > 0) == self.high else "slower"
        elif self.call(*chosen) in ("slower","faster") and any(self.call(*p) != self.call(*chosen) for p in agree):
            self.calls[chosen] = "open"
        return chosen

    def facts(self, a, b, change=False):
        m = self.m
        clock = "engine" if m in b.w.get("own", ()) else None
        if change and not clock and any(m in p.data["values"] and not isclose(p.data["values"][m]["v"],p.value[m],rel_tol=1e-6)
                                        for p in (a,b)): clock = "launches"
        return clock, *b.row, [a.label,b.label]

    def change(self, n, version, changes):
        """Try alternating starts first, then a different day of the nearest older version."""
        m, method = self.m, self.method
        # Each alternating pair already measured both releases on one file.
        turns = [(a,b) for a,b in self.turns if a.version == version and b.version == n.version and
                 all(method.same(p,n,known=True) and not method.note(p,n) for p in (a,b))]
        if turns:
            a,b = self.decide(turns)
        else:
            prior = [p for p in self.points if p.version == version and method.same(p,n) and not method.note(p,n)]
            a,b = next((p for p in prior if p.day != n.day), None), n
            if not a or m == "memory_mb" or not self.apart(a,b):
                return
            for p in (a,b):
                if not p.w["complete"].get(m):
                    return
                if m in ("decode_tps","prefill_tps","ttft_ms") and (
                        p.w.get("doubt") or p.data.get("conditions",{}).get("reply") in ("first","after start-up")):
                    return
            if any((1 if self.move(a,b) > 0 else -1)*self.move(p,b) <= 5 for p in prior):
                return "small"
        decision = self.calls.get((a,b)) or self.call(a,b)
        percent = abs(b.value[m]/a.value[m]-1)*100
        if decision in ("slower", "faster") and isfinite(percent) and isfinite(self.percent(a,b)):
            self.steps.setdefault((a,b), False)
            word = self.measure.get("improved" if decision == "faster" else "worse", decision)
            changes.append((*self.key, a.id, b.id, decision, percent, a.value[m], b.value[m], bool(turns), word, *self.facts(a,b,True)))
        return decision

    def possible_loss(self, b, older, version, call, unsettled):
        """A possible loss compares the printed values unless the engine supplied the clock."""
        method, m = self.method, self.m
        # Alternating starts can leave a comparison open even when a file name
        # alone cannot identify the same file across two sets.
        same_variant = call == "open" or any(a.version == version and method.same(a,b) for a in older)
        choices = (a for a in older if method.clock(a,b) and (not same_variant or method.same(a,b,True)))
        a = max(choices, key=lambda a:(a.version, method.same(a,b), a.session == b.session, a.when), default=None)
        if not a:
            return
        if a.variant[0] != b.variant[0]:
            changed = "file"
        elif not method.same(a,b,True):
            changed = "settings"
        elif not method.same(a,b,known=True):
            return
        else:
            changed = None if method.same(a,b) else "unsure"
        x,y = (p.value[m] if m in b.w.get("own", ()) else p.data["values"].get(m,{}).get("v",p.value[m])
               for p in (a,b))
        loss = (Fraction(str(y))/Fraction(str(x))-1) * (-100 if self.high else 100)
        if loss > 5:
            unsettled.append((*self.key, a.id, b.id, "slower", float(loss), x, y, alternating(a,b,m),
                              self.measure.get("worse", "slower"), *self.facts(a,b), changed))

    def results(self, shown, pairs, changes, unsettled):
        m = self.m
        if shown:
            variants = [shown]
            for n in sorted(self.all, key=lambda n:(n.w["complete"].get(m, False), n.version[1], n.when), reverse=True):
                if not any(self.method.same(n,p,True) for p in variants):
                    variants.append(n)
            for n in variants:
                if n not in self.all:
                    continue
                older = [a for a in self.all if a.single == n.single and a.version < n.version and self.method.program(a,n)]
                version = max((a.version for a in older if self.method.same(a,n,True)), default=None)
                call = self.change(n, version, changes)
                if n is shown and call in (None,"open"):
                    self.possible_loss(n,older,version,call,unsettled)
        # A comparison may involve an older standard even when neither release is shown.
        if self.place is not None and len(self.turns) > 1:
            groups = defaultdict(list)
            for a,b in self.turns:
                if not self.method.note(a,b):
                    groups[a.version,b.version].append((a,b))
            for group in groups.values():
                while len(group) > 1:
                    ref = group[0][1]
                    same = [p for p in group if self.method.same(p[1],ref) and not self.method.note(p[1],ref)]
                    if len(same) > 1:
                        self.decide(same)
                    group = [p for p in group[1:] if p not in same]
        for (a,b), turns in self.steps.items():
            pct = self.percent(a,b)
            if isfinite(pct):
                pairs.append((*self.key, a.id, b.id, self.calls.get((a,b)) or self.call(a,b),
                              pct, a.session == b.session, turns, self.facts(a,b)[0], *self.evidence(a,b)[2]))


def expected(book, inventory, removed, absent, placed):
    """Use only the independent inventory and timed launch votes, including for hidden variants."""
    methods = {m:Method(m, book.lines("ways").values()) for m in book.measures}
    swings, peers = defaultdict(list), defaultdict(list)
    for line in book.lines("swings").values():
        swings[line["measure"]].append(line)
    groups = []
    for row, cells in book.rows.items():
        machine, proc, model, task, col = row
        rid = book.names[row]
        if not book.catalog["conditions"][col].get("listed",True):
            continue
        family = "short" if book.lines("tasks").get(task,{}).get("family") == "short" else "long"
        for rt, members in cells.items():
            if rt not in book.lines("runtimes") or len(members) < 2:
                continue
            numbers = {n.id:Point(n, placed) for n in members if n.id and n.id not in removed}
            candidates = [numbers[i] for i in sorted(numbers)]
            ordered = sorted((n for n in candidates if n.w["order"] and not (n.w.get("refused") or n.w.get("lab"))),
                             key=lambda n:n.when, reverse=True)
            points, seen = [], defaultdict(list)
            for n in ordered:
                earlier = seen[n.day,n.version]
                if not n.w.get("guest") and not any(all(m in p.value and methods[m].same(n,p) for m in n.value)
                                                    for p in earlier):
                    points.append(n)
                    earlier.append(n)
            picks = {} if ("newest",rid) in absent else inventory[rid]["cells"][rt]["show"].get("newest", {})
            for m,measure in book.measures.items():
                facts = dict(machines=machine, processors=proc, models=model, tasks=task, runtimes=rt, measures=m)
                if "watched" in book.lists and not any(all(line[k] == "*" or v in line[k] for k,v in facts.items())
                                                      for line in book.lines("watched").values()):
                    continue
                if measure.get("better") not in ("high","low") or sum(m in n.value for n in ordered) < 2:
                    continue
                thresholds = limits(swings[m], machine, proc, rt, book.kinds.get(machine), family, m)
                group = Comparisons((rid,rt,m), measure, methods[m], ordered, points,
                                    thresholds, peers[machine,proc,task,m])
                groups.append((group, numbers.get(picks.get(m))))
    pairs, changes, unsettled = [], [], []
    for group,shown in groups:
        group.results(shown,pairs,changes,unsettled)
    calls = dict.fromkeys(("same","small","open","slower","faster"),0) | Counter(p[5] for p in pairs)
    drops = ("regression","unconfirmed","other-build","within-spread","same-build","unjudged")
    totals = {rt:dict(slower=0,faster=0) for rt,line in book.lines("runtimes").items() if "runtime" not in line}
    losses = Counter(p[-1] for p in pairs)
    for change in changes: totals[change[1]][change[5]] += 1
    return pairs, changes, unsettled, dict(pairs=len(pairs), calls=calls, drops={k:losses[k] for k in drops}, changes=totals)


def faults(expected, watch):
    common = ("row","runtime","measure")
    change = ("from","to","way","percent","from_value","to_value","in_turns","word","clock")
    for section, rows, fields in (
            ("pairs", expected[0], ("old","new","call","pct","one_set","in_turns","clock","build_changed",
                                    "spread","spread_from","spread_n","days","enough","confirmed","drop")),
            ("changes", expected[1], change), ("unsettled", expected[2], change)):
        got = (watch.get("meta",{}) if section == "unsettled" else watch).get(section)
        if not isinstance(got, list) or len(got) != len(rows):
            what = "possible losses" if section == "unsettled" else section
            yield dict(text=f"The release watch should have {len(rows)} {what}.")
            continue
        def signature(row):
            return tuple(v if type(v) in (int,float) else encode(v) for v in row)
        wanted = Counter(map(signature, rows))
        for item in got:
            values = tuple(item.get(k) for k in common + fields)
            if section != "pairs":
                values += tuple(item.get("facts",{}).get(k) for k in ("machine","processor","model","task","condition","releases"))
            if section == "unsettled":
                values += (item.get("changed"),)
            key, match = values[:5], signature(values)
            wanted[match] -= 1
            if wanted[match] < 0 or any(type(i) is not int for i in key[3:]):
                yield dict(text=f"The release watch disagrees in row {key[0]}, {key[1]}, {key[2]}, "
                                f"numbers {key[3]} and {key[4]} in {section}.")
                break
    for k,v in expected[3].items():
        if encode(watch.get("meta",{}).get(k)) != encode(v):
            yield dict(text=f"The release watch has incorrect counts for {k}.")

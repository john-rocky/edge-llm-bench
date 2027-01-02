"""Selection pools. All scores and tie breakers use the original measurements."""
from collections import defaultdict, namedtuple
from copy import copy
from datetime import date
from functools import cached_property
from statistics import median_low
from .readings import pause_differs
from .evidence import ordered
from .limits import value_text
from .sets import preferred
from .words import head_notes

REPLY = "decode_tps"
FAILED = "The only file failed the check of its answers"
OLDER = "Timed in an older way that day"
PROGRAM_MEASURES = {"decode_tps", "prefill_tps", "ttft_ms"}
Selection = namedtuple("Selection", "own picks")


def weak_reply(n):
    return REPLY in n.wrong or REPLY in n.incomplete


def usable_files(ns):
    return [n for n in ns if n.ok is not False] or ns


def same_program(a, b, facts=("program","runner")):
    """Match the program name and the requested facts recorded on both sides."""
    if a.data.get("program") != b.data.get("program"):
        return False
    left, right = (n.data["watch"]["way"] for n in (a, b))
    return all(left[k] == right[k] for k in set(facts) & left.keys() & right.keys())


def compatible(a, b):
    return (a.variant[2:] == b.variant[2:] and same_program(a,b) and
            all(a.settings[k] == b.settings[k] for k in a.settings.keys() & b.settings.keys()))


def representatives(b, ns, mode):
    # Compatibility is not transitive. Only retained numbers can suppress a later one.
    warnings = {n:holding(b,n,mode) for n in ns}
    demoted = {n:bool(w) for n,w in warnings.items()}
    groups = defaultdict(list)
    # When neither half suffices, a complete whole still precedes a short set.
    ranked = sorted(ns, key=lambda n: (not n.runs.complete, bool(n.short), demoted[n], n.tie))
    for n in ranked:
        groups[n.variant].append(n)
    for n in ranked:
        peers = groups[n.variant]
        if n not in peers:
            continue
        winner = n
        if n.runs.complete and len(peers) > 1:
            alike = [x for x in peers if x.runs.complete and demoted[x] == demoted[n]
                     and x.runs.way == n.runs.way and compatible(n,x) and not warnings[n] < warnings[x]]
            winner = preferred(alike)
        # A set with fewer warnings is no repeat of one that has all of them and more, unless it is the shorter one.
        groups[n.variant] = [x for x in peers if x is not winner and (not compatible(winner,x) or
                             warnings[x] < warnings[winner] and not shorter(x,winner))]
        yield winner


def shorter(a, b):
    return (not a.runs.complete, bool(a.short)) > (not b.runs.complete, bool(b.short))


def default_sampler(n):
    value = n.x["settings"]["sampler"]
    return isinstance(value, str) and (value in ("engine-default", "as the file or the engine sets it")
                                       or value.startswith("model file: "))


def measured_again(n, other):
    """A later day can replace a faster reply even across programs that count releases together."""
    if other.day <= n.day or other.series != n.series or other.variant[2:] != n.variant[2:]:
        return False
    if other.variant[0] != n.variant[0] and not (n.release[0] and other.release == n.release):
        return False
    if shorter(other, n) or len(other.ids) < len(n.ids):
        return False
    return all(n.settings[k] == other.settings[k] or
               (k == "sampler" and default_sampler(n) and default_sampler(other))
               for k in n.settings.keys() & other.settings.keys())


def holding(b, n, mode, scoped=False):
    """The warnings of a number that this view minds."""
    found = set()
    for word_id in n.asides:
        line = b.aside(word_id)
        machines = line.get("machine", "*")
        machines = {machines} if isinstance(machines, str) else set(machines)
        if "measures" in line or not machines & {"*", n.row[0], "kind:" + str(b.kinds.get(n.row[0]))} or scoped and "*" in machines:
            continue
        modes = line.get("views", ["*"])
        if "*" in modes or mode in modes:
            found.add(word_id if "*" in machines else line["id"])
    return found


def behind(b, n, mode):
    return bool(holding(b, n, mode))


def not_outdone(b, ns, mode):
    """Drop each number that has all the warnings of another one and more."""
    warnings = [(n,holding(b,n,mode)) for n in ns]
    return [n for n,own in warnings if all(other >= own or other - own for _,other in warnings)]


class Pool:
    """Representatives, one common reply length, and the eligible class of a cell or group."""
    def __init__(self, b, ns, mode="newest", cache=None, aside=None):
        self.book, self.ns, self.mode = b, ns, mode
        self.aside = aside
        self.cache = {} if cache is None else cache
        self.cache[mode] = self
        # Failed files drop out before selection and the common reply length.
        usable = usable_files(ns)
        # Unlisted programs share one release count and cannot trigger a split, and neither can one that has only failed files.
        self.split = len({n.series for n in usable if n.series[0] == 0}) >= 2
        self.reps = list(representatives(b, usable, mode))
        preferred = [n for n in usable if not holding(b, n, mode, scoped=True)]
        candidates = list(representatives(b, preferred, mode)) if preferred and len(preferred) < len(usable) else self.reps
        lengths = [n.reply for n in candidates if n.reply is not None]
        task = b.lines("tasks").get(ns[0].row[3], {}) if ns else {}
        self.by_measure = b.options.get("fastest_by") == "measure"
        self.lengths = task.get("prompt_tokens"), task.get("tokens")
        self.count = self.lengths[1] or (median_low(lengths) if lengths else None)
        tier = max((n.tier for n in candidates), default=None)
        self.tier = [n for n in candidates if n.tier == tier]

    def for_view(self, mode):
        if mode not in self.cache:
            Pool(self.book, self.ns, mode, self.cache)
        return self.cache[mode]

    def newer_set(self, n):
        if self.mode not in ("newest","fastest") or not n.runs.complete:
            return
        # A short number already has its own warning. Only complete numbers
        # could have stood here before grading the sets independently.
        newer = [x for x in self.ns if not x.short and x.tie[:3] < n.tie[:3] and x.variant == n.variant
                 and compatible(n,x) and x.runs.way == n.runs.way
                 and behind(self.book,x,self.mode) == behind(self.book,n,self.mode)
                 and not holding(self.book,n,self.mode) < holding(self.book,x,self.mode)]
        if newer:
            x = min(newer,key=lambda x:x.tie)
            reason = ("it has fewer launches or passes"
                      if not x.runs.complete or x.runs.grade < n.runs.grade
                      else "it was run in another way or not in turns with another runtime")
            return f"a newer set of runs, of {x.display_date}, does not give this number: {reason}"

    def score(self, n, m):
        return n.values[m]["v"] * (-1 if self.book.measures[m].get("better") == "high" else 1)

    def speed(self, n):
        count, v = self.count, n.values
        if count and n.reply is not None and "total_ms" in v:
            if count == n.reply:
                return (0, v["total_ms"]["v"])
            if "decode_tps" in v:
                return (0, v["total_ms"]["v"] + (count-n.reply)/v["decode_tps"]["v"]*1000)
        if count and "ttft_ms" in v and (count == 1 or "decode_tps" in v):
            return (0, v["ttft_ms"]["v"] + ((count-1)/v["decode_tps"]["v"]*1000 if count != 1 else 0))
        if "total_ms" in v and count in (None, n.reply):
            return (0, v["total_ms"]["v"])
        return (1, tuple((0,self.score(n,m)) if m in v else (1,)
                         for m in self.book.measures))

    def priority(self, n):
        return (True, None, False).index(n.ok), behind(self.book, n, self.mode)

    def time_key(self, n):
        return self.speed(n), n.tie

    def fastest_key(self, n):
        if self.by_measure or "ttft_ms" in n.values or "total_ms" in n.values:
            return 0, self.time_key(n)
        rates = ("prefill_tps", "decode_tps")
        if all(self.lengths) and all(m in n.values for m in rates):
            seconds = sum(size / n.values[m]["v"] for size, m in zip(self.lengths, rates))
            return 1, seconds, n.tie
        return 2, self.time_key(n)

    def newest_key(self, n):
        return self.priority(n), self.time_key(n)

    def writer(self, ns):
        """The one with the highest reply speed, of two alike the newest. A note at the head decides between equal printed speeds."""
        if self.book.options.get("fastest_by") != "reply":
            return None
        ns = [n for n in ns if REPLY in n.values]
        best = min(ns, key=lambda n: (weak_reply(n), -n.values[REPLY]["v"], n.tie), default=None)
        def printed(n):        # from the value that the page gets
            return value_text(self.book, n, REPLY, n.data["values"][REPLY]["v"])
        same = [n for n in ns if weak_reply(n) == weak_reply(best) and printed(n) == printed(best)]
        if len(same) > 1:
            notes = {n:head_notes(self.book,n,"fastest") for n in same}
            clean = [n for n in same if not any(notes[x] < notes[n] for x in same)]
            best = min(clean, key=lambda n: (-n.values[REPLY]["v"], n.tie))
        return best

    def by_program(self, candidates):
        programs = defaultdict(list)
        for n in candidates:
            programs[n.series].append(n)
        return list(programs.values())

    def fastest_programs(self, m, newest):
        """What the listed programs can give for a measure of the fastest view: of all their candidates, a warning more already counted, the best of each."""
        pool = [n for n in self.eligible([newest[m]] if m in newest else [], m) if n.series[0] == 0]
        if m == REPLY and self.book.options.get("fastest_by") == "reply":
            # Every candidate of every program. The one that stood best in its own program may not be the best here.
            return [n for n in [self.writer(pool)] if n]
        return [self.writer(group) or min(group, key=self.fastest_key) for group in self.by_program(pool)]

    def last_sets(self, m=None):
        """The sets of the last release with the best answers of each program that no warning puts behind."""
        last = defaultdict(list)
        for group in self.by_program(self.tier):
            latest = max(n.release for n in group)
            group = [n for n in group if n.release == latest]
            best = min(self.priority(n)[0] for n in group)
            last[best] += [n for n in group if self.priority(n)[0] == best and (m is None or m in n.values)]
        return [n for answers in sorted(last) for n in not_outdone(self.book, last[answers], self.mode)]

    def newest_ones(self, m=None):
        """Pick the last release and best answers per program. Set aside extra warnings before checking for later measurements."""
        front = self.last_sets(m)
        return [n for n in front if not any(measured_again(n, other) for other in front)]

    @cached_property
    def latest(self):
        # History needs the owner. Fastest and the rival pool need the
        # individual measures, even if newest is listed after them.
        last = self.newest_ones()
        answers = min((self.priority(n)[0] for n in last), default=None)
        own = min((n for n in last if self.priority(n)[0] == answers), key=self.time_key, default=None)
        def programs(m):
            return [min(group, key=self.time_key) for group in self.by_program(n for n in self.newest_ones(m) if n.series[0] == 0)]
        return Selection(own, self.combine(own, programs))

    def newest(self):
        return self.latest.own

    def guests(self, shown, m=None):
        """The numbers that Newest shows, and the sets that stepped aside there for a later one, counted in the same way."""
        shown = [n for n in shown if n]
        newest = self.for_view("newest")
        kept, ways = newest.newest_ones(m), {n.series for n in shown}
        aside = [n for n in newest.last_sets(m) if n not in kept and n.series in ways]
        return list(dict.fromkeys(n for n in shown + aside if n.ok is not False))

    def eligible(self, newest, m=None):
        # Every guest gets in, even with a warning.
        guest = self.guests(newest, m)
        candidates = [n for n in self.tier if n.ok is True and n not in guest and (m is None or m in n.values)] + guest
        ahead = not_outdone(self.book, candidates, self.mode)
        return ahead + [n for n in guest if n not in ahead]

    def opponents(self, visible):
        """Keep a result demoted by a warning as a rival only if a view displays it for this measure."""
        if not self.tier:
            return
        shown = self.tier[0].tier[1:]
        # Visibility narrows the fastest fallback, without promoting a day
        # pick past the row's variant, class or warning rules.
        newest = self.for_view("newest").latest
        ordinary = self.eligible([newest.own])
        # A guest for one measure cannot put a whole set behind it.
        for n in newest.picks.values():
            if n.ok is not False and n not in ordinary:
                ordinary.append(n)
        extra = [n for n in self.reps if n not in ordinary and n.ok is not False
                 and not behind(self.book,n,self.mode)
                 and (n.tier[1:] >= shown or n.tier[2] >= shown[1])]
        for n in ordinary + extra:
            demoted = behind(self.book,n,self.mode)
            for m in n.values:
                if m not in n.unusable and (not demoted or m in visible.get(n, ())):
                    yield m,n

    def contenders(self, visible):
        """Sort by printed value, then by the newest measurement."""
        groups = defaultdict(list)
        for m,n in self.opponents(visible):
            groups[m].append(n)
        for m,group in groups.items():
            group.sort(key=lambda n:(self.score(n,m), n.tie))
        return groups

    def combine(self, own, programs, guests=None):
        """Only reply speed, prompt speed and first token may change programs. programs(m): what the listed ones can give for a measure. guests: those of each measure."""
        picks = {}
        for m in self.book.measures:
            choices = [n for n in programs(m) if m in n.values] if self.split and m in PROGRAM_MEASURES else []
            if choices:
                answers = min(self.priority(n)[0] for n in choices)
                choices = [n for n in choices if self.priority(n)[0] == answers]
                ahead = not_outdone(self.book, choices, self.mode)
                choices = [n for n in choices if n in ahead or guests and n in guests[m]]
                picks[m] = min(choices, key=lambda n: (m in n.wrong, self.score(n,m), n.tie))
            elif own and m in own.values:
                picks[m] = own
        return picks

    def fastest_by_measure(self, guests):
        candidates = self.eligible(dict.fromkeys(n for ns in guests.values() for n in ns))
        picks = {}
        for m in self.book.measures:
            choices = [n for n in candidates if m in n.values and (n.ok or n in guests[m])]
            if choices:
                picks[m] = min(choices, key=lambda n: (self.score(n,m), n.tie))
        return picks

    @cached_property
    def reply_pick(self):
        # A guest from another program may own a single measure but not the cell.
        return self.writer(self.eligible([self.for_view("newest").latest.own]))

    def kept_picks(self, view):
        """Rank only the values left, then use the whole numbers for words and pairs."""
        originals = {}
        for n,changed in self.aside.items():
            values = {m:v for m,v in n.values.items() if m not in changed}
            if values:
                part = copy(n)
                part.values = values
                part.data = dict(n.data, values={m:n.data["values"][m] for m in values})
                originals[part] = n
        picks = Pool(self.book, list(originals), self.mode).choose(view)
        return {m:originals[n] for m,n in picks.items()}

    def choose(self, view):
        if self.aside:
            return self.kept_picks(view)
        if view.get("pick") != "fastest":
            return self.latest.picks

        newest = self.for_view("newest").latest
        # Where Newest shows no number for a measure, the sets that stepped aside for the cell's own are its guests.
        guests = {m:self.guests([newest.picks.get(m) or newest.own], m if m in newest.picks else None) for m in self.book.measures}
        if not self.split and self.by_measure:
            return self.fastest_by_measure(guests)
        programs = lambda m: self.fastest_programs(m, newest.picks)
        if self.reply_pick:
            return self.combine(self.reply_pick, programs, guests)
        # A result admitted solely to supply a speed cannot supply total time or memory without an answer check.
        invited = self.guests([newest.own])
        owners = (n for n in self.eligible([newest.own]) if n.ok or n in invited)
        if newest.own and newest.own.ok is not False and not self.by_measure:
            # Use the published medians reconstructed from the launches.
            ceiling = newest.own.data["values"].get("total_ms")
            if ceiling:
                owners = (n for n in owners if n.data["values"].get("total_ms", ceiling)["v"] <= ceiling["v"])
        own = min(owners, key=self.fastest_key, default=None)
        return self.combine(own, programs, guests)

    def history(self, *, memory=False):
        newest = self.newest()
        if not newest:
            return []
        # For each numbered release, among the entries compatible with the newest pick: the least short, then without a needless warning, then the first.
        by_release = {}
        for n in self.reps:
            release = n.x.get("release")
            if release != newest.x.get("release") and (n.mark or "").startswith("name:"):
                continue
            if n.release[0] and compatible(newest, n):
                by_release.setdefault(release, []).append(n)
        for release, entries in by_release.items():
            full = [n for n in entries if not any(shorter(n,x) for x in entries)]
            clean = not_outdone(self.book, full, self.mode)
            by_release[release] = next(n for n in full if n in clean)
        return [n.id for n in ordered(by_release.values()) if memory or not pause_differs(n.data, newest.data)][:6]


def older_timings(pool, newest):
    """Keep the whole cell if Newest shows an older timing for any measure."""
    older = {}
    for n in pool.ns:
        for word in n.asides:
            line = pool.book.aside(word)
            if (line.get("label") if line else word) == "older way of measuring":
                older.setdefault(n,set()).update(n.values.keys() & line.get("alters",n.values))
    if not older or (newest and not older.keys().isdisjoint(newest.latest.picks.values())):
        return {}
    current = {(n.mark,n.series) for n in pool.ns if n not in older}
    return {n:ms for n,ms in older.items() if (n.mark,n.series) in current}


def same_day(b, groups, aside, view):
    """Only when a group wins can its older numbers fill an empty cell."""
    emptied = defaultdict(dict)
    for key,group in groups.items():
        for rt,ns in group.items():
            older = {n:aside[n] for n in ns if n in aside}
            if older:
                group[rt] = [n for n in ns if n not in older and n.ok is not False]
                if not group[rt]:
                    emptied[key][rt] = older
    held = lambda n: holding(b, n, view["id"], scoped=True)
    at = day_group(groups, b.lines("runtimes"), held)
    return (at[0], groups[at], emptied.get(at,{})) if at else (None, {}, {})


def day_group(groups, known, held):
    """Prefer a recent shared day, trying first without numbers put behind by a warning."""
    def pairs(fits):
        return {k for k,g in groups.items() if sum(any(map(fits, ns)) for rt,ns in g.items() if rt in known) >= 2}
    met = pairs(lambda n: not held(n)) or pairs(lambda n: True)
    if not met:
        return None
    day = max(d for d,_ in met)
    for fits in (lambda n: not n.alone and not held(n), lambda n: not n.alone):
        made = pairs(fits)
        if not made:
            continue
        last = max(d for d,_ in made)
        if (date.fromisoformat(day) - date.fromisoformat(last)).days <= 35:
            day, met = last, made
            break

    def rank(k):
        # Every number of the day counts when choosing between its groups.
        listed = [ns for rt,ns in groups[k].items() if rt in known and ns]
        return -len(listed), min(n.tie for ns in listed for n in usable_files(ns))
    return min((k for k in met if k[0] == day), key=rank)


def pools_for(b, full, view):
    fields = view.get("apart", [])
    daily = view.get("one_day")
    if not daily and "unit" not in fields:
        return None, {rt:p.for_view(view["id"]) for rt,p in full.items()}, {}
    groups = defaultdict(lambda:defaultdict(list))
    for rt,pool in full.items():
        for n in pool.ns:
            if ("unit" in fields and n.x.get("unit") is None and
                    b.lines("machines").get(n.row[0], {}).get("several")):
                continue
            key = (n.day, tuple(n.field(f) for f in fields)) if daily else (None, ())
            groups[key][rt].append(n)
    if not daily:
        day, leader, emptied = None, groups[None, ()], {}
    else:
        first = next((v for v in b.views.values() if v.get("pick") == "newest" and not v.get("one_day")), None)
        pools = pools_for(b, full, first)[1] if first else {}
        aside = {n:ms for rt,pool in full.items() for n,ms in older_timings(pool, pools.get(rt)).items()}
        day, leader, emptied = same_day(b, groups, aside, view)
    pools = {rt:Pool(b, leader.get(rt, []), view["id"], aside=emptied.get(rt)) for rt in full}
    return day, pools, emptied


def reason(b,row,rt):
    key = (*row[:2],rt,row[2])
    matches = [(tuple(x == "*" for x in k), i, v["text"]) for i,(k,v) in enumerate(b.lines("reasons").items())
               if all(x in ("*",y) for x,y in zip(k,key))]
    if matches:
        return min(matches)[2]
    if (row,rt) in b.broken:
        return b.broken[row,rt][1]
    kept = b.rows[row][rt]
    if kept:
        return ordered(kept)[0].apart
    others = b.other.get((row[:4],rt),{})
    labels = [others[k] for k in sorted(others,key=b.ranks["condition"].get)]
    return "Measured only with: " + ", ".join(labels) if labels else "Not measured yet"


def unit_unsaid(b, row, view):
    """Two runtimes ran on one day on a machine of which there are several, and one of them does not say on which."""
    if not b.lines("machines").get(row[0], {}).get("several"):
        return False
    met = defaultdict(lambda: ([], []))
    for rt, ns in b.rows[row].items():
        for n in ns if rt in b.lines("runtimes") else ():
            if not n.apart:
                runtimes, units = met[n.day, tuple(n.field(f) for f in view["apart"] if f != "unit")]
                runtimes.append(rt)
                units.append(n.x.get("unit"))
    return any(len(set(runtimes)) > 1 and None in units for runtimes, units in met.values())


def absence(row, rt, ns, pool, day, picks, emptied):
    b = pool.book
    if not ns:
        return reason(b,row,rt)
    if not picks:
        if pool.ns:
            return FAILED
        view = b.views[pool.mode]
        if not view.get("one_day"):
            return "Measured on an unknown unit"
        if day is None and unit_unsaid(b, row, view):
            return "Measured on one day, but the records do not say whether on one device"
        if day is None:
            return "No day on which two runtimes were measured together"
        if rt in emptied:
            return OLDER
        if any(n.day == day for n in ns):
            return "Measured that day on another unit or system build"
        return "Not measured that day"
    if len(picks) < len(b.measures):
        missing = dict.fromkeys((m for m in b.measures if m not in picks), "Not part of this measurement")
        running = [n.unfinished for n in picks.values() if n.unfinished]
        if running and "total_ms" in missing:
            missing["total_ms"] = running[0][:1].upper() + running[0][1:]
        # A rule of the list `withheld` that took a time away left its sentence in the notes.
        told = {text for n in picks.values() for text in n.notes}
        for rule in b.lines("withheld").values():
            if rule["says"] in told:
                missing.update(dict.fromkeys(missing.keys() & set(rule["measures"]), rule["says"]))
        for changed in emptied.get(rt,{}).values():
            for m in missing.keys() & changed:
                missing[m] = OLDER
        reasons = list(missing.values())
        return missing if len(set(reasons)) > 1 else reasons[0]

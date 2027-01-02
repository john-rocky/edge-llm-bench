"""Compare releases in a view before the launch details are removed."""
import argparse
import json
import re
import sys
from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta
from fractions import Fraction
from itertools import product, takewhile
from math import ceil, isfinite, isclose
from operator import itemgetter
from pathlib import Path
from statistics import median

if __package__:
    from . import engines, fields, read_lists
else:
    import engines, fields, read_lists

RULE_VERSION = "two-sittings-and-runs-v4"
VERDICTS = ("regression", "unconfirmed", "other-build", "within-spread", "same-build", "unjudged")
CALLS = ("same", "small", "open", "slower", "faster")
SPREAD_FLAG = ONE_NIGHT = 5
MIN_SPREAD_SAMPLES, P90_FROM, P90 = 4, 10, .9
MIN_RUNS, THIN_RUNS, MIN_TURNS = 3, 2, 3
NIGHTS_EACH, NIGHTS_READ = 2, 3
THIN_FLOOR, DECIMALS, PRECISION = 2 * ONE_NIGHT, 1, 6
DOUBLED = 100
MORE_NIGHTS, RESTLESS = 3, 8      # what two nights that agree need: scripts/changed.py has the same two
TENTHS = 10 ** DECIMALS
PERCENT = 100
FIELDS = ("machine", "processor", "task", "model", "condition")
ROUNDED = 1e-6      # the cells' values have seven digits; page/contract.py, other_values, takes the same width
COMPARED = ("worse", "better", "little", "open", "apart", "alone")
UNSETTLED = dict(apart="again", open="open_worse")      # the two ways to stand undecided, and the count of those that are worse
PLAIN = dict(room="context length", cpuKernels="CPU library", prompt_tokens="prompt tokens", reply_tokens="reply tokens", **{"pass before": "what ran before it"})      # facts that `facts` has no label for
WHY = {
    "same": "Both numbers are for the same release.",
    "small": "The move did not exceed the reporting limit.",
    "open": "There is too little evidence to attribute the move to the release.",
    "slower": "The confirmed loss exceeds the usual spread.",
    "faster": "The confirmed gain exceeds the usual spread.",
    "turns slower": "In alternating runs, every result for the newer release was worse than every result for the older one. The gap between medians exceeded the local threshold.",
    "turns faster": "In alternating runs, every result for the newer release was better than every result for the older one. The gap between medians exceeded the local threshold.",
    "turns small": "In alternating runs, the change did not exceed the reporting threshold.",
    "turns night": "In alternating runs, the change needs confirmation on a second night.",
    "turns little": "In alternating runs, the difference was too small to confirm on this machine.",
    "turns open": "In alternating runs, the ranges of results for the two releases overlapped.",
    "turns apart": "In alternating runs, different sets gave conflicting results.",
    "turns nights": "In alternating runs on {} nights, the result for the newer release was consistently {}.",
    "within-spread": "Runs of the same version differ this much here.",
    "same-build": "The build did not change.",
    "no build": "The record does not say which build ran.",
    "few": "Too few runs to decide.",
    "no spread": "The usual variation between runs of the same version is unknown here.",
    "one day": "One of the two versions was measured on one day only.",
    "some runs": "Not every run showed it.",
    "memory": "Only alternating runs of both releases can confirm this memory change.",
    "again": "Run the two releases in turns to check the loss.",
    "file": "Run both releases in turns on the new file to check the loss.",
    "setting": "Run both releases in turns with the settings of the newer number to check the loss ({}).",
}


def instant(text):
    """A start as something that can be ordered, to its last digit; Python 3.9 reads only some lengths of a second's fraction."""
    whole, fraction, zone = re.fullmatch(r"([^.]*?)(?:\.(\d+))?(Z|[+-]\d\d:?\d\d)", text).groups()
    zone = "+00:00" if zone == "Z" else zone if ":" in zone else zone[:3] + ":" + zone[3:]
    return datetime.fromisoformat(whole + zone), Fraction("0." + (fraction or "0"))


class Number:
    def __init__(self, ident, n):
        self.source = n
        w = self.w = n["watch"]
        self.id = ident
        self.day, self.session, self.label = n["day"], n["session"], n["release"]
        if n.get("program") == "mlx-swift" and w.get("way", {}).get("runner") == "next/run.py":
            self.label = n.get("label", self.label)
        self.own = set(w.get("own") or ())      # the measures whose launches give the engine's own value: nobody timed them
        self.unit, self.reply = n.get("unit"), n.get("conditions", {}).get("reply")
        self.file, self.name = n["file"]["mark"], n["file"].get("name")
        self.draft = (n.get("draft") or {}).get("name")
        draft = tuple(n["draft"].get(k) for k in ("mark", "mode", "most")) if n.get("draft") else None
        self.variant = dict(file=self.file, draft=draft, program=n.get("program"))
        self.settings, self.way = engines.variant_settings(n.get("program"), n.get("settings", {})), w.get("way", {})
        self.facts = {**self.way, **self.settings, "prompt_tokens": w.get("prompt_tokens"),
                      "builds": " and ".join(w.get("builds") or []) or None}
        order = w.get("order") or ()      # none: only shown, never compared
        self.single, self.order = len(order) == 1, tuple(order)
        while self.order and self.order[-1] == 0:
            self.order = self.order[:-1]
        self.release = self.single, self.order      # v2.0 and v2.0.0 are one release
        self.runs, self.starts = defaultdict(list), defaultdict(list)
        times = []
        for launch in w.get("launches", []):
            start = launch.get("start")
            if start:
                times.append(instant(start))
            for m, value in launch.get("values", {}).items():
                if isfinite(value) and value > 0:
                    self.runs[m].append(value)
                    if start:
                        self.starts[m].append(times[-1])
        self.shown = {m: x["v"] for m, x in n.get("values", {}).items() if isinstance(x, dict) and x.get("v")}
        self.value = {m: median(values) for m, values in self.runs.items()}
        self.time = self.day, bool(times), max(times, default=None), self.session


def unknown(value):
    return "unknown" in str(value).split(" and ")


UNSURE = "file: known by its name alone, perhaps another one now"


def unsure_file(a, b):
    """Two releases in two sets with a file known by its name alone: it can be another file of that name."""
    return a.file == b.file and a.file.startswith("name:") and a.release != b.release and a.session != b.session


def told(value):
    if isinstance(value, dict):
        return ", ".join(f"{k} {told(v)}" for k, v in value.items())
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def variant_words(n, shown):
    """What sets one variant apart from the one that the cell shows, as a reader knows it: the settings, the file, the draft model. The
    program only where nothing else says it: it follows from the build."""
    a, b = (engines.variant_settings(x.get("program"), x.get("settings") or {}) for x in (n, shown))
    out = [f"{k}: {told(a[k])}" for k in sorted(a.keys() & b.keys()) if differs(a[k], b[k])]
    if n["file"]["mark"] != shown["file"]["mark"]:
        name, other = n["file"].get("name"), shown["file"].get("name")
        out.insert(0, f"file: {name}" if name and name != other else f"file: {n['file']['mark'].rpartition(':')[2][:8]}")
    x, y = ({k: v for k, v in (d.get("draft") or {}).items() if k != "link"} for d in (n, shown))
    if x != y:
        out.append(f"draft: {x.get('name') or told(x) if x else 'none'}")
    if not out and n.get("program") != shown.get("program"):
        out.append(f"program: {n.get('program') or 'not told'}")
    if not out:
        before, after = ((x.get("watch") or {}).get("way") or {} for x in (shown, n))
        out.extend(f"{k}: {after[k]}" for k in ("program", "runner")
                   if k in before and k in after and differs(before[k], after[k]))
    return ", ".join(out)


def differs(a, b):
    return a != b and None not in (a, b) and not unknown(a) and not unknown(b)


class Ways:
    def __init__(self, m, rules, labels=()):
        self.m, self.labels = m, {**PLAIN, **dict(labels)}
        self.lines = [r for r in rules if r["measures"] == "*" or m in r["measures"]]
        self.allowed = {r["fact"] for r in self.lines} - {r["fact"] for r in self.lines if r["does"] == "cuts"}
        # A cut for every measure also separates the histories used to report possible losses.
        self.fixed = {r["fact"] for r in self.lines if r["does"] == "cuts" and r["measures"] == "*"}

    def cuts(self, a, b, variant=False):
        changes = [f"{k}: {x} before, {b.variant[k]} now" for k, x in a.variant.items() if x != b.variant[k]]
        for name in ("settings", "way"):
            left, right = getattr(a, name), getattr(b, name)
            # Differences in known settings always distinguish variants, even if a rule ignores the same fact in the measurement method.
            facts = left.keys() & right.keys()
            if name == "way":
                facts = facts & self.fixed if variant else facts - self.allowed
            for f in sorted(facts):
                if differs(left[f], right[f]):
                    changes.append(f"{f}: {left[f]} before, {right[f]} now")
        if variant:
            return changes
        if unsure_file(a, b):
            changes.append(UNSURE)
        if fields.pause_differs(a.source, b.source, self.m):
            changes.append("Only one set had a pause between replies.")
        if fields.start_differs(a.source, b.source, self.m):
            changes.append("Only one set had a start of the same program before its first replies.")
        if (self.m in a.own) != (self.m in b.own):
            changes.append("clock: " + " before, ".join("the engine's own" if self.m in p.own else "timed" for p in (a, b)) + " now")
        for p in (a, b):
            out = p.w.get("out", {})
            changes.extend(out[k] for k in (self.m, "*") if k in out)
        x, y = a.w.get("prompt_tokens"), b.w.get("prompt_tokens")
        if None not in (x, y) and abs(x - y) > max(2, min(x, y) / PERCENT):
            changes.append(f"prompt_tokens: {x} before, {y} now")
        x, y = a.w.get("reply_tokens"), b.w.get("reply_tokens")
        if self.m == "decode_tps" and None not in (x, y) and max(x, y) > 2 * min(x, y):
            changes.append(f"reply_tokens: {x} before, {y} now")
        return list(dict.fromkeys(changes))

    def told(self, a, b):
        """cuts() for a reader: files by their names, facts by their labels, one line for each. The stamp says nothing to a reader."""
        lines = {}
        for text in self.cuts(a, b):
            fact, colon, rest = text.partition(": ")
            if fact == "file" and a.file != b.file:
                rest = (f"another version of {b.name} now" if a.name == b.name else f"{a.name} before, {b.name} now") if a.name and b.name else "another one now"
            elif fact == "draft":
                (x, old), (y, new) = ((p.draft, p.variant["draft"][0]) if p.variant["draft"] else ("none", None) for p in (a, b))
                rest = (f"{x or 'one without a name'} before, {y or 'one without a name'} now" if x != y else "used in another way now" if old == new
                        else f"another version of {x} now" if x else "another one now")
            elif fact in ("prompt_tokens", "reply_tokens"):
                rest = rest.replace(".0 ", " ")
            if fact != "stamp":
                label = self.labels.get(fact, fact)
                lines[fact] = f"{label[0].lower() + label[1:] if label[1:2].islower() else label}: {rest}" if colon else text
        return list(lines.values())

    def unsure(self, a, b):
        """Nothing but a file that is known by its name alone keeps the two apart."""
        return unsure_file(a, b) and len(self.cuts(a, b)) == 1

    def note(self, a, b):
        for r in self.lines:
            if r["does"] != "notes" or (r.get("one_release") and a.release != b.release):
                continue
            if not r.get("one_set", True) and a.session == b.session:
                continue
            x, y, when = a.facts.get(r["fact"]), b.facts.get(r["fact"]), r["when"]
            if ((when == "differs" and differs(x, y)) or (when == "unknown" and (unknown(x) or unknown(y)))
                    or (when == "below" and any(v is not None and v < r["below"] for v in (x, y)))):
                x, y = (str(int(v)) if isinstance(v, float) and v.is_integer() else v for v in (x, y))
                return dict(kind=r["kind"], said=r["words"].format(old=x, new=y).replace(f"({x} and {x} tokens)", f"({x} tokens in both)"))

    def clean(self, a, b, beside=None):
        """beside: a number of b's release from the set of a. That set read one file for both releases."""
        known = beside is not None and not unsure_file(a, beside)
        return not [c for c in self.cuts(a, b) if not (known and c == UNSURE)] and not self.note(a, b)


def points_of(numbers, ways):
    kept = defaultdict(list)
    for n in numbers:
        same = kept[n.day, n.release]
        covered = (all(m in p.value and not ways[m].cuts(n, p) for m in n.value) for p in same)
        if not n.w.get("guest") and not any(covered):
            same.append(n)
            yield n


def build_changed(a, b):
    if a.release != b.release:
        return True
    if a.w.get("false_stamp") or b.w.get("false_stamp"):
        return False
    x, y = a.w.get("builds") or [], b.w.get("builds") or []
    return x != y if bool(x) == bool(y) else None


def next_noon(start, day):
    """Return noon on the next comparison day using the UTC offset of the launch start."""
    return datetime.combine(date.fromisoformat(day) + timedelta(days=1), time(12), start[0].tzinfo).isoformat()


def in_turn(a, b, m):
    starts = b.starts[m], a.starts[m]
    if a.session != b.session or min(map(len, starts)) < MIN_RUNS:
        return False
    order = sorted((t, side) for side, times in enumerate(starts) for t in times)
    return sum(x[1] != y[1] for x, y in zip(order, order[1:])) >= MIN_TURNS


def apart(a, b, m):
    x, y = a.runs[m], b.runs[m]
    return max(x) < min(y) or max(y) < min(x)


def enough_runs(a, b, m, limit):
    n = min(len(a.runs[m]), len(b.runs[m]))
    if n >= MIN_RUNS:
        return True
    if n < THIN_RUNS or limit is None or not apart(a, b, m):
        return False
    return passes(a, b, m, limit, THIN_FLOOR)


def passes(a, b, m, limit, floor):
    """Whether the move, with the one decimal that is shown, exceeds the limit rounded up to one decimal. A fall of the number is the
    same swing seen from the other side, so it needs fewer percent."""
    ratio = Fraction(b.value[m]) / Fraction(a.value[m])
    move = round(abs(ratio - 1) * PERCENT, DECIMALS)
    t = max(floor, limit if ratio > 1 else limit / (1 + limit / PERCENT))
    return move * TENTHS > ceil(round(TENTHS * t, PRECISION))


def place_limit(places, machine, processor, runtime):
    """How far a number moves by itself on this machine: the runtime's own line, else the one of all runtimes; without either the largest
    of the machines with this processor, and of any processor where none has a line. places: the lines of one measure and prompt length."""
    if not places:
        return None
    own = [r for name in (runtime, "*") for r in places if (r["machine"], r["processor"], r["runtime"]) == (machine, processor, name)]
    found = own[:1] or [r for r in places if r["processor"] == processor] or places
    return max(ONE_NIGHT, *(r["percent"] for r in found))


def move(a, b, m):
    """The change in percent with the one decimal that is shown."""
    return round((Fraction(b.value[m]) / Fraction(a.value[m]) - 1) * PERCENT, DECIMALS)


def says(a, b, m, limit):
    """Compare one set using night_limit. Return 1 for higher, -1 for lower, 0 for similar values and None for inconclusive runs."""
    size, x, y = move(a, b, m), a.runs[m], b.runs[m]
    if apart(a, b, m) and (passes(a, b, m, limit, ONE_NIGHT) if limit > MORE_NIGHTS else abs(size) > MORE_NIGHTS):
        return 1 if size > 0 else -1
    near = 1 + ONE_NIGHT / PERCENT
    return None if abs(size) > ONE_NIGHT or min(y) * near < max(x) and max(y) > min(x) * near else 0


def night_limit(places, machine, processor, runtime):
    """Return the threshold for each of two agreeing nights. Use the local limit when it exceeds RESTLESS."""
    own = any((r["machine"], r["processor"]) == (machine, processor) and r["runtime"] in (runtime, "*") for r in places)
    limit = place_limit(places, machine, processor, runtime) if own else MORE_NIGHTS
    return limit if limit > RESTLESS else MORE_NIGHTS


def spread_of(cell, peers, sessions):
    for source, samples in (("cell", cell), ("device", peers)):
        values = [v for pair, v in samples if sessions.isdisjoint(pair)]
        n = len(values)
        if n >= MIN_SPREAD_SAMPLES:
            rank = n - 1 if n < P90_FROM else ceil(P90 * n)
            return sorted(values)[rank-1], source, n
    return None, None, n


def verdict(pct, same, changed, note, spread, enough, confirmed):
    small = abs(pct) <= max(SPREAD_FLAG, spread or 0)
    ready = changed and spread is not None and enough
    call = "same" if same else "small" if small else "open"
    if call == "open" and ready and confirmed:
        call = "slower" if pct < 0 else "faster"
    if pct >= -SPREAD_FLAG:
        return None, call
    if small:
        return "within-spread", call
    if note:
        return ("other-build" if note["kind"] == "build" else "unconfirmed"), call
    if changed is False:
        return "same-build", call
    if ready:
        return ("regression" if confirmed else "unconfirmed"), call
    return "unjudged", call


class Series:
    """One watched cell and measure. Collect links before judging any of them."""
    def __init__(self, key, measure, ways, numbers, points, peers, limit, place, each=MORE_NIGHTS, counted_apart=()):
        self.counted_apart = set(counted_apart)
        self.key, self.m, self.ways, self.place, self.each = key, measure["id"], ways, place, each
        self.settled = {}      # Override a selected pair’s verdict and explanation when combining sets.
        self.measure, self.high, self.limit = measure, measure["better"] == "high", limit
        self.points = [p for p in points if self.m in p.value]
        self.numbers = [p for p in numbers if self.m in p.value]
        self.latest = points[0] if points else None
        self.links, self.inside, self.breaks = {}, [], []
        self.deciding = []
        self.samples, self.peers = [], peers
        # Keep earlier comparisons intact when only the original programs were measured.
        self.separate = any(n.variant["program"] in self.counted_apart and n.way.get("runner") == "next/run.py" for n in self.numbers)
        for i, b in enumerate(self.points):
            prior = (a for a in self.points[i+1:] if a.session != b.session
                     and (not self.separate or self.one_count(a, b)) and a.single == b.single and a.order <= b.order)
            for j, a in enumerate(prior):
                cuts = ways.cuts(a, b)
                if cuts:
                    if not j:
                        self.breaks.append(dict(key, number=b.id, what=cuts))
                    continue
                note = ways.note(a, b)
                if not note or b not in self.links:
                    self.links[b] = a
                if not note:
                    break
        for b, a in self.links.items():
            pct = self.pct(a, b)
            if (isfinite(pct) and build_changed(a, b) is False and
                    (ways.note(a, b) or {}).get("kind") not in ("system", "programs")):
                self.samples.append(({a.session, b.session}, abs(pct)))
        peers.extend(self.samples)
        sets = defaultdict(list)
        for n in self.numbers:
            sets[n.session, n.unit, n.single].append(n)
        for group in sets.values():
            self.inside.extend((a, b) for a in group for b in group if (not self.separate or self.one_count(a, b)) and a.order < b.order
                               and a.release != b.release and not ways.cuts(a, b))

    def one_count(self, a, b):
        """Even a tentative loss or a request to repeat it needs comparable runs."""
        return (engines.same_program(a.source, b.source, self.ways.fixed)
                and not fields.kept_apart(a.source, b.source, self.m))

    def pct(self, a, b):
        x, y = (a, b) if self.high else (b, a)
        return (y.value[self.m] - x.value[self.m]) / x.value[self.m] * PERCENT

    def witnesses(self, n):
        days = defaultdict(list, {n.day: [n.value[self.m]]})
        for p in self.points:
            if (p is not n and p.release == n.release and not self.ways.cuts(p, n)
                    and (self.ways.note(p, n) or {}).get("kind") in (None, "short prompt")):
                days[p.day].append(p.value[self.m])
        return len(days), [v for d in sorted(days)[-NIGHTS_READ:] for v in days[d]]

    def judge(self, a, b):
        m, pct = self.m, self.pct(a, b)
        if not isfinite(pct):
            return None
        note, changed = self.ways.note(a, b), build_changed(a, b)
        spread, source, count = spread_of(self.samples, self.peers, {a.session, b.session})
        enough = enough_runs(a, b, m, self.limit)
        confirmed, days, turns = False, None, in_turn(a, b, m)
        if changed:
            (na, old), (nb, new) = self.witnesses(a), self.witnesses(b)
            days = [na, nb]
            if not note and turns:
                confirmed = apart(a, b, m)
            elif not note and min(days) >= NIGHTS_EACH and not (m == "memory_mb" and "gpu programs" in b.way):
                sign = 1 if pct > 0 else -1
                confirmed = all(sign * ((y/x if self.high else x/y) - 1) * PERCENT > max(SPREAD_FLAG, spread or 0)
                                for x, y in product(old, new))
        drop, call = verdict(pct, a.release == b.release, changed, note, spread, enough, confirmed)
        # one reason, the first that holds
        lacks = ("no build" if changed is None else "few" if not enough else "no spread" if drop == "unjudged" else
                 "one day" if days and min(days) < NIGHTS_EACH else "memory" if m == "memory_mb" and "gpu programs" in b.way else "some runs")
        why = note["said"] if note else WHY[lacks if drop in ("unjudged", "unconfirmed") else drop if drop in WHY else call]
        if self.place is not None and changed and not note and turns:
            # one night that measured both in turns decides by the limit of the place, whether the usual spread is known or not
            beyond = self.place < DOUBLED and passes(a, b, m, self.place, ONE_NIGHT)
            call = ("small" if not passes(a, b, m, 0, ONE_NIGHT) else      # as shown at most 5 %; a larger move that decides nothing is open
                    "open" if not beyond or not apart(a, b, m) or m != "memory_mb" and a.reply == b.reply == "first" else "slower" if pct < 0 else "faster")
            why = WHY["turns " + ("open" if not apart(a, b, m) else "night" if says(a, b, m, self.each) else "little") if call == "open" else "turns " + call]
            call, why = self.settled.get((a, b), (call, why))
        return dict(self.key, old=a.id, new=b.id, one_set=a.session == b.session, in_turns=turns, pct=pct,
                    build_changed=changed, spread=spread, spread_from=source, spread_n=count, days=days,
                    enough=enough, note=note, confirmed=confirmed, drop=drop, call=call, why=why, **clock(m, a, b))

    def variants(self, shown):
        """The newest number of each variant that the cell does not show: a complete one before others, then the highest release."""
        kept = [shown]
        for n in sorted(self.numbers, key=lambda p: (bool(p.w.get("complete", {}).get(self.m)), p.order, p.time), reverse=True):
            # a setting that one side does not tell makes no other variant
            if all(self.ways.cuts(p, n, variant=True) for p in kept):
                kept.append(n)
        return kept[1:]

    def change(self, n, facts, words=None):
        """The line of `changes` for a number, or None. `self.stands` says where the number stands: the words of COMPARED."""
        m, self.stands = self.m, "alone"
        if any(p.single == n.single and p.order < n.order and self.one_count(p, n) for p in self.numbers):
            self.stands = "apart"
        lower = [p for p in self.numbers if p.single == n.single and p.order < n.order and self.one_count(p, n)
                 and not self.ways.cuts(p, n, variant=True)]
        top = max((p.order for p in lower), default=None)
        turns = [(a, b) for a, b in self.inside if a.release == (n.single, top) and b.release == n.release
                 and in_turn(a, b, m) and self.ways.clean(a, n, b) and self.ways.clean(b, n)]
        if turns:
            a, b = self.together(turns)
            self.stands = "open"
        else:
            if any(p.release == (n.single, top) and not self.ways.cuts(p, n) for p in self.numbers):
                self.stands = "open"
            prior = [p for p in self.points if p.release == (n.single, top) and self.ways.clean(p, n)]
            a, b = next((p for p in prior if p.day != n.day), None), n
            if not a or m == "memory_mb" or not apart(a, b, m):
                return
            for p in (a, b):
                if not p.w.get("complete", {}).get(m):
                    return
                if m in ("prefill_tps", "decode_tps", "ttft_ms") and (
                        p.w.get("doubt") or p.reply in ("first", "after start-up")):
                    return
            sign = 1 if b.value[m] > a.value[m] else -1
            if any(sign * (Fraction(b.value[m]) / Fraction(p.value[m]) - 1) * PERCENT <= SPREAD_FLAG for p in prior):
                self.stands = "little"
                return
        pair = self.judge(a, b)
        if pair and pair["call"] == "small":
            self.stands = "little"
        percent = abs(b.value[m] / a.value[m] - 1) * PERCENT
        if pair and pair["call"] in ("slower", "faster") and isfinite(percent):
            way = pair["call"]
            self.stands = "worse" if way == "slower" else "better"
            word = self.measure.get("worse" if way == "slower" else "improved", way)
            self.deciding.append((a, b))
            entry = {**self.key, "from": a.id, "to": b.id, "way": way, "word": word, "percent": percent, "from_value": a.value[m], "to_value": b.value[m],
                     "in_turns": bool(turns),      # False: decided by numbers of different days
                     # Identify the source of the values if the change uses different values from the table.
                     **(clock(m, a, b) or ({} if all(isclose(x, n.value[m], rel_tol=ROUNDED) for x, n in zip(self.worth(a, b), (a, b))) else dict(clock="launches"))),
                     "facts": dict(facts, releases=[a.label, b.label])}
            if words:
                entry.update(variant=words, shown=False)
                entry["facts"]["variant"] = words
            if self.separate and b.variant["program"] in self.counted_apart:
                entry["facts"]["program"] = b.variant["program"]
            return entry

    def together(self, turns):
        """Select the pair that represents alternating runs of two releases and store any combined verdict in settled.
        Without a place threshold, take the latest pair. Otherwise skip inconclusive sets and count matching verdicts back to the first disagreement.
        With a threshold, two days agreeing on a direction suffice. One day must clear the local limit and cannot settle a comparison of first-reply speeds."""
        m = self.m
        if self.place is None:
            return max(turns, key=lambda pair: max(p.time for p in pair))
        began = {t: min(t[0].starts[m] + t[1].starts[m]) for t in turns}
        newest = sorted(turns, key=began.get, reverse=True)
        said = {t: says(*t, m, self.each) for t in turns}
        telling = [t for t in newest if said[t] is not None]
        way = said[telling[0]] if telling else 0
        if not way:
            pair = newest[0]
            if self.judge(*pair)["call"] in ("slower", "faster"):
                self.settled[pair] = "open", WHY["turns apart"]
            return pair
        alike = list(takewhile(lambda t: said[t] == way, telling))
        pair, nights = alike[0], len({b.day for _, b in alike})      # Count distinct comparison days supplied by the record reader.
        call = "slower" if (way < 0) == self.high else "faster"
        if nights > 1:
            self.settled[pair] = call, WHY["turns nights"].format(nights, self.measure.get("worse" if call == "slower" else "improved", call))
        elif any(self.judge(*t)["call"] != call for t in alike) and self.judge(*pair)["call"] == call:
            self.settled[pair] = "open", WHY["turns night"]
        return pair

    def worth(self, *numbers):
        """Use the table values where available, or the launch medians for both releases if either uses the engine's own timing."""
        if any(self.m in n.own for n in numbers):
            return [n.value[self.m] for n in numbers]
        return [n.shown.get(self.m, n.value[self.m]) for n in numbers]

    def loss(self, b, facts):
        """Return a possible regression above 5% against the nearest eligible earlier release, or None.
        Match timing methods and stay within the program that made the newer measurement."""
        def out(n):
            return {self.m, "*"} & n.w.get("out", {}).keys()
        lower = [p for p in self.numbers if p.single == b.single and p.order < b.order and self.one_count(p, b)
                 and (self.m in p.own) == (self.m in b.own) and not out(p) and not out(b)]
        if self.stands == "open":      # the release that it was compared with, as in change()
            lower = [p for p in lower if not self.ways.cuts(p, b, variant=True)]
        top = max((p.order for p in lower), default=None)
        before = [p for p in lower if p.order == top]
        if not before:
            return
        # Prefer a comparable measurement, then one from the same session, then the most recent.
        before.sort(key=lambda p: p.time, reverse=True)
        a = min(before, key=lambda p: (bool(self.ways.cuts(p, b)), p.session != b.session))
        old, new = self.worth(a, b)
        percent = (Fraction(str(new)) / Fraction(str(old)) - 1) * PERCENT      # of the decimals as they are written: 5 percent is not more than 5
        if (-percent if self.high else percent) <= SPREAD_FLAG:
            return
        cuts = self.ways.cuts(a, b)
        changed = "file" if a.file != b.file else "settings" if self.ways.cuts(a, b, variant=True) else "unsure" if self.ways.unsure(a, b) else None
        if cuts and not changed:      # A change in measurement method alone cannot establish a regression.
            return
        return dict(self.key, **{"from": a.id}, to=b.id, way="slower", word=self.measure.get("worse", "slower"), percent=float(abs(percent)),
                    from_value=old, to_value=new, in_turns=in_turn(a, b, self.m), **clock(self.m, a, b),
                    changed=changed, what=self.ways.told(a, b), why=None if cuts else self.judge(a, b)["why"],
                    facts=dict(facts, releases=[a.label, b.label]))

    def retake(self, again):
        b = self.latest
        if not b or self.m not in b.value:
            return
        a, why = self.links.get(b), WHY["again"]
        file_changed = a is None
        lower = [p for p in self.points[1:] if p.single == b.single and p.order < b.order and p.time < b.time
                 and self.one_count(p, b) and (self.m in p.own) == (self.m in b.own)]
        if a and a.release == b.release:
            # Keep the original request to remeasure both releases until alternating runs resolve the comparison.
            begun = {(p.release, p.session) for p, q in self.inside if q.release == b.release and in_turn(p, q, self.m)
                     and self.ways.clean(p, b, q) and self.ways.clean(q, b)}
            asked = [p for p in lower if p.release in {r for r, _ in begun} and p.session not in {s for _, s in begun}]
            if asked:
                lower, a = asked, asked[0] if self.ways.clean(asked[0], b) else None
                file_changed = a is None
        cuts = self.ways.cuts(lower[0], b, variant=True) if lower and (a is None or a.release == b.release) else []
        if cuts and lower[0].variant == b.variant:      # the nearest number of a lower release: only its settings are others
            a, file_changed, why = lower[0], False, WHY["setting"].format("; ".join(cuts))
        elif file_changed:
            a, why = next((p for p in lower if p.file != b.file or self.ways.unsure(p, b)), None), WHY["file"]
        elif build_changed(a, b) is False or (self.ways.note(a, b) or {}).get("kind") not in (None, "programs"):
            return
        if a and isfinite(pct := self.pct(a, b)) and pct < -SPREAD_FLAG:
            turns = [(p, q) for p, q in self.inside if p.release == a.release and q.release == b.release and in_turn(p, q, self.m)
                     and self.ways.clean(p, b, q) and self.ways.clean(q, b)]
            if any(says(p, q, self.m, self.each) is not None for p, q in turns) and self.judge(*self.together(turns))["call"] != "open":
                return      # The alternating runs resolved the comparison, so no further measurement is needed.
            nights, last = len({q.day for _, q in turns}), max(((max(q.starts[self.m]), q.day) for _, q in turns), default=None)
            key = self.key["row"], self.key["runtime"], b.id, a.release, file_changed
            entry = again.setdefault(key, dict(row=key[0], runtime=key[1], new=b.id, olds={},
                                     releases=[a.label, b.label], file_changed=file_changed, why=why))
            entry["olds"][self.m] = a.id
            entry["nights"] = min(nights, entry.get("nights", nights))      # Use the fewest completed nights across all requested measures.
            entry["after"] = max(filter(None, (last, entry.get("after"))), default=None)      # Keep the latest start of the newer release across measures for next_noon().


def watched(lists, facts):
    return "watched" not in lists or any(
        all(r[k+"s"] == "*" or v in r[k+"s"] for k, v in facts.items() if k != "condition")
        for r in lists["watched"].values())


def clock(m, *numbers):
    return dict(clock="engine") if any(m in p.own for p in numbers) else {}


def compared(places, runtimes, entries, machines=()):
    """For each runtime, release and measure: of the places whose shown number is of the newest release **on their machine**, where each
    stands beside the older releases. The counts of a measure add up to its `of`; `older` = the places of these machines that still show
    an older release, so every place is in one entry; `again` = those of `apart`, and `open_worse` = those of `open`, that are more
    than 5 percent worse than the release before. A machine that has a newer release than the others takes nobody else's places out of the count: `machines` names those on which a
    release is the newest. Programs that count their releases by themselves (`counted_apart` of the runtime) have entries of their own,
    with `program`. All others of the runtime, like programs of older records, share entries without it."""
    result, known = [], list(machines)
    for rt in runtimes:
        apart = entries.get(rt, {}).get("counted_apart") or []
        for program in [*apart, None]:
            mine = [x for x in places if x[0] == rt and (x[2].variant["program"] == program if program else x[2].variant["program"] not in apart)]
            newest = {}
            for _, machine, n, *_ in mine:
                newest[machine] = max(n.order, newest.get(machine, n.order))
            for release in sorted(set(newest.values()), reverse=True):
                there = [x[1:] for x in mine if newest[x[1]] == release]
                own = [x for x in there if x[1].order == release]
                counts, every = Counter((m, stands) for *_, m, stands in own), Counter(m for *_, m, _ in there)
                measures = {m: dict(of=sum(counts[m, k] for k in COMPARED), **{k: counts[m, k] for k in COMPARED}) for m in sorted(every)}
                for m, c in measures.items():
                    c["older"] = every[m] - c["of"]
                    c.update({name: sum(bool(loss) and (k, stands) == (m, at) for *_, loss, k, stands in own) for at, name in UNSETTLED.items()})
                on = {machine for machine, *_ in there}
                result.append(dict(runtime=rt, **(dict(program=program) if program else {}), release=Counter(n.label for _, n, *_ in own).most_common(1)[0][0],
                                   machines=[x for x in known if x in on] + sorted(on.difference(known)), measures=measures))
    return result


def unordered(view, listed, runtimes, entries):
    """Count each shown number once, in its own release order."""
    shown = defaultdict(set)
    for row in view["rows"]:
        if row["condition"] in listed:
            for rt, cell in row["cells"].items():
                apart = entries.get(rt, {}).get("counted_apart", ())
                for i in cell.get("show", {}).get("newest", {}).values():
                    if i is not None:
                        program = view["numbers"][str(i)].get("program")
                        shown[rt, program if program in apart else None].add(i)
    result = []
    for rt in runtimes:
        for program in (*entries.get(rt, {}).get("counted_apart", ()), None):
            ids = shown[rt, program]
            count = sum(not view["numbers"][str(i)].get("order") for i in ids)
            if count:
                result.append(dict(runtime=rt, **(dict(program=program) if program else {}), numbers=count, of=len(ids)))
    return result


def signature(c):
    return c["facts"], c["runtime"], c["measure"], c["way"]


def watch(view, lists, before=None):
    notes = [f"The list {k} is missing." for k in ("watched", "ways", "swings", "runtimes") if k not in lists]
    if faults := getattr(lists, "faults", None):
        notes.append(f"{len(faults)} faults in the lists, the first: {str(faults[0]).rsplit('/', 1)[-1]}")
    measures = {x["id"]: {**lists.get("measures", {}).get(x["id"], {}), **x} for x in view["measures"]}
    listed = {x["id"] for x in view["conditions"] if x.get("listed", True)}
    kinds = {k: x.get("kind") for k, x in lists.get("machines", {}).items()}
    kinds.update({x["id"]: x["kind"] for x in view.get("machines", []) if x.get("kind")})
    labels = {k: x["label"] for k, x in lists.get("facts", {}).items() if x.get("label")}
    ways = {m: Ways(m, lists.get("ways", {}).values(), labels) for m in measures}
    swings, places = {}, defaultdict(list)
    for r in lists.get("swings", {}).values():
        if r.get("use") == "place":
            places[r["measure"], r["task"]].append(r)
        else:
            swings[r["machine"], r["processor"], r["measure"]] = r["percent"]
    short = {k for k, t in lists.get("tasks", {}).items() if t.get("family") == "short"}
    missing = sum(n.get("watch") is None for n in view["numbers"].values())
    numbers = {str(i): n for i, n in view["numbers"].items() if (w := n.get("watch"))
               and w.get("order") and not w.get("refused") and not w.get("lab")}
    groups, peers, count = [], defaultdict(list), 0
    for row in sorted(view["rows"], key=itemgetter(*FIELDS)):
        if row["condition"] not in listed:
            continue
        facts = {k: row[k] for k in FIELDS}
        machine, proc = row["machine"], row["processor"]
        for rt, cell in sorted(row["cells"].items()):
            if rt not in lists.get("runtimes", {}):
                continue
            ms = [m for m in sorted(measures) if measures[m].get("better") in ("high", "low") and watched(lists, dict(facts, runtime=rt, measure=m))]
            if not ms:
                continue
            nums = [Number(i, numbers[str(i)]) for i in sorted(cell.get("all", [])) if str(i) in numbers]
            nums.sort(key=lambda n: n.time, reverse=True)
            points = list(points_of(nums, ways))
            count += len(points)
            for m in ms:
                key = dict(row=row["id"], runtime=rt, measure=m)
                names = (machine, "kind:" + str(kinds.get(machine)), "*")
                limit = next((swings[k, proc, m] for k in names if (k, proc, m) in swings), None)
                there = places[m, "short" if row["task"] in short else "long"], machine, proc, rt
                place, each = (ONE_NIGHT, MORE_NIGHTS) if m == "memory_mb" else (place_limit(*there), night_limit(*there))      # Use the memory thresholds from verdict() in scripts/changed.py.
                group = Series(key, measures[m], ways[m], nums, points, peers[machine, proc, row["task"], m], limit, place, each,
                               lists["runtimes"][rt].get("counted_apart") or ())
                groups.append((group, cell.get("show", {}).get("newest", {}).get(m), facts))

    pairs, changes, breaks, again, places = [], [], [], {}, []
    for group, shown, facts in groups:
        raw = view["numbers"].get(str(shown), {})
        found = []
        if raw.get("watch") is not None:
            n = Number(shown, raw)
            for p in group.numbers:
                if p.id == shown:
                    found.append(group.change(p, facts))
                    places.append((group.key["runtime"], facts["machine"], p, group.loss(p, facts) if group.stands in UNSETTLED else None, group.m, group.stands))
            found += [group.change(p, facts, variant_words(view["numbers"][str(p.id)], raw)) for p in group.variants(n)]
        # A standard can be older than the neighbour that change() compares.
        if group.place is not None and len(group.inside) > 1:
            turns = defaultdict(list)
            for a, b in group.inside:
                if in_turn(a, b, group.m) and group.ways.clean(a, b):
                    turns[a.release, b.release].append((a, b))
            for sets in turns.values():
                while len(sets) > 1:
                    newest = sets[0][1]
                    alike = [t for t in sets if group.ways.clean(t[1], newest)]
                    if len(alike) > 1:
                        group.together(alike)
                    sets = [t for t in sets[1:] if t not in alike]
        steps = [(a, b) for b, a in group.links.items()] + group.inside
        steps += [pair for pair in dict.fromkeys(group.deciding) if pair not in steps]
        for a, b in sorted(steps, key=lambda t: (t[1].session, t[0].id, t[1].id)):
            if pair := group.judge(a, b):
                pairs.append(pair)
        breaks.extend(sorted(group.breaks, key=lambda x: (numbers[str(x["number"])]["session"], x["number"])))
        group.retake(again)
        changes += filter(None, found)
    def packages(entry, old, new, into):
        # Only a change of companion needs a longer description.
        a, b = (read_lists.package_set(lists, numbers[str(entry[k])]) for k in (old, new))
        if a and b and list(a.items())[1:] != list(b.items())[1:]:
            into["packages"] = [" with ".join(f"{p} {v}" for p,v in side.items()) for side in (a, b)]
    for pair in pairs:
        packages(pair, "old", "new", pair)
    for line in changes + [loss for *_, loss, _, _ in places if loss]:
        packages(line, "from", "to", line["facts"])
    changes.sort(key=lambda c: (c["way"] != "slower", -c["percent"]))      # equal ones stay in the order of the cells, the shown variant first
    previous = [signature(c) for c in before["changes"]] if before is not None else []
    new = [i for i, c in enumerate(changes) if signature(c) not in previous]
    ways_told = {rt: dict.fromkeys(("slower", "faster"), 0) for rt in sorted(read_lists.catalog(lists, "runtimes"))}
    for c in changes:
        ways_told[c["runtime"]][c["way"]] += 1
    runtimes = [x["id"] for x in view.get("runtimes", [])] or lists.get("runtimes", {})
    meta = dict(points=count, changes=ways_told, pairs=len(pairs), without_watch=missing, notes=notes,
                drops=dict.fromkeys(VERDICTS, 0) | dict(Counter(p["drop"] for p in pairs if p["drop"])),
                calls=dict.fromkeys(CALLS, 0) | dict(Counter(p["call"] for p in pairs)),
                compared=compared(places, runtimes, lists.get("runtimes", {}),
                                  [x["id"] for x in view.get("machines", [])]),
                unsettled=sorted((loss for *_, loss, _, _ in places if loss), key=lambda c: -c["percent"]),
                unordered=unordered(view, listed, runtimes, lists.get("runtimes", {})))
    return dict(contract=3, rule=RULE_VERSION, meta=meta, changes=changes, new=new,
                pairs=pairs, breaks=breaks, again=[dict(x, after=x["after"] and next_noon(*x["after"])) for x in again.values()])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lists", action="append", default=[], type=Path)
    parser.add_argument("--view", required=True, type=Path)
    parser.add_argument("--before", type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    before, warning = None, None
    if args.before:
        try:
            doc = json.loads(args.before.read_bytes())
            for c in doc["changes"]:
                signature(c)
            before = doc
        except (OSError, ValueError, KeyError, TypeError):
            warning = "Could not read --before, so every change is new."
    try:
        if __package__:
            from . import read_lists
        else:
            import read_lists
        result = watch(json.loads(args.view.read_bytes()), read_lists.read(*read_lists.layers(*args.lists)), before)
        if warning:
            result["meta"]["notes"].append(warning)
        args.out.write_text(json.dumps(result, sort_keys=True, allow_nan=False) + "\n", encoding="utf-8")
    except (ImportError, OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        print(f"Cannot write watch results for {args.view}: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())

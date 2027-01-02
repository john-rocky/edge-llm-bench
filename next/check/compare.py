"""Check which pairs can be compared and apply directional allowances and strict tests at estimate endpoints."""
from collections import namedtuple
from dataclasses import dataclass, field
from itertools import product
from math import isfinite
from next.fields import pause_differs
from .limits import exact, multiplier, ends, clock, label
from . import bounds, cautions
from .column import encode, word

COST = "what a longer context costs has not been measured"
HELP = "whether a longer context helps has not been measured"
UNKNOWN = "context not recorded"

# best is the printed result when it differs from the stated order.
Verdict = namedtuple("Verdict","may why order best")


@dataclass
class Notes:
    """Keep directional factors and the individual words for the page."""
    limits: tuple = ()
    words: list = field(default_factory=list)
    holds: list = field(default_factory=list)
    clock: str = "open"
    reasons: list = field(default_factory=list)


def scopes(b,n,m):
    machine, proc = n.row[:2]
    kind = b.kinds.get(machine)
    return product([machine] + (["kind:"+kind] if kind else []) + ["*"], (proc,"*"), (m,"*"))

def width(b,n,m):
    key = (*n.row[:2],m,n.row[3])
    if key not in b.width_cache:
        lines = b.lines("widths")
        b.width_cache[key] = next((lines[k] for prefix in scopes(b,n,m) for task in (n.row[3],"*")
                                   for k in [(*prefix,task)] if k in lines), {})
    return b.width_cache[key]


def allowance(b, a, m, fact, rt="*", ratio=None, cap=False):
    # A more specific match later in the file cannot displace the first fit.
    machine,processor = a.row[:2]
    key = (machine,processor,m,fact,rt,ratio,cap)
    if key in b.allowance_cache:
        return b.allowance_cache[key]
    kind = b.kinds.get(machine)
    machines = ("*",machine,"kind:"+kind) if kind else ("*",machine)
    for line in b.allowance_lines[fact]:
        if (line.get("fact") != fact or line.get("runtime","*") not in (rt,"*")
                or line.get("machine","*") not in machines
                or line.get("processor","*") not in ("*",processor)
                or line.get("measure","*") not in ("*",m)
                or (line.get("slower") == "ratio") != cap):
            continue
        if ratio is None or line.get("up_to") is None or exact(line["up_to"]) >= ratio:
            b.allowance_cache[key] = line
            return line
    b.allowance_cache[key] = {}
    return {}


def factors(b,a,z,m):
    """What a and what b must win by, or a reason instead, each with the ids of the allowances behind it."""
    if a.ctx == z.ctx:
        return ((1,()),(1,()))
    known = bool(a.ctx and z.ctx)
    ratio = exact(max(a.ctx,z.ctx))/exact(min(a.ctx,z.ctx)) if known else None
    bounds = [allowance(b,a,m,"context",rt,ratio) for rt in (a.rt,z.rt)]
    level = [v.get("id") for v in bounds if v.get("slower") == v.get("faster") == 0]
    if level:
        return ((1,level),(1,level))
    slow = [(multiplier(v["slower"]),v.get("id")) for v in bounds if v.get("slower") not in (None,"ratio")]
    if known and slow:
        cap = allowance(b,a,m,"context","*",ratio,cap=True)
        if cap:
            slow.append((ratio*exact(cap.get("ratio_times",1)),cap.get("id")))
    fast = [(multiplier(v["faster"]),v.get("id")) for v in bounds if v.get("faster") is not None]
    def tightest(options,unknown):
        if not options:
            return unknown,()
        bound = min(v for v,_ in options)
        return bound,[k for v,k in options if v == bound]
    short = tightest(slow,COST if known else UNKNOWN)
    long = tightest(fast,HELP) if known else (1,())
    return (short,long) if (a.ctx or 0) < (z.ctx or 0) else (long,short)


def basis(b, a, z, m, line, shared=(), sides=None):
    """The limit and the allowances a pair stands on, for the side whose shown value is better."""
    x,y = (exact(n.values[m]["v"]) for n in (a,z))
    result = dict(width=line.get("percent",0),
                  width_key="/".join(line.get(k,"*") for k in ("machine","processor","measure","task")))
    if x == y:
        return dict(result,factor=1,by=[])
    if sides is None:
        return result
    bound,ids = sides[0 if (x > y) == (b.measures[m].get("better") == "high") else 1]
    if isinstance(bound,str):
        return result
    for rule in shared:
        bound *= multiplier(rule.get("percent",0))
    named = {*ids, *(rule.get("id") for rule in shared)}
    return dict(result,factor=float(format(float(bound),".7g")),by=[k for k in b.lines("allowances") if k in named])


def needed(b, a, z, m):
    """How many times better a has to be than z: the width, what both owe, what the lengths ask of a."""
    limit = multiplier(width(b,a,m).get("percent",0))*factors(b,a,z,m)[0][0]
    for fact in ("unit","system","day"):
        if a.field(fact) != z.field(fact):
            limit *= multiplier(allowance(b,a,m,fact).get("percent",0))
    return limit


def in_scope(b, a, z):
    if a.row == z.row:
        return True
    if not (a.col.listed and z.col.listed):
        return False
    x,y = a.col.facts,z.col.facts
    return all(x.get(k)==y.get(k) or k in b.options.get("across",[]) for k in x.keys() | y.keys())


def least_words(b, m, line):
    subject = "the first tokens" if m == "ttft_ms" else "the two"
    return f"{subject} are {line['least']:g} {b.measures[m].get('unit','')} or less apart"


def little(b, m, line, left, right):
    """The sentence of a difference that the place counts as none in the measure's own unit, at any end of an estimate."""
    least = exact(line.get("least",0))
    if least and any(isfinite(x) and isfinite(y) and abs(x-y) <= least for x,y in product(left,right)):
        return least_words(b,m,line)


def outcomes_at(high, left, right, scale, factors):
    outcomes, gaps = set(), []
    for x,y in product(dict.fromkeys(left),dict.fromkeys(right)):
        if x == y:
            if all(isinstance(f,str) for f in factors):
                gaps.append(COST)
            else:
                outcomes.add("same")
            continue
        first = (x > y) == high
        factor = factors[0 if first else 1]
        if isinstance(factor,str):
            gaps.append(factor)
        else:
            wins = max(x,y) > min(x,y)*scale*factor
            outcomes.add(("a" if first else "b") if wins else "same")
    return outcomes, list(dict.fromkeys(gaps))


def answer(outcomes):
    return next(iter(outcomes)) if len(outcomes) == 1 else "open"


def pause_closes(b, a, z, m):
    """The line that leaves this pair without an order because only one of them followed a pause, or a start of the same program."""
    facts = dict.fromkeys(k for k, differs in (("reply pause", pause_differs(a.data, z.data, m)), ("first start", cautions.first_starts_differ(a, z, m))) if differs)
    for fact in facts:
        _, _, line = min(cautions.matches(b, a, z, m, {fact: None}), default=(0, 0, {}))
        if line.get("percent", cautions.WORD) is None:
            return line


def barriers(b, a, z, mode, m, strongest, informational, w):
    missing = [k for k in ("machines","runtimes","facts","columns","measures","widths") if k not in b.lists]
    why = []
    if a.row != z.row:
        x,y = a.col.facts,z.col.facts
        facts = b.lines("facts")
        for k in [*facts,*sorted((x.keys() | y.keys()) - facts.keys())]:
            if k not in b.options.get("across",[]) and encode(x.get(k)) != encode(y.get(k)):
                va = (a.x.get("conditions") or {}).get(k)
                vb = (z.x.get("conditions") or {}).get(k)
                why.append(f"{facts.get(k,{}).get('label',k)}: {word(va)} beside {word(vb)}")
    if "columns" not in missing and not (a.col.listed and z.col.listed):
        why.append("this column is not in the list")
    if "runtimes" not in missing:
        why.extend(n.rt+" is not in the list" for n in (a,z) if n.rt not in b.lines("runtimes"))
    if a.short or m in a.incomplete or (not strongest and (z.short or m in z.incomplete)):
        why.append("too few runs")
    if a.ok is False or z.ok is False:
        why.append("answers failed the check")
    for k in b.aside_order(set(a.asides) | set(z.asides)):
        line = b.aside(k)
        alone = line.get("compare") == "both" and (k in a.asides) != (k in z.asides)
        if (alone or line.get("compare") is False or line.get("wrong")) and m in line.get("measures",[m]):
            why.append(b.aside_text(k))
    if any(n.values[m].get("no_engine") for n in (a,z)):
        why.append("no measured prompt speed from the engine")
    if line := pause_closes(b, a, z, m):
        why.append(line["says"])
    outside = [n for n in (a,z) if n.values[m]["how"] == "outside"]
    if len(outside) == 1 and b.lines("runtimes").get(outside[0].rt,{}).get("outside_agrees") is not True:
        why.append("timed by another clock")
    view = b.views[mode]
    if not informational and not (strongest and view.get("against","row") == "row"):
        different_day = view.get("one_day") and a.day != z.day
        if different_day:
            why.append("another day")
        why.extend("another "+k for k in view.get("apart",[])
                   if not (k == "day" and different_day) and a.field(k) != z.field(k))
    if m == "total_ms" and a.reply != z.reply:
        why.append("replies of different length")
    if not w and "widths" not in missing:
        why.append("no width is known")
    if a.ctx and z.ctx and a.ctx != z.ctx and "allowances" not in b.lists:
        missing.append("allowances")
    return missing, why


def order_width(place, selected):
    # Only the order can use the set measurement. The cached place still governs marks.
    for line in selected:
        if line.fact == "set" and line.percent not in (None, cautions.WORD):
            if line.percent < place.get("percent",0):
                return dict(place, percent=line.percent)
    return place


def decisions(b, a, z, m, w, percent, missing, why, grounds):
    """The order clock can settle a printed estimate on any eligible pair."""
    if "allowances" in missing:
        if w and grounds is not None:
            grounds.update(basis(b,a,z,m,w))
        return set(), set(), ()
    shared = [allowance(b,a,m,fact) for fact in ("unit","system","day") if a.field(fact) != z.field(fact)]
    sides = factors(b,a,z,m)
    if w and grounds is not None:
        grounds.update(basis(b,a,z,m,w,shared,sides))
    common = exact(1)
    for rule in shared:
        common *= multiplier(rule.get("percent",0))
    limits = [f if isinstance(f,str) else f*common for f,_ in sides]
    scale = multiplier(percent)
    high = b.measures[m].get("better") == "high"
    printed,gaps = outcomes_at(high, ends(a,m), ends(z,m), scale, limits)
    ordered = printed
    if not (why or missing or gaps) and any("order" in n.values[m] for n in (a,z)):
        ordered,extra = outcomes_at(high, ends(a,m,True), ends(z,m,True), scale, limits)
        gaps.extend(extra)
    if UNKNOWN in gaps and "allowances" not in b.lists:
        missing.append("allowances")
        gaps.remove(UNKNOWN)
    why.extend(gaps)
    if w and not gaps and len(printed)>1 and (why or missing):
        why.append("an estimate that does not decide it")
    return printed, ordered, limits


def printed_winner(b, a, z, m, w, limits):
    high = b.measures[m].get("better") == "high"
    x, y = (exact(n.values[m]["v"]) for n in (a,z))
    if x == y:
        return "same"
    first = (x > y) == high
    factor = limits[0 if first else 1]
    if isinstance(factor,str) or max(x,y) <= min(x,y)*multiplier(w.get("percent",0))*factor:
        return "same"
    return "a" if first else "b"


def ask_again(b, a, z, w, lines, lead, notes, entries, shared):
    """Recheck an otherwise settled order, leaving the printed winner alone."""
    m, x, y = lead.m, lead.x, lead.y
    changes = bounds.moves(m,x,y,lead.high)
    if not changes and not entries:
        return []
    moved = cautions.Lead(b,lead.view,m,x,y,lead.factor,lines,changes,entries)
    percent = w.get("percent",0)
    lines,_ = cautions.expand(lines,a,z,moved,percent,shared)
    why, words = cautions.sentences(b,lines,moved,percent,False)
    u,v = moved.values()
    least = exact(w.get("least",0))
    close = least and abs(u-v) <= least
    overlap = cautions.overlap(b,a,z,moved)
    if not (why or close or overlap) and moved.beyond(percent):
        return []
    notes.words = words
    notes.holds.extend(bounds.moved_words(b,m,changes,y))
    notes.holds.extend(dict.fromkeys(label(b,e.owner) + ": " + e.text for e in entries))
    if close:
        notes.holds.append(least_words(b,m,w) + " after the allowances")
    if overlap:
        notes.holds.append(overlap)
    return why + notes.holds


def order_reasons(b, a, z, w, lead, selected, strongest, notes, shared):
    """Cautions stand first. Keep the remaining reasons for the page as well."""
    order = notes.clock
    m,x,y,f = lead.m,lead.x,lead.y,lead.factor
    percent = w.get("percent",0)
    why = []
    if not strongest:
        lines,entries = cautions.expand(selected,a,z,lead,percent,shared)
        why,notes.words = cautions.sentences(b,lines,lead,percent,order == "open")
    if order == "same":
        return []
    if not strongest and order != "open":
        wall = 1 if why else multiplier(cautions.wall_percent(lines))
        notes.holds.extend(bounds.reasons(b,m,x,y,multiplier(percent),f,order=True,wall=wall))
    close = little(b,m,w,ends(a,m,True),ends(z,m,True))
    if close:
        notes.holds.append(close)
    if not strongest and order != "open":
        overlap = cautions.overlap(b,a,z,lead)
        if overlap:
            notes.holds.append(overlap)
        if not why and not notes.holds:
            return ask_again(b,a,z,w,selected,lead,notes,entries,shared)
    return why + notes.holds


def compare(b,a,z,mode,m,strongest=False,informational=False,*,grounds=None,details=None,shared=()):
    w = width(b,a,m)
    missing,why = barriers(b,a,z,mode,m,strongest,informational,w)
    high = b.measures[m].get("better") == "high"
    first = clock(a,m) == clock(z,m) or (clock(a,m) > clock(z,m)) == high
    x,y = (a,z) if first else (z,a)
    selected = cautions.selected(b,a,z,m,x,y)
    order_line = order_width(w,selected)
    printed,ordered,limits = decisions(b,a,z,m,w,order_line.get("percent",0),missing,why,grounds)
    if missing or why:
        why[:0] = ["The list "+k+" is missing" for k in missing]
        if details is not None:
            details.reasons.extend(why)
        return Verdict(False, "; ".join(why), "open", None)

    notes = details if details is not None else Notes()
    notes.limits = limits
    notes.clock = answer(ordered)
    may = len(printed) == 1 or len(ordered) == 1
    winner = printed_winner(b,a,z,m,w,limits)
    if notes.clock == "open":
        why.append("an estimate that does not decide it")
    lead = cautions.Lead(b,b.views[mode],m,x,y,limits[0 if first else 1],selected)
    why.extend(order_reasons(b,a,z,order_line,lead,selected,strongest,notes,shared))
    order = "open" if why else notes.clock
    best = winner if winner != order else None
    if details is not None:
        details.reasons.extend(why)
    return Verdict(may, "; ".join(why), order, best)

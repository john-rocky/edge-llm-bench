"""Derive the page's additional fields from the replay, never from published marks."""
import re
from itertools import combinations
from collections import defaultdict
from fractions import Fraction
from next.fields import kept_apart, pause_differs
from .limits import ahead, exact, label, multiplier, value_text
from .compare import compare, width, needed, COST, HELP
from .evidence import helper, LABELLED
from .forms import burden, faster_set, release_names, untimed
from .words import UNCOMPARED, apart_from_numbers, collect, render, aside_texts
from .rank import REPLY, holding, same_program, weak_reply

FIELDS = {"day":"day", "unit":"unit", "system":"system build"}


def orders(b, m):
    """A measure whose line says `between` false puts no runtime before another."""
    return b.measures[m].get("between") is not False


def share(b, n):
    """The counted right answers of a file, told by a line that begins like "9 of 11 right"."""
    words = str(b.lines("answers").get(n.mark,{}).get("text") or "")
    found = re.match(r"(\d+) of (\d+) right\b",words,re.ASCII)
    if found and int(found[2]):
        return Fraction(int(found[1]),int(found[2])), f"{int(found[1])} of {int(found[2])}"


def marked(replay, row, mode, m, n):
    """Best of all in its row, or best where the first runtime of the list meets one other."""
    first = next(iter(replay.book.lines("runtimes")),None)
    rivals = replay.book.rows[row] if n.rt == first else [first]
    return (mode,m,n) in replay.winners or any((mode,m,n,rt) in replay.duels for rt in rivals)


def answers_text(replay, mode, m, n):
    """A mark says which rival has more than 5 points more right answers, the best of them."""
    b, own = replay.book, share(replay.book,n)
    better = [(hidden,-theirs[0],b.ranks["runtime"][z.rt],z.id,z.rt,theirs[1])
              for hidden,z in replay.met[mode,m,n]
              for theirs in [share(b,z)] if own and theirs and theirs[0]-own[0] > Fraction(1,20)]
    if better:
        hidden, *_, rt, told = min(better)
        name = b.catalog["runtimes"][rt]["label"]
        if hidden:
            name += ", in a number that is not shown"
        return f"answers right: {own[1]}; {name}: {told}"


FORM = ("machine","processor","runtime","model","task","release","build","file","measure")


def form(b, z, m):
    """The most exact line of the list for the number of the slower runtime; of two that are alike the first."""
    values = (*z.row[:2],z.rt,*z.row[2:4],z.x.get("release"),(z.x.get("settings") or {}).get("build"),z.mark,m)
    steps = [[v, "kind:"+str(b.kinds.get(v)) if k == "machine" else v, "*"] for k,v in zip(FORM,values)]
    fitting = []
    for line in b.lines("forms").values():
        told = [line.get(k,"*") for k in FORM]
        if "other" not in line and all(t in step for t,step in zip(told,steps)):
            fitting.append(([step.index(t) for t,step in zip(told,steps)],line))
    return min(fitting,key=lambda t:t[0],default=(None,{}))[1]


def forms_text(replay, mode, m, n):
    """What another public form of each runtime behind the mark could still turn."""
    b,said = replay.book,{}
    for z in replay.beat[mode,m,n]:
        line = form(b,z,m)
        if not line:
            continue
        if line.get("times") is not None:
            low,high = sorted((exact(n.values[m]["v"]),exact(z.values[m]["v"])))
            if high > low*needed(b,n,z,m)*exact(line["times"]):
                continue
        said.setdefault((b.ranks["runtime"][z.rt],f"{label(b,z)}: another public form {line['says']}"))
    return [text for _,text in sorted(said)]


def apart_text(replay, row, mode, m):
    """Marked numbers of one row can lie further apart than the eye takes for the same."""
    b = replay.book
    marks = [n for rt in b.rows[row] for n in [replay.places[row,mode,rt].picks.get(m)] if n and (mode,m,n) in replay.winners]
    if len(marks) < 2:
        return None
    values = [exact(n.values[m]["v"]) for n in marks]
    wide = width(b,marks[0],m).get("percent",0)
    if min(values)*multiplier(5) < max(values) <= min(values)*multiplier(wide):
        return (f"numbers up to {wide:g} % apart count as about the same here: "
                "the same file moves this much from launch to launch on this kind of device")


def unseen_text(replay, key, m, z):
    """A mark can fall to a runtime that shows no number at all in this view."""
    b = replay.book
    row,mode,_ = key
    release = b.short_name(z.rt,z.x) or z.x.get("release")
    name = b.catalog["runtimes"][z.rt]["label"] + (f" {release}" if release and release != "not told" else "")
    told = ", ".join([name,f"{value_text(b,z,m)} on {z.display_date}",*burden(z,m)])
    return f"a faster one is not shown: {told} ({replay.places[row,mode,z.rt].why})"


def difference(n, other, fields):
    return next((FIELDS.get(k,k) for k in fields if n.field(k) != other.field(k)),None)


def elsewhere(b, n, view):
    fields = view.get("apart",[])
    require_unit = "unit" in fields and b.lines("machines").get(n.row[0],{}).get("several")
    newer = [x for x in b.rows[n.row][n.rt] if not x.apart and x.day == n.day and x.tie[:3] < n.tie[:3]
             and (not require_unit or x.x.get("unit") is not None) and difference(x,n,fields)]
    newer = [x for x in newer if any(orders(b,m) for m in x.values)]
    if newer:
        x = min(newer,key=lambda x:x.tie)
        m = min((m for m in x.values if orders(b,m)),key=b.ranks["measure"].get)
        return (f"newer that day on another {difference(x,n,fields)}: {value_text(b,x,m)}", m)


def uncompared_text(b, z, n, m):
    """The value as the table shows it, or the end of an estimate when only this end is better."""
    high = b.measures[m].get("better") == "high"
    v, own = z.values[m]["v"], n.values[m]["v"]
    if (v > own) if high else (v < own):
        return value_text(b,z,m)
    end = z.values[m].get("high" if high else "low")
    if end is None:
        return ("no upper bound" if high else "no lower bound") + " at best"
    return value_text(b,z,m,end) + " at best"


def younger(x, n):
    """Releases with a number by their order, a build without one by its day."""
    if x.tier[0] and n.tier[0]:
        if x.release > n.release:  # Failed and incomplete ones have a sentence of their own.
            return x.tier[1] and x.ok is not False
        return x.release == n.release and x.tie[:3] < n.tie[:3]
    return (x.x.get("release_day") or x.day) > (n.x.get("release_day") or n.day)


def passed_over(pool, n, view, shown):
    """Check whether a warning lowered the rank of a newer or faster candidate. Different warnings alone do not prove this."""
    b = pool.book
    fastest = view.get("pick") == "fastest"
    if fastest and not b.orders:        # that another number is faster is a comparison
        return
    reply = fastest and b.options.get("fastest_by") == "reply" and REPLY in n.values
    skipped, told = [], {apart_from_numbers(b,w) for w in n.words}
    for x in pool.ns:
        if fastest and (not same_program(n.data, x.data) or pause_differs(n.data, x.data)):
            continue
        extra = [w for w in x.words if apart_from_numbers(b,w) not in told]
        if not extra or x in shown:        # what the view shows for another measure is not hidden
            continue
        if reply:
            if REPLY not in x.values or x.values[REPLY]["v"] <= n.values[REPLY]["v"]:
                continue
            rank = -x.values[REPLY]["v"], x.tie
        elif fastest:
            if pool.speed(x)[0] or pool.speed(x) >= pool.speed(n):
                continue
            rank = pool.time_key(x)
        else:
            if x.series != n.series or not younger(x,n):
                continue
            rank = x.tie
        lower = any(had and not has for had,has in zip(n.tier,x.tier))
        if not (x.ok is False or lower or (reply and weak_reply(x) and not weak_reply(n)) or
                ((fastest or x.release >= n.release) and
                 (x.ok is None and n.ok is True or
                  holding(b,n,view["id"]) < holding(b,x,view["id"])))):
            continue
        skipped.append((rank,extra))
    if skipped:
        adjective = "faster" if fastest else "newer"
        return f"a {adjective} one is not shown: " + ", ".join(min(skipped)[1])


def stronger_text(replay, key, m, n, outside=False):
    b = replay.book
    mode = key[1]
    if not orders(b,m):
        return None
    if outside:
        candidates = [replay.outside.get(key,{}).get(m)]
    else:
        candidates = replay.strong[key].get(m,())
    high = b.measures[m].get("better") == "high"
    # A challenger can take someone else's mark while slower than its own
    # runtime's pick. Only the losing runtime should name it in that case.
    ref = n or next(iter(replay.places[key].picks.values()),None)
    for i,z in enumerate(candidates):
        if not z or (ref and m in ref.values and not ahead(high,z.values[m]["v"],ref.values[m]["v"],1)):
            break
        if not outside and (mode,m,z) in replay.taken:
            return faster_words(replay,key,m,n,z)
        if i == 0 and n and compare(b,n,z,mode,m,strongest=True,informational=outside).order == "b":
            return faster_words(replay,key,m,n,z,outside)


def faster_words(replay, key, m, n, z, outside=False):
    """Name the specific challenger, even if its own cell shows a better value."""
    b = replay.book
    ref = n or next(iter(replay.places[key].picks.values()),None)
    if not ref or not same_program(ref.data, z.data) or kept_apart(ref.data, z.data, m):
        return None
    if z.series != ref.series:
        what = "another program"
    elif z.x.get("release") != ref.x.get("release"):
        mine,other = ref.x.get("order"),z.x.get("order")
        what = "another build"
        if None not in (mine,other) and mine != other:
            what = "newer version" if other > mine else "older version"
        if z.mark != ref.mark:
            what += " with another file"
    elif z.variant[2] != ref.variant[2]:
        what = "another file"
    else:
        what = "another setting"
    where = ""
    if outside:
        field = difference(ref,z,("day","unit","system"))
        if field:
            where = " on another " + field
    return f"{what} faster{where}: {value_text(b,z,m)}" + "".join(f" ({', '.join(told)})" for told in [burden(z,m)] if told)


def collect_details(b, n, view, ref, mixed, asides, ms, details):
    # Give a shared label one place, even when two programs use different words for it.
    words = aside_texts(b, n, asides, ms, details)
    labels = {text:text for text in words if text}
    draft = n.x.get("draft")
    collect(details, [
        view.get("one_day") and elsewhere(b,n,view),
        *(labels.pop(b.aside_text(w),None) if "measures" not in b.aside(w) else None for w in asides),
        draft and helper(draft),
        n.day != ref.day and "another day", n.field("unit") != ref.field("unit") and "another unit",
        n.field("system") != ref.field("system") and "another system build",
        "context not recorded" if n.ctx is None else mixed and f"context {n.ctx:,}"], ms)


def sections(replay, key, ref, mixed):
    b = replay.book
    row,mode,rt = key
    view = b.views[mode]
    pool,picks,_ = replay.places[key]
    warnings, releases, details, lengths, widths = (defaultdict(list) for _ in range(5))
    asides = b.aside_order({w for n in picks.values() for w in n.asides})

    for n in dict.fromkeys(picks.values()):
        ms = [m for m in picks if picks[m] is n]
        ns = [x for x in b.rows[row][rt] if not x.apart and x.series == n.series]
        highest = max((x.release for x in ns if x.tier[0]),default=None)
        complete = any(x.release == highest and x.tier[1] for x in ns)
        newer = highest is not None and highest > n.release
        failed = newer and all(x.ok is False for x in ns if x.release > n.release)
        collect(warnings, [
            not n.tier[0] and "not a release", n.short, not n.tier[2] and "file not public",
            n.mixed, n.labels is not None and LABELLED, n.ok is None and "answers not checked",
            n.ok is False and "answers failed the check", n.uncompared and UNCOMPARED], ms)
        collect(releases, [
            newer and "older release", not view.get("one_day") and passed_over(pool,n,view,picks.values()),
            pool.newer_set(n),
            failed and "a newer release is not shown: its file failed the check of its answers",
            newer and not complete and "a newer release has no complete set yet"], ms)
        for i, word in enumerate(n.companions, 1):
            releases[i / (len(n.companions) + 1),word].extend(ms)
        collect_details(b,n,view,ref,mixed,asides,ms,details)
        if not b.orders:
            continue
        gaps = replay.gaps.get((mode,n), ())
        collect(lengths, [w if w in gaps else None for w in (COST,HELP,"The list allowances is missing")], ms)
        for m in ms:
            if width(b,n,m).get("machine") == "*":
                collect(widths,["width of this machine not measured"],[m])
    return [render(b, picks, part) for part in (warnings, releases, details, lengths, widths)]


def annotations(replay, key, ref, mixed, notes, names):
    b = replay.book
    row, mode, rt = key
    picks = replay.places[key].picks
    warnings, releases, details, lengths, widths = sections(replay, key, ref, mixed)
    clocks, short, faster, unseen, withheld, bounded, answered, turned, near = ([] for _ in range(9))
    for m in b.measures:
        n = picks.get(m)
        if n and m in n.clocks:
            clocks.extend(dict(measure=m,text=text) for text in n.clocks[m])
        if n and m in n.incomplete and n.incomplete[m] != n.short:
            short.append(dict(measure=m,text=n.incomplete[m]))
        if not b.orders:
            if m == REPLY and n and (word := faster_set(replay, key, n, names)):
                turned.append(word)
            turned.extend(word.copy() for word in notes.get((n,m), ()))
            continue
        for outside in (False,True):
            text = stronger_text(replay,key,m,n,outside)
            if text:
                faster.append(dict(text=text,measure=m))
        others = sorted(replay.unseen.get((mode,m,n),()),key=lambda z:b.ranks["runtime"][z.rt])
        unseen.extend(dict(measure=m,text=unseen_text(replay,key,m,z)) for z in others)
        z = replay.uncompared.get((mode,m,n))
        if z:
            label = b.catalog["runtimes"][z.rt]["label"]
            withheld.append(dict(measure=m,text=f"not compared with a better one: {label} {uncompared_text(b,z,n,m)}"))
        bounded.extend(dict(measure=m,text=text) for text in replay.bound_words.get((mode,m,n),()))
        text = n and marked(replay,row,mode,m,n) and answers_text(replay,mode,m,n)
        if text:
            answered.append(dict(measure=m,text=text))
        if (mode,m,n) in replay.winners:
            turned.extend(dict(measure=m,text=text) for text in forms_text(replay,mode,m,n))
            near.extend(dict(measure=m,text=text) for text in [apart_text(replay,row,mode,m)] if text)
    return (warnings + clocks + short + releases + faster + unseen + withheld + bounded + answered + turned + near
            + details + lengths + widths)


def distances(replay, compares):
    """How far the first runtime of each choice stands from the number that its mark is judged against, in percent as the watch counts it: {row: {choice: {view: {measure: ...}}}}."""
    b, met, result = replay.book, defaultdict(list), {}
    for p in replay.pairs:
        if p.a.row == p.b.row or p.compared:
            for own,other in ((p.a,p.b),(p.b,p.a)):
                met[p.view,p.measure,own].append((bool(p.strongest),b.ranks["runtime"][other.rt],other,p.compared))
    for (row,mode,rt),(_,picks,_) in replay.places.items():
        for choice in compares:
            first,*others = choice.get("runtimes") or b.catalog["runtimes"]
            for m,own in picks.items() if rt == first else ():
                if not orders(b,m):
                    continue
                sign = 1 if b.measures[m].get("better") == "high" else -1
                laid = sorted((e for e in met[mode,m,own] if e[2].rt in others),key=lambda e:e[:2])
                worth = lambda n: n.values[m]["v"]
                if not any(compared and not hidden for hidden,_,_,compared in laid):
                    continue
                rival = max((other for _,_,other,compared in laid if compared),key=lambda n:sign*worth(n))
                # A better one that may not be laid against it leaves the distance open.
                if any(not compared and not hidden and sign*worth(other) > sign*worth(rival) for hidden,_,other,compared in laid):
                    continue
                mine,theirs = worth(own),worth(rival)
                if mine and theirs:
                    percent = (mine-theirs)/theirs*100 if sign > 0 else (theirs-mine)/mine*100
                    place = result.setdefault(row,{}).setdefault(choice["id"],{}).setdefault(mode,{})
                    place[m] = dict(pct=float(format(percent,".7g")),to=rival.id)
    return result


def repeatable(b, text):
    for line in b.lines("words").values():
        pattern = line["text"]
        prefix = "{runtime}: "
        if not pattern.startswith(prefix):
            continue
        pattern = pattern[len(prefix):]
        if pattern == "*":
            continue
        # A line may leave several places open: a value and the length that it was measured at.
        if re.fullmatch(".*".join(re.escape(part) for part in pattern.split("*")), text, re.DOTALL):
            return True
    return False


def texts(words, m):
    return [w if isinstance(w,str) else w["text"] for w in words
            if isinstance(w,str) or w["measure"] == m]


def next_number(replay, mode, m, n):
    b = replay.book
    sign = -1 if b.measures[m].get("better") == "high" else 1
    candidates = []
    for rt in b.rows[n.row]:
        z = replay.places[n.row,mode,rt].picks.get(m)
        if z is None or n is z:
            continue
        i = replay.ordinary.get((mode,m,frozenset((n,z))))
        if i is not None and replay.pairs[i].compared:
            pair = replay.pairs[i]
            candidates.append((sign*z.values[m]["v"], b.ranks["runtime"][rt], z, pair))
    if candidates:
        _,_,z,pair = min(candidates)
        return z, replay.details[mode,m,pair.a,pair.b]


def without_own_name(text, name):
    # A label can be omitted. A runtime used as the subject must stay.
    return text.removeprefix(name + ": ")


def mark_words(replay, key, base):
    """Read from the original words only, so two marked cells cannot echo one another."""
    b = replay.book
    row,mode,rt = key
    result = []
    for m,n in replay.places[key].picks.items():
        words = []
        own = texts(base[key],m)
        rival = (mode,m,n) in replay.winners and next_number(replay,mode,m,n)
        if rival:
            z,info = rival
            prefix = label(b,z) + ": "
            for word in texts(base[row,mode,z.rt],m):
                if word not in own and repeatable(b,word):
                    words.append(prefix + word)
            for owner,text in info.words:
                words.append((prefix if owner in ("other",z) else "") + text)
            words.extend(without_own_name(text,label(b,n)) for text in info.holds)
        hidden = replay.hidden.get((mode,m,n),())
        for z in sorted(hidden,key=lambda z:b.ranks["runtime"][z.rt]):
            other = row,mode,z.rt
            text = faster_words(replay,other,m,replay.places[other].picks.get(m),z)
            if text:
                words.append(label(b,z) + ": " + text)
        result.extend(dict(text=w,measure=m) for w in dict.fromkeys(words) if w not in own)
    return result


def grouped_reasons(replay, matches):
    grouped = defaultdict(list)
    for m,measure in replay.book.measures.items():
        p = matches.get(m)
        if p and p.order == "open":
            field = "undecided" if p.compared else "open"
            reasons = replay.details[p.view,m,p.a,p.b].reasons
            for why in dict.fromkeys(reasons):
                grouped[field,why].append(measure["label"])
    return grouped


def row_reasons(replay):
    pairs = defaultdict(dict)
    fields = {k:defaultdict(dict) for k in ("open","undecided")}
    ranks = replay.book.ranks["runtime"]
    runtimes = replay.book.catalog["runtimes"]
    for p in replay.pairs:
        if not p.strongest and p.a.row == p.b.row:
            pairs[p.a.row,p.view,p.a.rt,p.b.rt][p.measure] = p
    for row,mode,a,z in sorted(pairs,key=lambda k:(ranks[k[2]],ranks[k[3]])):
        matches = pairs[row,mode,a,z]
        names = f"{runtimes[a]['label']} and {runtimes[z]['label']}"
        for (field,why),labels in grouped_reasons(replay,matches).items():
            which = "" if len(labels)==len(matches) else ", "+", ".join(labels)
            fields[field][row].setdefault(mode,[]).append(f"{names}{which}: {why}")
    return fields["open"], fields["undecided"]


class Page:
    def __init__(self, replay):
        b, notes = replay.book, untimed(replay)
        names = release_names(b) if not b.orders and "fastest" in b.views else {}
        self.compares = [dict(id="all",label="All runtimes")]
        self.best_in = defaultdict(dict)
        self.beside = {}
        runtimes = b.catalog["runtimes"]
        active = {n.rt for n in b.numbers if not n.apart}
        first = next(iter(b.lines("runtimes")),None)
        def label(rt):
            return runtimes[rt]["label"]
        with_numbers = [rt for rt in runtimes if rt in active]
        # A table that states orders has the first runtime of the list with each other one. One without them only lines numbers up, for any two.
        chosen = ([(first,rt) for rt in with_numbers if first not in (None,rt)] if b.orders
                  else combinations(with_numbers,2))
        for a,z in chosen:
            self.compares.append(dict(id=a+"~"+z, label=label(a)+" and "+label(z), runtimes=[a,z]))
        if b.orders:
            self.open, self.undecided = row_reasons(replay)
            self.gap = distances(replay,self.compares)
        for row,cells in b.rows.items():
            for mode in b.views:
                shown = {n for rt in cells for n in replay.places[row,mode,rt].picks.values()}
                ref = min(shown,key=lambda n:n.tie,default=None)
                mixed = len({n.ctx for n in shown}) > 1
                for rt in cells:
                    key = row,mode,rt
                    self.beside[key] = annotations(replay,key,ref,mixed,notes,names)
                if b.orders:
                    self.add_marks(replay, row, mode, cells)

    def add_marks(self, replay, row, mode, cells):
        for rt in cells:
            picks = replay.places[row,mode,rt].picks
            for entry in self.compares[1:]:
                a,z = entry["runtimes"]
                if rt in (a,z):
                    other = z if rt == a else a
                    marks = [m for m,n in picks.items() if (mode,m,n,other) in replay.duels]
                    if marks:
                        self.best_in[row,rt].setdefault(entry["id"],{})[mode] = marks
        extra = {(row,mode,rt):mark_words(replay,(row,mode,rt),self.beside) for rt in cells}
        for key,words in extra.items():
            self.beside[key].extend(words)

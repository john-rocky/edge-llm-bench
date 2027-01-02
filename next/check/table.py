"""Audit a publication using launch evidence and list definitions alone."""
import argparse, json, re, sys
from collections import defaultdict
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
if not __package__:
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
    __package__ = "check"
from . import changes, diagnostics, plain, today as current
from .column import read, lines, encode, unique, invalid
from .compare import width
from .evidence import Evidence, AXES, instant, local_time, ordered, PRIVATE, PROMPT_MEASURES
from .plain import place
from .readings import check_passes, form_one, prepare
from .rules import Replay
from .page import Page, answers_text, orders
from .limits import label
from .placement import placed
from .diagnostics import Findings, RULES, report
from .records import index, claimed_launches, described, launch_count, manifest, receipts

ABSENT = object()
BITS_LABEL = re.compile(r"(?:UD-|QAT )?(?:INT|Q|w)?([48])(?:[-_ ]?bit|_|\b)", re.I)

def show(v):
    return "missing" if v is ABSENT else repr(v)


def check_bits(launches, files, errors):
    """Check each reader's claim before relying on the number's pooled conditions."""
    # One launch with either field shows that this reader says where a width came from.
    says = any("bits_label" in x or "bits_told" in x for x in launches)
    for x in launches:
        if x.get("broken"):
            continue
        line = files.lookup((x.get("file") or {}).get("mark")) or {}
        bits = (line.get("facts") or {}).get("bits", ABSENT)
        told = ABSENT
        if bits is ABSENT:
            if not says:
                continue  # Older tables give no way to verify the width.
            match = BITS_LABEL.match(x.get("bits_label") or "")
            if match:
                bits, told = match[1], True
        got = (x.get("conditions") or {}).get("bits", ABSENT)
        errors.locate(launch=x["id"])
        if got != bits:
            errors.add("bits", f"Launch {x['id']} shows conditions.bits {show(got)}, expected {show(bits)}")
        claim = x.get("bits_told", ABSENT)
        if claim is not told:
            errors.add("bits", f"Launch {x['id']} shows bits_told {show(claim)}, expected {show(told)}")
    errors.locate()


def check_began(launches, errors, impossible):
    """A failed launch can be the first start of its machine's set. One with an impossible start cannot."""
    for x in launches:
        # The reader may normalize a start without an offset, but only as UTC.
        told = local_time(x.get("recorded_start") or "")
        if told and not told.tzinfo and x.get("start") and (
                instant(x) != instant(dict(start=x["recorded_start"])) or local_time(x["start"]).utcoffset()):
            errors.locate(launch=x["id"])
            errors.add("began", f"Launch {x['id']} starts at {x['start']}, expected {x['recorded_start']} in UTC")
    errors.locate()
    if not any("began" in x for x in launches):
        return
    groups = defaultdict(list)
    for x in launches:
        groups[x.get("machine"), x.get("set")].append(x)
    for (machine, name), group in groups.items():
        starts = [x for x in group if x.get("start") and local_time(x["start"]) and not impossible(x)]
        first = min(map(instant, starts), default=None)
        # Two records can write one instant with different dates. A measuring day ends at noon on the clock of the record.
        clocks = [local_time(x["start"]) for x in starts if instant(x) == first]
        dates = {(t.date().isoformat(), (t - timedelta(hours=12)).date().isoformat()) for t in clocks}
        bad = [x for x in group if "began" in x and (x["began"], x.get("day")) not in dates]
        if bad:
            errors.locate(launches=[x["id"] for x in bad])
            expected = " or ".join(f"{date} and day {day}" for date, day in sorted(dates)) or "no date because the set has no start"
            errors.add("began", f"Machine {machine}, set {name} shows began {bad[0]['began']!r} and day {bad[0].get('day')!r}, expected {expected}")
    errors.locate()


def measures_changed(got, want):
    if isinstance(got,list) and all(isinstance(m,str) for m in got):
        changed = set(got) ^ set(want)
        if changed:
            return "/".join(sorted(changed))
    return "/".join(want) or "*"

def file_fields(n, published):
    expected = dict(n.data["file"])
    # The public page drops provenance and uses absence for public=true.
    if published:
        for field in ("path","bytes","repository","revision"):
            expected.pop(field,None)
        if expected.get("public") is True:
            del expected["public"]
    return expected


def refusals(book, measure, rivals):
    """Only a shown rival can block the distance. A hidden one can set the bar."""
    sign = 1 if book.measures[measure].get("better") == "high" else -1
    def score(other):
        return sign * other.values[measure]["v"]
    best = None
    if any(p.compared and not p.strongest for p,other in rivals):
        best = max(score(other) for p,other in rivals if p.compared)
    reasons = {}
    for pair,other in rivals:
        if pair.compared or pair.strongest or (best is not None and score(other) <= best):
            continue
        reasons[f"{label(book,pair.a)} and {label(book,pair.b)}: {pair.why}"] = None
    return list(reasons)


def refused(replay, compares):
    """Group each shown first runtime's rivals once for all comparison scopes."""
    book = replay.book
    lines = [(c["id"], c.get("runtimes") or list(book.catalog["runtimes"])) for c in compares]
    first = {line[0] for _,line in lines if line}
    opponents = defaultdict(list)
    for p in replay.pairs:
        if p.a.row != p.b.row and not p.compared:
            continue
        for n,other in ((p.a,p.b),(p.b,p.a)):
            if n.rt in first and (not p.strongest or n is p.a):
                opponents[p.view,p.measure,n].append((p,other))
    result = {}
    for (mode,m,n),pairs in opponents.items():
        if not orders(book,m) or not any(not p.compared and not p.strongest for p,_ in pairs):
            continue
        for scope,line in lines:
            if n.rt != line[0]:
                continue
            reasons = refusals(book,m,[(p,z) for p,z in pairs if z.rt in line[1:]])
            if reasons:
                result.setdefault(n.row,{}).setdefault(scope,{}).setdefault(mode,{})[m] = reasons
    return result


def beside_in(replay, page, row, rt):
    """Apply the usual answers rule with just the opponent of this mark."""
    result = {}
    for choice in page.compares[1:]:
        scope = choice["id"]
        if scope not in page.best_in[row,rt]:
            continue
        other, = (r for r in choice["runtimes"] if r != rt)
        for mode,marks in page.best_in[row,rt][scope].items():
            key = row,mode,rt
            for m in marks:
                n = replay.places[key].picks[m]
                rivals = [(hidden,z) for hidden,z in replay.met[mode,m,n] if z.rt == other]
                duel = SimpleNamespace(book=replay.book, met={(mode,m,n):rivals})
                text = answers_text(duel,mode,m,n)
                entry = dict(text=text,measure=m)
                if text and entry not in page.beside[key]:
                    result.setdefault(scope,{}).setdefault(mode,[]).append(entry)
    return result


def row_clock(replay, key, absent=(), removed=()):
    """Only prompt readings selected in a view contribute to the row heading."""
    b = replay.book
    clocks = {n.first_text for mode in b.views if (mode,b.names[key]) not in absent for rt in b.rows[key]
              for m,n in replay.places[key,mode,rt].picks.items() if m in PROMPT_MEASURES and n.id not in removed}
    if True in clocks:
        return "mixed_clocks" if False in clocks else "first_text"


class Audit:
    def __init__(self,b,view,errors,omitted=None):
        self.publishing = omitted is not None
        self.absent = (omitted or {}).get("rows", ())
        self.removed = (omitted or {}).get("numbers", ())
        self.inventory = {}
        self.withdrawn = set()
        self.by_view = defaultdict(set)
        self.counts = {}
        self.b,self.view,self.errors = b,view,errors
        self.rows = {}
        self.receipts = None
    def check(self,loc,k,got,want,kind=None):
        # A count is a whole number: 4.0 is none. A measured value may be written either way.
        number = (float,int) if k not in ("launches","numbers") else (type(got),) if type(got) is type(want) else ()
        if got is want or (got is not ABSENT and want is not ABSENT and got == want and
            (type(got) in number and type(want) in number or encode(got)==encode(want))):
            return
        # A missing row should not dump thousands of unrelated coordinates.
        if isinstance(got,list) and isinstance(want,list) and max(len(got),len(want))>10:
            i = next((j for j,(x,y) in enumerate(zip(got,want)) if encode(x)!=encode(y)),min(len(got),len(want)))
            return self.check(loc,f"{k} at position {i+1}",got[i:i+1],want[i:i+1],kind)
        if kind is None:
            name = k.split()[0].split(".")[0]
            kind = ("left" if loc.startswith("Left out") else "input" if loc.startswith("Record ") else
                    name if name in RULES else "number" if loc.startswith("Row ") else "page")
        errors = self.record_errors if k == "no_engine" else self.errors
        errors.add(kind,f"{loc} shows {k} {show(got)} but the launches give {show(want)}")

    def at(self,n,v=None,m="*"):
        modes = v or "/".join(k for k in self.b.views if k in self.display[n.id]) or "all"
        return place(self.b.names[n.row],n.rt,modes,m,n.id or "*")

    def page_metadata(self):
        b,view = self.b,self.view
        self.check("Page","contract",view.get("contract"),3)
        for name in ("title","legend"):
            self.check("Page",name,view.get(name,ABSENT),b.options.get(name,ABSENT))
        self.check("Page","together",view.get("together",[]),list(b.lines("together").values()))
        made = view.get("made",{})
        if "source" in b.options:
            self.check("Page","made.source",made.get("source",ABSENT),b.options["source"])
        elif not isinstance(made.get("source"),str):
            self.errors.append("Page made.source must be text")
        at = made.get("at")
        if not isinstance(at,str) or not at.strip() or at != b.options.get("at",at):
            self.errors.append(f"Page publication time {at}, expected {b.options.get('at','text')}")
        for field in ("source","link"):
            if field in view.get("made",{}) and not isinstance(view["made"][field],str):
                self.errors.append(f"Page made.{field} must be text")
        if not isinstance(view.get("notes",[]),list):
            self.errors.append(f"Page expected notes list, got {view['notes']}")

    def catalog_fields(self, name, key):
        fields = {"label","unit","kind","digits","better","link","about","listed","under","worse","improved","counted_apart"}
        if name == "measures":
            fields.update(("first_text", "mixed_clocks"))
        if name == "views":
            fields.update(self.b.lines(name).get(key,{}))
        return fields

    def catalogs(self):
        self.page_metadata()
        b,view = self.b,self.view
        machines = {key[0] for key in b.rows}
        for name,index in b.catalog.items():
            ids = []
            for line in view[name]:
                k = line.get("id")
                if not isinstance(k,str):
                    self.errors.append(f"Page {name} expected text id, got {k}")
                    continue
                ids.append(k)
                # Standalone checks can also receive the full, unprojected list.
                if k not in index or not self.publishing and line == index[k]:
                    continue
                src, fields = index[k], self.catalog_fields(name, k)
                if name == "runtimes" and k not in b.lines(name):
                    src = dict(src,listed=False)
                if name == "machines" and "behind" in src:
                    # Only the last successor with a row appears in the link.
                    chain, last, seen = k, ABSENT, set()
                    while (chain := index.get(chain,{}).get("behind")) and chain not in seen:
                        seen.add(chain)
                        if chain in machines:
                            last = chain
                    src = dict(src,behind=last)
                    fields.add("behind")
                for field in sorted((line.keys() | (fields & src.keys())) - {"id"}):
                    default = {"between": True, "one_day": False}.get(field, ABSENT)
                    want = src.get("when" if field == "facts" and name == "conditions" else field,default)
                    self.check(f"Entry {k} in {name}",field,line.get(field,default),want)
            keep = set(ids) if name not in ("views","measures") else set(index)
            if name not in ("views","measures"):
                axis = name[:-1]
                keep.update(c[AXES.index(axis)] for c in b.rows if axis in AXES[:-1])
                if name == "runtimes":
                    keep.update(n.rt for n in b.numbers)
                if axis in (*AXES[:4],"runtime"):
                    keep.update(k[(*AXES[:4],"runtime").index(axis)] for k in b.left)
            self.check("Page",name+" in list order",ids,[k for k in index if k in keep])

    def check_watch(self,n,watch):
        """Locate the exact vote or completeness flag, including loss of precision."""
        expected = n.data["watch"]
        loc = self.at(n)
        if not isinstance(watch,dict):
            self.check(loc,"watch",watch,expected)
            return
        for k in sorted(expected.keys() | watch.keys()):
            got,want = watch.get(k,ABSENT),expected.get(k,ABSENT)
            if k == "complete" and isinstance(got,dict):
                for m in sorted(got.keys() | want.keys()):
                    self.check(self.at(n,m=m),"watch.complete",got.get(m,ABSENT),want.get(m,ABSENT))
            elif (k == "launches" and isinstance(got,list) and len(got)==len(want)
                  and all(isinstance(a,dict) for a in got)):
                for i,(a,z) in enumerate(zip(got,want),1):
                    name = f"watch.launches[{i}]"
                    for field in sorted(a.keys() | z.keys()):
                        actual = a.get(field,ABSENT)
                        if field == "values" and isinstance(actual,dict):
                            for m in sorted(actual.keys() | z[field].keys()):
                                self.check(self.at(n,m=m),name+" "+z["id"]+" value",
                                           actual.get(m,ABSENT),z[field].get(m,ABSENT))
                        else:
                            self.check(loc,name+" "+field,actual,z.get(field,ABSENT))
            else:
                self.check(loc,"watch."+k,got,want)

    def records(self,inputs):
        targets, named, reasons = self.record_targets(inputs)
        self.check_numbers(targets)
        self.check_destinations(inputs, named, reasons)
        self.kept_beside()
        self.left_out()

    def record_targets(self, inputs):
        b = self.b
        targets = defaultdict(set)
        named, reasons = defaultdict(set), defaultdict(set)
        for item in inputs:
            p = item.get("source")
            key = p,item.get("record")
            if key not in self.sources:
                continue
            group = self.sources[key]
            ids = [i for i in item.get("to") or [] if type(i)==int]
            if group is self.sources.loose.get(p):
                if item.get("went")=="number":
                    named[p].update(ids)
                elif item.get("went")=="left-out":
                    reasons[p].add(item.get("why"))
            else:
                ns = {b.support[x["id"]] for x in group if x["id"] in b.support}
                live = ns - self.withdrawn - self.lost
                if ns & self.withdrawn:
                    self.check(f"Record {key}", "why", item.get("why"), "left out by a check")
                self.check(f"Record {key}","destination",item.get("went"),"number" if live else "left-out")
                if not live:
                    why = "left out by a check" if ns & self.withdrawn else PRIVATE if ns else b.sources[p,group[0]["id"]]
                    self.check(f"Record {p} must be left out","why",item.get("why"),why)
                self.check(f"Record {key}","destination count",len(ids),len(live))
            for i,x in claimed_launches(self.view["numbers"],ids,group):
                if x["id"] in b.support:
                    targets[b.support[x["id"]]].add(i)
        return targets, named, reasons

    def check_numbers(self, targets):
        b = self.b
        hints = {vote.get("id"):int(k) for k,obj in self.view["numbers"].items()
                 for vote in obj.get("watch",{}).get("launches",[])}
        used = set()
        # make.write_view omits the watch field from every saved result. watch.watch uses it in memory.
        watched = any("watch" in obj for obj in self.view["numbers"].values())
        for n in b.numbers:
            if n not in self.withdrawn:
                n.id = min(targets[n],default=hints.get(n.ids[0]))
            self.errors.locate(row=b.names[n.row], runtimes=[n.rt], number=n.id, missing=n if n.id is None else None)
            if n in self.withdrawn:
                if str(n.id) in self.view["numbers"]:
                    self.errors.append(f"{self.at(n)} still present after withholding")
                continue
            choices = targets[n]
            if n.id is None and any(r == b.names[n.row] for _,r in self.absent):
                continue
            if len(choices)!=1 or n.id in used:
                self.errors.append(f"{self.at(n)} launches {n.ids} need one distinct number, got {len(choices)} destinations {sorted(choices)}")
            if n.id is None:
                continue
            used.add(n.id)
            obj = self.view["numbers"].get(str(n.id))
            if obj is None:
                self.errors.append(f"{self.at(n)} is missing for launch {n.ids[0]}, expected {n.values}")
                continue
            self.check_number(n, obj, watched)
        self.errors.locate()

    def check_number(self, n, obj, watched):
        loc = self.at(n)
        fields = ("runtime","release","label","day","began","settings","program","unit","system","context","draft",
                  "conditions","purpose","prompt","command","session","known","runs","passes","records","packages",
                  "source","notes","answers","words","labels","order","checked","asides","reply_tokens","uncoloured",
                  "first_text","mixed_clocks")
        for k in fields:
            self.check(loc,k,obj.get(k,ABSENT),n.data.get(k,ABSENT))
        if "context" in obj and type(obj["context"]) is not int:
            self.errors.append(f"{loc} shows context {obj['context']!r} but a length is a whole number")
        if watched:
            self.check_watch(n,obj.get("watch",ABSENT))
        if "complete" in obj:
            self.check(loc,"complete",obj["complete"],n.data.get("complete",ABSENT))
        for k in (*AXES[:4],"release_day","set"):
            if k in obj:
                self.check(loc,k,obj[k],n.x.get(k,ABSENT))
        file = obj.get("file") or {}
        expected = file_fields(n,"launches" not in obj)
        for k in sorted(file.keys() | expected.keys()):
            self.check(loc,"file "+k,file.get(k,ABSENT),expected.get(k,ABSENT))
        vals = obj.get("values") or {}
        self.check(loc,"measures",sorted(vals),sorted(n.values))
        for m,truth in n.data["values"].items():
            for k in ("v","low","high","how","runs","passes","order","made","no_engine"):
                default = "timed" if k=="how" else obj.get(k,ABSENT) if k in ("runs","passes") else ABSENT
                got = vals.get(m,{}).get(k,default)
                if k == "order" and k in truth and isinstance(got,dict):
                    for part in sorted(got.keys() | truth[k].keys()):
                        self.check(self.at(n,m=m), "order."+part, got.get(part,ABSENT), truth[k].get(part,ABSENT))
                else:
                    self.check(self.at(n,m=m),k,got,truth.get(k,ABSENT))

    def check_destinations(self, inputs, named, reasons):
        b = self.b
        for item in inputs:
            key = item.get("source"),item.get("record")
            if (key in self.sources and self.sources[key] is not self.sources.loose.get(key[0])
                    and isinstance(item.get("to"),list)):
                ids = {b.support[x["id"]].id for x in self.sources[key] if x["id"] in b.support and b.support[x["id"]] not in self.withdrawn} - {None}
                self.check(f"Record {key}","destinations",sorted(item["to"],key=str),sorted(ids,key=str))
        for p,group in self.sources.loose.items():
            ids = {b.support[x["id"]].id for x in group if x["id"] in b.support and b.support[x["id"]] not in self.withdrawn} - {None}
            if ids - named[p]:
                self.errors.append(f"Record {p} expected once in inputs for each missing number {sorted(ids-named[p])}")
            self.check(f"Record {p}","destination count",len(named[p]),len(ids))
            self.check(f"Record {p}","destinations",sorted(named[p]),sorted(ids))
            # A split first/later record is a number receipt as long as
            # either half contributes. Only wholly excluded records have why.
            excluded = {b.sources[p,parts[0]["id"]] for parts in self.sources.groups[p]
                        if not any(x["id"] in b.support for x in parts)}
            if any(x["id"] in b.support and b.support[x["id"]] in self.withdrawn for x in group):
                if "left out by a check" in reasons[p]:
                    excluded.add("left out by a check")
            if any(b.support.get(x["id"]) in self.lost for x in group) and PRIVATE in reasons[p]:
                excluded.add(PRIVATE)
            if excluded - reasons[p]:
                self.errors.append(f"Record {p} expected once in inputs for exclusions {sorted(excluded-reasons[p])}")
            self.check(f"Record {p} must be left out","reasons",sorted(reasons[p],key=str),sorted(excluded))
        last = -1
        for n in sorted(b.numbers,key=lambda n:(b.rank((*n.row,n.rt)),n.id or 0)):
            if n.id is not None and n.id < last:
                self.errors.append(f"{self.at(n)} numbered out of list order, expected id above {last}")
            last = n.id if n.id is not None else last

    def left_out(self):
        b = self.b
        left = self.view["left_out"]
        rest = self.receipts
        if rest is None:
            plain.without_manifest(left, self.errors)
            rest = [e for e in left[len(b.left):] if e.get("launches") == 0]
        self.check("Page","left out count",len(left),len(b.left)+len(rest))
        base = b.options.get("source_base") or ""
        named = lambda entry: (str(entry.get("source")),str(entry.get("why")))
        for entry,want in zip(sorted(left[len(b.left):],key=named),sorted(rest,key=named)):
            for k in sorted(entry.keys() | want.keys()):
                self.check(f"Left out {want.get('what')}",k,entry.get(k,ABSENT),want.get(k,ABSENT))
        for (key,xs),entry in zip(b.left.items(),left):
            loc = f"Left out {key[:-1]}"
            self.check(loc,"why",entry.get("why"),key[-1])
            for k,v in zip((*AXES[:4],"runtime"),key):
                self.check(loc,k,entry.get(k,ABSENT),v if v is not None else ABSENT)
            count = entry.get("launches")
            self.check(loc,"launches",count,launch_count(xs))
            self.check(loc,"what",entry.get("what",ABSENT),described(key,xs))
            source = min(p for x in xs for p in x["source"])
            self.check(loc,"source",entry.get("source"),base+source)
        self.check("Left out","total launches",sum(e.get("launches",1) for e in left),b.excluded_starts)

    def check_manifest(self,records,inputs,where):
        b = self.b
        if any(isinstance(r,(dict,tuple)) for r in records):
            expected = {(r["source"],r["record"]) if isinstance(r,dict) else r for r in records}
            seen = {(e["source"],e["record"]):e for e in inputs}
            for entry in records:
                if not isinstance(entry,dict):
                    continue
                key = entry["source"],entry["record"]
                item = seen.get(key,{})
                want = dict(entry)
                lids = entry.get("to") or ()
                if any(isinstance(i,str) for i in lids):
                    copy = entry.get("went") == "duplicate"
                    ids = {b.support[i].id for i in lids if i in b.support} - {None}
                    if where is not None:
                        ids = {n for i in lids if isinstance(where.get(i),list) for n in where[i]}
                    if not ids and not copy:
                        continue  # Exclusion reasons are checked against the launches.
                    want["to"] = sorted(ids.difference(self.removed))
                    if ids.intersection(self.removed):
                        want["why"] = (entry["why"] + "; " if copy else "") + "left out by a check"
                    if not copy:
                        want["went"] = "number" if want["to"] else "left-out"
                for k in ("went","to","why"):
                    if k in want:
                        self.check(f"Record {key}",k,item.get(k,ABSENT),want[k])
        else:
            expected,seen = set(records),{e["source"] for e in inputs}
        for key in sorted(expected ^ set(seen),key=repr):
            self.errors.append(f"Record {key} is missing from inputs" if key in expected else f"Input {key} has no record file")

    def kept_beside(self):
        entries = self.view.get("kept_beside", ABSENT)
        groups = self.b.kept
        base = self.b.options.get("source_base") or ""
        if not groups or not isinstance(entries,list):
            self.check("Page", "kept_beside", entries, ABSENT if not groups else list(groups))
            return
        self.check("Page", "kept_beside count", len(entries), len(groups))
        for (key,xs),entry in zip(groups.items(),entries):
            loc = f"Kept beside {key[:-1]}"
            expected = dict(zip((*AXES[:4],"runtime"),key))
            expected.update(why=key[-1], what=described(key,xs), launches=launch_count(xs),
                            numbers=len({self.b.support[x["id"]] for x in xs}))
            for field,value in expected.items():
                self.check(loc,field,entry.get(field,ABSENT),value,"left")
            source = min(p for x in xs for p in x["source"])
            self.check(loc,"source",entry.get("source"),base+source,"left")

    def destinations(self,where):
        # The internal launch mapping is optional evidence in addition to inputs.
        expected = {lid:[] if n.id is None else [n.id] for lid,n in self.b.support.items() if n.id is not None or lid in where}
        expected.update({lid:reason for (_,lid),reason in self.b.sources.items() if reason})
        for lid in sorted(expected.keys() | where.keys()):
            self.errors.locate(launch=lid)
            self.check(f"Launch {lid}","where",where.get(lid,ABSENT),expected.get(lid,ABSENT))
        self.errors.locate()

    def map_rows(self):
        b = self.b
        keys = {rid:key for key,rid in b.names.items()}
        given = set()
        self.errors.locate(identity=True)
        for row in self.view["rows"]:
            rid = row.get("id")
            given.add(rid)
            if rid not in keys:
                continue
            key = keys[rid]
            self.check(place(rid),"rows in list order",tuple(row.get(k) for k in AXES[:-1]),key,"rows")
            if key in self.rows:
                self.errors.append(f"{place(rid)} occurs twice, expected once for {key}")
            self.rows.setdefault(key,row)
        wanted = set(keys)
        for rid in sorted(wanted - given):
            self.errors.add("rows", f"{place(rid)} missing from page, expected among rows in list order")
        for rid in sorted(given - wanted):
            if not any(r == rid for _,r in self.absent):
                self.errors.add("rows", f"{place(rid)} extra row on page, expected no such row")
        self.errors.locate()
        expected = [k for k in b.rows if not self.placeholder(k)]
        actual = [k for k in self.rows if k in b.rows and not self.placeholder(k)]
        if len(actual) == len(expected):
            self.check("Page","rows in list order",actual,expected)

    def placeholder(self, key):
        return (not self.rows.get(key, {}).get("cells") and
                any(r == self.b.names[key] for _,r in self.absent))

    def check_row_reasons(self, row, rid, cells, field, wanted):
        given = row.get(field,{})
        if not isinstance(given,dict) or (field in row and not given and not wanted):
            self.check(place(rid),field,given,wanted or ABSENT)
            return
        for v in sorted(given.keys() | wanted.keys()):
            loc = place(rid,"/".join(cells),v,"/".join(self.b.measures))
            self.check(loc,field,given.get(v,ABSENT),ABSENT if (v,rid) in self.absent else wanted.get(v,ABSENT))

    def scoped(self,rid,rt,field,given,wanted):
        """Compare every key, including empty branches where none should exist."""
        depth = 3 if field == "refused" else 2
        def visit(got,want,path=()):
            if len(path)==2 and (path[1],rid) in self.absent:
                want = ABSENT
            if got is want:
                return
            left = {} if got is ABSENT else got
            right = {} if want is ABSENT else want
            if (len(path) < depth and isinstance(left,dict) and isinstance(right,dict)
                    and (left or right)):
                for key in sorted(left.keys() | right.keys()):
                    visit(left.get(key,ABSENT),right.get(key,ABSENT),path+(key,))
                return
            scope,v,m = path + ("","all","*")[len(path):]
            if field == "beside_in" and len(path) == depth:
                measures = [w.get("measure") for words in (got,want) if isinstance(words,list)
                            for w in words if isinstance(w,dict) and isinstance(w.get("measure"),str)]
                m = "/".join(dict.fromkeys(measures)) or "*"
            self.check(place(rid,rt,v,m),(field+" "+scope).rstrip(),got,want)
        visit(given,wanted)

    def widths(self, matches):
        if "widths" not in self.view:
            return
        given = self.view["widths"]
        if not isinstance(given, list):
            self.errors.append("Page widths must be a list")
            return
        # A place can recur across models and views. Its mark uses the list
        # width even when a session rule narrows the test for an order.
        expected = {}
        for pair in matches:
            n, m = pair.a, pair.measure
            key = (*n.row[:2], n.row[3], m)
            if key not in expected:
                line = width(self.b,n,m)
                expected[key] = line.get("percent",0) if line else ABSENT
        fields = ("machine","processor","task","measure")
        seen = set()
        for i, entry in enumerate(given, 1):
            if not isinstance(entry,dict) or entry.keys() != {*fields,"percent"}:
                self.errors.append(f"Page widths entry {i} must have exactly {', '.join(fields)} and percent")
                continue
            key = tuple(entry[k] for k in fields)
            if not all(isinstance(k,str) for k in key) or key not in expected:
                self.errors.append(f"Page widths entry {i} has no pair for {key}")
            elif key in seen:
                self.errors.append(f"Page widths repeats {key}")
            else:
                seen.add(key)
                percent = entry["percent"]
                if expected[key] is ABSENT:
                    self.errors.append(f"Page widths for {key} has no matching list line")
                elif type(percent) not in (int,float) or percent != expected[key]:
                    self.errors.append(f"Page widths for {key} shows percent {percent!r}, "
                                       f"the list gives {expected[key]}")
        for key, percent in expected.items():
            if percent is not ABSENT and key not in seen:
                self.errors.append(f"Page widths lacks an entry for {key}")

    def reference_docs(self, pairs):
        """Report forbidden fields before checking references, even if a mark is malformed."""
        if self.b.orders:
            return self.view, pairs
        self.check("Page", "pairs", pairs, [], "orders")
        self.check("Page", "widths", self.view.get("widths", ABSENT), [], "orders")
        fields = {*AXES[:-1], "id", "cells", "day", "coverage", "first_text", "mixed_clocks"}
        rows = []
        for row in self.view["rows"]:
            rid = row.get("id")
            for name in sorted(row.keys() - fields):
                self.check(place(rid), name, row[name], ABSENT, "orders")
            cells = row["cells"]
            for rt,cell in row["cells"].items():
                for name in ("best", "best_in", "beside_in"):
                    if name in cell:
                        self.check(place(rid,rt), name, cell[name], ABSENT, "orders")
                if "best" in cell:
                    # The reference check follows marks into pairs. Neither belongs here.
                    if cells is row["cells"]:
                        cells = cells.copy()
                    cells[rt] = dict(cell, best={})
            rows.append(row if cells is row["cells"] else dict(row, cells=cells))
        return dict(self.view, rows=rows), []

    def cells(self,pairs):
        b = self.b
        replay = Replay(b)
        page = Page(replay)
        if b.orders:
            self.widths(replay.pairs)
            blocked = refused(replay,page.compares)
        self.check("Page","compares",self.view.get("compares",ABSENT),page.compares)
        self.check_inventory(replay)
        removed = self.removed | {None} if self.absent else self.removed
        for key,cells in b.rows.items():
            row = self.rows.get(key,{})
            rid,actual = b.names[key],row.get("cells",{})
            if not row or self.placeholder(key):
                continue
            clock = row_clock(replay, key, self.absent, self.removed)
            for flag in ("first_text", "mixed_clocks"):
                self.check(place(rid), flag, row.get(flag, ABSENT), True if flag == clock else ABSENT)
            self.check(place(rid),"runtimes",sorted(actual),sorted(cells))
            if key in replay.days:
                days = replay.days[key]
                if isinstance(days,dict):
                    days = {v:day for v,day in days.items() if (v,rid) not in self.absent}
                elif ("day",rid) in self.absent:
                    days = None
                self.check(place(rid,mode="/".join(replay.by_day[key])),"newest shared day",row.get("day"),days)
            elif row.get("day") is not None:
                self.check(place(rid),"newest shared day",row["day"],None)
            self.check(place(rid),"days",row.get("days",ABSENT),ABSENT)
            gone = sum(bool(ns) and rt in b.lines("runtimes") and all(n.id in removed for n in ns) for rt,ns in cells.items())
            coverage = {v:[shown,held-gone] for v,(shown,held) in replay.coverage.get(key,{}).items() if (v,rid) not in self.absent}
            actual_coverage = row.get("coverage",{})
            for v in sorted(coverage.keys() | actual_coverage.keys()):
                self.check(place(rid,mode=v),"coverage",actual_coverage.get(v,ABSENT),coverage.get(v,ABSENT))
            if b.orders:
                self.row_orders(key, row, cells, page, blocked)
            for rt,ns in cells.items():
                self.check_cell(replay,page,key,rt,ns,actual.get(rt,{}))
        if b.orders:
            self.check_pairs(replay,pairs)

    def check_inventory(self, replay):
        """Derive the original membership again, including rows missing from the writer."""
        b = self.b
        for key,cells in b.rows.items():
            rid = b.names[key]
            names = dict(zip(AXES, key))
            by_runtime = {}
            for rt,ns in cells.items():
                shown = {v:{m:n.id for m,n in replay.places[key,v,rt].picks.items()} for v in b.views}
                by_runtime[rt] = dict(show=shown, all=[n.id for n in ns])
                for v in b.views:
                    self.by_view[v].update(n.id or n for n in replay.places[key,v,rt].picks.values())
            self.inventory[rid] = dict(names, id=rid, cells=by_runtime)
        for v in b.views:
            wanted = [r for r,row in self.inventory.items() if (v,r) not in self.absent
                      and any(c["show"][v] for c in row["cells"].values())]
            actual = [row.get("id") for row in self.view["rows"] if any(
                c.get("show", {}).get(v) for c in row["cells"].values())]
            self.counts[v] = set(wanted) | set(actual)
            for kind,value in (("totals",len(wanted)), ("list",wanted)):
                if v in self.view.get(kind, {}):
                    self.check("View "+v,kind,self.view[kind][v],value,"rows")
            if self.absent:
                self.check("View "+v,"rows in list order",actual,wanted,"rows")
                self.check("View "+v,"totals",len(actual),len(wanted),"rows")

    def row_orders(self, key, row, cells, page, blocked):
        b, rid = self.b, self.b.names[key]
        self.scoped(rid,next(iter(b.catalog["runtimes"]), "*"),"refused",row.get("refused",ABSENT),blocked.get(key,ABSENT))
        given,wanted = row.get("gap",{}),page.gap.get(key,{})
        for choice,v in sorted({(c,v) for g in (given,wanted) for c in g for v in g[c]}):
            got = given.get(choice,{}).get(v,{})
            want = {} if (v,rid) in self.absent else wanted.get(choice,{}).get(v,{})
            for m in sorted(got.keys() | want.keys()):
                self.check(place(rid,"/".join(cells),v,m),f"gap {choice}",got.get(m,ABSENT),want.get(m,ABSENT),"gap")
        for field, expected in (("open",page.open),("undecided",page.undecided)):
            self.check_row_reasons(row,rid,cells,field,expected.get(key,{}))

    def check_cell(self,replay,page,key,rt,ns,c):
        b, rid = self.b, self.b.names[key]
        self.check(place(rid,rt),"all newest first",c.get("all"),[n.id for n in ordered(ns) if n.id is not None and n.id not in self.removed])
        for field in ("history", "memory_history"):
            history = [] if ("newest",rid) in self.absent else [
                i for i in getattr(replay, field).get((key,rt), ()) if i is not None and i not in self.removed]
            self.check(place(rid,rt,"newest"),field,c.get(field,[]),history)
        reasons = c.get("why",{})
        if "*" in reasons:
            # A per-measure entry may still need the common fallback,
            # even if every view has some words of its own.
            fallback = set()
            for v in b.views:
                specific = reasons.get(v,{})
                if isinstance(specific,dict):
                    fallback.update(b.measures.keys() - replay.places[key,v,rt].picks.keys()
                                    - specific.keys())
            if not fallback:
                self.errors.add("why",f"{place(rid,rt)} shows why * with no applicable view")
            elif isinstance(reasons["*"],dict) and reasons["*"].keys() - fallback:
                self.errors.add("why",f"{place(rid,rt)} shows why * for an unused measure")
        elif len(b.views)>1 and all(v in reasons for v in b.views):
            common = [replay.places[key,v,rt].why for v in b.views]
            if common[0] is not None and common.count(common[0])==len(common):
                self.errors.add("why",f"{place(rid,rt)} shows why separately, expected a shared *")
        self.check_picks(replay,page,key,rt,c)
        if not b.orders:
            return
        self.scoped(rid,rt,"beside_in",c.get("beside_in",ABSENT),beside_in(replay,page,key,rt) or ABSENT)
        given,expected = c.get("best_in",{}),page.best_in[key,rt]
        for scope in sorted(given.keys() | expected.keys()):
            got,want = given.get(scope,{}),expected.get(scope,{})
            if scope not in {e["id"] for e in page.compares[1:] if rt in e["runtimes"]}:
                self.check(place(rid,rt),"best_in "+scope,got,ABSENT)
                continue
            for v in sorted(got.keys() | want.keys()):
                if (v,rid) in self.absent and v not in got:
                    continue
                measures = measures_changed(got.get(v,[]),want.get(v,[]))
                self.check(place(rid,rt,v,measures),"best_in "+scope,
                           got.get(v,[]),want.get(v,[] if v in b.views else ABSENT))

    def check_picks(self,replay,page,key,rt,c):
        b, rid = self.b, self.b.names[key]
        reasons = c.get("why",{})
        for v in b.views:
            if (v,rid) in self.absent:
                continue
            _,picks,why = replay.places[key,v,rt]
            shown = c.get("show",{}).get(v,{})
            shown = shown if isinstance(shown,dict) else {}
            for m in sorted(picks.keys() | shown.keys()):
                n = picks.get(m)
                self.check(place(rid,rt,v,m,shown.get(m)), "selection",shown.get(m,ABSENT),
                           n.id if n else ABSENT)
            ids = list(dict.fromkeys(n.id for n in picks.values()))
            loc = place(rid,rt,v,"/".join(picks or b.measures) or "*",ids)
            missing = "/".join(m for m in b.measures if m not in picks)
            reason = plain.reason_for(reasons,v,b.measures.keys()-picks.keys())
            if isinstance(reason,dict) and isinstance(why,str):
                why = {m:why for m in b.measures if m not in picks}
            self.check(place(rid,rt,v,missing or "*",ids),"why",reason,why)
            self.check(loc,"beside",c.get("beside",{}).get(v,[]),[
                w for w in page.beside[key,v,rt] if isinstance(w,str) or w.get("number") not in self.removed])
            if not b.orders:
                continue
            marks = [m for m,n in picks.items() if (v,m,n) in replay.winners]
            given_marks = c.get("best",{}).get(v,[])
            if given_marks != marks:
                target = measures_changed(given_marks,marks)
                self.check(place(rid,rt,v,target,ids),"best",given_marks,marks)

    def check_pairs(self,replay,pairs):
        b = self.b
        pending = {}
        for p in pairs:
            key = tuple(p.get(k) for k in ("view","measure","a","b"))
            if key in pending:
                v,m,a,z = key
                rt = self.view["numbers"].get(str(a),{}).get("runtime","?")
                self.errors.add("pair",f"{place(p.get('row'),rt,v,m,a)} repeats numbers in pair {key}, expected once")
            pending[key] = p
        for match in replay.pairs:
            v,m,a,z,strong = match.view,match.measure,match.a,match.b,match.strongest
            self.errors.locate(row=b.names[a.row], row_b=b.names[z.row], views=[v], runtimes=[a.rt,z.rt])
            if (v,b.names[a.row]) in self.absent or (v,b.names[z.row]) in self.absent:
                continue
            why,order = match.why,match.order
            grounds = replay.grounds[v,m,a,z]
            item = pending.pop((v,m,a.id,z.id),{})
            loc = self.at(a,v,m)+f" paired with {z.rt} number {z.id}"
            kind = "strongest" if strong else "pair"
            if not item:
                self.errors.add(kind,f"{loc} missing from pairs, expected {kind} {order} {why}")
                continue
            for k,val in dict(row=b.names[a.row],may=match.may,order=order,why=why,
                              for_best=match.best or ABSENT,
                              veto=[n.id for n in (z,a) if n in match.veto] or ABSENT,
                              row_b=b.names[z.row] if a.row != z.row else ABSENT,
                              strongest=True if strong else ABSENT,
                              **{f:grounds.get(f,ABSENT) for f in ("width","width_key","factor","by")}).items():
                self.check(loc,k,item.get(k,ABSENT),None if k=="why" and not why and item.get(k) is None else val,kind)
        self.errors.locate()
        for (v,m,a,z),p in pending.items():
            rt = self.view["numbers"].get(str(a),{}).get("runtime","?")
            self.errors.add("pair",f"{place(p.get('row'),rt,v,m,a)} extra or reversed pair with {z}, expected no such pair")

class Review(list):
    """Check the final public claims against the first replay and the previous page."""
    def check_watch(self, watch, placed=None):
        expected = changes.expected(self.book, self.inventory, self.removed, self.absent, placed or {})
        return changes.faults(expected, watch)

    def omissions(self,view,omitted,before,stamp):
        since = {(e["view"],e["row"]):min(e["since"],stamp["at"][:10]) for e in before.get("withheld",())}
        counts = {v: len(ids) for v,ids in self.counts.items()}
        rows = [dict(view=v,row=r,since=since.get((v,r),stamp["at"][:10]))
                for v,r in sorted(omitted["rows"]) if r in self.counts[v]]
        parts = [dict(view=v,of=k) for v,k in sorted(omitted["parts"])]
        for field,want in (("made",stamp),("withheld",rows),("withheld_parts",parts),("withheld_of",counts)):
            if encode(view.get(field)) != encode(want):
                yield dict(text=f"Page shows {field} {view.get(field)!r}, expected {want!r}")


def finding(text, coordinates=None):
    """Keep the original sentence, even when it names more than one view."""
    result = dict(text=plain.clean([text])[0])
    if plain.PRIVATE.search(text):
        if coordinates and "record" in coordinates:
            result.update(coordinates)
            result["text"] = f"Record {coordinates['record']}: {coordinates['error']}: {result['text']}"
        return result
    found = re.match(r"Row (.+?), runtime ([^,]+), view ([^,]+), measure ([^,]+), number (\d+|[^ ]+)",text)
    if found:
        row,rt,mode,measure,i = found.groups()
        if row not in ("*", "?") and not row.startswith("("):
            result["row"] = row
        if mode not in ("*", "all", "history"):
            result["views"] = mode.split("/")
        if rt not in ("*", "?"):
            result["runtimes"] = rt.split("/")
        if measure != "*" and "/" not in measure:
            result["measure"] = measure
    else:
        section = re.match(r"View (\S+) shows (totals|list|rows in list order)", text)
        if section:
            result.update(views=[section[1]], of="totals" if section[2]=="totals" else "list")
        elif text.startswith("Page shows rows in list order"):
            result["of"] = "list"
    result.update({k:v for k,v in (coordinates or {}).items() if v is not None})
    for many,one in (("runtimes","runtime"),("views","view")):
        if len(result.get(many,())) == 1:
            result[one] = result[many][0]
    return result


def folder_kinds(book, originals, sources, errors):
    """The latest possible start in a folder can replace an explicit kind."""
    # At equal times the reader visits embedded starts, grouped starts, then form 1.
    kinds = {}
    for key,d in originals.items():
        with errors.record(key):
            if not sources.get(key): continue
            x = sources[key][0]
            if form_one(d):
                kind = d.get("kind") or (str(d.get("system") or "").split() or [None])[0]
                priority = 2
            else:
                if x.get("records") and x["records"][0] != dict(source=key[0], record=key[1]):
                    continue
                kind, priority = plain.legacy_kind(d)
            if isinstance(kind,str) and kind:
                stamp = (not book.start_reason(x), instant(x), priority, x["id"])
                name = x.get("machine")
                if name not in kinds or kinds[name][0] < stamp:
                    kinds[name] = stamp, kind
    return kinds


def check_records(originals, sources, lists, errors, groups, kinds, scope=""):
    memory, rows = prepare(originals, sources, lists, errors, groups, kinds, scope)
    compared = []
    for key in rows:
        with errors.record(key):
            compared.append(check_passes({key:originals[key]}, sources, lists, errors, memory, rows))
    return compared


def faults(launches,lists,view,pairs,inputs,options=None,*,where=None,records=None,today=None,omitted=None):
    """Audit the documents. Records supplies paths, record keys or a reader manifest.
    Set today to a checkout path to ask its renderer, False to skip it, or
    leave it unset to ask only for records from this checkout.
    """
    errors, structure, notes = Findings(), Findings(), Findings()
    record_errors = errors if diagnostics.STOP_ON_RECORD_CHECKS else notes
    audit, compared = None, []
    try:
        xs = list(launches)
        records = None if records is None else list(records)
        sources = index(xs,records,inputs)
        def verify(book, groups):
            folders = {}
            private = {(r["source"],r["record"]) for r in inputs
                       if r.get("went") == "left-out" and r.get("why") == plain.PRIVATE_WORD}
            plain.check_sources(xs, book.lists, structure, (options or {}).get("session_roots"), folders, private)
            # A second folder takes a new set name in input order, before launches are sorted.
            order = {(r["source"],r["record"]):i for i,r in enumerate(inputs)}
            for scope, raw in folders.items():
                originals = {}
                for key in sorted(raw, key=lambda k:order.get(k,len(order))):
                    with record_errors.record(key):
                        if key in sources or key in private and plain.named_before_omission(raw[key]):
                            originals[key] = raw[key]
                kinds = folder_kinds(book, originals, sources, record_errors)
                compared.extend(check_records(originals, sources, book.lists, record_errors, groups, kinds, scope))
        b = Evidence(xs,lists,options,made_at=view.get("made",{}).get("at"),verify=verify)
        check_began(xs,errors,b.start_reason)
        check_bits(xs,b.files,errors)
        audit = Audit(b,view,errors,omitted)
        audit.record_errors = record_errors
        audit.lost = {n for n in b.numbers if where is not None and all(where.get(i,[]) == [] for i in n.ids)}
        # A missing receipt cannot supply an address. The launch-to-id
        # ledger identifies removed numbers without supplying any value.
        if audit.removed:
            for n in b.numbers:
                ids = {i for lid in n.ids for i in (where or {}).get(lid, ()) if i in audit.removed}
                if len(ids) == 1:
                    n.id = ids.pop()
                    audit.withdrawn.add(n)
        audit.sources = sources
        audit.receipts = receipts(b,xs,records)
        # Reader keys resolve records even when one path has several receipts.
        ledger = {(r["source"],r["record"]):r["to"] for r in records or () if isinstance(r,dict) and r.get("to")}
        for key,group in audit.sources.items():
            if group is not audit.sources.loose.get(key[0]):
                ledger.setdefault(key,[x["id"] for x in group])
                # One surviving half of a split can still give the record a destination.
                for lid in sorted({i for i in ledger[key] if isinstance(i,str)} - {x["id"] for x in group}):
                    record_errors.locate(launch=lid)
                    record_errors.add("input", f"Record {key} is missing launch {lid}")
        record_errors.locate()
        affected = {key for key,lids in ledger.items() if any(b.support.get(i) in audit.withdrawn for i in lids)}
        exclusions = {(r["source"],r["record"]) for r in records or ()
                      if isinstance(r,dict) and r.get("went") == "left-out"}
        # Print replay discrepancies first, so even a truncated report gives
        # the expected value before secondary reference errors.
        def row_of(x):
            n = b.support.get(x["id"])
            return b.names[n.row] if n else None
        audit.display = plain.inspect(xs,b.lists,*audit.reference_docs(pairs),inputs,structure,
                                      audit.sources,exclusions,row_of,omitted,affected,(options or {}).get("session_roots"))
        audit.catalogs()
        audit.map_rows()
        audit.records(inputs)
        if where is not None:
            audit.destinations(where)
        if records is not None:
            audit.check_manifest(records,inputs,where)
        audit.cells(pairs)
        root = current.checkout(today,records,inputs) if b.orders else None
        if root is not None:
            structure.extend(current.faults(root,view,pairs,inputs,xs,b.lists))
    except (KeyError,ValueError,TypeError,AttributeError,IndexError,OverflowError,RecursionError) as e:
        if omitted is not None:
            raise
        errors.append(f"Expected well-formed benchmark documents, found {type(e).__name__} {e}")
    answer = Review()
    answer.advisories = [finding(text, notes.coordinates.get(i)) for i,text in enumerate(notes)]
    for group in (errors, structure):
        for i,text in enumerate(group):
            entry = finding(text,group.coordinates.get(i))
            lids = ledger.get(tuple(entry["record"]), ()) if audit and "record" in entry else entry.get("launches") or [entry.get("launch")]
            targets = {b.support[lid] for lid in lids if lid in b.support} if audit else set()
            if audit and not targets and "record" in entry and "error" in entry:
                answer.advisories.append(entry)
                continue
            # The journal may stop at its row limit and report only a count.
            if "record" in entry and omitted is not None and targets - audit.withdrawn:
                print(entry["text"], file=sys.stderr)
            if targets:
                for n in sorted(targets - audit.withdrawn, key=lambda n:n.ids):
                    answer.append(dict(entry, row=b.names[n.row], runtimes=[n.rt],
                                       **({"number":n.id} if n.id is not None else {}),
                                       views=[v for v in b.views if (n.id or n) in audit.by_view[v]]))
                continue
            if audit and "number" in group.coordinates.get(i,{}):
                key = entry.pop("missing",None) or entry.get("number")
                if "number" not in entry:
                    entry["identity"] = True
                entry["views"] = [v for v in b.views if key in audit.by_view[v]]
            answer.append(entry)
    answer.compared = sum(compared), len(compared)
    answer.counts = audit.counts if audit else {}
    answer.inventory = audit.inventory if audit else {}
    if audit:
        answer.book, answer.removed, answer.absent = b, audit.removed, audit.absent
    return answer

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("launches","view","pairs","inputs"):
        parser.add_argument("--"+name,required=True,type=Path)
    parser.add_argument("--lists",nargs="+",action="extend",required=True)
    parser.add_argument("--inside",action=argparse.BooleanOptionalAction,default=None)
    parser.add_argument("--orders",action=argparse.BooleanOptionalAction,default=None)
    parser.add_argument("--fastest-by",choices=["measure","time","reply"])
    parser.add_argument("--across",nargs="*")
    parser.add_argument("--at")
    parser.add_argument("--source")
    parser.add_argument("--where",type=Path,help="optional JSON mapping of launch ids to destinations")
    parser.add_argument("--records",type=Path,help="reader manifest JSON or directory for file coverage")
    args = parser.parse_args()
    try:
        options = {k:v for k,v in vars(args).items() if k in ("inside","orders","fastest_by","across","at","source") and v is not None}
        docs = (json.loads(p.read_text(encoding="utf8"),object_pairs_hook=unique,parse_constant=invalid) for p in (args.view,args.pairs,args.inputs))
        where = None
        if args.where:
            where = json.loads(args.where.read_text(encoding="utf8"),object_pairs_hook=unique,parse_constant=invalid)
            if not isinstance(where,dict):
                raise ValueError("where must be a JSON object")
        records = None
        if args.records:
            if args.records.is_dir():
                options.setdefault("source",args.records.resolve().name)
                records = [p.relative_to(args.records).as_posix() for p in args.records.rglob("*") if p.is_file()]
                records = [p for p in records if Path(p).name != "session_provenance.txt"]
                options["session_roots"] = {"":args.records}
            else:
                records = manifest(args.records)
        errors = faults([x for _,x in lines(args.launches)],read(*args.lists),*docs,options,
                        where=where,records=records)
    except (OSError,ValueError,TypeError,AttributeError) as e:
        errors = plain.clean([str(e)])
    report(errors)
    report(getattr(errors, "advisories", ()))
    return int(bool(errors))

if __name__ == "__main__":
    sys.exit(main())

"""Audit a publication using launch evidence and list definitions alone."""
import argparse, json, re, sys
from collections import defaultdict
from pathlib import Path
from types import SimpleNamespace
if not __package__:
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
    __package__ = "check"
from . import plain, today as current
from .column import read, lines, encode, unique, invalid
from .compare import width
from .evidence import Evidence, AXES, instant, ordered, PRIVATE
from .limits import digit_steps
from .plain import place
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
        if got != bits:
            errors.add("bits", f"Launch {x['id']} shows conditions.bits {show(got)}, expected {show(bits)}")
        claim = x.get("bits_told", ABSENT)
        if claim is not told:
            errors.add("bits", f"Launch {x['id']} shows bits_told {show(claim)}, expected {show(told)}")


def check_began(launches, errors):
    """Even an excluded launch can be the first start of its machine's set."""
    if not any("began" in x for x in launches):
        return
    groups = defaultdict(list)
    for x in launches:
        groups[x.get("machine"), x.get("set")].append(x)
    dates = defaultdict(dict)
    for (machine, name), group in groups.items():
        first = min((x for x in group if x.get("start")), key=instant, default=None)
        if first:
            # Compare instants, but keep the date on the original clock.
            dates[name][machine] = first["start"][:10]
    for (machine, name), group in groups.items():
        local = dates[name].get(machine)
        # A machine without a start may share another machine's set date.
        allowed = [local] if local else sorted(set(dates[name].values()))
        for x in group:
            if "began" in x and x["began"] not in allowed:
                expected = " or ".join(allowed) if allowed else "no date because the set has no start"
                errors.add("began", f"Machine {machine}, set {name} shows began {x['began']!r}, "
                           f"expected {expected}")
                break


def measures_changed(got, want):
    if isinstance(got,list) and all(isinstance(m,str) for m in got):
        changed = set(got) ^ set(want)
        if changed:
            return "/".join(sorted(changed))
    return "/".join(want) or "*"

def file_fields(n, links, published):
    # Evidence groups launches in chronological order. A newer launch may lack a link.
    expected = dict(n.data["file"])
    # The public page drops provenance and uses absence for public=true.
    if published:
        for field in ("path","bytes","repository","revision"):
            expected.pop(field,None)
        if expected.get("public") is True:
            del expected["public"]
    for lid in reversed(n.ids):
        if links.get(lid):
            expected["link"] = links[lid]
            break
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


class Audit:
    def __init__(self,b,view,errors):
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
        self.errors.add(kind,f"{loc} shows {k} {show(got)} but the launches give {show(want)}")

    def at(self,n,v=None,m="*"):
        modes = v or "/".join(k for k in self.b.views if k in self.display[n.id]) or "all"
        return place(self.b.names[n.row],n.rt,modes,m,n.id)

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

    def catalogs(self):
        self.page_metadata()
        b,view = self.b,self.view
        for name,index in b.catalog.items():
            ids = []
            for line in view[name]:
                k = line.get("id")
                if not isinstance(k,str):
                    self.errors.append(f"Page {name} expected text id, got {k}")
                    continue
                ids.append(k)
                if name == "measures":
                    digit_steps(line)
                if k not in index:
                    continue
                src = index[k]
                for field in ("label","unit","kind","digits","better","link","about","listed","one_day","when","apart","pick","against"):
                    if field in src and (field in line or field not in ("when","apart","pick","one_day","against")):
                        self.check(f"Entry {k} in {name}",field,line.get(field,ABSENT),src[field])
                if name=="measures":
                    self.check(f"Entry {k} in measures","digits",line.get("digits",ABSENT),src.get("digits",ABSENT))
                    self.check(f"Entry {k} in measures","between",line.get("between",True),src.get("between",True))
                if name=="views":
                    self.check(f"View {k}","one_day",line.get("one_day",False),src.get("one_day",False))
                if name=="conditions":
                    if "facts" in line:
                        self.check(f"Column {k}","facts",line["facts"],src["when"])
                    self.check(f"Column {k}","listed",line.get("listed",ABSENT),src["listed"])
                    self.check(f"Column {k}","under",line.get("under",ABSENT),src.get("under",ABSENT))
            expected = list(index)
            keep = set(ids) if name not in ("views","measures") else set(index)
            if name not in ("views","measures"):
                axis = name[:-1]
                keep.update(c[AXES.index(axis)] for c in b.rows if axis in AXES[:-1])
                if name == "runtimes":
                    keep.update(n.rt for n in b.numbers)
                if axis in (*AXES[:4],"runtime"):
                    keep.update(k[(*AXES[:4],"runtime").index(axis)] for k in b.left)
            self.check("Page",name+" in list order",ids,[k for k in expected if k in keep])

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

    def records(self,inputs,launches):
        links = {x["id"]:(x.get("file") or {}).get("link") for x in launches}
        targets, named, reasons = self.record_targets(inputs)
        self.check_numbers(targets, links)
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
            if group is self.sources.loose.get(p):
                if item.get("went")=="number":
                    ids = [i for i in item.get("to") or [] if type(i)==int]
                    named[p].update(ids)
                    for i,x in claimed_launches(self.view["numbers"],ids,group):
                        if x["id"] in b.support:
                            targets[b.support[x["id"]]].add(i)
                elif item.get("went")=="left-out":
                    reasons[p].add(item.get("why"))
                continue
            lid = group[0]["id"]
            contributors = [x for x in group if x["id"] in b.support]
            why = None if contributors else b.sources[p,lid]
            self.check(f"Record {key} of launch {lid}","destination",item.get("went"),"left-out" if why else "number")
            if why:
                self.check(f"Record {p} must be left out","why",item.get("why"),why)
            else:
                ids = [i for i in item.get("to") or [] if type(i)==int]
                self.check(f"Record {key}","destination count",len(ids),len({b.support[x["id"]] for x in contributors}))
                for i,x in claimed_launches(self.view["numbers"],ids,group):
                    if x in contributors:
                        targets[b.support[x["id"]]].add(i)
        return targets, named, reasons

    def check_numbers(self, targets, links):
        b = self.b
        hints = {}
        for k,obj in self.view["numbers"].items():
            for vote in obj.get("watch",{}).get("launches",[]):
                hints[vote.get("id")] = int(k)
        used = set()
        # make.write_view omits the watch field from every saved result. watch.watch uses it in memory.
        watched = any("watch" in obj for obj in self.view["numbers"].values())
        for n in b.numbers:
            choices = targets[n]
            n.id = min(choices,default=hints.get(n.ids[0],n.id))
            if len(choices)!=1 or n.id in used:
                self.errors.append(f"{self.at(n)} launches {n.ids} need one distinct number, got {len(choices)} destinations {sorted(choices)}")
            used.add(n.id)
            obj = self.view["numbers"].get(str(n.id))
            if obj is None:
                self.errors.append(f"{self.at(n)} is missing for launch {n.ids[0]}, expected {n.values}")
                continue
            self.check_number(n, obj, links, watched)

    def check_number(self, n, obj, links, watched):
        loc = self.at(n)
        fields = ("runtime","release","label","day","began","settings","program","unit","system","context","draft",
                  "conditions","purpose","prompt","command","session","known","runs","passes","records",
                  "source","notes","answers","words","labels","order","checked","asides","reply_tokens","uncoloured")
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
        expected = file_fields(n,links,"launches" not in obj)
        for k in sorted(file.keys() | expected.keys()):
            self.check(loc,"file "+k,file.get(k,ABSENT),expected.get(k,ABSENT))
        vals = obj.get("values") or {}
        self.check(loc,"measures",sorted(vals),sorted(n.values))
        for m,truth in n.data["values"].items():
            for k in ("v","low","high","how","runs","passes","order","made"):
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
                ids = {b.support[x["id"]].id for x in self.sources[key] if x["id"] in b.support}
                self.check(f"Record {key}","destinations",sorted(item["to"],key=str),sorted(ids,key=str))
        for p,group in self.sources.loose.items():
            ids = {b.support[x["id"]].id for x in group if x["id"] in b.support}
            if ids - named[p]:
                self.errors.append(f"Record {p} expected once in inputs for each missing number {sorted(ids-named[p])}")
            self.check(f"Record {p}","destination count",len(named[p]),len(ids))
            self.check(f"Record {p}","destinations",sorted(named[p]),sorted(ids))
            # A split first/later record is a number receipt as long as
            # either half contributes. Only wholly excluded records have why.
            excluded = {b.sources[p,parts[0]["id"]] for parts in self.sources.groups[p]
                        if not any(x["id"] in b.support for x in parts)}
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
        # Without the list of the records nobody can say which files these are.
        rest = [e for e in left[len(b.left):] if e.get("launches") == 0] if self.receipts is None else self.receipts
        self.check("Page","left out count",len(left),len(b.left)+len(rest))
        base = b.options.get("source_base") or ""
        named = lambda entry: (str(entry.get("source")),str(entry.get("why")))
        for entry,want in zip(sorted(left[len(b.left):],key=named),sorted(rest,key=named)):
            for k in sorted(entry.keys() | want.keys()):
                self.check(f"Left out {want.get('what')}",k,entry.get(k,ABSENT),want.get(k,ABSENT))
            self.check(f"Left out {want.get('what')}","launches",entry.get("launches"),0)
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

    def check_manifest(self,records,inputs):
        b = self.b
        if any(isinstance(r,(dict,tuple)) for r in records):
            expected = {(r["source"],r["record"]) if isinstance(r,dict) else r for r in records}
            seen = {(e["source"],e["record"]):e for e in inputs}
            for entry in records:
                if isinstance(entry,dict):
                    item = seen.get((entry["source"],entry["record"]),{})
                    # Check ordinary launches separately. For duplicates, map supported launch IDs to result IDs.
                    launched = any(isinstance(i,str) for i in entry.get("to") or ())
                    copy = entry.get("went") == "duplicate"
                    for k in () if launched and not copy else ("went","to","why"):
                        if k in entry:
                            # A copy leads to the numbers of the record that it repeats.
                            want = sorted({b.support[i].id for i in entry[k] if i in b.support}) if launched and k == "to" else entry[k]
                            self.check(f"Record {entry['source']} {entry['record']}",k,item.get(k,ABSENT),want)
        else:
            expected,seen = set(records),{e["source"] for e in inputs}
        for key in sorted(expected-set(seen),key=repr):
            self.errors.append(f"Record {key} is missing from inputs")
        for key in sorted(set(seen)-expected,key=repr):
            self.errors.append(f"Input {key} has no record file")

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
        expected = {lid:[n.id] for lid,n in self.b.support.items()}
        expected.update({lid:PRIVATE for (_,lid),reason in self.b.sources.items() if reason==PRIVATE})
        for key,xs in self.b.left.items():
            for x in xs:
                expected[x["id"]] = key[-1]
        for lid in sorted(expected.keys() | where.keys()):
            self.check(f"Launch {lid}","where",where.get(lid,ABSENT),expected.get(lid,ABSENT))

    def map_rows(self):
        b = self.b
        for row in self.view["rows"]:
            key = tuple(row.get(k) for k in AXES[:4])+(row["condition"],)
            if key in self.rows:
                self.errors.append(f"Row {key} occurs twice, expected once")
            self.rows[key] = row
            if key in b.names:
                self.check(place(b.names[key]),"id",row.get("id",ABSENT),b.names[key],"rows")
        self.check("Page","rows in list order",list(self.rows),list(b.rows))

    def check_row_reasons(self, row, rid, cells, field, wanted):
        given = row.get(field,{})
        if not isinstance(given,dict) or (field in row and not given and not wanted):
            self.check(place(rid),field,given,wanted or ABSENT)
            return
        for v in sorted(given.keys() | wanted.keys()):
            loc = place(rid,"/".join(cells),v,"/".join(self.b.measures))
            self.check(loc,field,given.get(v,ABSENT),wanted.get(v,ABSENT))

    def scoped(self,rid,rt,field,given,wanted):
        """Compare every key, including empty branches where none should exist."""
        depth = 3 if field == "refused" else 2
        def visit(got,want,path=()):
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
        fields = {*AXES[:-1], "id", "cells", "day", "coverage"}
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
        for key,cells in b.rows.items():
            row = self.rows.get(key,{})
            rid,actual = b.names[key],row.get("cells",{})
            self.check(place(rid),"runtimes",sorted(actual),sorted(cells))
            if key in replay.days:
                self.check(place(rid,mode=next(iter(replay.by_day[key]))),"newest shared day",row.get("day"),replay.days[key])
            elif row.get("day") is not None:
                self.check(place(rid),"newest shared day",row["day"],None)
            self.check(place(rid),"days",row.get("days",ABSENT),ABSENT)
            self.check(place(rid),"coverage",row.get("coverage",{}),replay.coverage.get(key,{}))
            if b.orders:
                self.row_orders(key, row, cells, page, blocked)
            for rt,ns in cells.items():
                self.check_cell(replay,page,key,rt,ns,actual.get(rt,{}))
        if b.orders:
            self.check_pairs(replay,pairs)

    def row_orders(self, key, row, cells, page, blocked):
        b, rid = self.b, self.b.names[key]
        self.scoped(rid,next(iter(b.catalog["runtimes"]), "*"),"refused",row.get("refused",ABSENT),blocked.get(key,ABSENT))
        given,wanted = row.get("gap",{}),page.gap.get(key,{})
        for choice,v in sorted({(c,v) for g in (given,wanted) for c in g for v in g[c]}):
            got,want = (g.get(choice,{}).get(v,{}) for g in (given,wanted))
            for m in sorted(got.keys() | want.keys()):
                self.check(place(rid,"/".join(cells),v,m),f"gap {choice}",got.get(m,ABSENT),want.get(m,ABSENT),"gap")
        for field, expected in (("open",page.open),("undecided",page.undecided)):
            self.check_row_reasons(row,rid,cells,field,expected.get(key,{}))

    def check_cell(self,replay,page,key,rt,ns,c):
        b, rid = self.b, self.b.names[key]
        self.check(place(rid,rt),"all newest first",c.get("all"),[n.id for n in ordered(ns)])
        self.check(place(rid,rt,"newest"),"history",c.get("history",[]),replay.history[key,rt])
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
                measures = measures_changed(got.get(v,[]),want.get(v,[]))
                self.check(place(rid,rt,v,measures),"best_in "+scope,
                           got.get(v,[]),want.get(v,[] if v in b.views else ABSENT))

    def check_picks(self,replay,page,key,rt,c):
        b, rid = self.b, self.b.names[key]
        reasons = c.get("why",{})
        for v in b.views:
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
            self.check(loc,"beside",c.get("beside",{}).get(v,[]),page.beside[key,v,rt])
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
        for (v,m,a,z),p in pending.items():
            rt = self.view["numbers"].get(str(a),{}).get("runtime","?")
            self.errors.add("pair",f"{place(p.get('row'),rt,v,m,a)} extra or reversed pair with {z}, expected no such pair")

def finding(text):
    """One discrepancy: a whole sentence, and the coordinates that it names alone."""
    result = dict(text=text)
    row = re.match(r"Row (\S+), runtime ",text)
    found = re.match(r"Row .*?, runtime ([^,]+), view ([^,]+), measure ([^,]+), number ",text)
    names = dict(zip(("runtime","view","measure"),found.groups())) if found else {}
    if row:
        names["row"] = row[1]
    result.update((k,names[k]) for k in ("row","view","measure","runtime") if names.get(k,"*") not in ("*","all","?") and "/" not in names[k])
    return result


def faults(launches,lists,view,pairs,inputs,options=None,*,where=None,records=None,today=None):
    """Audit the documents. Records supplies paths, record keys or a reader manifest.
    Set today to a checkout path to ask its renderer, False to skip it, or
    leave it unset to ask only for records from this checkout.
    """
    errors, structure = Findings(), Findings()
    try:
        xs = list(launches)
        check_began(xs,errors)
        b = Evidence(xs,lists,options)
        check_bits(xs,b.files,errors)
        audit = Audit(b,view,errors)
        records = list(records) if records is not None else None
        audit.sources = index(xs,records,inputs)
        audit.receipts = receipts(b,xs,records)
        exclusions = {(r["source"],r["record"]) for r in records or ()
                      if isinstance(r,dict) and r.get("went") == "left-out"}
        # Print replay discrepancies first, so even a truncated report gives
        # the expected value before secondary reference errors.
        audit.display = plain.inspect(xs,b.lists,*audit.reference_docs(pairs),inputs,structure,audit.sources,exclusions)
        audit.catalogs()
        audit.map_rows()
        audit.records(inputs,xs)
        if where is not None:
            audit.destinations(where)
        if records is not None:
            audit.check_manifest(records,inputs)
        audit.cells(pairs)
        root = current.checkout(today,records,inputs) if b.orders else None
        if root is not None:
            structure.extend(current.faults(root,view,pairs,inputs,xs,b.lists))
    except (KeyError,ValueError,TypeError,AttributeError,IndexError,OverflowError,RecursionError) as e:
        errors.append(f"Expected well-formed benchmark documents, found {type(e).__name__} {e}")
    return [finding(text) for text in plain.clean(errors + structure)]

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
            else:
                records = manifest(args.records)
        errors = faults([x for _,x in lines(args.launches)],read(*args.lists),*docs,options,
                        where=where,records=records)
    except (OSError,ValueError,TypeError,AttributeError) as e:
        errors = plain.clean([str(e)])
    report(errors)
    return int(bool(errors))

if __name__ == "__main__":
    sys.exit(main())

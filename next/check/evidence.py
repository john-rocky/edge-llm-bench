"""Reconstruct launch equivalence classes before looking at any cell."""
from collections import Counter, defaultdict
from datetime import datetime, timezone
from decimal import Decimal
import re
from math import isfinite
from statistics import median
from next import read_lists
from .column import column_of, encode, read, catalog, row_name
from .command import one_text
from .identity import Files
from .limits import digit_steps
from . import cautions, own, sets

BASE = ("machine", "processor", "model", "task")
AXES = BASE + ("condition", "runtime")
DEFAULT = {v: dict(id=v, label="Same day" if v == "day" else v.title(), pick="fastest" if v == "fastest" else "newest",
                   apart=["unit", "system"] if v == "day" else [], one_day=v == "day")
           for v in ("newest", "fastest", "day")}
PRIVATE = "Not part of this table"
LABELLED = "bits as labelled, not read from the file"


def metadata(x, lists):
    """Apply explicit release overrides without changing reader evidence."""
    if not x.get("release"):
        x = dict(x, release="not told")
    line = lists.get("releases",{}).get((x.get("runtime"),x.get("release")), {})
    if line:
        x = dict(x, order=line.get("order",x.get("order")),
                 release_day=line.get("day",x.get("release_day")))
    return x

def instant(x):
    if not x.get("start"):
        return float("-inf")
    d = datetime.fromisoformat(x["start"].replace("Z", "+00:00"))
    return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).timestamp()

def positive(v):
    return type(v) in (int, float) and v > 0 and isfinite(v)

def present(value):
    # False and zero are observations too.
    return value is not None and value != "" and value != [] and value != {}

def printed(value):
    return float(format(value, ".7g")) if type(value) in (int,float) else value

def endpoint(value, key):
    if key == "v" or value.get("how") != "estimate":
        return value["v"]
    return value.get(key)


def readings(p, measures):
    data = {m:v for m,v in (p.get("values") or {}).items() if isinstance(v,dict) and positive(v.get("v"))}
    for m in {"decode_tps","prefill_tps"} & data.keys():
        if data[m].get("how") == "estimate":
            for key in ("low","high"):
                if data[m].get(key) is not None and data[m][key] <= 0:
                    data[m] = dict(data[m], **{key:None})
    n, delay, rate = p.get("reply_tokens"), data.get("ttft_ms"), data.get("decode_tps")
    if "total_ms" not in data and n and delay and (rate or n == 1):
        rate = rate if n != 1 else {"v": 1}
        def total(d, r):
            dt, speed = endpoint(delay, d), endpoint(rate, r)
            if dt is None or not speed:
                return None
            return dt + (n-1) / speed * 1000
        kinds = {v.get("how") for v in (delay,rate)}
        how = "estimate" if "estimate" in kinds else "outside" if "outside" in kinds else "timed"
        data["total_ms"] = dict(v=total("v","v"), low=total("low","high"), high=total("high","low"), how=how)
    return data if measures is None else {m:v for m,v in data.items() if m in measures}

def middle(values):
    return None if None in values else median(values)


def summarize(groups, how, memory):
    """Keep launch votes separate from the runs used to test an order."""
    passes = [v for group in groups for v in group]
    votes = [median(v["v"] for v in group) for group in groups]
    value = dict(v=median([v["v"] for v in passes] if memory else votes),
                 how=how, runs=len(groups), passes=len(passes), low=min(votes), high=max(votes))
    # With a single start the passes themselves are the runs.
    runs = groups if len(groups) > 1 else [[v] for v in passes]
    if how == "estimate":
        limits = []
        for end, extreme in (("low", min), ("high", max)):
            # An end of the number is made as the number is: the middle of each start, then the middle of these.
            value[end] = middle([endpoint(v, end) for v in passes] if memory else [middle([endpoint(v, end) for v in group]) for group in groups])
            votes_at_end = [middle([endpoint(v, end) for v in run]) for run in runs]
            limits.append(None if None in votes_at_end else extreme(votes_at_end))
        shown = [median(v["v"] for v in run) for run in runs]
    else:
        def clock(group):
            return median(v.get("order", v["v"]) for v in group)
        shown = [clock(run) for run in runs]
        limits = min(shown), max(shown)
        if any("order" in v for v in passes):
            value["order"] = dict(v=median(map(clock, groups)), low=limits[0], high=limits[1])
    return value, (*limits, min(shown), max(shown))


def aggregate(xs, samples):
    pools, tokens = defaultdict(list), defaultdict(list)
    kinds = defaultdict(set)
    launches = []
    for x, passes in zip(xs, samples):
        votes = defaultdict(list)
        for p, readings_by_measure in passes:
            for k in ("prompt_tokens", "reply_tokens"):
                if p.get(k) is not None:
                    tokens[k].append(p[k])
            for m, v in readings_by_measure.items():
                how = v.get("how", "timed")
                kinds[m].add(how)
                votes[m, how == "outside"].append(v)
        timed = {}
        for (m,outside), vs in votes.items():
            pools[m,outside].append(vs)
            times = [v["v"] for v in vs if v.get("how", "timed") == "timed"]
            if times:
                timed[m] = median(times)
        launches.append(dict(id=x["id"], start=x.get("start"), values=timed))
    values, ranges = {}, {}
    for m, methods in kinds.items():
        outside = "outside" in methods and "timed" not in methods
        how = "outside" if outside else "estimate" if "estimate" in methods else "timed"
        memory = m in ("memory_mb", "memory_steady_mb")
        values[m], ranges[m] = summarize(pools[m,outside], how, memory)
    watch = dict(launches=launches, order=xs[0].get("order"), way={}, out={})
    if values.get("prefill_tps", {}).get("how") == "estimate":
        for launch, sample in zip(launches, samples):
            vote = launch["values"]
            engines = [data.get("prefill_tps", {}).get("engine") for _, data in sample]
            if engines and all(positive(speed) for speed in engines):
                vote["prefill_tps"] = median(engines)
            else:
                vote.pop("prefill_tps", None)
        if any("prefill_tps" in launch["values"] for launch in launches):
            watch["own"] = ["prefill_tps"]
    for k in ("prompt_tokens","reply_tokens"):
        watch[k] = median(tokens[k]) if tokens[k] else None
    if all(x.get("builds") for x in xs):
        watch["builds"] = sorted({s for x in xs for s in x["builds"]})
    ways = defaultdict(set)
    for x in xs:
        for name,text in (x.get("way") or {}).items():
            ways[name].add(text)
        for name,sentence in (x.get("out") or {}).items():
            watch["out"].setdefault(name,sentence)
        if x.get("doubt"):
            watch.setdefault("doubt",x["doubt"])
        for k in ("guest","refused","lab","false_stamp"):
            if x.get(k):
                watch[k] = True
    watch["way"] = {k:" and ".join(sorted(v)) for k,v in ways.items()}
    return values, watch, ranges


def shortfall(need, runs, passes):
    if runs < need.get("launches",0):
        return f"{runs} of {need['launches']} runs"
    if passes < need.get("passes",0):
        return f"{passes} of {need['passes']} passes"


def mixture(text, width):
    """Every width of a file in whole percents, once a tenth of its weights is narrower than its row says."""
    parts = {}
    for piece in (text or "").split(","):
        found = re.match(r"\s*(\d+) bit (\d+(?:\.\d+)?)",piece,re.ASCII)
        if found:
            parts[int(found[1])] = Decimal(found[2])
    narrower = sum(v for bits,v in parts.items() if str(width).isdigit() and bits < int(width))
    if narrower*10 < 1:
        return None
    def percent(v):
        near = int(v*100 + Decimal("0.5"))
        if near == 0:
            return "<1"
        return min(near,9) if v*10 < 1 else near
    return ", ".join(f"{percent(parts[bits])}% {bits} bit" for bits in sorted(parts))


def width_labels(xs):
    """When any launch derives its bit width from a label, return all distinct labels in start order. Otherwise return None."""
    if not any(x.get("bits_told") is True for x in xs):
        return None
    starts = sorted(xs, key=lambda x:(instant(x),x["id"]))
    return list(dict.fromkeys(x["bits_label"] for x in starts if x.get("bits_label")))


def helper(draft):
    return " ".join(["draft model",*filter(None,[draft.get("name")])])


def clock_word(value, high):
    if value["how"] == "outside":
        return "another clock"
    if high and value["v"] == value.get("high") and (value.get("low") or 0) <= 0:
        return "estimate, or less"
    if not high and value["v"] == value.get("low") and value.get("high") is None:
        return "estimate, or more"
    return "estimate"


def number_words(book,n):
    words = [n.apart, not n.tier[0] and "not a release", n.short, not n.tier[2] and "file not public",
             n.mixed, n.labels is not None and LABELLED,
             {None:"answers not checked", False:"answers failed the check"}.get(n.ok)]
    n.clocks = {m:clock_word(n.values[m],line.get("better") == "high")
                for m,line in book.measures.items()
                if m in n.values and n.values[m]["how"] in ("estimate","outside")}
    words.extend(book.measures[m]["label"]+": "+text for m,text in n.clocks.items())
    words.extend(book.measures[m]["label"]+": "+n.incomplete[m] for m in book.measures
                 if m in n.incomplete and n.incomplete[m] != n.short)
    words.extend(book.aside_text(k) for k in n.asides)
    if n.x.get("draft"):
        words.append(helper(n.x["draft"]))
    if n.ctx is None:
        words.append("context not recorded")
    return [w for w in words if w]


def tie(x,xs):
    return (-int((x.get("day") or "0").replace("-", "")), -max(map(instant,xs)), x.get("set") or "",
            (x.get("file") or {}).get("mark") or "",
            x.get("release") or "", x.get("program") or "", encode(x.get("settings")), min(a["id"] for a in xs))

def release(x):
    date = x.get("release_day") or x["day"]
    return (x.get("order") is not None,x.get("order") or [],"" if x.get("order") is not None else date)

def release_group(lists, x):
    program = x.get("program")
    separate = lists.get("runtimes", {}).get(x["runtime"], {}).get("counted_apart", ())
    return (0, program) if program in separate else (1, "")


class Number:
    def __init__(self, book, group):
        xs, samples = zip(*group)
        self.x = x = xs[0]
        self.rt, self.mark, self.day = x["runtime"], book.files.group(x["file"]), x["day"]
        self.col = column_of(book.lists, x.get("conditions") or {}, self.rt, x["machine"])
        self.row = tuple(x[k] for k in BASE) + (self.col.id,)
        draft = x.get("draft")
        variant_draft = (book.files.variant(draft),draft.get("mode"),draft.get("most")) if draft else None
        self.variant = (x.get("release"), x.get("program"), book.files.variant(x["file"]), variant_draft)
        self.settings = {k:encode(v) for k,v in (x.get("settings") or {}).items()}
        self.tie, self.release = tie(x,xs), release(x)
        self.series = release_group(book.lists, x)
        self.apart = x.get("apart")
        self.values, watch, self.ranges = aggregate(xs, samples)
        self.starts = [(instant(a),a["id"]) for a in xs]
        self.entries, self.order_facts = own.collect(xs)
        self.prompt = watch["prompt_tokens"]
        self.drawn = any(a.get("drawn") for a in xs)
        self.empty = any(a.get("empty_context") for a in xs)
        self.repairs = {a["before_repair"] for a in xs if a.get("before_repair")}
        self.first = {k:v for a in xs for k,v in (a.get("first_token") or {}).items() if v}
        self.bounds = defaultdict(list)
        self.reply = watch["reply_tokens"]
        self.ctx = x.get("context")
        machine = book.lines("machines").get(x["machine"], {})
        limits = machine.get("complete", {})
        need = limits.get(x["processor"], limits.get("*", {}))
        self.runs = sets.Runs(machine,need,xs,samples,self.starts)
        passes = sum(map(len, samples))
        self.short = shortfall(need, len(xs), passes)
        self.incomplete = {}
        for m,v in self.values.items():
            warning = shortfall(need,v["runs"],v["passes"])
            if warning:
                self.incomplete[m] = warning
        watch["complete"] = {m:m not in self.incomplete for m in self.values}
        self.tier = (self.release[0], not self.short, x["file"].get("public") is not False)
        answer = book.lines("answers").get(self.mark, {})
        self.ok = answer.get("ok")
        known = {}
        for a in xs:
            for k,v in (a.get("known") or {}).items():
                known[k] = max(v, known.get(k, "record"), key=lambda s: {"record":0,"list":1,"asked":2,"name":3}.get(s,0))
        self.paths = [p for a in xs for p in a["source"]]
        record_count = sum(len(a.get("records") or a["source"]) for a in xs)
        self.ids = [a["id"] for a in xs]
        self.notes = list(dict.fromkeys(t for a in xs for t in a.get("notes") or []))
        invalid = Counter(m for sample in samples for p,_ in sample
                          for m,v in (p.get("values") or {}).items()
                          if not isinstance(v,dict) or not positive(v.get("v")))
        for m,line in book.measures.items():
            if invalid[m]:
                note = f"{line['label']}: no usable value in {invalid[m]} of {passes} passes"
                if note not in self.notes:
                    self.notes.append(note)
        words = {w for a in xs for w in a.get("asides") or []}
        self.asides = book.aside_order(words)
        self.wrong = {m for w in self.asides if book.aside(w).get("wrong")
                      for m in book.aside(w).get("measures", self.values)}
        self.unusable = self.wrong | {m for w in self.asides if book.aside(w).get("compare") is False
                                      for m in book.aside(w).get("measures", self.values)}
        self.mixed = mixture(x["file"].get("mix"), (x.get("conditions") or {}).get("bits"))
        self.labels = width_labels(xs)
        self.words = number_words(book,self)
        self.data = {k:x[k] for k in ("runtime","release","day","settings","program","unit","system","context",
                                       "draft","conditions","purpose","prompt","command") if k in x}
        # Older launches may have a start without supplying a reader date.
        self.data["began"] = next((a["began"] for a in xs if a.get("began")), None)
        self.data["file"] = {k:v for k,v in dict(x["file"], mark=self.mark).items() if present(v)}
        label = book.short_name(self.rt,x)
        if label:
            self.data["label"] = label
        if x.get("command"):
            self.data["command"] = one_text(x["command"])
        text = (answer.get("text") or ("checked" if self.ok else "failed the check")) if answer else None
        # The replay works on self.values. Only the published copy loses precision.
        display = {m:{k:(v if k in ("runs","passes") else printed(v)) for k,v in value.items()}
                   for m,value in self.values.items()}
        for value in display.values():
            if "order" in value:
                value["order"] = {k:printed(v) for k,v in value["order"].items()}
        self.data.update(session=x.get("set"), known={k:v for k,v in known.items() if v=="name"},
                         runs=len(xs), passes=passes, records=record_count,
                         source=(book.options.get("source_base") or "")+self.paths[0], notes=self.notes, words=self.words, asides=list(self.asides), watch=watch, values=display, reply_tokens=printed(self.reply),
                         complete=not self.short, launches=self.ids, answers=text, labels=self.labels)
        self.data = {k:v for k,v in self.data.items() if present(v)}
        self.data["order"] = x.get("order")
        if self.ok is not None:
            self.data["checked"] = self.ok

    @property
    def display_date(self):
        return self.data.get("began", self.day)

    def field(self, k):
        conditions = self.x.get("conditions") or {}
        if k in ("purpose","prompt","details","command","notes","way","builds","out","guest","refused","lab","watch"):
            return encode(conditions.get(k))
        return encode(self.x.get(k, conditions.get(k, (self.x.get("settings") or {}).get(k))))

def ordered(ns):
    by_release = sorted(sorted(ns, key=lambda n:n.tie), key=lambda n:n.release, reverse=True)
    return sorted(by_release, key=lambda n:n.series)

class Evidence:
    def lines(self, name):
        return self.lists.get(name, {})

    def short_name(self, rt, x):
        """The label of a release's line. The text of the line can end in the build, which a launch says in its settings."""
        wanted = rt, read_lists.release_text(x.get("release")), (x.get("settings") or {}).get("build")
        if wanted not in self.short_names:
            self.short_names[wanted] = next((line["label"] for (who,text),line in self.lines("releases").items() if who == rt
                                             and line.get("label") and (rt,*read_lists.release_of(self.lists,rt,text)) == wanted), None)
        return self.short_names[wanted]

    def aside(self, word):
        if word not in self.aside_cache:
            self.aside_cache[word] = read_lists.aside_of(self.lists, word) or {}
        return self.aside_cache[word]

    def aside_text(self, word):
        line = self.aside(word)
        return word if "*" in line.get("id","") else line.get("label", word)

    def aside_order(self, words):
        def position(word):
            return self.aside_rank.get(self.aside(word).get("id"), len(self.aside_rank)), word
        return sorted(words, key=position)

    def __init__(self, launches, lists, options=None):
        self.lists, self.short_names = read(lists), {}
        self.aside_cache = {}
        cautions.validate(self.lines("cautions"))
        self.aside_rank = {k:i for i,k in enumerate(self.lines("asides"))}
        self.kept = {}
        launches = list(launches)
        self.allowance_lines = defaultdict(list)
        for line in self.lines("allowances").values():
            self.allowance_lines[line["fact"]].append(line)
        self.width_cache, self.allowance_cache = {}, {}
        self.options = {k:v["value"] for k,v in self.lines("options").items()} | (options or {})
        self.files = Files(self.lists, (x for x in launches if self.options.get("inside") or
                           self.lines("machines").get(x.get("machine"),{}).get("public") is not False))
        self.views = {k:{**DEFAULT.get(k, {}), **v} for k,v in (self.lines("views") or DEFAULT).items()}
        self.sources, self.support, self.broken, self.left = {}, {}, {}, {}
        groups, sequence_only = self.group_launches(launches)
        self.make_numbers(groups, sequence_only)
        self.build_catalog()
        self.build_rows()
        self.attach_bounds(launches)

    def samples(self, x):
        reason = x.get("broken") or next(("The record does not say its "+k for k in
                 (*BASE,"runtime","file","day","passes") if x.get(k) in (None,"")), None)
        ps = x.get("passes") or []
        samples = [(p, readings(p,self.lists.get("measures"))) for p in ps if p.get("counts") is True]
        if not reason and not any(v for _,v in samples):
            if not ps:
                reason = "No pass on record"
            elif not samples:
                reason = "No pass of it counts: " + (ps[0].get("why") or "no counted value")
            else:
                reason = "No pass of it has a usable value"
        return samples, reason

    def exclude(self, x, base, rt, reason):
        col = column_of(self.lists, x.get("conditions") or {}, rt, base[0])
        key = (base+(col.id,), rt)
        stamp = tie(x,[x])
        if key not in self.broken or stamp < self.broken[key][0]:
            self.broken[key] = stamp,reason
        self.left.setdefault((*base,rt,x.get("set"),x.get("release"),reason), []).append(x)

    def group_launches(self, launches):
        groups, seen, newest_kind, measures = defaultdict(list), set(), {}, set()
        sequence_only = []
        self.kinds = {k:v.get("kind") for k,v in self.lines("machines").items()}
        for x in sorted(launches, key=lambda a:(a.get("day") or "", instant(a), a["id"])):
            x = metadata(x,self.lists)
            lid, rt = x["id"], x.get("runtime") or None
            if lid in seen or not x.get("source"):
                raise ValueError(f"Expected a distinct launch with sources, got {lid}")
            seen.add(lid)
            base = tuple(x.get(k) or None for k in BASE)
            private = self.lines("machines").get(base[0], {}).get("public") is False and not self.options.get("inside")
            if not private and base[0] not in self.lines("machines") and x.get("kind"):
                stamp = tie(x,[x])
                if base[0] not in newest_kind or stamp < newest_kind[base[0]]:
                    newest_kind[base[0]] = stamp
                    self.kinds[base[0]] = x["kind"]
            samples, reason = self.samples(x)
            for path in x["source"]:
                if (path,lid) in self.sources and not x.get("records"):
                    raise ValueError(f"Expected one launch for {path}, repeated in {lid}")
                self.sources[path,lid] = PRIVATE if private else reason
            if private:
                continue
            if reason:
                self.exclude(x, base, rt, reason)
                if x.get("in_sequence") is True:
                    sequence_only.append((x, instant(x)))
                continue
            # Use full conditions before projecting onto columns, including facts marked apart=false.
            key = (*base, rt, self.files.group(x["file"]), encode([x.get(k) for k in
                   ("unit","system","conditions","context","program","release","draft","settings","set","apart")]))
            groups[key].append((x,samples))
            if x.get("apart"):
                self.kept.setdefault((*base,rt,x.get("set"),x.get("release"),x["apart"]), []).append(x)
            if "measures" not in self.lists:
                measures.update(m for _,values in samples for m in values)
        self.measures = self.lists.get("measures",{m:dict(id=m,label=m) for m in sorted(measures)})
        return groups, sequence_only

    def make_numbers(self, groups, sequence_only):
        self.numbers = []
        for group in groups.values():
            marks = {x["program_mark"] for x,_ in group if x.get("program_mark")}
            if len(marks) < 2:
                self.numbers.append(Number(self,group))
            else:
                parts = defaultdict(list)
                for x,samples in group:
                    parts[x.get("program_mark") or None].append((x,samples))
                self.numbers.extend(Number(self,g) for g in parts.values())
        sets.find_turns(self.numbers, sequence_only, self.files)

    def build_catalog(self):
        self.catalog = {k:dict(self.lines(k)) for k in ("machines","processors","models","tasks","runtimes","measures")}
        if not self.options.get("inside"):
            self.catalog["machines"] = {k:v for k,v in self.catalog["machines"].items() if v.get("public") is not False}
        self.catalog.update(conditions=catalog(self.lists, self.numbers), views=self.views)
        extra = defaultdict(dict)
        for n in self.numbers:
            self.support.update(dict.fromkeys(n.ids,n))
            for field,v in [*zip(BASE,n.row), ("runtime",n.rt), *(("measure",m) for m in n.values)]:
                extra[field+"s"][v] = dict(id=v,label=v)
        for key in self.left:
            for axis,v in zip((*BASE,"runtime"),key):
                if v is not None:
                    extra[axis+"s"][v] = dict(id=v,label=v)
        for name, items in extra.items():
            for k in sorted(items):
                self.catalog[name].setdefault(k, items[k])
        for machine,line in self.catalog["machines"].items():
            if machine not in self.lines("machines") and self.kinds.get(machine):
                line["kind"] = self.kinds[machine]
        self.ranks = {k[:-1]:{v:i for i,v in enumerate(entries)} for k,entries in self.catalog.items()}
        self.measures = self.catalog["measures"]
        for measure in self.measures.values():
            digit_steps(measure)

    def build_rows(self):
        self.numbers.sort(key=lambda n:(self.rank((*n.row,n.rt)),n.tie))
        self.rows, self.names, self.other = {}, {}, defaultdict(dict)
        active = defaultdict(set)
        for i,n in enumerate(self.numbers, 1):
            n.id = i
            self.rows.setdefault(n.row, {}).setdefault(n.rt, []).append(n)
            self.names[n.row] = row_name(n.row,n.col)
            if n.apart:
                continue
            active[n.row[:2]].add(n.rt)
            self.other[n.row[:4],n.rt][n.col.id] = n.col.label
        fallen = defaultdict(set)       # runtimes whose launches of exactly this row are all broken
        for row,rt in self.broken:
            fallen[row].add(rt)
        for row,cells in self.rows.items():
            for rt in sorted((active[row[:2]] | fallen[row]) - {None}, key=self.ranks["runtime"].get):
                cells.setdefault(rt, [])
        def left_rank(key):
            axes = tuple((self.ranks[k].get(v,len(self.ranks[k])), v or "")
                         for k,v in zip((*BASE,"runtime"),key))
            return (axes, *(v or "" for v in key[5:]))
        self.left = {key:self.left[key] for key in sorted(self.left,key=left_rank)}
        self.kept = {key:self.kept[key] for key in sorted(self.kept,key=left_rank)}

    def attach_bounds(self, launches):
        # Record ids are local to their folder. Only a list name links a
        # launch to a bound, including launches pooled into the same number.
        named = defaultdict(set)
        for x in launches:
            if x.get("known_as") and x["id"] in self.support:
                named[x["known_as"]].add(self.support[x["id"]])
        for i,line in enumerate(self.lines("bounds").values()):
            for n in named.get(line["launch"], ()):
                if line["measure"] in n.values:
                    n.bounds[line["measure"],line.get("for","best")].append((i,line))

    def rank(self, coords):
        return tuple(self.ranks[k].get(v, len(self.ranks[k])) for k,v in zip(AXES,coords))

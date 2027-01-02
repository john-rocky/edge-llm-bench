"""Reconstruct launch equivalence classes before looking at any cell."""
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from math import isfinite
from decimal import Decimal
import json
from pathlib import Path
import re
from statistics import median
from next import read_lists
from .column import column_of, encode, read, catalog, row_name
from .command import one_text
from .identity import Files
from .limits import digit_steps
from .readings import positive, present, printed, readings, summarize, package_names, release_line, release_text
from . import cautions, own, sets
from .words import CIRCLES, GARBLED, UNCOMPARED, another_length, clock_words, uncoloured, unfinished

LIMITS = json.loads((Path(__file__).resolve().parents[1] / "lists/launch_limits.json").read_text(encoding="utf-8"))
START = LIMITS["start"]
MEASURES = LIMITS["measures"]
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
BASE = ("machine", "processor", "model", "task")
AXES = BASE + ("condition", "runtime")
PROMPT_MEASURES = ("ttft_ms", "prefill_tps")
DEFAULT = {v: dict(id=v, label="Same day" if v == "day" else v.title(), pick="fastest" if v == "fastest" else "newest",
                   apart=["unit", "system"] if v == "day" else [], one_day=v == "day")
           for v in ("newest", "fastest", "day")}
PRIVATE = "Not part of this table"
LABELLED = "bits as labelled, not read from the file"


def metadata(x, lists):
    """Apply explicit release overrides without changing reader evidence."""
    if (name := x.get("processor")) and name != (key := "-".join(name.split())):
        x = dict(x, processor=key)
    if not x.get("release"):
        x = dict(x, release="not told")
    line = release_line(lists, x.get("runtime"), x["release"])
    if line:
        pinned = x.get("program") == "mlx-swift" and x.get("commits")
        x = dict(x, order=line.get("order",x.get("order")),
                 release_day=x.get("release_day") if pinned else line.get("day",x.get("release_day")))
    return x


def release_build(lists, rt, text):
    """Some release labels include the build that a launch gives separately."""
    runtimes = lists.get("runtimes", {})
    runtime = runtimes.get(rt, {})
    if "runtime" in runtime:
        if not runtime.get("optional"):
            rt = runtime["runtime"]
        row = release_line(lists,rt,text)
        if row.get("order"):
            text = row.get("label",text)
    for rule in runtimes.get(rt, {}).get("release_texts", ()):
        if match := re.fullmatch(rule["names"], text):
            return release_text(match[1]), rule["build"]
    return release_text(text), None


def listed_packages(lists, x):
    found = x.get("packages")
    if not isinstance(found,dict):
        return {}
    runtimes = lists.get("runtimes", {})
    program = x.get("program")
    entry = runtimes.get(program, {})
    if entry.get("runtime") != x["runtime"]:
        entry = runtimes.get(x["runtime"], {})
    names = package_names(entry)
    if entry.get("counted_apart") and (program not in names or program not in entry["counted_apart"]):
        return {}
    return {name:found[name] for name in names if name in found}


@lru_cache(maxsize=4096)
def local_time(text):
    """Read the device clock before converting to an instant, including on Python 3.9."""
    try:
        week = re.match(r"^(\d{4})-?W(\d\d)(?:-?(\d))?", text)
        if week:
            day = datetime.fromisocalendar(int(week[1]), int(week[2]), int(week[3] or 1))
            text = day.date().isoformat() + text[week.end():]
        text = re.sub(r"^(\d{4})(\d\d)(\d\d)", r"\1-\2-\3", text)
        text = re.sub("[Zz]$", "+00:00", text)
        text = re.sub(r"([ Tt])(\d\d)(\d\d)(\d\d)?", lambda m:
                      m[1]+m[2]+":"+m[3]+(":"+m[4] if m[4] else ""), text)
        if len(text) > 10:
            text = re.sub(r"([+-]\d\d)$", r"\1:00", text)
            text = re.sub(r"([+-]\d\d)(\d\d)$", r"\1:\2", text)
        text = re.sub(r"[.,](\d+)", lambda m: "." + m[1][:6].ljust(6, "0"), text)
        return datetime.fromisoformat(text)
    except (ValueError, OverflowError):
        return None


def instant(x):
    # Subtraction retains microseconds even when converting to UTC would overflow.
    d = local_time(x["start"]) if x.get("start") else None
    if d is None: return sets.NO_START
    return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)) - EPOCH


def narrow(v):
    """An estimate whose two known ends lie at most 5 percent apart stands for its launch."""
    return positive(v.get("low")) and positive(v.get("high")) and v["low"] <= v["v"] <= v["high"] <= v["low"] * 1.05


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
            elif m.endswith("_tps") and not outside and all(narrow(v) for v in vs):
                timed[m] = median(v["v"] for v in vs)
        launches.append(dict(id=x["id"], start=x.get("start"), values=timed))
    values, ranges = {}, {}
    for m, methods in kinds.items():
        outside = "outside" in methods and "timed" not in methods
        how = "outside" if outside else "estimate" if "estimate" in methods else "timed"
        memory = m in ("memory_mb", "memory_steady_mb")
        values[m], ranges[m] = summarize(pools[m,outside], how, memory)
        if any(v.get("made") for votes in pools[m,outside] for v in votes):
            values[m]["made"] = True
    return values, watch_of(xs, samples, values, launches, tokens), ranges


def watch_of(xs, samples, values, launches, tokens):
    watch = dict(launches=launches, order=xs[0].get("order"), way={}, out={})
    if values.get("prefill_tps", {}).get("how") == "estimate":
        votes = [launch["values"] for launch in launches]
        clocks = [[data.get("prefill_tps", {}).get("engine") for _, data in sample] for sample in samples]
        engines = [median(speeds) if speeds and all(positive(speed) for speed in speeds) else None for speeds in clocks]
        if any(engines):
            watch["own"] = ["prefill_tps"]
        # Without an engine clock the speeds up to the first token stand together or not at all, and each pass must be timed or nearly so.
        told = [data["prefill_tps"] for sample in samples for _, data in sample if "prefill_tps" in data]
        if any(engines) or not all("prefill_tps" in vote for vote in votes) or not all(v.get("how", "timed") == "timed" or narrow(v) for v in told):
            for vote, speed in zip(votes, engines):
                vote.pop("prefill_tps", None)
                if speed:
                    vote["prefill_tps"] = speed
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
        for k in ("guest","refused","lab","false_stamp","paused"):
            if x.get(k):
                watch[k] = True
    watch["way"] = {k:" and ".join(sorted(v)) for k,v in ways.items()}
    return watch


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


def number_words(book,n):
    words = [n.apart, not n.tier[0] and "not a release", n.short, not n.tier[2] and "file not public",
             n.mixed, n.labels is not None and LABELLED,
             {None:"answers not checked", False:"answers failed the check"}.get(n.ok), n.uncompared and UNCOMPARED]
    words.extend(n.measure_label(book.measures[m])+": "+text for m,items in n.clocks.items() for text in items)
    words.extend(n.measure_label(book.measures[m])+": "+n.incomplete[m] for m in book.measures
                 if m in n.incomplete and n.incomplete[m] != n.short)
    words.extend(n.companions)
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
        settings = x.get("settings") or {}
        # The Android companion version belongs to the release.
        if x.get("program") == "ortgenai_run" and re.fullmatch(r"ort\d+\.\d+\.\d+", str(settings.get("build"))):
            settings = {k:v for k,v in settings.items() if k != "build"}
        self.settings = {k:encode(v) for k,v in settings.items()}
        self.tie, self.release = tie(x,xs), release(x)
        self.series = release_group(book.lists, x)
        self.apart = x.get("apart")
        self.unfinished = unfinished(samples)
        if self.unfinished:
            samples = [[(p, {m:v for m,v in data.items() if m != "total_ms"}) for p,data in group] for group in samples]
        self.values, watch, self.ranges = aggregate(xs, samples)
        length = another_length(watch["reply_tokens"], book.lines("tasks").get(x["task"], {}).get("tokens"))
        self.clocks = clock_words(book, self.values, self.unfinished, length)
        self.starts = [(instant(a),a["id"]) for a in xs]
        self.entries, self.order_facts = own.collect(xs)
        self.prompt = watch["prompt_tokens"]
        self.alone = all(a.get("alone") for a in xs)
        self.drawn = any(a.get("drawn") for a in xs)
        self.empty = any(a.get("empty_context") for a in xs)
        self.repairs = {a["before_repair"] for a in xs if a.get("before_repair")}
        self.first = {k:v for a in xs for k,v in (a.get("first_token") or {}).items() if v}
        prompts = [p for group in samples for p,_ in group if any(m in (p.get("values") or {}) for m in PROMPT_MEASURES)]
        self.first_text = bool(prompts) and all(p.get("first_text") for p in prompts)
        self.bounds = defaultdict(list)
        self.reply = watch["reply_tokens"]
        self.ctx = x.get("context")
        self.describe(book, xs, samples, watch)
        if self.first_text:
            self.data["first_text"] = True

    def measure_label(self, line):
        if self.first_text and (label := line.get("first_text", {}).get("label")):
            return label
        return line["label"]

    def describe(self, book, xs, samples, watch):
        x = self.x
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
        self.uncompared = self.ok is True and answer.get("uncompared") is True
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
        self.publish(book, xs, watch, answer, known, record_count, passes)

    def publish(self, book, xs, watch, answer, known, record_count, passes):
        x = self.x
        words = {w for a in xs for w in a.get("asides") or []}
        if not book.orders:
            words |= {w for fact, w in (("circles", CIRCLES), ("garbled", GARBLED)) if self.order_facts.get(fact)}
        self.asides = book.aside_order(words)
        self.wrong = {m for w in self.asides if book.aside(w).get("wrong")
                      for m in book.aside(w).get("measures", self.values)}
        self.unusable = self.wrong | {m for w in self.asides if book.aside(w).get("compare") is False
                                      for m in book.aside(w).get("measures", self.values)}
        self.mixed = mixture(x["file"].get("mix"), (x.get("conditions") or {}).get("bits"))
        self.labels = width_labels(xs)
        packages = listed_packages(book.lists, x)
        self.companions = [f"with {p} {v}" for p,v in list(packages.items())[1:]]
        words = number_words(book,self)
        self.words = [w for w in words if w not in self.companions]
        self.data = {k:x[k] for k in ("runtime","release","day","settings","program","unit","system","context",
                                       "draft","conditions","purpose","prompt","command") if k in x}
        # Older launches may have a start without supplying a reader date.
        self.data["began"] = next((a["began"] for a in xs if a.get("began")), None)
        self.data["file"] = {k:v for k,v in dict(x["file"], mark=self.mark).items() if present(v)}
        # A newer launch may lack a link. Use the last one recorded in the set.
        for a in reversed(xs):
            if a["file"].get("link"):
                self.data["file"]["link"] = a["file"]["link"]
                break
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
            value.pop("no_engine", None)       # used to judge the order, never printed
            if "order" in value:
                value["order"] = {k:printed(v) for k,v in value["order"].items()}
        self.data.update(packages=packages, session=x.get("set"), known={k:v for k,v in known.items() if v=="name"},
                         runs=len(xs), passes=passes, records=record_count,
                         source=(book.options.get("source_base") or "")+self.paths[0], notes=self.notes, words=words, asides=list(self.asides), watch=watch, values=display, reply_tokens=printed(self.reply),
                         complete=not self.short, launches=self.ids, answers=text, labels=self.labels)
        self.data["uncoloured"] = uncoloured(book, self)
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
        return self.answers if name == "answers" else self.lists.get(name, {})

    def short_name(self, rt, x):
        """The label of a release's line. The text of the line can end in the build, which a launch says in its settings."""
        wanted = rt, release_text(x.get("release")), (x.get("settings") or {}).get("build")
        if wanted not in self.short_names:
            self.short_names[wanted] = next((line["label"] for (who,text),line in self.lines("releases").items() if who == rt
                                             and line.get("label") and (rt,*release_build(self.lists,rt,text)) == wanted), None)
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

    def __init__(self, launches, lists, options=None, *, made_at=None, verify=None):
        self.lists, self.short_names = read(lists), {}
        self.aside_cache, self.answers = {}, read_lists.answers(self.lists)
        cautions.validate(self.lines("cautions"))
        self.aside_rank = {k:i for i,k in enumerate(self.lines("asides"))}
        self.kept = {}
        launches = list(launches)
        self.allowance_lines = defaultdict(list)
        for line in self.lines("allowances").values():
            self.allowance_lines[line["fact"]].append(line)
        self.width_cache, self.allowance_cache = {}, {}
        self.options = {k:v["value"] for k,v in self.lines("options").items()} | (options or {})
        at = self.options.get("at", made_at)
        self.last_start = instant({"start": at}) + timedelta(hours=START["hours_ahead"]) if at else timedelta.max
        self.orders = self.options.get("orders", True)
        self.files = Files(self.lists, (x for x in launches if self.options.get("inside") or
                           self.lines("machines").get(x.get("machine"),{}).get("public") is not False))
        self.views = {k:{**DEFAULT.get(k, {}), **v} for k,v in (self.lines("views") or DEFAULT).items()}
        self.sources, self.support, self.broken, self.left = {}, {}, {}, {}
        groups, sequence_only, memory = self.group_launches(launches)
        parts = list(self.separate_builds(groups))
        if verify:
            verify(self, list(self.separate_builds(memory)))
        self.numbers = [Number(self,group) for group in parts if self.options.get("inside") or
                        self.lines("machines").get(group[0][0]["machine"], {}).get("public") is not False]
        sets.find_turns(self.numbers, sequence_only, self.files)
        self.build_catalog()
        self.build_rows()
        if self.orders:
            self.attach_bounds(launches)

    def start_reason(self, x):
        text = x.get("recorded_start", x.get("start"))
        when = local_time(text) if text else None
        if when is None: return
        if when.year < START["first_year"]:
            return START["early"]
        if not when.tzinfo:
            # At UTC+14 a bare wall time has its earliest possible instant.
            offset = 0 if text.endswith(("Z", "z")) else 14
            when = when.replace(tzinfo=timezone(timedelta(hours=offset)))
        if when - EPOCH > self.last_start:
            return START["late"]

    def samples(self, x):
        # Reconstruct these omissions without relying on the reader's verdict.
        if reason := self.start_reason(x):
            return [], reason
        for p in x.get("passes") or ():
            if p.get("counts") is not True:
                continue
            if positive(p.get("ttft_s")) and not isfinite(1000 * float(p["ttft_s"])):
                return [], LIMITS["overflow"]
            values = p.get("values") or {}
            for name, bounds in MEASURES.items():
                reading = values.get(name) or {}
                for value in (p.get("reported", {}).get(name), reading.get("v"), reading.get("order")):
                    if positive(value) and not bounds.get("minimum", 0) <= value <= bounds.get("maximum", float("inf")):
                        return [], bounds["why"]
        broken = None if (x.get("known") or {}).get("broken") == "list" else x.get("broken")
        reason = broken or next(("The record does not say its "+k for k in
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

    def group_launches(self, launches):
        groups, seen, newest_kind, measures = defaultdict(list), set(), {}, set()
        excluded, memory = defaultdict(list), defaultdict(list)
        sequence_only = []
        self.kinds = {k:v.get("kind") for k,v in self.lines("machines").items()}
        self.processor_labels = {}
        for x in sorted(launches, key=lambda a:(a.get("day") or "", instant(a), a["id"])):
            label = x.get("processor")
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
            # Memory is selected before an opener can lose its last usable reading, and before a start after this page's date is left out.
            if not reason or x.get("file") and reason == self.start_reason(x) or not x.get("broken") and reason == "No pass of it has a usable value":
                way = x.get("way") or {}
                key = (*base, rt, way.get("program"), way.get("runner"), self.files.group(x["file"]), encode([x.get(k) for k in
                       ("unit","system","conditions","context","program","release","draft","settings","set","apart","paused")]))
                memory[key].append((x,samples))
            if private and reason:
                continue
            if label and not private:
                self.processor_labels.setdefault(x["processor"], label)
            if reason:
                self.exclude(x, base, rt, reason)
                excluded[lid.removesuffix("#first")].append((x,base,rt,reason))
                if x.get("in_sequence") is True and not self.start_reason(x):
                    sequence_only.append((x, instant(x)))
                continue
            groups[key].append((x,samples))
            if private: continue
            if x.get("apart"):
                self.kept.setdefault((*base,rt,x.get("set"),x.get("release"),x["apart"]), []).append(x)
            if "measures" not in self.lists:
                measures.update(m for _,values in samples for m in values)
        self.excluded_starts = len(excluded)
        for parts in excluded.values():
            why = " ".join(sorted({reason for *_,reason in parts}))
            for x,base,rt,_ in parts:
                self.left.setdefault((*base,rt,x.get("set"),x.get("release"),why), []).append(x)
        self.measures = self.lists.get("measures",{m:dict(id=m,label=m) for m in sorted(measures)})
        return groups, sequence_only, memory

    @staticmethod
    def separate_builds(groups):
        for group in groups.values():
            marks = {x["program_mark"] for x,_ in group if x.get("program_mark")}
            if len(marks) < 2:
                yield group
            else:
                parts = defaultdict(list)
                for x,samples in group:
                    parts[x.get("program_mark") or None].append((x,samples))
                yield from parts.values()

    def build_catalog(self):
        self.catalog = {k:read_lists.catalog(self.lists,k) for k in ("machines","processors","models","tasks","runtimes","measures")}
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
        for key,label in self.processor_labels.items():
            extra["processors"][key]["label"] = label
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

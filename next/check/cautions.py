"""Which differences matter to a pair, and how much lead survives them."""
from collections import namedtuple
from next.fields import pause_differs
from . import own
from .limits import ahead, clock, exact, end, ends, label, measure_text, multiplier

FACTS = {"set", "set of one day", "runs", "turns", "rest", "cores", "reply pause", "first start", "drawn", "first token clock", "first text",
         "reply_tokens", "prompt_tokens", "empty context", "word", "own", "thinks first"}
Caution = namedtuple("Caution", "fact owner text percent")
WORD = object()


def validate(lines):
    for i,line in enumerate(lines.values(), 1):
        for key in ("id", "fact", "says"):
            if not isinstance(line.get(key), str) or not line[key]:
                raise ValueError(f"cautions, line {i}: missing {key}")
        if line["fact"] not in FACTS:
            raise ValueError(f"cautions, line {i} ({line['id']}): unknown fact {line['fact']!r}")


def in_turns(a, z):
    starts = sorted((stamp, i) for i,n in enumerate((a,z)) for stamp in n.starts)
    sides = iter(i for _,i in starts)
    return set(zip(sides,sides)) == {(0,1), (1,0)}


def text_rate(n, other):
    text = n.order_facts["first_text"]
    ms = exact(text["ms"])
    if not other.order_facts.get("hidden_tag"):
        ms -= exact(n.order_facts.get("tag_ms", 0))
    if ms <= 0:
        ms = exact("0.000001")
    return exact(text["tokens"]) / ms


def first_text_differs(a, z):
    # The prompt clock decides which side to test, even for another measure.
    if any(not n.order_facts.get("first_text") or "prefill_tps" not in n.values
           for n in (a, z)):
        return False
    u, v = (exact(clock(n, "prefill_tps")) for n in (a, z))
    if max(u, v) <= min(u, v) * multiplier(5):
        return False
    leader, rival = (a, z) if u > v else (z, a)
    rate = text_rate(leader, rival)
    other = text_rate(rival, leader)
    return rate <= other * multiplier(5)


def rested(n):
    """Accept zero seconds. Ignore the Boolean flag used in older tables because it gives no duration."""
    rest = n.order_facts.get("rest")
    return exact(rest) if type(rest) in (int, float) else None


def rests_differ(a, z):
    u, v = rested(a), rested(z)
    if u is None or v is None:
        return False
    # Both limits are strict: 5 seconds, and a tenth of the shorter rest.
    return abs(u-v) > max(5, min(u,v) / 10)


def set_facts(x, y):
    """For distinct sets, flag the set difference and any shared day or start date. Both facts belong to the pair."""
    if x.x.get("set") == y.x.get("set"):
        return {}
    # A measuring day ends at noon of the clock that the record writes, so one written date can hold two of them.
    one_day = x.day == y.day or x.display_date == y.display_date
    return dict.fromkeys(("set", "set of one day") if one_day else ("set",))


def first_starts_differ(x, y, m):
    """Only one of two first replies on a Mac came right after a start of its own program. Decode does not ask that."""
    unwatched = [any("which programs ran before it" in word for word in n.asides) for n in (x,y)]
    return m in ("prefill_tps","ttft_ms","total_ms") and unwatched[0] != unwatched[1]


def differences(x, y, m):
    """The owner is a number, the pair (None), or the marked number's rival."""
    facts = set_facts(x, y)
    single = [n for n in (x,y) if n.values[m]["runs"] == 1]
    if single:
        facts["runs"] = single[0] if len(single) == 1 else None
    elif "set" not in facts and not in_turns(x,y):
        facts["turns"] = None
    if rests_differ(x, y):
        facts["rest"] = None
    if pause_differs(x.data, y.data, m):
        facts["reply pause"] = None
    if first_starts_differ(x, y, m):
        facts["first start"] = None
    cores = [n.order_facts.get("cores") for n in (x,y)]
    if None not in cores and cores[0] != cores[1]:
        facts["cores"] = None
    if y.drawn and not x.drawn:
        facts["drawn"] = y
    if any(x.first[k] != y.first[k] for k in x.first.keys() & y.first.keys()
           if k in ("clock","window")):
        facts["first token clock"] = "other"
    if x.empty != y.empty:
        facts["empty context"] = x if x.empty else y
    if first_text_differs(x, y):
        facts["first text"] = None
    for key,u,v in (("reply_tokens",x.reply,y.reply), ("prompt_tokens",x.prompt,y.prompt)):
        if (u is None) != (v is None):
            facts[key] = "unknown"
        elif u is not None:
            delta = abs(u-v)
            if key == "prompt_tokens":
                differs = delta >= 100 and delta*100 > min(u,v)
            else:
                differs = delta > 1
            if differs:
                facts[key] = "other"
    if x.entries or y.entries:
        facts["own"] = None
    if (another_prompt(x.prompt, y.prompt) and
            {n.order_facts.get("begins") for n in (x,y)} == {"answer","thought"}):
        facts["thinks first"] = "other"
    return facts


def another_prompt(u, v):
    """A short prompt that is a few tokens longer is another text. The fact prompt_tokens asks for a hundred of them."""
    return bool(u and v) and abs(u-v) > 2 and abs(u-v)*100 > min(u,v)


def fact_key(line):
    return ("word", line["says"]) if line["fact"] == "word" else line["fact"]


def matches(b, a, z, m, facts):
    machine, processor, _, task = a.row[:4]
    kind = b.kinds.get(machine)
    machines = [machine] + (["kind:"+kind] if kind else []) + ["*"]
    reply = (a.x.get("conditions") or {}).get("reply") or "*"
    replies = [reply]
    if reply == "after start-up":
        replies.append("first")
    replies.append("*")
    size = max(n.x["file"].get("bytes") or 0 for n in (a,z))
    fields = ("machine","processor","runtime","task","measure","reply")
    for i,line in enumerate(b.lines("cautions").values()):
        fact = fact_key(line)
        if fact == "own" and line["says"] != "*":
            continue
        if fact not in facts or line.get("bytes",0) > size:
            continue
        owner = facts[fact]
        if owner == "unknown" and "unknown" not in line:
            continue
        runtime = getattr(owner,"rt","*")
        places = (machines, (processor,"*"), (runtime,"*"), (task,"*"), (m,"*"), replies)
        try:
            rank = tuple(place.index(line.get(k,"*")) for place,k in zip(places, fields))
        except ValueError:
            continue
        yield rank, i, line


def selected(b, a, z, m, x, y):
    if not b.lines("cautions"):
        return []
    facts = differences(x,y,m)
    # Asides belong to the whole number, even when printed for one measure.
    left, right = ({b.aside_text(k) for k in n.asides} for n in (x,y))
    for text in left ^ right:
        facts["word",text] = x if text in left else y
    chosen = {}
    for rank,i,line in matches(b,a,z,m,facts):
        fact = fact_key(line)
        if fact not in chosen or rank < chosen[fact][0]:
            chosen[fact] = rank, i, line
    result = []
    for _,_,line in sorted(chosen.values(), key=lambda item:item[1]):
        fact = line["fact"]
        owner = facts[fact_key(line)]
        text, percent = line["says"], line.get("percent",WORD)
        if owner == "unknown":
            owner, text, percent = None, line["unknown"], None
        if fact == "set" and (a.repairs or z.repairs):
            moved = any(b.lines("repairs").get(k,{}).get("moved") for k in a.repairs | z.repairs)
            percent = None if moved else line.get("wide")
        if fact == "set" and any(m in n.order_facts.get("uncounted", ()) for n in (a,z)):
            percent = None  # Neither percent was counted with this set, so no lead is enough.
        result.append(Caution(fact,owner,text,percent))
    return result


def expand(lines, a, z, lead, width, shared):
    """Insert launch cautions at their list position, reserving moves for later."""
    for i,line in enumerate(lines):
        if line.fact != "own":
            continue
        entries = []
        for n,other in ((a,z),(z,a)):
            role = "ahead" if n is lead.x else "behind"
            entries.extend(own.requests(n,other,lead,role,shared))
        active = own.apply(entries,lead,width)
        moves = [e for e in active if any(v is not None for v in (e.times,e.sooner,e.fastest))]
        limits = [Caution("own",e.owner,e.text,e.percent) for e in active
                  if e.percent is not None or e not in moves]
        return lines[:i] + limits + lines[i+1:], moves
    return lines, ()


def wall_percent(lines):
    return max((line.percent for line in lines if line.fact != "drawn"
                and line.percent not in (WORD,None)), default=0)


class Lead:
    """Compare adverse ends. A prompt or first token pays for a single draw."""
    def __init__(self, b, view, m, x, y, factor, lines, moves=None, entries=()):
        self.view = view
        self.x, self.y, self.m = x, y, m
        self.high = b.measures[m].get("better") == "high"
        self.draw = next((line.percent for line in lines if line.fact == "drawn"
                          and line.percent not in (WORD,None)), 0)
        self.factor = factor
        self.moves = moves
        self.entries = entries

    def values(self, runs=False):
        x, y, m, high = self.x, self.y, self.m, self.high
        if runs:
            u = end(x.ranges[m][not high], not high)
            v = end(y.ranges[m][high], high)
        else:
            u, v = ends(x,m,True)[not high], ends(y,m,True)[high]
        if self.moves:
            if x in self.moves:
                u = self.moves[x].apply(u)
            if y in self.moves:
                v = self.moves[y].apply(v)
        if self.entries:
            u = own.moved(u,x,self.entries,high)
            v = own.moved(v,y,self.entries,high,best=runs)
        return u, v

    def beyond(self, percent, runs=False):
        if isinstance(self.factor,str):
            return False
        m, y, high = self.m, self.y, self.high
        u, v = self.values(runs)
        scale = multiplier(percent) * self.factor
        if m not in ("ttft_ms","prefill_tps"):
            return ahead(high,u,v,scale*multiplier(self.draw))
        if not self.draw or "decode_tps" not in y.values or not y.prompt:
            return ahead(high,u,v,scale)
        # Cross-multiply to keep equality exact even for a repeating step time.
        rate = exact(y.values["decode_tps"]["v"])
        cost = exact(self.draw)*10
        if m == "ttft_ms":
            return v*rate - cost > u*rate*scale
        duration = exact(y.prompt)*1000*rate
        return u > 0 and (duration - cost*v)*u > duration*v*scale


def sentences(b, lines, lead, width, estimate):
    """Return the order barriers and the shorter words for either mark."""
    why, words = [], []
    for fact, owner, text, p in lines:
        drawn = fact == "drawn"
        near = p in (WORD,None) or not lead.beyond(width if drawn else p)
        if near and fact != "own":
            words.append((owner,text))
        if p is WORD:
            continue
        if p is not None and not drawn and p <= width:
            continue
        if not near and not estimate:
            continue
        if owner in (lead.x,lead.y):
            text = label(b,owner) + ": " + text
        if p is not None and not drawn:
            text += f", and no more than {p:g} % apart"
            if lead.factor != 1 or lead.draw or lead.moves or lead.entries:
                text += " after the allowances"
        if text not in why:  # Two lines can say the same of a pair.
            why.append(text)
    return why, words


def overlap(b, a, z, lead):
    if lead.beyond(0, runs=True):
        return
    m = lead.m
    low, high = a.ranges[m][2:]
    other_low, other_high = z.ranges[m][2:]
    if high < other_low or other_high < low:
        return "the runs of the two overlap, or they are too few: it takes more of them"
    def fmt(v):
        return measure_text(v, b.measures[m])
    noun = "runs" if any(n.values[m]["passes"] > n.values[m]["runs"] for n in (a,z)) else "starts"
    return (f"the {noun} of the two overlap: {fmt(low)} to {fmt(high)} against "
            f"{fmt(other_low)} to {fmt(other_high)} {b.measures[m].get('unit','')}").rstrip()

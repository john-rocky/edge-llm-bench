"""What keeps the order of two numbers from being stated although one of them is ahead: the list `cautions`, a fixed small distance, runs that overlap."""
from importlib import import_module
from math import inf, prod
from statistics import median

prefix = __package__ + "." if __package__ else ""
F = import_module(prefix + "fields")
output = import_module(prefix + "output")
scoring = import_module(prefix + "scoring")
selection = import_module(prefix + "selection")
exact, percent = scoring.exact, scoring.percent

FIRST_TEXT = 5          # percent, how much sooner the first text of the side with the higher prompt speed has to come
PAIR, OTHER, SILENT = "pair", "other", object()     # whose a fact is where it is not one number's alone; a line that only says a word
OVERLAP = "the runs of the two overlap, or they are too few: it takes more of them"


def line_of(table, a, b, m, runtime="*", **which):
    """Find the caution for this pair and fact. Fall back to the first-reply rule for replies after startup."""
    reply = (a["conditions"] or {}).get("reply") or "*"
    fields = dict(which, size=max(n["file"].get("bytes") or 0 for n in (a, b)), machine=a["machine"], processor=a["processor"], runtime=runtime, task=a["task"], measure=m)
    line = table.match("cautions", **fields, reply=reply)
    return line if reply != F.STARTUP or line.get("reply") == reply else table.match("cautions", **fields, reply="first")


def pause(table, a, b, m):
    """Why two speeds have no order where a line closes the pairs of which only one followed a pause, or a start of the same program. That also holds for a mark and for a faster number that is not shown."""
    for fact in F.kept_apart(a, b, m):
        line = line_of(table, a, b, m, fact=fact)
        if line.get("percent", SILENT) is None:
            yield line["says"]


def mark_paused(table):
    """The page colours no fastest speed in a line where only some of the numbers followed a pause that closes a pair here."""
    for n in table.view["numbers"].values():
        if any(pause(table, n, dict(n, watch={}), F.SPEED)):
            n["paused"] = True


def whose(a, b, has):
    mine = [n["id"] for n in (a, b) if has(n)]
    return mine[0] if len(mine) == 1 else PAIR if mine else None


def behind(a, b, m, high):
    """The worse one of two numbers, by the clock that an order is read from."""
    x, y = (scoring.ordered(n["values"][m])["v"] for n in (a, b))
    return None if x == y else b if (x > y) == high else a


def single(a, b, m, high):
    return whose(a, b, lambda n: n["values"][m]["runs"] == 1)


def turns(a, b, m, high):
    """One set with several launches a side that did not alternate, or whose order never changed from round to round."""
    if a["session"] != b["session"] or min(n["values"][m]["runs"] for n in (a, b)) < 2:
        return None
    starts = sorted((selection.timestamp(start or ""), run["id"], side) for side, n in enumerate((a, b))
                    for start, run in zip(n["told"]["starts"], n["watch"]["launches"]))
    sides = [side for *_, side in starts]
    rounds = {tuple(sides[i:i + 2]) for i in range(0, len(sides), 2)}
    return None if {(0, 1), (1, 0)} <= rounds and not {(0, 0), (1, 1)} & rounds else PAIR


def drawn(a, b, m, high):
    loser = behind(a, b, m, high)
    return loser["id"] if loser and loser["told"]["drawn"] and not (b if loser is a else a)["told"]["drawn"] else None


def clocks(a, b, m, high):
    for text in ("clock", "window"):
        x, y = (n["told"]["first_token"].get(text) for n in (a, b))
        if x and y and x != y:
            return OTHER
    return None


def counts(field, unlike):
    """unlike: (how many tokens the two counts are apart, the smaller one) -> is that another length?"""
    def differ(a, b, m, high):
        x, y = (n["told"][field] for n in (a, b))
        if not x or not y:
            return None if x == y else SILENT
        return OTHER if unlike(abs(x - y), min(x, y)) else None
    return differ


def thinks_first(a, b, m, high):
    """One of the two thinks before it answers, and they did not read the same prompt."""
    x, y = (n["told"]["prompt_tokens"] or 0 for n in (a, b))
    unlike = min(x, y) and (abs(x - y) > 2 and abs(x - y) * 100 > min(x, y))
    return OTHER if unlike and {n["told"]["facts"].get("begins") for n in (a, b)} == {"answer", "thought"} else None


def first_text(a, b, m, high):
    """Flag a prompt speed lead over 5% if the first-text rate leads by at most 5%. Subtract tag time only if the other side does not hide a tag."""
    mine, its = (n["told"]["facts"] for n in (a, b))
    if not (mine.get("first_text") and its.get("first_text")):
        return None
    times = [exact(f["first_text"]["ms"]) - (0 if other.get("hidden_tag") else exact(f.get("tag_ms", 0))) for f, other in ((mine, its), (its, mine))]
    times = [max(t, exact("0.000001")) for t in times]         # a tag that took longer than the time before the first text: as good as no time
    texts = [exact(f["first_text"]["tokens"]) / t for f, t in zip((mine, its), times)]
    speeds = [exact(scoring.ordered(n["values"][m])["v"]) for n in (a, b)]
    fast = speeds.index(max(speeds))
    lead, sooner = (v[fast] / v[1 - fast] for v in (speeds, texts))
    return PAIR if lead > percent(FIRST_TEXT) >= sooner else None


def one_alone(has):
    """Exactly one of the two has it."""
    def holds(a, b, m, high):
        who = whose(a, b, has)
        return None if who == PAIR else who
    return holds


def rested(a, b, m, high):
    """Flag a difference in recorded rest times only if it exceeds both five seconds and 10% of the shorter rest."""
    rests = sorted(exact(n["told"]["facts"].get("rest", -1)) for n in (a, b))
    return PAIR if rests[0] >= 0 and rests[1] - rests[0] > max(5, rests[0] / 10) else None


def other_cores(a, b, m, high):
    """The bench gave the two programs other cores of a processor. Where one of them picked its cores by itself, nothing is asked."""
    x, y = (n["told"]["facts"].get("cores") for n in (a, b))
    return PAIR if x and y and x != y else None


def of_one_day(a, b, m, high):
    """Flag distinct sets sharing a measurement day or written start date. A local evening can cross noon on a phone recording UTC."""
    date, other = (n.get("began") or n["day"] for n in (a, b))
    return PAIR if a["session"] != b["session"] and (a["day"] == b["day"] or date == other) else None


HOLDS = {"set": lambda a, b, m, high: PAIR if a["session"] != b["session"] else None,
         "set of one day": of_one_day, "runs": single, "turns": turns, "drawn": drawn, "first token clock": clocks,
         "reply_tokens": counts("reply_tokens", lambda apart, _: apart > 1),
         "prompt_tokens": counts("prompt_tokens", lambda apart, smaller: apart >= 100 and apart * 100 > smaller), "empty context": one_alone(lambda n: n["told"]["empty_context"]),
         "thinks first": thinks_first, "first text": first_text, "rest": rested, "cores": other_cores,
         "reply pause": lambda a, b, m, high: PAIR if F.pause_differs(a, b, m) else None,
         "first start": lambda a, b, m, high: PAIR if F.start_differs(a, b, m) else None}
WORD = "word"           # the fact of a line whose sentence is a word: one of the two numbers has it beside it, and the other one has not
OWN = "own"             # the fact of the line that lets a number's own sentences for the order hold (`for_order` of a launch)


def refuse_unknown(lists):
    for line in lists.get("cautions", {}).values():
        if line["fact"] not in (*HOLDS, WORD, OWN):
            raise ValueError(f"cautions, {line['id']}: no such fact as {line['fact']}; there are: {', '.join((*HOLDS, WORD, OWN))}")


def asked(table, line, who, a, b, m):
    """How many percent apart two numbers have to be by a line; None = no distance is enough."""
    if who is SILENT:       # nobody counted one of the two
        return None
    if line["fact"] == "set" and any(m in n["told"]["facts"].get("uncounted", ()) for n in (a, b)):       # what the percent was counted from says nothing of this set
        return None
    names = a["told"]["repairs"] | b["told"]["repairs"] if line["fact"] == "set" else ()
    if any(table.lists.get("repairs", {}).get(name, {}).get("moved") for name in names):
        return None
    return line.get("wide") if names else line.get("percent", SILENT)


def width(table, a, b, m):
    """Within-set variation need not apply across sets. For rankings use the smaller of the usual width and the applicable set threshold. Keep the usual width for marks."""
    line = table.width(a, m)
    apart = a["session"] != b["session"] and line_of(table, a, b, m, fact="set")
    asks = asked(table, apart, PAIR, a, b, m) if apart else None
    return line if asks in (None, SILENT) or asks >= line.get("percent", 0) else dict(line, percent=asks)


def lines(table, a, b, m, high):
    """The lines of `cautions` that hold for two numbers, in the order of the list: (line, the id of the number whose fact it is alone or `pair` or `other`, the sentence, how many percent it asks for)."""
    found, listed = [], table.lists.get("cautions") or {}
    for fact, word in dict.fromkeys((line["fact"], line["says"] if line["fact"] == WORD else None) for line in listed.values() if line["fact"] != OWN):
        who = (one_alone(lambda n: word in n["asides"]) if word else HOLDS[fact])(a, b, m, high)
        if who is None:
            continue
        which = dict(fact=fact, says=word) if word else dict(fact=fact)
        alone = next((n["runtime"] for n in (a, b) if n["id"] == who), "*")
        line = line_of(table, a, b, m, alone, **which)
        if line and (who is not SILENT or line.get("unknown")):
            says = line["unknown"] if who is SILENT else line["says"]
            found.append((list(listed).index(line["id"]), line, PAIR if who is SILENT else who, says, asked(table, line, who, a, b, m)))
    return [entry for _, *entry in sorted(found, key=lambda t: t[0])]


class Distance:
    """How far the better one of two numbers is ahead, each at the end of its value that speaks against the lead. bounds: as many times its value as its lines for the order say."""
    def __init__(self, table, a, b, m, high, draw=0, bounds=None, moves=()):
        self.high, self.m, self.draw, self.said = high, m, draw, []
        worse = behind(a, b, m, high) or b
        side = int(worse is a)
        self.x, self.y = (a, b)[side], worse
        place, both = scoring.shared(table, a, b, m, table.order_width(a, b, m))
        self.width, limit = place.get("percent", 0), scoring.adjustments(table, a, b, m)[side][0]
        self.factor = inf if isinstance(limit, str) else limit * prod(percent(line.get("percent", 0)) for line in both)
        self.whole = percent(draw) if m not in (F.FIRST, F.PROMPT_SPEED) else 1       # a draw for every token of the reply, or for one
        self.ends = [scoring.ends(scoring.ordered(n["values"][m]))[-1 if best == high else 0] for n, best in ((self.x, False), (self.y, True))]
        self.moved, self.good, self.sooner, self.fastest = [lambda value: value] * 2, [1, 1], [0, 0], 1
        if bounds:
            self.moved, self.said = bounds.moved(self.x, self.y, m, self.ends[0])
        for n, e, says in moves:            # this many times as good (a time gets shorter), or so many ms sooner
            side, times = int(n is self.y), exact(e.get("times", 1))
            self.good[side] *= times if high else 1 / times
            self.sooner[side] += exact(e.get("sooner", 0))
            if n is self.y:
                self.fastest = max(self.fastest, exact(e.get("fastest", 1)))
            self.said.append(says)
        self.ends = [self.better(moved(end), side) for side, (end, moved) in enumerate(zip(self.ends, self.moved))]
        self.lead = self.times(self.ends[0], self.spared(self.ends[1]))

    def better(self, value, side):
        """A value of one of the two, or one of its runs, with what its own sentences say that it could be."""
        return value * self.good[side] - self.sooner[side]

    def times(self, x, y):
        x, y = (x, y) if self.high else (y, x)
        return inf if y <= 0 else -inf if inf in (y, -x) else x / y

    def spared(self, value):
        """The value of the worse one without the draw of its first token."""
        speed, tokens = self.y["values"].get(F.SPEED), self.y["told"]["prompt_tokens"]
        if not self.draw or self.whole != 1 or not speed or value in (inf, -inf):
            return value
        step = 10 * exact(self.draw) / exact(speed["v"])         # ms: this percent of one reply step
        if self.m == F.FIRST:
            return value - step
        time = 1000 * exact(tokens) / value - step if tokens else None
        return value if time is None else 1000 * exact(tokens) / time if time > 0 else inf

    def within(self, asks=None):
        """Is the lead not beyond this many percent, missing = those of the place?"""
        return self.lead <= self.factor * percent(self.width if asks is None else asks) * self.whole

    def overlap(self, measure, a, b):
        """The sentence for two numbers of which the better one's worst run is not better than the other one's best."""
        ends = [n["values"][self.m]["span"] for n in (self.x, self.y)]
        slowest, fastest = ends[0]["low" if self.high else "high"], ends[1]["high" if self.high else "low"]
        slowest, fastest = (exact(v) if v is not None else inf if (i == 1) == self.high else -inf for i, v in enumerate((slowest, fastest)))
        alone = fastest * self.fastest if self.high else fastest / self.fastest       # the other one's best run, had nothing run beside it
        if self.times(self.better(self.moved[0](slowest), 0), self.spared(self.better(self.moved[1](alone), 1))) > self.factor * self.whole:
            return None
        spans = [n["values"][self.m]["span"]["shown"] for n in (a, b)]
        if max(low for low, _ in spans) > min(high for _, high in spans):
            return OVERLAP
        starts = all(n["values"][self.m]["passes"] <= n["values"][self.m]["runs"] for n in (a, b))
        text = lambda v: output.formatted(float(v), measure)
        return f"the {'starts' if starts else 'runs'} of the two overlap: " + " against ".join(" to ".join(map(text, s)) for s in spans) + f" {measure.get('unit', '')}".rstrip()


def everywhere(entries):
    """The rows whose shown numbers, of two runtimes at least, all say the same of their replies (`shared`): then it is the model that does it, and no order goes by it."""
    rows = {}
    for row, n in entries:
        rows.setdefault(row["id"], []).append((n["runtime"], frozenset(e["says"] for e in n["told"]["own"] if e.get("shared"))))
    return {row for row, found in rows.items() if len({runtime for runtime, _ in found}) > 1 and len({said for _, said in found}) == 1 and found[0][1]}


def warmer(n, o, steps):
    """How many times as good a number could be, had its launches started as cool as those of the other one: by the last of `steps` that the middle ones are apart. None: nobody knows.
    1 where they are not, where one of the two does not say it, or where the launches of one of them started as far apart as the two did."""
    mine, its = ([exact(c) for c in x["told"]["facts"].get("start_c") or ()] for x in (n, o))
    if not mine or not its:
        return 1
    more = median(mine) - median(its)
    return next((times for least, times in reversed(steps) if more >= least), 1) if more > max(max(c) - min(c) for c in (mine, its)) else 1


def own(table, row, a, b, m, high, one_day=False):
    """[(a number, one of its sentences for the order that holds beside the other one, how many percent it asks for: None = no lead is enough)]"""
    worse, found = behind(a, b, m, high), []
    for n, o in ((a, b), (b, a)):
        load, its = (x["told"]["facts"].get("steady_load") for x in (n, o))
        load = n["told"]["facts"].get("load", 0) if a["session"] != b["session"] or None in (load, its) else load - its
        for e in n["told"]["own"]:
            side, asks = e.get("as"), e.get("percent")
            if (m not in e["measures"] or side and (not worse or (side == "behind") != (worse is n)) or e.get("shared") and row in table.everywhere
                    or any((o["told"]["facts"].get(k) or False) != v for k, v in e.get("against", {}).items())):
                continue
            if isinstance(asks, list):          # from this many cores beside it on
                asks = next((percent for least, percent in reversed(asks) if load >= least), 0)
            if e.get("one_day") and not one_day:        # asked only in a view that lines up numbers of one day
                continue
            if "warmer" in e:
                times = warmer(n, o, e["warmer"])
                e, asks = ({k: v for k, v in e.items() if k != "warmer"} | ({} if times is None else {"times": times}), None if times != 1 else 0)
            if asks != 0:
                found.append((n, e, asks))
    return found


AFTER = " after the allowances"
MOVES = {"times", "sooner", "fastest"}          # Apply these adjustments to a result or its fastest run when rechecking the lead.


def cautioned(held, far, undecided, label):
    """(what a mark says of the two: (whose, the sentence), the sentences that keep the order) by the lines that hold, at one distance"""
    named, kept = [], []
    for line, who, says, asks in held:
        limit = asks not in (None, SILENT) and line["fact"] != "drawn"         # what a draw costs is among the allowances
        holds = asks in (None, SILENT) or far.within(asks if limit else None)
        if holds and line["fact"] != OWN:           # a mark says the word that stands beside the number itself
            named.append((who, says))
        if (holds or undecided) and asks is not SILENT and not (limit and asks <= far.width):
            allowed = AFTER if far.factor != 1 or far.draw or far.said else ""
            kept.append(label(who) + says + (f", and no more than {asks:g} % apart{allowed}" if limit else ""))
    return named, kept


def keep(table, pair, a, b, m):
    """Withhold the order of a compared pair for everything that speaks against it. -> what a mark says of the two: (whose, the sentence) of the lines, and the sentences that kept the order.
    An order that would stand is asked once more with the values that the two would have by the lines of `bounds` for the order."""
    measure = table.catalog["measure"][m]
    high = measure["better"] == "high"
    held, undecided, stated = lines(table, a, b, m, high), pair["order"] == "open", pair["order"] in ("a", "b")
    line = next((line for line in (table.lists.get("cautions") or {}).values() if line["fact"] == OWN), None)
    draw = next((line.get("percent") or 0 for line, *_ in held if line["fact"] == "drawn"), 0)
    label = lambda who: next((table.catalog["runtime"][n["runtime"]]["label"] + ": " for n in (a, b) if n["id"] == who), "")
    far = Distance(table, a, b, m, high, draw)
    mine = own(table, pair["row"], a, b, m, high, any(v.get("one_day") for v in table.view["views"] if v["id"] == pair["view"])) if line and pair["order"] != "same" else []
    few = list({n["id"]: (n, {"times": e["unless"]}, "") for n, e, _ in sorted(mine, key=lambda t: t[1].get("unless", 0)) if "unless" in e}.values())        # once for a number, however many sentences it has
    if few and not Distance(table, a, b, m, high, draw, moves=few).within():        # the lead holds whatever these launches would have shown alone
        mine = [(n, e, asks) for n, e, asks in mine if "unless" not in e]
    moves = [(n, e, label(n["id"]) + e["says"]) for n, e, _ in mine if MOVES & e.keys()]
    limits = {}
    for n, e, asks in mine:         # of one sentence of one number the entry that asks for the most
        if not MOVES & e.keys():
            limits.setdefault((n["id"], e["says"]), []).append(asks)
    if limits:          # Insert the result's own cautions in list order.
        ids = list(table.lists["cautions"])
        at = sum(ids.index(other["id"]) < ids.index(line["id"]) for other, *_ in held)
        held[at:at] = [(line, *k, None if None in asks else max(asks)) for k, asks in limits.items()]
    named, first = cautioned(held, far, undecided, label)
    percents = [] if first else [asks for line, _, _, asks in held if asks not in (None, SILENT) and line["fact"] != "drawn"]
    could = list(table.bounds.gone(far.x, far.y, m, percents)) if stated else []
    rest = [scoring.near(table, a, b, m), None if undecided else far.overlap(measure, a, b)]
    if stated and not (first or could or any(rest)):
        far = Distance(table, a, b, m, high, draw, table.bounds, moves)
        if far.said:
            named, first = cautioned(held, far, undecided, label)
            near = scoring.near(table, a, b, m, far.ends)
            rest = [near and near + AFTER, far.overlap(measure, a, b)]
            could = far.said if first or any(rest) or far.within() else []
    kept = [says for says in (*could, *rest) if says and pair["order"] != "same"]
    for says in dict.fromkeys((*first, *kept)):
        scoring.withhold(pair, says)
    return dict(named=named, kept=kept)

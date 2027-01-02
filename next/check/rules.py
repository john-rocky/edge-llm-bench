"""Reconstruct the ordinary and strongest pairs from the selected numbers."""
from collections import defaultdict, namedtuple
from itertools import combinations, product
from .compare import Notes, compare, pause_closes, COST, HELP, in_scope, width
from .limits import exact, multiplier
from . import bounds, own
from .rank import Pool, pools_for, absence


class Match(namedtuple("Match", "view measure a b may why order best veto strongest")):
    @property
    def compared(self):
        return self.may or self.best is not None

    @property
    def loser(self):
        return {"a": self.b, "b": self.a}.get(self.best or self.order)


class MarkReview:
    """Collect challenges before testing weak lines against doubt from any pair."""
    def __init__(self, book, measure, scale):
        self.book, self.measure, self.scale = book, measure, scale
        self.pending = []
        self.doubts = defaultdict(list)
        self.pool_doubts = set()

    def doubtful(self, n):
        return n in self.doubts or n in self.pool_doubts

    def candidates(self, mode, a, pool):
        """In value order, remember the first winner and each possible fallback."""
        b, m = self.book, self.measure
        winner = strong = either = None
        for z in pool:
            notes = Notes()
            verdict = compare(b,a,z,mode,m,strongest=True,details=notes)
            if not verdict.may and verdict.best is None:
                continue
            if (verdict.best or verdict.order) == "b" and winner is None:
                winner = z
            factor = notes.limits[1]
            # A discarded candidate may establish doubt, but supplies no words.
            if not self.doubtful(a) and bounds.reasons(b,m,z,a,self.scale,factor):
                self.pool_doubts.add(a)
            if winner is None and (m,"best") in z.bounds:
                lines = bounds.taking(b,m,z,a,self.scale,factor)
                if lines and either is None:
                    either = z
                if "mark" in lines and strong is None:
                    strong = z
        return winner or strong or pool[0], winner or either or pool[0]

    def consider(self, pair, limits):
        a, z = pair.a, pair.b
        if not any(n.values[self.measure]["how"] == "estimate" or
                   (self.measure,"best") in n.bounds for n in (a,z)):
            return
        for x,y,factor in ((a,z,limits[0]), (z,a,limits[1])):
            result = bounds.challenge(self.book,self.measure,x,y,self.scale,factor)
            if result.doubts:
                self.doubts[y].extend(result.doubts)
            if y is not pair.loser and (result.losses or result.weak):
                self.pending.append((pair,x,y,result))

    def resolve(self):
        losses, duels = defaultdict(list), set()
        for pair,x,y,result in self.pending:
            words = result.losses + (result.weak if self.doubtful(y) else [])
            if not words:
                continue
            pair.veto.add(y)
            if not pair.strongest or y is pair.a:
                losses[y].extend(words)
                if x.row == y.row:
                    duels.add((y,x.rt))
        return losses, duels


Place = namedtuple("Place", "pool picks why")


class Replay:
    def __init__(self, b):
        self.book = b
        self.places, self.history, self.memory_history, self.coverage, self.days = {}, {}, {}, {}, {}
        self.strong, self.outside, self.by_day = {}, {}, {}
        self.shown = defaultdict(list)
        self.pairs, self.winners, self.taken = [], set(), set()
        self.ordinary, self.details = {}, {}
        self.bound_words, self.hidden = defaultdict(list), defaultdict(list)
        self.duels, self.supported = set(), set()
        self.gaps = defaultdict(set)
        self.uncompared, self.met, self.grounds = {}, defaultdict(list), {}
        self.beat, self.unseen = defaultdict(list), defaultdict(list)
        for row,all_cells in b.rows.items():
            cells = {rt:[n for n in ns if not n.apart] for rt,ns in all_cells.items()}
            full = {rt:Pool(b,ns) for rt,ns in cells.items()}
            for rt,p in full.items():
                self.history[row,rt] = p.history() if "newest" in b.views else []
                memory = p.history(memory=True) if "newest" in b.views else []
                if memory != self.history[row,rt]:
                    self.memory_history[row,rt] = memory
            visible = self.select(row, full)
            if b.orders:
                self.opponents(row, cells, full, visible)
        for row,days in self.by_day.items():
            if len(days) > 1:
                self.days[row] = days
        for (_,mode,m),ns in self.shown.items():
            if b.measures[m].get("between") is not False:
                self.contests(mode,m,ns)

    def select(self, row, full):
        # Finish every view before deciding which demoted numbers are hidden.
        b = self.book
        visible = defaultdict(set)
        known = b.lines("runtimes")
        for mode,view in b.views.items():
            day,pools,emptied = pools_for(b,full,view)
            count = 0
            for rt,pool in pools.items():
                picks = pool.choose(view)
                why = absence(row,rt,full[rt].ns,pool,day,picks,emptied)
                self.places[row,mode,rt] = Place(pool,picks,why)
                count += bool(picks) and rt in known
                for m,n in picks.items() if b.orders else ():
                    self.shown[row[:4],mode,m].append(n)
                    visible[n].add(m)
            if view.get("one_day"):
                self.days.setdefault(row,day)
                self.by_day.setdefault(row,{})[mode] = day
                available = sum(bool(ns) for rt,ns in b.rows[row].items() if rt in known)
                self.coverage.setdefault(row,{})[mode] = [count,available]
        return visible

    def opponents(self, row, cells, full, visible):
        b = self.book
        strongest = {}
        for mode,view in b.views.items():
            against = view.get("against","row")
            # Row scope relaxes equality of known units, not the exclusion
            # of measurements made on an unknown unit.
            require_unit = ("unit" in view.get("apart",[]) and
                            b.lines("machines").get(row[0],{}).get("several"))
            for rt,ns in cells.items():
                key = row,mode,rt
                eligible = [n for n in ns if n.x.get("unit") is not None] if require_unit else ns
                if against == "group":
                    pool = self.places[key].pool.for_view("fastest")
                    self.strong[key] = pool.contenders(visible)
                    inside = set(pool.ns)
                    outside = Pool(b,[n for n in eligible if n not in inside],"fastest")
                    self.outside[key] = {m:group[0] for m,group in outside.contenders(visible).items()}
                elif against == "row":
                    if len(eligible) != len(ns):
                        self.strong[key] = Pool(b,eligible,"fastest").contenders(visible)
                    else:
                        if rt not in strongest:
                            strongest[rt] = full[rt].for_view("fastest").contenders(visible)
                        self.strong[key] = strongest[rt]
                else:
                    self.strong[key] = {}

    def match(self, mode, m, a, z, review, strongest=False, shared=()):
        # Keep the original list for the page. Labels may themselves contain
        # the separator used to serialize reasons in pairs.json.
        grounds = self.grounds.setdefault((mode,m,a,z),{})
        info = Notes()
        verdict = compare(self.book,a,z,mode,m,strongest,grounds=grounds,details=info,shared=shared)
        if not strongest and a.row == z.row:
            self.details[mode,m,a,z] = info
            self.ordinary[mode,m,frozenset((a,z))] = len(self.pairs)
        pair = Match(mode,m,a,z,*verdict,set(),strongest)
        self.pairs.append(pair)
        side = verdict.best or verdict.order
        if pair.compared:
            review.consider(pair, info.limits)
            # Those that a number was compared with and that are not ahead of it.
            if side != "b":
                self.met[mode,m,a].append((strongest,z))
            if not strongest and side != "a":
                self.met[mode,m,z].append((False,a))
            if side != "same":
                ahead,behind = (a,z) if side == "a" else (z,a)
                self.beat[mode,m,ahead].append(behind)
        if not strongest and not pair.may and in_scope(self.book, a, z):
            gaps = {COST, HELP, "The list allowances is missing"}.intersection(info.reasons)
            if gaps:
                for n in (a,z):
                    self.gaps[mode,n].update(gaps)
        return pair

    def hold(self, mode, m, n, shown, hidden):
        """A runtime that shows a slower number than it has gives no order to the one that is ahead of the slower and behind the faster."""
        i = self.ordinary.get((mode,m,frozenset((n,shown))))
        p = self.pairs[i] if i is not None else None
        if p is None or not p.may:
            return
        info = self.details[mode,m,p.a,p.b]
        if info.clock != ("a" if p.a is n else "b"):
            return
        said = self.book.catalog["runtimes"][hidden.rt]["label"]+" has a faster number that is not shown"
        info.holds.append(said)
        info.reasons.append(said)
        self.pairs[i] = p._replace(order="open",best=p.best or p.order,why="; ".join(w for w in (p.why,said) if w))

    def ordinary_results(self, mode, m, ns, review, score):
        b = self.book
        by_rt = defaultdict(list)
        for n in ns:
            by_rt[n.rt].append(n)
        played, beaten, local, local_losses = set(), set(), set(), set()
        blocked = defaultdict(list)
        shared = own.settled(ns,m,b.views[mode])

        def beyond(x, y):
            small,big = sorted((abs(x),abs(y)))
            return big == float("inf") or exact(big) > exact(small)*review.scale

        # Only ordinary pairs can supply the positive evidence required for a mark.
        for r,s in combinations(sorted(by_rt,key=b.ranks["runtime"].get),2):
            for a,z in product(by_rt[r],by_rt[s]):
                pair = self.match(mode,m,a,z,review,shared=shared)
                if pair.compared:
                    played.update((a,z))
                if pair.loser:
                    beaten.add(pair.loser)
                if a.row == z.row:
                    if pair.compared:
                        local.update(((a,s),(z,r)))
                    elif not pause_closes(b, a, z, m) and beyond(score(a),score(z)):
                        if score(a) < score(z) and m not in a.wrong:
                            blocked[z].append(a)
                        elif score(z) < score(a) and m not in z.wrong:
                            blocked[a].append(z)
                    for n,other in ((a,s),(z,r)):
                        if n is pair.loser:
                            local_losses.add((n,other))
        return played, beaten, local, local_losses, blocked

    def hidden_losses(self, mode, m, ns, review, supported, alone):
        # Inspect every pool before choosing. A later one can activate a weak line.
        for a in ns:
            choices = {}
            for rt in self.book.rows[a.row]:
                key = a.row,mode,rt
                pool = self.strong[key].get(m)
                if rt != a.rt and pool:
                    choices[rt] = review.candidates(mode,a,pool)
            for rt,(ordinary,doubtful) in choices.items():
                key = a.row,mode,rt
                z = doubtful if review.doubtful(a) else ordinary
                if z is self.places[key].picks.get(m):
                    continue
                pair = self.match(mode,m,a,z,review,strongest=True)
                if a is pair.loser:
                    shown = self.places[key].picks.get(m)
                    if shown:
                        self.hold(mode,m,a,shown,z)
                    if a in supported or (a,rt) in alone:
                        if self.places[key].picks:
                            self.taken.add((mode,m,z))
                            self.hidden[mode,m,a].append(z)
                        else:
                            self.unseen[mode,m,a].append(z)
                    yield a,rt

    def contests(self, mode, m, ns):
        b = self.book
        high = b.measures[m].get("better") == "high"
        def score(n):
            value = n.values[m]
            v = value["v"]
            if value["how"] == "estimate":
                v = value["high" if high else "low"]
                if v is None:
                    return float("-inf")
            return -v if high else v

        wide = multiplier(width(b,ns[0],m).get("percent",0))
        review = MarkReview(b,m,wide)
        played, beaten, local, local_losses, blocked = self.ordinary_results(mode,m,ns,review,score)
        supported = played - beaten
        # The first runtime has marks of its own against each other one.
        first = next(iter(b.lines("runtimes")),None)
        alone = {(n,rt) for n,rt in local-local_losses if first in (n.rt,rt)}
        self.supported.update((mode,m,n) for n in supported)
        for a,rt in self.hidden_losses(mode,m,ns,review,supported,alone):
            local_losses.add((a,rt))
            beaten.add(a)
        bounded, bound_duels = review.resolve()
        for n in played - beaten:
            if n in blocked:
                self.uncompared[mode,m,n] = min(blocked[n],key=lambda z:(score(z),z.tie))
            elif n not in bounded:
                self.winners.add((mode,m,n))
            # A lost mark explains only the lines that took it. A surviving
            # one explains all the conditions under which it could be lost.
            words = review.doubts.get(n) if (mode,m,n) in self.winners else bounded.get(n)
            if words:
                self.bound_words[mode,m,n] = list(dict.fromkeys(words))
        duels = local - local_losses - bound_duels
        self.duels.update((mode,m,n,other) for n,other in duels)

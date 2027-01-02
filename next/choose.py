"""From normalized launches to numbers, selections and auditable comparisons."""
from collections import defaultdict
from decimal import Decimal
from pathlib import Path
from importlib import import_module
from functools import lru_cache
from itertools import combinations
import json

prefix = __package__ + "." if __package__ else ""
F = import_module(prefix + "fields")
output = import_module(prefix + "output")
scoring = import_module(prefix + "scoring")
for_page = import_module(prefix + "for_page")
measurements = import_module(prefix + "measurements")
remarks = import_module(prefix + "remarks")
cautions = import_module(prefix + "cautions")
bounds = import_module(prefix + "bounds")
read_lists = import_module(prefix + "read_lists")
key = json.JSONEncoder(sort_keys=True, ensure_ascii=False).encode

selection = import_module(prefix + "selection")
Choice, clock, release = selection.Choice, selection.clock, selection.release
by_runtime, newest_first = selection.by_runtime, selection.newest_first


class Table:
    def __init__(self, lists, options, made):
        self.lists, self.asides, self.answers = lists, lists.get("asides", {}), read_lists.answers(lists)
        self.aliases = {mark: line["mark"] for line in lists.get("files", {}).values() if line.get("mark")
                        for mark in line.get("also", ()) if not mark.startswith(F.WEAK_MARKS)}
        self.missing_lists = [f"The list {k} is missing" for k in F.DEPENDENCIES if k not in lists]
        # The cache belongs to one set of lists so an overlay can change every limit.
        self.match = lru_cache(maxsize=4096)(self.match)
        self.rules = lru_cache(maxsize=1024)(self.rules)
        self.barriers = lru_cache(maxsize=4096)(self.barriers)
        self.aside = lru_cache(maxsize=4096)(self.aside)
        cautions.refuse_unknown(lists)
        self.options = {k: v["value"] for k, v in lists.get("options", {}).items()}
        self.options.update(options or {})
        self.orders = self.options.get("orders", True)      # false: no two numbers are compared
        self.view = dict(contract=3, made=made or {}, left_out=[],
                         numbers={}, rows=[], notes=[], views=list(lists.get("views", {}).values()) or F.VIEWS)
        self.catalog = {f: read_lists.catalog(lists, f + "s") for f in F.CELL + ("measure",)}
        if not self.options.get("inside"):
            self.catalog["machine"] = {k: v for k, v in self.catalog["machine"].items() if v.get("public") is not False}
        self.catalog["condition"] = {k: dict(v, listed=True) for k, v in lists.get("columns", {}).items()}
        tables = dict(self.catalog, set=lists.get("sets", {}), release=lists.get("releases", {}))
        self.ranks = {f: {k: i for i, k in enumerate(t)} for f, t in tables.items()}
        self.where, self.known, self.failures, self.shown = {}, {}, defaultdict(dict), defaultdict(list)
        self.release_names = output.labels_of(lists)
        self.strong, self.outside, self.kept_beside = {}, {}, defaultdict(list)
        # What a marked number says of the next one, by (view, measure, the two ids); the next one of a marked number; which numbers took a mark.
        self.says, self.next, self.took = {}, {}, defaultdict(list)
        self.effects = defaultdict(lambda: defaultdict(set))
        self.available, self.other, self.columns, self.instances = defaultdict(set), defaultdict(dict), {}, {}

    def rank(self, fields, values):
        return tuple((self.ranks[f].get(k, len(self.ranks[f])), k or "") for f, k in zip(fields, values))

    def listed(self, r, name, version):
        return self.rank(("set", "release"), (name, (r or "", version or "")))

    def kinds(self, launches):
        newest = {}
        for x in sorted(launches, key=lambda x: x.get("set") or ""):
            name = x.get("machine")
            if name and x.get("kind") and name not in self.lists.get("machines", {}):
                rank = x.get("day") or "", clock(x)
                if name not in newest or rank > newest[name]:
                    newest[name] = rank
                    self.catalog["machine"][name] = dict(id=name, label=name, kind=x["kind"])

    def normalize(self, x):
        line = read_lists.release_line(self.lists, x)
        x = {k: None if v == "" else v for k, v in x.items()}
        if "order" in line:
            x["order"] = line["order"]
        if "day" in line:
            x["release_day"] = line["day"]
        for field in ("file", F.AUXILIARY_FILE):
            mark = (x.get(field) or {}).get("mark")
            if mark in self.aliases:
                x[field] = dict(x[field], mark=self.aliases[mark])
        x["settings"] = x.get("settings") or {}
        x["conditions"] = x.get("conditions") or {}
        return x

    def column(self, conditions, runtime, machine):
        col = read_lists.column_of(self.lists, conditions, runtime, machine)
        facts = {k: v for k, v in col.facts.items() if v is not None}
        binding = col.id, key(facts)
        self.instances[binding] = dict(id=col.id, label=col.label, listed=col.listed, when=facts, facts=col.facts)
        return col, binding

    def collect(self, launches):
        groups, starts, columns = defaultdict(list), defaultdict(list), {}
        for x in launches:
            if label := x.get("processor"):
                x["processor"] = "-".join(label.split())
            base = tuple(x.get(f) for f in F.BASE)
            r, ident = x.get("runtime"), x["id"]
            if base[0] in self.lists.get("machines", {}) and base[0] not in self.catalog["machine"]:
                self.where[ident] = "Not part of this table"
                continue
            reason = measurements.invalid_reason(x)
            if not reason:
                values, counted, invalid = measurements.summarize(x, self.lists.get("measures"))
                if not values:
                    reason = "No pass of it has a usable value"
            conditions = x.get("conditions") or {}
            ck = r, base[0], key(conditions)
            col, binding = columns[ck] = columns.get(ck) or self.column(conditions, r, base[0])
            cell = (*base, binding, r)
            for f, k in zip(F.CELL, cell):
                if k and f != "condition":
                    self.catalog[f].setdefault(k, dict(id=k, label=label if f == "processor" else k))
            if reason:
                self.where[ident] = reason
                starts[(*base, r, x.get("set"), x.get("release"), ident.removesuffix("#first"))].append(x)
                if r:
                    self.failures[cell[:-1]].setdefault(r, []).append(x)
                continue
            self.columns[col.id] = col
            self.catalog["condition"].setdefault(col.id, self.instances[binding])
            for m, _ in values if "measures" not in self.lists else ():
                better = "low" if m in (F.FIRST, F.TOTAL) else "high"
                self.catalog["measure"].setdefault(m, dict(F.MEASURE_DEFAULTS, id=m, label=m, better=better))
            if x.get("apart"):
                self.kept_beside[(*base, r, x.get("set"), x.get("release"), x["apart"])].append(x)
            signature = key(F.identity(x))
            groups[cell, self.listed(r, x.get("set"), x.get("release")), signature].append((x, values, counted, invalid))
        self.view["left_out"] = output.left_out(starts, self.ranks, self.where)
        return self.separate(groups)

    def separate(self, groups):
        split = defaultdict(list)
        for signature, item in measurements.partition(groups):
            split[signature].append(item)
        return split

    def order_catalogs(self):
        # Each value that a line with "*" opened stands once, at the place of the line. The line itself goes then.
        opened = {k.split("|")[0] for k in self.columns} - self.columns.keys()
        lines = self.catalog["condition"] = {k: v for k, v in self.catalog["condition"].items() if k not in opened}
        columns = {k: read_lists.Column(k, v["label"], True, v["when"]) for k, v in lines.items()} | self.columns
        ranks = self.ranks["condition"] = {c.id: i for i, c in enumerate(read_lists.columns_in_order(self.lists, columns.values()))}
        for f, table in self.catalog.items():
            ordered = sorted(table, key=lambda k: self.rank([f], [k]))
            self.catalog[f] = {k: table[k] for k in ordered}
            self.view[f + "s"] = list(self.catalog[f].values())
        for binding in self.instances:
            if binding[0] in ranks:
                ranks[binding] = ranks[binding[0]]

    def build(self, launches):
        launches = sorted((self.normalize(x) for x in launches), key=lambda x: x["id"])
        self.kinds(launches)
        groups = self.collect(launches)
        self.order_catalogs()
        rows = defaultdict(list)
        order = sorted(groups, key=lambda t: (self.rank(F.CELL, t[0]), t[1:]))
        for i, signature in enumerate(order, 1):
            cell, group = signature[0], groups[signature]
            group.sort(key=lambda t: clock(t[0]))
            n = measurements.aggregate(group, i, self.catalog["machine"][cell[0]], self.answers, self.catalog["measure"])
            n.update(asked=self.catalog["task"][group[0][0]["task"]].get("tokens"), packages=read_lists.package_set(self.lists, group[0][0]))
            n["counted_by"] = n["program"] if n["program"] in self.catalog["runtime"][n["runtime"]].get("counted_apart", ()) else None
            n["asides"] = [*n["asides"], *([] if self.orders else output.told_of(n))]
            n["asides"] = [w["word"] for w in self.words(n)]
            n.update(first_id=min(x["id"] for x, *_ in group), condition=cell[-2], uncoloured=[] if self.orders else output.uncoloured(n, self.words(n)))
            n["words"] = list(output.words(n, self.words(n), self.catalog["measure"]))
            self.view["numbers"][str(i)] = n
            rows[cell[:-1]].append(n)
            if not n["apart"]:
                self.available[cell[:2]].add(cell[-1])
                self.other[cell[:4], cell[-1]][cell[-2]] = self.instances[cell[-2]]["label"]
            for x, *_ in group:
                self.where[x["id"]] = [i]
                self.known[x.get("known_as")] = i       # the id under which the lists of the tree know this launch
        measurements.in_company(self.view["numbers"].values(), [x for x in launches if x.get("in_sequence")])
        if self.kept_beside:
            self.view["kept_beside"] = output.exclusions(self.kept_beside, self.ranks, self.where)
        for fields, ns in rows.items():
            *base, binding = fields
            ident = read_lists.row_id(*base, self.instances[binding]["facts"])
            row = dict(zip(F.ROW, (*base, binding[0])), id=ident, day=None, coverage={}, cells={})
            self.view["rows"].append(row)
            self.fill(row, fields, newest_first(ns))
        pairs = self.compare() if self.orders else []
        self.view["widths"] = output.widths(self.view["rows"], pairs)
        remarks.finish(self)
        output.catalogs(self.view)
        for_page.add(self.view, pairs, self.lists)
        return output.page(self.view, self.release_names), pairs, self.where

    def aside(self, word):
        line = read_lists.aside_of(self.lists, word) or {}
        label = line.get("label", word) if word in self.asides else word            # a line with a sign speaks of many words
        return {"views": ["*"], "compare": True, **line, "label": label, "word": word}

    def words(self, *numbers):
        """The words of numbers, each with what the list `asides` says of it, in the order of the list."""
        lines = list(map(self.aside, {word for n in numbers for word in n["asides"]}))
        places = {k: i for i, k in enumerate(self.asides)} if lines else {}
        return sorted(lines, key=lambda w: (places.get(w.get("id"), len(places)), w["word"]))

    def held(self, n, v, scoped=False):
        return selection.holding(self, n, v, scoped)

    def behind(self, n, v):
        return bool(n["asides"] and self.held(n, v))

    def wrong(self, n, m):
        return bool(n["asides"]) and any(w.get("wrong") and m in w.get("measures", (m,)) for w in self.words(n))

    def barred(self, n, m):
        """Does a word of this number keep it from every comparison by this measure?"""
        return bool(n["asides"]) and any((w.get("wrong") or not w["compare"]) and m in w.get("measures", (m,)) for w in self.words(n))

    def missing(self, fields, r, beside=None):
        """Why a runtime has nothing to show in a row. beside: what its newest number says of itself where all of them are kept beside."""
        match = self.match("reasons", machine=fields[0], processor=fields[1], runtime=r, model=fields[2])
        if match: return match["text"]
        bad = self.failures[fields].get(r)
        if bad:
            tied = sorted(bad, key=lambda x: (x.get("set") or "", (x.get("file") or {}).get("mark") or "",
                                               x.get("release") or "", x.get("program") or "", key(x.get("settings"))))
            return self.where[max(tied, key=lambda x: (x.get("day") or "", clock(x)))["id"]]
        labels = self.other[fields[:4], r]
        return beside or ("Measured only with: " + ", ".join(labels.values()) if labels else "Not measured yet")

    def fill(self, row, fields, ns):
        everything = by_runtime(ns)
        ns = [n for n in ns if not n["apart"]]
        pools = by_runtime(ns)
        available = self.available[fields[:2]] | everything.keys() | self.failures[fields].keys()
        for r in sorted(available, key=lambda k: self.rank(["runtime"], [k])):
            ids = [n["id"] for n in selection.by_program(everything.get(r, []))]
            row["cells"][r] = dict(all=ids, best={}, show={}, why={}, beside={})
        whole = {r: Choice(pool, self) for r, pool in pools.items()}
        days = {}
        for choice in whole.values():
            choice.pool("newest")
            for n in choice.history():
                n["history_rep"] = True
        listed = self.ranks["runtime"]
        several = self.catalog["machine"][row["machine"]].get("several")
        within = lambda spec: selection.within(ns, spec, several, whole, self)
        newest = next((s for s in self.view["views"] if s["pick"] == "newest" and not s.get("one_day")), None)
        stands = {r: choice.select(newest).values() for r, choice in within(newest)[1].items()} if newest else {}
        for spec in self.view["views"]:
            v, late, against = spec["id"], {}, spec.get("against", "row")
            permitted, choices = within(spec)
            scope = choices
            if spec.get("one_day"):
                days[v], group, late = selection.shared_day(permitted, spec["apart"], listed, selection.outdated(ns, stands, self), lambda n: self.held(n, v, scoped=True))
                choices = {r: Choice(pool, self) for r, pool in by_runtime(group).items()}
                if against == "group" and self.orders:
                    ids = {n["id"] for n in group}
                    rest = by_runtime(n for n in permitted if n["id"] not in ids)
                    self.outside[row["id"], v] = {r: Choice(g, self).opponents() for r, g in rest.items()}
            scope = choices if against == "group" else scope
            if against != "shown" and self.orders:
                self.strong[row["id"], v] = {r: ch.opponents() for r, ch in scope.items()}
            self.show(row, fields, ns, spec, pools, choices, days.get(v), late)
        for by in (held.get((row["id"], s["id"]), {}) for held in (self.strong, self.outside) for s in self.view["views"]):
            by.update({r: selection.that_stand(pool, row["cells"][r]["show"].values(), self.behind) for r, pool in by.items()})
        row["day"] = days if len(days) > 1 else next(iter(days.values()), None)

    def show(self, row, fields, ns, spec, pools, choices, day, late):
        v, picks, listed = spec["id"], {}, self.ranks["runtime"]
        for r, c in row["cells"].items():
            picks[r] = chosen = choices[r].select(spec) if r in choices else {}
            c["show"][v] = {m: n["id"] for m, n in chosen.items()}
            self.explain(row, fields, r, spec, chosen, pools.get(r, []), r in choices, day, ns, late.get(r))
            for m, n in chosen.items():
                if self.catalog["measure"][m].get("between") is not False:
                    self.shown[fields[:4], v, m].append((row, n))
        ids = {n["id"] for pick in picks.values() for n in pick.values()}
        selected = [n for n in ns if n["id"] in ids]
        if spec.get("one_day"):
            row["coverage"][v] = [sum(bool(picks[r]) for r in picks.keys() & listed.keys()),
                                  sum(bool(row["cells"][r]["all"]) for r in row["cells"].keys() & listed.keys())]
        for r, pick in picks.items():
            row["cells"][r]["beside"][v] = remarks.beside(self, pick, pools.get(r, []), selected, spec, choices.get(r))

    def explain(self, row, fields, r, spec, chosen, pool, present, day, ns, late):
        why, v = row["cells"][r]["why"], spec["id"]
        if not pool:
            why[v] = self.missing(fields, r, next((self.view["numbers"][str(i)]["apart"] for i in row["cells"][r]["all"]), None))
        elif not chosen:
            that_day = F.OLDER_DAY if late is not None else F.OTHER_GROUP if any(n["day"] == day for n in pool) else "Not measured that day"
            several = self.catalog["machine"][row["machine"]].get("several")
            why[v] = F.FAILED if present else that_day if day else selection.no_day(ns, spec["apart"], self.ranks["runtime"], several)
        elif len(chosen) < len(self.catalog["measure"]):
            why[v] = output.absent(chosen, self.catalog["measure"], late or (), self.lists.get("withheld", ()))

    def rules(self, name, machine, processor, measure):
        kind = self.catalog["machine"].get(machine, {}).get("kind")
        places = (machine, "kind:" + kind, "*") if kind else (machine, "*")
        return [s for s in self.lists.get(name, {}).values()
                if name != "forms" or self.orders == ("other" not in s)
                if s.get("machine", "*") in places and s.get("processor", "*") in (processor, "*")
                and s.get("measure", "*") in (measure, "*")]

    def match(self, name, ratio=1, size=None, **fields):
        kind = self.catalog["machine"].get(fields["machine"], {}).get("kind")
        best, line = (), {}
        for spec in self.rules(name, fields["machine"], fields["processor"], fields.get("measure")):
            if name == "allowances" and spec.get("fact") != fields["fact"]: continue
            if name == "reasons" and spec.get("runtime", "*") not in ("*", fields["runtime"]): continue
            score = tuple(3 if spec.get(k) == v else 2 if k == "machine" and kind and spec.get(k) == "kind:" + kind
                          else 1 if spec.get(k, "*") == "*" else 0 for k, v in fields.items())
            if size is not None and spec.get("bytes") and size < spec["bytes"]:
                continue
            if ratio is not None and spec.get("up_to") is not None and Decimal(str(spec["up_to"])) < ratio:
                continue
            if not min(score) or score <= best:
                continue
            if name == "allowances":
                cap = spec.get("runtime") == "*" and spec.get("slower") == "ratio"
                if cap != (fields.get("runtime") == "*"):
                    continue
                return spec
            best, line = score, spec
        return line

    def width(self, n, m):
        return self.match("widths", machine=n["machine"], processor=n["processor"], measure=m, task=n["task"])

    def order_width(self, a, b, m):
        return cautions.width(self, a, b, m)

    def barriers(self, i, j, m, apart, strongest=False):
        ns = self.view["numbers"]
        return tuple(self.blockers(ns[str(i)], ns[str(j)], m, apart, strongest))

    def blockers(self, a, b, m, apart, strongest=False):
        ca, cb = [self.instances[n["condition"]] for n in (a, b)]
        facts = self.lists.get("facts", {})
        if ca != cb:
            keys = ca["when"].keys() | cb["when"].keys()
            for f in [k for k in facts if k in keys] + sorted(keys - facts.keys()):
                if f in self.options.get("across", []): continue
                x, y = [(n["conditions"] or {}).get(f, "not told") for n in (a, b)]
                x, y = ["not told" if v is None else key(v) if isinstance(v, bool) else v for v in (x, y)]
                if (f in ca["when"]) != (f in cb["when"]) or key(x) != key(y):
                    yield f"{facts.get(f, {}).get('label', f)}: {x} beside {y}"
        if not ca["listed"] or not cb["listed"]: yield "this column is not in the list"
        for n in (a, b):
            if n["runtime"] not in self.ranks["runtime"]:
                yield n["runtime"] + " is not in the list"
        if any(measurements.warning(n["values"][m], n["required"]) for n in ((a,) if strongest else (a, b))): yield "too few runs"
        if a["checked"] is False or b["checked"] is False: yield "answers failed the check"
        for word in self.words(a, b):
            if (not word["compare"] or word.get("wrong") or word["compare"] == "both" and not all(word["word"] in n["asides"] for n in (a, b))) and m in word.get("measures", (m,)): yield word["label"]
        yield from cautions.pause(self, a, b, m)
        if any(n["values"][m].get("no_engine") for n in (a, b)):
            yield "no measured prompt speed from the engine"
        outside = [n["runtime"] for n in (a, b) if n["values"][m]["how"] == "outside"]
        if len(outside) == 1 and not self.catalog["runtime"][outside[0]].get("outside_agrees"):
            yield "timed by another clock"
        for f in apart:
            if key(F.fact(a, f)) != key(F.fact(b, f)):
                yield "another " + f

    def duel(self, row, v, m, a, b, apart=(), strongest=False):
        why = list(self.barriers(a["id"], b["id"], m, apart, strongest))
        if m == F.TOTAL and a["reply_tokens"] != b["reply_tokens"]:
            why.append("replies of different length")
        why[:0] = self.missing_lists
        # Keep all barriers in the receipt, but only explain length effects in scope.
        in_scope = (not strongest and a["runtime"] != b["runtime"]
                    and (a["condition"] == b["condition"] or not why))
        effects = self.effects[v] if in_scope else defaultdict(set)
        pair = dict(row=row["id"], view=v, measure=m, a=a["id"], b=b["id"])
        place, width = self.width(a, m), self.order_width(a, b, m)
        outcomes = scoring.outcomes(self, a, b, m, why, effects, pair, width=width)
        if strongest:
            pair["strongest"] = True
        compared = not why
        if len(outcomes) > 1:
            why.append(scoring.UNDECIDED)
        if F.ALLOWANCES_MISSING in why:
            why.remove(F.ALLOWANCES_MISSING)
            why.insert(len(self.missing_lists), F.ALLOWANCES_MISSING)
        pair.update(may=not why, why="; ".join(why), order="open" if why else next(iter(outcomes)))
        if compared:
            if width != place or any(n["values"][m]["how"] == "estimate" for n in (a, b)):
                side, = scoring.outcomes(self, a, b, m, [], defaultdict(set), read=scoring.as_shown)
                if side != pair["order"]:
                    pair["for_best"] = side
            if any("order" in n["values"][m] for n in (a, b)):
                scoring.restate(self, pair, a, b, m, width)
            if in_scope or strongest:
                self.bounds.lay(pair, a, b, m)
            if in_scope:
                self.says[v, m, frozenset((a["id"], b["id"]))] = cautions.keep(self, pair, a, b, m)
            elif near := scoring.near(self, a, b, m):
                scoring.withhold(pair, near)
        return pair

    def challenges(self, row, a, v, m, eligible, two, batch):
        strong = self.strong.get((row["id"], v), {})
        asked = {r: [(self.duel(row, v, m, a, b, strongest=True), b) for b in strong.get(r, {}).get(m, ())] for r in row["cells"] if r != a["runtime"]}
        for r, tried in asked.items():
            c = row["cells"][r]
            p, b = self.bounds.taker(a, tried, m) or next(iter(tried), (None, None))
            if not b or b["id"] == c["show"][v].get(m):
                continue
            yield p
            if not self.bounds.beaten(a, p):
                continue
            label = self.catalog["runtime"][r]["label"]
            for q in batch:         # ahead of the number that this runtime shows, and behind the one that it does not
                if q["may"] and {q["a"], q["b"]} == {a["id"], c["show"][v].get(m)} and scoring.ahead(q) == a["id"]:
                    scoring.withhold(q, hidden := f"{label} has a faster number that is not shown")
                    self.says[v, m, frozenset((q["a"], q["b"]))]["kept"].append(hidden)
            if a["id"] in eligible | two[row["id"], frozenset((a["runtime"], r))]:
                if c["show"][v]:
                    if word := self.notice(row, v, m, b, True):
                        self.took[a["id"], v, m].append(f"{label}: {word}")
                else:
                    row["cells"][a["runtime"]]["beside"][v][remarks.HIDDEN, remarks.not_shown(self, c, v, m, b)].append(m)

    def notice(self, row, v, m, b, took=False, outside=False):
        if not b: return
        c = row["cells"][b["runtime"]]
        i = c["show"][v].get(m)
        if i == b["id"] or (not i and not took): return
        shown = self.view["numbers"].get(str(i or next(iter(c["show"][v].values()), None)))
        if not selection.same_program(shown, b) or F.kept_apart(shown, b, m): return
        if not took:
            p = self.duel(row, v, m, shown, b, strongest=True)
            if (p["order"] if p["why"] else p.get("for_best", p["order"])) != "b":
                return
        word = output.faster(b, shown, m, self.catalog["measure"][m], outside)
        x, y = (n["values"].get(m, {}).get("v") for n in (b, shown))
        if y is None or x != y and (x > y) == (self.catalog["measure"][m]["better"] == "high"):         # not beside a number that is as good or better itself
            c["beside"][v][remarks.FASTER, word].append(m)
        return word

    def compare(self):
        pairs, self.bounds, self.view["orders"] = [], bounds.Bounds(self), True
        views = {s["id"]: s for s in self.view["views"]}
        def order(k):
            return self.rank(F.BASE, k[0]), list(views).index(k[1]), self.rank(["measure"], k[2:])
        for base, v, m in sorted(self.shown, key=order):
            entries = sorted(self.shown[base, v, m], key=lambda t: self.rank(["runtime"], [t[1]["runtime"]]))
            apart = tuple(views[v]["apart"])
            if views[v].get("one_day"): apart = ("day",) + tuple(f for f in apart if f != "day")
            batch, self.everywhere = [], cautions.everywhere(entries)
            for (row, a), (other, b) in combinations(entries, 2):
                if a["runtime"] == b["runtime"]:
                    continue
                pair = self.duel(row, v, m, a, b, apart)
                if row is not other:
                    pair["row_b"] = other["id"]
                batch.append(pair)
            eligible, two = scoring.winners(batch), scoring.between_two(batch, self.view["numbers"], next(iter(self.catalog["runtime"])))
            for row, n in entries:
                k, r = (row["id"], v), n["runtime"]
                best = lambda known: next(iter(known.get(k, {}).get(r, {}).get(m, ())), None)
                self.notice(row, v, m, best(self.strong))
                self.notice(row, v, m, best(self.outside), outside=True)
                batch.extend(list(self.challenges(row, n, v, m, eligible, two, batch)))
            self.bounds.finish(batch, self.view["numbers"], m)
            winners = scoring.winners(batch)
            remarks.mark(self, entries, batch, winners, v, m)
            pairs.extend(batch)
        return pairs

def choose(launches, lists, options=None, made=None, *, source=None, records=None):
    """Use explicit provenance first, then the records folder when supplied."""
    metadata = dict(made or {})
    if source is not None:
        metadata["source"] = source
    metadata["source"] = metadata.get("source") or (Path(records).resolve().name if records else "records")
    return Table(lists, options, metadata).build(launches)

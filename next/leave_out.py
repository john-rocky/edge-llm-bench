"""Private, per-build journal. Only addresses cross back into the checks."""
from collections import Counter, defaultdict
from copy import deepcopy
from datetime import date

REASON = "left out by a check"
NAMES = ("machine", "processor", "model", "condition", "task")


def shown(row):
    for runtime, cell in row.get("cells", {}).items():
        for view, picks in cell.get("show", {}).items():
            for measure, number in picks.items():
                yield view, runtime, measure, number


def receipts(inputs, removed):
    for item in inputs:
        kept = [i for i in item["to"] if i not in removed]
        if kept != item["to"]:
            item["to"] = kept
            if item.get("went") == "duplicate":
                item["why"] += "; " + REASON
            else:
                item["why"] = REASON
                if not kept:
                    item["went"] = "left-out"


def told_of(words, removed):
    """The words beside a number, without those about another number that is left out."""
    return [w for w in words if isinstance(w, str) or w.get("number") not in removed]


class Journal:
    def __init__(self):
        self.passes = []
        self.rows = {}
        self.unshown = set()
        self.parts = {}
        self.releases = set()
        self.numbers = set()
        self.references = set()
        self.original = {}
        self.names = {}
        self.homes = defaultdict(set)
        self.modes = {}
        self.since = {}
        self.day = None

    def begin(self, view, expected, before):
        self.since = {(e["view"], e["row"]): min(e["since"], self.day) for e in before.get("withheld", ())}
        self.modes = {v["id"]: set() for v in view.get("views", ())}
        for row in view.get("rows", ()):
            self.original.setdefault(row["id"], row)
        self.names = self.original | expected
        for row in [*view.get("rows", ()), *expected.values()]:
            rid = row["id"]
            for mode, rt, measure, number in shown(row):
                self.modes.setdefault(mode, set()).add(rid)
                self.homes[number].add((mode, rid))

    def snapshot(self):
        return dict(rows=frozenset(self.rows) | self.unshown, numbers=frozenset(self.numbers),
                    parts=frozenset(self.parts), empty=frozenset(self.empty()),
                    references=frozenset(self.references), releases=frozenset(self.releases))

    def empty(self):
        return {v for v, ids in self.modes.items() if ids and all((v,r) in self.rows for r in ids)}

    def counts(self):
        return {v: len(ids) for v,ids in self.modes.items()}

    def collect(self, findings):
        """Keep all reasons, including several findings on one row in the same pass."""
        was = self.snapshot()
        blocked = False
        for fault in findings:
            text = fault["text"]
            views = fault.get("views", [fault["view"]] if fault.get("view") else [])
            if not views or "*" in views:
                views = self.modes
            number, kind = fault.get("number"), fault.get("of")
            if kind == "new_releases":
                self.releases.add(tuple(fault["at"]))
                continue
            if number is not None:
                number = int(number)
                self.numbers.add(number)
                places = self.homes[number]
                if number in was["numbers"] and fault.get("location"):
                    self.references.add((number, fault["location"]))
            elif kind in ("totals", "list") and views and self.modes.keys() >= set(views):
                for v in views:
                    self.parts.setdefault((v,kind), []).append(text)
                continue
            else:
                row = fault.get("row")
                ids = fault.get("rows") or (row if isinstance(row,list) else [row, fault.get("row_b")])
                places = {(v,r) for v in views for r in ids if r in self.modes.get(v, ())}
                if not places and self.modes.keys() >= set(views):
                    # A stray field can belong to a view in which the row never appeared.
                    for rid in ids:
                        shown_in = {v for v,rows in self.modes.items() if rid in rows}
                        if shown_in:
                            self.unshown.update((v,rid) for v in views)
                            places.update((v,rid) for v in shown_in)
                blocked |= places <= was["rows"]
            for where in sorted(places):
                mode, rid = where
                entry = self.rows.setdefault(where, dict(view=mode, row=rid, since=self.since.get(where, self.day),
                                                        reasons=[], runtimes=set()))
                entry["reasons"].append(text)
                entry["runtimes"].update(fault.get("runtimes") or ([fault["runtime"]] if fault.get("runtime") else []))
        if blocked or self.snapshot() == was or len(self.passes) >= 4:
            return "The new page was not published: " + findings[0]["text"]
        total = sum(self.counts().values())
        if len(self.rows)*2 > total:
            return f"{len(self.rows)} of {total} rows left out, more than half"

    def public(self, view):
        view.pop("differs", None)
        view.pop("withheld_day", None)
        view["withheld"] = [{k: entry[k] for k in ("view","row","since")}
                            for _,entry in sorted(self.rows.items())]
        view["withheld_of"] = self.counts()
        view["withheld_parts"] = [dict(view=v, of=k) for v,k in sorted(self.parts)]

    def filter(self, source, pairs, inputs):
        """Always start from the original choices, even after a second finding."""
        view = deepcopy(dict(source, rows=list(self.original.values())))
        self.public(view)
        if self.releases and not (self.rows or self.parts or self.numbers):
            self.scrub(view)
            return view, deepcopy(pairs), deepcopy(inputs)
        empty = self.empty()
        for rid, row in self.names.items():
            if rid not in self.original:
                view["rows"].append(dict(id=rid, cells={}, **{k: row[k] for k in NAMES}))
        for row in view["rows"]:
            rid = row["id"]
            lost = {v for v in self.modes if (v,rid) in self.rows}
            if not lost:
                continue
            clear = lost | {v for v,r in self.unshown if r == rid}
            row.update({k: self.names[rid][k] for k in NAMES})
            if "day" in clear and isinstance(row.get("day"), str):
                del row["day"]
            groups = [row.get(k) for k in ("coverage","day","open","undecided")]
            for k in ("gap","refused"):
                groups.extend(row.get(k, {}).values())
            for cell in row["cells"].values():
                if lost == self.modes.keys():
                    cell.pop("why", None)
                # Empty cells still need their reasons in views that lost nothing.
                for mode in lost:
                    cell.get("why", {}).pop(mode, None)
                groups.extend(cell.get(k) for k in ("show","beside","best"))
                for k in ("best_in","beside_in"):
                    groups.extend(cell.get(k, {}).values())
                if "newest" in lost:
                    cell.pop("history", None)
                    cell.pop("memory_history", None)
            for group in groups:
                if isinstance(group, dict):
                    for mode in clear:
                        group.pop(mode, None)
        for kind in ("totals", "list"):
            for mode,value in list(view.get(kind, {}).items()):
                if mode in empty or (mode,kind) in self.parts:
                    del view[kind][mode]
                elif kind == "list":
                    view[kind][mode] = [r for r in value if (mode,r) not in self.rows]
                else:
                    view[kind][mode] -= sum(v == mode and r in self.modes[mode] for v,r in self.rows)
            if view.get(kind) == {}:
                del view[kind]
        self.scrub(view)
        pairs = [p for p in pairs if p.get("a") not in self.numbers and p.get("b") not in self.numbers
                 and not any((p.get("view"),p.get(k)) in self.rows for k in ("row","row_b"))]
        inputs = deepcopy(inputs)
        receipts(inputs, self.numbers)
        return view, pairs, inputs

    def scrub(self, view):
        """Also cover references introduced after filtering, e.g. by a placer."""
        if self.releases and "new_releases" in view:
            from .check.releases import address
            entries = view.pop("new_releases")
            if isinstance(entries, list):
                kept = [e for e in entries if address(e) not in self.releases]
                if kept:
                    view["new_releases"] = kept
        if self.releases and not (self.numbers or self.rows):
            return
        for i in self.numbers:
            view["numbers"].pop(str(i), None)
        unlisted = {r["id"] for r in view.get("runtimes", ()) if r.get("listed") is False}
        for row in view.get("rows", ()):
            touched = any(self.numbers.intersection(cell.get("all", ())) for cell in row["cells"].values())
            for cell in row["cells"].values():
                for field in ("all","history","memory_history"):
                    if field in cell:
                        cell[field] = [i for i in cell[field] if i not in self.numbers]
                for mode, picks in list(cell.get("show", {}).items()):
                    if (mode,row["id"]) in self.rows:
                        del cell["show"][mode]
                    elif self.numbers.intersection(picks.values()):
                        cell["show"][mode] = {m:i for m,i in picks.items() if i not in self.numbers}
                # No word is left that tells of such a number.
                if "beside" in cell:
                    left = {mode: told_of(words, self.numbers) for mode, words in cell.pop("beside").items()}
                    if left := {mode: words for mode, words in left.items() if words}:
                        cell["beside"] = left
            if touched or any(None in c.get("all", ()) for c in self.names.get(row["id"],row)["cells"].values()):
                cells = [c for rt,c in row["cells"].items() if rt not in unlisted]
                for mode in row.get("coverage", {}):
                    row["coverage"][mode] = [sum(bool(c.get("show", {}).get(mode)) for c in cells), sum(bool(c.get("all")) for c in cells)]
        # The name of a prompt clock in a row head follows the readings that are left.
        from .for_page import _clocks
        for row in view.get("rows", ()):
            _clocks(row, view["numbers"])
        for field in ("changes","unsettled"):
            if field in view:
                view[field] = [c for c in view[field] if ("newest",c["row"]) not in self.rows
                               and not self.numbers.intersection((c.get("from"), c.get("to")))]

    def report(self):
        rows, old = [], []
        sums = {field: Counter() for field in ("machine", "model", "runtime")}
        kept = {r for v,ids in self.modes.items() for r in ids if (v,r) not in self.rows}
        remaining = {k:{self.names[r][k] for r in kept} for k in ("machine","model")}
        for (mode,rid), entry in sorted(self.rows.items()):
            names = {field:self.names[rid].get(field) for field in NAMES}
            hidden = defaultdict(set)
            for row in (self.original.get(rid, {}), self.names[rid]):
                for v,rt,m,_ in shown(row):
                    if v == mode and rt not in entry["runtimes"]:
                        hidden[rt].add(m)
            named = sorted(entry["runtimes"]) or ["none named"]
            sums["runtime"].update(named)
            for field in remaining:
                sums[field][names[field]] += 1
            rows.append(dict(entry, **names, runtimes=named, hidden={rt:sorted(ms) for rt,ms in hidden.items()}))
            if (date.fromisoformat(self.day) - date.fromisoformat(entry["since"])).days >= 2:
                old.append(dict(view=mode, row=rid, since=entry["since"]))
        return dict(day=self.day, rows=rows, count=len(rows), passes=self.passes,
                    parts=[dict(view=v, of=k, reasons=reasons) for (v,k),reasons in sorted(self.parts.items())],
                    numbers=sorted(self.numbers), three_days=old,
                    **{"by_"+f: c for f,c in sums.items()},
                    **{"lost_"+f+"s": sorted(sums[f].keys()-left) for f,left in remaining.items()})

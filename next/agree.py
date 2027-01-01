"""Compare external measurements with the numbers displayed by newest."""
import argparse, csv, gzip, json, re, sys, zlib
from collections import Counter, defaultdict
from contextlib import contextmanager
from decimal import Decimal as D, getcontext, localcontext
from itertools import product
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from next.read_lists import layers, read, release_of, release_text  # noqa: E402: this file also runs by itself, from any folder
from next.output import formatted

KINDS = "machine processor model task runtime measure".split()
REQUIRED = KINDS + ["source", "value", "unit"]
MATCH = ("release", "file", "file_mark")
NAMED = "bits draft reply context release file".split()
FIELDS = "source line verdict sure ours our_value their_value percent width differs not_named fits why".split()
SKIP, HIGH, LOW = "not compared", "ours higher", "ours lower"
PERCENT = dict(digits=[[99.95, 0], [9.995, 1], [0, 2]])
UNITS = {s: (kind, factor) for kind, factor, names in [
    ("speed", 1, "tokens/s|tok/s|tokens/sec|tok/sec|t/s|tps|tokens per second"),
    ("time", 1, "ms|millisecond|milliseconds"), ("time", 1000, "s|sec|second|seconds"),
    ("size", 10**6, "mb|megabyte|megabytes"), ("size", 2**30, "gib|gibibyte|gibibytes")
] for s in names.split("|")}

@contextmanager
def at(path, line=1):
    try:
        yield
    except (ValueError, ArithmeticError, OSError, EOFError, LookupError, TypeError, AttributeError, csv.Error, zlib.error) as e:
        if isinstance(e, json.JSONDecodeError): line += e.lineno - 1
        print(f"{path}:{line}: {' '.join(str(e).splitlines())}", file=sys.stderr)
        raise SystemExit(2)

def tsv(path, required):
    with at(path):
        raw = path.read_bytes().removeprefix(b"\xef\xbb\xbf").splitlines(keepends=True)
        rows = csv.reader((b.decode() for b in raw), delimiter="\t", strict=True)
        header = next(rows, [])
        while header and not header[-1]: header.pop()
        if set(required) - set(header): raise ValueError("need columns " + ", ".join(required))
        if len(set(header)) != len(header): raise ValueError("duplicate columns")
    while rows.line_num < len(raw):
        line = rows.line_num + 1
        with at(path, line):
            fields = next(rows)
            if len(fields) < len(header) or any(fields[len(header):]): raise ValueError("wrong number of fields")
            yield line, dict(zip(header, fields))

def overlay(folders, name, keys):
    result = {}
    for folder in folders:
        path, seen = folder / (name + ".jsonl"), set()
        with at(path):
            rows = path.read_bytes().splitlines() if path.exists() else []
        for i, raw in enumerate(rows, 1):
            if not raw.strip(): continue
            with at(path, i):
                item = json.loads(raw, parse_float=str, parse_constant=decimal)
                key = tuple(item[k] for k in keys)
                if key in seen: raise ValueError(f"duplicate key {key}")
                seen.add(key)
                if name == "measures" and not item.get("out") and item.get("digits") is None:
                    raise ValueError(f"Missing digits for {item['id']}")
                if name == "measures" and item.get("unit"): unit(item["unit"])
                if item.get("out"): result.pop(key, None)
                elif name == "widths" and min(decimal(item["percent"]), decimal(item.get("least", 0))) < 0:
                    raise ValueError("negative width")
                else: result[key] = item
    return result

def width(widths, machine, processor, measure, task):
    choices = [machine["id"]]
    if machine.get("kind"): choices.append("kind:" + machine["kind"])
    keys = product(choices + ["*"], (processor, "*"), (measure, "*"), (task, "*"))
    return next((widths[k] for k in keys if k in widths), {})

def decimal(x):
    if not re.fullmatch(r"[+-]?(?:(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?", str(x)):
        raise ValueError(f"invalid number {x}")
    getcontext().prec = max(getcontext().prec, 2 * len(str(x)) + 64)
    return D(str(x).replace(",", ""))

def pretty(value, measure):
    return "?" if value is None else formatted(D(str(value)), measure)

class Line(dict):
    def versus(self):
        return f"{pretty(self['our_value'], self.measure)} vs {pretty(self['their_value'], self.measure)}"

def unit(s):
    if s in ("Mb", "Gib") or s.lower() not in UNITS: raise ValueError(f"unknown unit {s!r}")
    return UNITS[s.lower()]

def normal(name):
    return re.sub(r"[\s._\u2010-\u2015-]", "", name.casefold())

def fact(key, value):
    if key == "bits" and (digits := re.search(r"\d+", str(value))): return str(int(digits[0]))
    if key == "draft": return "no" if str(value).lower() in ("no", "none", "false", "0") else "yes"
    return str(value).lower() if isinstance(value, bool) else str(value)

def describe(key, value):
    return f"{value} bit" if key == "bits" else f"{key} {value}"

def same(key, a, b):
    if key == "release" and a and b: return release_text(a.casefold()) == release_text(b.casefold())
    return a == b

def metadata(n):
    file = n.get("file") or {}
    fields = dict(file=file.get("name"), file_mark=file.get("mark"))
    fields.update({k: n.get(k) for k in ("release", "context", "system", "day")})
    if fields["context"] == "usual": del fields["context"]
    fields.update({"settings." + k: v for k, v in (n.get("settings") or {}).items()})
    return {k: fact(k, v) for k, v in fields.items() if v not in (None, "")}

def told(d, lists, runtime):
    """What a line names beside the conditions, by the names of metadata(). A release can carry its build in its text."""
    theirs = {k: d.get(k) for k in (*MATCH, "day", "context", "system")}
    for pair in d.get("settings", "").split(";"):
        if pair.strip():
            k, v = pair.split("=", 1)
            theirs["settings." + k.strip()] = v.strip()
    text = theirs["release"] or ""
    if whole := next((f for t in (text, text.casefold()) if (f := release_of(lists, runtime, t))[1]), None):
        if theirs.get("settings.build") not in (None, whole[1]): raise ValueError(f"two builds: {whole[1]} in the release, {theirs['settings.build']} in the settings")
        theirs["release"], theirs["settings.build"] = whole
    return theirs

def split(words, m):
    """(the texts that name no measure, the texts of the entries that name this one)"""
    return ([w if isinstance(w, str) else w["text"] for w in words if isinstance(w, str) or not w.get("measure")],
            [w["text"] for w in words if not isinstance(w, str) and w.get("measure") == m])

def confidence(r, theirs, n):
    ours = metadata(n)
    changed = [k for k in ours if theirs.get(k) and not same(k, ours[k], theirs[k])]
    r["differs"] = "; ".join(f"{k}: theirs {theirs[k]}, ours {ours[k]}" for k in changed)
    r["sure"] = "differs" if set(changed) - {"day"} else "not named" if r["not_named"] else "same"
    return changed

def verdict(n, m, t, w, words=None):
    value = (n.get("values") or {}).get(m) or {}
    v = value.get("v")
    for word in n.get("words", []) if words is None else words:
        if re.fullmatch(r"\d+ of \d+ (runs|passes)", word): return SKIP, v, word
    if v is None or decimal(v) <= 0: return SKIP, None, "no value for " + m
    if not w: return SKIP, v, "no width is known"
    factor, least = 1 + decimal(w["percent"]) / 100, decimal(w.get("least", 0))
    lo, hi = (value.get("low"), value.get("high")) if value.get("how") == "estimate" else (v, v)
    if lo is not None and decimal(lo) > max(t * factor, t + least): return HIGH, v, ""
    if hi is not None and t > max(decimal(hi) * factor, decimal(hi) + least): return LOW, v, ""
    return "agree", v, ""

class Table:
    def __init__(self, view, folders, names, lists=None):
        self.lists = lists or {}
        self.numbers = {int(i): n for i, n in view["numbers"].items()}
        self.catalog = {k: {o["id"]: o for o in view[k + "s"]} for k in KINDS}
        self.cells, self.names, self.beside = defaultdict(list), defaultdict(set), {}
        self.labels = {m: o.get("label", m) for m, o in self.catalog["measure"].items()}
        self.widths = overlay(folders, "widths", "machine processor measure task".split())
        for (m,), item in overlay(folders, "measures", ["id"]).items():
            if m in self.catalog["measure"]: self.catalog["measure"][m] = self.catalog["measure"][m] | item
        for k, items in self.catalog.items():
            if len(items) != len(view[k + "s"]): raise ValueError("duplicate " + k)
            for i, o in items.items():
                if k == "measure" and o.get("unit"): unit(o["unit"])
                if k == "measure" and o.get("digits") is None: raise ValueError(f"Missing digits for {i}")
                self.names[k, "id", normal(i)].add(i)
                self.names[k, "label", normal(o.get("label", i))].add(i)
        for line, a in (tsv(names, ["kind", "theirs", "ours"]) if names else ()):
            with at(names, line):
                k = a["kind"].strip().lower()
                if k not in KINDS: raise ValueError("unknown kind " + k)
                self.names[k, "alias", normal(a["theirs"])].add(a["ours"].strip())
        self.facts = set(NAMED[:4]).union(*(n.get("conditions") or {} for n in self.numbers.values()))
        self.facts.difference_update(REQUIRED, MATCH, ("day", "note", "runs", "settings", "system"))
        for row in view["rows"]:
            for runtime, cell in row["cells"].items():
                key = tuple(row[k] for k in KINDS[:4]) + (runtime,)
                if any(i not in self.catalog[k] for k, i in zip(KINDS, key)): raise ValueError(f"bad row {key}")
                self.cells[key].append(cell)
                shown = cell.get("show", {}).get("newest", {})
                if set(shown) - self.labels.keys() or (set(shown.values()) | set(cell.get("history", []))) - set(cell.get("all", [])):
                    raise ValueError(f"bad reference in {key}")
                for m, ref in shown.items(): self.beside[ref, m] = cell.get("beside", {}).get("newest", [])
                for ref in cell.get("all", []):
                    if self.numbers[ref]["runtime"] != runtime: raise ValueError(f"wrong runtime for {ref}")

    def judge(self, i, m, t, w):
        n, prefix = self.numbers[i], self.labels[m] + ": "
        beside, near = split(self.beside.get((i, m), []), m)
        words, own = split(n["words"], m) if "words" in n else (beside, near)
        warnings = [s.removeprefix(prefix) for s in own + near] + [s[len(prefix):] for s in words + beside if s.startswith(prefix)]
        return verdict(n, m, t, w, words + warnings)

    def resolve(self, d, notes):
        result = []
        for k in KINDS:
            name = d.get(k, "")
            key = normal(name)
            exact = {name} if name in self.catalog[k] else set()
            ids = self.names[k, "alias", key] or exact or self.names[k, "id", key] or self.names[k, "label", key]
            matches = sorted(ids) if ids <= self.catalog[k].keys() else []
            if not matches: return notes.append(f'we have no {k} called "{name}"')
            if len(matches) > 1:
                more = f" and {len(matches)-5} more" if len(matches) > 5 else ""
                return notes.append(f'we have several {k}s called "{name}": ' + ", ".join(matches[:5]) + more)
            result.append(matches[0])
        return tuple(result)

    def lookup(self, cells, m, d, notes):
        shown = [(i, c) for c in cells if (i := c.get("show", {}).get("newest", {}).get(m)) is not None]
        if not shown:
            reasons = (why.get(view) for why in (c.get("why", {}) for c in cells) for view in ("newest", "*"))
            told = (reason.get(m) if isinstance(reason, dict) else reason for reason in reasons)       # one for the cell, or one for each measure
            return notes.append(next(filter(None, told), "not in our table"))
        conflicts, missing, kept = defaultdict(list), {}, []
        for i, c in shown:
            facts, unknown, ok = self.numbers[i].get("conditions") or {}, [], True
            for k in sorted(self.facts.intersection(d)):
                if k == "context" and facts.get(k) in (None, "usual"):
                    if k not in metadata(self.numbers[i]): unknown.append(k)
                    continue
                if facts.get(k) in (None, "", "not said"): unknown.append(k)
                elif fact(k, facts[k]) != fact(k, d[k]):
                    conflicts[k].append(describe(k, fact(k, facts[k])))
                    ok = False
            if ok:
                kept.append((i, c))
                missing.update(dict.fromkeys(unknown))
        if not kept:
            return notes.extend(f"they measured {describe(k, fact(k, d[k]))}, ours are {', '.join(v)}"
                                for k, v in conflicts.items())
        notes.extend("we do not say our " + k for k in missing)
        if len(kept) > 1: return [i for i, c in kept]
        i, c = kept[0]
        def of(refs, *facts):
            return [ref for ref in refs if all(same(k, d[k], metadata(self.numbers[ref]).get(k)) for k in facts if k in d)]
        # The release and the build first, a file only inside them: a name of a file on their disk is no word against the build that they told.
        found = of([i] + c.get("history", []) + c["all"], "release", "settings.build") or [i]
        return (of(found, *MATCH) or found)[:1]

    def details(self, i):
        n = self.numbers[i]
        info = {k: fact(k, v) for k, v in (n.get("conditions") or {}).items() if v is not None} | metadata(n)
        if isinstance(h := n.get("draft"), (str, dict)): info["helper"] = h if isinstance(h, str) else h.get("name")
        info.update({k: n[k] for k in ("program", "unit") if n.get(k)})
        return info

    def hints(self, cells, refs, m, t, w):
        base, choices = self.details(refs[0]), []
        for i in refs[1:]:
            other = self.details(i)
            base = {k: v for k, v in base.items() if same(k, other.get(k), v)}
        for i in dict.fromkeys(i for c in cells for i in c.get("all", [])):
            word, v, _ = self.judge(i, m, t, w)
            if word != "agree": continue
            other = self.details(i)
            changes = [describe(k, other.get(k, "unknown")) for k in sorted(base.keys() | other.keys())
                       if not same(k, other.get(k), base.get(k))]
            choices.append((len(changes), f"{pretty(v, self.catalog['measure'][m])} ({', '.join(changes) or 'same recorded details'})"))
        fits = [text for _, text in sorted(choices, key=lambda p: p[0])[:3]]
        return "fits: " + "; ".join(fits) if fits else "none of our numbers for this model fits"

    def compare(self, r, d, notes):
        (kind, scale), value = unit(d.get("unit", "")), decimal(d.get("value", 0))
        if not (ids := self.resolve(d, notes)): return
        machine, processor, _, task, _, m = ids
        r.measure = self.catalog["measure"][m]
        target, divisor = unit(r.measure["unit"])
        if kind != target: raise ValueError("incompatible units")
        cells, t = self.cells[ids[:-1]], value * scale / divisor
        theirs = told(d, self.lists, ids[4])
        refs = self.lookup(cells, m, d | {k: v for k, v in theirs.items() if v}, notes)
        if not refs: return
        if t <= 0: return notes.append("no positive value")
        r["their_value"] = str(t)
        w = width(self.widths, self.catalog["machine"][machine], processor, m, task)
        r["width"] = str(w.get("percent", ""))
        if len(refs) > 1:
            differing = [k for k in sorted(self.facts) if len({self.details(i).get(k) for i in refs}) > 1]
            options = [", ".join(describe(k, self.details(i).get(k, "unknown")) for k in differing)
                       + " " + pretty(self.judge(i, m, t, w)[1], r.measure) for i in refs]
            notes.insert(0, "they do not say which: ours are " + ", ".join(options))
        else:
            r["ours"], n = refs[0], self.numbers[refs[0]]
            changed = confidence(r, theirs, n)
            word, v, reason = self.judge(refs[0], m, t, w)
            r.update(verdict=word, our_value=str(v) if v is not None else "")
            if reason: return notes.insert(0, reason)
            if w["machine"] == "*": notes.append("width of this machine not measured")
            r["percent"] = str((decimal(v) - t) * 100 / t)
        if r["verdict"] != "agree": r["fits"] = self.hints(cells, refs, m, t, w)
        # A number near theirs that another build made is no witness for ours: the line says so, and the number gets no word of it.
        return None if len(refs) == 1 and "settings.build" in changed else m

def report(table, path):
    lines, numbers = [], {}
    for line, raw in tsv(path, REQUIRED):
        with at(path, line), localcontext():
            d = {k: v.strip() for k, v in raw.items() if v.strip()}
            r, notes = Line.fromkeys(FIELDS, ""), []
            r.update(line=line, source=raw["source"], theirs=raw, verdict=SKIP, their_value=raw["value"])
            r["not_named"] = ", ".join(k for k in NAMED if k not in d and not (k == "file" and "file_mark" in d))
            m = table.compare(r, d, notes)
            r["why"] = "; ".join(notes)
            lines.append(r)
            if r["verdict"] != SKIP and m:
                word = "agrees" if r["verdict"] == "agree" else r["verdict"]
                item = numbers.setdefault(str(r["ours"]), {}).setdefault(m, dict(word=word, lines=[]))
                if word != item["word"]: item["word"] = "both"
                item["lines"].append(line)
    return dict(lines=lines, counts=Counter(r["verdict"] for r in lines), numbers=numbers)

def markdown(lines, counts, **_):
    page = [f"{len(lines):,} lines, {len(lines)-counts[SKIP]:,} compared: {counts['agree']:,} agree, "
            f"{counts[HIGH]:,} ours higher, {counts[LOW]:,} ours lower."]
    gaps = [r for r in lines if r["verdict"] in (HIGH, LOW)]
    reasons, hints = Counter(r["why"] for r in lines if r["verdict"] == SKIP), defaultdict(dict)
    for r in lines:
        if r["verdict"] == SKIP and r["fits"]: hints[r["why"]][" · " + r["fits"]] = None
    gaps.sort(key=lambda r: (r["sure"] != "same", -abs(D(r["percent"]))))
    limit = 59 - min(15, len(reasons)) if reasons else 59
    for r in gaps[:limit - (len(gaps) > limit)]:
        info = [r["sure"] if r["sure"] != "not named" else "", r["differs"],
                "not named " + r["not_named"] if r["not_named"] else "", r["why"], r["fits"]]
        page.append(f"- {r['source']} line {r['line']} · #{r['ours']} {r.versus()} · "
                    f"{r['verdict']} {pretty(abs(D(r['percent'])), PERCENT)}% · " + " · ".join(filter(None, info)))
    if len(gaps) > limit: page.append(f"- {len(gaps)-limit+1:,} more differences")
    room = 60 - len(page)
    for why, n in reasons.most_common(room - (len(reasons) > room)):
        page.append(f"- {n:,} not compared · {why}" + "".join(hints[why]))
    if len(reasons) > room: page.append(f"- {len(reasons)-room+1:,} more reasons")
    return "\n".join(" ".join(s.splitlines()) for s in page) + "\n"

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for k in ("view", "names", "theirs", "out"):
        parser.add_argument("--" + k, type=Path, required=k != "names")
    parser.add_argument("--lists", type=Path, action="append", default=[])
    a = parser.parse_args()
    folders = layers(*a.lists)
    with at(folders[-1]): lists = read(*folders, broken="keep")     # only how a release's text carries its build
    with at(a.view):
        with (gzip.open if a.view.suffix == ".gz" else open)(a.view, "rt", encoding="utf-8-sig") as f:
            table = Table(json.load(f, parse_float=str, parse_constant=decimal), a.lists, a.names, lists)
    data = report(table, a.theirs)
    with at(a.out):
        a.out.mkdir(parents=True, exist_ok=True)
        (a.out / "agree.md").write_text(markdown(**data), encoding="utf-8")
        (a.out / "agree.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        with (a.out / "agree.tsv").open("w", encoding="utf-8", newline="") as f:
            writer = csv.writer(f, delimiter="\t")
            writer.writerows([FIELDS] + [[r[k] for k in FIELDS] for r in data["lines"]])

if __name__ == "__main__": main()

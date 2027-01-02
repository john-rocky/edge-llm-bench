#!/usr/bin/env python3
"""Compare the observable output of a contract 1, 2 or 3 page with its input.

Only the bridge runs page code. Expectations (including the order, chosen
number, highlighting, precision and day) are computed here in Python.
"""
import argparse
import collections
import contextlib
import signal
import datetime
import gc
import html
import json
import math
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unicodedata
from concurrent.futures import ProcessPoolExecutor
from decimal import Decimal, ROUND_HALF_UP, localcontext
from fractions import Fraction
from functools import lru_cache
from html.parser import HTMLParser
from itertools import product
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit


AXES = ("machine", "processor", "task")
DECODE = "decode_tps"
CHOICES = AXES + ("measure", "view", "compare")
KNOWN = set("runtime release label day began runs passes file draft context settings values "
            "answers command source words notes first_text".split())
DATE = re.compile(r"\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)"
                  r"\s+(\d{1,2})\b(?:,?\s+(\d{4})\b)?")
VOID = set("area base br col embed hr img input link meta param source track wbr".split())


def clean(value):
    return " ".join(str(value).split())


def short(value):
    s = clean(value)
    return repr(s if len(s) <= 165 else s[:80] + " … " + s[-80:])


class Report:
    def __init__(self, buffered=False):
        self.state = {}
        self.measure = None
        self.count = self.places = self.lines = 0
        self.buffered = buffered
        self.asked = collections.defaultdict(set)
        self.destinations = {}
        self.examples = {}
        self.kinds = collections.Counter()
        self.first = []
        self.findings = []
        self.bad_releases = set()
        self.line = None

    def record(self, kind, message):
        if not self.buffered:
            if self.count <= 40:
                print(message)
            return
        if len(self.first) < 40:
            self.first.append(message)
        if len(self.examples) < 40:
            self.examples.setdefault(kind, message)

    def merge(self, other):
        for kind, keys in other.asked.items():
            self.asked[kind].update(keys)
        self.destinations.update(other.destinations)
        self.count += other.count
        # A bad paragraph may recur in many draws. Leave out its entry once.
        for fault in other.findings:
            if fault.get("of") == "new_releases":
                at = tuple(fault["at"])
                if at in self.bad_releases:
                    continue
                self.bad_releases.add(at)
            self.findings.append(fault)
        self.kinds.update(other.kinds)
        self.places += other.places
        self.first.extend(other.first[:40-len(self.first)])
        for kind, message in other.examples.items():
            if len(self.examples) < 40:
                self.examples.setdefault(kind, message)

    def flush(self):
        # Reserve one slot per diagnostic before filling with repeats.
        chosen = list(self.examples.values())
        skip = collections.Counter(chosen)
        for message in self.first:
            if skip[message]:
                skip[message] -= 1
            else:
                chosen.append(message)
        for message in chosen[:40]:
            print(message)

    def fault(self, field, got, want, row=None, runtime=None, *, element=None, release_at=None):
        self.count += 1
        kind = re.sub(r"\d+", "#", field)
        kind = re.sub(r"^(letter title|data-mark text) [a-z]+$", r"\1", kind)
        kind = re.sub(r"^browser file:\S+ ", "browser ", kind)
        self.kinds[kind] += 1
        ctx = dict.fromkeys(CHOICES + ("model", "condition", "id"), "-")
        ctx.update(self.state)
        if row:
            ctx.update(row)
        if self.measure:
            ctx["measure"] = self.measure
        ctx["runtime"] = runtime if runtime is not None else "-"
        keys = AXES + ("id", "model", "condition", "runtime", "measure", "view", "compare")
        location = " ".join(f"{k}={clean(ctx[k])}" for k in keys)
        for k in ("sort", "by", "find", "open", "changes", "colour"):
            if self.state.get(k):
                location += f" {k}={short(self.state[k])}"
        # A long working path can push the reason for a failed run out
        # of both ends of a shortened message.
        observed = repr(clean(got)) if field == "could not check" else short(got)
        expected = short(want)
        if observed == expected and clean(got) != clean(want):
            # A changed entry in the middle of a long list can disappear at both ends.
            i = len(os.path.commonprefix((clean(got), clean(want))))
            near = slice(max(0, i-32), i+125)
            observed, expected = short(clean(got)[near]), short(clean(want)[near])
        message = f"{location} {clean(field)} saw {observed}, expected {expected}"
        finding = dict(text=message)
        if self.state.get("view"):
            finding["views"] = [self.state["view"]]
        if runtime and runtime != "*":
            finding["runtimes"] = [runtime]
        # Headers, footers and table-wide counts use the first row only for context.
        rid = (row or {}).get("id") if self.line is None else self.line
        while element and not rid:
            rid = element.attrs.get("data-line") or element.attrs.get("data-details")
            element = element.parent
        if rid:
            finding["row"] = rid
        elif field.startswith("table lines"):
            finding["of"] = "list"
        if release_at is not None:
            finding = dict(of="new_releases", at=release_at, text=message)
        self.findings.append(finding)
        self.record(kind, message)

    def same(self, field, got, want, *where):
        if got != want:
            self.fault(field, got, want, *where)

    def wording(self, field, got, want, *where):
        """Show the offending words even in the middle of a very long list."""
        got, want = clean(got), clean(want)
        if got != want:
            i = len(os.path.commonprefix((got, want)))
            near = slice(max(0, i-32), i+125)
            self.fault(field, got[near], want[near] or "end of text", *where)


class Element:
    __slots__ = ("tag", "attrs", "children", "parent")

    def __init__(self, tag, attrs, parent=None):
        self.tag, self.attrs, self.parent = tag, dict(attrs), parent
        self.children = []

    def elements(self):
        return [e for e in self.children if isinstance(e, Element)]

    def has(self, name):
        return name in self.attrs.get("class", "").split()

    def inside(self, tag=None, skip=()):
        for c in self.children:
            if isinstance(c, Element) and c.tag not in skip:
                if tag is None or c.tag == tag:
                    yield c
                yield from c.inside(tag, skip)

    def ancestor(self, tag):
        e = self.parent
        while e and e.tag != tag:
            e = e.parent
        return e

    def strings(self, skip=()):
        for c in self.children:
            if isinstance(c, str):
                yield c
            elif c.tag not in ("script", "style", "template") and c.tag not in skip:
                yield from c.strings(skip)

    def text(self, skip=()):
        return clean(" ".join(self.strings(skip)))


@lru_cache(maxsize=256)
def conceals(style):
    """Inline declarations can hide a whole subtree even in the Node draw."""
    style = re.sub(r"/\*.*?\*/|\s+", "", style.lower(), flags=re.S).replace("!important", "")
    for declaration in style.split(";"):
        prop, _, value = declaration.partition(":")
        if (prop == "display" and value == "none" or
                prop == "visibility" and value in ("hidden", "collapse") or
                prop == "content-visibility" and value == "hidden" or
                prop in ("opacity", "font-size", "width", "height", "max-height", "max-width",
                         "scale") and re.fullmatch(r"[+-]?(?:0+\.?0*|\.0+)(?:[a-z]+|%)?", value) or
                prop in ("color", "-webkit-text-fill-color") and
                (value == "transparent" or re.fullmatch(r"#[a-f0-9]{3}0|#[a-f0-9]{6}00", value) or
                 re.search(r"(?:/|^(?:rgba?|hsla?)\([^,]*,[^,]*,[^,]*,)0(?:\.0+)?%?\)$", value)) or
                prop in ("transform", "filter") and re.search(r"(?:scale[xy]?|opacity)\(0(?:%|\.0+)?[,)]", value) or
                prop in ("transform", "translate") and re.search(r"-\d{3,}px", value) or
                prop in ("clip", "clip-path") and value != "none" or
                prop in ("left", "top", "text-indent") and re.match(r"-\d{3,}px", value)):
            return True
    return False


class Document(HTMLParser):
    """Small tree of the elements and text needed here. Keep nested tables separate."""
    def __init__(self, html):
        super().__init__()
        self.root = self.current = Element("", {})
        self.tags = collections.defaultdict(list)
        self.origins = collections.defaultdict(list)
        self.hidden = []
        self.best = []
        self.duplicates = []
        self.feed(html)
        self.close()

    def handle_starttag(self, tag, attrs):
        # Also accept omitted end tags of cells, rows, row groups and options.
        if tag in ("td", "th", "tr", "thead", "tbody", "tfoot", "option"):
            stop = ("select", "datalist") if tag == "option" else ("table",)
            p = self.current
            while p.parent and p.tag not in stop:
                if ((tag == "option" and p.tag == "option") or
                    (tag in ("td", "th") and p.tag in ("td", "th")) or
                    (tag == "tr" and p.tag == "tr") or
                    (tag in ("thead", "tbody", "tfoot") and p.tag in ("thead", "tbody", "tfoot"))):
                    self.current = p.parent
                    break
                if tag in ("td", "th") and p.tag == "tr":
                    break
                p = p.parent
        e = Element(tag, ((k, v or "") for k, v in attrs), self.current)
        self.tags[tag].append(e)
        a = e.attrs
        if len(attrs) != len(a):
            # HTML keeps the first occurrence, unlike dict().
            a.update((k, v or "") for k, v in reversed(attrs))
            if any(a[k] != (v or "") for k, v in attrs):
                self.duplicates.append((tag, attrs))
        if "class" in a and e.has("best"):
            self.best.append(e)
        if ("hidden" in a or "inert" in a or a.get("aria-hidden", "").strip().lower() == "true"
                or "style" in a and conceals(a["style"]) or tag == "template"
                or tag == "input" and a.get("type", "").lower() == "hidden"):
            self.hidden.append(e)
        for key in a:
            if key in {"style", "title", "aria-label", "aria-labelledby", "aria-description", "role",
                       "id", "aria-describedby", "aria-details",
                       "data-change", "data-left", "data-differ", "data-set", "data-part",
                       "data-line", "data-details", "data-folded", "data-row", "data-history",
                       "data-more-of", "data-about", "data-apart", "data-link", "data-place",
                       "data-theme-button", "data-note", "data-gap", "data-mark", "data-alone",
                       "data-on", "data-compared-more", "data-behind", "data-not-yet", "data-yet", "data-way",
                       "data-said", "data-star", "data-stars", "data-common", "data-less", "data-compared",
                       "data-differs", "data-differs-count", "data-width", "data-since",
                       "data-what", "data-unsettled", "data-colour", "data-withheld",
                       "data-left-out", "data-number", "data-to", "data-open", "data-new-release"}:
                self.origins[key].append(e)
        self.current.children.append(e)
        if tag not in VOID:
            self.current = e

    def handle_endtag(self, tag):
        p = self.current
        while p.parent:
            if p.tag == tag:
                self.current = p.parent
                return
            p = p.parent

    def handle_data(self, data):
        self.current.children.append(data)


def check_table(where, values, places, numbers=False):
    """Only number fields can be absent, and their values come in order of first use."""
    if not isinstance(values, list) or not isinstance(places, list):
        raise ValueError(f"{where} needs a list of values and a list of places")
    seen = set()
    for i, value in enumerate(values):
        text = json.dumps(value, allow_nan=False)
        if text in seen:
            raise ValueError(f"{where} has the value at place {i} twice")
        seen.add(text)
    used = {}
    for i, place in enumerate(places):
        if type(place) is not int:
            raise ValueError(f"{where} place {place!r} at entry {i} is not an integer")
        if numbers and place == -1:
            continue
        if not 0 <= place < len(values):
            raise ValueError(f"{where} place {place} at entry {i} is outside its list of {len(values)} values")
        used[place] = None
    for i in range(len(values)):
        if i not in used:
            raise ValueError(f"{where} has an unused value at place {i}")
    if numbers and not used:
        raise ValueError(f"no number has {where}")
    if numbers and list(used) != list(range(len(values))):
        raise ValueError(f"{where} values are not in order of first use")


def unfold_numbers(packed, expected):
    if not isinstance(packed, dict) or packed.keys() != {"ids", "fields"}:
        raise ValueError("numbers must have just ids and fields")
    ids, fields = packed["ids"], packed["fields"]
    if not isinstance(ids, list) or not all(isinstance(k, str) for k in ids):
        raise ValueError("number ids must be a list of strings")
    numbers = {}
    for k in ids:
        if k in numbers:
            raise ValueError(f"number id {k} occurs twice")
        numbers[k] = {}
    for k in expected:
        if k not in numbers:
            raise ValueError(f"missing number id {k}")
    if extra := numbers.keys() - expected.keys():
        raise ValueError(f"unexpected number id {min(extra)}")
    if ids != list(expected):
        raise ValueError("number ids are in a different order from view.json")
    if not isinstance(fields, dict):
        raise ValueError("number fields must be an object")
    for field, column in fields.items():
        where = "numbers.fields." + field
        if not isinstance(column, list) or len(column) != 2:
            raise ValueError(f"{where} needs a pair of values and places")
        values, places = column
        if not isinstance(places, list) or len(places) != len(ids):
            raise ValueError(f"{where} needs one place for each number id")
        check_table(where, values, places, numbers=True)
        for number, place in zip(numbers.values(), places):
            if place != -1:
                number[field] = values[place]
    return numbers


def unfold(script, view):
    obj = json.loads(script)
    if not isinstance(obj, dict) or not isinstance(obj.get("rows"), list):
        raise ValueError("missing list of rows")
    obj["numbers"] = unfold_numbers(obj.get("numbers"), view["numbers"])
    notes = obj.pop("beside", None)
    if not isinstance(notes, list) or not all(isinstance(value, list) for value in notes):
        raise ValueError("beside must be a list of note lists")
    cells = []
    for row in obj["rows"]:
        if not isinstance(row, dict) or not isinstance(row.get("cells"), dict):
            raise ValueError("each row needs its cells")
        for cell in row["cells"].values():
            if not isinstance(cell, dict) or not isinstance(cell.get("beside", {}), dict):
                raise ValueError("a cell needs a beside place for each view with notes")
            if cell.get("beside"):
                cells.append(cell["beside"])
    check_table("beside", notes, [place for cell in cells for place in cell.values()])
    for cell in cells:
        for mode, place in cell.items():
            cell[mode] = notes[place]
    return obj


def differences(a, b, path=()):
    if isinstance(a, dict) and isinstance(b, dict):
        for k in sorted(a.keys() - b.keys()):
            yield path + (k,), a[k], "absent"
        for k, value in b.items():
            if k not in a:
                yield path + (k,), "absent", value
            else:
                yield from differences(a[k], value, path + (k,))
    elif isinstance(a, list) and isinstance(b, list):
        if len(a) != len(b):
            yield path + ("length",), len(a), len(b)
        for i, (x, y) in enumerate(zip(a,b)):
            yield from differences(x, y, path + (i,))
    elif type(a) is not type(b) or a != b or (isinstance(a, float) and str(a) != str(b)):
        yield path, a, b


def check_data(report, obj, view):
    """The embedded data can disagree with the file before any cell is drawn."""
    for path, got, want in differences(obj, view):
        report.fault("index.html data." + ".".join(map(str,path)), got, want)
        finding = report.findings[-1]
        if len(path) < 2:
            continue
        key = path[1]
        if path[0] == "numbers" and key.isdecimal():
            i = int(key)
            finding["number"] = i
            for row in view["rows"]:
                for rt,cell in row["cells"].items():
                    if i in cell.get("all", ()):
                        finding.update(row=row["id"], runtimes=[rt],
                                       views=[v for v,picks in cell.get("show", {}).items() if i in picks.values()])
        elif path[0] == "rows" and key != "length" and path[2:3] != ("id",):
            finding["row"] = view["rows"][key]["id"]
            if len(path) > 3 and path[2] == "cells":
                finding["runtimes"] = [path[3]]
            finding["views"] = [v["id"] for v in view["views"] if v["id"] in path[3:]]
        elif path[0] in ("totals", "list"):
            finding.update(of=path[0], views=[key])


def precision_steps(measure):
    where = f"Measure {measure['id']} digits"
    if "digits" not in measure:
        raise ValueError(f"{where}: missing field")
    digits = measure["digits"]

    def whole(count):
        return type(count) is int and 0 <= count <= 100

    if whole(digits):
        return [(Decimal(0), digits)]
    if not isinstance(digits, list) or not digits:
        raise ValueError(f"{where}: expected a count from 0 to 100 or a nonempty list of steps")
    checked = []
    previous = Decimal("Infinity")
    for step in digits:
        if not isinstance(step, list) or len(step) != 2:
            raise ValueError(f"{where}: each step must be a pair")
        size, count = step
        if type(size) not in (int, float) or not whole(count):
            raise ValueError(f"{where}: each step needs a numeric size and a count from 0 to 100")
        size = Decimal(str(size))
        if not size.is_finite() or not 0 <= size < previous:
            raise ValueError(f"{where}: step sizes must be nonnegative and strictly decrease")
        checked.append((size, count))
        previous = size
    if previous != 0:
        raise ValueError(f"{where}: the last step must start at 0")
    return checked


def printed(value, measure):
    n = Decimal(str(value))
    places = next(count for size, count in precision_steps(measure) if n.copy_abs() >= size)
    return printed_at(n, places)


@lru_cache(maxsize=16384)
def printed_at(n, places):
    with localcontext() as ctx:
        ctx.rounding = ROUND_HALF_UP
        return (format(n if n else n.copy_abs(), f",.{places}f"),)


def distance_size(magnitude):
    # Decide whether the tenths survive before rounding the exact ratio.
    scale = 10 if magnitude < Fraction(199, 20) else 1
    rounded = int(magnitude * scale + Fraction(1, 2))
    if scale == 1 or not rounded:
        return f"{rounded:,}%"
    return f"{rounded // 10}.{rounded % 10}%"


@lru_cache(maxsize=4096)
def day(iso, made):
    """A day as the page writes it: the year only 300 days and more away from the day of the page."""
    d = datetime.date.fromisoformat(iso[:10])
    month = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()[d.month - 1]
    away = abs((datetime.date.fromisoformat(made[:10]) - d).days)
    return f"{month} {d.day}" + ("" if away < 300 else f", {d.year}")


def printed_date(number):
    # A comparison day can include launches after midnight.
    return number.get("began", number["day"])


def brief(release, most=26):
    """A release as it stands under a number: a long run of hexadecimal digits by its first nine, then at most 26 characters."""
    out = run = ""
    for c in release + "\n":
        if c in "0123456789abcdefABCDEF":
            run += c
            continue
        out += (run[:9] if len(run) >= 20 else run) + c
        run = ""
    out = out[:-1]
    return out if len(out) <= most else out[:most-1] + "…"


def days(text):
    return [clean(m.group()) for m in DATE.finditer(text)]


def token_count(text, token):
    """How often a token stands in a text by itself: where it begins or ends with a letter or a digit, no other one and no _ is beside it."""
    def alone(end, beside):
        return not end.isalnum() or not (beside.isalnum() or beside == "_")
    count, at = 0, text.find(token) if token else -1
    while at >= 0:
        behind = at + len(token)
        found = alone(token[0], text[at - 1:at]) and alone(token[-1], text[behind:behind + 1])
        count += found
        at = text.find(token, behind if found else at + 1)
    return count


def contains(text, token):
    token = clean(token)
    return not token or token_count(text, token) > 0


def number_pattern(forms, signed=False):
    sign = r"[+−-]?" if signed else ""
    return (r"(?<![\w.,+-])" + sign + "(?:" + "|".join(map(re.escape, forms)) +
            r")(?!\d|[.,]\d)")


def ids(view, key):
    return [x["id"] for x in view.get(key + "s", [])]


def groups(view):
    buckets = collections.defaultdict(list)
    for row in view["rows"]:
        buckets[tuple(row[k] for k in AXES)].append(row)
    ranks = {k: {v: i for i, v in enumerate(ids(view, k))}
             for k in AXES + ("model", "condition")}
    for triple in sorted(buckets, key=lambda a: tuple(ranks[k][x] for k, x in zip(AXES, a))):
        rows = sorted(buckets[triple], key=lambda r: (ranks["model"][r["model"]],
                                                     ranks["condition"][r["condition"]]))
        yield dict(zip(AXES, triple)), rows


def runtimes(view, rows):
    """Choices and sorts require a stored number, in any view."""
    used = {rid for row in rows for rid, cell in row["cells"].items() if cell.get("all")}
    return [rid for rid in ids(view, "runtime") if rid in used]


def matches(record, s, known=None):
    """known: by axis the values that some line of the table has; no choice names another one, so it fits like a missing field."""
    return all(s[k] == "*" or record.get(k) in (None, s[k]) or known is not None and record[k] not in known[k] for k in AXES)


@lru_cache(maxsize=4096)
def fold(text):
    return "".join(c for c in text.lower() if not c.isspace() and c not in "._"
                   and unicodedata.category(c) != "Pd")


def references(rows):
    for row in rows:
        for cell in row["cells"].values():
            yield from cell.get("all") or ()


def selected(row, pair):
    return not pair or any(row["cells"].get(t, {}).get("all") for t in pair)


def plain_view(source):
    """Keep order data out of both the expected text and the coverage plan."""
    view = source.copy()
    for field in ("widths", "compared", "changes", "unsettled", "unordered"):
        view.pop(field, None)
    view["rows"] = []
    for original in source["rows"]:
        row = original.copy()
        for field in ("gap", "refused", "open", "undecided"):
            row.pop(field, None)
        row["cells"] = {t: {k: v for k, v in cell.items() if k not in ("best", "best_in", "beside_in")}
                        for t, cell in original["cells"].items()}
        view["rows"].append(row)
    return view


class Catalogue:
    """Index the ordered triples once. Search and Compare never narrow earlier controls."""
    def __init__(self, view, exact_numbers=None):
        self.source = view  # The renderer must still receive every field.
        self.orders = view.get("orders") is True
        if not self.orders:
            view = plain_view(view)
            numbers = view["numbers"] if exact_numbers is None else exact_numbers
            self.speeds = {ref: Fraction(str(n["values"][DECODE]["v"]))
                           for ref, n in numbers.items() if DECODE in n["values"]}
        self.view = view
        self.labels = {k: {x["id"]: x["label"] for x in view.get(k + "s", [])}
                       for k in CHOICES + ("model", "condition", "runtime")}
        self.labels["measure"].update({x["id"]: x["label"] for x in view.get("together", [])})
        self.items = {k: {x["id"]: x for x in view.get(k + "s", [])} for k in self.labels}
        self.items["measure"].update({x["id"]: x for x in view.get("together", [])})
        self.rows = {r["id"]: r for r in view["rows"]}
        self.changes = [*view.get("changes", []), *view.get("unsettled", [])]
        self.pairs = {c["id"]: c.get("runtimes", []) for c in view.get("compares", [])}
        self.filtered = {}
        self.measures = {m["id"]: m for m in view["measures"]}
        for measure in view["measures"]:
            precision_steps(measure)
        self.modes = {v["id"]: v for v in view["views"]}
        self.newest = next((v["id"] for v in view["views"]
                            if v.get("pick") == "newest" and not v.get("one_day")), None)
        self.unlisted = {c["id"] for c in view["conditions"] if c.get("listed") is False}
        self.under = {c["id"]: c["under"] for c in view["conditions"] if "under" in c}
        self.unrated = {t["id"] for t in view["runtimes"] if t.get("listed") is False}
        self.behind = {a["id"]: a["behind"] for a in view["machines"] if "behind" in a}
        self.kinds = {a["id"]: a.get("kind") for a in view["machines"]}
        self.widths = {(key(w), w["measure"]): w["percent"] for w in view.get("widths", [])}
        self.releases = collections.defaultdict(set)
        self.since = {}
        for n in view["numbers"].values():
            rt, program = n["runtime"], n.get("program")
            separate = self.items["runtime"][rt].get("counted_apart", ())
            release = rt, n["release"], program if program in separate else None
            self.releases[release].add(n.get("label") or n["release"])
            date = printed_date(n)
            # Older tables have no list but may still give a program on a dated line.
            self.since[release] = min(self.since.get(release, date), date)
            if isinstance(program, str):
                named = rt, n["release"], program
                self.since[named] = min(self.since.get(named, date), date)
        self.yet = {(key(e), model, t) for e in view.get("not_yet", [])
                    for models in e["views"].values() for model, ts in models.items() for t in ts}
        self.parts = list(groups(view))
        # A place has names, but contributes no measurements, even to Details.
        # Keep the original rows for controls and for every other view.
        self.withheld = collections.defaultdict(dict)
        for entry in view.get("withheld", []):
            rid = entry["row"]
            row = self.rows[rid]
            names = {k: row[k] for k in AXES + ("model", "condition")}
            own = runtimes(view, [row]) or ids(view, "runtime")
            self.withheld[entry["view"]][rid] = dict(names, id=rid, cells={}, since=entry["since"], runtimes=own)
        self.table_modes = [v for v in self.modes if v not in self.withheld
                            or len(self.withheld[v]) != view["withheld_of"][v]]
        # A choice of task, pair, measure or model never changes a place's totals.
        self.release_counts = {(mode, i): release_counts(view, entry, mode, self.withheld.get(mode, ()))
                               for i, entry in enumerate(view.get("new_releases", ())) for mode in self.modes}
        self.choices = {}
        self.pools = collections.defaultdict(list)
        for axes, rows in self.parts:
            for a in ("*", axes["machine"]):
                for b in ("*", axes["processor"]):
                    self.pools[a, b, axes["task"]].extend(rows)
        # A notice can be the only result for a processor or task. Its
        # destination supplies choices, never rows of the newer machine.
        self.destinations = collections.defaultdict(list)
        for entry in view.get("not_yet", []):
            machine, processor, task = key(entry)
            for p in (processor, "*"):
                self.destinations[machine, p, task].append((entry["at"], processor, task))
        choices = self.parts + [(e, []) for e in view.get("not_yet", [])]
        self.selections = list(self.expand((), choices))
        self.cache = {}
        self.default = self.base(self.selections[0]) if self.selections else {}

    def expand(self, prefix, parts):
        if len(prefix) == len(AXES):
            yield prefix
            return
        k = AXES[len(prefix)]
        present = {a[k] for a, _ in parts}
        options = [x for x in self.labels[k] if x in present]
        if k != "task" and len(options) > 1:
            options.insert(0, "*")
        self.choices[prefix] = options
        for x in options:
            subset = parts if x == "*" else [(a, rows) for a, rows in parts if a[k] == x]
            yield from self.expand(prefix + (x,), subset)

    def clock_field(self, rows):
        """Details uses individual numbers. Headings use the prompt picks across all views."""
        clocks = set()
        for item in rows:
            if "cells" not in item:
                clocks.add(item.get("first_text") is True)
                continue
            picks = {str(ref) for cell in item["cells"].values() for shown in cell.get("show", {}).values()
                     for m, ref in shown.items() if m in ("ttft_ms", "prefill_tps")}
            clocks.update({self.view["numbers"][ref].get("first_text") is True for ref in picks} or {False})
        if True in clocks:
            return "first_text" if len(clocks) == 1 else "mixed_clocks"

    def clock_measures(self, rows):
        field = self.clock_field(rows)
        if not field:
            return self.measures
        return {key: m | m.get(field, {}) for key, m in self.measures.items()}

    def clock_name(self, number):
        first = next((m for m in self.measures.values() if m.get("first_text", {}).get("label")), None)
        if first:
            return (first["first_text"] if number.get("first_text") else first)["label"]

    def offered_rows(self, axes):
        return self.pools[axes] or [r for dest in self.destinations[axes] for r in self.pools[dest]]

    def options(self, axes, mode=None):
        mode = mode or next(iter(self.modes))
        if (axes, mode) not in self.cache:
            rows = self.offered_rows(axes)
            used = set(runtimes(self.view, rows))
            values = set()
            for n in references(rows):
                values.update(self.view["numbers"][str(n)]["values"])
                if len(values) == len(self.measures):
                    break
            withheld = self.withheld.get(mode, {})
            if not values and (used or any(r["id"] in withheld for r in rows)):
                values.update(self.measures)
            groups = {g["id"]: [m for m in g["measures"] if m in values]
                      for g in self.view.get("together", [])}
            groups = {k: ms for k, ms in groups.items() if ms}
            groups.update({m: [m] for m in self.measures if m in values})
            comparisons = [c for c, pair in self.pairs.items() if used.issuperset(pair)]
            offered = {k: self.choices[axes[:i]] for i, k in enumerate(AXES)}
            offered.update(measure=list(groups), view=list(self.modes), compare=comparisons)
            self.cache[axes, mode] = offered, groups
        return self.cache[axes, mode]

    def base(self, axes, mode=None):
        offered, _ = self.options(axes, mode)
        state = dict({k: (v or [""])[0] for k, v in offered.items()}, **dict(zip(AXES, axes)),
                     find="", sort="", by="", open=[], changes=False, left=False, others=False)
        if mode:
            state["view"] = mode
        if not self.orders:
            state["colour"] = False
        return state

    def measures_of(self, s):
        return self.options(key(s), s["view"])[1].get(s["measure"], [])


def key(s):
    return tuple(s[k] for k in AXES)


def without_numbers(cat):
    """A search for a model that has lines, all in other tables, and no number of the chosen view and measure on any."""
    lines = collections.defaultdict(list)
    for r in cat.view["rows"]:
        lines[r["model"]].append(r)
    names = cat.labels["model"]
    for axes in cat.selections:
        base = cat.base(axes)
        here = {names[r["model"]] for r in cat.pools[axes]}
        for choice, mids in cat.options(axes)[1].items():
            for model, rows in lines.items():
                if any(fold(names[model]) in fold(name) for name in here):
                    continue
                if not any(shown(r, t, base["view"], m) is not None for r in rows for t in r["cells"] for m in mids):
                    return dict(base, measure=choice, find=names[model])


def folded_search(cat):
    """Find a suggestion whose matching numbers are all on unlisted lines."""
    names = cat.labels["model"]
    for mode in cat.modes:
        for mid in cat.measures:
            places = collections.defaultdict(list)
            for axes, rows in cat.parts:
                matches_here = collections.defaultdict(list)
                for r in rows:
                    if any(shown(r, t, mode, mid) is not None for t in r["cells"]):
                        matches_here[r["model"]].append(r)
                for model, hits in matches_here.items():
                    places[model].append((key(axes), all(r["condition"] in cat.unlisted for r in hits)))
            for model, targets in places.items():
                # Only six links are printed. Avoid a substring matching a
                # second model whose visible rows would mask a broken link.
                target = next((ax for ax, hidden in targets[:6] if hidden), None)
                if not target or any(fold(names[model]) in fold(n) for k, n in names.items() if k != model):
                    continue
                for axes, rows in cat.parts:
                    if mid in cat.options(key(axes), mode)[1] and not any(r["model"] == model for r in rows):
                        query = dict(view=mode, measure=mid, find=names[model])
                        yield dict(cat.base(key(axes)), **query)
                        yield dict(cat.base(target), others=True, **query)
                        return


def representative_states(cat):
    """Choose concrete tables by what a reader will actually see in them."""
    examples, fields_to_open, sorts, conditions = {}, {}, {}, {}
    for axes, rows in cat.parts:
        base = cat.base(key(axes))
        for r in rows:
            conditions.setdefault(r["condition"], (base, r["id"]))
        for mode in cat.modes:
            offered, groups = cat.options(key(axes), mode)
            for cid in offered["compare"] or [""]:
                # Index witnesses once per view. A refusal needs a distance
                # column somewhere in its table to be printed at all.
                report = Report()
                state = report.state = dict(base, compare=cid, view=mode)
                grid = Grid(report, cat, {})
                eligible = [r for r in rows if grid.eligible(r)]
                fields = collections.defaultdict(dict)
                numbers = collections.defaultdict(set)
                together = collections.defaultdict(set)
                columns = collections.defaultdict(list)
                gaps = {m for r in eligible for m in r.get("gap", {}).get(cid, {}).get(mode, {})}
                for r in eligible:
                    line = r["id"]
                    counts = collections.Counter()
                    for t in grid.runtimes:
                        cell = r["cells"].get(t, {})
                        for m in cell.get("show", {}).get(mode, {}):
                            if shown(r, t, mode, m) is None:
                                continue
                            if r.get("undecided", {}).get(mode):
                                fields[m].setdefault("undecided", line)
                            numbers[m].add(line)
                            columns[t, m].append(line)
                            counts[m] += 1
                            if counts[m] >= 2:
                                together[m].add(line)
                            special = cell.get("beside_in", {}).get(cid, {}).get(mode, [])
                            for word, _ in grid.entries(cell, m):
                                for kind in ("short", "details", "head", "holds", "letter"):
                                    if word.get(kind):
                                        fields[m].setdefault(kind, line)
                                if word in special or word["text"] in special:
                                    fields[m].setdefault("beside_in", line)
                    for m, g in r.get("gap", {}).get(cid, {}).get(mode, {}).items():
                        columns["*", m].append(line)
                        t = cat.view["numbers"][str(g["to"])]["runtime"]
                        if g["to"] not in (r["cells"].get(t, {}).get("all") or []):
                            fields[m].setdefault("other line", line)
                        elif g["to"] != shown(r, t, mode, m):
                            fields[m].setdefault("hidden rival", line)
                    for m in r.get("refused", {}).get(cid, {}).get(mode, {}):
                        if m in gaps:
                            fields[m].setdefault("refused", line)
                for (t, m), lines in columns.items():
                    score = (min(12, len(lines)), -len(eligible))
                    if t not in sorts or score > sorts[t][0]:
                        sorts[t] = score, dict(state, sort=t, by=m, measure=m, others=True)
                for choice, mids in groups.items():
                    grid.mids = mids
                    hidden, _ = grid.visibility(eligible)
                    values = set().union(*(numbers[m] for m in mids))
                    both = set().union(*(together[m] for m in mids))
                    hits = {k: i for m in mids for k, i in fields[m].items()}
                    # Prefer a real side-by-side comparison and a button
                    # that changes the table. Cap the benefit of sheer size.
                    score = (bool(both - hidden), bool(values - hidden), bool(both), bool(values),
                             "beside_in" in hits, bool(hidden), min(12, len(both or values)),
                             len(hits), -len(eligible))
                    k = mode, choice, cid
                    if k not in examples or score > examples[k][0]:
                        # Even a choice with only folded numbers can be
                        # inspected with others off by opening one match.
                        opened = []
                        if values and values <= hidden:
                            opened.append(next(r["id"] for r in eligible if r["id"] in values))
                        examples[k] = score, dict(state, measure=choice, open=opened)
                for m, hits in fields.items():
                    for kind, line in hits.items():
                        if kind not in fields_to_open or len(eligible) < fields_to_open[kind][0]:
                            fields_to_open[kind] = len(eligible), dict(state, measure=m, others=True, open=[line])
    for _, state in examples.values():
        yield state
        yield dict(state, others=True, open=[])
    for _, state in fields_to_open.values():
        yield state
    for _, state in sorts.values():
        yield state
    for base, line in conditions.values():
        yield dict(base, others=True, open=[line])


def broad_choices(cat):
    # The first machine and processor are All wherever a choice exists.
    for axes in cat.selections:
        if axes[:2] == cat.selections[0][:2]:
            yield axes, cat.pools[axes], cat.options(axes)[0]["compare"] or [""]


def notice_choices(cat):
    for axes in cat.selections:
        selection = dict(zip(AXES, axes))
        if not any(matches(entry, selection) for entry in cat.view.get("not_yet", [])):
            continue
        options, groups = cat.options(axes)
        for cid in options["compare"] or [""]:
            for mode in cat.modes:
                yield dict(cat.base(axes), compare=cid, view=mode, others=True), groups


def machine_census(cat, claims, words):
    groups = set()
    machines = {axes[0] for axes in cat.selections}
    for entry in cat.view.get("compared", []):
        if "machines" in entry:
            # A one-machine extract can retain release counts for the whole file.
            if "*" not in machines and machines.isdisjoint(entry["machines"]):
                continue
            group = entry["runtime"], entry.get("program", "")
            claims["release lines"].add(group + (entry["release"],))
            if "*" in machines and group in groups:
                claims["folds"].add(("releases",))
            groups.add(group)
    for axes, _ in cat.parts:
        if cat.table_modes and axes["machine"] in cat.behind:
            claims["folds"].add(("machine", axes["machine"], axes["task"]))
    # Count distinct cells, not draws. A group can expose a column that
    # disappears with just one of its measures selected.
    for state, choices in notice_choices(cat):
        if state["view"] not in cat.table_modes:
            continue
        report = Report()
        report.state = state
        grid = Grid(report, cat, words)
        for entry in cat.view["not_yet"]:
            if not matches(entry, state):
                continue
            place = key(entry)
            rows = [r for r in cat.pools[place] if r["id"] not in grid.withheld and selected(r, grid.pair)]
            if not rows and state["machine"] == "*":
                continue
            missing = entry["views"].get(grid.v, {})
            if any(t in grid.runtimes for ts in missing.values() for t in ts):
                claims["not-yet sentences"].add(place + (entry["at"], grid.v, state["compare"]))
            for mids in choices.values():
                columns = [t for t in grid.runtimes if any(shown(r, t, grid.v, m) is not None
                                                            for r in rows for m in mids)]
                if not columns:
                    columns = [t for t in grid.runtimes if any(r["cells"].get(t, {}).get("all") for r in rows)]
                for r in rows:
                    for t in columns:
                        if (place, r["model"], t) not in cat.yet:
                            continue
                        for m in mids:
                            reason = explanation(r["cells"].get(t), grid.v, m, words)
                            if shown(r, t, grid.v, m) is None and grid.is_yet(r, t, reason):
                                claims["yet cells"].add((r["id"], t, m, grid.v, state["compare"]))


def census(cat, words=None):
    claims = collections.defaultdict(set)
    machine_census(cat, claims, words or {"missing": "Not measured yet"})
    claims["withheld"].update((v, i) for v in cat.table_modes for i in cat.withheld.get(v, {}))
    claims["opened lines"].update(i for i in cat.rows if any(
        i not in cat.withheld.get(mode, {}) for mode in cat.table_modes))
    for axes, rows, _ in broad_choices(cat):
        for mode in cat.table_modes:
            offered, groups = cat.options(axes, mode)
            for cid in offered["compare"] or [""]:
                report = Report()
                report.state = dict(cat.base(axes), compare=cid, view=mode)
                grid = Grid(report, cat, {})
                numbers = {}
                for row in rows:
                    line = row["id"]
                    if line in grid.withheld:
                        continue
                    if not cat.orders and DECODE in groups:
                        if not grid.pair:
                            claims["colour tables"].add(key(row) + (mode,))
                        green, lost, _ = green_and_loss(cat, row, mode, grid.runtimes)
                        if lost:
                            claims["less green"].add((line, lost[0], mode, cid))
                        for t in green:
                            claims["marks"].add((line, t, mode, DECODE, cid))
                    for t in grid.runtimes:
                        cell = row["cells"].get(t, {})
                        for m, ref in cell.get("show", {}).get(mode, {}).items():
                            if ref is None:
                                continue
                            numbers[line, t, m] = row
                            claim = line, t, mode, m, cid
                            claims["numbers"].add(claim)
                            if grid.winning(cell, m):
                                claims["marks"].add(claim)
                    for m in row.get("gap", {}).get(cid, {}).get(mode, {}):
                        claims["distances"].add((line, grid.first, mode, m, cid))
                # A letter's identity is its meaning at its destination. Its
                # printed code can change with the other measures in a group.
                grid.mids = list(cat.measures)
                grid.words_at(numbers)
                for (line, t, m), names in grid.letters.items():
                    for name in names:
                        claims["letters"].add((line, t, mode, m, cid, name))
    return claims


def coverage_states(cat):
    for mode, places in cat.withheld.items():
        for row in places.values():
            base = cat.base(key(row), mode)
            label = cat.labels["model"][row["model"]]
            yield dict(base, find=label, others=True)
            yield dict(base, find=label + "?")
            for cid in cat.options(key(row), mode)[0]["compare"]:
                yield dict(base, compare=cid)
            # Inspect the retained record in a view where it can open.
            if cat.table_modes and mode == cat.table_modes[0]:
                other = next((v for v in cat.table_modes if row["id"] not in cat.withheld.get(v, {})), None)
                if other:
                    yield dict(cat.base(key(row), other), open=[row["id"]], others=True)
    if any("machines" in e for e in cat.view.get("compared", [])) or cat.behind:
        seen = set()
        for axes in cat.selections:
            if axes[0] not in seen:
                yield cat.base(axes)
                seen.add(axes[0])
    for state, groups in notice_choices(cat):
        yield state
        yield dict(state, others=False)
        if state["machine"] == "*":
            for choice in groups:
                yield dict(state, measure=choice)
        else:
            for entry in cat.view["not_yet"]:
                if matches(entry, state):
                    models = entry["views"].get(state["view"], {})
                    if models:
                        yield dict(state, others=False, find=cat.labels["model"][next(iter(models))])
    for axes, rows, _ in broad_choices(cat):
        base = dict(cat.base(axes), others=True)
        for mode in cat.table_modes:
            offered, groups = cat.options(axes, mode)
            for cid in offered["compare"] or [""]:
                pair = cat.pairs.get(cid)
                needed = {m for r in rows for t, cell in r["cells"].items() if not pair or t in pair
                          for m, ref in cell.get("show", {}).get(mode, {}).items() if ref is not None}
                colour = not cat.orders and DECODE in groups
                for choice, mids in sorted(groups.items(), key=lambda item: -len(item[1])):
                    if needed.intersection(mids) or (colour and DECODE in mids):
                        state = dict(base, compare=cid, view=mode, measure=choice)
                        if colour and DECODE in mids:
                            state["colour"] = True
                            colour = False
                        yield state
                        needed.difference_update(mids)
        # Limit the size of any one details tree, even on a wide task.
        if not cat.table_modes:
            continue
        base = dict(cat.base(axes, cat.table_modes[0]), others=True)
        batch, size = [], 0
        for row in rows:
            batch.append(row["id"])
            size += sum(1 for _ in references([row]))
            if size >= 300 or len(batch) >= 50:
                yield dict(base, open=batch)
                batch, size = [], 0
        if batch:
            yield dict(base, open=batch)


def elsewhere_target(cat):
    if not cat.changes:
        return
    # Prefer a journey that changes several axes and also needs a new Compare.
    best = None
    for part, _ in cat.parts:
        axes = key(part)
        pairs = [cid for cid in cat.options(axes)[0]["compare"] if cat.pairs[cid]]
        for i, change in enumerate(cat.changes):
            if change["row"] in cat.withheld.get(cat.default["view"], {}):
                continue
            row = cat.rows[change["row"]]
            cid = next((c for c in pairs if change["runtime"] not in cat.pairs[c]), None)
            score = sum(part[k] != row[k] for k in AXES), bool(cid)
            if best is None or score > best:
                best, target = score, (i, axes, cid)
    if best is None:
        return
    i, axes, cid = target
    change = cat.changes[i]
    row = cat.rows[change["row"]]
    query = "__no_such_model__"
    while fold(query) in fold(cat.labels["model"][row["model"]]):
        query += "x"
    state = dict(cat.base(axes), changes="all", find=query)
    offered = cat.options(axes)[0]
    if change["measure"] in offered["measure"]:
        state["measure"] = change["measure"]
    if cid:
        state["compare"] = cid
    return i, state, row["id"]


def change_destination(cat, i, state):
    change = cat.changes[i]
    row = cat.rows[change["row"]]
    axes = tuple("*" if state[k] == "*" else row[k] for k in AXES)
    if axes not in cat.selections:
        # A machine offering only one processor has no All button.
        axes = key(row)
    dest = dict(cat.base(axes), changes=state["changes"], open=[row["id"]])
    offered = cat.options(axes)[0]
    for field in ("measure", "view", "compare"):
        if state[field] in offered[field]:
            dest[field] = state[field]
    pair = cat.pairs.get(dest["compare"])
    if pair and change["runtime"] not in pair:
        dest["compare"] = next(c for c in offered["compare"] if not cat.pairs[c])
    if fold(state["find"]) in fold(cat.labels["model"][row["model"]]):
        dest["find"] = state["find"]
    return dest


def change_targets(cat):
    offset = 0
    for kind in ("changes", "unsettled"):
        entries = cat.view.get(kind, [])
        for i, change in enumerate(entries, offset):
            row = cat.rows.get(change["row"])
            if row and row["id"] not in cat.withheld.get(cat.default["view"], {}):
                state = dict(cat.base(key(row)), changes=True, measure=change["measure"])
                yield i, state, row["id"]
                break
        offset += len(entries)
    target = elsewhere_target(cat)
    if target:
        yield target


def change_states(cat):
    # The release table can refer to changes outside the supplied slice.
    if not cat.changes and any(c.get("again") for e in cat.view.get("compared", [])
                               for c in e["measures"].values()):
        yield dict(cat.default, changes="all")
    for i, state, _ in change_targets(cat):
        yield state
        yield change_destination(cat, i, state)
        if state["changes"] != "all":
            continue
        # Exercise the boundary between the two lists as well as an empty choice.
        row = cat.rows[cat.changes[0]["row"]]
        local = cat.base(key(row))
        yield dict(local, changes="all")
        if local != cat.default:
            yield dict(cat.default, changes="all")
        for cid in cat.options(key(cat.default))[0]["compare"]:
            if not cat.pairs[cid]:
                continue
            choice = dict(cat.default, compare=cid)
            here, away = change_groups(cat, choice)
            if here and away:
                yield dict(choice, changes="all")
                break
        yield dict(state, changes=True)


def colour_choices(cat):
    """Toggle on a non-default selection, including a pair if one is offered."""
    if cat.orders:
        return
    fallback = None
    mode = list(cat.modes)[-1]
    for axes, rows in cat.parts:
        offered, groups = cat.options(key(axes), mode)
        if DECODE not in groups:
            continue
        cid = (offered["compare"] or [""])[-1]
        pair = cat.pairs.get(cid)
        row = next((r for r in rows if selected(r, pair)), None)
        sortable = pair or runtimes(cat.view, rows)
        if not row or not sortable:
            continue
        state = dict(cat.base(key(axes)), compare=cid, measure=DECODE, view=mode,
                     sort=sortable[0], by=DECODE, others=True,
                     find=cat.labels["model"][row["model"]], open=[row["id"]])
        fallback = state
        if pair:
            break
    if fallback:
        yield fallback
        yield dict(fallback, colour=True)


def interaction_states(cat):
    # Require real values under each interaction even on a one-line file.
    if not cat.selections:
        return
    yield cat.default
    yield dict(cat.default, find="__no_such_model__")
    yield from colour_choices(cat)
    yield from change_states(cat)
    witnesses = {}
    for axes, rows, comparisons in broad_choices(cat):
        for cid in comparisons:
            pair = cat.pairs.get(cid)
            for row in rows:
                for mode in cat.modes:
                    for m in cat.measures:
                        present = [t for t in pair or row["cells"] if shown(row, t, mode, m) is not None]
                        if not present:
                            continue
                        gap = m in row.get("gap", {}).get(cid, {}).get(mode, {})
                        caution = any(row["cells"][t].get("beside_in", {}).get(cid, {}).get(mode)
                                      for t in present)
                        award = any(m in row["cells"][t].get("best_in", {}).get(cid, {}).get(mode, [])
                                    for t in present)
                        score = (len(present) > 1, row["condition"] not in cat.unlisted,
                                 caution, award, gap, -len(rows))
                        sorts = (present if pair else []) + (["*"] if gap else [])
                        for action, sort in [("find", ""), ("open", "")] + [("sort", t) for t in sorts]:
                            k = cid, action, sort
                            if k not in witnesses or score > witnesses[k][0]:
                                witnesses[k] = score, axes, row, mode, m
    for (cid, action, sort), (_, axes, row, mode, m) in witnesses.items():
        local = key(row)
        if cid in (cat.options(local)[0]["compare"] or [""]):
            axes = local
        state = dict(cat.base(axes), compare=cid, view=mode, measure=m, others=True)
        if action == "find":
            state["find"] = cat.labels["model"][row["model"]]
        elif action == "open":
            state["open"] = [row["id"]]
        else:
            state.update(sort=sort, by=m)
        yield state


def signature(s):
    return tuple(s[k] for k in CHOICES + ("sort", "by", "others", "find", "changes", "left")) + (
        tuple(s["open"]), s.get("colour", False))


def coverage(report, required):
    counts = []
    for kind in ("numbers", "marks", "distances", "letters", "opened lines", "interactions",
                 "release lines", "not-yet sentences", "yet cells", "folds", "colour tables", "less green", "withheld"):
        target = required[kind]
        if kind in ("colour tables", "less green", "withheld") and not target:
            continue
        missing = target - report.asked[kind]
        counts.append(f"{kind} {len(target)-len(missing)}/{len(target)}")
        if missing:
            first = min(missing)
            where = dict(view=first[0], id=first[1]) if kind == "withheld" else None
            report.fault("coverage " + kind, "missed " + str(first), "all checked", where)
    return ", ".join(counts)


def jobs(cat):
    seen = set()

    for s, arg in ordinary_jobs(cat):
        seen.add(signature(s))
        yield s, arg
    if not cat.orders and cat.selections:
        yield dict(cat.default, colour=True), ["#colour=1"]
        # A link can retain the preference on a measure without a switch.
        other = next((dict(cat.base(axes), measure=k, colour=True)
                      for axes, _, _ in broad_choices(cat)
                      for k, mids in cat.options(axes)[1].items() if DECODE not in mids), None)
        if other:
            yield other, fragment(other, cat)
        for off in switch_starts(cat):
            for step in range(4):  # load, press, press again, Back
                yield dict(off, colour=bool(step % 2)), [fragment(off, cat), step]
    for selections in (interaction_states(cat), coverage_states(cat), representative_states(cat), folded_search(cat)):
        for s in selections:
            if signature(s) not in seen:
                seen.add(signature(s))
                yield s, s
    # The release fold must be independent of measure, view and comparison,
    # including measures already covered by a group.
    if any("machines" in e for e in cat.view.get("compared", [])):
        covered = {item[:len(CHOICES)] for item in seen}
        for axes, _, comparisons in broad_choices(cat):
            for mode in cat.modes:
                for measure, cid in product(cat.options(axes, mode)[1], comparisons):
                    if axes + (measure, mode, cid) not in covered:
                        state = dict(cat.base(axes), measure=measure, view=mode, compare=cid)
                        yield state, state
    # A deep link into a closed machine must reveal the requested line.
    for axes, rows, _ in broad_choices(cat):
        for machine, newer in cat.behind.items():
            earlier = next((r for r in rows if r["machine"] == machine), None)
            if earlier and any(r["machine"] == newer for r in rows):
                state = dict(cat.base(axes), open=[earlier["id"]])
                yield state, fragment(state, cat)


def switch_starts(cat):
    """Keep a search, open line and sort through a round trip, with and without a pair."""
    for off in colour_choices(cat):
        yield off
        break
    modes = list(cat.modes)
    for mode in modes[1:] + modes[:1]:
        for row in cat.rows.values():
            present = [t for t in row["cells"] if shown(row, t, mode, DECODE) is not None]
            if len(present) >= 2 and green_runtimes(cat, row, mode, cat.labels["runtime"]):
                yield dict(cat.base(key(row)), measure=DECODE, view=mode, sort=present[0], by=DECODE,
                           find=cat.labels["model"][row["model"]], open=[row["id"]])
                return


def ordinary_jobs(cat):
    """Yield the expected state and the actual (sometimes partial) argument to draw."""
    view = cat.view
    if not cat.selections:
        return
    records = sum(1 for _ in references(view["rows"]))
    width = max(1, len(cat.measures))
    large = (max(records, len(cat.rows) * len(view["runtimes"])) *
             width * len(cat.modes) > 3000 or len(cat.selections) * width > 100)
    models = cat.labels["model"]
    yield cat.default, {}
    missing = dict(cat.default, find="__no_such_model__")
    yield missing, missing
    # Exercise a positive suggestion, if possible with several destinations.
    best = 0
    suggestion = None
    for axes in cat.selections:
        if "*" in axes:
            continue
        base = cat.base(axes)
        here = {r["model"] for r in cat.pools[axes]}
        mids = cat.measures_of(base)
        counts = collections.Counter(r["model"] for r in view["rows"] if r["model"] not in here and
                                     any(shown(r, t, base["view"], m) is not None
                                         for t in r["cells"] for m in mids))
        for model, count in counts.most_common():
            if count <= best:
                break
            if not any(fold(models[model]) in fold(models[t]) for t in here):
                best = count
                suggestion = dict(base, find=models[model])
                break
        if best >= 7:
            break
    if suggestion:
        yield suggestion, suggestion
        # The same search while two runtimes are compared.
        for cid in cat.options(tuple(suggestion[k] for k in AXES))[0]["compare"]:
            if cid in cat.pairs:
                state = dict(suggestion, compare=cid)
                yield state, state
    unused = without_numbers(cat)
    if unused:
        yield unused, unused
    if not large:
        yield cat.default, {k: "__unknown__" for k in CHOICES}
    # With all machines and processors, one selection per task covers every table.
    broad = [a for a in cat.selections if a[:2] == cat.selections[0][:2]]
    for axes in (broad if large else cat.selections):
        rows = cat.pools[axes]
        base = cat.base(axes)
        options, groups = cat.options(axes)
        used = runtimes(view, rows)
        if not used:
            # With no stored numbers only views with a place offer measures.
            for mode in cat.modes:
                for choice in cat.options(axes, mode)[1] or [""]:
                    for cid in options["compare"] or [""]:
                        state = dict(base, measure=choice, compare=cid, view=mode)
                        yield state, state
            continue
        specific = "*" not in axes
        primary = axes == cat.selections[0]
        names = [models[r["model"]] for r in rows]
        query = max(names, key=lambda x: len(fold(x)))
        # Require punctuation-insensitive substring matching, even on a one-model page.
        query = fold(query)
        if len(query) > 4:
            query = query[1:-1]
        # ASCII case changes keep e.g. a German sharp s a single character.
        query = "".join(c.upper() if c.isascii() else c for c in query)
        query = query[:1] + " ._-" + query[1:]
        if not large or primary:
            yield base, base
            search = dict(base, find=query, left=True)
            yield search, search
            if not large:
                state = dict(search, others=True, open=[rows[-1]["id"]])
                yield state, state
        if not (large or primary or specific):
            yield base, dict(zip(AXES, axes))
            continue
        if not large and not primary:
            yield base, dict(zip(AXES, axes))
        count = max(1, min(30, 400 // width)) if large else len(rows)
        sample = [r["id"] for r in rows[:count]]
        full = dict(base, others=True, left=True, changes=True, open=sample)
        yield full, full
        if cat.under and (not large or primary):
            child = next((r for r in rows if r["condition"] in cat.under), None)
            if child:
                for opened in ([], [child["id"]]):
                    state = dict(base, find=models[child["model"]], open=opened)
                    yield state, state
        if (not large or primary) and any(r.get("gap") for r in rows):
            for state in gap_states(cat, axes):
                yield state, state
                if large:
                    break
        for i, (choice, mids) in enumerate(groups.items()):
            if large and not primary and i:
                break
            # Wide files still exercise every offered choice. Find a model with
            # a value for this measure to keep each additional draw small.
            narrow = large and len(groups) > 8 and i > 0
            name = ""
            if narrow:
                target = next((r for r in rows if any(
                    m in view["numbers"][str(ref)]["values"]
                    for ref in references([r]) for m in mids)), rows[0])
                name = models[target["model"]]
            for j, mode in enumerate(cat.modes):
                if large and i and j:
                    break
                state = dict(base, measure=choice, view=mode, find=name)
                if large:
                    if i or j:
                        state.update(others=True, open=[] if narrow else sample[:3])
                        yield state, state
                elif not i and not j:
                    yield dict(state, open=sample), dict(state, open=sample)
                else:
                    yield state, state
                    state = dict(state, open=sample)
                    yield state, state
            if large and (not primary or (i and choice in cat.measures)):
                continue
            for mid in mids:
                sort_name, sort_runtimes = name, used
                if large and (narrow or len(mids) > 4):
                    target = next(r for r in rows if any(mid in view["numbers"][str(ref)]["values"]
                                                        for ref in references([r])))
                    sort_name = models[target["model"]]
                    sort_runtimes = runtimes(view, [target])
                for rid in (sort_runtimes[:1] if large else sort_runtimes):
                    sort = dict(base, others=True, measure=choice, sort=rid, by=mid, find=sort_name)
                    yield sort, sort
        for cid in options["compare"][1:]:
            eligible = [r["id"] for r in rows if selected(r, cat.pairs[cid])]
            for i, choice in enumerate(groups or [""]):
                if large and i:
                    break
                for j, mode in enumerate(cat.modes):
                    if (large or not specific) and j:
                        break
                    if cid not in cat.options(axes, mode)[0]["compare"]:
                        continue
                    state = dict(base, compare=cid, measure=choice, view=mode,
                                 open=eligible[:count] if not i and not j else [], others=bool(i))
                    yield state, state
                    if not i and not j and not large:
                        closed = dict(state, open=[], changes=True, left=True)
                        yield closed, closed
                    if i or j or not choice:
                        continue
                    # The marks of two runtimes stay their own when the lines are sorted.
                    by = cat.measures_of(state)[0]
                    if any(r["condition"] not in cat.unlisted and
                           all(shown(r, t, mode, by) is not None for t in cat.pairs[cid]) for r in rows):
                        state = dict(state, open=[], sort=cat.pairs[cid][0], by=by)
                        yield state, state
        if not large:
            yield dict(base, changes=True, left=True), dict(base, changes=True, left=True)
    if large:
        axes = next((a for a in cat.selections if "*" not in a), None)
        if axes and axes not in broad:
            yield cat.base(axes), dict(zip(AXES, axes))


def gap_states(cat, axes):
    offered, groups = cat.options(axes)
    for cid in offered["compare"]:
        for v in cat.modes:
            available = {m for r in cat.pools[axes]
                         for m in r.get("gap", {}).get(cid, {}).get(v, {})}
            for choice, mids in groups.items():
                for m in mids:
                    if m in available:
                        yield dict(cat.base(axes), measure=choice, view=v, compare=cid,
                                   sort="*", by=m, others=True)


def open_rows(s, cat):
    withheld = cat.withheld.get(s["view"], {})
    return [i for i in s["open"] if i not in withheld]


def parameters(s, cat):
    s = dict(s, open=open_rows(s, cat))
    offered, _ = cat.options(key(s), s["view"])
    first = dict(cat.default, **{k: (v or [""])[0] for k, v in offered.items()})
    first["by"] = cat.measures_of(s)[0] if s["sort"] else ""
    return {k: ",".join(v) if k == "open" else "1" if v is True else v
            for k, v in s.items() if v != first[k] or (k != "by" and v != cat.default[k])}


def fragment(s, cat):
    params = parameters(s, cat)
    return "#" + urlencode(params) if params else ""


def address_cases(cat):
    if not cat.selections:
        return
    rng = random.Random(83107)
    default = cat.default

    def case(s, url=None):
        return dict(state=s, read=fragment(s, cat) if url is None else url)

    yield case(default)
    # Give both helpers the unfiltered ids, alone and with a neighbour that must stay open.
    for mode, places in cat.withheld.items():
        for rid, row in places.items():
            base = cat.base(key(row), mode)
            # A place matching every pair cannot make an absent sort valid.
            if not any(references([cat.rows[rid]])):
                used = runtimes(cat.view, cat.pools[key(row)])
                absent = next((t for t in row["runtimes"] if t not in used), None)
                if absent:
                    yield case(base, "#" + urlencode(dict(parameters(base, cat), sort=absent)))
            nearby = next((r["id"] for r in cat.pools[key(row)] if r["id"] not in places), None)
            for opened in ([rid], [rid, nearby]) if nearby else ([rid],):
                yield case(dict(base, open=opened), "#" + urlencode(dict(parameters(base, cat), open=",".join(opened))))
            other = next((v for v in cat.table_modes if rid not in cat.withheld.get(v, {})), None)
            if other:
                yield case(dict(cat.base(key(row), other), open=[rid]))
    if not cat.orders:
        yield case(dict(default, colour=True))
        for value in ("0", "true", "yes", ""):
            yield case(default, "#colour=" + value)
        for state in colour_choices(cat):
            yield case(state)
    for state in change_states(cat):
        if state["changes"] == "all":
            yield case(state)
    comma_cases = set()
    for axes in cat.selections:
        if axes[:2] != key(default)[:2]:
            continue
        for cid in cat.options(axes)[0]["compare"]:
            if "~" in cid and cid not in comma_cases:
                comma_cases.add(cid)
                state = dict(cat.base(axes), compare=cid)
                yield case(state, "#" + urlencode(dict(parameters(state, cat), compare=cid.replace("~", ","))))
        if not any(r.get("gap") for r in cat.pools[axes]):
            continue
        for state in gap_states(cat, axes):
            yield case(state)
            mids = cat.measures_of(state)
            available = {m for r in cat.pools[axes]
                         for m in r.get("gap", {}).get(state["compare"], {}).get(state["view"], {})}
            first = next(m for m in mids if m in available)
            if state["by"] == first:
                for m in mids:
                    if m not in available:
                        yield case(state, "#" + urlencode(dict(parameters(state, cat), by=m)))
        if len(cat.rows) > 100:
            break
    for _ in range(80):
        axes = rng.choice(cat.selections)
        s = cat.base(axes, rng.choice(list(cat.modes)))
        options, groups = cat.options(axes, s["view"])
        for k in ("measure", "compare"):
            s[k] = rng.choice(options[k] or [""])
        pair = cat.pairs.get(s["compare"])
        rows = [r for r in cat.pools[axes] if selected(r, pair)]
        count = rng.randint(0, min(len(rows), 3))
        rt = pair or runtimes(cat.view, rows)
        sort = rng.choice([""] + rt) if groups else ""
        s.update(find=rng.choice(["", "", "a B.c-_", "A+B & #?", "é/文%"]),
                 sort=sort, by=rng.choice(groups[s["measure"]]) if sort else "",
                 changes=rng.choice([True, False]), others=rng.choice([True, False]),
                 left=rng.choice([True, False]), open=[r["id"] for r in rng.sample(rows, count)])
        yield case(s)
        if not cat.orders and DECODE in cat.measures_of(s):
            yield case(dict(s, colour=True))
    # A rare group on a wide page might not occur in the random sample.
    for axes in cat.selections:
        options, groups = cat.options(axes)
        combined = next(((k, ms) for k, ms in groups.items() if len(ms) > 1), None)
        if combined and (sortable := runtimes(cat.view, cat.pools[axes])):
            choice, mids = combined
            for m in mids[:2]:
                yield case(dict(cat.base(axes), measure=choice, sort=sortable[0], by=m))
            break
    # Also test known ids which are no longer offered under the preceding choices.
    for field in ("processor", "task", "measure", "compare"):
        for axes in cat.selections:
            options, _ = cat.options(axes)
            invalid = next((x for x in cat.labels[field] if x not in options[field]), None)
            if invalid:
                s = cat.base(axes)
                p = parameters(s, cat)
                p[field] = invalid
                yield case(s, "#" + urlencode(p))
                break
    if not cat.pools[key(default)]:
        return
    first = cat.pools[key(default)][0]
    yield case(dict(default, find="__hidden_by_search__", open=[first["id"]]))
    for axis in AXES:
        axes = next((a for a in cat.selections if cat.pools[a] and a[AXES.index(axis)] not in ("*", first[axis])), None)
        if axes:
            s = dict(cat.base(axes), open=[cat.pools[axes][0]["id"]])
            p = parameters(s, cat)
            p["open"] = ",".join([*s["open"], first["id"]])
            yield case(s, "#" + urlencode(p))
    yield case(default, "#" + urlencode({k: "__unknown__" for k in (*CHOICES, "sort", "by", "open")}))


# Only the bridge executes JavaScript. Supply independent fragments to the
# reader so matching bugs in the writer and reader cannot mask each other.

BRIDGE = r"""
const fs = require("fs");
const input = JSON.parse(fs.readFileSync(0, "utf8"));
const {view, words, states, sample} = input;
console.log = console.error;
process.on("uncaughtException", error => {
  fs.writeSync(2, String(error));
  process.exit(2);
});
const page = require(process.argv[1]);
const draw = page.draw || (typeof page === "function" ? page : null);
if (typeof draw !== "function") throw Error("page.js has no exported draw");
function send(obj) { fs.writeFileSync(1, JSON.stringify(obj) + "\n"); }

function state(s) {
  // A list of ids, usable also by a renderer calling open.has().
  if (!s.open) return {...s};
  const open = [...s.open];
  Object.defineProperties(open, {
    has: {value: id => open.includes(id)},
    size: {get: () => open.length},
    split: {value: sep => open.join(',').split(sep)}
  });
  return {...s, open};
}
function addressCheck() {
  if (typeof page.address !== "function" || typeof page.readAddress !== "function")
    return {missing:Object.keys(page)};
  return sample.map(test => {
    const url = page.address(view, state(test.state));
    const read = text => {
      const got = page.readAddress(view, text);
      return {...got,open:got.open instanceof Set ? [...got.open] : got.open};
    };
    return {url, got:read(test.read), round:read(url)};
  });
}
// Use the page's startup and delegated click handlers. Layout has no boxes in Node.
const visits = new Map();
function visit(hash, loadOnly) {
  const handlers = {}, location = {hash};
  const window = {addEventListener(type, fn) { handlers[type] = fn; }};
  const main = {...window, innerHTML: input.main, set textContent(text) { this.innerHTML = text; },
    querySelectorAll: () => [], querySelector: () => ({})};
  let ready = false;
  const document = {...window, documentElement: {dataset:{early:""}}, querySelector: () => main,
    getElementById: id => ready && ({textContent: id === "view" ? input.script : JSON.stringify(input[id])})};
  const history = {pushState(state, title, url) { location.hash = url; this.state = state; }};
  require("vm").runInNewContext(fs.readFileSync(process.argv[1], "utf8"),
    {document, window, location, history, URL, URLSearchParams});
  ready = true;
  handlers.DOMContentLoaded();
  const frames = [];
  function save(action) { frames.push({action, hash:location.hash, html:main.innerHTML}); }
  save("load");
  if (loadOnly) return frames;
  for (const action of ["on", "off"]) {
    const tag = main.innerHTML.match(/<button\b[^>]*\bdata-set=["']colour:1["'][^>]*>/i)?.[0] || "";
    const dataset = {};
    for (const [,key,value] of tag.matchAll(/\bdata-([\w-]+)(?:=["']([^"']*)["'])?/g))
      dataset[key.replace(/-(\w)/g, (_, c) => c.toUpperCase())] = value ?? "";
    const target = {dataset, closest: s => s === "button" ? target : null, querySelector: () => null};
    if (tag) handlers.click?.({target});
    save(action);
  }
  location.hash = frames[1].hash;
  handlers.popstate?.({state:null});
  save("back");
  return frames;
}
for (const s of states) {
  try {
    if (Array.isArray(s)) {
      const [hash, step] = s;
      if (!visits.has(hash)) visits.set(hash, visit(hash, step == null));
      send(visits.get(hash)[step ?? 0]);
      continue;
    }
    const link = typeof s === "string";
    const arg = link ? page.readAddress(view, s) : state(s);
    const got = link && {...arg, open:arg.open instanceof Set ? [...arg.open] : arg.open};
    const html = draw(view,arg,words);
    if (typeof html !== "string") throw Error("draw did not return HTML text");
    send(link ? [s, got, html] : html);
  } catch(e) { throw Error(e+" in draw "+JSON.stringify(s).slice(0,300)); }
}
send(sample.length ? addressCheck() : []);
"""


def run_node(page, view, words, states, sample, output, prefix=None, script=None, main=""):
    node = os.environ.get("NODE") or shutil.which("node")
    if not node:
        raise RuntimeError("Node is needed to draw the page: put it on PATH or name it in NODE")
    cmd = [node, "--single-threaded", "--v8-pool-size=1", "-e", BRIDGE, str((page / "page.js").resolve())]
    if prefix is None:
        prefix = json.dumps(dict(view=view, words=words)).encode()[:-1]
    request = dict(states=states, sample=sample)
    if any(isinstance(s, list) for s in states):
        request.update(script=script, main=main)
    data = prefix + b"," + json.dumps(request).encode()[1:]
    result = subprocess.run(cmd, input=data, stdout=output,
                            stderr=subprocess.PIPE, timeout=PORTION_SECONDS,
                            env=dict(os.environ, UV_THREADPOOL_SIZE="1"))
    if result.returncode:
        err = result.stderr.decode(errors="replace").strip()
        raise RuntimeError(f"Node exited {result.returncode} {err[-1100:]}")
    output.seek(0)


def same_address(url, state, cat):
    if not isinstance(url, str) or not url.startswith("#"):
        return False
    want = parameters(state, cat)
    pairs = parse_qsl(url[1:], keep_blank_values=True)
    params = dict(pairs)
    if "compare" in params and params["compare"] not in cat.pairs:
        params["compare"] = params["compare"].replace(",", "~")
    if "open" in params and "open" in want:
        # The address names a set of rows. The table fixes their order.
        if sorted(params["open"].split(",")) == sorted(want["open"].split(",")):
            params["open"] = want["open"]
    return len(params) == len(pairs) and params == want


def addresses(report, sample, results, defaults):
    if isinstance(results, dict):
        report.fault("page.js address helpers", results["missing"], "address and readAddress")
        return
    report.same("address checks", len(results), len(sample))
    for case, result in zip(sample, results):
        state = report.state = case["state"]
        want = parameters(state, defaults)
        url = result.get("url")
        if not isinstance(url, str) or (want and not url.startswith("#")) or (not want and url):
            report.fault("address fragment", url, fragment(state, defaults))
        elif want and not same_address(url, state, defaults):
            report.fault("address parameters", url, fragment(state, defaults))
        for kind, text in (("got", case["read"]), ("round", url)):
            check_reader(report, defaults, text, result[kind])
            if text == url:
                break


def check_reader(report, defaults, text, got):
    state = report.state
    for k, expected in state.items():
        value = got.get(k)
        if k == "open":
            expected = open_rows(state, defaults)
            if isinstance(value, str):
                value = value.split(",") if value else []
            if isinstance(value, list):
                value, expected = sorted(map(str, value)), sorted(expected)
        elif k == "compare" and len(defaults.pairs) <= 1 and value in ("", expected):
            # A singleton Compare has no control, but still names best.
            value = expected
        if isinstance(expected, bool) and type(value) is not bool:
            report.fault(f"address {short(text)} {k}", value, expected)
        else:
            report.same(f"address {short(text)} {k}", value, expected)


# These words carry claims even when both the build and renderer agree.
MEANING = dict(dash="—", better="better", worse="worse", slower="slower", faster="faster",
               notInTurns="not measured in turns: measurements of different days",
               green="best, or too close to call", star="measured with a caveat, see Details",
               greenWithin="green to about", ofTheBest="behind the best", firstMeasured="first measured",
               elsewhere="more with other choices", engineClock="by the engine's own clock", launchesClock="using the median across launches", noneHere="none with these choices",
               ofThem="of them more than 5%", notSettled="not settled",
               fileChanged="the file changed too", settingChanged="a setting changed too",
               fileUnsure="the records do not say whether the file is the same",
               upTo="up to", **{"from": "from"},
               updated="Updated", differs="Checked by a second program, which got another answer in",
               withheldOne="An automatic check left out 1 of the {N} rows that this view has for all machines, "
                           "models and tasks. It is marked where it would stand.",
               withheldMany="An automatic check left out {n} of the {N} rows that this view has for all machines, "
                            "models and tasks. Each is marked where it would stand.",
               stillOlder="more still with an older release",
               moreReleases="more, on machines whose newest release is an older one",
               newReleasesHere="The newest release that the tables show for this machine. The counts are for all the machines "
                               "that its line names. A number is compared where an older release ran the same "
                               "file here, measured in the same way.",
               newReleasesAbout="The counts cover results in the Newest view across all tasks and machines except cloud phones. "
                                "“Changes” also includes older releases and additional builds, files and settings. "
                                "Only results for the same file, machine and measurement method count as compared.")


def outcomes(report, words, cat):
    for key, meaning in MEANING.items():
        if key in words:
            report.same("meaning of " + key, words[key], meaning)
    for m in cat.measures.values():
        loss = clean(m.get("worse", "slower")).casefold()
        gain = clean(m.get("improved", "faster")).casefold()
        if loss == gain or loss in ("better", "faster") or gain in ("worse", "slower"):
            report.fault("outcomes " + m["id"], (loss, gain), "distinct loss and gain")


PLAIN_WORDS = dict(
    colour="Colour the fastest", noColour="Remove the colour", runtimeChoice="Runtimes",
    unusual="not one of the usual ones", sortHere="Sort by this column", reset="Restore list order",
    lessGreen="less green, or none, where a runtime without a Decode speed for that day has one in {view}"
              " that matches or beats the best of the row",
    lessGreenFaster="less green, or none, where another runtime decoded faster in another set of runs",
    plainToo="stays plain itself, so the row does too",
    aboutColour="In a row with two or more Decode speeds, green marks the fastest and any within 5% of it before rounding. A speed with"
                " too few runs or passes, a broken reply, failed answers or an estimate stays plain; if it is the fastest, so does the"
                " row. The row also stays plain while the answers of the fastest file, or of one within 5% of it, are still to be"
                " checked, and where only some of its speeds were measured with a pause between replies that changes them."
                " In Same day, a chosen runtime without a Decode speed for that day still counts with the one in Newest,"
                " but only in the search for the fastest, so green can be missing from a row."
                " In Newest, where a letter says that a runtime decoded faster in another set of runs, the other runtimes are"
                " green only within 5% of that speed too.")


def plain_controls(report, doc, words, switches, available, on):
    for key, text in PLAIN_WORDS.items():
        report.same("meaning of " + key, words.get(key), text)
    parts = [e for e in doc.tags["p"] if e.has("colour")]
    report.same("colour paragraphs", len(parts), int(available))
    for part in parts:
        if part.elements() != switches + doc.origins["data-colour"]:
            report.fault("colour placement", part.text(), "switch followed by its sentence when on")
        report.same("colour contents", [e.tag for e in part.elements()], ["button", "span"] if on else ["button"])
        siblings = part.parent.elements()
        i = siblings.index(part)
        if not i or not siblings[i-1].has("controls") or part.parent is not doc.root:
            report.fault("colour placement", part.text(), "immediately after the controls")
    for button in doc.tags["button"]:
        a = button.attrs
        actions = {"data-sort", "data-open", "data-copy", "data-folded", "data-star",
                   "data-task", "data-theme-button", "data-set", "data-change"}.intersection(a)
        if (len(actions) != 1 or "data-change" in a or not button.text() or
                "data-set" in a and a["data-set"] not in ("colour:1", "left:1")):
            report.fault("button action", a, "one named plain-page action")
    for e in doc.origins["aria-label"]:
        if e.tag == "table" and e.parent.has("records"):
            label = words["details"]
        elif e.tag == "button" and "data-star" in e.attrs:
            label = words["star"]
        elif e.tag in ("select", "input"):
            name = e.attrs.get("name")
            label = words.get("runtimeChoice" if name == "compare" else name)
        else:
            label = e.text()
        report.same("accessible label", clean(e.attrs["aria-label"]), label)
    for e in doc.origins["role"]:
        if (e.tag, e.attrs["role"]) not in (("p", "status"), ("button", "button")):
            report.fault("unexpected role", e.attrs, "native role")
    for e in doc.origins["aria-description"]:
        report.fault("accessible label", e.attrs, "visible caption")


def plain_attributes(report, doc, words):
    """Keep extra claims out of tooltips, including in the opened records."""
    for duplicate in doc.duplicates:
        report.fault("duplicate attribute", duplicate, "one value per attribute")
    for e in doc.origins["title"]:
        a = e.attrs
        if ("data-row" in a or "data-model" in a or "data-sort" in a or "data-group" in a or
                "data-mark" in a or "data-not-yet" in a or e.tag in ("option", "select")):
            continue  # Checked at the corresponding field.
        if e.tag == "span" and (e.parent.tag == "div" and e.parent.parent.tag == "th" or e.ancestor("tfoot")):
            continue
        if e.tag == "div" and e.has("sub") and e.parent.tag == "td":
            continue
        report.fault("unexpected title", (e.tag, a["title"]), "no other tooltip", element=e)
    for e in doc.origins["style"]:
        style = e.attrs["style"]
        if ("data-part" in e.attrs and re.fullmatch(r"--columns:\d+;--count:\d+;--gaps:0", style) or
                e.tag in ("th", "table") and re.fullmatch(r"width:\d+px", style) or
                e.has("detail") and style == f"--hide:'{words['hide']}'"):
            continue
        report.fault("inline style", (e.tag, style), "table dimensions or Details caption", element=e)


def controls(report, doc, cat, words):
    outcomes(report, words, cat)
    s = report.state
    available = not cat.orders and DECODE in cat.measures_of(s)
    on = available and s["colour"]
    switches = [e for e in doc.origins["data-set"] if e.attrs["data-set"].partition(":")[0] == "colour"]
    actual = [(e.tag, e.attrs["data-set"], e.attrs.get("aria-pressed"), e.text()) for e in switches]
    wanted = [("button", "colour:1", str(on).lower(), words["noColour" if on else "colour"])] if available else []
    report.same("colour switch", actual, wanted)
    report.same("colour sentence", [e.text() for e in doc.origins["data-colour"]],
                [clean(words["aboutColour"])] if on else [])
    if not cat.orders:
        plain_controls(report, doc, words, switches, available, on)
    offered = collections.defaultdict(list)
    pressed = collections.defaultdict(list)
    report.same("find input", [(x.attrs.get("type"), x.attrs.get("name"), x.attrs.get("value", ""))
                               for x in doc.tags["input"] if x.attrs.get("type") == "search" or
                               x.attrs.get("name") == "find"], [("search", "find", s["find"])])
    for option in doc.tags["option"]:
        if option.attrs.get("data-set", "").partition(":")[0] not in CHOICES:
            report.fault("extra option", option.text(), "one offered choice")
    for tag in ("input", "select", "button", "option", "fieldset", "optgroup"):
        for control in doc.tags[tag]:
            if ("disabled" in control.attrs or control.attrs.get("aria-disabled") == "true"
                    or tag == "input" and "readonly" in control.attrs):
                report.fault("disabled " + tag, control.text(), "usable control")
    menus = {}
    measures = cat.clock_measures(cat.offered_rows(key(s)))
    for e in doc.origins["data-set"]:
        name, _, value = e.attrs["data-set"].partition(":")
        if name == "layout":
            report.fault("layout control", value, "removed")
        if name not in CHOICES:
            continue
        if e.tag not in ("option", "button"):
            report.fault(name + " control", e.tag, "option or button")
        offered[name].append(value)
        item = measures[value] if name == "measure" and value in measures else cat.items[name].get(value, {})
        label = words.get("all", "All") if value == "*" else item.get("label")
        caption = clean(label)
        if name == "measure" and value in cat.measures and cat.measures[value].get("unit"):
            caption = clean(caption + " (" + cat.measures[value]["unit"] + ")")
        report.same(f"{name} {value} label", e.text(), caption)
        if e.tag == "option":
            menu = e.ancestor("select")
            menus.setdefault(name, menu)
            if menu is None or menu is not menus[name] or "multiple" in menu.attrs:
                report.fault(name + " select", e.text(), "one single-choice menu")
            else:
                report.same(name + " select", menu.attrs.get("name"), name)
            report.same(f"{name} {value} label", clean(e.attrs.get("label") or e.text()), caption)
            report.same(f"{name} {value} value", e.attrs.get("value", e.text()), value)
        tip = item.get("about")
        if tip or not cat.orders:
            report.same(f"{name} {value} title", e.attrs.get("title"), tip)
        if "aria-label" in e.attrs:
            report.same(f"{name} {value} accessible label", clean(e.attrs["aria-label"]), caption)
        if e.tag == "button" and e.attrs.get("aria-pressed") not in ("true", "false"):
            report.fault(name + " aria-pressed", e.attrs.get("aria-pressed"), "true or false")
        active = "selected" in e.attrs if e.tag == "option" else e.attrs.get("aria-pressed") == "true"
        if active:
            pressed[name].append(value)
            if e.tag == "option" and menu and "title" in menu.attrs:
                expected = " · ".join(filter(None, (label, tip)))
                report.same(name + " selection title", menu.attrs["title"], expected)
    for menu in doc.tags["select"]:
        key_name = menu.attrs.get("name")
        if key_name not in CHOICES or menus.setdefault(key_name, menu) is not menu:
            report.fault("extra select", key_name, "one menu per choice")
    for k, choices in cat.options(key(s), s["view"])[0].items():
        if k == "compare" and len(cat.pairs) < 2:
            choices = []
        elif k == "compare" and len(choices) == 1 and not offered[k]:
            # No pair to switch to. Hiding the lone default is harmless.
            choices = []
        report.same(k + " choices", offered[k], choices)
        report.same(k + " pressed", pressed[k], [s[k]] if choices else [])


def adjacent(element, before, boundary=None):
    """Text on one side of a table, even through scroll wrappers."""
    pieces = []
    while element and element.parent and element != boundary:
        siblings = element.parent.children
        index = siblings.index(element)
        items = siblings[:index] if before else siblings[index+1:]
        chunk = [item if isinstance(item, str) else item.text()
                 for item in items if isinstance(item, str) or
                 item.tag not in ("script", "style", "template") and "data-new-release" not in item.attrs]
        pieces = chunk + pieces if before else pieces + chunk
        element = element.parent
    return clean(" ".join(pieces))


def ordered(text, values):
    pos = 0
    for value in values:
        token = clean(value)
        i = text.find(token, pos)
        if i < 0:
            return False
        pos = i + len(token)
    return True


def count_at(text, word):
    """Allow both 'Slower (2)' and '2 slower', without borrowing the next count."""
    w = re.escape(clean(word))
    n = r"(\d+(?:,\d{3})*)"
    gap = r"[\s:·,()–—-]*"
    for pattern in (w + gap + n, n + gap + w):
        for match in re.finditer(pattern, text, re.I):
            yield int(match[1].replace(",", ""))


def check_lines(report, doc, key, tag, indexes, opened):
    nodes = doc.origins["data-" + key]
    got = [(e.tag, e.attrs["data-" + key]) for e in nodes]
    expected = [(tag, str(i)) for i in indexes] if opened else []
    report.same("data-" + key + " lines", got, expected)
    return nodes


def toggle(report, doc, field, present, optional=False):
    buttons = [e for e in doc.origins["data-set"] if e.attrs["data-set"].startswith(field + ":")
               and e.attrs["data-set"] != "changes:all"]
    if optional and not buttons:
        return
    report.same(field + " toggle", len(buttons), int(present))
    for e in buttons:
        report.same(field + " button", e.tag, "button")
        report.same(field + " action", e.attrs["data-set"], field + ":1")
        report.same(field + " expanded", e.attrs.get("aria-expanded"), str(bool(report.state[field])).lower())
    return buttons


def differs(report, doc, cat):
    mode = report.state.get("view")
    withheld = cat.withheld.get(mode, {})
    entries = {i: x for i, x in enumerate(cat.view.get("differs", [])) if x.get("row") not in withheld}
    details = mode in cat.table_modes
    counts = doc.origins["data-differs-count"]
    report.same("data-differs-count lines", [e.tag for e in counts], ["p"] if entries else [])
    lines = check_lines(report, doc, "differ", "li", entries, details)
    folds = [e for e in doc.tags["details"] if e.has("differs")]
    report.same("differs fold", len(folds), int(bool(entries) and details))
    for fold in folds:
        report.same("differs closed", "open" in fold.attrs, False)
    report.same("differs markers", doc.origins["data-differs"], folds)
    if not entries:
        return ""
    cells = {(x["row"], x["runtime"]) for x in entries.values() if "row" in x and "runtime" in x}
    others = sum("row" not in x or "runtime" not in x for x in entries.values())
    parts = []
    if cells:
        parts.append(f"{len(cells)} cell" + ("s" if len(cells) != 1 else ""))
    if others:
        parts.append(f"{others} " + ("other " if cells else "") + ("places" if others != 1 else "place"))
    summary = MEANING["differs"] + " " + " and ".join(parts)
    for count in counts:
        report.same("data-differs-count text", count.text(), summary)
        parent = count.parent
        while parent and parent.tag not in ("header", "details", "label") and not parent.has("controls"):
            parent = parent.parent
        if parent:
            report.fault("data-differs-count position", parent.tag, "after header, before choices")
        if any(e.tag in ("li", "ul", "ol", "details", "summary") for e in count.inside()):
            report.fault("data-differs-count contents", "list or fold", "count only")
    for fold in folds:
        contents = [e for e in fold.children if isinstance(e, Element)]
        actual = contents[0].text() if contents and contents[0].tag == "summary" else ""
        report.same("differs count", actual, summary)
        report.same("differs list", list(fold.inside("li")), lines)
        report.same("differs origin", "data-differs" in fold.attrs, True)
        outer = fold.ancestor("details")
        if (outer and "data-behind" not in outer.attrs) or fold.ancestor("footer") or fold.ancestor("table"):
            report.fault("differs position", "nested", "visible at the tables")
    for line, (i, entry) in zip(lines, entries.items()):
        row = cat.rows.get(entry.get("row"))
        names = {k: cat.labels[k][row[k]] for k in ("machine", "processor", "model", "condition")} if row else {}
        names.update({k: cat.labels[k][entry[k]] for k in ("runtime", "measure", "view") if k in entry})
        for k, label in dict(names, text=entry["text"]).items():
            if not contains(line.text(), label):
                report.fault(f"differ {i} {k}", line.text(), label, row, entry.get("runtime"))
        pieces = [*names.values(), entry["text"]]
        if line.text() != clean(" ".join(pieces)):
            report.wording(f"differ {i} text", line.text(), " · ".join(pieces), row, entry.get("runtime"))
    return summary


def head_links(report, doc, view):
    made = view["made"]
    linked = is_address(made.get("link") or "")
    source_links = [(a.attrs.get("href"), a.text()) for a in doc.tags["a"]
                    if not a.ancestor("table") and not a.ancestor("footer")
                    and not {"data-link", "data-place", "data-way"}.intersection(a.attrs)]
    report.same("made link", source_links, [(made["link"], clean(made["source"]))] if linked else [])
    links = view.get("links", [])
    actual = [(a.tag, a.attrs["data-link"], a.attrs.get("href"), a.text())
              for a in doc.origins["data-link"]]
    report.same("head links", actual, [("a", str(i), l["link"], clean(l["label"]))
                                       for i, l in enumerate(links)])
    if links:
        events = []
        for e in doc.root.inside():
            if "data-set" in e.attrs or "data-part" in e.attrs:
                break
            if "data-link" in e.attrs or "data-theme-button" in e.attrs:
                events.append(e.tag)
        report.same("head links before theme", events, ["a"] * len(links) + ["button"])


def footer(report, doc, text, view, words, found, pair):
    pos = 0
    headings = iter(h for foot in doc.tags["footer"] for h in foot.inside() if h.tag in ("h2", "h3"))
    for i, record in enumerate(view.get("notes", [])):
        if "table" in record:
            continue
        name = clean(record.get("title", ""))
        heading = next(headings, None)
        if name:
            report.same(f"notes[{i}] title", heading.text() if heading else None, name)
            links = [a.attrs.get("href") for a in heading.inside("a") if a.text() == name] if heading else []
            url = record.get("link") or ""
            report.same(f"notes[{i}] link", links, [url] if url.startswith("https:") else [])
        for field in ("title", "text"):
            target = clean(record.get(field, ""))
            start = text.find(target, pos)
            if start < 0:
                report.fault(f"notes[{i}].{field}", text[pos:pos+140], target)
            else:
                pos = start + len(target)
    s = report.state
    known = {k: {r[k] for r in view["rows"]} for k in AXES}
    left = {i: item for i, item in enumerate(view.get("left_out", []))
            if matches(item, s, known) and (not pair or "runtime" not in item or item["runtime"] in pair)
            and (not s["find"] or item.get("model") is None or item["model"] in found)}
    label = words.get("left", words.get("leftOut", "Left out"))
    buttons = [e for e in doc.origins["data-set"] if e.attrs["data-set"].startswith("left:")]
    summary = buttons[0].text() if buttons and contains(buttons[0].text(), label) else text
    counts = list(count_at(summary, label)) or list(count_at(text, label))
    total = sum(item.get("launches", 1) for item in left.values())
    # A line can hold no launch at all. It is listed, and it has nothing to count.
    if total and total not in counts:
        report.fault("left_out count", counts, total)
    if buttons and not total:
        report.same("left_out caption", buttons[0].text(), clean(label))
    if buttons and total:
        report.same("left_out caption", buttons[0].text().replace(",", ""), f"{label} ({total})")
    toggle(report, doc, "left", bool(left))
    reasons = collections.defaultdict(list)
    if s["left"]:
        for i, item in left.items():
            reasons[item["why"]].append(i)
    totals = {why: sum(left[i].get("launches", 1) for i in indices) for why, indices in reasons.items()}
    order = sorted(reasons, key=lambda why: (-totals[why], reasons[why][0]))
    folds = [e for e in doc.tags["details"] if "data-why" in e.attrs]
    report.same("left_out reason folds", [e.attrs["data-why"] for e in folds],
                list(map(str, range(len(order)))))
    for fold, why in zip(folds, order):
        indices = reasons[why]
        count = totals[why]
        unit = "launch" if count == 1 else "launches"
        caption = f"{why} ({count:,} {words.get(unit, unit)})" if count else why
        parts = [e for e in fold.children if isinstance(e, Element)]
        report.same("left_out fold contents", [e.tag for e in parts], ["summary", "ul"])
        report.wording(f"left_out[{indices[0]}].why and launch count", parts[0].text() if parts else "", caption)
        report.same("left_out reason members", [e.attrs.get("data-left") for e in fold.inside("li")],
                    list(map(str, indices)))
    indexes = [i for why in order for i in reasons[why]]
    lines = check_lines(report, doc, "left", "li", indexes, s["left"])
    for line, i in zip(lines, indexes):
        item = left[i]
        if item.get("launches", 1) >= 2 and not re.search(
                r"\b" + str(item["launches"]) + r"\s+launches\b", line.text().replace(",", ""), re.I):
            report.fault(f"left_out[{i}].launches", line.text(), item["launches"])
        source = item.get("source")
        if source and not is_address(source):
            report.same("path summary", [x.text() for x in line.inside("summary")], ["Path"])
        if source and not source_ok(line, source):
            report.fault(f"left_out[{i}].source", line.text(), source)
        if not contains(line.text(), item["what"]):
            report.fault(f"left_out[{i}].what", line.text(), item["what"])
        sentence = item["what"]
        if item.get("launches", 1) >= 2:
            sentence += f" ({item['launches']} launches)"
        if source:
            sentence += " " + (words.get("record", words.get("source", "Record")) if is_address(source) else source)
        report.wording(f"left_out[{i}] text", line.text(skip=("summary",)), sentence)


def change_groups(cat, s):
    pair = cat.pairs.get(s["compare"])
    chosen, elsewhere = {}, {}
    for i, c in enumerate(cat.changes):
        if c["row"] in cat.withheld.get(s["view"], {}):
            continue
        row = cat.rows[c["row"]]
        if (matches(row, s) and (not pair or c["runtime"] in pair)
                and fold(s["find"]) in fold(cat.labels["model"][row["model"]])):
            chosen[i] = c
        else:
            elsewhere[i] = c
    return chosen, elsewhere


def changes(report, doc, text, cat, words, pair):
    s = report.state
    view, labels = cat.view, cat.labels
    settled = view.get("changes", [])
    chosen, elsewhere = change_groups(cat, s)
    all_changes = s["changes"] == "all"
    buttons = toggle(report, doc, "changes", bool(chosen))
    more = [e for e in doc.origins["data-set"] if e.attrs["data-set"] == "changes:all"]
    report.same("elsewhere button", [e.tag for e in more], ["button"] if elsewhere else [])
    for e in more:
        report.same("elsewhere count", e.text(), f'{len(elsewhere):,} {words["elsewhere"]}')
        report.same("elsewhere pressed", e.attrs.get("aria-pressed"), str(all_changes).lower())
    visible = {**chosen, **elsewhere} if all_changes else chosen if s["changes"] else {}
    lines = check_lines(report, doc, "change", "button", visible, True)
    summary = [words.get("changes", "Changes")]
    for t, name in labels["runtime"].items():
        counts = collections.Counter(c["way"] if i < len(settled) else "unsettled"
                                     for i, c in chosen.items() if c["runtime"] == t)
        terms = [f"{counts[k]} {words.get(word, word)}" for k, word in
                 (("slower", "worse"), ("faster", "better")) if counts[k]]
        if counts["unsettled"]:
            terms.append(f'{counts["unsettled"]} {words["worse"]}, {words["notSettled"]}')
        if terms:
            summary.append(name + ": " + ", ".join(terms))
    actual = buttons[0].text() if buttons else ""
    if not chosen and elsewhere:
        summary.append(words["noneHere"])
        heading = " · ".join(summary)
        actual = heading if heading in text else ""
        if actual:
            report.same("changes heading", heading in doc.root.text(skip=("button",)), True)
    want = clean(" · ".join(summary)) if chosen or elsewhere else ""
    normalize = lambda x: re.sub(r"\s*([:,·])\s*", r"\1", re.sub(r"(?<=\d),(?=\d)", "", x))
    report.same("changes counts", normalize(actual).strip(" ▸▾▲▼"), normalize(want))
    unordered = [f'{u["numbers"]:,} of {u["of"]:,} numbers of {labels["runtime"][u["runtime"]]}'
                 + (f' ({u["program"]})' if "program" in u else "")
                 for u in view.get("unordered", []) if not pair or u["runtime"] in pair]
    lead = words.get("noEarlier", "Not compared with an earlier build")
    sentence = lead + ": " + ", ".join(unordered) + ". These builds have no release number."
    if view.get("unordered"):
        place = text
        if lines:
            place = text.rpartition(lines[-1].text())[2]
        need = bool(unordered and (not chosen or s["changes"]))
        report.same("unordered count", doc.root.text().count(lead), int(need))
        if need and normalize(sentence) not in normalize(place):
            report.fault("unordered sentence", place[:200], sentence)
    report.same("data-what count", len(doc.origins["data-what"]),
                sum(bool(small_line(cat, i)) for i in visible))
    for line, i in zip(lines, visible):
        report.line = cat.changes[i]["row"]
        check_change(report, cat, words, line, i, i in elsewhere)
        report.line = False
    split = len(chosen) if s["changes"] else 0
    section = [actual, *(e.text() for e in lines[:split]), *(e.text() for e in more),
               *(e.text() for e in lines[split:])]
    if unordered and chosen and s["changes"]:
        section.append(sentence)
    return section, sentence if unordered and not chosen else ""


def small_line(cat, i):
    """For an unsettled change, check the list of other differences followed by the reason for uncertainty."""
    if i < len(cat.view.get("changes", [])):
        return ""
    c = cat.changes[i]
    return clean(" · ".join([*c.get("what", []), *([c["why"]] if c.get("why") else [])]))


def change_parts(cat, s, c, elsewhere, value, missing):
    row, rid = cat.rows[c["row"]], c["runtime"]
    labels, measures = cat.labels, cat.clock_measures([row])
    mid = c["measure"]
    if not contains(value, measures[mid]["label"]):
        missing("measure", measures[mid]["label"])
    fields = []
    if elsewhere:
        place = clean(" · ".join(labels[k][row[k]] for k in AXES)) + " · "
        if not value.startswith(place):
            missing("place", place)
        fields.extend(AXES)
    elif "*" in (s["machine"], s["processor"]):
        fields.extend(AXES[:2])
    fields.extend(("model", "condition"))
    for k in fields + ["runtime"]:
        name = labels[k][rid if k == "runtime" else row[k]]
        if not contains(value, name):
            missing(k, name)
    variant = c.get("variant")
    if variant and not re.search(re.escape(clean(labels["runtime"][rid])) +
                                 r"[\s·,:()—-]+" + re.escape(clean(variant)), value):
        missing("variant", variant)
    parts = [labels[k][row[k]] for k in fields]
    parts.append(labels["runtime"][rid])
    if variant:
        parts.append(variant)
    if packages := c.get("facts", {}).get("packages"):
        parts.append(" → ".join(packages))
    parts.append(measures[mid]["label"])
    return parts


def change_ending(c, words, unsettled, value, missing):
    way = c.get("word") or words.get(c["way"], c["way"])
    if not contains(value.lower(), way.lower()):
        missing("way", way)
    p = Decimal(str(c["percent"]))
    percent = printed_at(p, 1)
    if p >= 10 or percent[0] == "10.0":
        percent = printed_at(p, 0)
    pattern = number_pattern(percent, signed=True) + r"\s*%"
    if not re.search(pattern, value):
        missing("percent", percent)
    tail = "" if c.get("shown", True) else r"\s*,\s*" + re.escape(words.get("notShown", "the table shows another build, file or setting"))
    if unsettled:
        reason = {"file": "fileChanged", "settings": "settingChanged", "unsure": "fileUnsure"}.get(c.get("changed"))
        suffix = words["notSettled"] + (": " + words[reason] if reason else "")
        tail += re.escape(" · " + suffix)
    elif c.get("in_turns") is False:
        tail += re.escape(" · " + MEANING["notInTurns"])
    if not re.search(pattern + r"\s+" + re.escape(clean(way)) + tail + "$", value):
        missing("word and shown", way + tail)
    return pattern + " " + re.escape(clean(way)) + tail


def check_change(report, cat, words, line, i, elsewhere):
    c = cat.changes[i]
    row, rid = cat.rows[c["row"]], c["runtime"]
    details = [e for e in line.inside() if "data-what" in e.attrs]
    value = clean(" ".join(outline(line, dict.fromkeys(details, "")))) if details else line.text()
    what = small_line(cat, i)
    report.same(f"change {i} what", [(e.tag, e.text()) for e in details],
                [("small", what)] if what else [], row, rid)
    if what:
        report.same(f"change {i} what position", line.text(), value + " " + what, row, rid)

    def missing(key, want):
        report.fault(f"change {i} {key}", value, want, row, rid)

    parts = change_parts(cat, report.state, c, elsewhere, value, missing)
    ending = change_ending(c, words, i >= len(cat.view.get("changes", [])), value, missing)
    measures, mid = cat.clock_measures([row]), c["measure"]
    numbers = [cat.view["numbers"][str(c[k])] for k in ("from", "to")]
    old, new = (c.get(k + "_value", n["values"][mid]["v"]) for k, n in zip(("from", "to"), numbers))
    if old != new:
        better = (new > old) == (measures[mid]["better"] == "high")
        report.same(f"change {i} direction", c["way"], "faster" if better else "slower", row, rid)
    releases = [n.get("label") or (n["release"] if "(" + clean(n["release"]) + ")" in value
                                    else brief(n["release"])) for n in numbers]
    if not ordered(value, releases) or not all(contains(value, r) for r in releases):
        missing("releases", releases)
    values = [printed(v, measures[mid]) for v in (old, new)]
    steps = [number_pattern(v) + r"\s*\(" + re.escape(clean(r)) + r"\)" for v, r in zip(values, releases)]
    if not re.search(r"\s*→\s*".join(steps), value):
        missing("values", values)
    # Whose clock it is stands right after the two values, and only where the entry names one.
    clock = words[{"engine": "engineClock", "launches": "launchesClock"}[c["clock"]]] if c.get("clock") else ""
    said = re.search(r"\s*→\s*".join(steps) + r"\s*([^·]*?)\s*·", value)
    report.same(f"change {i} clock", said[1] if said else None, clock, row, rid)
    prefix = r"(?: · |, | )".join(re.escape(clean(x)) for x in parts)
    unit = re.escape(clean(measures[mid].get("unit", "")))
    whole = (prefix + rf"(?: \({unit}\))? " + r"\s*→\s*".join(steps) +
             (" " + re.escape(clock) if clock else "") + r"(?: · | )" + ending)
    if not re.fullmatch(whole, value):
        missing("text", parts)


def is_address(text):
    if not re.fullmatch(r"https://\S+", text, re.I):
        return False
    try:
        url = urlsplit(text)
        return bool(url.hostname) and url.port != 0
    except ValueError:
        return False


def source_ok(cell, source):
    links = [a.attrs["href"] for a in cell.inside("a") if "href" in a.attrs]
    if is_address(source):
        return source in links
    return not links and clean(source) in cell.text()


def explanation(cell, v, m, words):
    if cell is None:
        return words.get("missing", "Not measured")
    why = cell.get("why", {})
    for k in (v, "*"):
        reason = why.get(k, {})
        if isinstance(reason, str):
            return reason
        if m in reason:
            return reason[m]
    return ""


def letter(index):
    prefix, value = divmod(index, 26)
    return (letter(prefix - 1) if prefix else "") + chr(ord("a") + value)


def needs_letter(entry, measure):
    return entry.get("letter") is True or measure in entry.get("holds", ())


def labelled(text, labels):
    """A word with its labels behind it, each in quotation marks and otherwise as it is."""
    return text + (": " + " / ".join(f'"{x}"' for x in labels) if labels else "")


def paired_brackets(text):
    stack = []
    for char in text:
        if char in "([":
            stack.append(")" if char == "(" else "]")
        elif char in ")]" and (not stack or stack.pop() != char):
            return False
    return not stack and not re.search(r"\(\s*\)|\[\s*\]", text)


def release_name(number):
    return number.get("label") or brief(number["release"])


def frequent(values):
    # Counter preserves encounter order when frequencies tie.
    top = collections.Counter(values).most_common(1)
    return top[0][0] if top else ""


def shown(row, t, v, m):
    return row["cells"].get(t, {}).get("show", {}).get(v, {}).get(m)


def release_counts(view, entry, mode, withheld):
    """Count shown rows once. Names also come from numbers in Details."""
    hit = total = 0
    rt = next(r for r in view["runtimes"] if r["id"] == entry["runtime"])
    separate = rt.get("counted_apart", ())
    names = collections.defaultdict(set)
    today = view["made"]["at"][:10]
    for row in view["rows"]:
        if row["machine"] != entry["machine"] or row["processor"] != entry["processor"] or row["id"] in withheld:
            continue
        cell = row["cells"].get(entry["runtime"], {})
        picks = cell.get("show", {}).get(mode, {}).values()
        shown = set()
        for ref in cell.get("all") or ():
            n = view["numbers"][str(ref)]
            if n.get("apart") or printed_date(n) > today:
                continue
            if "program" in entry:
                if n.get("program") != entry["program"]:
                    continue
            elif n.get("program") in separate:
                continue
            names[n["release"]].add(release_name(n))
            if ref in picks:
                shown.add(n["release"])
        total += bool(shown)
        hit += entry["release"] in shown
    return hit, total, {r: next(iter(labels)) for r, labels in names.items() if len(labels) == 1}


def release_text(entry, labels, made, hit, total, names, words):
    """Use a short name only when it is the same for every build here."""
    runtime = labels["runtime"][entry["runtime"]]
    release = names.get(entry["release"], entry["release"])
    if program := entry.get("program"):
        suffix = " " + entry["release"]
        if release.endswith(suffix):
            program, release = release.removesuffix(suffix), entry["release"]
        elif program.startswith(entry["runtime"] + "-"):
            program = program[len(entry["runtime"]) + 1:]
            program = program[:1].upper() + program[1:]
        runtime += " " + program
    before = entry.get("before")
    text = words["releaseFirst"]
    if "regular_since" in entry:
        text += words["releaseRegular"] + (words["releaseBefore"] if before else "")
    count = "releaseOne" if total == 1 else "releaseAll" if hit == total else "releaseSome"
    return (text + ". " + words[count]).format(
        runtime=runtime, release=release, machine=labels["machine"][entry["machine"]],
        processor=labels["processor"][entry["processor"]], since=day(entry["since"], made),
        regular=day(entry["regular_since"], made) if "regular_since" in entry else "",
        before=names.get(before, before), n=f"{hit:,}", total=f"{total:,}")


def plain_claims(report, cat):
    """Check claims supplied by the file itself once, before comparing draws with it."""
    view = cat.view
    names = {name: t for t, name in cat.labels["runtime"].items()}
    runtime = "(?:" + "|".join(map(re.escape, names)) + ")"
    ranking = re.compile(r"(?<!\w)" + runtime + r"\s+(?:beats?|wins?|is\s+(?:[\d.]+\s*%\s*)?"
                         r"(?:faster|slower|better|worse|fastest|best))\b", re.I)
    quoted = re.compile(r"(?:^|: )(" + runtime + r") ([\d,.]+)$")
    metric = re.compile(r"\b(?:highest|fastest) (decode|whole reply)\b")

    def neutral(field, text, *where, number=None):
        if ranking.search(text):
            report.fault("plain " + field, text, "numbers and conditions without a runtime ranking", *where)
            if number is not None:
                report.findings[-1]["number"] = int(number)

    def excluded(n):
        if n.get("checked") is False or n["values"][DECODE].get("how") == "estimate":
            return True
        for word in n.get("words", []):
            if word in ("the reply repeats itself", "the reply does not answer the question",
                        "answers failed the check", "too few runs"):
                return True
            counts = re.fullmatch(r"(\d+) of (\d+) (?:passes|runs)", word)
            if counts and int(counts[1]) < int(counts[2]):
                return True
        return False

    neutral("legend", view.get("legend", ""))
    for note in view.get("notes", []):
        neutral("note", note["title"] + " " + note["text"])
    for mode in cat.modes.values():
        label = metric.search(mode["label"].lower())
        about = metric.search(mode.get("about", "").lower())
        if label and about:
            report.same("plain view " + mode["id"], label[1], about[1])
    for ref, n in view["numbers"].items():
        for text in n.get("notes", []):
            neutral("record " + ref, text, None, n["runtime"], number=ref)
    for row in cat.rows.values():
        for t, cell in row["cells"].items():
            for mode, shown_ids in cell.get("show", {}).items():
                report.state = dict(view=mode)
                if shown_ids.get(DECODE) is not None:
                    n = view["numbers"][str(shown_ids[DECODE])]
                    if not n.get("uncoloured") and excluded(n):
                        report.fault("plain record " + mode, shown_ids[DECODE], "uncoloured Decode with a mark", row, t)
                        report.findings[-1]["number"] = shown_ids[DECODE]
                for entry in cell.get("beside", {}).get(mode, []):
                    word = entry if isinstance(entry, dict) else {"text": entry}
                    neutral("beside", word["text"], row, t)
                    claim = quoted.search(word["text"])
                    mid = word.get("measure")
                    if claim and mid in shown_ids:
                        ref = shown(row, names[claim[1]], mode, mid)
                        if ref is not None:
                            value = view["numbers"][str(ref)]["values"][mid]["v"]
                            report.same("plain beside " + mode, claim[2], printed(value, cat.measures[mid])[0], row, t)
    report.state = {}


def green_runtimes(cat, row, mode, runtimes):
    return green_and_loss(cat, row, mode, runtimes)[0]


def green_and_loss(cat, row, mode, runtimes):
    """Return the green runtimes, what to name below the table and whether to explain its reason.

    What to name is None, or a runtime and the number whose speed took green from another one.
    """
    speeds, excluded, waiting, paused = {}, set(), set(), set()
    absent = {}
    one_day = cat.modes[mode].get("one_day")
    newest = cat.newest if one_day else None
    for t in runtimes:
        ref = shown(row, t, mode, DECODE)
        if ref is not None:
            record = cat.view["numbers"][str(ref)]
            speeds[t] = cat.speeds[str(ref)]
            paused.add(record.get("paused", False))
            if record.get("uncoloured"):
                excluded.add(t)
            if "unchecked" in (record.get("uncoloured") or ()):
                waiting.add(t)
        elif newest:
            other = shown(row, t, newest, DECODE)
            if other is not None:
                other = str(other)
                paused.add(cat.view["numbers"][other].get("paused", False))
                absent[t] = cat.speeds[other], bool(cat.view["numbers"][other].get("uncoloured"))
    if len(speeds) < 2 or len(paused) > 1:
        return set(), None, False
    fastest = max(speeds.values())
    if any(speeds[t] == fastest for t in excluded):
        return set(), None, False
    edge = Fraction(19, 20)
    threshold = fastest * edge
    if any(speeds[t] >= threshold for t in waiting):
        return set(), None, False
    green = {t for t, speed in speeds.items() if t not in excluded and speed >= threshold}
    if not one_day:
        # A word may tell of a faster set of runs. It takes green from the other runtimes only, whatever is wrong with that set.
        takers, lost = [], set()
        for t in speeds:            # in the order of the runtimes
            for word in row["cells"][t].get("beside", {}).get(mode, ()):
                if isinstance(word, dict) and word.get("measure") == DECODE and "number" in word:
                    speed = cat.speeds[str(word["number"])]
                    taken = {other for other in green - {t} if speeds[other] < speed * edge}
                    if taken:
                        lost |= taken
                        takers.append((speed, t, word["number"]))
        if not takers:
            return green, None, False
        _, first, ref = max(takers, key=lambda x: x[0])
        return green - lost, (first, ref), False
    if not absent:
        return green, None, False
    # On a tie prefer a reason, then keep the order of the runtimes.
    first = max(absent, key=absent.get)
    speed, plain = absent[first]
    named = first, shown(row, first, newest, DECODE)
    if speed < fastest:
        return green, None, False
    threshold = speed * edge
    kept = {t for t in green if speeds[t] >= threshold}
    if plain:
        # Mention the reason only if speed alone would leave some green.
        return set(), named, bool(kept)
    return kept, named if kept != green else None, False


def outline(root, blocks):
    """Keep the positions of independently checked subtrees in the text."""
    for child in root.children:
        if isinstance(child, str):
            yield child
        elif child in blocks:
            yield blocks[child]
        elif child.tag not in ("style", "script", "template"):
            yield from outline(child, blocks)


class Grid:
    def __init__(self, report, cat, words):
        self.report, self.cat, self.words = report, cat, {**MEANING, **PLAIN_WORDS, **words}
        self.view, self.labels = cat.view, cat.labels
        self.s = report.state
        report.line = False
        self.made = self.view["made"]["at"]
        self.made_day = day(self.made, self.made)
        self.mids = cat.measures_of(self.s)
        self.table_measures = cat.measures
        self.colour = self.s.get("colour") and DECODE in self.mids and not cat.orders
        self.listing_key = "unlisted" if cat.orders else "unusual"
        self.green_boxes = set()
        self.v = self.s["view"]
        self.mode = cat.modes[self.v]
        self.one_day = self.mode.get("one_day", False)
        self.pair = cat.pairs.get(self.s["compare"], [])
        self.found = {k for k, label in self.labels["model"].items()
                      if fold(self.s["find"]) in fold(label)}
        self.opened = set(open_rows(self.s, cat))
        self.withheld = cat.withheld.get(self.v, {})
        self.whole = self.v not in cat.table_modes
        self.withheld_here = {}
        self.sort_marks = set()
        self.sort_available = set()
        self.runtimes = [t for t in self.labels["runtime"] if not self.pair or t in self.pair]
        self.first = (self.pair or self.runtimes)[0]
        self.tails = {}
        self.mark_counts = collections.Counter()
        self.notice_links = set()
        self.notices = collections.defaultdict(list)

    def speaker(self, text):
        return next((t for t, name in self.labels["runtime"].items() if text.startswith(name + ": ")), None)

    def mentioned(self, part):
        """The runtime that a part of a word speaks of: the first whose label stands in it as a word of its own."""
        found = []
        for t, name in self.labels["runtime"].items():
            m = re.search(r"(?<![\w-])" + re.escape(name) + r"(?![\w-])", part)
            if m:
                found.append((m.start(), t))
        return min(found, key=lambda item: item[0])[1] if found else None

    def filter_word(self, text):
        """The parts of a word that speak of the chosen pair. Many tables ask it of one text, so the catalogue keeps the answers."""
        if not self.pair:
            return text
        known = self.cat.filtered
        key = text, *self.pair
        if key not in known:
            known[key] = self.parts_of_pair(text)
        return known[key]

    def parts_of_pair(self, text):
        keep, named, included = True, False, False
        parts = []
        for part in text.split("; "):
            t = self.mentioned(part)
            if t:
                named = True
                keep = t in self.pair
                included |= keep
            if keep:
                parts.append(part)
        return "; ".join(parts) if not named or included else ""

    def entries(self, cell, mid=None):
        alone = cell.get("beside_in", {}).get(self.s["compare"], {}).get(self.v, []) if self.pair else []
        for entry in [*cell.get("beside", {}).get(self.v, []), *alone]:
            word = {"text": entry} if isinstance(entry, str) else entry
            if mid and word.get("measure", mid) != mid:
                continue
            text = self.filter_word(word["text"])
            if text:
                yield word, text

    def winning(self, cell, m):
        wins = (cell.get("best_in", {}).get(self.s["compare"], {}) if self.pair
                else cell.get("best", {}))
        return m in wins.get(self.v, [])

    def newest_value(self, ref, m):
        measure = self.cat.measures[m]
        value = self.view["numbers"][str(ref)]["values"][m]
        estimate = " (estimate)" if value.get("how") == "estimate" else ""
        return f"{printed(value['v'], measure)[0]} {measure['unit']}{estimate}"

    def prepare(self, rows, used):
        # Freeze the list order before the body is sorted. Each occurrence
        # counts, including two measures that refer to the same record.
        numbers = {}
        uncoloured = {}
        releases = collections.defaultdict(list)
        self.dates = {}
        self.green = False
        self.green_by_row, self.less = {}, {}
        for row in rows:
            if self.colour and row["id"] not in self.withheld:
                green, lost, plain_too = green_and_loss(self.cat, row, self.v, self.runtimes)
                self.green_by_row[row["id"]] = green
                if lost:
                    lost_to, ref = lost
                    model, condition = (self.labels[k][row[k]] for k in ("model", "condition"))
                    claim = row["id"], lost_to, self.v, self.s["compare"]
                    self.less[claim] = (f"{model} {condition}: {self.labels['runtime'][lost_to]}, "
                                        f"{self.newest_value(ref, DECODE)}")
                    if plain_too:
                        self.less[claim] += f" ({self.words['plainToo']})"
            dates = []
            for m in self.mids:
                for t in used:
                    ref = shown(row, t, self.v, m)
                    if ref is None:
                        continue
                    n = self.view["numbers"][str(ref)]
                    numbers[row["id"], t, m] = row
                    if (not self.cat.orders and m == DECODE and n.get("uncoloured")
                            and (self.colour or n["uncoloured"] != ["unchecked"])):
                        uncoloured[row["id"], t, m] = n["uncoloured"]
                    releases[t, m].append(release_name(n))
                    dates.append(printed_date(n))
                    self.green |= self.winning(row["cells"][t], m)
            if self.one_day and dates:
                ends = sorted({min(dates), max(dates)})
                self.dates[row["id"]] = "–".join(day(d, self.made) for d in ends)
                continue
            iso = row.get("day") if self.one_day else frequent(dates)
            if isinstance(iso, dict):
                iso = iso.get(self.v)
            self.dates[row["id"]] = day(iso, self.made) if iso else ""
        self.releases = {col: frequent(values) for col, values in releases.items()}
        self.words_at(numbers, uncoloured)
        if self.less:
            why = (self.words["lessGreen"].replace("{view}", self.labels["view"][self.cat.newest]) if self.one_day
                   else self.words["lessGreenFaster"])
            self.said.append(("data-less", "", why + ": " + "; ".join(self.less.values()), None))

    def words_at(self, numbers, uncoloured=None):
        # A carrier always keeps the unabridged text. Assign display
        # destinations first, then visit recipients in reading order.
        self.titles = {k: {} for k in numbers}
        self.stars = set(uncoloured or ())
        assigned = collections.defaultdict(list)
        for key, row in numbers.items():
            line, t, m = key
            for entry, text in self.entries(row["cells"][t], m):
                # Labels stay apart from the word, so that nothing takes them apart or matches them.
                own = entry.get("labels", ())
                whole = labelled(text, own)
                self.titles[key][whole] = None
                if entry.get("details"):
                    continue
                caption = self.filter_word(entry["short"]) if "short" in entry else text
                owner = self.speaker(caption)
                dest = line, owner, m
                if dest in numbers:
                    caption = caption[len(self.labels["runtime"][owner])+2:]
                else:
                    dest = key
                is_letter = needs_letter(entry, m)
                # An untimed file keeps the star unless unchecked answers are its only reason.
                if (is_letter and dest in self.stars and
                        (not entry.get("ground") or uncoloured[dest] == ["unchecked"])):
                    self.stars.remove(dest)
                assigned[dest].append((caption, text, whole, own, is_letter))

        self.codes, self.letters = {}, collections.defaultdict(list)
        marks, titles, values = {}, collections.defaultdict(dict), collections.defaultdict(list)
        ordinary = collections.defaultdict(set)
        marked = set()
        word_labels = collections.defaultdict(dict)  # each letter's labels, once, as a reader meets them
        for key, row in numbers.items():
            entries = assigned[key]
            # A bare kind and the same kind with a number share one letter.
            letters = {}
            prefix = self.labels["runtime"][key[1]] + ": "
            for cap, text, whole, own, is_letter in entries:
                # A shared short caption does not make two full texts equal.
                if whole.removeprefix(prefix) not in self.titles[key]:
                    self.titles[key][whole] = None
                if is_letter:
                    numeric = re.fullmatch(r"(.+?): ([0-9].*)", cap)
                    name = numeric[1] if numeric else cap
                    letters.setdefault(name, []).append((text, numeric, own))
                    marked.add(cap)
            for cap, *_, is_letter in entries:
                if not is_letter and not any(cap in name for name in letters):
                    ordinary[cap].add(key)
            codes = []
            for name, sources in letters.items():
                # A longer word that holds this one stands for it too, but not for a word with labels of its own.
                if (not any(own for *_, own in sources) and
                        any(name != other and name in other for other in letters)):
                    continue
                if name not in marks:
                    marks[name] = letter(len(marks))
                codes.append(marks[name])
                self.letters[key].append(name)
                for text, numeric, own in sources:
                    titles[name][text] = None
                    word_labels[name].update(dict.fromkeys(own))
                    if numeric:
                        model, condition = (self.labels[k][row[k]] for k in ("model", "condition"))
                        values[name].append(f"{model} {condition} {numeric[2]}")
            self.codes[key] = ",".join(sorted(codes, key=lambda x: (len(x), x)))
        self.said = []
        for name, code in marks.items():
            caption = name + (": " + ", ".join(values[name]) if values[name] else "")
            self.said.append(("data-mark", code, labelled(caption, word_labels[name]), " · ".join(titles[name])))
        common = self.common_words(numbers, ordinary, marked)
        if self.stars:
            self.said.append(("data-stars", "*", self.words["star"], None))
        self.said.extend(("data-common", "", text, None) for text in common)

    def common_words(self, numbers, ordinary, marked):
        sizes = collections.Counter((t, m) for _, t, m in numbers)
        common = []
        for word, keys in ordinary.items():
            counts = collections.Counter((t, m) for _, t, m in keys)

            def qualifies(count, total):
                return word not in marked and count >= 6 and 2 * count > total

            def sentence(prefix, count, total):
                common.append(f"{prefix}{word} ({count:,} of {total:,} numbers)")

            if qualifies(len(keys), len(numbers)):
                sentence("", len(keys), len(numbers))
                continue
            covered = {col for col in counts if qualifies(counts[col], sizes[col])}
            for t in self.runtimes:
                cols = [(t, m) for m in self.mids if sizes[t, m]]
                name = self.labels["runtime"][t]
                if cols and covered.issuperset(cols):
                    sentence(name + ": ", sum(counts[c] for c in cols), sum(sizes[c] for c in cols))
                else:
                    for col in cols:
                        if col in covered:
                            label = self.table_measures[col[1]]["label"].lower()
                            sentence(f"{name}, {label}: ", counts[col], sizes[col])
            self.stars.update(k for k in keys if k[1:] not in covered)
        return common

    def is_yet(self, row, t, reason):
        # The cell records presence across all views. A specific reason wins.
        return ((key(row), row["model"], t) in self.cat.yet and
                (not reason or reason == self.words.get("missing", "Not measured yet")))

    def prepare_notices(self, expected):
        drawn = {key(rows[0]) for rows, _ in expected.values()}
        for entry in self.view.get("not_yet", []):
            if not matches(entry, self.s):
                continue
            place = key(entry)
            if place not in drawn and self.s["machine"] == "*":
                continue
            missing = entry["views"].get(self.v, {})
            models = {k: [t for t in self.runtimes if t in missing[k]]
                      for k in self.labels["model"] if k in self.found and k in missing}
            models = {k: ts for k, ts in models.items() if ts}
            if models:
                self.notices[place if place in drawn else None].append((entry, models))
                self.mark_counts["data-not-yet"] += 1

    def check_notices(self, root, row, notices):
        if row:
            actual = [e for e in root.inside(skip=("table",)) if "data-not-yet" in e.attrs]
        else:
            actual = [e for e in root.origins["data-not-yet"] if not e.ancestor("table")]
        report = self.report
        report.same("not-yet sentences", len(actual), len(notices), row)
        sentences = []
        for element, (entry, models) in zip(actual, notices):
            place = key(entry)
            measured = {r["model"] for r in self.cat.pools[place] if any(c.get("all") for c in r["cells"].values())}
            whole, short = [], []
            for model, ts in models.items():
                name = self.labels["model"][model]
                names = ", ".join(self.labels["runtime"][t] for t in ts)
                whole.append(f"{name}: {names}")
                short.append(f"{name} ({names})" if model in measured else name)
            text = self.words["notYet"] + ": " + ", ".join(short[:5])
            if len(short) > 5:
                text += f' {self.words["and"]} {len(short)-5:,} {self.words["morePlaces"]}'
            earlier = self.labels["machine"][entry["at"]]
            text += f'. {self.words["see"]} {earlier}'
            report.same("not-yet element", element.tag, "small", entry)
            report.wording("not-yet title", element.attrs.get("title", ""), " · ".join(whole), entry)
            report.wording("not-yet sentence", element.text(), text, entry)
            if row:
                report.same("not-yet foot", element.ancestor("tfoot") is not None, True, row)
            elif self.s["processor"] == "*":
                text = self.labels["processor"][entry["processor"]] + " " + text
            sentences.append(text)
            links = [a for a in element.inside() if "data-place" in a.attrs]
            self.notice_links.update(links)
            report.same("not-yet link", [(a.tag, a.text()) for a in links], [("a", clean(earlier))], entry)
            if links:
                self.notice_address(links[0].attrs.get("href", ""), entry, models)
                report.asked["not-yet sentences"].add(place + (entry["at"], self.v, self.s["compare"]))
        return sentences

    def notice_address(self, href, entry, models):
        target = entry["at"], entry["processor"], entry["task"]
        offered, _ = self.cat.options(target, self.v)
        # Reapply choices in the destination's catalogue, independently of
        # both the address writer and the reader used to follow the link.
        state = self.cat.base(target, self.v)
        for k in ("measure", "compare", "view"):
            if self.s[k] in offered[k]:
                state[k] = self.s[k]
        for k in ("find", "changes", "left", "others", "colour"):
            if k not in state:
                continue
            state[k] = self.s[k]
        rows = self.cat.pools[target]
        state["open"] = [i for i in self.s["open"] if i in self.opened and key(self.cat.rows[i]) == target]

        destination = Report()
        destination.state = state
        grid = Grid(destination, self.cat, self.words)
        eligible = [r for r in rows if grid.eligible(r)]
        hidden, _ = grid.visibility(eligible)
        hidden -= grid.opened
        # One visible match for a model cannot stand in for another runtime or measure.
        promised, visible = set(), set()
        for r in eligible:
            found = {(r["model"], t, m) for t in models.get(r["model"], ()) for m in grid.mids
                     if shown(r, t, self.v, m) is not None}
            promised |= found
            if r["id"] not in hidden:
                visible |= found
        if promised - visible:
            state["others"] = True

        sort = self.s["sort"]
        by = grid.mids
        if sort == "*":
            # Only gaps on matching lines visible after following the link count.
            lines = [r for r in eligible if r["model"] in grid.found and (state["others"] or r["id"] not in hidden)]
            by = [m for m in by if any(grid.gap(r, m) for r in lines)]
        if by and (sort == "*" or sort in (grid.pair or runtimes(self.view, rows))):
            state.update(sort=sort, by=self.s["by"] if self.s["by"] in by else by[0])

        pairs = parse_qsl(href[1:], keep_blank_values=True)
        params = dict(pairs)
        if "compare" in params and params["compare"] not in self.cat.pairs:
            params["compare"] = params["compare"].replace(",", "~")
        expected = parameters(state, self.cat)
        # The link may spell out axes even where they are the defaults.
        for k in AXES:
            if k in params:
                expected[k] = state[k]
        if not href.startswith("#") or len(params) != len(pairs) or params != expected:
            self.report.fault("not-yet address", href, "#" + urlencode(expected), entry)
        if href.startswith("#"):
            self.report.destinations[href] = state

    def check_cell(self, td, row, rid, m, green):
        report = self.report
        report.places += 1
        where = row, rid
        key = row["id"], rid, m
        a = td.attrs
        report.line = False
        for k, want in (("data-row", row["id"]), ("data-runtime", rid), ("data-measure", m)):
            report.same(k, a.get(k), want, *where)
        report.line = row["id"]
        cell = row["cells"].get(rid)
        ref = shown(row, rid, self.v, m)
        report.same("data-number", a.get("data-number"), None if ref is None else str(ref), *where)
        report.same("data-why", "data-why" in a, ref is None, *where)
        title = clean(a.get("title", ""))
        nodes = list(td.inside())
        for source, attr, targets in self.references.get(td, ()):
            label = clean(" ".join(e.text() for e in targets if e))
            if None in targets or label not in (source.text(), td.text(), title):
                report.fault("accessible label", (attr, source.attrs[attr], label), source.text(), *where)
        reason = explanation(cell, self.v, m, self.words) if ref is None else ""
        yet = ref is None and self.is_yet(row, rid, reason)
        report.same("data-yet", "data-yet" in a, yet, *where)
        if ref is None:
            if yet:
                self.mark_counts["data-yet"] += 1
                if "data-yet" in a:
                    report.asked["yet cells"].add(key + (self.v, self.s["compare"]))
            elif self.one_day and self.cat.newest:
                newest = self.cat.newest
                other = shown(row, rid, newest, m)
                if other is not None:
                    reason = reason.removesuffix(".")
                    reason += f". {self.labels['view'][newest]}: {self.newest_value(other, m)}."
            report.same("empty place", td.text(), self.words["yet"] if yet else self.words.get("dash", "—"), *where)
            report.same("why title", title, self.words["notYet"] if yet else clean(reason), *where)
            if nodes or td.has("best"):
                report.fault("empty place markup", [e.tag for e in nodes], "dash alone", *where)
            return
        num = self.view["numbers"][str(ref)]
        forms = printed(num["values"][m]["v"], self.cat.measures[m])
        values = [e for e in nodes if e.tag == "b" and e.has("v")]
        report.same("b.v", [b.text() for b in values], list(forms), *where)
        boxes = [e for e in nodes if e.tag == "span" and e.has("n")]
        if self.cat.orders:
            best = self.winning(cell, m)
            field = "best_in" if self.pair else "best"
        else:
            best = m == DECODE and rid in green
            field = "green number" if self.colour else "green without switch"
            if best:
                self.green_boxes.update(boxes)
        report.same(field, [b.has("best") for b in boxes], [best], *where)
        if any(e.has("best") and e not in boxes for e in [td, *nodes]):
            report.fault("best class", "outside span.n", "only on winning span.n", *where)
        letters, star = self.codes[key], key in self.stars
        supers = [e for e in nodes if e.tag == "sup"]
        report.same("value letters", [e.text() for e in supers], [letters] if letters else [], *where)
        buttons = [e for e in nodes if e.tag == "button"]
        label = self.words["star"]
        actual = [(e.attrs.get("data-star"), e.attrs.get("aria-label"), e.text()) for e in buttons]
        report.same("place button", actual, [(row["id"], label, "*")] if star else [], *where)
        self.mark_counts["data-star"] += int(star)
        marks = [e for e in nodes if e.tag == "span" and e.has("m")]
        small = [e for e in nodes if e.tag == "small"]
        if (len(td.elements()) != 1 or td.elements()[0].tag != "div" or
                td.elements()[0].elements() != boxes + marks + small or
                len(boxes) != 1 or boxes[0].elements() != values or
                len(marks) != 1 or marks[0].elements() != supers + buttons):
            report.fault("place markup", [e.tag for e in nodes], "div with span.n, span.m, optional small", *where)

        release, date = release_name(num), "" if self.one_day else day(printed_date(num), self.made)
        parts = []
        if release != self.releases[rid, m]:
            parts.append(release)
        if date and date != self.dates[row["id"]]:
            if parts:
                parts.append("·")
            parts.append(date)
        actual = [[(e.tag, e.has("dot"), e.text()) for e in x.elements()] for x in small]
        expected = [("span", p == "·", clean(p)) for p in parts]
        report.same("small release, day, beside", actual, [expected] if parts else [], *where)
        clock = self.cat.clock_name(num) if self.cat.measures[m].get("first_text") else None
        whole = " · ".join(filter(None, [num["release"], date, clock, *self.titles[key]]))
        report.wording("place title", title, whole, *where)
        want = " ".join([forms[0], letters, "*" if star else "", *parts])
        report.wording("place text order", td.text(), want, *where)
        claim = row["id"], rid, self.v, m, self.s["compare"]
        report.asked["numbers"].add(claim)
        if best:
            report.asked["marks"].add(claim)
        for name in self.letters[key]:
            report.asked["letters"].add(claim + (name,))

    def check_withheld(self, doc):
        report = self.report
        seen = set()
        for tr in doc.origins["data-withheld"]:
            rid = tr.attrs["data-withheld"]
            row = self.withheld.get(rid)
            if not row:
                report.fault("withheld without entry", rid, "no line", dict(id=rid))
            elif rid in seen:
                report.fault("withheld duplicate", rid, "one line", row)
            elif rid not in self.withheld_here:
                field = "filters" if self.eligible(row) else "runtimes"
                report.fault("withheld " + field, rid, "no line", row)
            else:
                table = tr.ancestor("table")
                part = table.attrs.get("data-part") if table and tr.parent.tag in ("tbody", "table") else None
                report.same("withheld placement", (tr.tag, clean(part)),
                            ("tr", row["machine"] + " " + row["processor"]), row)
            seen.add(rid)
        for rid, row in self.withheld_here.items():
            if rid not in seen:
                report.fault("withheld missing line", "absent", rid, row)

        # A stray record can also turn up in another row, a plot, or Changes.
        if not self.withheld:
            return
        refs = {str(ref): row for rid, row in self.withheld.items() for ref in references([self.cat.rows[rid]])}
        for attr in ("data-number", "data-to", "data-row", "data-line", "data-open", "data-gap",
                     "data-details", "data-more-of", "data-change"):
            for node in doc.origins[attr]:
                value = node.attrs[attr]
                if attr == "data-change":
                    if not value.isdecimal() or int(value) >= len(self.cat.changes):
                        continue
                    value = self.cat.changes[int(value)]["row"]
                row = (refs if attr in ("data-number", "data-to") else self.withheld).get(value)
                if row:
                    field = "opened" if attr in ("data-open", "data-details") else "number elsewhere"
                    report.fault("withheld " + field, (attr, value), "absent", row)

    def left_out(self, doc):
        report = self.report
        lines = doc.origins["data-left-out"]
        n = len(self.withheld)
        wanted = {}
        if self.whole:
            wanted["view"] = self.words["withheldView"].format(day=self.made_day)
        else:
            if n:
                total = self.view["withheld_of"][self.v]
                caption = MEANING["withheldOne" if n == 1 else "withheldMany"]
                wanted[""] = caption.format(n=f"{n:,}", N=f"{total:,}")
            for entry in self.view.get("withheld_parts", []):
                if entry["view"] == self.v:
                    part = entry["of"]
                    name = self.words["withheldParts"][part]
                    wanted[part] = self.words["withheldPart"].format(part=name, day=self.made_day)
                    if not n and part in ("totals", "list"):
                        wanted[part] += " " + self.words["rowsStand"]

        actual = [(e.tag, e.attrs["data-left-out"]) for e in lines]
        report.same("withheld parts", actual, [("p", part) for part in wanted])
        summaries = [e for e in lines if not e.attrs["data-left-out"]]
        if "" not in wanted:
            report.same("withheld unexpected summary", len(summaries), 0)
        elif not summaries:
            report.fault("withheld missing summary", "absent", wanted[""])
        else:
            report.same("withheld summary count", len(summaries), 1)
            text = summaries[0].text()
            counts = re.findall(r"\d[\d,]*", text)
            if text != clean(wanted[""]) and len(counts) == 2:
                report.same("withheld n", counts[0], f"{n:,}")
                report.same("withheld N", counts[1], f"{total:,}")
        for line in lines:
            part = line.attrs["data-left-out"]
            if part in wanted:
                field = "summary" if not part else "view text" if part == "view" else "part text"
                report.wording("withheld " + field, line.text(), wanted[part])
        return " ".join(wanted.values())

    def withheld_line(self, tr, row, width, last):
        report = self.report
        before = report.count
        cells = columns(tr)
        report.same("withheld cells", [c.tag for c in tr.elements()], ["th", "td"], row)
        if len(cells) != 2:
            return
        th, td = cells
        self.spans(cells, [1, width], row)
        report.same("withheld colspan", td.attrs.get("colspan"), str(width), row)
        report.same("withheld head", th.attrs.get("scope"), "row", row)
        self.head(th, row, last)
        date = day(row["since"], self.made)
        text = td.text()
        nodes = [tr, *tr.inside()]
        if any(e.tag in ("button", "details") or "data-open" in e.attrs or "onclick" in e.attrs
               or e.attrs.get("role") == "button" for e in nodes):
            report.fault("withheld button", tr.text(), "no button", row)
        if any(e.has("best") or re.search(r"(?:color|background)\s*:", e.attrs.get("style", ""), re.I) for e in nodes):
            report.fault("withheld colour", tr.text(), "no colour", row)
        if "*" in text or any(e.tag == "sup" or "data-star" in e.attrs or "data-mark" in e.attrs for e in nodes):
            report.fault("withheld mark", text, "no star or letter", row)
        if re.search(r"\d", DATE.sub("", text)) or any(
                "data-number" in e.attrs or e.has("v") or e.has("n") for e in nodes):
            report.fault("withheld number", text, "no number", row)
        printed_days = days(text)
        if printed_days and printed_days != [date]:
            report.fault("withheld day", printed_days, date, row)
        else:
            report.wording("withheld sentence", text, self.words["withheld"].format(day=date), row)
        report.places += 1
        if report.count == before:
            report.asked["withheld"].add((self.v, row["id"]))

    def new_releases(self, doc, expected):
        if not self.view.get("new_releases") and not doc.origins["data-new-release"]:
            return
        lines = collections.defaultdict(list)
        for p in doc.origins["data-new-release"]:
            lines[p.attrs["data-new-release"]].append(p)
        locations = {}
        for table in doc.origins["data-part"]:
            anchor = table.parent if table.parent.has("scroll") else table
            siblings = anchor.parent.elements()
            for item in siblings[siblings.index(anchor)+1:]:
                if not {"data-note", "data-said", "data-new-release"}.intersection(item.attrs):
                    break
                locations[item] = table.attrs["data-part"]
        for i, entry in enumerate(self.view.get("new_releases", ())):
            at = [entry.get(k) for k in ("machine", "processor", "runtime", "program")]
            name = " ".join(at[:2])
            hit, total, names = self.cat.release_counts[self.v, i]
            found = lines.pop(str(i), [])
            needed = int(name in expected and hit > 0)
            if len(found) != needed:
                got, want = len(found), needed
            elif not needed:
                continue
            elif found[0].tag != "p" or found[0] in doc.hidden or locations.get(found[0]) != name:
                got, want = found[0].text(), "a visible paragraph below " + name
            else:
                got = found[0].text()
                want = release_text(entry, self.labels, self.made, hit, total, names, self.words)
                if got == clean(want):
                    continue
            self.report.fault(f"new_releases[{i}]", got, want, release_at=at)
        for i in lines:
            self.report.fault("data-new-release", i, "an entry in the list", release_at=[None]*4)

    def check(self, doc):
        report = self.report
        self.references = collections.defaultdict(list)
        ids = {e.attrs["id"]: e for e in doc.origins["id"]}
        for attr in ("aria-describedby", "aria-labelledby", "aria-details"):
            for e in doc.origins[attr]:
                cell = e if e.tag == "td" else e.ancestor("td")
                if cell and "data-row" in cell.attrs:
                    targets = [ids.get(name) for name in e.attrs[attr].split()]
                    self.references[cell].append((e, attr, targets))
                elif attr == "aria-labelledby" and not self.cat.orders:
                    report.fault("accessible label", e.attrs, "visible caption")
        for e in doc.hidden:
            if "data-new-release" not in e.attrs:
                report.fault("hidden " + e.tag, (e.attrs, e.text()), "visible in draw")
        for style in doc.tags["style"]:
            report.fault("unexpected style in draw", style.text(), "stylesheet in index.html")
        for table in doc.tags["table"]:
            report.same("text outside table rows", table.text(skip=("tr",)), "")
            outer = table.ancestor("tr")
            if not ("data-part" in table.attrs or "data-compared" in table.attrs or
                    outer and "data-details" in outer.attrs):
                report.fault("unexpected table", table.text(), "results table")
        for tr in doc.tags["tr"]:
            report.same("text outside cells", tr.text(skip=("td", "th")), "")
            if not tr.ancestor("table"):
                report.fault("unexpected row", tr.text(), "row inside table")
        for summary in doc.tags["summary"]:
            if not summary.ancestor("table"):
                continue
            caption = summary.text()
            parent = summary.parent
            if parent.tag != "details" or next(parent.inside("summary")) is not summary:
                report.fault("unexpected summary", caption, "first summary of a disclosure")
            elif caption.endswith("…"):
                full = "".join(parent.strings(skip=("summary",)))
                report.same("folded preview", caption, clean(full[:80] + "…"), None)
            elif caption != self.words.get("path", "Path") and not re.fullmatch(r"\d+ fields?", caption):
                report.fault("unexpected summary", caption, "preview, field count or path")
        tables = doc.origins["data-part"]
        before = adjacent(tables[0], True) if tables else doc.root.text()
        after = adjacent(tables[-1], False) if tables else before
        for field, target in (("title", self.view.get("title") or self.words.get("title")),
                              ("made", self.view["made"]["source"]), ("made day", self.made_day)):
            if target and not contains(before, target):
                report.fault(field, before, target)
        differences = differs(report, doc, self.cat)
        head_links(report, doc, self.view)
        change_text = changes(report, doc, after, self.cat, self.words, self.pair)
        footer(report, doc, after, self.view, self.words, self.found, self.pair)
        expected, apart = {}, {}
        for axes, rows in (() if self.whole else self.cat.parts):
            if not matches(axes, self.s):
                continue
            if self.withheld:
                rows = [self.withheld.get(r["id"], r) for r in rows]
            eligible = [r for r in rows if self.eligible(r)]
            matched = [r for r in eligible if r["model"] in self.found]
            name = axes["machine"] + " " + axes["processor"]
            if not matched:
                continue
            hidden, _ = self.visibility(eligible)
            for r in matched:
                if r["id"] in self.withheld:
                    self.withheld_here[r["id"]] = r
            if self.pair and not self.s["others"] and all(r["id"] in hidden and r["id"] not in self.opened for r in matched):
                apart[name] = matched
            else:
                expected[name] = rows, eligible
        self.new_releases(doc, expected)
        self.check_withheld(doc)
        expected = self.machine_folds(doc, expected)
        if not self.whole:
            self.prepare_notices(expected)
        actual = [(e.tag, clean(e.attrs["data-part"])) for e in tables]
        report.same("data-part tables", actual, [("table", p) for p in expected])
        folded = 0
        for e, (_, name) in zip(tables, actual):
            if name in expected:
                buttons = [x for x in e.inside(skip=("table",)) if "data-folded" in x.attrs]
                tasks = [x for x in e.inside(skip=("table",)) if "data-task" in x.attrs]
                folded += len(buttons)
                self.table(e, *expected[name], buttons, tasks)
        if not self.cat.orders:
            plain_attributes(report, doc, self.words)
            for e in doc.best:
                if e not in self.green_boxes:
                    report.fault("unexpected green", e.text(), "only eligible Decode numbers", element=e)
            report.same("distance column", len(doc.origins["data-gap"]), 0)
        want = self.sort_available.intersection({(self.s["sort"], self.s["by"])})
        report.same("active sort", self.sort_marks, want)
        for attr in ("data-line", "data-details", "data-alone", "data-row", "data-gap",
                     "data-history", "data-about", "data-more-of"):
            for e in doc.origins[attr]:
                table = e.ancestor("table")
                if attr == "data-more-of":
                    table = table.ancestor("table") if table else None
                if not table or "data-part" not in table.attrs:
                    report.fault(attr + " outside table", e.attrs[attr], "inside data-part")
                elif attr in ("data-line", "data-details", "data-alone", "data-more-of"):
                    report.same(attr + " element", e.tag, "tr")
                else:
                    line = e.ancestor("tr")
                    target = "data-line" if attr in ("data-row", "data-gap") else "data-details"
                    if not line or target not in line.attrs:
                        report.fault(attr + " placement", e.attrs[attr], target)
        report.same("folded button placement", folded + bool(apart),
                    len(doc.origins["data-folded"]))
        named = self.named(doc.origins["data-apart"], apart)
        extra = self.check_notices(doc, None, self.notices[None])
        search = "" if self.whole else self.search(doc, expected, apart)
        for attr in ("data-way", "data-yet", "data-not-yet", "data-note", "data-said",
                     "data-mark", "data-stars", "data-star", "data-common", "data-less", "data-width"):
            report.same(attr + " count", len(doc.origins[attr]), self.mark_counts[attr])
        self.page_text(doc, differences, change_text, " ".join([named or search, *extra]))

    def machine_folds(self, doc, expected):
        behind = self.cat.behind if self.s["machine"] == "*" else {}
        parts = collections.defaultdict(list)
        for name, (rows, _) in expected.items():
            parts[rows[0]["machine"]].append(name)
        # Keep a replacement's slot even when none of its tables survive.
        order = []
        for machine in self.labels["machine"]:
            if machine not in behind:
                order.append(machine)
                order.extend(k for k, newer in behind.items() if newer == machine)
        earlier = [k for k in order if k in behind and parts[k]]
        folds = doc.origins["data-behind"]
        report = self.report
        report.same("machine folds", [(e.tag, e.attrs["data-behind"]) for e in folds],
                    [("details", k) for k in earlier])
        self.summaries = {}
        for machine in earlier:
            names = parts[machine]
            noun = self.words["table" if len(names) == 1 else "tables"]
            self.summaries[names[0]] = f'{self.labels["machine"][machine]}: {len(names):,} {noun}'
        for box, machine in zip(folds, earlier):
            names = parts[machine]
            report.same("machine fold summary", [(e.tag, e.text()) for e in box.elements()[:1]],
                        [("summary", self.summaries[names[0]])])
            report.same("machine fold tables", [t.attrs["data-part"] for t in box.inside()
                                                if "data-part" in t.attrs], names)
            opened = any(row["id"] in self.opened and row["model"] in self.found
                         for name in names for row in expected[name][1])
            report.same("machine fold open", "open" in box.attrs, opened or not parts[behind[machine]])
            report.same("nested machine fold", box.ancestor("details") is not None, False)
            report.asked["folds"].add(("machine", machine, self.s["task"]))
        ordered = {name: expected[name] for k in order for name in parts[k]}
        self.first_table = next((name for k in order if k not in behind for name in parts[k]),
                                next(iter(ordered), None))
        for table in doc.origins["data-part"]:
            name = clean(table.attrs["data-part"])
            if name in expected:
                machine = expected[name][0][0]["machine"]
                outer = table.ancestor("details")
                actual = outer.attrs.get("data-behind", "") if outer else None
                report.same("table machine fold", actual, machine if machine in behind else None, expected[name][0][0])
        return ordered

    def below(self, table, blocks, first, differences):
        report = self.report
        row, said, notes, less = self.tails[table]

        def block(node, name):
            blocks[node] = name
            for img in node.inside("img"):
                report.same("image alt", clean(img.attrs.get("alt", "")), "", row)

        anchor = table.parent if table.parent.has("scroll") else table
        siblings = anchor.parent.elements()
        following = [e for e in siblings[siblings.index(anchor)+1:] if "data-new-release" not in e.attrs]
        if said:
            box = following.pop(0) if following else None
            if not box or box.tag != "div" or "data-said" not in box.attrs:
                report.fault("words below table", box.tag if box else "", "div data-said", row)
            else:
                block(box, "[said]")
                lines = box.elements()
                report.same("said paragraphs", len(lines), len(said), row)
                report.same("extra said text", box.text(skip=("p",)), "", row)
                # Common paragraphs follow stars. Within that group no
                # order is prescribed, but duplicates still count.
                common = [clean(text) for attr, _, text, _ in said if attr == "data-common"]
                actual = [e.text() for e in lines if "data-common" in e.attrs]
                report.same("data-common text", sorted(actual), sorted(common), row)
                for e, (attr, code, caption, title) in zip(lines, said):
                    before = report.count
                    report.same("said paragraph", (e.tag, e.attrs.get(attr)),
                                ("p", code if attr == "data-mark" else ""), row)
                    report.same("said superscript", [x.text() for x in e.inside("sup")], [code] if code else [], row)
                    if attr != "data-common":
                        report.wording((attr + " text " + code).rstrip(), e.text(), code + " " + caption, row)
                    if title is not None:
                        report.wording("letter title " + code, e.attrs.get("title", ""), title, row)
                    elif "title" in e.attrs:
                        report.fault("extra word title", e.attrs["title"], "none", row)
                    if attr == "data-less" and report.count == before:
                        report.asked["less green"].update(less)
        actual = []
        while following and "data-note" in following[0].attrs:
            e = following.pop(0)
            block(e, "[note]")
            actual.append((e.tag, e.attrs["data-note"], e.text()))
        report.same("table notes", actual, [("p", i, text) for i, text in notes], row)
        if first:
            for tag, name, present in (("p", "about", self.legend), ("details", "differs", differences)):
                if present:
                    e = following.pop(0) if following else None
                    if not e or e.tag != tag or not e.has(name):
                        report.fault(name + " position", e.tag if e else "", "after first table and notes", row)
        return ["[table]"] + (["[said]"] if said else []) + ["[note]"] * len(notes)

    def page_text(self, doc, differences, change_text, missing):
        blocks = {t: "[table]" for t in doc.origins["data-part"]}
        blocks.update(dict.fromkeys(doc.origins["data-new-release"], ""))
        wanted = [self.view.get("title") or self.words["title"],
                  MEANING["updated"], self.made_day, "·", self.view["made"]["source"],
                  *(x["label"] for x in self.view.get("links", [])),
                  self.words.get("dark", "Dark")]
        for theme in doc.origins["data-theme-button"]:
            self.report.same("page head", adjacent(theme, True), clean(" ".join(wanted[:-1])))
        for count in doc.origins["data-differs-count"]:
            self.report.same("data-differs-count position", adjacent(count, True), clean(" ".join(wanted)))
        wanted.append(differences)
        self.report.same("page title line", [h.text() for h in doc.tags["h1"]], [clean(wanted[0])])
        self.report.same("theme button", [b.text() for b in doc.origins["data-theme-button"]],
                         [self.words.get("dark", "Dark")])
        choices = collections.defaultdict(list)
        for e in doc.origins["data-set"]:
            choices[e.attrs["data-set"].partition(":")[0]].append(e.text())
        for k in CHOICES:
            if choices[k] or k != "compare":
                label = "runtimeChoice" if k == "compare" and not self.cat.orders else k
                wanted.extend([self.words.get(label, label.title()), *choices[k]])
        wanted.append(self.words.get("find", "Find model"))
        if not self.cat.orders and DECODE in self.mids:
            wanted.append(self.words["noColour" if self.colour else "colour"])
            if self.colour:
                wanted.append(self.words["aboutColour"])
        wanted.append(self.left_out(doc))
        self.legend = "" if self.whole else " · ".join(filter(None, (self.mode.get("about"), self.view.get("legend"))))
        about = [e for e in doc.tags["p"] if e.has("about")]
        self.report.same("legend count", len(about), int(bool(self.legend)))
        for e in about:
            self.report.wording("legend sentence", e.text(), self.legend)
            for field, text in (("legend", self.view.get("legend")), ("view about", self.mode.get("about"))):
                if text and not contains(e.text(), text):
                    self.report.fault(field, e.text(), text)
        legend = [self.legend, differences, *(e.text() for e in doc.origins["data-differ"])]
        for table in self.tails:
            name = clean(table.attrs["data-part"])
            if name in self.summaries:
                wanted.append(self.summaries[name])
            wanted.extend(self.below(table, blocks, name == self.first_table, differences))
            if name == self.first_table:
                wanted.extend(legend)
        wanted.append(missing)
        if not self.tails and not self.whole:
            wanted.extend(legend)
        self.compared(doc, blocks, wanted)
        self.report.same("data-unsettled count", len(doc.origins["data-unsettled"]), self.mark_counts["data-unsettled"])
        feet = doc.tags["footer"]
        self.report.same("page foot", len(feet), 1)
        for foot in feet:
            if foot.parent.elements()[-1] is not foot:
                self.report.fault("foot position", foot.parent.elements()[-1].tag, "footer last")
            paragraphs = collections.Counter(p.text() for p in foot.inside("p"))
            for note in self.view.get("notes", []):
                if "table" not in note:
                    paragraphs[clean(note["text"])] -= 1
            for note in self.view.get("notes", []):
                if "table" in note and paragraphs[clean(note["text"])] > 0:
                    self.report.fault("table note at foot", note["text"], "only below matching table")
        section, footnote = change_text
        wanted.extend(section)
        for note in self.view.get("notes", []):
            if "table" not in note:
                wanted.extend([note.get("title", ""), note["text"]])
        wanted.append(footnote)
        wanted.extend(choices["left"])
        for fold in doc.tags["details"]:
            if "data-why" in fold.attrs:
                wanted.extend(e.text() for e in fold.elements() if e.tag == "summary")
                wanted.extend(e.text() for e in fold.inside("li"))
        actual = clean(" ".join(outline(doc.root, blocks)))
        for name in {e.text() for e in doc.origins["data-place"]}:
            actual = actual.replace(name + " , and ", name + " and ").replace(name + " ,", name + ",")
        self.report.wording("page text", actual, " ".join(wanted))

    def compared(self, doc, blocks, wanted):
        report = self.report
        entries = [e for t in self.labels["runtime"] for e in self.view.get("compared", []) if e["runtime"] == t]
        by_machine = bool(entries and "machines" in entries[0])
        machine = self.s["machine"]
        single = by_machine and machine != "*"
        # Names and measure columns are shared across both release tables,
        # even when the selection hides some of the rows.
        names = {}
        programs = collections.defaultdict(set)
        for e in entries:
            k = e["runtime"], e["release"], e.get("program")
            labels = self.cat.releases.get(k, set())
            if "counted_apart" not in self.cat.items["runtime"][k[0]]:
                labels = self.cat.releases.get((k[0], k[1], None), set())
            names[k] = next(iter(labels)) if len(labels) == 1 else None
            programs[k[0], names[k] or e["release"]].add(e.get("program"))
        main, more, seen = [], [], set()
        for e in entries:
            if single and machine not in e["machines"]:
                continue
            group = e["runtime"], e.get("program")
            if by_machine and group in seen:
                more.append(e)
            else:
                main.append(e)
            seen.add(group)
        tables = doc.origins["data-compared"]
        folds = doc.origins["data-compared-more"]
        groups = [part for part in (main, more) if part]
        report.same("compared tables", [t.tag for t in tables], ["table"] * len(groups))
        report.same("compared folds", [f.tag for f in folds], ["details"] if more else [])
        report.same("data-on count", len(doc.origins["data-on"]), len(main) + len(more) if by_machine else 0)
        dated = sum((e["runtime"], e["release"], e.get("program")) in self.cat.since for e in main + more)
        report.same("data-since count", len(doc.origins["data-since"]), dated)
        heading = self.words.get("newReleases", "New releases against older ones")
        report.same("compared heading", sum(e.text() == heading for e in doc.tags["h2"]), int(bool(main)))
        if not main:
            report.same("extra compared section", sum(e.has("compared") for e in doc.tags["section"]), 0)
            return
        about = self.words["newReleasesHere" if single else "newReleasesAbout"]
        wanted.extend([heading, about, "[compared]"])
        if more:
            summary = f'{len(more):,} {self.words["moreReleases"]}'
            wanted.extend([summary, "[compared]"])
            for box in folds:
                report.same("compared fold open", "open" in box.attrs, False)
                report.same("compared fold summary", [(e.tag, e.text()) for e in box.elements()[:1]],
                            [("summary", summary)])
                report.same("compared fold contents", list(box.inside("table")), tables[1:])
                if tables:
                    siblings = tables[0].parent.elements()
                    pos = siblings.index(tables[0]) + 1
                    report.same("compared fold position", siblings[pos:pos+1], [box])
                report.asked["folds"].add(("releases",))
        mids = [m for m in self.cat.measures if any(m in e["measures"] for e in entries)]
        for i, (table, group) in enumerate(zip(tables, groups)):
            blocks[table] = "[compared]"
            report.same("compared table fold", table.ancestor("details"), folds[0] if i and folds else None)
            self.compared_table(table, group, mids, names, programs)

    def compared_table(self, table, entries, mids, names, programs):
        report = self.report
        lines = list(table.inside("tr", skip=("table",)))
        report.same("compared rows", len(lines), len(entries) + 1)
        report.same("compared row groups", [x.parent.tag for x in lines], ["thead"] + ["tbody"] * len(entries))
        heads = columns(lines[0]) if lines else []
        measures = self.cat.clock_measures(self.view["rows"])
        report.same("compared headings", [(h.tag, h.text()) for h in heads],
                    [("th", self.words["newestRelease"])] + [("th", measures[m]["label"]) for m in mids])
        self.spans(heads, [1] * (1 + len(mids)), None)
        for line, entry in zip(lines[1:], entries):
            t, release = entry["runtime"], entry["release"]
            key = t, release, entry.get("program")
            release = names[key] or release
            if "program" in entry and (not names[key] or len(programs[t, release]) > 1):
                release += " (" + entry["program"] + ")"
            cells = columns(line)
            self.spans(cells, [1] * (1 + len(mids)), None)
            if not cells:
                continue
            self.runtime_tag(cells[0], t)
            date = self.cat.since.get(key)
            since = [e for e in cells[0].elements() if "data-since" in e.attrs]
            expected = []
            if date:
                first = self.words["firstMeasured"] + " " + day(date, self.made)
                expected.append(("small", first))
                release += " " + first
            report.same("compared since", [(e.tag, e.text()) for e in since], expected, None, t)
            if "machines" in entry:
                machines = ", ".join(self.labels["machine"][k] for k in entry["machines"])
                on = [e for e in cells[0].elements() if "data-on" in e.attrs]
                report.same("compared machines", [(e.tag, e.text()) for e in on], [("small", clean(machines))], None, t)
                release += " " + machines
                if on:
                    report.asked["release lines"].add((t, entry.get("program", ""), entry["release"]))
            report.same("compared release", (cells[0].tag, cells[0].text()),
                        ("th", clean(self.labels["runtime"][t] + " " + release)), None, t)
            for cell, m in zip(cells[1:], mids):
                report.measure = m
                tally = entry["measures"].get(m)
                self.compared_cell(cell, t, m, tally)
            report.measure = None

    def compared_cell(self, cell, t, m, counts):
        measure, words = self.cat.measures[m], self.words
        sentences, text = [], words["dash"]
        link = ""
        if counts:
            n = sum(counts[k] for k in ("worse", "better", "little", "open"))
            total = n + counts["apart"] + counts["alone"]
            self.report.same("compared total", counts["of"], total, None, t)
            text = f'{n:,} {words.get("of", "of")} {total:,} {words["compared"]}'
            worse = measure.get("worse", words["slower"])
            if n:
                phrases = [("worse", worse), ("better", measure.get("improved", words["faster"])),
                           ("little", words["alike"]), ("open", words["notCertain"])]
                text += ": " + ", ".join(f"{counts[k]:,} {label}" for k, label in phrases
                                        if counts[k] or k in ("worse", "better"))
                if counts.get("open_worse"):
                    text += f' ({counts["open_worse"]:,} {words["ofThem"]} {worse})'
            parts = []
            if counts["apart"]:
                apart = f'{counts["apart"]:,} {words["otherWay"]}'
                if counts.get("again"):
                    link = f'{counts["again"]:,} {words["ofThem"]} {worse}, {words["notSettled"]}'
                    apart += f' ({link})'
                    if not self.cat.view.get("unsettled"):          # nowhere to lead to: the same words without a link
                        link = ""
                parts.append(apart)
            if counts["alone"]:
                parts.append(f'{counts["alone"]:,} {words["noOlder"]}')
            if parts:
                sentences.append(f'{words["unresolved"]}: {", ".join(parts)}.')
            if counts.get("older"):
                sentences.append(f'{counts["older"]:,} {words["stillOlder"]}.')
        small = [" ".join(sentences)] if sentences else []
        self.unsettled_link(cell, t, link)
        # Element.text inserts spaces at the edges of an inline link.
        def wording(node):
            return node.text().replace(f"( {link} )", f"({link})") if link else node.text()
        self.report.same("compared cell", (cell.tag, wording(cell)), ("td", clean(" ".join([text, *small]))), None, t)
        self.report.same("compared count", [wording(x) for x in cell.inside("small")], small, None, t)
        titles = [e.attrs["title"] for e in [cell, *cell.inside()] if "title" in e.attrs]
        self.report.same("compared title", titles, [], None, t)

    def unsettled_link(self, cell, t, link):
        anchors = [e for e in cell.inside() if e.tag == "a" or "data-unsettled" in e.attrs]
        self.mark_counts["data-unsettled"] += bool(link)
        actual = [(a.tag, "data-unsettled" in a.attrs, a.ancestor("small") is not None, a.text())
                  for a in anchors]
        self.report.same("unsettled link", actual, [("a", True, True, link)] if link else [], None, t)
        for a in anchors:
            target = dict(self.s, changes="all")
            href = a.attrs.get("href", "")
            if not same_address(href, target, self.cat):
                self.report.fault("unsettled address", href, fragment(target, self.cat), None, t)

    def ways(self, root, at, sentence, row=None):
        expected = [("a", str(i), link["link"], clean(link["label"]))
                    for i, link in enumerate(self.view.get("links", [])) if at in link.get("at", [])]
        self.mark_counts["data-way"] += len(expected)
        if not expected:
            return sentence
        links = [a for a in root.inside(skip=("table",)) if "data-way" in a.attrs]
        self.report.same(at + " ways", [(a.tag, a.attrs["data-way"], a.attrs.get("href"), a.text())
                                      for a in links], expected, row)
        whole = sentence + " " + " · ".join(item[-1] for item in expected)
        if links:
            parent = links[0].parent
            self.report.same(at + " way placement", list(parent.inside("a")), links, row)
            self.report.wording(at + " way text", parent.text(), whole, row)
        return whole

    def search(self, doc, expected, apart):
        links = [a for a in doc.origins["data-place"] if a not in self.notice_links]
        if expected or apart or not fold(self.s["find"]):
            self.report.same("search links", len(links), 0)
            return "" if expected or apart else self.words.get("empty", "No rows match these choices.")
        places = []
        for axes, rows in self.cat.parts:
            found = [r for r in rows if r["model"] in self.found]
            left = [r for r in found if r["id"] in self.withheld]
            numbers = [(r, m) for r in found if r["id"] not in self.withheld for m in self.mids
                       if any(shown(r, t, self.v, m) is not None for t in r["cells"])]
            if not numbers and not left:
                continue
            # The same numbered line and measure must supply both sides.
            if numbers:
                fits = any(all(shown(r, t, self.v, m) is not None for t in self.pair) for r, m in numbers)
            else:
                fits = any(self.eligible(r) for r in left)
            stays = not self.pair or (fits and self.s["compare"] in
                                      self.cat.options(key(axes), self.v)[0]["compare"])
            places.append((axes, stays, numbers, left))
        everybody = next((c for c in self.view.get("compares", []) if not c.get("runtimes")), {})
        names = [" · ".join(self.labels[k][a[k]] for k in AXES) + ("" if stays else f" ({everybody['label']})")
                 for a, stays, _, _ in places[:6]]
        known = any(r["model"] in self.found for r in self.view["rows"])
        self.report.same("search places", [(a.tag, a.text()) for a in links], [("a", clean(n)) for n in names])
        sentence = ("Not in this table. See " + ", ".join(names) if names else
                    self.words.get("unused", "This model has no number for this view and measure.") if known else
                    "No table has a model of this name.")
        if not known:
            sentence = self.ways(doc.root, "model", sentence)
        if len(places) > 6:
            sentence += f" and {len(places)-6} more"
        text = doc.root.text()
        if clean(sentence) not in text.replace(" ,", ",").replace(", and ", " and "):
            self.report.fault("search sentence", text[-250:], sentence)
        for link, (axes, stays, numbers, left) in zip(links, places):
            href = link.attrs.get("href", "")
            params = dict(reversed(parse_qsl(href[1:], keep_blank_values=True)))
            target = ()
            if "compare" in params and params["compare"] not in self.cat.pairs:
                params["compare"] = params["compare"].replace(",", "~")
            for k in AXES:
                options = self.cat.choices[target]
                target += (params[k] if params.get(k) in options else options[0],)
            offered, groups = self.cat.options(target, self.v)
            chosen = {k: params[k] if params.get(k) in offered[k] else (offered[k] or [""])[0]
                      for k in ("view", "measure", "compare")}
            self.report.same("search comparison", chosen["compare"], self.s["compare"] if stays else everybody["id"])
            destination = Report()
            destination.state = dict(self.cat.base(target), **chosen, find=params.get("find", ""),
                                     others=params.get("others") == "1", open=params.get("open", "").split(","))
            grid = Grid(destination, self.cat, self.words)
            rows = [r for r in self.cat.pools[target] if grid.eligible(r)]
            hidden, _ = grid.visibility(rows)
            if numbers:
                hits = [r["id"] for r, m in numbers if r["model"] in grid.found and m in grid.mids
                        and any(shown(r, t, grid.v, m) is not None for t in grid.runtimes)]
            else:
                hits = [r["id"] for r in left if r["model"] in grid.found and grid.eligible(r)]
            if not href.startswith("#") or target != key(axes) or grid.v != self.v or not hits:
                self.report.fault("search address", href, axes)
                continue
            folded = all(i in hidden for i in hits)
            if folded and not grid.s["others"]:
                self.report.fault("search address folded", href, "others=1")
            elif left and not folded and grid.s["others"] and not self.s["others"]:
                self.report.fault("search address folded", href, "visible without others=1")
        return sentence

    def named(self, marks, apart):
        expected = [(name, clean(" · ".join(self.labels[k][rows[0][k]] for k in AXES[:2])))
                    for name, rows in apart.items()]
        self.report.same("tables only named", [(e.attrs["data-apart"], e.text()) for e in marks], expected)
        if not marks:
            return ""
        button = marks[0].ancestor("button")
        if not button or any(e.tag != "span" or e.ancestor("button") != button for e in marks):
            self.report.fault("tables only named", "misplaced", "spans in one button")
            return ""
        count = sum(map(len, apart.values()))
        self.report.same("lines without both", button.attrs.get("data-folded"), str(count))
        self.report.same("lines without both pressed", button.attrs.get("aria-pressed"), "false")
        names = ", ".join(text for _, text in expected)
        caption = self.words.get("noBoth", "Nothing to compare") if self.cat.orders else self.words["noLine"]
        want = caption + f": {names} ({count} line"
        text = button.text().replace(" ,", ",")
        self.report.same("lines without both caption", text, want + (")" if count == 1 else "s)"))
        return button.text()

    def no_numbers(self, table, empty, rows, visible, buttons):
        first = rows[0]
        feet = [e for e in table.inside("tfoot", skip=("table",))]
        text = clean(" ".join(e.text() for e in feet))
        names, ways = [], set()
        if not visible and "No numbers here" not in text:
            empty = []
        for t in empty:
            name = self.labels["runtime"][t]
            if not contains(text, name):
                self.report.fault("no numbers runtimes", text, name, first, t)
            cells = [r["cells"][t] for r in rows if t in r["cells"]]
            populated = [c for c in cells if c.get("all")]
            reasons = {explanation(c, self.v, m, self.words) for c in populated or cells for m in self.mids}
            if len(reasons) == 1 and "" not in reasons:
                reason = reasons.pop()
                if len(reason) > 60:
                    if not any(reason in x.attrs.get("title", "") for e in feet for x in e.inside()):
                        self.report.fault("no numbers reason whole in a title", text, reason, first, t)
                    reason = reason[:59] + "…"
                name += f" ({reason})"
            names.append(name)
            for task in self.labels["task"]:
                other = self.cat.pools[first["machine"], first["processor"], task]
                if any(shown(r, t, self.v, m) is not None for r in other for m in self.mids):
                    ways.add(task)
                    break
        tasks = [(k, v) for k, v in self.labels["task"].items() if k in ways]
        self.report.same("no numbers task buttons", [(b.tag, b.attrs["data-task"], b.text()) for b in buttons],
                         [("button", k, clean(v)) for k, v in tasks], first)
        want = "No numbers here: " + ", ".join(names) if names else ""
        if tasks:
            want += ". See " + " · ".join(v for _, v in tasks)
        return want

    def gap(self, row, mid):
        return row.get("gap", {}).get(self.s["compare"], {}).get(self.v, {}).get(mid)

    def percent(self, row, mid):
        own = shown(row, self.first, self.v, mid)
        other = self.gap(row, mid)["to"]
        def value(ref):
            return Decimal(str(self.view["numbers"][str(ref)]["values"][mid]["v"]))
        with localcontext() as ctx:
            ctx.prec = 450
            a, b = value(own), value(other)
            if self.cat.measures[mid]["better"] == "low":
                a, b = b, a
            written = Decimal(str(self.gap(row, mid)["pct"]))
            if not b:
                self.report.fault("gap percentage", written, "nonzero denominator", row, self.first)
                return written
            expected = (a - b) * 100 / b
            if abs(written - expected) > Decimal(".001") + abs(expected) * Decimal("1e-6"):
                self.report.fault("gap percentage", written, expected, row, self.first)
            return written

    def gap_heading(self, th, button, row, mid):
        labels = self.labels["runtime"]
        name = labels[self.first]
        caption = name + " vs " + (labels[self.pair[1]] if self.pair else "best other")
        self.report.same("gap heading", th.text().strip(" ↑↓▲▼↕"), clean(caption), row)
        title = button.attrs.get("title") or th.attrs.get("title", "")
        prefix = name + " ahead (+) or behind (−) · "
        options = [prefix + "Sort furthest behind first"]
        if self.s["sort"] == "*" and mid == self.s["by"]:
            options.append(prefix + self.words.get("reset", "Restore list order"))
        if clean(title) not in options:
            self.report.fault("gap heading title", title, options, row)

    def check_gap(self, td, row, mid):
        def same(field, got, want):
            self.report.same("gap " + field, got, want, row, self.first)
        self.report.line = False
        same("row", td.attrs.get("data-gap"), row["id"])
        same("measure", td.attrs.get("data-by"), mid)
        self.report.line = row["id"]
        same("green", any(x.has("best") for x in [td, *td.inside()]), False)
        g = self.gap(row, mid)
        same("rival", td.attrs.get("data-to"), str(g["to"]) if g else None)
        title = clean(td.attrs.get("title", ""))
        if not g:
            refused = row.get("refused", {}).get(self.s["compare"], {}).get(self.v, {}).get(mid)
            same("empty", td.text(), self.words.get("unlisted", "not compared") if refused else self.words.get("dash", "—"))
            same("reasons", title, clean(" · ".join(refused or [])))
            return
        pct = self.percent(row, mid)
        size = distance_size(abs(Fraction(pct)))
        percent = size if size == "0%" else ("+" if pct > 0 else "−") + size
        same("percentage", [b.text() for b in td.inside("b")], [percent])
        self.report.asked["distances"].add((row["id"], self.first, self.v, mid, self.s["compare"]))
        text = self.gap_text(row, mid, g["to"], pct)
        if text:
            caption, want = text
            same("caption", [x.text() for x in td.inside("small")], [clean(caption)])
            same("text", td.text(), clean(percent + " " + caption))
            same("title", title, clean(want))

    def gap_text(self, row, mid, ref, pct):
        nums = self.view["numbers"]
        other = nums[str(ref)]
        t = other["runtime"]
        label = self.labels["runtime"][t]
        def value(n):
            return printed(n["values"][mid]["v"], self.cat.measures[mid])[0]
        date = day(printed_date(other), self.made)
        amount = value(other)
        line = ""
        caption = f"{label} {amount}"
        displayed = shown(row, t, self.v, mid)
        if ref not in (row["cells"].get(t, {}).get("all") or ()):
            siblings = self.cat.pools[key(row)]
            source = next((r for r in siblings if r["model"] == row["model"] and
                           ref in (r["cells"].get(t, {}).get("all") or ())), None)
            if not source:
                self.report.fault("gap condition", ref, "number of this model", row, t)
                return
            line = ", " + self.labels["condition"][source["condition"]]
            caption += line
        elif displayed is not None:
            current = nums[str(displayed)]
            if value(current) == amount:
                caption = label
            else:
                same_release = release_name(current) == release_name(other)
                if not same_release:
                    caption = f"{label} {release_name(other)}: {amount}"
                if (current.get("file") or {}).get("name") != (other.get("file") or {}).get("name"):
                    caption += ", other file"
                elif same_release:
                    caption += ", " + date
        tie = " · counted as the same" if pct < 0 and self.winning(row["cells"][self.first], mid) else ""
        return caption, f'{label} {other["release"]} · {date} · {amount}{line}{tie}'

    def eligible(self, row):
        place = self.withheld.get(row["id"])
        if place:
            return not self.pair or any(t in place["runtimes"] for t in self.pair)
        return selected(row, self.pair)

    def visibility(self, rows):
        # Establish ordinary lines before applying under. Opening a line
        # can neither supply a missing measurement nor change its group.
        usual, covered, paired, hidden = set(), set(), set(), set()
        children = []
        for r in rows:
            model, condition = r["model"], r["condition"]
            # A place can put its model first, but takes no part in folding.
            place = self.withheld.get(r["id"])
            if place:
                if len(set(self.runtimes).intersection(place["runtimes"])) >= 2:
                    paired.add(model)
                continue
            present = {(t, m) for m in self.mids for t in self.runtimes if shown(r, t, self.v, m) is not None}
            together = len(present) > len({m for t, m in present})
            if condition in self.cat.unlisted or not present or self.pair and not together:
                hidden.add(r["id"])
                continue
            if together:
                paired.add(model)
            if condition in self.cat.under:
                children.append((r, present))
            else:
                usual.add((model, condition))
                covered.update((model, t, m) for t, m in present)
        for r, present in children:
            model = r["model"]
            parent = self.cat.under[r["condition"]]
            if ((model, parent) in usual or len({t for t, m in present}) == 1) and all(
                    (model, t, m) in covered for t, m in present):
                hidden.add(r["id"])
        return hidden, paired

    def note_matches(self, table, machine):
        return (("machine" not in table or machine in table["machine"])
                and ("kind" not in table or self.cat.kinds[machine] in table["kind"])
                and ("one_day" not in table or self.one_day == table["one_day"]))

    def table(self, table, rows, eligible, buttons, tasks):
        report, s = self.report, self.s
        first = rows[0]
        if self.colour and not self.pair:
            report.asked["colour tables"].add(key(first) + (self.v,))
        matched = [r for r in eligible if r["model"] in self.found]
        hidden, paired = self.visibility(eligible)
        folded_ids = hidden.intersection(r["id"] for r in matched)
        drawn = [r for r in eligible if s["others"] or r["id"] not in hidden or r["id"] in self.opened]
        visible = [r for r in drawn if r["model"] in self.found]
        self.table_measures = self.cat.clock_measures(visible)
        count = len(folded_ids - self.opened)
        report.same("folded buttons", len(buttons), int(bool(count)), first)
        for button in buttons:
            report.same("folded button", button.tag, "button", first)
            report.same("folded count", button.attrs["data-folded"], str(count), first)
            report.same("folded pressed", button.attrs.get("aria-pressed"), str(s["others"]).lower(), first)
            line = "line" if count == 1 else "lines"
            action = f"Hide {count} {line}" if s["others"] else f"{count} more {line}"
            expected = action + " (" + self.words.get("folded", "other conditions, or no number in this view") + ")"
            report.wording("folded text", button.text().replace(",", "", 1) if count >= 1000
                           else button.text(), expected, first)

        # Column choices precede search. Withheld places have empty cells.
        full = [t for t in self.runtimes if any(r["cells"].get(t, {}).get("all") for r in drawn)]
        used = [t for t in full if any(shown(r, t, self.v, m) is not None for r in drawn for m in self.mids)] or full
        if not used and self.withheld:
            # A place can match every pair without owning a single column.
            own = runtimes(self.view, (self.cat.rows[r["id"]] for r in drawn if r["id"] in self.withheld))
            used = [t for t in self.runtimes if t in own]
        # Ignore borrowed headings in the footer only when withheld lines stand alone.
        has_lines = any(r["id"] not in self.withheld for r in visible)
        borrowed = bool(visible) and not has_lines
        empty = [t for t in self.runtimes if (borrowed or t not in used) and any(t in r["cells"] for r in rows)
                 and not any(shown(r, t, self.v, m) is not None for r in rows for m in self.mids)]
        self.gaps = {m for m in self.mids if any(self.gap(r, m) for r in visible)}
        width = 1 + len(self.places(used)) if visible else 1
        if not used and any(r["id"] in self.withheld for r in visible):
            width = 2  # Row heading and the sentence.
        lines = self.headers(table, first, used, visible, width)
        missing = self.no_numbers(table, empty, rows, bool(visible), tasks)
        feet = [tr for tr in table.inside("tr", skip=("table",)) if tr.ancestor("tfoot")]
        notices = self.notices[key(first)]
        report.same("table footer rows", len(feet), int(bool(buttons or missing or notices)), first)
        sentences = self.check_notices(table, first, notices)
        missing = " ".join([missing, *sentences])
        for tr in feet:
            self.spans(columns(tr), [width], first)
            caption = clean(" ".join(outline(tr, dict.fromkeys(buttons, ""))))
            report.wording("table footer text no numbers reason", caption.replace(") ,", "),").replace(") .", ")."), missing, first)
        notes = [(str(i), clean(n["text"])) for i, n in enumerate(self.view.get("notes", []))
                 if has_lines and "table" in n and self.note_matches(n["table"], first["machine"])]
        self.mark_counts["data-note"] += len(notes)
        self.mark_counts["data-said"] += int(bool(self.said))
        for attr, _, _, _ in self.said:
            self.mark_counts[attr] += 1
        self.tails[table] = first, self.said, notes, self.less
        self.body(visible, used, lines, first, paired, full, width)

    def spans(self, cells, widths, row, corner=False):
        for i, (cell, width) in enumerate(zip(cells, widths)):
            for name, size in (("rowspan", 2 if corner and i == 0 else 1), ("colspan", width)):
                self.report.same(name + " at cell " + str(i + 1),
                                 cell.attrs.get(name, "1"), str(size), row)
        if len(cells) != len(widths):
            self.report.fault("grid cells", [c.text() for c in cells], len(widths), row)

    def runtime_tag(self, parent, t, row=None):
        tags = [e for e in parent.inside() if e.has("rt")]
        name = self.labels["runtime"][t]
        home = self.cat.orders and t == next(iter(self.labels["runtime"]))
        actual = [(e.tag, e.parent is parent, e.has("home"), e.text(),
                   [(p.tag, p.text()) for p in e.elements()]) for e in tags]
        self.report.same("runtime tag", actual, [("span", True, home, clean(name),
                         [("span", word) for word in name.split()])], row, t)

    def places(self, order):
        return [(m, t) for m in self.mids for t in (list(order) + (["*"] if m in self.gaps else []))]

    def measure_heading(self, group, row, mid, measure):
        text = measure["label"] + " " + measure.get("unit", "")
        percent = self.cat.widths.get((key(row), mid))
        expected = []
        if self.green and measure.get("between", True) and percent is not None:
            p = Fraction(str(percent))
            threshold = distance_size(100 * p / (100 + p))
            caption = f'{self.words["greenWithin"]} {threshold} {self.words["ofTheBest"]}'
            expected.append(("small", caption))
            text += " " + caption
            self.mark_counts["data-width"] += 1
        widths = [(e.tag, e.text()) for e in group.elements() if "data-width" in e.attrs]
        self.report.same("group width " + mid, widths, expected, row)
        self.report.wording("group text", group.text(), text, row)

    def headers(self, table, row, used, visible, width):
        report = self.report
        headings, lines = [], []
        for tr in table.inside("tr", skip=("table",)):
            if tr.ancestor("thead"):
                headings.append(tr)
            elif tr.ancestor("tfoot"):
                continue
            elif sum(a in tr.attrs for a in ("data-line", "data-alone", "data-details", "data-withheld")) == 1:
                lines.append(tr)
            else:
                report.fault("unexpected body row", tr.text(), "identified line, divider or details", row)
        sorters = [e for e in table.inside(skip=("table",)) if "data-sort" in e.attrs]
        actual = [(e.attrs.get("data-by"), e.attrs["data-sort"]) for e in sorters]
        self.prepare(visible, used)
        names = [self.labels[k][row[k]] for k in AXES[:2]]
        title = clean(" · ".join(names))
        key = self.words.get("green", "best, or too close to call")
        report.same("head rows", len(headings), 2 if visible and used else 1, row)
        upper = columns(headings[0]) if headings else []
        if upper:
            corner = upper[0]
            report.same("corner", corner.tag, "th", row)
            report.wording("data-part label", corner.text(), title + (" " + key if self.green else ""), row)
            keys = [x for x in corner.inside("small") if x.has("key")]
            report.same("green key", [x.text() for x in keys], [key] if self.green else [], row)
            for x in keys:
                report.same("green key markup", [(b.tag, b.has("n"), b.has("best"), b.text())
                                                for b in x.elements()], [("b", True, True, key)], row)
        report.same("head green", [x.text() for head in headings for x in head.inside() if x.has("best")],
                    [key] if self.green else [], row)
        report.same("runtime headings data-by data-sort and gaps", actual, self.places(used) if visible else [], row)
        if not visible or not used:
            report.same("empty table head", [tr.text() for tr in headings], [title], row)
            self.spans(upper, [width], row)
            return lines
        groups = [e for e in table.inside("th", skip=("table",)) if "data-group" in e.attrs]
        report.same("data-group headings", [e.attrs["data-group"] for e in groups], self.mids, row)
        for group, mid in zip(groups, self.mids):
            measure = self.table_measures[mid]
            for field in ("label", "unit"):
                if not contains(group.text(), measure.get(field, "")):
                    report.fault("group " + field, group.text(), measure[field], row)
            if measure.get("about") or not self.cat.orders:
                report.same("group title", group.attrs.get("title"), measure.get("about"), row)
            self.measure_heading(group, row, mid, measure)
        widths = [len(used) + int(mid in self.gaps) for mid in self.mids]
        lower = columns(headings[1]) if len(headings) >= 2 else []
        self.spans(upper, [1, *widths], row, corner=True)
        self.spans(lower, [1] * sum(widths), row)
        if upper[1:] != groups or lower != [b.ancestor("th") for b in sorters]:
            report.fault("grid headings", title, "one heading per group and sort column", row)
        self.sort_available.update((t, m) for m, t in self.places(used))
        for e, (mid, t) in zip(sorters, self.places(used)):
            report.measure = mid
            th = e.ancestor("th")
            name = self.labels["runtime"].get(t, "")
            if not th or e.tag != "button" or not contains(th.text(), name):
                report.fault("runtime headings", e.text(), name, row, t)
            if not th:
                continue
            if t == "*":
                self.gap_heading(th, e, row, mid)
            else:
                self.runtime_tag(e, t, row)
                release = self.releases.get((t, mid), "")
                small = list(th.inside("small"))
                report.same("column release", [x.text() for x in small], [clean(release)], row, t)
                if th.elements() != [e, *small]:
                    report.fault("runtime heading order", [x.tag for x in th.elements()], "button then small", row, t)
                report.wording("runtime heading text", th.text(), name + " " + release, row, t)
                tip = e.attrs.get("title", "").split(" · ")
                labels = (self.words.get("unlisted"), self.words.get("unusual"))
                report.same("unlisted runtime title", [part for part in tip if part in labels],
                            [self.words[self.listing_key]] if t in self.cat.unrated else [], row, t)
                # Older ordered tables without scroll boxes only title unlisted runtimes.
                if not self.cat.orders or table.parent.has("scroll"):
                    action = "sort" if self.cat.orders else "sortHere"
                    pressed = (t, mid) == (self.s["sort"], self.s["by"])
                    parts = [name, self.cat.items["runtime"][t].get("about"),
                             t in self.cat.unrated and self.words[self.listing_key],
                             self.words["reset" if pressed else action]]
                    report.same("sort title", e.attrs.get("title"), " · ".join(filter(None, parts)), row, t)
                    report.same("sort pressed", e.attrs.get("aria-pressed"), str(pressed).lower(), row, t)
            direction = e.attrs.get("aria-sort", th.attrs.get("aria-sort", "none"))
            want = "ascending" if t == "*" or self.cat.measures[mid]["better"] == "low" else "descending"
            if table.parent.has("scroll") and (t, mid) == (self.s["sort"], self.s["by"]):
                report.same("sort cue direction", th.attrs.get("aria-sort"), want, row, t)
            if direction != "none" or e.attrs.get("aria-pressed") == "true":
                self.sort_marks.add((t, mid))
                if direction not in ("none", "other"):
                    report.same("sort direction", direction, want, row, t)
        report.measure = None
        return lines

    def body(self, visible, used, lines, first, paired, full, width):
        report, s = self.report, self.s
        if s["sort"] in used:
            mid = s["by"]

            def order(row):
                ref = shown(row, s["sort"], self.v, mid)
                if ref is None:
                    return math.inf
                value = self.view["numbers"][str(ref)]["values"][mid]["v"]
                return value if self.cat.measures[mid]["better"] == "low" else -value
            visible.sort(key=order)
        elif s["sort"] == "*":
            visible.sort(key=lambda r: self.percent(r, s["by"]) if self.gap(r, s["by"]) else math.inf)
        elif not s["sort"]:
            visible.sort(key=lambda r: r["model"] not in paired)
        expected = {}
        previous = None
        # The divider describes actual comparisons, including opened lines.
        compared = {r["model"] for r in visible
                    if any(sum(shown(r, t, self.v, m) is not None for t in used) > 1 for m in self.mids)}
        has_place = any(r["id"] in self.withheld for r in visible)
        divider = not s["sort"] and compared <= paired and (not has_place or bool(compared))
        for r in visible:
            if r["id"] in self.withheld:
                expected["data-withheld", r["id"]] = r
                continue
            if divider and previous in paired and r["model"] not in paired:
                expected["data-alone", ""] = r
            previous = r["model"]
            expected["data-line", r["id"]] = r
            if r["id"] in self.opened:
                expected["data-details", r["id"]] = r
        actual = [(k, "" if k == "data-alone" else e.attrs[k]) for e in lines
                  for k in ("data-alone", "data-line", "data-details", "data-withheld") if k in e.attrs]
        if collections.Counter(actual) != collections.Counter(expected.keys()):
            report.fault("missing, repeated or unexpected table lines", actual, list(expected), first)
        else:
            report.same("table lines sorted by " + s["by"] if s["sort"] else "table lines",
                        actual, list(expected), first, s["sort"] or None)
        places = self.places(used)
        place = None
        prior = {r["id"]:p["model"] for p,r in zip(visible,visible[1:])}
        for tr, (attr, rid) in zip(lines, actual):
            row = expected.pop((attr, rid), None)
            if not row:
                self.green_boxes.update(tr.inside())  # Already rejected as a structural fault.
                continue
            if attr == "data-withheld":
                place = row
                self.withheld_line(tr, row, width - 1, prior.get(rid))
                continue
            cells = columns(tr)
            if attr != "data-line":
                self.spans(cells, [width], row)
            if attr == "data-details":
                report.line = rid
                self.details(tr, row, full)
                report.line = False
                report.asked['opened lines'].add(row['id'])
                continue
            if attr == "data-alone":
                report.same("data-alone caption", tr.text(), "One runtime per line", row)
                continue
            if place and s["sort"]:
                number = (self.gap(row, s["by"]) if s["sort"] == "*" else
                          shown(row, s["sort"], self.v, s["by"]))
                if number is not None:
                    report.fault("table lines with withheld before number", place["id"], "after " + row["id"], place, s["sort"])
            self.spans(cells, [1] * width, row)
            if not cells or cells[0].tag != "th" or cells[0].attrs.get("scope") != "row":
                report.fault("line head", cells[0].tag if cells else "", "th scope=row", row)
            if cells:
                report.line = rid
                self.head(cells[0], row, prior.get(rid))
                report.line = False
            actual_cells = cells[1:]
            if not places and has_place:
                report.same("empty cell", [(c.tag, c.text(), len(c.elements())) for c in actual_cells],
                            [("td", "", 0)], row)
                continue
            report.same("places in line", len(actual_cells), len(places), row)
            if len(actual_cells) != len(places):
                continue
            green = self.green_by_row.get(rid, ())
            for td, (m, t) in zip(actual_cells, places):
                report.measure = m
                report.same("place", td.tag, "td", row, t)
                if t == "*":
                    self.check_gap(td, row, m)
                else:
                    self.check_cell(td, row, t, m, green)
                report.line = False
                report.measure = None

    def head(self, th, row, last):
        report = self.report
        head = th.text()
        buttons = [(e.attrs.get("data-open"), e.attrs.get("aria-expanded")) for e in th.inside("button")]
        withheld = row["id"] in self.withheld
        report.same("details button", buttons, [] if withheld else [(row["id"], str(row["id"] in self.opened).lower())], row)
        name = self.labels["model"][row["model"]]
        label = self.labels["condition"][row["condition"]]
        if not self.cat.orders:
            expected = []
            for kind in ("model", "condition"):
                item = self.cat.items[kind][row[kind]]
                expected.append(" · ".join(filter(None, (item["label"], item.get("about")))))
            report.same("line titles", [e.attrs["title"] for e in th.inside() if "title" in e.attrs], expected, row)
        for whole in (label, name):
            if len(whole) > 40 and not contains(head, whole) and not any(
                    contains(clean(e.attrs.get("title", "")), whole) for e in th.inside()):
                report.fault("whole name in a title", "", whole, row)
        name = clean(name if len(name) <= 40 else name[:39] + "…")
        url = self.cat.items["model"][row["model"]].get("link") or ""
        report.same("model link", [(a.attrs.get("href"), a.text()) for a in th.inside("a")],
                    [(url, name)] if is_address(url) else [], row)
        cut = label[:39] + "…" if len(label) > 40 else label
        condition = clean(cut)
        models = [e for e in th.inside() if "data-model" in e.attrs]
        style = "span" if last == row["model"] else "strong"
        report.same("model heading", [(e.tag, e.text()) for e in models], [(style, name)], row)
        rest = head.replace(name, "", 1)
        if not contains(rest, condition):
            report.fault("condition heading", rest, cut, row)
        rest = rest.replace(condition, "", 1)
        unlisted = self.words[self.listing_key]
        show_unlisted = row["condition"] in self.cat.unlisted
        report.same("unlisted", contains(rest.lower(), unlisted.lower()), show_unlisted, row)
        date = self.dates[row["id"]]
        dates = date.split("–") if date else []
        report.same("line day", days(rest), dates, row)
        coverage = row.get("coverage", {}).get(self.v) if self.one_day else None
        pairs = [[int(a), int(b)] for a, b in re.findall(r"\b(\d+)\s*(?:out of|of|/)\s*(\d+)\b", rest, re.I)]
        if coverage and self.cat.unrated:
            counted = [c for t, c in row["cells"].items() if t not in self.cat.unrated and c.get("all")]
            coverage = [sum(bool(c.get("show", {}).get(self.v)) for c in counted), len(counted)]
        report.same("coverage", pairs, [coverage] if coverage else [], row)
        extra = [unlisted] if show_unlisted else []
        tally = [f"{coverage[0]} of {coverage[1]} runtimes"] if coverage else []
        stamp = clean(date + (" · " + tally[0] if tally else ""))
        report.same("line small", [e.text() for e in th.inside("small")],
                    extra + ([stamp] if stamp else []), row)
        action = "" if withheld else "Hide" if row["id"] in self.opened else "Details"
        report.same("line action", [e.text() for e in th.inside("button")], [action] if action else [], row)
        report.wording("line heading text", head,
                       " ".join([name, condition, *extra, stamp, action]), row)

    def details(self, tr, row, used):
        report = self.report
        names = [self.labels[k][row[k]] for k in ("model", "condition")]
        report.same("whole names in the details", [e.text() for e in tr.inside() if "data-whole" in e.attrs],
                    [clean(name) for name in names if len(name) > 40], row)
        refs, histories, about = [], {}, {}
        for t in used:
            cell = row["cells"].get(t, {})
            refs.extend((t, str(n)) for n in cell.get("all") or ())
            for m in self.mids:
                history = cell.get("history", [])
                if m in ("memory_mb", "memory_steady_mb"):
                    history = cell.get("memory_history", history)
                points = [str(n) for n in reversed(history)
                          if m in self.view["numbers"][str(n)]["values"]]
                if len(points) > 1:
                    histories[f"{row['id']} {t} {m}"] = t, m, points
            texts = self.about_texts(row, t)
            if texts:
                about[f"{row['id']} {t}"] = t, texts

        lines, pictures, tables, order = [], [], [], []
        for e in tr.inside():
            if "data-about" in e.attrs:
                lines.append(e)
                order.append(1)
            if "data-history" in e.attrs:
                pictures.append(e)
                order.append(2)
            if e.tag == "table":
                tables.append(e)
                order.append(3)
        report.same("detail parts order", order, sorted(order), row)
        report.same("about runtimes", [(e.tag, clean(e.attrs["data-about"])) for e in lines],
                    [("li", k) for k in about], row)
        for e in lines:
            k = clean(e.attrs["data-about"])
            if k in about:
                self.about(e, row, *about[k])
        report.same("data-history pictures", [clean(e.attrs["data-history"]) for e in pictures],
                    list(histories), row)
        for svg in pictures:
            k = clean(svg.attrs["data-history"])
            if k in histories:
                self.history(svg, row, *histories[k])
        report.line = False
        if refs or tables:
            report.same("detail tables", len(tables), 1, row)
        report.line = row["id"]
        # Replace checked blocks by boundaries, retaining every word between
        # them. In particular a paragraph before About is not part of About.
        blocks = dict.fromkeys(lines, "[about]")
        blocks.update(dict.fromkeys(tables, "[numbers]"))
        prefix = [name for name in names if len(name) > 40]
        if about:
            prefix.extend([self.words.get("about", "About the numbers shown"), *(["[about]"] * len(about))])
        for svg in pictures:
            figure = svg.ancestor("figure")
            if figure:
                blocks[figure] = "[history]"
                prefix.append("[history]")
        blocks.update(dict.fromkeys(tr.inside("summary"), ""))
        text = clean(" ".join(outline(tr, blocks)))
        start, _, end = text.partition("[numbers]")
        records = [self.view["numbers"][ref] for _, ref in refs]
        present = set().union(*(detail_fields(n, self.words["dash"]) for n in records))
        if tables:
            report.wording("opened line text", start, " ".join(prefix), row)
            if "command" not in present:
                sentence = self.words.get("noCommand", "No command was recorded for these numbers.")
                sentence = self.ways(tr, "command", sentence, row)
                end = end.strip()
                if not end.startswith(sentence):
                    report.fault("missing command sentence", end, sentence, row)
                else:
                    end = end[len(sentence):]
            self.sentences(row, end.strip(), tr)
        else:
            begin = clean(" ".join(prefix))
            if not text.startswith(begin):
                report.wording("opened line text", text, begin, row)
            self.sentences(row, text[len(begin):].strip(), tr)
        if not tables:
            return
        table = tables[0]
        values = {m for _, ref in refs for m in self.view["numbers"][ref]["values"]}
        headings = self.cat.clock_measures([n for n in records if n["values"].keys() & {"ttft_ms", "prefill_tps"}])
        measures = [m for m in headings.values() if m["id"] in values]
        # Shown marks use catalogue order even if the group reorders measures.
        chosen = [headings[m] for m in self.mids if m in values]
        other = [m for m in measures if m["id"] not in self.mids]
        schema = [(k, label) for k, label in self.schema(chosen, other)
                  if k in ("runtime", "release", "day", "measure") or k in present]
        report.line = False
        heads, body = [], []
        for line in table.inside("tr", skip=("table",)):
            cells = columns(line)
            self.spans(cells, [1] * len(schema), row)
            if not heads and not body and line.ancestor("thead") and cells and all(c.tag == "th" for c in cells):
                heads = [c.text() for c in cells]
                if "style" in table.attrs or table.parent.has("records"):
                    widths = [c.attrs.get("style", "") for c in cells]
                    expected = [DETAIL_WIDTH[k] for k, _ in schema]
                    report.same("detail column widths", widths, [f"width:{w}px" for w in expected], row)
                    report.same("detail table width", table.attrs.get("style"), f"width:{sum(expected)}px", row)
            else:
                if "data-more-of" not in line.attrs:
                    report.fault("unexpected detail row", line.text(), "data-more-of", row)
                report.same(f"detail {line.attrs.get('data-number')} columns", len(cells), len(schema), row)
                body.append(line)
        labels = [label for _, label in schema]
        if len(heads) != len(labels) or any(not contains(a.casefold(), b.casefold())
                                             for a, b in zip(heads, labels)):
            report.fault("detail headings", heads, labels, row)
        for actual, (kind, label) in zip(heads, schema):
            options = [clean(label)]
            if kind == "measure":
                options.extend(clean(f"{label} ({m['unit']})") for m in measures if m["label"] == label)
            if actual.casefold() not in [x.casefold() for x in options]:
                report.fault("detail heading text", actual, options, row)
        actual = [(e.attrs.get("data-more-of"), e.attrs.get("data-number")) for e in body]
        expected = {(row["id"], ref): t for t, ref in refs}
        counts = collections.Counter(actual)
        for t, ref in refs:
            report.same(f"detail {ref} count", counts[row["id"], ref], 1, row, t)
        field = "table lines in detail order" if counts == collections.Counter(expected.keys()) else "detail order"
        report.same(field, actual, list(expected), row)
        for line, address in zip(body, actual):
            t = expected.pop(address, None)
            if t is None:
                continue
            report.line, ref = address
            on = row["cells"][t].get("show", {}).get(self.v, {})
            own = self.cat.clock_measures([self.view["numbers"][ref]])
            want = [m for m in own.values() if str(on.get(m["id"])) == ref]
            report.same(f"detail {ref} data-shown", line.attrs.get("data-shown", "missing").split(),
                        [m["id"] for m in want], row, t)
            mark = self.words.get("shown", "In the table above")
            labels = [m["label"] for m in want] if len(want) < len(self.view["numbers"][ref]["values"]) else []
            cell = columns(line)[0].text() if columns(line) else ""
            if (bool(want) != contains(cell, mark) or
                    want and not shown_words([cell], mark, labels, measures)):
                report.fault(f"detail {ref} mark", cell, [mark] + labels if want else "no mark", row, t)
            self.detail(line, row, t, ref, chosen + other, schema)

    def about_texts(self, row, t):
        cell = row["cells"].get(t)
        active = [m for m in self.mids if shown(row, t, self.v, m) is not None]
        words, reasons = {}, {}
        for entry, text in self.entries(cell or {}):
            mid = entry.get("measure")
            text = labelled(text, entry.get("labels", ()))
            if ground := entry.get("ground"):
                text += f" ({ground})"
            for m in active:
                if not mid or mid == m:
                    words.setdefault(text, set()).add(m)
        for m in self.mids:
            if m not in active:
                reason = explanation(cell, self.v, m, self.words)
                reasons.setdefault(reason, set()).add(m)
        return list(words.items()) + list(reasons.items())

    def about(self, line, row, t, texts):
        # Match one word at a time so a long gap cannot be split and retried.
        said = line.text(skip=("summary",))
        gap = r"[\s:;,·•|/—–.()\[\]-]*?"

        def after(starts, word):
            part = re.compile(gap + re.escape(clean(word)))
            return {match.end() for i in starts if (match := part.match(said, i))}

        runtime = clean(self.labels["runtime"][t])
        starts = {len(runtime)} if said.startswith(runtime) else set()
        expected = []
        last = None
        for text, mids in texts:
            labels = [clean(self.table_measures[m]["label"]) for m in self.mids if m in mids]
            prefix = starts
            for label in labels:
                prefix = after(prefix, label)
            needed = len(mids) < len(self.mids)
            expected.append((labels if needed else [], text))
            if not needed or mids == last:
                prefix = prefix | starts
            starts = after(prefix, text)
            last = mids
        if not paired_brackets(said) or not any(re.fullmatch(gap, said[i:]) for i in starts):
            self.report.fault("about words and reasons", said, expected, row, t)

    def sentences(self, row, text, tr):
        by_view = row.get("open", {})
        want = by_view.get(self.v, [])
        if want and not contains(text.lower(), self.words.get("unresolved", "Not compared").lower()):
            self.report.fault("open heading", text, "Not compared", row)
        expected = [self.words.get("unresolved", "Not compared"), *want] if want else []
        uncertain = row.get("undecided", {}).get(self.v, [])
        heading = self.words.get("undecided", "Compared, but not certain")
        if uncertain:
            expected.extend([heading, *uncertain])
        self.report.same("undecided heading", [e.text() for e in tr.inside("h2") if e.text() == heading],
                         [heading] if uncertain else [], row)
        self.report.wording("open sentences", text, " ".join(expected), row)
        for items in by_view.values():
            for sentence in items:
                if contains(text, sentence) and not any(clean(sentence) in clean(w) for w in expected):
                    self.report.fault("open other view", sentence, want, row)

    def schema(self, measures, other):
        for k in ("runtime", "release", "day"):
            yield k, self.words.get(k, k)
        for measure in measures:
            yield "measure", measure["label"]
        for k in ("runs", "answers", "file", "bits", "command", "settings", "context", "draft", "notes"):
            yield k, self.words.get(k, k)
        for measure in other:
            yield "measure", measure["label"]
        for k in ("more", "source"):
            label = {"more": "More", "source": self.words.get("record", "Record")}.get(k, k)
            yield k, self.words.get(k, label)

    def counts(self, entry):
        parts = [str(entry["runs"])] if entry.get("runs") is not None else []
        count = entry.get("passes")
        if count is not None:
            word = "pass" if count == 1 else "passes"
            parts.append(f"{count} {self.words.get(word, word)}")
        return " · ".join(parts)

    def detail(self, tr, row, rid, ref, measures, schema):
        n = self.view["numbers"][ref]
        cells = columns(tr)
        measures = iter(measures)
        file = n.get("file") or {}
        dash = self.words.get("dash", "—")
        for (k, _), cell in zip(schema, cells):
            text = cell.text(skip=("summary",))
            expected = None

            def missing(field, value):
                self.report.fault(f"detail {ref} {field}", text, value, row, rid)

            def link(key, url, name=None):
                if url and not any(a.attrs.get("href") == url and (
                        not name or contains(a.text(), name) or
                        (len(name) > 160 and clean(name[:80]) in a.text() and clean(name) in text))
                                   for a in cell.inside("a")):
                    missing(key + " link", url)

            if k == "measure":
                m = next(measures)
                value = n["values"].get(m["id"])
                if value:
                    count = self.counts(value)
                    if count:
                        lines = cell.elements()
                        if (not lines or lines[-1].tag != "small" or lines[-1].text() != count
                                or not text.endswith(" " + count)):
                            missing(m["id"] + " count", count)
                            continue
                        text = text.removesuffix(" " + count)

                    if m.get("first_text") and (clock := self.cat.clock_name(n)):
                        if not text.endswith(" " + clock):
                            missing(m["id"] + " clock", clock)
                        text = text.removesuffix(" " + clock)

                    def number(field):
                        return number_pattern(printed(value[field], m))
                    pattern = number("v")
                    ends = [value.get("low"), value.get("high")]
                    if ends[0] == 0 and value.get("how") == "estimate":
                        ends[0] = None
                    if ends == [None, None]:
                        if not re.fullmatch(pattern, text):
                            missing(m["id"] + " without range", value["v"])
                    elif None not in ends and all(printed(x, m) == printed(value["v"], m) for x in ends):
                        if "–" in text:
                            missing(m["id"], "no range that says the value again")
                    elif "low" in value or "high" in value:
                        if ends[0] is None:
                            bound = self.words.get("upTo", "up to")
                            extent = re.escape(bound) + r"\s+" + number("high")
                        elif value.get("high") is None:
                            bound = self.words.get("from", "from")
                            extent = re.escape(bound) + r"\s+" + number("low")
                        else:
                            extent = number("low") + r"\s*–\s*" + number("high")
                        pattern += r"\s+(?:\(" + extent + r"\)|" + extent + ")"
                    # The leading number is the value. Do not accidentally
                    # match a bound equal to the value if the latter is lost.
                    if not re.fullmatch(pattern, text, re.I):
                        missing(m["id"], value)
                elif text not in ("", dash):
                    missing(m["id"], "no value")
            elif k == "runtime":
                expected = self.labels[k][rid]
                url = self.cat.items["runtime"][rid].get("link") or ""
                self.report.same("runtime link", [(a.attrs.get("href"), a.text()) for a in cell.inside("a")],
                                 [(url, clean(expected))] if is_address(url) else [], row, rid)
                on = row["cells"][rid].get("show", {}).get(self.v, {})
                labels = [m["label"] for m in self.cat.clock_measures([n]).values() if str(on.get(m["id"])) == ref]
                if labels:
                    expected += " " + self.words.get("shown", "In the table above")
                    if len(labels) != len(n["values"]):
                        expected += (": " if text.startswith(expected + ":") else " · ") + ", ".join(labels)
            elif k == "release":
                parts = ([n["label"]] if "label" in n else []) + [n["release"]]
                expected = " ".join(parts)
                if not ordered(text, parts) or any(not contains(text, x) for x in parts):
                    missing("release", parts)
            elif k == "day":
                date = day(printed_date(n), self.made)
                if date != text:
                    missing(k, date)
            elif k == "runs":
                expected = self.counts(n)
            elif k == "file":
                mark = file.get("mark") or ""
                if not self.cat.orders:
                    self.report.same("file mark title", [e.attrs["title"] for e in cell.inside() if "title" in e.attrs],
                                     [mark] if mark else [], row, rid)
                if len(mark) > 24:
                    if not any(e.attrs.get("title") == mark for e in cell.inside()):
                        missing("whole mark", mark)
                    mark = mark[:23] + "…"
                if not ordered(text, [file.get("name", ""), mark]):
                    missing(k, file)
                expected = clean(file.get("name", "") + " " + mark)
                link(k, file.get("link"), file.get("name"))
            elif k == "bits":
                expected = bits_text(file.get("bits", ""))
            elif k == "draft" and isinstance(n.get(k), dict):
                draft = n[k]
                name = draft.get("name", "")
                rest = {a: b for a, b in draft.items() if a not in ("name", "link")}
                expected = clean(name + " " + field_text(rest, dash))
                if name:
                    link(k, draft.get("link"), name)
                elif rest:
                    # No invented name, placeholder or empty link before the fields.
                    if any(cell.inside("a")) or not any(text.startswith(clean(path) + " ")
                                                         for path, _ in leaves(rest)):
                        missing("draft without name", rest)
                elif text and text != dash:
                    missing("draft without name", "")
                if not contains(text, name) or not shows_value(text, rest, dash):
                    missing(k, draft)
            elif k == "notes":
                notes = n.get("words", []) + n.get("notes", [])
                expected = " ".join(notes)
                if not ordered(text, notes):
                    missing("note", notes)
            elif k == "more":
                check_more(cell, n, self.words, missing)
            elif k == "source":
                expected = n.get(k) or ""
                if is_address(expected):
                    expected = self.words.get("record", self.words.get("source", "Record"))
                if n.get(k) and not source_ok(cell, n[k]):
                    missing("source link or path", n[k])
            elif k == "command" and not n.get(k):
                expected = self.words.get("notRecorded", "not recorded")
                if any(cell.inside("button")):
                    missing("copy", "no button without a command")
            elif k in n and n[k] is None:
                if text != dash:
                    missing(k, dash)
            else:
                expected = field_text(n.get(k, ""), dash)
                if k == "command" and n.get(k):
                    expected += " " + self.words.get("copy", "Copy")
                if k in n and not shows_value(text, n[k], dash):
                    missing(k, n[k])
            if expected is not None and (expected or text != dash):
                self.report.wording(f"detail {ref} {k} text", text, expected, row, rid)
            if k == "command" and n.get(k):
                buttons = list(cell.inside("button"))
                if len(buttons) != 1 or "data-copy" not in buttons[0].attrs:
                    missing("copy action", "button data-copy")
                elif ["".join(e.strings()) for e in buttons[0].parent.inside("code")] != [n[k]]:
                    missing("copy text", n[k])

    def history(self, svg, row, rid, mid, refs):
        def fault(field, got, want):
            self.report.fault("history " + field, got, want, row, rid)

        if svg.tag != "svg":
            fault("picture", svg.tag, "svg")
        measure = self.table_measures[mid]
        caption = picture_caption(svg)
        figure = svg.ancestor("figure")
        if figure:
            label = self.labels["runtime"][rid]
            captions = [label + " · " + measure["label"], label + " " + measure["label"]]
            if len(self.mids) == 1:
                captions.append(label)
            if figure.text(skip=("svg",)) not in list(map(clean, captions)):
                fault("caption", figure.text(skip=("svg",)), captions)
        if svg.text(skip=("text", "title")):
            fault("extra text", svg.text(skip=("text", "title")), "only labels and titles")
        for field, label in (("runtime", self.labels["runtime"][rid]),
                             ("measure", measure["label"] if len(self.mids) > 1 else "")):
            if not contains(caption, label):
                fault(field, caption, label)
        try:
            circles = sorted((*coordinates(e, "cx", "cy"), e.attrs.get("data-number", ""))
                             for e in svg.inside("circle"))
            texts = [(*coordinates(e, "x", "y"), e.text(skip=("title",))) for e in svg.inside("text") if e.text()]
            axes = [coordinates(e, "x1", "y1")[1] for e in svg.inside("line")
                    if e.attrs.get("y1") == e.attrs.get("y2") and e.attrs.get("x1") != e.attrs.get("x2")]
            box = [float(x) for x in re.split(r"[\s,]+", svg.attrs.get("viewbox", "")) if x]
            bottom = box[1] + box[3] if len(box) == 4 else float(svg.attrs.get("height", "inf").removesuffix("px"))
        except (ValueError, TypeError):
            fault("coordinates", svg.attrs, "numeric SVG coordinates")
            return
        if [ref for x, y, ref in circles] != refs or len({x for x, y, ref in circles}) != len(refs):
            fault("points left to right", circles, refs)
            return
        series = [node for node in svg.inside() if node.tag in ("polyline", "path", "polygon")]
        if (len(series) != 1 or series[0].tag != "polyline" or len(axes) > 1 or
                len(axes) != len(list(svg.inside("line")))):
            fault("series", [node.tag for node in series], "one polyline and horizontal axis")
        else:
            raw = series[0].attrs.get("points", "")
            try:
                coords = [float(x) for x in re.split(r"[\s,]+", raw.strip())]
            except ValueError:
                coords = []
            target = [a for x, y, _ in circles for a in (x, y)]
            if (len(coords) != len(target) or "transform" in series[0].attrs or
                    not all(math.isclose(a, b, abs_tol=.01) for a, b in zip(coords, target))):
                fault("vertices", raw, target)
        if len(set((x, y) for x, y, text in texts)) != len(texts):
            fault("overlapping texts", texts, "distinct text positions")
        numbers = [self.view["numbers"][ref] for ref in refs]
        values = [n["values"][mid]["v"] for n in numbers]
        # A label may be nudged away from the edge. Assign each label
        # to one point, never to two points with the same value.
        titles = [e.text() for e in svg.inside("title")]
        # A title can be on the point, its group, or the release text at
        # the same x coordinate. Older drawings put it beside that text.
        local_titles = collections.defaultdict(list)
        for e in svg.inside("title"):
            point = e.ancestor("circle")
            if point:
                local_titles[point.attrs.get("data-number")].append(e.text())
            elif e.ancestor("text"):
                try:
                    tx, _ = coordinates(e.ancestor("text"), "x", "y")
                except ValueError:
                    fault("title position", e.text(), "numeric coordinates")
                    continue
                local_titles[min(circles, key=lambda p: abs(tx-p[0]))[2]].append(e.text())
            elif e.parent.tag == "g":
                points = list(e.parent.inside("circle"))
                if len(points) == 1:
                    local_titles[points[0].attrs.get("data-number")].append(e.text())
        if not local_titles and len(titles) == len(refs):
            for point, text in zip(svg.inside("circle"), titles):
                local_titles[point.attrs.get("data-number")].append(text)
        labels = collections.defaultdict(list)
        for tx, ty, t in texts:
            closest = min(circles, key=lambda p: abs(tx-p[0]))
            labels[closest[2]].append((ty, t))
        for (x, y, ref), n, value in zip(circles, numbers, values):
            local = labels[ref]
            forms = printed(value, measure)
            release = clean(n.get("label") or brief(n["release"], 12))
            point_titles = local_titles.get(ref, [])
            if ("label" in n or release != clean(n["release"])) and not any(
                    contains(t, n["release"]) for t in point_titles):
                fault("release title " + ref, point_titles, n["release"])
            release_positions = [ty for ty, t in local if ty > y and t == release]
            if not release_positions:
                fault("release " + ref, local, release)
            if len(local) != 2 or not any(t in forms and ty < max(release_positions, default=math.inf)
                       for ty, t in local):
                fault("value " + ref, local, forms)
        heights = [y for _, y, _ in circles]
        baseline = max(axes, default=None)
        if baseline is not None and min(values) > 0 and baseline <= max(heights):
            # A horizontal segment can join two equally valued points.
            baseline = None
        if not scale_fits(values, heights, baseline, bottom):
            fault("height / zero scale", heights, values)


def picture_caption(svg):
    parent = svg.parent
    while parent.tag != "tr" and parent.parent and not parent.text(skip=("svg", "table", "li")):
        parent = parent.parent
    # Some pages put the captions in the SVG itself.
    return parent.text(skip=("table", "li"))


def coordinates(node, x, y):
    a, b = (float(node.attrs.get(key, "0").removesuffix("px")) for key in (x, y))
    while node.tag != "svg":
        for args in re.findall(r"translate\(([^)]+)\)", node.attrs.get("transform", "")):
            offsets = [float(t) for t in re.split(r"[,\s]+", args.strip())]
            a += offsets[0]
            b += offsets[1] if len(offsets) > 1 else 0
        node = node.parent
    if not math.isfinite(a) or not math.isfinite(b):
        raise ValueError("nonfinite coordinate")
    return a, b


def scale_fits(values, heights, baseline, bottom):
    """Solve |y + scale * value - zero| <= 1 for a positive scale.

    Intersect all lower/upper bounds on zero. Without a marked axis the
    intercept is only identifiable up to the available space in the SVG.
    """
    points = sorted(zip(values, heights))
    # Values within half a percent may share a height, but never change places.
    if any(v < w and (y < z if w - v < w / 200 else y <= z) for (v, y), (w, z) in zip(points, points[1:])):
        return False
    lower, upper = 0, math.inf
    bounds = [(v, y - 1, y + 1) for v, y in points]
    if baseline is not None:
        bounds.append((0, baseline, baseline))
    else:
        bounds.append((0, max(heights) - 1, bottom))
    for v, low, _ in bounds:
        for w, _, high in bounds:
            if v == w:
                if low > high:
                    return False
            elif v > w:
                upper = min(upper, (high - low) / (v - w))
            else:
                lower = max(lower, (low - high) / (w - v))
    return upper > 0 and (lower <= upper or math.isclose(lower, upper))


DETAIL_WIDTH = dict(runtime=120, release=108, day=90, measure=116, runs=60, answers=180,
                    file=200, bits=170, command=220, settings=192, context=90, draft=160,
                    notes=200, more=220, source=80)


def bits_text(text):
    shares, _, weight = text.partition("; ")
    if not re.fullmatch(r"[0-9]+(?:\.[0-9]+)? bits per weight", weight):
        return text
    labels = []
    for item in shares.split(", "):
        kind, _, part = item.rpartition(" ")
        if not re.fullmatch("[0-9]+ bit", kind) or not re.fullmatch(r"(?:0\.[0-9]+|1\.0+)", part):
            return text
        pct = Decimal(part) * 100
        step = Decimal("1") if pct >= Decimal("9.95") else Decimal("0.1")
        labels.append(f"{pct.quantize(step, rounding=ROUND_HALF_UP)}% {kind}" if "," in shares else kind)
    return ", ".join(labels) + " · " + weight


def detail_fields(n, dash):
    """Optional columns with information in this record, before any formatting."""
    if n.get("passes") is not None:
        yield "runs"
    for key in ("runs", "answers", "command", "settings", "context", "source"):
        if n.get(key) and n[key] != dash:
            yield key
    if n.get("file"):
        yield "file"
        if n["file"].get("bits") and n["file"]["bits"] != dash:
            yield "bits"
    draft = n.get("draft")
    if isinstance(draft, dict):
        draft = draft.get("name") or draft.keys() - {"link", "name"}
    if draft and draft != dash:
        yield "draft"
    if n.get("notes") or n.get("words"):
        yield "notes"
    if n.keys() - KNOWN - {"known"} or "name" in n.get("known", {}).values():
        yield "more"


def columns(tr):
    return [c for c in tr.children if isinstance(c, Element) and c.tag in ("td", "th")]


def shown_words(cells, mark, labels, measures):
    if not labels:
        return cells[0].endswith(mark)
    if len(cells) != 1:
        return False
    rest = cells[0].partition(mark)[2]
    if not ordered(rest, labels):
        return False
    # Permit different separators and measure labels containing one another.
    for label in labels:
        rest = rest.replace(clean(label), " ", 1)
    return not any(contains(rest, m["label"]) for m in measures)


def leaves(value, path=""):
    if isinstance(value, dict):
        for k, v in value.items():
            yield from leaves(v, path + "." + k if path else k)
    else:
        yield path, value


def field_text(value, dash):
    if isinstance(value, dict):
        return ", ".join(f"{key} {field_text(x, dash)}" for key, x in leaves(value))
    if isinstance(value, list):
        return ", ".join(field_text(x, dash) for x in value)
    if value is None:
        return dash
    if isinstance(value, bool):
        return json.dumps(value)
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def shows_value(text, value, dash):
    if isinstance(value, dict):
        # A value can repeat a later key. Prefer the complete rendering.
        if clean(text) == clean(field_text(value, dash)):
            return True
        # Flatten the keys before matching, so "a.b" and "c.b" cannot
        # borrow each other's values. Object field order is immaterial.
        positions = []
        for path, leaf in leaves(value):
            match = re.search(r"(?<![\w.-])" + re.escape(clean(path)) + r"(?![\w.-])", text)
            if not match:
                return False
            positions.append((match.start(), match.end(), leaf))
        positions.sort(key=lambda hit: hit[0])
        for i, (_, start, leaf) in enumerate(positions):
            end = positions[i+1][0] if i+1 < len(positions) else len(text)
            if not shows_value(text[start:end], leaf, dash):
                return False
        return True
    if isinstance(value, list):
        return all(shows_value(text.replace(",", " ") if isinstance(v, (int, float)) else text, v, dash)
                   for v in value)
    if value is None:
        return contains(text, dash)
    if isinstance(value, bool):
        return contains(text.lower(), json.dumps(value))
    if isinstance(value, (int, float)):
        forms = [str(value)]
        if int(value) == value:
            forms += [str(int(value)), f"{int(value):,}"]
        return bool(re.search(number_pattern(forms), text))
    return contains(text, value)


def more_lines(cell):
    """Recognize common block, definition-list and line-break markup."""
    def walk(e):
        for child in e.children:
            if isinstance(child, str):
                yield clean(child) if e.tag != "pre" else child
            elif child.tag == "details" and e is cell and not isinstance(child.children[-1], str) \
                    and child.children[-1].tag in ("div", "li", "p"):
                # The fold around all lines, not one around a long text.
                for line in child.children[1:]:
                    yield "\n"
                    yield from walk(line)
            elif child.tag == "details":
                yield child.text(skip=("summary",))
            else:
                if child.tag in ("br", "li", "p", "div", "dt", "tr"):
                    yield "\n"
                yield from walk(child)
    return [clean(x) for x in " ".join(walk(cell)).splitlines() if clean(x)]


def check_more(cell, number, words, missing):
    fields = words.get("fields", {})
    dash = words.get("dash", "—")
    lines = more_lines(cell)
    fold = next((e for e in cell.children if not isinstance(e, str) and e.tag == "details"), None)
    if lines and lines != [dash] and (fold is None or not contains(
            " ".join(e.text() for e in fold.inside("summary"))[:12], str(len(lines)))):
        missing("more count", len(lines))
    if fold and next(fold.inside("summary"), cell).text() not in (
            f"{len(lines)} fields", "1 field" if len(lines) == 1 else ""):
        missing("more count", len(lines))
    known = number.get("known", {})
    names = [k for k, v in known.items() if v == "name"]
    # Field order in an object is unspecified. Match each caption to
    # its own line, never to the name/value in a neighbouring cell.
    for key, value in number.items():
        if key in KNOWN or (key == "known" and not names):
            continue
        label = "Records" if key == "records" else fields.get(key, key)
        labels = [label]
        if key == "known":
            labels = [fields.get("known", ""), words.get("known", ""), "read from a name"]
        matches = [i for i, line in enumerate(lines) if any(
            x and re.match(re.escape(clean(x).rstrip(":")) + r"(?!\w)", line, 0 if key == "records" else re.I)
            for x in labels)]
        # Both sources and records can be captioned Records.
        index = matches[0] if matches else None
        if len(matches) > 1 and key in ("sources", "records"):
            count = len(value) if key == "sources" and isinstance(value, list) else value
            index = next((i for i in matches if shows_value(lines[i], count, dash)), index)
        if index is None:
            missing("unknown field " + key, label)
            continue
        line = lines.pop(index)
        x = (names if key == "known" else len(value) if key == "sources" and isinstance(value, list) else value)
        if not any(caption and line.replace(", ", ",") ==
                   clean(caption + ": " + field_text(x, dash)).replace(", ", ",") for caption in labels):
            missing("more text " + key, field_text(x, dash))
        if key == "known":
            for k, v in known.items():
                aliases = [k, fields.get(k, k), words.get(k, k)]
                present = any(isinstance(a, str) and contains(line.casefold(), a.casefold()) for a in aliases)
                if present != (v == "name"):
                    missing("known " + k, names)
        elif key == "sources" and isinstance(value, list):
            if not shows_value(line, len(value), dash) or any(url and str(url) in line for url in value):
                missing("sources count", len(value))
        elif not shows_value(line[len(clean(label)):], value, dash):
            missing("unknown field " + key, value)
    if lines and not (len(lines) == 1 and lines[0] in ("—", "–", "-", words.get("dash"))):
        missing("more extra lines", "only additional fields, known only for name")


def browser_states(cat):
    base = cat.default
    yield base
    yield cat.base(next(a for a in cat.selections if "*" not in a))
    for axes in cat.selections:
        offered, _ = cat.options(axes)
        if len(offered["compare"]) > 1:
            yield dict(cat.base(axes), compare=offered["compare"][1])
            break
    else:
        yield dict(base, view=list(cat.modes)[-1])
    tasks = [cat.rows[c["row"]]["task"] for c in cat.changes]
    left = cat.view.get("left_out", [])
    task = next((t for t in tasks if any(item.get("task", t) == t for item in left)),
                tasks[0] if tasks else next((item["task"] for item in left
                                            if item.get("task") in cat.choices[key(base)[:2]]), base["task"]))
    yield dict(cat.base(key(base)[:2] + (task,)), changes=True, left=True)
    row = next((r for r in cat.rows.values() if any(c.get("all") for c in r["cells"].values())),
               next(iter(cat.rows.values()), None))
    yield dict(cat.base(key(row)), open=[row["id"]]) if row else base
    other = base
    for axes in cat.selections:
        if axes[:2] != key(base)[:2]:
            continue
        state = cat.base(axes)
        mids = cat.measures_of(state)
        if any(r["condition"] in cat.unlisted or not any(
                shown(r, t, state["view"], m) is not None for t in r["cells"] for m in mids)
                for r in cat.pools[axes]):
            other = state
            break
    yield dict(other, others=True)
    model = next((r["model"] for r in cat.pools[key(base)]), next(iter(cat.labels["model"])))
    yield dict(base, find=cat.labels["model"][model], view=list(cat.modes)[-1])
    marked = marked_state(cat)
    if marked:
        yield marked
    yield from (s for s in colour_choices(cat) if s["colour"])
    for state in interaction_states(cat):
        pair = cat.pairs.get(state["compare"])
        if pair and state["sort"] == pair[1]:
            yield state
            break


def marked_state(cat):
    """Prefer a long table with letters to exercise the sticky head."""
    best, state = (0, 0), None
    for axes, rows in cat.parts:
        groups = cat.options(key(axes))[1]
        for mode in cat.modes:
            marked = set()
            for row in rows:
                for cell in row["cells"].values():
                    shown_here = cell.get("show", {}).get(mode, {})
                    for entry in cell.get("beside", {}).get(mode, []):
                        if isinstance(entry, dict):
                            marked.update(m for m, ref in shown_here.items() if ref is not None
                                          and entry.get("measure", m) == m and needs_letter(entry, m))
            if not marked:
                continue
            for choice, mids in groups.items():
                if not marked.intersection(mids):
                    continue
                score = (len(rows), len(mids) * len(runtimes(cat.view, rows)))
                if score > best:
                    best = score
                    state = dict(cat.base(key(axes)), measure=choice, view=mode, others=True)
    return state


def policy(report, doc):
    heads = doc.tags["head"]
    items = [c for c in heads[0].children if isinstance(c, Element) or c.strip()] if heads else []
    if items and isinstance(items[0], Element) and items[0].tag == "meta" and (
            "charset" in items[0].attrs or (items[0].attrs.get("http-equiv", "").lower() == "content-type"
                                             and "charset" in items[0].attrs.get("content", "").lower())):
        items.pop(0)
    meta = items[0] if items and isinstance(items[0], Element) else None
    if not meta or meta.tag != "meta" or meta.attrs.get("http-equiv", "").lower() != "content-security-policy":
        report.fault("index.html Content-Security-Policy position", meta.tag if meta else "missing",
                     "first in head after optional charset")
        return
    directives = sorted(clean(x).lower() for x in meta.attrs.get("content", "").split(";") if x.strip())
    report.same("index.html Content-Security-Policy", directives,
                ["default-src 'none'", "script-src 'unsafe-inline'", "style-src 'unsafe-inline'"])



def resources(doc):
    """Fetch-bearing markup, including CSS. Ordinary links are allowed."""
    for e in doc.root.inside(skip=("template",)):
        a = e.attrs
        if e.tag in ("audio", "video", "img", "script", "iframe", "embed", "source",
                     "track", "input", "frame"):
            yield a.get("src", "")
            yield a.get("poster", "")
            if "srcset" in a:
                for url in re.split(r",\s+(?=\S)", a["srcset"]):
                    yield url.split()[0] if url.split() else ""
        if e.tag == "object":
            yield a.get("data", "")
        if e.tag in ("image", "use") or (e.tag == "link" and
                set(a.get("rel", "").lower().split()).intersection(
                    ("stylesheet", "icon", "preload", "modulepreload", "prefetch",
                     "preconnect", "dns-prefetch", "manifest"))):
            yield a.get("href", a.get("xlink:href", ""))
        css = e.text() if e.tag == "style" else a.get("style", "")
        for m in re.finditer(r"""(?:url\(\s*|@import\s+)['"]?([^'")\s]+)""", css, re.I):
            yield m[1]


def requests(log):
    # Chromium's NetLog sees script-initiated requests even if they fail,
    # disappear from the DOM or are blocked by the offline resolver. A
    # request of the browser itself has the initiator "not an origin".
    events = json.loads(log.read_bytes())
    types = events.get("constants", {}).get("logEventTypes", {})
    start = types.get("URL_REQUEST_START_JOB", "URL_REQUEST_START_JOB")
    for event in events.get("events", []):
        if event.get("type") != start:
            continue
        p = event.get("params", {})
        # The end of a request is an event of the same type, without an address.
        if "url" in p and p.get("initiator") != "not an origin":
            yield p["url"]


# Run after the page's load handlers. Intersect text with clipping ancestors,
# so ellipsized labels don't look like collisions and offscreen columns don't count.
PROBE = r"""<script>
addEventListener('load', () => {
  const root = document.documentElement;
  if (root.hasAttribute('data-early') || document.querySelector('main')?.inert) return;
  root.setAttribute('data-check-search', location.search);
  const width = innerWidth, height = innerHeight;
  const clips = new Map();
  function clip(e, r) {
    let {left,right,top,bottom}=r;
    for (; e && e!==root; e=e.parentElement) {
      if (!clips.has(e)) {
        const s=getComputedStyle(e);
        clips.set(e, s.overflowX==='visible' && s.overflowY==='visible' ? null :
          [e.getBoundingClientRect(),s.overflowX!=='visible',s.overflowY!=='visible']);
      }
      const c=clips.get(e);
      if (!c) continue;
      if (c[1]) {left=Math.max(left,c[0].left); right=Math.min(right,c[0].right)}
      if (c[2]) {top=Math.max(top,c[0].top); bottom=Math.min(bottom,c[0].bottom)}
    }
    return {left,right,top,bottom};
  }
  function inside(e) {
    const r=e.getBoundingClientRect(), c=clip(e.parentElement,r);
    return r.width>0 && r.height>0 && r.left>=0 && r.top>=0 &&
      r.right<=width && r.bottom<=height && getComputedStyle(e).visibility==='visible' &&
      r.left>=c.left && r.right<=c.right && r.top>=c.top && r.bottom<=c.bottom;
  }
  function runs(cell) {
    const walker=document.createTreeWalker(cell, NodeFilter.SHOW_TEXT), range=new Range(), out=[];
    let n;
    while ((n=walker.nextNode())) {
      if (!n.data.trim() || getComputedStyle(n.parentElement).visibility!=='visible') continue;
      range.selectNodeContents(n);
      const rects=[...range.getClientRects()].filter(r=>r.width>0 && r.height>0);
      if (rects.length) out.push([n.parentElement,rects]);
    }
    return out;
  }
  function wraps(cell) {
    // Separate blocks (notably the small line under a value) are intentional.
    const lines=new Map();
    for (const [el,rects] of runs(cell)) {
      let block=el;
      while (block!==cell && getComputedStyle(block).display==='inline') block=block.parentElement;
      for (const r of rects) {
        const prev=lines.get(block);
        if (prev && (r.top>=prev.bottom || r.bottom<=prev.top)) return true;
        lines.set(block,r);
      }
    }
    return false;
  }
  const tall=[], overlaps=[], problems=[];
  // Resolve the initial background through transparent wrappers.
  for(let el=document.querySelector('main')||document.body; el; el=el.parentElement) {
    const color=getComputedStyle(el).backgroundColor;
    const rgb=color.match(/[\d.]+/g)?.map(Number);
    if(!rgb || rgb[3]===0) continue;
    if(.2126*rgb[0]+.7152*rgb[1]+.0722*rgb[2]<128) problems.push(['initial ground',color]);
    break;
  }
  function visible(el) {
    for(let p=el;p;p=p.parentElement) {
      const s=getComputedStyle(p);
      if(s.display==='none'||s.visibility!=='visible'||Number(s.opacity)===0||
         s.contentVisibility==='hidden'||s.clipPath!=='none'||p.inert||p.getAttribute('aria-hidden')==='true') return false;
    }
    return el.getClientRects().length!==0;
  }
  // An off-screen column can be scrolled into view. Test local clipping
  // separately from the table's scroll position.
  function fits(el,rect,stop) {
    for(let p=el;p&&p!==stop;p=p.parentElement) {
      const s=getComputedStyle(p), b=p.getBoundingClientRect();
      if(s.overflowX!=='visible'&&(rect.left<b.left-1||rect.right>b.right+1)) return false;
      if(s.overflowY!=='visible'&&(rect.top<b.top-1||rect.bottom>b.bottom+1)) return false;
    }
    return true;
  }
  function paint(el,theme) {
    // Resolve the first covering ground, including the digit and its wrappers.
    const light=theme==='light', style=getComputedStyle(el);
    const ink=light?'rgb(20, 32, 49)':'rgb(255, 255, 255)';
    const green=light?'rgb(205, 235, 214)':'rgb(20, 73, 42)';
    const panel=light?'rgb(255, 255, 255)':'rgb(17, 26, 46)';
    let ground='';
    for(let p=el;p;p=p.parentElement) {
      const s=getComputedStyle(p);
      if(s.opacity!=='1'||s.filter!=='none') return 'obscured';
      if(ground) continue;
      if(s.backgroundImage!=='none') return 'unexpected background';
      if(s.backgroundColor!=='rgba(0, 0, 0, 0)') ground=s.backgroundColor;
    }
    if(style.color===ink&&style.webkitTextFillColor===ink) {
      if(ground===green&&style.fontWeight==='700') return 'best';
      if(ground===panel&&style.fontWeight==='400') return 'normal';
    }
    return [ground,style.color,style.webkitTextFillColor,style.fontWeight].join(' ');
  }
  function bothThemes() {
    const button=document.querySelector('[data-theme-button]');
    for(const theme of ['light','dark']) {
      if(root.dataset.theme!==theme) problems.push(['theme',theme]);
      for(const el of document.querySelectorAll('td[data-number] b.v'))
        el.dataset[theme]=paint(el,theme);
      for(const el of document.querySelectorAll('td[data-gap] b, .about')) {
        const s=getComputedStyle(el);
        const ink=theme==='light'?'rgb(20, 32, 49)':'rgb(255, 255, 255)';
        const muted=theme==='light'?'rgb(74, 89, 109)':'rgb(191, 203, 223)';
        const expected=el.matches('.about')?muted:ink;
        if(s.color!==expected||s.webkitTextFillColor!==expected||!visible(el)||
           !runs(el).length||runs(el).some(([p,rs])=>rs.some(r=>!fits(p,r,el.closest('tr')))))
          problems.push(['painted text '+theme,el.textContent.slice(0,80)]);
      }
      button?.click();
    }
  }
  function smallType(cell) {
    const label=(cell.dataset.row||cell.dataset.gap)+' '+(cell.dataset.runtime||'*')+' '+(cell.dataset.measure||cell.dataset.by);
    const stacked=!!(cell.closest('.tight')||cell.closest('.two')), bounds=cell.getBoundingClientRect();
    function whole(el,r,slack=1,caption=false) {
      const style=getComputedStyle(el);
      const clear=c=>c==='transparent'||/rgba\(.*?,\s*0\)$/.test(c);
      if(!visible(el)||clear(style.color)||clear(style.webkitTextFillColor)||
         !fits(el,r,cell.parentElement)||r.right>bounds.right+slack||
         r.top<bounds.top-slack||r.bottom>bounds.bottom+slack) return false;
      if(!caption||cell.dataset.row==null) return r.left>=bounds.left-slack;
      if(r.left>bounds.left) return true;
      // Only a neighbouring data cell lends space. The pinned row heading
      // paints over anything underneath, even where it has no text.
      const prev=cell.previousElementSibling;
      if(!prev||prev.localName!=='td') return r.left>=bounds.left;
      if(r.left<bounds.left-27) return false;
      return !runs(prev).some(([p,rs])=>rs.some(x=>{
        // An ellipsis can leave an unpainted tail in the text range.
        const end=getComputedStyle(p).overflowX==='hidden'?
          Math.min(x.right,p.getBoundingClientRect().right):x.right;
        return end>=r.left&&x.left<=r.right&&x.top<r.bottom&&x.bottom>r.top;
      }));
    }
    const ink=e=>{
      const dot=stacked&&e.querySelector?.('.dot');
      const text=dot&&e.children?[...e.children].filter(c=>c!==dot).map(c=>c.textContent).join(''):e.textContent;
      return e.innerText.replace(/\s/g,'')===text.replace(/\s/g,'');
    };
    for(const small of cell.querySelectorAll('small')) {
      const text=runs(small), lines=[];
      const peers=cell.dataset.row==null?[]:[...cell.querySelectorAll('b.v, sup, [data-star]')]
        .filter(e=>e!==small).flatMap(e=>runs(e).flatMap(([,rs])=>rs));
      if(!visible(small)||!text.length||!ink(small)) problems.push(['small type missing',label]);
      const cut=cell.dataset.row==null?null:clippedRelease(cell,small);
      const last=small.lastElementChild;
      if(cell.dataset.row!=null&&last&&isDay(cell,small)) {
        const dates=runs(last).flatMap(([,rs])=>rs);
        if(!visible(last)||dates.length!==1||last.scrollWidth>last.clientWidth||
           last.scrollHeight>last.clientHeight||!whole(last,dates[0],1,true))
          problems.push(['day cut',label]);
      }
      if(cut) {
        const style=getComputedStyle(cut);
        if(!stacked||cut.scrollWidth<=bounds.width||style.textOverflow!=='ellipsis'||
           style.overflowX==='visible'||!cut.clientWidth||!whole(cut,cut.getBoundingClientRect(),1,true))
          problems.push(['release ellipsis',label]);
        const release=record(cell)?.release;
        if(!release||!(cell.title===release||cell.title.startsWith(release+' · ')))
          problems.push(['release title',label]);
      }
      for(const [el,rects] of text) for(const r of rects) {
        // A text range can include the hidden tail past the ellipsis.
        const box=el===cut?cut.getBoundingClientRect():r;
        if(!whole(el,{left:box.left,right:box.right,top:r.top,bottom:r.bottom},1,true))
          problems.push(['small type cut',label]);
        if(peers.some(p=>p.top<r.bottom&&p.bottom>r.top&&p.right>=box.left&&p.left<=box.right))
          problems.push(['small type overlap',label]);
        if(!lines.some(y=>r.top<=y&&y<=r.bottom)) lines.push((r.top+r.bottom)/2);
      }
      if(cell.dataset.row==null) continue;
      const dot=small.querySelector('.dot');
      if(dot) {
        const first=small.firstElementChild;
        const below=last.getBoundingClientRect().top>=first.getBoundingClientRect().bottom-1;
        if(!visible(first)||!visible(last)||visible(dot)===stacked||below!==stacked)
          problems.push(['release and day',label]);
      }
      if(lines.length!==(dot&&stacked?2:1)) problems.push(['small lines',label]);
    }
    const value=cell.querySelector('b');
    if(!value) return;
    const rects=runs(value).flatMap(([,rs])=>rs);
    const v=value.getBoundingClientRect();
    if(!whole(value,v)||!ink(value)||rects.length!==1||!rects.every(r=>whole(value,r)))
      problems.push(['digits cut',label]);
    let right=v.right;
    for(const mark of cell.querySelectorAll('sup, [data-star]')) {
      const r=mark.getBoundingClientRect(), middle=(r.top+r.bottom)/2;
      const letters=runs(mark);
      if(!whole(mark,r,.5)||!ink(mark)||!letters.length||middle<v.top||middle>v.bottom||
         r.left<right-1||r.left>right+14||letters.some(([el,rs])=>rs.some(x=>
           !whole(el,x,.5)||x.right>Math.max(bounds.right,r.right)+.01)))
        problems.push(['letters beside number',label]);
      right=r.right;
    }
    return rects[0]?.right;
  }
  let records;
  function record(cell) {
    if(!records) {
      const {ids,fields}=JSON.parse(document.getElementById('view').textContent).numbers;
      const read=(field,i)=>field?.[0][field[1][i]];
      records=new Map(ids.map((id,i)=>[id,{label:read(fields.label,i),release:read(fields.release,i)}]));
    }
    return records.get(cell.dataset.number);
  }
  function isDay(cell,small) {
    if(small.firstElementChild!==small.lastElementChild) return true;
    const text=small.lastElementChild.textContent;
    if(!/^(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec) \d{1,2}(, \d{4})?$/.test(text)) return false;
    // A date-like release is omitted if it is already in this column's head.
    const n=record(cell);
    if(text!==(n?.label||n?.release)) return true;
    const head=cell.closest('table').tHead.rows[1].cells[cell.cellIndex-1];
    return head.querySelector('small')?.textContent===text;
  }
  function clippedRelease(cell,small) {
    const first=small.firstElementChild;
    if(!first||!(first.scrollWidth>first.clientWidth)) return null;
    return first===small.lastElementChild&&isDay(cell,small)?null:first;
  }
  function checkTwo(tr) {
    const two=tr.classList.contains('two');
    if(two) tr.classList.remove('two');
    try {
      let needed=false;
      for(const cell of tr.querySelectorAll('td[data-number]')) {
        for(const small of cell.querySelectorAll('small')) {
          if(clippedRelease(cell,small)) needed=true;
        }
      }
      if(needed!==two) problems.push(['two',tr.dataset.line]);
    } finally {
      if(two) tr.classList.add('two');
    }
    return two;
  }
  function checkColumns(table) {
    const columns=new Map();
    for(const cell of table.querySelectorAll('td[data-number], td[data-gap]')) {
      const end=smallType(cell);
      if(cell.dataset.number==null) continue;
      const {row,runtime,measure}=cell.dataset;
      const label=[table.dataset.part,row,runtime,measure].join(' ');
      const marks=cell.querySelector('.m');
      if(!marks||end==null) {
        problems.push(['number markup',label]);
        continue;
      }
      const raw=getComputedStyle(cell).getPropertyValue('--marks').trim()||'24px';
      const width=/^\d+(\.\d+)?px$/.test(raw)?parseFloat(raw):NaN;
      const track=marks.getBoundingClientRect();
      if(!Number.isFinite(width)||Math.abs(track.width-width)>.02)
        problems.push(['marks track',label]);
      const key=cell.cellIndex;
      if(!columns.has(key)) columns.set(key,{label,width,need:24,left:end,right:end});
      const col=columns.get(key);
      if(col.width!==width) problems.push(['marks inconsistent',label]);
      col.left=Math.min(col.left,end);
      col.right=Math.max(col.right,end);
      // scrollWidth includes spare room even when the track is too wide.
      if(marks.children.length) {
        const style=getComputedStyle(marks);
        const padding=parseFloat(style.paddingLeft)+parseFloat(style.paddingRight);
        const symbols=[...marks.children].map(e=>e.getBoundingClientRect());
        col.need=Math.max(col.need,padding+symbols[symbols.length-1].right-symbols[0].left);
      }
    }
    for(const {label,width,need,left,right} of columns.values()) {
      if(width<24||width<need-.5||width>need+1) problems.push(['marks width',label+' '+width+' for '+need]);
      if(right-left>.5) problems.push(['digit alignment',label+' '+(right-left)]);
    }
  }
  function boxClasses(table,box) {
    const column=table.querySelector('td[data-row]');
    const narrow=table.offsetWidth>box.offsetWidth;
    const tight=!!column&&column.offsetWidth<100;
    if(box.classList.contains('narrow')!==narrow||
       narrow&&(!/auto|scroll/.test(getComputedStyle(box).overflowX)||box.scrollWidth<=box.clientWidth))
      problems.push(['narrow',table.dataset.part]);
    if(box.classList.contains('tight')!==tight) problems.push(['tight',table.dataset.part]);
  }
  function namesInSight(table) {
    const box=table.parentElement, tags=[...table.querySelectorAll('thead [data-sort] .rt')];
    boxClasses(table,box);
    if(!tags.length) return;
    const oldY=scrollY, oldX=box.scrollLeft, oldTop=box.scrollTop;
    const corner=table.tHead.rows[0].cells[0];
    const pane=box.classList.contains('narrow');
    const head=table.tHead;
    const part=table.dataset.part;
    table.scrollIntoView({block:'start',behavior:'instant'});
    if(getComputedStyle(head).position!=='sticky') problems.push(['sticky head',part]);
    // Without overflow the sticky head follows the document scroll.
    if(pane) box.scrollTop=(box.scrollHeight-box.clientHeight)/2;
    else if(table.offsetHeight>height) scrollBy({top:(table.offsetHeight-height)/2,behavior:'instant'});
    for(const tag of tags) {
      // Scroll each column clear of the pinned corner, including the last one.
      const th=tag.closest('th');
      box.scrollLeft+=th.getBoundingClientRect().left-corner.getBoundingClientRect().right;
      clips.clear();
      const bounds=th.getBoundingClientRect(), pin=corner.getBoundingClientRect();
      if(pane&&Math.abs(pin.left-box.getBoundingClientRect().left)>2) problems.push(['pinned column',part]);
      const text=runs(tag);
      if(!visible(tag)||!text.length||text.length!==tag.children.length||
         tag.innerText.replace(/\s/g,'')!==tag.textContent.replace(/\s/g,''))
        problems.push(['runtime missing',part+' '+tag.textContent]);
      for(const [el,rs] of text) for(const r of rs) {
        const c=clip(el,r);
        if(r.left<Math.max(0,c.left,pin.right,bounds.left)-1||r.right>Math.min(width,c.right,bounds.right)+1)
          problems.push(['runtime horizontal',part+' '+tag.textContent]);
        if(r.top<Math.max(0,c.top,bounds.top)-1||r.bottom>Math.min(height,c.bottom,bounds.bottom)+1)
          problems.push(['runtime vertical',part+' '+tag.textContent]);
      }
    }
    box.scrollLeft=oldX;
    box.scrollTop=oldTop;
    scrollTo({top:oldY,behavior:'instant'});
    clips.clear();
  }
  function openStar(main) {
    // Redraw invalidates all element handles. Check and close the same row
    // using fresh handles so the final snapshot is still the requested state.
    const button=main.querySelector('tr:not(:has([data-open][aria-expanded=true])) [data-star]');
    if(!button) return;
    const line=button.dataset.star;
    button.click();
    const opened=[...main.querySelectorAll('tr[data-details]')].some(e=>e.dataset.details===line);
    const close=[...main.querySelectorAll('[data-open]')].find(e=>e.dataset.open===line);
    if(!opened||close?.getAttribute('aria-expanded')!=='true') problems.push(['star details',line]);
    if(opened) close?.click();
  }
  function sortSpace(tag,sign,arrow) {
    // Pseudo-elements have no Range. Measure the same glyph in its containing block.
    const words=runs(tag).flatMap(([,rs])=>rs);
    const copy=document.createElement('span');
    copy.textContent=arrow;
    for(const prop of sign) {
      if(prop!=='content') copy.style.setProperty(prop,sign.getPropertyValue(prop));
    }
    tag.append(copy);
    const glyphs=runs(copy).flatMap(([,rs])=>rs);
    copy.remove();
    if(!glyphs.length||glyphs.some(a=>words.some(b=>
       a.left<=b.right&&b.left<=a.right&&a.top<=b.bottom&&b.top<=a.bottom)))
      problems.push(['sort touches name',tag.textContent]);
  }
  function lastLine(table) {
    const box=table.parentElement, last=table.rows[table.rows.length-1];
    if(!last) return;
    const part=table.dataset.part||table.getAttribute('aria-label')||'compared';
    const old=box.scrollTop;
    // A horizontal scrollbar consumes client height even at the viewport limit.
    if(box.scrollHeight!==box.clientHeight&&
       (box.offsetHeight!==height||!['auto','scroll'].includes(getComputedStyle(box).overflowY)))
      problems.push(['box height',part+' '+box.scrollHeight+'/'+box.clientHeight]);
    box.scrollTop=box.scrollHeight;
    const end=box.getBoundingClientRect().top+box.clientTop+box.clientHeight;
    const line=last.getBoundingClientRect();
    if(!visible(last)||!line.height||Math.max(line.bottom,table.getBoundingClientRect().bottom)>end+.5)
      problems.push(['last line cut',part]);
    box.scrollTop=old;
  }
  function pinnedRows(table) {
    const box=table.parentElement;
    if(box.scrollWidth<=box.clientWidth) return;
    const outer=box.parentElement.closest('.scroll');
    const positions=[box,outer].filter(Boolean).map(e=>[e,e.scrollLeft,e.scrollTop]);
    const oldY=scrollY;
    for(const row of table.rows) {
      if(row.dataset.line==null&&!box.classList.contains('records')) continue;
      const first=row.cells[0];
      first.scrollIntoView({block:'center',inline:'nearest',behavior:'instant'});
      box.scrollLeft=box.scrollWidth;
      const edge=box.getBoundingClientRect().left+box.clientLeft, r=first.getBoundingClientRect();
      const label=row.dataset.line||row.dataset.moreOf||'records';
      if(!box.scrollLeft||Math.abs(r.left-edge)>1) problems.push(['pinned column',label]);
      // Sticky geometry alone misses a number painted on top of the heading.
      clips.clear();
      const c=clip(first,r);
      const top=Math.max(c.top,0), bottom=Math.min(c.bottom,height);
      const covered=(x,y)=>!first.contains(document.elementFromPoint(x,y));
      const x=r.right-Math.min(r.width/2,box.scrollLeft/2);
      if(top>=bottom||covered(x,(top+bottom)/2)) problems.push(['first column covered',label]);
      for(const digit of row.querySelectorAll('b.v')) {
        const d=digit.getBoundingClientRect();
        const left=Math.max(c.left,d.left), right=Math.min(c.right,d.right);
        const y=(d.top+d.bottom)/2;
        if(right>left&&y>=top&&y<bottom&&covered((left+right)/2,y))
          problems.push(['number over first column',label]);
      }
    }
    for(const [e,x,y] of positions) {e.scrollLeft=x; e.scrollTop=y}
    scrollTo({top:oldY,behavior:'instant'});
    clips.clear();
  }
  const pageOverflow=()=>Math.max(0,root.scrollWidth-root.clientWidth,root.scrollWidth-width);
  const values=[...document.querySelectorAll('b.v')].filter(inside).length;
  let overflow=pageOverflow();
  openStar(document.querySelector('main'));
  // A closed machine's tables have no layout until the page handles the toggle.
  const closedTables=[...document.querySelectorAll('details:is([data-behind],[data-compared-more]):not([open])')];
  for(const fold of closedTables) {
    fold.open=true;
    fold.dispatchEvent(new Event('toggle'));
  }
  clips.clear();
  // Native disclosures and drop-downs have intentionally collapsed content.
  for(const el of document.querySelectorAll('main, main *')) {
    if(el.closest('option, svg title, .tight .dot, .two .dot')) continue;
    const closed=el.closest('details:not([open])');
    if(closed && closed!==el && !closed.querySelector('summary')?.contains(el)) continue;
    if((el.matches('button, input, select, table, svg, circle, [data-note]')||
        [...el.childNodes].some(n=>n.nodeType===3&&n.data.trim())) && !visible(el))
      problems.push(['hidden '+el.localName,el.textContent.slice(0,100)]);
  }
  const buttons=[...document.querySelectorAll('thead [data-sort]')];
  for(const button of buttons) {
    const tag=button.querySelector('.rt');
    const sort=button.closest('th').getAttribute('aria-sort');
    const sign=getComputedStyle(tag||button,'::after');
    const arrow=sort==='ascending'?'↑':sort==='descending'?'↓':'↕';
    if(tag&&button.closest('.tight')) {
      if(sign.content!=='none') problems.push(['tight sort cue',button.textContent]);
    } else if(!sign.content.includes(arrow)||sign.display==='none'||sign.visibility!=='visible') {
      problems.push(['sort cue',button.textContent]);
    } else if(tag) sortSpace(tag,sign,arrow);
  }
  if(width===1400) {
    // Wrapping between name words is legal. The arrow must not force another line.
    const heights=buttons.map(b=>b.getBoundingClientRect().height);
    const style=document.createElement('style');
    style.textContent='[data-sort] .rt::after, [data-sort="*"]::after {content:none!important}';
    document.head.append(style);
    buttons.forEach((b,i)=>{
      if(heights[i]>b.getBoundingClientRect().height+1) problems.push(['sort wraps',b.textContent]);
    });
    style.remove();
  }
  for (const table of document.querySelectorAll('table[data-part]')) {
    checkColumns(table);
    namesInSight(table);
    for(const tr of table.querySelectorAll('tr[data-line]')) {
      const limit=checkTwo(tr)?58:46;
      if(width<1000||table.closest('.tight')) continue;
      const h=tr.getBoundingClientRect().height;
      if(h>limit&&![...tr.cells].some(wraps)) tall.push([tr.dataset.line,h,limit]);
    }
    const seen=[];
    for (const cell of table.querySelectorAll('thead th, tr:not([data-line]) > th')) {
      if (cell.closest('table')!==table) continue;
      for (const [el,rects] of runs(cell)) for (const r of rects) {
        const a=clip(el,r);
        if (a.right<=a.left || a.bottom<=a.top) continue;
        for (const [other,b] of seen) {
          if (other!==cell && Math.min(a.right,b.right)>Math.max(a.left,b.left) &&
              Math.min(a.bottom,b.bottom)>Math.max(a.top,b.top))
            overlaps.push([cell.textContent,other.textContent]);
        }
        seen.push([cell,a]);
      }
    }
  }
  for(const table of document.querySelectorAll('table')) {
    lastLine(table);
    if(table.matches('[data-part], .records > table')) pinnedRows(table);
  }
  overflow=Math.max(overflow,pageOverflow());
  bothThemes();
  for(const fold of closedTables) fold.open=false;
  for(const menu of document.querySelectorAll('select')) {
    if(menu.selectedIndex<0||!menu.options[menu.selectedIndex].defaultSelected)
      problems.push(['selected option',menu.name]);
  }
  const find=document.querySelector('[name=find]');
  if(!find||find.value!==find.defaultValue) problems.push(['live search',find?.value]);
  root.setAttribute('data-check-layout',JSON.stringify({width,values,overflow,tall,overlaps,problems}));
});
</script>"""


def screen(report, doc, width, least):
    html = doc.tags["html"]
    raw = html[0].attrs.get("data-check-layout") if html else None
    if not raw:
        report.fault(f"browser layout at {width}", "missing", "measurements")
        return
    layout = json.loads(raw)
    report.same("browser width", layout.get("width"), width)
    if width == 1400:
        values = layout["values"]
        if not report.state.get("others") and not report.state.get("open"):
            print(f"{values} values on the first screen")
        if values < least:
            report.fault("values on the first screen", values, f"at least {least}")
        for row, height, *limit in layout["tall"]:
            report.fault(f"browser line {row} height", height, f"at most {limit[0] if limit else 46} px")
    report.same(f"browser sideways overflow at {width}", layout["overflow"], 0)
    for field, where in layout.get("problems", []):
        report.fault(f"browser {field} at {width}", where, "visible and correctly laid out")
    for pair in layout["overlaps"]:
        report.fault(f"browser head text overlap at {width}", pair, "disjoint")


def framed(path, width):
    # srcdoc inherits the origin, but needs the address before the first draw.
    start = """<script>
if(parent.location.hash) {
  try { history.replaceState(null,'',location.href+parent.location.hash) }
  catch { location.hash=parent.location.hash }
}
</script>"""
    source = re.sub(r"(?=<main\b)", start, path.read_bytes().decode(), count=1)
    outer = path.with_name("frame.html")
    outer.write_text(f"""<!doctype html><meta charset="utf-8">
<style>body{{margin:0}}iframe{{display:block;border:0}}</style>
<iframe width="{width}" height="930" srcdoc="{html.escape(source, quote=True)}"></iframe>
<script>
addEventListener('load', () => {{
  const frame=document.querySelector('iframe'), result=document.createElement('pre');
  result.id='check-frame';
  result.textContent=frame.contentDocument.documentElement.outerHTML;
  frame.replaceWith(result);
}});
</script>""", encoding="utf-8")
    return outer


def change_click(index):
    return f"""addEventListener('load', () => document.querySelector('button[data-change="{index}"]')?.click());"""


def browser_frame(report, doc, width, least, marks):
    state = report.state
    frames = [e for e in doc.tags["pre"] if e.attrs.get("id") == "check-frame"]
    report.same(f"browser frame at {width}", len(frames), 1)
    if frames:
        doc = Document("".join(frames[0].strings()))
    screen(report, doc, width, least)
    painted = []
    for td in doc.origins["data-row"]:
        a = td.attrs
        claim = a["data-row"], a.get("data-runtime"), state["view"], a.get("data-measure"), state["compare"]
        for digit in td.inside("b"):
            if not digit.has("v"):
                continue
            painted.append(claim)
            for theme in ("light", "dark"):
                report.same(f"browser {theme} paint at {width} {claim}",
                            digit.attrs.get("data-" + theme), "best" if claim in marks else "normal")
    return doc, painted


def browser_main(report, doc, cat, words, expected, clicked, url, stderr, query, painted):
    state = report.state
    if query:
        html = doc.tags["html"]
        report.same("browser query after load", html[0].attrs.get("data-check-search") if html else None,
                    query)
    if any("data-early" in root.attrs for root in doc.tags["html"]):
        report.fault("browser page", "still hidden by data-early", "finished drawing")
    main = doc.tags["main"]
    for e in doc.hidden:
        if e.tag == "main" or e.ancestor("main"):
            report.fault("browser hidden " + e.tag, e.text(), "visible content")
    report.same(f"browser {url} <main> count {stderr[-160:] if not main else ''}", len(main), 1)
    if main and clicked:
        index, line = clicked
        opened = [(e.tag, e.attrs["data-details"]) for e in doc.origins["data-details"]]
        expanded = [e.attrs["data-open"] for e in main[0].inside("button")
                    if "data-open" in e.attrs and e.attrs.get("aria-expanded") == "true"]
        report.same(f"browser change {index}", (opened, expanded), ([("tr", line)], [line]))
        if state["changes"] == "all" and opened == [("tr", line)]:
            report.state = change_destination(cat, index, state)
            controls(report, doc, cat, words)
    elif main:
        expected, numbers, _ = expected
        def normalize(text):
            return re.sub(r" · (?=" + DATE.pattern + ")", " ", text)
        actual = normalize(main[0].text())
        expected = normalize(expected)
        if actual != expected:
            i = next((i for i, (a, b) in enumerate(zip(actual, expected)) if a != b),
                     min(len(actual), len(expected)))
            cut = slice(max(0, i-40), i+100)
            report.fault(f"browser {url} main character {i}", actual[cut], expected[cut])
        else:
            controls(report, doc, cat, words)
            if painted is not None:
                report.same("browser painted numbers", collections.Counter(painted), collections.Counter(numbers))


def compare_browser(report, program, path, state, cat, words, expected, deadline, query="", width=None,
                    least=0, clicked=None):
    report.state = state
    with tempfile.TemporaryDirectory() as folder:
        base = (framed(path, width) if width else path).resolve().as_uri()
        url = base + query + fragment(state, cat)
        log = Path(folder) / "network.json"
        args = [program, "--headless=new", "--dump-dom", "--user-data-dir=" + folder,
                "--no-first-run", "--no-default-browser-check", "--disable-background-networking",
                "--disable-component-update", "--disable-sync", "--disable-extensions",
                "--host-resolver-rules=MAP * ~NOTFOUND", "--log-net-log=" + str(log), url]
        if width:
            args[1:1] = [f"--window-size={max(500, width)},930", "--force-device-scale-factor=1"]
        try:
            result = subprocess.run(args, capture_output=True, timeout=max(0, deadline-time.monotonic()))
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError(f"browser time limit of {PORTION_SECONDS} seconds reached at {url}") from exc
        stderr = result.stderr.decode(errors="replace")
        if result.returncode:
            raise RuntimeError(f"browser exited {result.returncode} at {url} {stderr[-500:]}")
        doc = Document(result.stdout.decode())
        painted = None
        if width:
            doc, painted = browser_frame(report, doc, width, least, expected[2])
        browser_main(report, doc, cat, words, expected, clicked, url, stderr, query, painted)
        external = {u.strip() for u in resources(doc) if u.strip() and
                    not u.strip().lower().startswith(("#", "data:", "blob:", "about:blank"))}
        if log.exists():
            for resource in requests(log):
                report.fault(f"browser {url} request", resource, "self-contained local file")
        else:
            report.fault(f"browser {url} network log", "missing", "Chromium NetLog")
        for resource in sorted(external):
            report.fault(f"browser {url} request", resource, "self-contained local file")


def scroll_cues(report, css):
    """Opaque sticky and marked cells need non-interactive overlays."""
    for side in ("before", "after"):
        rules = [body for selectors, body in re.findall(r"([^{}]+)\{([^{}]+)\}", css)
                 if "::" + side in selectors and ".records" in selectors and ".scroll.narrow" in selectors]
        style = clean(" ".join(rules))
        for expected in ("pointer-events: none", "position: sticky", "linear-gradient",
                         "animation-timeline: scroll(nearest inline)", "edge-fade"):
            if expected not in style:
                report.fault("scroll cue " + side, style, expected)
        report.same("scroll cue direction " + side, "animation-direction: reverse" in style, side == "after")
    if not re.search(r"@keyframes edge-fade\s*\{\s*from\s*\{\s*opacity: 0;\s*\}\s*3%, to\s*\{\s*opacity: 1;", css):
        report.fault("scroll cue endpoints", "missing fade", "transparent at the end and visible inside")


def sort_cues(report, css, plain=False):
    rules = {}
    for selector, body in re.findall(r"([^{}]+)\{([^{}]+)\}", re.sub(r"/\*.*?\*/", "", css, flags=re.S)):
        selector, body = clean(selector), clean(body)
        rules[selector] = body
        if plain:
            # Check declarations, not computed colours or geometry.
            if (selector != ".best" and re.search(r"var\(\s*--top\s*\)", body) or
                    "colour" in selector and conceals(body) or
                    re.search(r"""(?:^|;)\s*content\s*:\s*["'][^"'↕↑↓]+""", body)):
                report.fault("plain style", (selector, body), "no extra marks, claims or hidden switch")
    if plain and not re.search(r"background(?:-color)?\s*:\s*var\(\s*--top\s*\)", rules.get(".best", "")):
        report.fault("plain style", rules.get(".best"), "green background for .best")
    for order, arrow in (("", "↕"), ("ascending", "↑"), ("descending", "↓")):
        selector = (f"[aria-sort={order}] " if order else "") + ".rt::after"
        body = rules.get(selector, "")
        if f'content: "{arrow}" / ""' not in body or not order and "position: absolute" not in body:
            report.fault("sort cue " + (order or "idle"), body, arrow + " with empty alternative text")


    for selector, prop in ((".tight .rt::after", "content: none"), (".tight .dot", "display: none"),
                           (".rt span", "white-space: nowrap"), ("[data-part] > thead", "position: sticky"),
                           (".tight [data-row] small", "flex-direction: column"),
                           ('[data-sort="*"]::after', 'content: "↕" / ""'),
                           ('[aria-sort=ascending] > [data-sort="*"]::after', 'content: "↑" / ""')):
        if prop not in rules.get(selector, ""):
            report.fault("layout " + selector, rules.get(selector, ""), prop)
    sizes = [re.search(r"font-size:\s*([\d.]+)px", rules.get(selector, "")) for selector in (".rt", ".tight .rt")]
    if not all(sizes) or float(sizes[0][1]) <= float(sizes[1][1]):
        report.fault("tight runtime size", rules.get(".tight .rt"), "smaller than .rt")


class PageSource(Document):
    """Keep the original spelling, including spaces and character references."""
    def __init__(self, source):
        self.lines = [0] + [m.end() for m in re.finditer("\n", source)]
        self.at = []
        self.main = ""
        super().__init__(source)

    def position(self):
        line, column = self.getpos()
        return self.lines[line-1] + column

    def handle_starttag(self, tag, attrs):
        if self.current is self.root:
            self.at.append(self.position())
        if tag == "main":
            self.begin = self.position() + len(self.get_starttag_text())
        super().handle_starttag(tag, attrs)

    def handle_endtag(self, tag):
        if tag == "main" and self.tags["main"]:
            self.main = self.rawdata[self.begin:self.position()]
        super().handle_endtag(tag)


def machine_ends(doc, cat, end):
    """A machine includes its notes, all its processors and any earlier machines below it."""
    previous, lines = None, 0
    for i, block in enumerate(doc.root.elements()):
        if (block.tag in ("section", "footer") or block.has("apart") or block.has("missing")
                or "data-not-yet" in block.attrs):
            end = doc.at[i]
            break
        tables = [block] if block.tag == "table" else block.inside("table")
        for table in tables:
            if "data-part" not in table.attrs:
                continue
            machine = table.attrs["data-part"].rpartition(" ")[0]
            if "data-behind" in block.attrs:
                machine = cat.behind.get(machine, machine)
            if previous != machine:
                yield doc.at[i], lines
            previous = machine
            lines += sum("data-line" in row.attrs for row in table.inside("tr", skip=("table",)))
    yield end, lines


def check_main(report, main, drawn, cat):
    name = "index.html <main>"
    if not main and drawn:
        report.fault(name, "empty", "the beginning of the drawn page")
        return
    if not drawn.startswith(main):
        i = len(os.path.commonprefix((main, drawn)))
        def near(text):
            return repr(text[i:i+12])[:18] if i < len(text) else "end of page"
        report.fault(f"{name} differs at character {i+1}", near(main), near(drawn))
        return
    ends = dict(machine_ends(PageSource(drawn), cat, len(drawn)))
    wanted = next((end for end, lines in ends.items() if lines >= 45), max(ends))
    size = len(main)
    if size == wanted:
        return
    if size in ends:
        problem = "too few machines" if size < wanted else "too many machines"
    elif size > max(ends):
        problem = "content after the tables"
    elif drawn.rfind("<table", 0, size) > drawn.rfind("</table>", 0, size):
        problem = "an end in the middle of a table"
    elif len(ends) > 1:
        problem = "an end in the middle of a machine"
    else:
        problem = "an end before the text in place of the tables"
    report.fault(name, problem, f"end after character {wanted}")


def assets(report, doc, page, words, plain=False):
    """Compare raw script/style contents, including build's JSON escaping."""
    scripts = doc.tags["script"]
    css = (page / "page.css").read_text(encoding="utf-8")
    scroll_cues(report, css)
    sort_cues(report, css, plain)
    report.same("index.html main", len(doc.tags["main"]), 1)
    report.same("index.html extra text", doc.root.text(skip=("head", "main")), "")
    report.same("index.html data-early", [e.tag for e in doc.tags["html"] if "data-early" in e.attrs], ["html"])
    data = [e for e in scripts if e.attrs.get("id") == "view"]
    if len(data) != 1 or data[0].ancestor("template") or data[0].attrs != {"type": "application/json", "id": "view"}:
        report.fault("index.html data script", len(data), "one JSON script with id=view")
    vocabulary = [e for e in scripts if e.attrs.get("id") == "words"]
    code = [e for e in scripts if e not in data and e not in vocabulary]
    packed = json.dumps(words, separators=(",", ":"), allow_nan=False).replace("<", "\\u003c")
    for kind, nodes, attrs, expected in (
            ("script", code, {}, (page / "page.js").read_text(encoding="utf-8")),
            ("style", doc.tags["style"], {}, css),
            ("words", vocabulary, {"type": "application/json", "id": "words"}, packed)):
        if len(nodes) != 1:
            report.fault("index.html " + kind, len(nodes), "one embedded " + kind)
            continue
        node = nodes[0]
        report.same("index.html " + kind + " attributes", node.attrs, attrs)
        if node.ancestor("template") or "".join(node.strings()) != expected:
            report.fault("index.html " + kind, "missing or different content", "current " + kind)
    bodies = doc.tags["body"]
    body = bodies[0].elements() if len(bodies) == 1 else []
    if body != doc.tags["main"] + code + data + vocabulary:
        report.fault("index.html script order", [s.attrs.get("id", s.tag) for s in body],
                     "main, script, view, words")
    if len(data) == 1:
        script = "".join(data[0].strings())
        if "<" in script:
            report.fault("index.html data escaping", "<", r"\u003c")
        return script


def worker_init(cat, words):
    global worker_catalogue, worker_words
    worker_catalogue, worker_words = cat, words


def inspect_state(job):
    state, data = job
    report = Report(buffered=True)
    report.state = state
    # Each tree is private to this draw. Break parent cycles directly to
    # avoid repeatedly scanning the entire input during large details draws.
    enabled = gc.isenabled()
    gc.disable()
    try:
        html = json.loads(data)
        if isinstance(html, dict):
            href = html["hash"]
            if not same_address(href or "#", state, worker_catalogue):
                report.fault("switch address " + html["action"], href, fragment(state, worker_catalogue))
            html = html["html"]
        if isinstance(html, list):
            href, got, html = html
            check_reader(report, worker_catalogue, href, got)
        doc = Document(html)
        controls(report, doc, worker_catalogue, worker_words)
        Grid(report, worker_catalogue, worker_words).check(doc)
        for group in doc.tags.values():
            for node in group:
                node.parent = None
    finally:
        if enabled:
            gc.enable()
    report.asked['interactions'].add(signature(state))
    return report


PORTION_SIZE = 48
PORTION_SECONDS = 120
INSPECT_SECONDS = 120
RUN_SECONDS = 3600


PROGRESS = False


def tell(line):
    """Send progress to stderr in a terminal or with --progress. Keep the fault report on stdout for make.py."""
    if PROGRESS or sys.stderr.isatty():
        print(line, file=sys.stderr, flush=True)


def retry(label, operation):
    for attempt in range(2):
        try:
            return operation()
        except TimeoutError as exc:
            # The outer alarm is not a fresh per-process deadline.
            raise RuntimeError(f"{label}: {exc}") from exc
        except (OSError, RuntimeError, subprocess.SubprocessError, ValueError) as exc:
            reason = (f"after {exc.timeout}s" if isinstance(exc, subprocess.TimeoutExpired)
                      else str(exc)[-1200:])
            detail = f"{label}: {type(exc).__name__} {reason}"
            if attempt:
                raise RuntimeError(detail) from exc
            tell(detail + " (retrying)")


@contextlib.contextmanager
def deadline(seconds, label):
    # Keep the outer deadline running while a serial inspection is timed.
    def expired(*_):
        raise TimeoutError(label + " time limit")
    old = signal.getsignal(signal.SIGALRM)
    remaining = signal.getitimer(signal.ITIMER_REAL)[0]
    if remaining and remaining <= seconds:
        yield
        return
    start = time.monotonic()
    signal.signal(signal.SIGALRM, expired)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, old)
        if remaining:
            signal.setitimer(signal.ITIMER_REAL, max(.001, remaining - (time.monotonic()-start)))


def draw_portion(page, cat, words, portion, cases, prefix, script, main):
    # Even a page with no selections has a plain address.
    states = [arg for _, arg in portion] or [{}]
    with tempfile.TemporaryFile() as output:
        run_node(page, cat.source, words, states, cases, output, prefix, script, main)
        lines = output.readlines()
    if len(lines) != len(states)+1:
        raise RuntimeError(f"received {len(lines)} frames, expected {len(states)+1}")
    return lines[:-1], json.loads(lines[-1])


def portion_init(progress, page, cat, words, *rest):
    global PROGRESS, worker_draw
    PROGRESS, worker_draw = progress, (page, cat, words, *rest)
    worker_init(cat, words)


def portion(job):
    """Draw some tables and inspect them in the same process: together they are too large to send from one to another."""
    label, start, work, browser, cases = job
    page, cat, words, prefix, script, main = worker_draw
    tell(label)
    lines, answers = retry(label, lambda: draw_portion(page, cat, words, work + browser, cases, prefix, script, main))
    reports = []
    for i, ((state, _), data) in enumerate(zip(work, lines), start+1):
        try:
            with deadline(INSPECT_SECONDS, "inspection"):
                reports.append(inspect_state((state, data)))
        except TimeoutError as exc:
            raise RuntimeError(f"inspection timed out at draw {i} {short(state)}") from exc
        except Exception as exc:
            raise RuntimeError(f"inspection failed at draw {i} {short(state)}: {exc}") from exc
    seen = [(inspect_state((state, data)), Document(json.loads(data)).root.text())
            for (state, _), data in zip(browser, lines[len(work):])]
    return None if start else lines[0], reports, seen, answers if cases else None


def portions(pool, work, browser, sample, kind):
    """What portion() found, in the order of the work. Even a page with no work is drawn once."""
    total = len(work) + len(browser)
    jobs = []
    for start in range(0, total or 1, PORTION_SIZE):
        end = min(start + PORTION_SIZE, total)
        label = f"Node portion {start//PORTION_SIZE+1}, {kind} {start+1}-{end} of {total}"
        jobs.append((label, start, work[start:end], browser[max(0, start-len(work)):max(0, end-len(work))],
                     sample if end == total else []))
    return (pool.map if pool else map)(portion, jobs)


def execute(args, report, cat, words, work, sample, browser, script, main):
    # Serialise the large, immutable input only once for all Node processes.
    prefix = json.dumps(dict(view=cat.source, words=words), separators=(",", ":")).encode()[:-1]
    setup = PROGRESS, args.page, cat, words, prefix, script, main
    portion_init(*setup)
    texts = []
    with (ProcessPoolExecutor(args.jobs, initializer=portion_init, initargs=setup)
          if args.jobs > 1 else contextlib.nullcontext()) as pool:
        try:
            for first, reports, seen, answers in portions(pool, work, [(s, s) for s in browser], sample, "draws"):
                if first is not None:
                    check_main(report, main, json.loads(first), cat)
                for result in reports:
                    report.merge(result)
                for reference, text in seen:
                    report.merge(reference)
                    texts.append((text, reference.asked["numbers"], reference.asked["marks"]))
                if answers is not None:
                    addresses(report, sample, answers, cat)
            # Each link selects an earlier machine with no onward notice.
            if links := [(state, href) for href, state in report.destinations.items()]:
                for _, reports, _, _ in portions(pool, links, [], [], "links"):
                    for result in reports:
                        report.merge(result)
        except BaseException:
            if pool:
                pool.shutdown(cancel_futures=True)
            raise
    return texts


def page_data(args, report):
    index = args.dist / "index.html"
    doc = PageSource(index.read_bytes().decode())
    raw = (args.dist / "view.json").read_bytes()
    view = json.loads(raw)
    words = json.loads((args.page / "words.json").read_bytes())
    policy(report, doc)
    script = assets(report, doc, args.page, words, not view.get("orders"))
    if script is None:
        return
    try:
        obj = unfold(script, view)
    except ValueError as error:
        report.fault("index.html data", error, "folded data from view.json")
        return
    before = report.count
    check_data(report, obj, view)
    if report.count != before:
        return
    # Keep the digits written in the file even when two speeds map to one JS number.
    cat = Catalogue(view, None if view.get("orders") else json.loads(raw, parse_float=Decimal)["numbers"])
    del raw
    for row in view["rows"]:
        clock = cat.clock_field([row])
        flags = {k: row[k] for k in ("first_text", "mixed_clocks") if k in row}
        for path, got, want in differences(flags, {clock: True} if clock else {}):
            report.fault(path[0], got, want, row)
    if not cat.orders:
        plain_claims(report, cat)
    report.lines = len(view["rows"]) if cat.table_modes else 0
    return index, cat, words, script, doc.main


def check(args, report):
    data = page_data(args, report)
    if not data:
        return
    index, cat, words, script, main = data
    required = census(cat, words)
    required["interactions"].update(map(signature, interaction_states(cat)))
    work = list(jobs(cat))
    total = sum(max(1, len(groups)) * max(1, len(options["compare"]))
                for options, groups in (cat.options(axes, v) for axes in cat.selections for v in cat.modes))
    sample = list(address_cases(cat))
    browser = list(browser_states(cat)) if cat.selections and args.browser else []
    texts = execute(args, report, cat, words, work, sample, browser, script, main)
    if browser:
        with tempfile.TemporaryDirectory() as folder:
            probe = Path(folder) / index.name
            probe.write_bytes(index.read_bytes() + PROBE.encode())
            calls = [(i, None, "?key=1" if i == 6 else "") for i in range(7)]
            for width in (1400, 768, 741, 740, 390, 375):
                calls.extend((i, width, "") for i in [0, 4, *range(7, len(browser))])
            for n, (i, width, query) in enumerate(calls, 1):
                label = f"browser portion {n}/{len(calls)} width {width}, {short(browser[i])}"
                def visit():
                    compare_browser(report, args.browser, probe if query or width else index,
                                    browser[i], cat, words, texts[i], time.monotonic()+PORTION_SECONDS,
                                    query, width, args.least if i == 0 else 0)
                retry(label, visit)
            # Start each click on a fresh page so a previous click cannot open its target.
            change = Path(folder) / "change.html"
            for i, state, line in change_targets(cat):
                change.write_bytes(index.read_bytes() + f"<script>{change_click(i)}</script>".encode())
                retry(f"browser change {i}", lambda: compare_browser(
                    report, args.browser, change, state, cat, words, None,
                    time.monotonic()+PORTION_SECONDS, clicked=(i, line)))
    distinct = len({tuple(s[k] for k in CHOICES) for s, _ in work})
    print(f"{len(work)} states drawn, {distinct} of {total} selections before sort, folds, search and details. "
          f"{len(report.destinations)} not-yet links followed. "
          + coverage(report, required))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dist", type=Path, required=True)
    parser.add_argument("--page", type=Path, default=Path(__file__).resolve().parent)
    parser.add_argument("--jobs", "-j", type=int, choices=range(1, 5), default=1)
    parser.add_argument("--browser", metavar="PROGRAM")
    parser.add_argument("--least", type=int, default=0, metavar="N")
    parser.add_argument("--progress", action="store_true", help="say on stderr how far the check is, also outside a terminal")
    parser.add_argument("--findings", action="store_true", help="return the complete private check results as JSON")
    args = parser.parse_args()
    if args.least and not args.browser:
        parser.error("--least needs --browser")
    global PROGRESS
    PROGRESS = args.progress
    report = Report(buffered=True)
    try:
        with deadline(RUN_SECONDS, "whole check"):
            check(args, report)
        if report.lines and not report.places:
            report.fault("places compared", 0, "at least one")
        status = int(bool(report.count))
    except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError,
            RuntimeError, StopIteration, subprocess.SubprocessError, ArithmeticError) as exc:
        report.fault("could not check", f"{type(exc).__name__} {exc}", "readable inputs and working page")
        status = 2
    if args.findings and status != 2:
        print(json.dumps(dict(ran=True, findings=report.findings)))
        return 0
    report.flush()
    print(f"{report.count} faults")
    print(f"{report.places} places compared")
    return status


if __name__ == "__main__":
    sys.exit(main())

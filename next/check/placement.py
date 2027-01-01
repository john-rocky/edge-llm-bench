"""Audit the changes allowed between the checked table and publication: places of words, labels of widths, short names."""
from collections import defaultdict
from copy import deepcopy
from itertools import zip_longest
import re

from .column import entries
from .evidence import LABELLED

TOKEN = re.compile(r"(\*|\{runtime\})")
MISSING = object()
# JSON holds no tuple, so whatever stands in the place of this one is a fault.
NO_LABEL = ("a file label for the result identified by the width warning",)


def word_rules(lines, runtimes):
    names = "|".join(re.escape(rt["label"]) for rt in runtimes)
    patterns = {"*": "(.*?)", "{runtime}": "(" + names + ")" if names else "(?!)"}
    for line in lines:
        parts = TOKEN.split(line["text"])
        pattern = "".join(patterns.get(part, re.escape(part)) for part in parts)
        yield re.compile(pattern, re.DOTALL), parts[1::2], line


def placed_word(rules, view, word):
    text = word if isinstance(word,str) else word["text"]
    for pattern, tokens, line in rules:
        if "views" in line and view not in line["views"]:
            continue
        match = pattern.fullmatch(text)
        if not match:
            continue
        place = line.get("place")
        if place not in ("head", "details"):
            break
        result = {"text":text} if isinstance(word,str) else dict(word)
        result[place] = True
        if place == "head" and line.get("letter") is True:
            result["letter"] = True
        if place == "head" and "short" in line:
            first = {}
            for token, value in zip(tokens, match.groups()):
                first.setdefault(token, value)
            result["short"] = TOKEN.sub(lambda m:first.get(m[0],m[0]), line["short"])
        return result
    return word


def spoken_of(text, own, runtimes):
    """Find the runtime named by a width warning, defaulting to the cell's runtime. Return None for other text."""
    if text == LABELLED:
        return own
    if text.endswith(": " + LABELLED):
        name = text.removesuffix(": " + LABELLED)
        return next((rt["id"] for rt in runtimes if rt["label"] == name), None)


def shown_labels(word, cell, view, numbers):
    """Collect distinct file labels for the warning's measure or, if unspecified, for all displayed measures in show order."""
    shown = cell.get("show", {}).get(view, {})
    ids = [shown.get(word["measure"])] if "measure" in word else shown.values()
    labels = [text for i in ids for text in numbers.get(str(i), {}).get("labels", ()) if text]
    return list(dict.fromkeys(labels)) or NO_LABEL


def with_labels(word, own, cells, view, table):
    """Attach file labels only to warnings about bit widths inferred from labels."""
    result = {"text":word} if isinstance(word,str) else {k:v for k,v in word.items() if k != "labels"}
    rt = spoken_of(result["text"], own, table["runtimes"])
    if rt is None:
        return word if isinstance(word,str) else result
    result["labels"] = shown_labels(result, cells.get(rt, {}), view, table.get("numbers", {}))
    return result


def release_name(number, lines):
    if "label" in number:
        return number["label"]
    release = number["release"]
    for line in lines:
        if line["runtime"] != number["runtime"] or line.get("program",number.get("program")) != number.get("program"):
            continue
        before, star, after = line["release"].partition("*")
        if not star:
            if release == before:
                return line["label"]
        elif (release.startswith(before) and release.endswith(after)
              and len(release) >= len(before) + len(after)):
            return line["label"].replace("*", release[len(before):len(release)-len(after)])


def build(number):
    return (number.get("settings") or {}).get("build")


def disambiguate(group):
    # Falling back to a release can collide with another release's short name.
    while True:
        printed = defaultdict(list)
        for n in group:
            printed[n.get("label", n["release"])].append(n)
        conflicts = [ns for ns in printed.values()
                     if len({(n["release"], build(n)) for n in ns}) > 1]
        if not any("label" in n for ns in conflicts for n in ns):
            break
        for ns in conflicts:
            for n in ns:
                n.pop("label", None)
    for ns in conflicts:
        for n in ns:
            if build(n) is not None:
                n["label"] = f"{n['release']} {build(n)}"


def label_releases(numbers, names, groups):
    for n in numbers:
        name = release_name(n,names)
        if name is not None:
            n["label"] = name
    for group in groups:
        disambiguate(group)


def expected_table(seen, lists):
    expected = deepcopy(seen)
    notes = [{k:n[k] for k in ("title","text","link","table") if k in n}
             for n in entries("notes", lists.get("notes", {}))]
    links = lists.get("options", {}).get("links", {}).get("value")
    for field, value in (("notes", notes), ("links", links)):
        if value:
            expected[field] = value
        else:
            expected.pop(field, None)
    rules = list(word_rules(entries("words", lists.get("words", {})), seen["runtimes"]))
    names = list(entries("short_names", lists.get("short_names", {})))
    numbers = expected.get("numbers", {})
    groups = defaultdict(list)
    for row in expected["rows"]:
        for rt,cell in row["cells"].items():
            group = groups[row["machine"],rt]
            group.extend(numbers[str(i)] for i in cell.get("all", ()))
            for by_view in (cell.get("beside", {}), *cell.get("beside_in", {}).values()):
                for view, words in by_view.items():
                    by_view[view] = [with_labels(placed_word(rules,view,w),rt,row["cells"],view,expected)
                                     for w in words]
    label_releases(numbers.values(), names, groups.values())
    return expected


def can_hold(word, cell, view, measures):
    """Can `holds` of a word be so? It names some of the measures that the cell shows in this view, in the order of the list; a word on one measure names that one."""
    shown = cell.get("show", {}).get(view, {})
    could = [word["measure"]] if "measure" in word else [m for m in measures if m in shown]
    holds = word["holds"]
    return isinstance(holds,list) and bool(holds) and "details" not in word and holds == [m for m in could if m in holds]


def allow_holds(expected, written):
    """`holds`, the measures for which a word keeps an order open, is written with the placing, and the page's own check works it out again.
    Here it is taken over where it has a form that it can have; everywhere else it stays a departure."""
    measures = [m["id"] for m in expected.get("measures", ())]
    for i,row in enumerate(expected["rows"]):
        for rt,cell in row["cells"].items():
            places = [(("beside",),cell.get("beside", {})), *((("beside_in",by),views) for by,views in cell.get("beside_in", {}).items())]
            for path, by_view in places:
                for view, words in by_view.items():
                    laid = at(written,("rows",i,"cells",rt,*path,view))
                    for k,(word,got) in enumerate(zip(words,laid if isinstance(laid,list) else ())):
                        if isinstance(got,dict) and "holds" in got and can_hold(got,cell,view,measures):
                            words[k] = dict({"text":word} if isinstance(word,str) else word, holds=got["holds"])


def differences(want, got, path=()):
    """Preserve list positions and distinguish true from 1, missing from null."""
    if type(got) is not type(want):
        yield path, want, got
    elif isinstance(want,dict):
        for k in want:
            yield from differences(want[k],got.get(k,MISSING),path+(k,))
        for k in sorted(got.keys() - want.keys()):
            yield path+(k,), MISSING, got[k]
    elif isinstance(want,list):
        for i,(left,right) in enumerate(zip_longest(want,got,fillvalue=MISSING)):
            yield from differences(left,right,path+(i,))
    elif want != got:
        yield path, want, got


def at(table, path):
    try:
        for key in path:
            table = table[key]
        return table
    except (KeyError, IndexError, TypeError):
        return MISSING


def coordinates(expected, written, path):
    if len(path) >= 2 and path[0] == "numbers":
        i = int(path[1])
        for row in expected["rows"]:
            for rt,cell in row["cells"].items():
                if i in cell.get("all", ()):
                    modes = [v for v,picks in cell.get("show", {}).items() if i in picks.values()]
                    return dict(row=row["id"], number=i, views=modes, runtimes=[rt])
        return dict(number=i)
    if path and path[0] in ("totals","list"):
        return dict(of=path[0], views=list(path[1:2]))
    if len(path) < 2 or path[0] != "rows":
        return {}
    if len(path) < 4 or path[2] != "cells":
        row = at(expected,path[:2])
        if row is MISSING:
            row = at(written,path[:2])
        if isinstance(row, dict):
            return dict(row=row["id"], views=list(path[3:4]) if path[2:3] == ("coverage",) else [])

        return {}
    row = expected["rows"][path[1]]
    view = measure = None
    if len(path) > 4:
        field = path[4]
        if field == "history":
            view = "newest"
            added = at(written, path)
            for i in added if isinstance(added, list) else [added]:
                if type(i) is int and str(i) not in expected["numbers"]:
                    return dict(number=i, row=row["id"], runtimes=[path[3]], location="history")
        offset = 6 if field in ("beside_in","best_in") else 5
        if field in ("beside","beside_in","show","best","best_in","why") and len(path) > offset:
            view = path[offset]
            if field in ("beside","beside_in") and len(path) > offset+1:
                entry_path = path[:offset+2]
                word = at(expected,entry_path)
                if word is MISSING:
                    word = at(written,entry_path)
                if isinstance(word,dict):
                    measure = word.get("measure")
    return dict(row=row["id"], runtime=path[3], view=view, measure=measure,
                runtimes=[path[3]], views=[view] if view else [])


def display(value):
    return "missing" if value is MISSING else repr(value)


def placed(seen, written, lists):
    """Report each departure from the expected places of words, labels of widths and release labels."""
    expected = expected_table(seen,lists)
    allow_holds(expected,written)
    faults = []
    for path, want, got in differences(expected,written):
        where = ".".join(map(str,path)) or "table"
        text = f"{where} shows {display(got)}, expected {display(want)}"
        faults.append(dict(text=text, **coordinates(expected,written,path)))
    return faults

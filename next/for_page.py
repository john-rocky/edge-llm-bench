"""Add contract 3's display fields to an already chosen table (`add`), and say how the page writes what stands there (`place`).

`add` runs before the check, which compares what it writes. `place` runs after it and hands on a copy: the check looks for
every word and every name where the choice laid it.
"""

from collections import defaultdict
from datetime import date, timedelta
from functools import lru_cache
from itertools import combinations, product
import re
from urllib.parse import quote
from copy import deepcopy
from importlib import import_module

scoring = import_module((__package__ + "." if __package__ else "") + "scoring")

selection = import_module((__package__ + "." if __package__ else "") + "selection")
fields = import_module((__package__ + "." if __package__ else "") + "fields")
standard = import_module((__package__ + "." if __package__ else "") + "standard")


# A person's own folder: /Users/ada, /home/ada, C:\Users\ada, also through /mnt/c. At the start of an argument the name can hold a blank.
_OWN = re.compile(r"""(?:^|(?<==))(?:(?:[A-Za-z]:|/mnt/[a-z])?/(?:Users|home)/[^/\\]+(?=/)|[A-Za-z]:\\Users\\[^\\]+(?=\\))""")
_INSIDE = re.compile(r"""(?<![\w.~-])(?:(?:[A-Za-z]:|/mnt/[a-z])?/(?:Users|home)/[^/\\\s"']+|[A-Za-z]:\\Users\\[^\\\s"']+)(?=[/\\\s"']|$)""")


# The checkout of this program, whatever its folder is called, is where its commands start. A Mac's folder for passing files has a name of its own on every computer.
_HERE = re.compile(r"""~[/\\](?:[^\s"'/\\]+[/\\])*?edge-llm-bench(?:-[\w.-]*)?(?:([/\\])|(?=[\s"']|$))""")
_PASSING = re.compile(r"(?:/private)?/var/folders/[^/\s\"']+/[^/\s\"']+/T(?=[/\s\"']|$)")


DIGITS = [[99.95, 0], [9.995, 1], [0, 2]]          # from this size on so many decimals


# Mask user names in home directories, removable drive paths and nested home directories.
_TYPED = re.compile(r"""^(?:(?:[A-Za-z]:|/mnt/[a-z])?(?:/[^/\\]+)*?/(?i:users|home|media)/[^/\\]+(?=/|$)|[A-Za-z]:\\(?i:users)\\[^\\]+(?=\\|$))""")


def folder(text):
    """Replace the user directory in a records folder argument with ~."""
    return at_home(_TYPED.sub("~", text))


def at_home(text):
    """Replace user directories in a path or command with ~."""
    return _INSIDE.sub("~", _OWN.sub("~", text))


def _anywhere(text):
    """A command without the folders of the one computer that it ran on."""
    return _PASSING.sub("$TMPDIR", _HERE.sub(lambda found: "" if found[1] else ".", _INSIDE.sub("~", text)))


def _command(given):
    """The command as one text to copy. An old record has one already: only the folders of its computer are taken out."""
    if isinstance(given, str):
        return _anywhere(given)
    said = []
    for argument in map(str, given):
        argument = _anywhere(at_home(argument))
        if not argument or re.search(r'[\s"]', argument):
            argument = '"' + re.sub(r"\r\n?|\n", r"\\n", argument.replace('"', '\\"')) + '"'
        said.append(argument)
    return " ".join(said)


def _history(cell, numbers, *, memory=False):
    """The releases before the cell's own number: the one that gives the whole time, else the memory. A cell of a runtime with two programs may show the other one's number for the rest."""
    newest = cell.get("show", {}).get("newest", {})
    own = [newest[m] for m in (fields.TOTAL, *fields.POOLED) if m in newest]
    first = next(iter(own or newest.values()), None)
    if first is None:
        return []
    shown = numbers[str(first)]
    if shown["order"] is None:
        return []

    # 'all' already orders releases and breaks ties within a release by recency.
    releases = {}
    for i in cell.get("all") or ():
        n = numbers[str(i)]
        if (n.get("history_rep") and n["order"] is not None and selection.same_variant(n, shown)
                and (memory or not fields.pause_differs(n, shown))):
            releases.setdefault(n["release"], []).append(i)
    history = []
    for candidates in sorted(releases.values(), key=lambda ids: numbers[str(ids[0])]["order"], reverse=True):
        history.append(first if first in candidates else candidates[0])
        if len(history) == 6:
            break
    return history


def _groups(pairs, numbers):
    """The pairs of a row by view and by their two runtimes, measure by measure."""
    # Only the shown pair can establish eligibility. Hidden challenges are directional.
    groups = defaultdict(lambda: defaultdict(list))
    for p in pairs:
        both = frozenset(numbers[str(p[side])]["runtime"] for side in ("a", "b"))
        groups[p["view"], both][p["measure"]].append(p)
    return groups


def _ordered(groups, v, a, b, measures):
    group = groups.get((v, frozenset((a, b))), {})
    return {m: group[m] for m in measures if m in group}


def _right_answers(own, batch, numbers, runtimes):
    """The right answers of a marked number beside those of the best other one of these pairs, None where that has not clearly more of them."""
    sides = {i: numbers[str(i)] for p in batch for i in (p["a"], p["b"])}
    told = {str(i): {"id": i, "runtime": n["runtime"], "answers": n.get("answers")} for i, n in sides.items()}
    return scoring.right_answers(told[str(own)], batch, told, {r: {"label": label} for r, label in runtimes.items()})


def _best_in(cells, a, b, v, pairs, numbers, runtimes):
    """The marks between two runtimes alone, and beside such a mark the right answers of the other one where they are more: the words of `beside` name the best of all runtimes, which may be a third."""
    choice = f"{a}~{b}"
    for m, batch in pairs.items():
        best = scoring.winners(batch)
        for r in (a, b):
            own = cells.get(r, {}).get("show", {}).get(v, {}).get(m)
            if own in best:
                cells[r].setdefault("best_in", {}).setdefault(choice, {}).setdefault(v, []).append(m)
                said = _right_answers(own, batch, numbers, runtimes)
                if said and not any(isinstance(entry, dict) and (entry["text"], entry.get("measure")) == (said, m) for entry in cells[r].get("beside", {}).get(v, ())):
                    cells[r].setdefault("beside_in", {}).setdefault(choice, {}).setdefault(v, []).append({"text": said, "measure": m})


def _rival(own, pairs, value, high):
    """The number that the best mark of `own` is judged against: the best one that it is compared with, stronger ones that the view hides included.
    None where it is compared with no shown one, or where a shown one that it is not compared with is better still. With it the pairs that keep it back."""
    shown, hidden, refused = [], [], []
    for p in pairs:
        if own in (p["a"], p["b"]):
            other = p["a"] if p["b"] == own else p["b"]
            if scoring.compared(p):
                (hidden if p.get("strongest") else shown).append(other)
            elif not p.get("strongest"):
                refused.append((other, p))
    if not shown:
        return None, [p for _, p in refused]
    sign = 1 if high else -1
    best = max(shown + hidden, key=lambda i: sign * value(i))
    ahead = [p for i, p in refused if sign * value(i) > sign * value(best)]
    return None if ahead else best, ahead


def _gap(row, groups, view, measures, runtimes):
    """How far the first runtime of each line of Compare stands ahead of its rival, or behind it (below 0), in percent of the rival's speed or of the own time;
    and where two shown numbers may not be compared, so that there is no distance: why not, pair by pair."""
    numbers, gap, refused = view["numbers"], {}, {}
    high = {m["id"]: m["better"] == "high" for m in view["measures"] if m["id"] in measures}
    for line in view["compares"]:
        first, *others = line.get("runtimes") or [r["id"] for r in view["runtimes"]]
        for v, picks in row["cells"].get(first, {}).get("show", {}).items():
            for m, own in picks.items():
                if m not in high:
                    continue
                value = lambda i: numbers[str(i)]["values"][m]["v"]
                batch = [p for r in others for p in groups.get((v, frozenset((first, r))), {}).get(m, ())]
                to, kept = _rival(own, batch, value, high[m])
                if kept:
                    sides = lambda p: sorted((numbers[str(p[side])]["runtime"] for side in ("a", "b")), key=list(runtimes).index)
                    said = ["{} and {}: {}".format(*(runtimes[r] for r in sides(p)), p["why"]) for p in kept]
                    refused.setdefault(line["id"], {}).setdefault(v, {})[m] = list(dict.fromkeys(said))
                if to is None or not value(own) or not value(to):
                    continue
                a, b = value(own), value(to)
                percent = (a - b) / b * 100 if high[m] else (b - a) / a * 100
                gap.setdefault(line["id"], {}).setdefault(v, {})[m] = {"pct": float(format(percent, ".7g")), "to": to}
    return {"gap": gap, "refused": refused}


def _sentences(label, pairs, measures, shared):
    reasons = {}
    for pair in pairs:
        for reason in pair["why"].split("; "):
            reasons.setdefault(reason, {})[pair["measure"]] = measures[pair["measure"]]
    for reason, labels in reasons.items():
        suffix = "" if len(labels) == len(shared) else ", " + ", ".join(labels.values())
        yield f"{label}{suffix}: {reason}"


def _compared(pair):
    """Include pairs with a mark decision even when an estimate prevents a ranking."""
    return pair["may"] or pair.get("for_best") is not None


def _shown_open(cells, pairs):
    """The two cells that show these numbers for this measure can differ from those for the next."""
    shown = {(v, m, i): r for r, cell in cells.items() for v, picks in cell.get("show", {}).items() for m, i in picks.items()}
    for p in pairs:
        if "row_b" in p or p.get("strongest") or p["order"] != "open":
            continue
        a, b = (shown.get((p["view"], p["measure"], p[side])) for side in ("a", "b"))
        if a is not None and b is not None and a != b:
            yield p, a, b


def _decorate(row, pairs, view, runtimes, measures):          # measures: those with an order between two runtimes
    cells = row["cells"]
    for field in ("open", "undecided", "gap", "refused"):
        row.pop(field, None)
    for cell in cells.values():
        cell.pop("best_in", None)
        cell.pop("beside_in", None)
        cell.pop("history", None)
        cell.pop("memory_history", None)
        memory = _history(cell, view["numbers"], memory=True)
        if memory:
            history = _history(cell, view["numbers"])
            cell["history"] = history
            if memory != history:
                cell["memory_history"] = memory

    groups = _groups(pairs, view["numbers"])
    if not groups:
        return
    row.update({field: found for field, found in _gap(row, groups, view, measures, runtimes).items() if found})
    decided = _groups((p for p, _, _ in _shown_open(cells, pairs) if _compared(p)), view["numbers"])
    first, *others = runtimes
    for spec in view["views"]:
        v = spec["id"]
        for b in others:
            _best_in(cells, first, b, v, _ordered(groups, v, first, b, measures), view["numbers"], runtimes)
        sentences, undecided = [], []
        picks = {r: cells[r].get("show", {}).get(v) for r in runtimes if r in cells}
        for a, b in combinations((r for r in picks if picks[r]), 2):
            shared = measures.keys() & picks[a].keys() & picks[b].keys()
            ordinary = {m: p for m, batch in _ordered(groups, v, a, b, measures).items() for p in batch if not p.get("strongest") and "row_b" not in p}
            label = f"{runtimes[a]} and {runtimes[b]}"
            sentences.extend(_sentences(label, (p for p in ordinary.values() if not _compared(p)), measures, shared))
            marked = _ordered(decided, v, a, b, measures)
            undecided.extend(_sentences(label, (p for batch in marked.values() for p in batch), measures, shared))
        if sentences:
            row.setdefault("open", {})[v] = sentences
        undecided = [s for s in dict.fromkeys(undecided) if s not in sentences]
        if undecided:
            row.setdefault("undecided", {})[v] = undecided


def _conditions(view, columns):
    """Whether a list names a condition, and the usual one that its lines stand under: only one that this table has."""
    there = {condition["id"] for condition in view.get("conditions", ())}
    for condition in view.get("conditions", ()):
        condition.setdefault("listed", condition["id"] in columns)
        under = columns.get(condition["id"], {}).get("under")
        if under in there:
            condition["under"] = under


def _runtimes(view, runtimes):
    for runtime in view.get("runtimes", ()):
        line = runtimes.get(runtime["id"])
        if line is None:
            runtime["listed"] = False
        elif "counted_apart" in line:
            runtime["counted_apart"] = list(line["counted_apart"])


def _head(view, lists):
    """What the lists say of the whole page: its title, its links, its notes, which conditions and runtimes a list names and which measures have no order between two runtimes."""
    # A group has the measures that this table has, two at least; one with the name of a measure would be two choices in one.
    known = {measure["id"] for measure in view["measures"]}
    together = [{**group, "measures": [m for m in group["measures"] if m in known]} for group in lists.get("together", {}).values() if group["id"] not in known]
    together = [deepcopy(group) for group in together if len(group["measures"]) > 1]
    if together:
        view["together"] = together
    for field in ("title", "legend"):
        value = lists.get("options", {}).get(field, {}).get("value")
        if value:
            view[field] = value
        else:
            view.pop(field, None)
    links = lists.get("options", {}).get("links", {}).get("value")
    if links:
        view["links"] = deepcopy(links)
    else:
        view.pop("links", None)
    notes = [{key: deepcopy(note[key]) for key in ("title", "text", "link", "table") if key in note} for note in lists.get("notes", {}).values()]
    for field, entries in (("notes", notes), ("new_releases", new_releases(view, lists))):
        if entries:
            view[field] = entries
        else:
            view.pop(field, None)
    _conditions(view, lists.get("columns", {}))
    if "runtimes" in lists:
        _runtimes(view, lists["runtimes"])
    for measure in view.get("measures", ()):
        line = lists.get("measures", {}).get(measure["id"], {})
        if "measures" not in lists:          # Use default precision only when the entire measures list is missing.
            measure.setdefault("digits", deepcopy(DIGITS))
        if line.get("between") is False:
            measure["between"] = False
        for field in ("worse", "improved", "first_text", "mixed_clocks"):
            if field in line:
                measure[field] = deepcopy(line[field])
            else:
                measure.pop(field, None)


def _machines(view, lists):
    """Link each older machine to its latest successor with displayed rows."""
    here, listed = {row.get("machine") for row in view.get("rows", ())}, lists.get("machines", {})
    behind = {id_: newer for id_ in listed if (newer := fields.stands_behind(listed, id_, here))}
    for machine in view.get("machines", ()):
        machine.pop("behind", None)
        if machine["id"] in behind:
            machine["behind"] = behind[machine["id"]]
    missing = _not_yet(view) if behind else []
    if missing:
        view["not_yet"] = missing
    else:
        view.pop("not_yet", None)


def _not_yet(view):
    """What the earlier machine shows and the newer one has no number of, in this view or another: presence alone, no value of the other machine is read."""
    stands, measured = defaultdict(set), defaultdict(set)
    for row in view["rows"]:
        table = row["machine"], row["processor"], row["task"]
        for runtime, cell in row["cells"].items():
            modes = [mode for mode, shown in cell.get("show", {}).items() if shown]
            for mode in modes:
                stands[(*table, mode, row["model"])].add(runtime)
            if modes or cell.get("all"):
                measured[(*table, row["model"])].add(runtime)
    modes, models, runtimes, processors, tasks = ([item["id"] for item in view[name]] for name in ("views", "models", "runtimes", "processors", "tasks"))
    places = [(newer["id"], earlier["id"], processor, task) for newer in view["machines"] for earlier in view["machines"] if earlier.get("behind") == newer["id"]
              for processor in processors for task in tasks]
    entries = []
    for newer, earlier, *place in places:
        lacks = lambda mode, model: stands.get((earlier, *place, mode, model), set()) - measured.get((newer, *place, model), set())
        views = {mode: {model: [runtime for runtime in runtimes if runtime in lacks(mode, model)] for model in models if lacks(mode, model)} for mode in modes}
        views = {mode: missing for mode, missing in views.items() if missing}
        if views:
            entries.append({"machine": newer, "processor": place[0], "task": place[1], "at": earlier, "views": views})
    return entries


def _release_places(view, runtimes, today):
    """First days and release orders from all public numbers, including those in Details."""
    programs = {r["id"]: runtimes.get(r["id"], {}).get("counted_apart") or () for r in view["runtimes"]}
    withheld = defaultdict(set)
    for entry in view.get("withheld", ()):
        withheld[entry["row"]].add(entry["view"])
    days, ranked = defaultdict(dict), defaultdict(dict)
    for row in view["rows"]:
        if row["id"] in withheld and len(withheld[row["id"]]) == len(view["views"]):
            continue
        for runtime, cell in row["cells"].items():
            for i in cell.get("all") or ():
                n = view["numbers"][str(i)]
                day = n.get("began") or n["day"]
                if n.get("apart") or day > today:
                    continue
                program = n.get("program") if n.get("program") in programs[runtime] else None
                place = row["machine"], row["processor"], runtime, program
                release, order = n["release"], n.get("order")
                days[place][release] = min(days[place].get(release, day), day)
                if order is not None:
                    ranked[place][release] = max(ranked[place].get(release, order), order)

    for machine, processor, runtime in product(view["machines"], view["processors"], programs):
        for program in (*programs[runtime], None):
            place = machine["id"], processor["id"], runtime, program
            if place in ranked:
                yield place, machine.get("kind"), days[place], ranked[place]


def _regular_move(lists, lines, today, start, kind, place):
    """Find the last change of release, even if a narrower line kept the same release."""
    def on(day):
        return standard.for_place(lists, today=day, kind=kind, lines=lines, **place)

    try:
        line = on(today)
        while line and line.get("since", "") >= start:
            previous = on((date.fromisoformat(line["since"]) - timedelta(days=1)).isoformat())
            if not previous or previous["release"] != line["release"]:
                return line, previous
            line = previous
    except ValueError:
        pass  # The build reports the bad line once, even if it fits several places.
    return None, None


def new_releases(view, lists):
    """Prefer a recent move in the regular runs. Otherwise use the highest release measured here."""
    today = view.get("made", {}).get("at", "")[:10]
    if not today:
        return []
    start = (date.fromisoformat(today) - timedelta(days=6)).isoformat()
    lines = getattr(lists, "standard_lines", None)
    if lines is None:
        lines = tuple(standard.history(lists))
    entries = []
    runtimes = lists.get("runtimes", {})
    for (m, p, runtime, program), kind, first, orders in _release_places(view, runtimes, today):
        entry = dict(machine=m, processor=p, runtime=runtime)
        if program is not None:
            entry["program"] = program
        move, before = _regular_move(lists, lines, today, start, kind, entry)
        if move:
            release = move["release"]
            if release not in orders:
                continue
            entry["regular_since"] = move["since"]
            separate = runtimes.get(runtime, {}).get("counted_apart", ())
            if before and any(n["runtime"] == runtime and n["release"] == before["release"]
                              and (n.get("program") if n.get("program") in separate else None) == program
                              for n in view["numbers"].values()):
                entry["before"] = before["release"]
        else:
            release = max(orders, key=orders.get)
        # A package index says 0.21.0 where the source says v0.21.0. One place in the order is one release, whatever its name.
        since = min(first[r] for r in orders if orders[r] == orders[release])
        if not move and (since < start or min(first.values()) >= since):
            continue
        entries.append(dict(entry, release=release, since=since))
    return entries


def _clocks(row, numbers):
    """Use the prompt readings shown in any view, excluding those only in Details."""
    clocks = {bool(numbers[str(i)].get("first_text")) for cell in row["cells"].values()
              for picks in cell.get("show", {}).values() for m, i in picks.items()
              if m in (fields.FIRST, fields.PROMPT_SPEED)}
    row.pop("first_text", None)
    row.pop("mixed_clocks", None)
    if True in clocks:
        row["first_text" if clocks == {True} else "mixed_clocks"] = True


def add(view, pairs, lists):
    """Enrich view in place and return it. Catalogs include unknown ids in order."""
    view["contract"] = 3
    _head(view, lists)
    _machines(view, lists)
    base = lists.get("options", {}).get("source_base", {}).get("value")
    for entry in [*view["numbers"].values(), *view.get("left_out", ()), *view.get("kept_beside", ())]:
        if base and entry.get("source"):
            path = entry["source"]
            links = lists["options"]["source_base"].get("links")
            if links is None:
                entry["source"] = base.rstrip("/") + "/" + quote(path)
            else:
                entry["source"] = links.get(path, path)
        if entry.get("command"):
            entry["command"] = _command(entry["command"])

    there = {n["runtime"] for n in view["numbers"].values() if not n.get("apart")}          # a number that was set apart is shown in no view: nothing to compare
    runtimes = {r["id"]: r["label"] for r in view.get("runtimes", ())}
    measures = {m["id"]: m["label"] for m in view.get("measures", ()) if m.get("between", True)}
    view["compares"] = [{"id": "all", "label": "All runtimes"}]
    pairs_of = combinations([t for t in runtimes if t in there], 2)          # a table of numbers has no side of its own
    if view.get("orders"):
        first, *others = [*runtimes] or [None]
        pairs_of = [(first, b) for b in others if b in there]
    for a, b in pairs_of:
        view["compares"].append({"id": f"{a}~{b}", "label": f"{runtimes[a]} and {runtimes[b]}",
                                 "runtimes": [a, b]})

    by_row = defaultdict(list)
    for pair in pairs:
        if "row_b" not in pair:
            by_row[pair["row"]].append(pair)
        elif scoring.compared(pair):          # two listed columns that the table compares (its option `across`): the pair counts for both rows
            by_row[pair["row"]].append(pair)
            by_row[pair["row_b"]].append(pair)
    for row in view.get("rows", ()):
        _clocks(row, view["numbers"])
        _decorate(row, by_row[row["id"]], view, runtimes, measures)
    return view


@lru_cache(maxsize=512)
def _pattern(pattern, labels):
    signs = re.split(r"(\*|\{runtime\})", pattern)
    parts = [f"({'|'.join(map(re.escape, labels)) or '(?!)'})" if part == "{runtime}" else "(.*)" if part == "*" else re.escape(part) for part in signs]
    return re.compile("".join(parts), re.DOTALL)


def _meant(pattern, text, labels=()):
    """What the first `*` and the first `{runtime}` of a pattern stand for in this text ("" where it has none), None where the text does not fit. Every `*` is any text, `{runtime}` one of these labels."""
    found = _pattern(pattern, tuple(labels)).fullmatch(text)
    if found is None:
        return None
    signs = re.findall(r"\*|\{runtime\}", pattern)
    return {sign: next((said for part, said in zip(signs, found.groups()) if part == sign), "") for sign in ("*", "{runtime}")}


def _fits(pattern, text):
    """What the first `*` of a pattern stands for in this text, None where the text does not fit."""
    meant = _meant(pattern, text)
    return None if meant is None else meant["*"]


def _listed_name(n, lines):
    """The name of a number's release: its own, else that of the first line that fits, else None. A line with `program` holds for that program of the runtime alone."""
    for line in lines if not n.get("label") else ():
        meant = line["runtime"] == n["runtime"] and line.get("program", n.get("program")) == n.get("program")
        rest = _fits(line["release"], n["release"]) if meant else None
        if rest is not None:
            return line["label"].replace("*", rest)
    return n.get("label")


def _short_names(view, lines):
    """The name that is printed for a release, none where it is printed as it is. Two releases of a runtime on one machine, or two builds of one release, never get one name: a name that
    two of them have is given up, as often as it takes, and builds of one release that then still read alike are told apart by the build."""
    numbers = view["numbers"]
    machine = {str(i): row["machine"] for row in view["rows"] for cell in row["cells"].values() for i in cell.get("all") or ()}
    name = {key: _listed_name(n, lines) for key, n in numbers.items()}
    build = {key: n.get("settings", {}).get("build") for key, n in numbers.items()}

    def alike():
        """The numbers with a printed name that stands for more than one release or build on their machine."""
        meant = defaultdict(set)
        printed = {key: (machine.get(key), n["runtime"], name[key] or n["release"]) for key, n in numbers.items()}
        for key, n in numbers.items():
            meant[printed[key]].add((n["release"], build[key]))
        return [key for key in numbers if len(meant[printed[key]]) > 1]
    same = alike()
    while any(name[key] for key in same):
        name.update(dict.fromkeys(same))
        same = alike()
    name.update({key: f"{numbers[key]['release']} {build[key]}" for key in same if build[key]})
    for key, n in numbers.items():
        n.pop("label", None)
        if name[key]:
            n["label"] = name[key]


def _about(text, labels):
    for label in labels:
        if text.startswith(label + ": "):
            return label, text[len(label) + 2:]
    return None, text


def _reasons(cells, pairs, labels):
    reasons = defaultdict(list)
    for p, a, b in _shown_open(cells, pairs):
        for sentence in p["why"].split("; "):
            named, reason = _about(sentence, labels.values())
            for own, other in ((a, b), (b, a)):
                for comparison in (None, frozenset((a, b))):
                    reasons[own, p["view"], comparison].append((p["measure"], (labels[own], labels[other]), named, reason))
    return reasons


def _held(word, line, subject, measures, reasons):
    """For which measures a word keeps an order open or a mark back. `subject` is the runtime that it speaks of; its name in front of the word is taken off, and `line` is the list's for the rest."""
    if line.get("place") == "details":
        return []
    holds = line.get("holds", ()) if line else "always"          # a caution that nobody has listed is never passed over in silence
    if holds == "always":
        return list(measures)
    held = set()
    for m, both, about, reason in reasons:
        if m not in measures or subject not in both or about not in (None, subject):
            continue
        if reason.startswith(word) or any(_pattern(pattern, (subject,)).match(reason) for pattern in holds):
            held.add(m)
    return [m for m in measures if m in held]


def _first_line(lines, labels):
    """The list of words as a question: the first line that fits a text in a view, and what its signs stand for there."""
    @lru_cache(maxsize=None)
    def first(v, text):
        for line in lines:
            if v in line.get("views", (v,)):
                meant = _meant(line["text"], text, labels)
                if meant is not None:
                    return line, meant
        return {}, {}
    return first


def _placed(entry, v, first, held):
    """An entry as the list places it. `held` says for which measures its text keeps something back; None where nobody asks."""
    word = {"text": entry} if isinstance(entry, str) else entry.copy()
    line, meant = first(v, word["text"])
    if line.get("place") in ("head", "details"):
        word[line["place"]] = True
        if line["place"] == "head":
            if line.get("letter") is True:
                word["letter"] = True
            if line.get("short"):
                word["short"] = re.sub(r"\*|\{runtime\}", lambda sign: meant[sign[0]], line["short"])
    word.pop("holds", None)
    holds = held(word) if held and line.get("place") != "details" else ()
    if holds:
        word["holds"] = holds
    return entry if isinstance(entry, str) and len(word) == 1 else word


def _labels(view, cell, v, word):
    """Collect the file labels for the result named in a width warning, across all displayed measures if no measure is specified."""
    shown = cell.get("show", {}).get(v, {})
    numbers = [view["numbers"][str(i)] for m, i in shown.items() if word.get("measure") in (None, m)]
    return list(dict.fromkeys(label for n in numbers for label in n.get("labels", ())))


def place(view, lists, pairs=None):
    """Place the words in a copy. Only a caller with the pairs asks which measures they hold back."""
    view = deepcopy(view)
    labels = {rt["id"]: rt["label"] for rt in view["runtimes"]}
    measures = dict.fromkeys(m["id"] for m in view.get("measures", ()))
    first = _first_line(list(lists.get("words", {}).values()), tuple(labels.values()))
    _short_names(view, list(lists.get("short_names", {}).values()))
    by_row = defaultdict(list)
    for p in pairs or ():
        by_row[p["row"]].append(p)
    for row in view["rows"]:
        reasons = _reasons(row["cells"], by_row[row["id"]], labels) if pairs is not None else {}
        for runtime, cell in row["cells"].items():
            for choice, by_view in [(None, cell.get("beside", {})), *cell.get("beside_in", {}).items()]:
                comparison = frozenset(choice.split("~")) if choice else None
                for v, entries in by_view.items():
                    shown = cell.get("show", {}).get(v, {})
                    here = reasons.get((runtime, v, comparison), ())

                    def held(word):
                        named, rest = _about(word["text"], labels.values())
                        scope = [word["measure"]] if "measure" in word else [m for m in measures if m in shown]
                        return _held(rest, first(v, rest)[0], named or labels[runtime], scope, here)
                    by_view[v] = [_placed(entry, v, first, held if pairs is not None else None) for entry in entries]
                    for i, entry in enumerate(by_view[v]):
                        word = {"text": entry} if isinstance(entry, str) else entry
                        named, rest = _about(word["text"], labels.values())
                        if rest == fields.TOLD_WIDTH:
                            who = next(r for r, label in labels.items() if label == named) if named else runtime
                            by_view[v][i] = dict(word, labels=_labels(view, row["cells"].get(who, {}), v, word))
    return view

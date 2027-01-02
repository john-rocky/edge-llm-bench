"""Project full-precision selections onto the page and format its warnings."""
from decimal import Decimal, ROUND_HALF_UP, localcontext
from functools import lru_cache
from fractions import Fraction
from math import floor, isfinite
from importlib import import_module
import re

F = import_module((__package__ + "." if __package__ else "") + "fields")
measurements = import_module((__package__ + "." if __package__ else "") + "measurements")
read_lists = import_module((__package__ + "." if __package__ else "") + "read_lists")
PACKAGE = 7.5


@lru_cache(maxsize=4096)
def rounded(value):
    if type(value) not in (float, int) or (type(value) is int and value < 10**7):
        return value
    result = float(format(value, ".7g"))
    if not isfinite(result):
        result = 1.797693e308
    return int(result) if result.is_integer() and abs(result) < 1e16 else result


def labels_of(lists):
    """The short names of the releases. The text of a line can hold the build as well, which a number has among its settings."""
    return {(rt, *read_lists.release_of(lists, rt, text)): line["label"]
            for (rt, text), line in lists.get("releases", {}).items() if line.get("label")}


def label_of(n, names):
    return names.get((n["runtime"], read_lists.release_text(n["release"]), (n["settings"] or {}).get("build")))


def display(n, names):
    label = label_of(n, names)
    hidden = ("history_rep", "required", "first_id", "known", "id", "condition", "machine", "processor",
              "model", "task", "start", "order", "complete", "told", "counted_by", "apart", "ran_on", "asked", "uncompared", "alone")
    result = {k: v for k, v in n.items() if k not in hidden and v not in (None, {}, [], "")}
    if n["words"]: result["words"] = [word for _, word in n["words"]]
    result["order"] = n["order"]
    result["release"] = n["release"] or "not told"
    known = {k: origin for k, origin in n["known"].items() if origin == "name"}
    if known:
        result["known"] = known
    if label:
        result["label"] = label
    result["file"] = {k: v for k, v in n["file"].items()
                      if k not in ("bytes", "repository", "revision", "path") and v not in (None, "", [], {}) and (k != "public" or v is False)}
    result["values"] = {}
    for m, fields in n["values"].items():
        value = dict(v=rounded(fields["v"]), low=rounded(fields["low"]), high=rounded(fields["high"]))
        for count in ("runs", "passes"):
            if fields[count] != n[count]:
                value[count] = fields[count]
        if fields["how"] != "timed":
            value["how"] = fields["how"]
        if fields.get("made"):
            value["made"] = True
        if "order" in fields:
            value["order"] = {k: rounded(x) for k, x in fields["order"].items()}
        result["values"][m] = value
    return result


def told_of(n):
    """What a table that compares nothing says of a number by itself, though its records tell it only for a comparison."""
    facts = n["told"]["facts"]
    return [word for fact, word in (("circles", F.CIRCLES), ("garbled", F.GARBLED)) if facts.get(fact)]


def uncoloured(n, asides):
    """Why a reply speed has no colour. A broken reply rules it out too, whether the answers were checked or not. A count that could not be compared yet is no check."""
    speed = n["values"].get(F.SPEED)
    if not speed:
        return []
    spoiled = any(w.get("spoiled") for w in asides)
    why = dict(answers=n["checked"] is False or spoiled, unchecked=n["checked"] is None or n["checked"] and n["uncompared"],
               passes=measurements.warning(speed, n["required"]), estimate=speed["how"] == "estimate")
    return [reason for reason, holds in why.items() if holds]


def catalogs(view):
    """The lines of the lists that the page reads, before for_page.add writes its own fields into them."""
    keep = ("id", "label", "about", "link", "kind", "listed", "better", "digits", "unit", "between", "under")
    for name in ("machines", "processors", "tasks", "models", "conditions", "runtimes", "measures"):
        view[name] = [{k: line[k] for k in keep if k in line and line[k] not in ("", None)}
                      for line in view[name]]


def widths(rows, pairs):
    """Report the percentage needed to win a mark once per table and measure, only if all pairs agree."""
    places, asked = {row["id"]: {k: row[k] for k in ("machine", "processor", "task")} for row in rows}, {}
    for p in pairs:
        place = places[p["row"]]
        asked.setdefault((*place.values(), p["measure"]), (place, set()))[1].add(p.get("width"))
    return [dict(place, measure=key[-1], percent=found.pop()) for key, (place, found) in asked.items() if len(found) == 1 and None not in found]


def page(view, names):
    view["numbers"] = {i: display(n, names) for i, n in view["numbers"].items()}
    for row in view["rows"]:
        for cell in row["cells"].values():
            reasons = cell["why"]
            said = list(reasons.values())
            if len(said) == len(view["views"]) > 1 and all(reason == said[0] for reason in said):
                cell["why"] = {"*": said[0]}
            for k in ("beside", "show", "best", "why"):
                cell[k] = {v: values for v, values in cell[k].items() if values}
                if not cell[k]:
                    del cell[k]
    return view


def absent(chosen, measures, late=(), withheld=()):
    """Why a cell shows nothing of these measures: one sentence, or one for each where they differ. late: those that were timed in the older way that day. withheld: the lines that took a time away."""
    reasons = {m: F.NOT_PART for m in measures if m not in chosen}
    ran_on = next((n["ran_on"] for n in chosen.values() if n["ran_on"]), None)
    if ran_on and F.TOTAL in reasons:
        reasons[F.TOTAL] = F.RAN_ON[ran_on][0].upper() + F.RAN_ON[ran_on][1:]
    notes = {note for n in chosen.values() for note in n.get("notes") or ()}
    lines = withheld.values() if isinstance(withheld, dict) else withheld
    reasons.update({m: line["says"] for line in lines if line["says"] in notes for m in line["measures"] if m in reasons})
    reasons.update({m: F.OLDER_DAY for m in late if m in reasons})
    return reasons if len(set(reasons.values())) > 1 else next(iter(reasons.values()))


def left_out(starts, ranks, where):
    failures = {}
    for k, parts in starts.items():
        reason = " ".join(sorted({where[x["id"]] for x in parts}))
        failures.setdefault((*k[:-1], reason), []).extend(parts)
    return exclusions(failures, ranks)


def exclusions(failures, ranks, where=None):
    names = F.BASE + ("runtime",)
    def order(k):
        ids = tuple((ranks[f].get(v, len(ranks[f])), v or "") for f, v in zip(names, k))
        return ids, k[5] or "", k[6] or "", k[7]

    result = []
    for k in sorted(failures, key=order):
        group = failures[k]
        what = ", ".join(str(k[i]) for i in (2, 4, 6, 5) if k[i])
        source = min((p for x in group for p in x.get("source") or []), default=None)
        row = dict(what=what or group[0]["id"], why=k[-1], launches=len({x["id"].removesuffix("#first") for x in group}))
        row.update({field: value for field, value in zip(names, k) if value is not None})
        if source:
            row["source"] = source
        if where:           # launches that make numbers all the same: how many
            row["numbers"] = len({i for x in group for i in where[x["id"]]})
        result.append(row)
    return result


def labels(words, pick, asides, measures=()):
    """The words of a cell in their order. One that is said of a measure, or that does not hold for all of them, names it."""
    positions = {a["label"]: i for i, a in enumerate(asides)}
    of_one_measure = {a["label"] for a in asides if a.get("measures")}
    ranks = {m: i for i, m in enumerate(measures)}
    entries = []
    for i, word in words:
        affected = dict.fromkeys(words[i, word])
        place = i, positions.get(word, 0) if i == 13 else 0
        if i in (4, 6) or 10 <= i <= 12 or i == 13 and word in of_one_measure or len(affected) < len(pick):
            entries.extend((place, ranks.get(m, 0), dict(text=word, measure=m)) for m in affected)
        else:
            entries.append((place, -1, word))
    return [item for *_, item in sorted(entries, key=lambda e: e[:2])]


def formatted(value, measure):
    if not isfinite(value):
        return "no upper bound" if value > 0 else "no lower bound"
    # The page prints both signs of zero alike. What was worked out from exact values is rounded once, here.
    val = Decimal(str(float(value) or 0))
    digits = measure["digits"]
    if isinstance(digits, list):
        size = val.copy_abs()
        digits = next(count for start, count in digits if size >= Decimal(str(start)))
    with localcontext() as context:
        context.rounding = ROUND_HALF_UP
        if isinstance(value, Fraction):
            whole = floor(abs(value) * 10**digits + Fraction(1, 2))
            context.prec = max(context.prec, len(str(whole)) + digits + 1)
            val = (Decimal(whole) if value > 0 else -Decimal(whole)).scaleb(-digits)
        return f"{val:,.{digits}f}"


def estimate(value, measure):
    """The word for an estimate. One that stands at its known better end, while nobody knows the worse one, says to which side it is open."""
    high = measure["better"] == "high"
    worse, better = (value["low"], value["high"]) if high else (value["high"], value["low"])
    if better == value["v"] and (worse is None or high and worse <= 0):
        return "estimate, or less" if high else "estimate, or more"
    return "estimate"


def state(n):
    """What a number that the view does not show has against it."""
    return ["not a release"] * (n["order"] is None) + ([] if n["complete"] else [measurements.warning(n, n["required"])]) + ["answers not checked"] * (n["checked"] is None)


def faster(b, shown, m, measure, outside):
    if shown["counted_by"] != b["counted_by"]:
        word = "another program"
    elif shown["release"] != b["release"]:
        ours, theirs = shown["order"], b["order"]
        word = "another build" if None in (ours, theirs) or ours == theirs else "older version" if theirs < ours else "newer version"
        if shown["file"]["mark"] != b["file"]["mark"]:
            word += " with another file"
    elif shown["file"]["mark"] != b["file"]["mark"]:
        word = "another file"
    else:
        word = "another setting"
    suffix = ""
    if outside:
        for k, label in (("day", "day"), ("unit", "unit"), ("system", "system build")):
            if b[k] != shown[k]:
                suffix = " on another " + label
                break
    against = state(b)
    return f"{word} faster{suffix}: " + formatted(b["values"][m]["v"], measure) + (f" ({', '.join(against)})" if against else "")


@lru_cache(maxsize=1024)
def shares(mix, width):
    """The widths of a mixed file in whole percents, once a tenth of it is narrower than its row says."""
    parts = sorted((int(bits), Decimal(share)) for bits, share in re.findall(r"([0-9]+) bit ([0-9]+(?:\.[0-9]+)?)", mix))
    if not width.isdigit() or sum(share for bits, share in parts if bits < int(width)) < Decimal("0.1"):
        return None

    def percent(share):
        whole = int((share * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))
        # Just below a tenth is never printed as a tenth: the rule above starts there.
        return "<1%" if not whole else "9%" if whole == 10 and share < Decimal("0.1") else f"{whole}%"
    return ", ".join(f"{percent(share)} {bits} bit" for bits, share in parts)


def written(n):
    """The length of a reply whose whole time is no time for the length that was asked for."""
    length, asked = n["reply_tokens"], n["asked"]
    if length and asked and abs(length - asked) * 10 > asked:
        return F.WRITTEN.format(floor(length + 0.5), asked)


def measure_label(n, measure):
    clock = measure.get("first_text", {}) if n.get("first_text") else {}
    return clock.get("label") or measure["label"]


def words(n, asides, measures, adjacent=False):
    if n["apart"]:
        yield -1, n["apart"]
    if n["order"] is None:
        yield 0, "not a release"
    if not n["complete"]:
        yield 1, measurements.warning(n, n["required"])
    if n["file"].get("public") is False:
        yield 2, "file not public"
    if mix := shares(n["file"].get("mix") or "", str((n["conditions"] or {}).get("bits"))):
        yield 2.5, mix
    if n.get("labels"):
        yield 2.6, F.TOLD_WIDTH
    if not n["checked"] or n["uncompared"]:
        yield 3, {None: "answers not checked", False: "answers failed the check"}.get(n["checked"], F.UNCOMPARED)
    for m, measure in measures.items():
        prefix = "" if adjacent else measure_label(n, measure) + ": "
        if (how := n["values"].get(m, {}).get("how")) in ("estimate", "outside"):
            text = estimate(n["values"][m], measure) if how == "estimate" else "another clock"
            yield 4, prefix + text
        if n["values"].get(m, {}).get("made"):
            yield 4, prefix + F.MADE
        if m == F.TOTAL and m in n["values"] and (length := written(n)):
            yield 4, prefix + length
        if m == F.TOTAL and n["ran_on"]:
            yield 4, prefix + F.RAN_ON[n["ran_on"]]
    for m, measure in measures.items():
        if m in n["values"]:
            warning = measurements.warning(n["values"][m], n["required"])
            if warning and warning != measurements.warning(n, n["required"]):
                yield 6, warning if adjacent else measure_label(n, measure) + ": " + warning
    for package, version in list(n["packages"].items())[1:]:
        yield PACKAGE, f"with {package} {version}"
    for spec in asides:
        if not spec.get("measures") or any(m in spec["measures"] or m in spec.get("also_at", ()) for m in measures):
            yield 13, spec["label"]
    if n[F.AUXILIARY_FILE]:
        yield 14, F.draft_words(n[F.AUXILIARY_FILE])
    if not n[F.RESERVED_TOKENS]:
        yield 18, F.UNRECORDED


def noted(n, asides, measures, lines, v):
    """The words of a number that stand beside its reply speed at the head of the table. The first line of the list `words` that fits a word says
    whether it stands in Details only."""
    others = tuple(measure_label(n, line) + ": " for m, line in measures.items() if m != F.SPEED)
    elsewhere = {a["label"] for a in asides if a.get("machine", "*") != "*" or
                 F.SPEED not in a.get("measures", (F.SPEED,)) and F.SPEED not in a.get("also_at", ())}
    own = measures[F.SPEED]["label"] + ": "
    def at_the_head(word):
        text = word.removeprefix(own)
        fits = (line for line in lines if v in line.get("views", (v,)) and re.fullmatch(".*".join(map(re.escape, line["text"].split("*"))), text, re.DOTALL))
        return next(fits, {}).get("place") != "details"
    return {w for place, w in n["words"] if place != PACKAGE and w not in elsewhere and not w.startswith(others) and at_the_head(w)}


def other_group(n, pool, apart, measures):
    for other in pool:
        if other["day"] != n["day"]:
            continue
        for f in apart:
            if F.fact(n, f) != F.fact(other, f):
                m = next((k for k in measures if k in other["values"] and measures[k].get("between") is not False), None)
                if m is None:
                    continue
                field = F.DIFFERENCES.get(f, "another " + f)
                value = formatted(other["values"][m]["v"], measures[m])
                return m, f"newer that day on {field}: " + value

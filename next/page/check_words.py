"""Check the words beside shown numbers independently of their placement."""

from collections import defaultdict
import re
from typing import NamedTuple, Optional


def _pattern(text, runtime):
    # Only the two list placeholders have special meaning, even in a label.
    parts = (re.escape(part) for part in text.split("*"))
    return re.compile(".*".join(parts).replace(re.escape("{runtime}"), runtime), re.DOTALL)


class _Rules:
    def __init__(self, view, words):
        self.labels = {r["id"]: r["label"] for r in view["runtimes"]}
        self.measures = {m["id"]: m["label"] for m in view["measures"]}
        # Which value is the best, for the measures that have a mark at all.
        self.best = {m["id"]: {"high": max, "low": min}[m["better"]] for m in view["measures"]
                     if m.get("better") in ("high", "low") and m.get("between", True)}
        self.known = {}
        self.views = [v["id"] for v in view["views"]]
        self.compares = {c["id"]: set(c.get("runtimes", ())) for c in view.get("compares", ())}
        self.longest = sorted(self.labels, key=lambda r: len(self.labels[r]), reverse=True)
        runtime = "(?:" + "|".join(map(re.escape, self.labels.values())) + ")"
        self.lines = defaultdict(list)
        self.reasons = defaultdict(list)
        for line in words:
            pattern = _pattern(line["text"], runtime)
            holds = line.get("holds", ())
            reasons = [_pattern(t, runtime) for t in holds] if holds != "always" else []
            for name in line.get("views", self.views):
                self.lines[name].append((pattern, line))
                self.reasons[name].extend(reasons)

    def first(self, name, text):
        if (name, text) not in self.known:
            fits = (line for pattern, line in self.lines[name] if pattern.fullmatch(text))
            self.known[name, text] = next(fits, None)
        return self.known[name, text]

    def split_label(self, text):
        for runtime in self.longest:
            prefix = self.labels[runtime] + ": "
            if text.startswith(prefix):
                return runtime, text[len(prefix):]
        return None, text

    def entries(self, row):
        for runtime in self.labels:
            cell = row["cells"].get(runtime, {})
            groups = [(None, cell.get("beside", {})), *cell.get("beside_in", {}).items()]
            for comparison, group in groups:
                for name in self.views:
                    for item in group.get(name, ()):
                        word = {"text": item} if isinstance(item, str) else item
                        # Its place is that of the whole text; what it holds is asked without the runtime's name in front.
                        yield (runtime, comparison, name, word, self.first(name, word["text"]),
                               self.first(name, self.split_label(word["text"])[1]))


def unknown(view, words):
    """Report a text once, at its first unlisted occurrence."""
    rules = _Rules(view, words)
    return list(dict.fromkeys(word["text"] for row in view["rows"]
                              for _, _, _, word, line, rest in rules.entries(row) if line is None or rest is None))


def unknown_reasons(view, pairs, words):
    """The same for the reasons of the open pairs. New records bring new ones along, and the row says them whole: no fault."""
    rules = _Rules(view, words)
    return list(dict.fromkeys(reason.text for row, open_pairs in _open_pairs(view, pairs)
                              for reason in _shown_reasons(row, open_pairs, rules)
                              if not any(p.match(reason.text) for p in rules.reasons[reason.view]) and
                              not any(p.match(reason.text) for p, _ in rules.lines[reason.view])))


class _Reason(NamedTuple):
    view: str
    measure: str
    sides: tuple
    compared: bool
    sentence: str
    about: Optional[str]
    text: str


def _shown_reasons(row, pairs, rules):
    # A single cell can use a different number for each measure.
    shown = {(name, measure, number): runtime
             for runtime, cell in row["cells"].items()
             for name, choices in cell.get("show", {}).items()
             for measure, number in choices.items()}
    for pair in pairs:
        name, measure = pair["view"], pair["measure"]
        a, b = (shown.get((name, measure, pair[side])) for side in ("a", "b"))
        if a is None or b is None or a == b:
            continue
        for sentence in pair["why"].split("; "):
            # An estimate can leave the ranking undecided even when the pair counts toward the best-value marks.
            compared = pair["may"] or pair.get("for_best") is not None
            yield _Reason(name, measure, (a, b), compared, sentence, *rules.split_label(sentence))


def _open_pairs(view, pairs):
    by_row = defaultdict(list)
    for pair in pairs:
        if pair["order"] == "open" and pair.get("row_b", pair["row"]) == pair["row"]:
            by_row[pair["row"]].append(pair)
    for row in view["rows"]:
        yield row, by_row[row["id"]]


def _matching(rules, runtime, comparison, word, holds, reasons):
    subject, text = rules.split_label(word["text"])
    subject = subject or runtime
    aliases = [] if holds == "always" else [_pattern(t, re.escape(rules.labels[subject])) for t in holds]
    sides = None
    if comparison is not None:
        sides = rules.compares.get(comparison, set(comparison.split("~")))
    for reason in reasons:
        if sides is not None and sides != set(reason.sides):
            continue
        if subject not in reason.sides or reason.about not in (None, subject):
            continue
        if reason.text.startswith(text) or any(p.match(reason.text) for p in aliases):
            yield reason


def _check_entries(row, rules, reasons, errors):
    nearby = defaultdict(list)
    for reason in reasons:
        for side in reason.sides:
            nearby[side, reason.view, reason.measure].append(reason)

    covered = set()
    missing = object()
    for runtime, comparison, name, word, line, rest in rules.entries(row):
        shown = row["cells"][runtime].get("show", {}).get(name, {})
        measures = [word["measure"]] if "measure" in word else shown
        actual = word.get("holds", missing)
        expected = set()
        if not any(found and found["place"] == "details" for found in (line, rest)):
            holds = rest.get("holds", ()) if rest else "always"
            if holds == "always":
                expected.update(measures)
            candidates = (r for m in measures for r in nearby.get((runtime, name, m), ()))
            for reason in _matching(rules, runtime, comparison, word, holds, candidates):
                expected.add(reason.measure)
                # A calculated hold cannot vouch for a word missing its printed hold.
                if isinstance(actual, list) and reason.measure in actual:
                    covered.add(reason)

        wanted = [m for m in rules.measures if m in expected]
        if actual == (wanted or missing):
            continue
        location = f"{row['id']}, view {name}, runtime {runtime}"
        if comparison is not None:
            location += f", comparison {comparison}"
        found = "absent" if actual is missing else repr(actual)
        errors.append(dict(row=row["id"], views=[name], runtimes=[runtime], text=f"{location}, {word['text']!r}: holds is {found}, expected {wanted or 'absent'}."))
    return covered


def _reported(sentences, reason, rules):
    a, b = (rules.labels[r] for r in reason.sides)
    for sentence in sentences:
        for header in (f"{a} and {b}", f"{b} and {a}"):
            if not sentence.startswith(header):
                continue
            measures, _, text = sentence[len(header):].partition(": ")
            if text != reason.sentence:
                continue
            if not measures or (measures.startswith(", ") and
                                rules.measures[reason.measure] in measures[2:].split(", ")):
                return True
    return False


def _check_reason(row, reason, rules, covered, errors):
    name, text = reason.view, reason.text
    a, b = reason.sides
    where = f"{row['id']}, view {name}, runtimes {a} and {b}, {reason.measure}, {reason.sentence!r}"
    indirect = any(p.match(text) for p in rules.reasons[name])
    opened = _reported(row.get("open", {}).get(name, ()), reason, rules)
    undecided = _reported(row.get("undecided", {}).get(name, ()), reason, rules)
    if indirect and reason not in covered and not undecided:
        errors.append(dict(row=row["id"], views=[name], runtimes=[a,b], text=f"{where}: no word holding this measure says this reason."))
    if (opened, undecided) != (not reason.compared, reason.compared):
        field = "undecided" if reason.compared else "open"
        errors.append(dict(row=row["id"], views=[name], runtimes=[a,b], text=f"{where}: expected this reason in {field} alone."))


def _check_best(row, numbers, pairs, rules, errors):
    """Where the best number of a line has no green, the line has to say why: a word that holds the measure, or an open order."""
    for name in rules.views:
        for measure, best in rules.best.items():
            shown = {runtime: cell["show"][name][measure] for runtime, cell in row["cells"].items()
                     if measure in cell.get("show", {}).get(name, {})}
            if len(shown) < 2:
                continue
            values = {runtime: numbers[str(number)]["values"][measure]["v"] for runtime, number in shown.items()}
            if any(measure in word.get("holds", ()) for cell in row["cells"].values()
                   for word in cell.get("beside", {}).get(name, ()) if isinstance(word, dict)):
                continue
            opened = [{p["a"], p["b"]} for p in pairs if (p["view"], p["measure"]) == (name, measure)]
            opened = set().union(*(two for two in opened if two <= set(shown.values())))
            for runtime, number in shown.items():
                if values[runtime] != best(values.values()) or number in opened:
                    continue
                if measure not in row["cells"][runtime].get("best", {}).get(name, ()):
                    errors.append(dict(row=row["id"], views=[name], runtimes=[runtime],
                                       text=f"{row['id']}, view {name}, runtime {runtime}, {measure}: the best number has no mark, "
                                  "and neither a word beside the line's numbers nor an open order says why."))


def faults(view, pairs, words):
    """Compare every entry, account for every reason between shown numbers and for every best number without a mark."""
    rules = _Rules(view, words)
    errors = []
    for row, open_pairs in _open_pairs(view, pairs):
        reasons = list(_shown_reasons(row, open_pairs, rules))
        covered = _check_entries(row, rules, reasons, errors)
        for reason in reasons:
            _check_reason(row, reason, rules, covered, errors)
        if view.get("orders"):          # a table without its orders has no mark to miss
            _check_best(row, view.get("numbers", {}), open_pairs, rules, errors)
    return errors

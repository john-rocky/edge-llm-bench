"""The marks of a view, and what stands beside its numbers: their own words and what a mark has to say of the others."""
from collections import defaultdict
from datetime import date
import re
from importlib import import_module
from urllib.parse import unquote, urlsplit

prefix = __package__ + "." if __package__ else ""
F = import_module(prefix + "fields")
measurements = import_module(prefix + "measurements")
output = import_module(prefix + "output")
for_page = import_module(prefix + "for_page")
scoring = import_module(prefix + "scoring")
cautions = import_module(prefix + "cautions")
selection = import_module(prefix + "selection")

# The places in a cell of what is said of one measure against the other runtimes. Before them stands what the number is, after them how it was measured.
FASTER, HIDDEN, UNCOMPARED, COULD, RIGHT, FORM, APART = 10, 10.5, 11, 11.2, 11.5, 11.6, 11.7
CLEAR = 5       # percent: two marked numbers further apart than this look like two results


def beside(table, pick, pool, selected, spec, choice):
    """The words of the numbers that a runtime shows in one view: {(place, word): [measures]}."""
    words, measures = defaultdict(list), table.catalog["measure"]
    for m, n in pick.items():
        def add(i, word):
            if word:
                words[i, word].append(m)
        for i, word in output.words(n, table.words(n), {m: measures[m]}, adjacent=True):
            add(i, word)
        newer = [o for o in pool if o["order"] is not None and selection.later_release(o, n)]
        if newer:
            add(7, "older release")
            if all(o["checked"] is False for o in newer):
                add(9, "a newer release is not shown: its file failed the check of its answers")
            highest = max(map(selection.release, newer))
            if not any(o["complete"] and selection.release(o) == highest for o in newer):
                add(9.1, "a newer release has no complete set yet")
        if spec.get("one_day"):
            newer_set = (o for o in pool if selection.newer_set(o, n))
            other = output.other_group(n, newer_set, spec["apart"], measures)
            if other and pick.get(other[0]) is n:       # said beside the number of that measure alone: another one can be of a later set
                words[12, other[1]] = [other[0]]
        else:
            if table.orders or spec["pick"] != "fastest":       # in Fastest, that another number is faster is said by an order alone
                add(8, choice.passed_over(n, spec, pool, pick.values()))
            add(8.5, choice.newer_one(n, spec["id"], pool))
        for i, f in enumerate(F.DIFFERENCES, 15):
            if n[f] != selected[0][f]:
                add(i, F.DIFFERENCES[f])
        length = n[F.RESERVED_TOKENS]
        if length and any(o[F.RESERVED_TOKENS] != length for o in selected):
            add(18, F.LENGTH.format(length))
        if table.orders and table.width(n, m).get("machine") == "*":
            add(20, "width of this machine not measured")
    return words


def here(n):
    return tuple(n[k] for k in F.BASE) + (n["runtime"],)


def marks_of(lists):
    """Each mark of a file, also a name or a revision that it was recorded under: all the marks of that file."""
    # A companion can give the same file a second line with different aliases.
    groups, known = defaultdict(set), defaultdict(set)
    for line in lists.get("files", {}).values():
        if primary := line.get("mark"):
            groups[primary].update((primary, *line.get("also", ())))
    for marks in groups.values():
        for mark in marks:
            known[mark] |= marks
    return known


def failed(answers, marks):
    """Count paths start with the day. An undated failure matters only without a count."""
    verdicts = ((answers[k].get(F.COUNT, ""), answers[k].get("ok") is False) for k in marks if k in answers)
    return max(verdicts, default=("", False))[1]


def loadable(lists, runtime, other):
    """A wildcard can cover several runtimes with different file kinds."""
    kinds = lists.get("runtimes", {}).get(runtime, {}).get("kinds", ())
    if hasattr(lists, "file_of"):
        files = map(lists.file_of, other)
    else:
        files = (f for f in lists.get("files", {}).values() if set(other).intersection([f.get("mark"), *f.get("also", ())]))
    return all(not f or "kind" not in f or f["kind"] in kinds for f in files)


def untimed(table, pick, timed, known):
    """What stands beside a reply speed: each kind of file once, with the first ground that fits."""
    n, answers, notes = pick.get(F.SPEED), table.answers, {}
    for line in table.rules("forms", n["machine"], n["processor"], F.SPEED) if n else ():
        if any(line[k] not in ("*", n[k]) for k in ("runtime", "model", "task")):
            continue
        if table.aliases.get(line["file"], line["file"]) not in ("*", n["file"]["mark"]):
            continue
        other = line["other"] if isinstance(line["other"], list) else [line["other"]]
        if not loadable(table.lists, n["runtime"], other):
            continue
        files = [{mark} | known.get(mark, set()) for mark in other]
        if any(marks & timed[here(n)] for marks in files):
            continue
        if all(failed(answers, marks) for marks in files):
            continue
        text = "another public file may decode faster and was not timed in this task: " + line["name"]
        notes.setdefault(text, dict(text=text, measure=F.SPEED, ground=line["says"]))
    return list(notes.values())


def file_name(file):
    link = urlsplit(file.get("link") or "")
    parts = link.path.removeprefix("/").split("/")
    if link.scheme == "https" and link.netloc == "huggingface.co" and all(parts):
        if len(parts) >= 5 and parts[2] == "blob":
            return unquote(parts[-1])
        if len(parts) == 4 and parts[2] == "tree":
            return unquote("/".join(parts[:2]))
    return file.get("name")


def written_releases(table):
    """Let the page give releases their short names on a copy, leaving the numbers as they are."""
    numbers = {i: dict(n, release=n["release"] or "not told", label=output.label_of(n, table.release_names))
               for i, n in table.view["numbers"].items()}
    for_page._short_names(dict(rows=table.view["rows"], numbers=numbers), table.lists.get("short_names", {}).values())
    return {n["id"]: n.get("label") or re.sub(r"[0-9a-fA-F]{20,}", lambda m: m[0][:9], n["release"]) for n in numbers.values()}


def faster(table, shown, fast, known, names):
    """Where Fastest decode shows a higher speed with another file or program, say which."""
    if not shown or not fast or shown is fast or F.pause_differs(shown, fast):
        return
    speed = fast["values"][F.SPEED]
    if "answers" in fast["uncoloured"] or speed["how"] != "timed":
        return
    if scoring.exact(speed["v"]) <= scoring.percent(CLEAR) * scoring.exact(shown["values"][F.SPEED]["v"]):
        return
    mark, other = shown["file"]["mark"], fast["file"]["mark"]
    file, same_name = file_name(fast["file"]), file_name(fast["file"]) == file_name(shown["file"])
    # A file known only by its name or its revision may be the other one of that name.
    unsure = same_name and (mark.startswith(F.WEAK_MARKS) or other.startswith(F.WEAK_MARKS))
    different = other != mark and other not in known.get(mark, ()) and not unsure
    program = shown["counted_by"] != fast["counted_by"]
    if not different and not program:
        return

    name, parts = names[fast["id"]], []
    if program or name != names[shown["id"]]:
        parts.append(table.catalog["runtime"][fast["runtime"]]["label"] + " " + name)
    if different:
        parts.append(f"another file named {file}" if file and same_name else file or "another file")
    measure = dict(digits=for_page.DIGITS) | table.catalog["measure"][F.SPEED]
    value = output.formatted(output.rounded(speed["v"]), measure)
    text = f"decoded faster in another set of runs: {value} {measure['unit']} with {' and '.join(parts)}"
    day = date.fromisoformat(fast.get("began") or fast["day"])
    month = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()[day.month - 1]
    short = dict(fast, runs=speed["runs"], passes=speed["passes"])          # counted for this speed alone
    short["complete"] = not measurements.warning(short, short["required"])
    ground = "; ".join((f"{name} on {month} {day.day}, {day.year}", *output.state(short),
                        *[F.UNCOMPARED] * fast["uncompared"]))
    return dict(text=text, measure=F.SPEED, ground=ground, number=fast["id"])


def labels(table, words, pick, notes):
    asides = table.words(*pick.values())
    def part(group):
        return output.labels(group, pick, asides, table.catalog["measure"])
    if not notes:
        return part(words)
    before = {k: ms for k, ms in words.items() if k[0] < FORM}
    after = {k: ms for k, ms in words.items() if k[0] >= FORM}
    return part(before) + notes + part(after)


def finish(table):
    """The last words of every cell, those of the lengths, and all of them in their order."""
    numbers = table.view["numbers"]
    cautions.mark_paused(table)
    if not table.orders:
        timed, known, names = defaultdict(set), marks_of(table.lists), written_releases(table)
        for n in numbers.values():
            timed[here(n)].add(n["file"]["mark"])
    for row in table.view["rows"]:
        for c in row["cells"].values():
            i = c["show"].get("fastest", {}).get(F.SPEED)
            fastest = numbers[str(i)] if i else None
            for v, words in c["beside"].items():
                pick = {m: numbers[str(i)] for m, i in c["show"][v].items()}
                for m, n in pick.items():
                    for reason in sorted(table.effects[v].get(n["id"], ())):
                        if reason != F.UNRECORDED:
                            words[19, reason].append(m)
                notes = []
                if not table.orders:
                    if note := faster(table, pick.get(F.SPEED), fastest, known, names):
                        notes.append(note)
                    notes.extend(untimed(table, pick, timed, known))
                c["beside"][v] = labels(table, words, pick, notes)
        name_the_next(table, row)


def nameable(lists):
    """Is a word said of another number too? Where the list `words` has a line for it behind `{runtime}: `; a sign alone names nothing."""
    texts = {t.removeprefix("{runtime}: ") for t in lists.get("words", {}) if t.startswith("{runtime}: ")} - {"*"}
    signs = [re.compile(".*".join(map(re.escape, t.split("*"))), re.DOTALL) for t in texts if "*" in t]
    return lambda word: word in texts or any(sign.fullmatch(word) for sign in signs)


def name_the_next(table, row):
    """Beside a marked number: what stands beside the best number of another runtime that it was compared with, and what is said of the two.
    Beside a number that lost its mark to one that is not shown: which one took it."""
    runtimes, cells = table.catalog["runtime"], row["cells"]
    said = nameable(table.lists)
    texts = {(r, v, m): [w if isinstance(w, str) else w["text"] for w in words if isinstance(w, str) or w["measure"] == m]
             for r, c in cells.items() for v, words in c["beside"].items() for m in c["show"][v]}
    for r, c in cells.items():
        for v, words in c["beside"].items():
            for m, i in ((m, c["show"][v][m]) for m in table.catalog["measure"] if m in c["show"][v]):
                other, new = table.next.get((i, v, m)), {}
                if other:
                    label = runtimes[other["runtime"]]["label"] + ": "
                    new = {label + w: 1 for w in texts[other["runtime"], v, m] if w not in texts[r, v, m] and said(w)}
                    says = table.says[v, m, frozenset((i, other["id"]))]
                    new.update({(label if who in (other["id"], cautions.OTHER) else "") + w: 1 for who, w in says["named"]})
                    new.update((w.removeprefix(runtimes[r]["label"] + ": "), 1) for w in says["kept"])
                new.update(dict.fromkeys(table.took.get((i, v, m), ()), 1))
                words.extend(dict(text=w, measure=m) for w in new if w not in texts[r, v, m])


def next_to(n, row, batch, numbers, m, high):
    """The best shown number of another runtime that this one was compared with in its row."""
    others = [numbers[str(p["b"] if p["a"] == n["id"] else p["a"])] for p in batch
              if scoring.compared(p) and n["id"] in (p["a"], p["b"]) and not p.get("strongest") and "row_b" not in p]
    return min(others, key=lambda o: -o["values"][m]["v"] if high else o["values"][m]["v"], default=None)


def not_shown(table, cell, v, m, b):
    """A number that takes a mark where the view shows nothing of its runtime: what stands beside the number that lost it."""
    label = output.label_of(b, table.release_names) or b["release"]
    name = " ".join(filter(None, (table.catalog["runtime"][b["runtime"]]["label"], label)))
    value = output.formatted(b["values"][m]["v"], table.catalog["measure"][m])
    return f"a faster one is not shown: {', '.join((name, f'{value} on ' + (b.get('began') or b['day']), *output.state(b)))} ({cell['why'][v]})"


def other_forms(table, n, batch, m):
    """Another public form of a slower runtime that could turn the lead: a sentence for each such runtime, in the order of the list."""
    numbers, runtimes, said = table.view["numbers"], table.catalog["runtime"], {}
    for p in batch:
        side, other = ("a", p["b"]) if p["a"] == n["id"] else ("b", p["a"])
        if n["id"] not in (p["a"], p["b"]) or not scoring.compared(p) or p.get("for_best", p["order"]) != side:
            continue
        b = numbers[str(other)]
        line = table.match("forms", machine=b["machine"], processor=b["processor"], runtime=b["runtime"], model=b["model"],
                           task=b["task"], release=b["release"], build=(b["settings"] or {}).get("build"), file=b["file"]["mark"], measure=m)
        times = line.get("times")
        if line and (times is None or scoring.lead(n, b, m) <= scoring.needed(table, n, b, m) * scoring.exact(times)):
            said[list(runtimes).index(b["runtime"]), f"{runtimes[b['runtime']]['label']}: another public form {line['says']}"] = True
    return [text for _, text in sorted(said)]


def about_the_same(table, ns, m):
    """Why marked numbers of a row that are visibly apart count as about the same."""
    width = table.width(ns[0], m).get("percent", 0)
    low, *_, high = sorted(scoring.exact(n["values"][m]["v"]) for n in (*ns, ns[0]))
    if low * scoring.percent(CLEAR) < high <= low * scoring.percent(width):
        return (f"numbers up to {width:g} % apart count as about the same here: "
                "the same file moves this much from launch to launch on this kind of device")


def mark(table, entries, batch, winners, v, m):
    """Give the marks of one measure, and say beside them what they rest on."""
    numbers, measure, marked = table.view["numbers"], table.catalog["measure"][m], defaultdict(dict)
    high, wrong = measure["better"] == "high", {n["id"] for _, n in entries if table.wrong(n, m)}
    blocked = scoring.better_uncompared(batch, numbers, m, high, table.width(entries[0][1], m).get("percent", 0), wrong,
                                         lambda a, b: any(cautions.pause(table, a, b, m)))
    sure = scoring.winners(batch, table.bounds.lost) - winners
    two = {(k[0], i) for k, ids in scoring.between_two(batch, numbers, next(iter(table.catalog["runtime"]))).items() for i in ids}
    for row, n in entries:
        i, cell = n["id"], row["cells"][n["runtime"]]
        words = cell["beside"][v]
        if i in winners and i in blocked:
            value, runtime, whole = blocked[i]
            text = f"not compared with a better one: {table.catalog['runtime'][runtime]['label']} {output.formatted(value, measure)}"
            words[UNCOMPARED, text + ("" if whole else " at best")].append(m)
        elif i in winners:
            cell["best"].setdefault(v, []).append(m)
            marked[row["id"]][i] = n
            table.next[i, v, m] = next_to(n, row, batch, numbers, m, high)
            for text in other_forms(table, n, batch, m):
                words[FORM, text].append(m)
        ends = table.bounds.lost if i in sure else table.bounds.doubts if i in winners and i not in blocked else {}
        for text in dict.fromkeys(w for p in batch for w in ends.get(scoring.of(p), {}).get(i, ())):
            words[COULD, text].append(m)
        if (row["id"], i) in two or i in winners and i not in blocked:
            text = scoring.right_answers(n, batch, numbers, table.catalog["runtime"])
            if text:
                words[RIGHT, text].append(m)
    for row, n in entries:
        others = marked[row["id"]]
        text = n["id"] in others and about_the_same(table, list(others.values()), m)
        if text:
            row["cells"][n["runtime"]]["beside"][v][APART, text].append(m)

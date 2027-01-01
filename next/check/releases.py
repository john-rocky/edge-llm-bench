"""Work out the release notes from the public numbers and the regular runs."""
from collections import Counter, defaultdict
from datetime import date, timedelta
from itertools import groupby
from pathlib import Path

PLACE = ("machine", "processor", "runtime", "program")


def address(entry):
    # Keep as much of a broken entry's address as we can.
    if not isinstance(entry, dict):
        entry = {}
    return tuple(entry[k] if isinstance(entry.get(k), str) else None for k in PLACE)


def name(at):
    return " / ".join(value or "?" for value in (at if at[3] else at[:3]))


def started(number):
    """A set that ran past midnight is dated by its first launch, as beside the number itself."""
    return number.get("began") or number["day"]


def since(line):
    return line.get("since", "")


def valid_standard(line):
    if not line.get("release"):
        return False
    try:
        return "since" not in line or date.fromisoformat(line["since"]).isoformat() == line["since"]
    except (TypeError, ValueError):
        return False


def changes(places, today):
    """Check equally specific places separately. None means the release is in doubt."""
    days = {}
    for lines in places:
        if not all(map(valid_standard, lines)):
            return None
        here = {}          # as the lines were written: each one against those above it
        for line in lines:
            day = since(line)
            earlier = [d for d in here if d < day]
            if day in here or bool(here) != bool(day):          # the first line, and no other, holds from the beginning
                return None
            if earlier and here[max(earlier)]["release"] == line["release"]:
                return None
            here[day] = line
        if any(days.get(day, line)["release"] != line["release"] for day, line in here.items()):
            return None
        days.update(here)
    return [days[day] for day in sorted(days) if day <= today]


def numbered(lists):
    """Every line with the number of its folder: a person's own folder comes after the shared one."""
    lines = lists.get("standards", ())
    for key, line in lines.items() if isinstance(lines, dict) else enumerate(lines):
        folder = Path(lists.where("standards", key).rsplit(":", 1)[0]).parent if hasattr(lists, "where") else None
        yield lists._folders.index(folder) if folder else 0, line
    for number, line, _ in getattr(lists, "bad_standards", ()):
        yield number, dict(line, release=None)


def moves(lines, at, kind, today, optional=False):
    """`lines` as `numbered` gives them. What a person's own folder says about a place goes before all that the shared one says.
    An optional program needs a line that names it or its processor."""
    machine, processor, runtime, program = at
    machines = ("*", f"kind:{kind}", machine) if kind else ("*", machine)
    runtimes = (runtime, program) if program else (runtime,)
    by_rank = defaultdict(dict)
    for folder, line in lines:
        if line.get("runtime") not in runtimes or line.get("machine") not in machines:
            continue
        if line.get("processor", processor) != processor or line.get("program", program) != program:
            continue
        named = ("processor" in line, "program" in line or line["runtime"] != runtime)
        if optional and not any(named):
            continue
        rank = folder, machines.index(line["machine"]), sum(named)
        by_rank[rank].setdefault(named, []).append(line)

    # The first line of a place holds from the beginning, so the narrowest place that has one says it all.
    history = changes(by_rank[max(by_rank)].values(), today) if by_rank else ()
    return [next(run) for _, run in groupby(history or (), key=lambda line: line["release"])]


def expected(view, lists):
    today = view["made"]["at"][:10]
    start = (date.fromisoformat(today) - timedelta(days=6)).isoformat()
    kinds = {m["id"]: m.get("kind") for m in view.get("machines", ())}
    runtimes = lists.get("runtimes", {})
    standards = list(numbered(lists))
    # output.display removes apart but leaves its reason first among the number's words.
    reasons = {e["why"] for e in view.get("kept_beside", ())}
    withheld = Counter(e["row"] for e in view.get("withheld", ()))
    places = defaultdict(list)
    for row in view["rows"]:
        if row["id"] in withheld and withheld[row["id"]] == len(view["views"]):
            continue
        for rt, cell in row["cells"].items():
            separate = runtimes.get(rt, {}).get("counted_apart") or ()
            for ref in cell.get("all") or ():
                n = view["numbers"][str(ref)]
                apart = n["apart"] if "apart" in n else n.get("words") and n["words"][0] in reasons
                if apart or started(n) > today:
                    continue
                program = n.get("program") if n.get("program") in separate else None
                places[row["machine"], row["processor"], rt, program].append(n)

    measured = set()
    for n in view["numbers"].values():
        rt, program = n["runtime"], n.get("program")
        if program not in runtimes.get(rt, {}).get("counted_apart", ()):
            program = None
        measured.add((rt, program, n["release"]))
    result = {}
    for at, numbers in places.items():
        ranked = [n for n in numbers if n.get("order") is not None]
        if not ranked:
            continue
        history = moves(standards, at, kinds.get(at[0]), today, runtimes.get(at[3], {}).get("optional"))
        entry = {k: v for k, v in zip(PLACE, at) if v is not None}
        if history and since(history[-1]) >= start:
            release = history[-1]["release"]
            if not any(n["release"] == release for n in ranked):
                continue
            entry["regular_since"] = history[-1]["since"]
            if len(history) > 1 and (at[2], at[3], history[-2]["release"]) in measured:
                entry["before"] = history[-2]["release"]
        else:
            release = max(ranked, key=lambda n: n["order"])["release"]
        rank = max(n["order"] for n in ranked if n["release"] == release)
        first = min(started(n) for n in numbers if n["release"] == release or n.get("order") == rank)
        if "regular_since" in entry or (first >= start and any(started(n) < first for n in numbers)):
            result[at] = dict(entry, release=release, since=first)
    return result


def faults(view, lists, log=print, omitted=()):
    wanted = expected(view, lists)
    findings = []
    entries = view.get("new_releases", [])
    if not isinstance(entries, list):
        entries = [None]
    counts = Counter(map(address, entries))
    for i, entry in enumerate(entries):
        at = address(entry)
        if not isinstance(entry, dict):
            text = f"entry {i} is not a dictionary."
        elif None in at[:3]:
            text = f"entry {i} has no valid {PLACE[at.index(None)]}."
        elif counts[at] > 1:
            text = f"entry {i} repeats a place."
        elif at not in wanted:
            text = f"no release is due here for entry {i}."
        elif entry != wanted[at]:
            want = wanted[at]
            key = next(k for k in (*want, *entry) if k not in entry or k not in want or entry[k] != want[k])
            got = repr(entry[key]) if key in entry else "missing"
            need = repr(want[key]) if key in want else "no such field"
            text = f"{key} is {got}, expected {need}."
        else:
            continue
        findings.append(dict(of="new_releases", at=list(at), text=text))
    for at, entry in wanted.items():
        if at not in counts and at not in omitted:
            log(f"New release missing at {name(at)}: {entry['release']} since {entry['since']}.")
    return findings

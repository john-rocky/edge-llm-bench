"""Check the sets that are new on the page, after the page went out.

after_page.py ADDRESS [--records DIR] [--lists DIR] [--sets FILE] [--since TIME]

ADDRESS is the page's own (https://...). It keeps the page of an earlier day in before/: a set that is on the page now and was not on
that one is new. Four checks:

  there       the page counts the set's records: none is taken for a copy of another or cannot be read, and the set gives a number. FILE
              names the folders of results/raw that the page's run began with: each of them with a plan is on the page
  launches    each launch that the set's plan asks for left a whole record
  page        each number that comes from new sets gives what their records give, counted here a second time
  same file   a number of a new set against the last older one of the same row, runtime, model file and release that was made the same way
              (see `alike`): no more than 20 percent from it, the memory no more than 30, or what lists/swings.jsonl has counted for that
              place where it is more. Both are values of the page that is out now, so a new rule of the page is no finding

A set that waits before its numbers go on the page (waits.json beside it, next/tools/door.py) is no finding. The first line counts those that
wait for a person or for a second evening.

It prints the names of the sets, the measures and the distance in percent. The
first line says how many sets differ. A finding is a place to look at, not a fault: a machine can have had a reason. The page stays as it is.
"""
import argparse
from collections import Counter, defaultdict
from datetime import datetime
import hashlib
import http.client
import json
import os
from pathlib import Path
from statistics import median
import sys
import time
import urllib.error
import urllib.request

FILES = "view.json", "inputs.json"
WAITS = "waits.json"
MARKS = "files.json"     # the SHA-256 of each file, so that files of two builds are not taken for one page
MEMORY = "memory_mb", "memory_steady_mb"
MEASURES = "decode_tps", "prefill_tps", "ttft_ms", *MEMORY
FAR = dict.fromkeys(MEASURES, 20) | dict.fromkeys(MEMORY, 30)     # percent
OTHERWISE = {"not the published package", "cache switched off"}
SAID = "build", "threads", "cores"
LOST = dict(duplicate="taken for copies of others", unreadable="not readable for the page")
TEST_SYSTEM = "test version of the system"      # the reason of a set that is left out as a whole for a good cause
TRIES, WAIT = 12, 60     # for ten minutes after a page went out (max-age=600), an address can still give a file of the page before


class OlderPage(OSError):
    pass


def held(address, made):
    """The sets that wait, as the page says. A page that holds none back has no such list."""
    try:
        with urllib.request.urlopen(f"{address.rstrip('/')}/{WAITS}?at={time.time():.0f}", timeout=60) as answer:
            found = json.loads(answer.read())
    except urllib.error.HTTPError as error:
        if error.code != 404:
            raise
        return []
    if found.get("made") != made:
        raise OlderPage(f"The address still gives {WAITS} of another page.")
    return found["waits"]


def waiting(entries):
    """How many sets wait for somebody or something, in words"""
    needs = Counter(entry["needs"] for entry in entries)
    some = [(needs[need], need) for need in ("person", "second evening") if needs[need]]
    if not some:
        return ""
    first = some[0][0]
    return f"{first} set{' waits' if first == 1 else 's wait'} " + ", ".join(f"{'' if at == 0 else f'{n} '}for a {need}" for at, (n, need) in enumerate(some))


def fetch(address, since=None, waits=False):
    """The page's two files, and with WAITS the sets that wait, of one build that was made after SINCE: for a while an address can still give the page before."""
    for left in reversed(range(TRIES)):
        try:
            files = {}
            for name in (*FILES, MARKS):
                with urllib.request.urlopen(f"{address.rstrip('/')}/{name}?at={time.time():.0f}", timeout=60) as answer:
                    files[name] = answer.read()
            marks = json.loads(files[MARKS])
            if any(hashlib.sha256(files[name]).hexdigest() != marks[name] for name in FILES):
                raise ValueError("The files are not of one build.")
            view, inputs = (json.loads(files[name]) for name in FILES)
            if since and datetime.fromisoformat(view["made"]["at"]) < since:
                raise OlderPage("The address still gives the page before.")
            return (view, inputs, held(address, (view.get("made") or {}).get("at"))) if waits else (view, inputs)
        except (OSError, ValueError, http.client.HTTPException):      # the last: an answer that was cut
            if not left:
                raise
            time.sleep(WAIT)


def folder(source):
    return source.split("/")[0]


def uncounted(rows):
    """What the page says of a set's records that it does not count: some left out with a reason are no finding, a whole set is."""
    went = Counter(row["went"] for row in rows)
    for how, words in LOST.items():
        if went[how]:
            yield f"{went[how]} of {len(rows)} records are {words}"
    if not went["number"] and not any(went[how] for how in LOST):
        why = Counter(str(row.get("why")) for row in rows).most_common(1)[0][0]
        if TEST_SYSTEM not in why:
            yield f"none of its {len(rows)} records gives a number: {why}"


def launches(path):
    """What the plan asks for and no whole record answers, a line a runtime."""
    plan = json.loads((path / "plan.json").read_bytes())
    whole = set()
    for record in path.glob("[0-9]*.json"):
        found = json.loads(record.read_bytes())
        if not found.get("broken"):
            whole.add(found.get("launch"))
    for row in plan["rows"]:
        asked = [launch["id"] for launch in row["launches"]]
        if missing := [name for name in asked if name not in whole]:
            yield f"{row['asked']['runtime']}: {len(missing)} of {len(asked)} launches left no whole record"


def rightly(measure, role, records):
    """The values that the page may show for these launches.

    A speed is the median of the launches' own medians, the memory the median of all passes, of those alone that hold both its peak and its
    steady value where some do. Two rules change the prompt speed and the time to the first token: a reply to words on a Mac and an iPhone is
    timed to the first text that can be seen, and a first reply during which a program made its own files is dropped. Both depend on the
    lists, so each reading is right here; a page made of other records agrees with none of them."""
    def counted(record):
        return [p for p in record["passes"] if p.get("counts") and
                (role is None or (p.get("role") or "").replace("start-up run", "start-up") == role)]

    def engine(p, name=measure):
        return ((p.get("values") or {}).get(name) or {}).get("v")

    def text(p):
        ms, tokens = (p.get("outside") or {}).get("first_text_ms"), p.get("prompt_tokens")
        if not ms or measure == "ttft_ms":
            return ms or None
        return tokens / ms * 1000 if tokens else None

    def middle(some, read):
        each = [[v for v in map(read, counted(r)) if v is not None] for r in some]
        each = [median(values) for values in each if values]
        return median(each) if each else None

    if measure in MEMORY:
        passes = [p for r in records for p in counted(r)]
        both = [p for p in passes if all(engine(p, name) is not None for name in MEMORY)]
        values = [v for v in map(engine, both or passes) if v is not None]
        found = [median(values)] if values else []
    elif measure in ("prefill_tps", "ttft_ms"):
        kept = [r for r in records if r.get("kept_files") in (None, "read", "none")]
        found = [middle(some, read) for some in (records, kept) for read in (engine, text)]
    else:
        found = [middle(records, engine)]
    return [x for x in found if x is not None]


def value(number, measure):
    found = (number.get("values") or {}).get(measure)
    return found.get("v") if isinstance(found, dict) else found


def percent(new, old):
    return (new / old - 1) * 100


def fed(inputs):
    """{number: the records it comes from}"""
    found = defaultdict(set)
    for row in inputs:
        for target in row["to"]:
            found[str(target)].add(row["source"])
    return found


def alike(number, old):
    """Whether two numbers of one cell were made the same way, as far as they say: another program or a cache that was off stands in a remark."""
    def plain(n):
        return ((n.get("file") or {}).get("mark"), str(n.get("release") or "").removeprefix("v"), n.get("conditions") or {}, n.get("context"),
                OTHERWISE & set(n.get("words") or []))
    ours, theirs = (n.get("settings") or {} for n in (number, old))
    return plain(number)[0] and plain(number) == plain(old) and all(ours[k] == theirs[k] for k in SAID if k in ours and k in theirs)


def usual(lists):
    """A function: how far a number of a place may be from another, in percent. The prompt speed's swing holds for the time to the first token."""
    def read(name):
        path = lists / f"{name}.jsonl"
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()] if path.is_file() else []
    short = {task["id"] for task in read("tasks") if task.get("family") == "short"}
    swings = {(s["machine"], s["processor"], s["task"], s["runtime"], s["measure"]): s["percent"] for s in read("swings") if s.get("use") == "place"}

    def limit(row, runtime, measure):
        at = row["machine"], row["processor"], "short" if row["task"] in short else "long"
        name = "prefill_tps" if measure == "ttft_ms" else measure
        return max(FAR[measure], swings.get((*at, runtime, name), swings.get((*at, "*", name), 0)))
    return limit


def check(view, inputs, before, records, limit=lambda row, runtime, measure: FAR[measure], due=()):
    """(the new sets, {set: its findings}, remarks on the check). Only sets with a plan count: an older form of session has a check of its own.
    DUE = the folders that have to be on the page: one that is not, or that the page has stopped counting, counts as new, however old it is."""
    shown, was = defaultdict(list), defaultdict(list)
    for rows, sets in ((inputs, shown), (before, was)):
        for row in rows:
            sets[folder(row["source"])].append(row)
    less = {name for name in set(due) & shown.keys() & was.keys() if set(uncounted(shown[name])) - set(uncounted(was[name]))}
    new = sorted(name for name in (shown.keys() - was.keys()) | (set(due) - shown.keys()) | less if (records / name / "plan.json").is_file())
    found, notes, again, beside = defaultdict(list), [], 0, 0
    for name in new:
        found[name] += [*(uncounted(shown[name]) if name in shown else ["the page has none of its records"]), *launches(records / name)]

    sources = fed(inputs)
    fresh = {t for t, paths in sources.items() if {folder(s) for s in paths} & set(new)}
    for target in sorted(fresh, key=int):
        number, paths = view["numbers"].get(target), sorted(sources[target])
        owners = sorted({folder(s) for s in paths})
        if number is None:
            continue
        if set(owners) - set(new):
            notes.append(f"number {target} also comes from older sets: not counted again")
            continue
        launched = [json.loads((records / s).read_bytes()) for s in paths]
        role = (number.get("conditions") or {}).get("reply")
        for measure in MEASURES:
            page = value(number, measure)
            if page is None:
                continue
            again += 1
            right = rightly(measure, role, launched)
            if not right:
                found[owners[0]].append(f"number {target}, {measure}: the records hold no counted value")
            elif page and min(abs(percent(x, page)) for x in right) > 1e-4:
                near = min((percent(x, page) for x in right), key=abs)
                found[owners[0]].append(f"number {target}, {measure}: the records are {near:+.1f} % from what the page shows")

    said = set()      # a first reply and the later ones share their memory, and stand in two rows
    for row in view["rows"]:
        words = " ".join(str(row.get(k) or "-") for k in ("model", "processor", "task", "condition"))
        for runtime, cell in row["cells"].items():
            there = {str(t): view["numbers"][str(t)] for t in cell.get("all") or []}
            for target in sorted(there.keys() & fresh, key=int):
                number = there[target]
                older = [(str(n.get("began") or n.get("day")), int(t)) for t, n in there.items() if t not in fresh and alike(number, n)]
                # a pause between the replies changes the speed of the next one, and not its memory
                same_pause = {int(t) for t, n in there.items() if bool(n.get("paused")) == bool(number.get("paused"))}
                for measure in MEASURES:
                    had = [x for x in older if value(there[str(x[1])], measure) and (measure in MEMORY or x[1] in same_pause)]
                    mine = value(number, measure)
                    if mine is None or not had:
                        continue
                    beside += 1
                    last = str(max(had)[1])
                    far = percent(mine, value(there[last], measure))
                    name, other = (min(map(folder, sources[t]), default="?") for t in (target, last))
                    line = f"{runtime} {number.get('release')}, {words}, {measure}: {far:+.0f} % from {other}, the same file and release"
                    if abs(far) > limit(row, runtime, measure) and (name, line.replace("+first", "")) not in said:
                        said.add((name, line.replace("+first", "")))
                        found[name].append(line)
    notes.insert(0, f"Counted again from the records: {again} values. Held against an older number: {beside} values.")
    return new, {name: lines for name, lines in found.items() if lines}, notes


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("address")
    parser.add_argument("--records", type=Path, default=Path(__file__).resolve().parents[2] / "results/raw")
    parser.add_argument("--lists", type=Path, default=Path(__file__).resolve().parents[1] / "lists")
    parser.add_argument("--sets", type=Path)
    parser.add_argument("--since", type=lambda text: datetime.fromisoformat(text.replace("Z", "+00:00")))
    args = parser.parse_args(argv)
    lines = []
    try:
        due = {Path(line).name for line in args.sets.read_text(encoding="utf-8").splitlines()} if args.sets else ()
        (view, inputs, wait), (_, before) = fetch(args.address, args.since, waits=True), fetch(args.address.rstrip("/") + "/before")
        new, found, notes = check(view, inputs, before, args.records, usual(args.lists), set(due) - {entry["set"] for entry in wait})
        first = ", ".join(filter(None, [f"{len(found)} of {len(new)} new sets differ", waiting(wait)]))
        notes += [f"Waits, needs {entry['needs']}: {entry['set']}" for entry in wait]
        for name, said in found.items():
            lines += [f"- {name}", *(f"  - {line}" for line in said)]
        lines += ["", *notes]
    except Exception as error:      # whatever it is, the run stays green; the words of the others can repeat a value
        first = f"The new sets were not checked: {type(error).__name__}"
        lines = [str(error)] if isinstance(error, (KeyError, OSError)) else []
    print(first, *lines, sep="\n")
    for name, text in (("GITHUB_STEP_SUMMARY", "\n".join([first, "", *lines]) + "\n"), ("GITHUB_OUTPUT", f"said={first}\n")):
        if os.environ.get(name):
            with open(os.environ[name], "a", encoding="utf-8") as out:
                out.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())

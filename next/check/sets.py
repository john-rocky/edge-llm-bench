"""Evidence for choosing between otherwise equivalent sets of launches."""
from collections import defaultdict
from datetime import timedelta
from .column import encode

NO_START = timedelta.min


def grade(counts, planned):
    if sum(counts) < 3:
        return 0
    return 2 if counts.count(max(counts)) >= planned else 1


class Runs:
    def __init__(self, machine, need, launches, samples, starts):
        self.way = {(x.get("ran_as") or "", x.get("context")) for x in launches}
        planned = machine.get("planned", machine.get("launches", 3))
        blocks = defaultdict(list)
        self.starts = []
        for x,passes,(stamp,_) in zip(launches,samples,starts):
            block = x.get("made_again")
            blocks[block].append(len(passes))
            if block != "again" and "refused" not in x and stamp != NO_START:
                self.starts.append(stamp)
        # The unlabeled launches form their own block for selection only.
        self.complete = any(len(counts) >= need.get("launches",0)
                            and sum(counts) >= need.get("passes",0)
                            for counts in blocks.values())
        self.grade = max(grade(counts,planned) for counts in blocks.values())
        self.turns = False
        self.begin = min(stamp for stamp,_ in starts)
        self.end = max(stamp for stamp,_ in starts)


def in_rounds(a, b):
    # A clock tie between runtimes cannot establish who went first.
    if not set(a).isdisjoint(b):
        return False
    line = sorted([(t, "A") for t in a] + [(t, "B") for t in b])
    leaders = set()
    for (_, first), (_, second) in zip(line[::2], line[1::2]):
        if first == second:
            return False
        leaders.add(first)
    return len(leaders) == 2


def alternate(a, b):
    """Try all starts, then equal tails if one runtime ran more often."""
    size = min(len(a), len(b))
    if size < 2:
        return False
    if in_rounds(a, b):
        return True
    return len(a) != len(b) and in_rounds(sorted(a)[-size:], sorted(b)[-size:])


def turn_keys(x, files):
    group = (x["set"], x["machine"], x["model"], x["task"])
    side = (x["runtime"], x.get("program"), files.variant(x["file"]), x["release"])
    own = (group, side, x.get("context"), encode(x.get("settings") or {}))
    return group, side, own


def find_turns(numbers, sequence_only, files):
    sides = defaultdict(lambda: defaultdict(set))
    extra = defaultdict(list)
    for x, stamp in sequence_only:
        if "refused" in x or x.get("made_again") == "again" or x.get("apart") or stamp == NO_START:
            continue
        if not all(x.get(k) for k in ("set", "machine", "model", "task", "runtime", "file")):
            continue
        group, side, own = turn_keys(x, files)
        sides[group][side].add(stamp)
        extra[own].append(stamp)

    checks = []
    for n in numbers:
        if n.apart or not n.x.get("set"):
            continue
        group, side, own = turn_keys(n.x, files)
        # A rival sees each launch once, across contexts and settings, also where
        # its first reply and its later ones give two numbers.
        sides[group][side].update(n.runs.starts)
        n.runs.starts = sorted({*n.runs.starts, *extra.get(own, ())})
        if len(n.runs.starts) >= 2:
            checks.append((n, group))

    for n, group in checks:
        n.runs.turns = any(side[0] != n.rt and alternate(n.runs.starts, starts)
                           for side, starts in sides[group].items())


def near(a, b):
    if NO_START in (a.begin, b.begin):
        return False
    gap = max(a.begin,b.begin) - min(a.end,b.end)
    return gap <= timedelta(hours=36)


def preferred(alike):
    """The newest of the top grade anchors the window, even if replaced."""
    best = max(n.runs.grade for n in alike)
    top = [n for n in alike if n.runs.grade == best]
    newest = top[0]
    return next((n for n in top if n.runs.turns and near(newest.runs,n.runs)), newest)

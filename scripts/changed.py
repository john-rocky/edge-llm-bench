"""One rule for "the new version changed this number", for every table that sets two versions of one runtime side by side.

A measurement is one configuration in one session: the counted runs of the old and of the new version, each side as its
median, lowest and highest run and their number. Every session says one word of the newer version (says):
- faster or slower: both sides have MIN_RUNS or more counted runs, no run of one side lies within those of the other, and the
  medians are more than MORE_NIGHTS percent apart; at a restless place, one whose own limit is over RESTLESS, more than that limit
  (night_limit);
- the same: enough counted runs, and else the medians lie within ONE_NIGHT percent;
- nothing: too few counted runs, or a noisy session: the medians lie further apart though the runs overlap or the place alone moves
  as far, or within ONE_NIGHT though the runs lie further apart than that in both directions.
together() skips inconclusive sessions and counts the newest agreeing sessions back to the first disagreement.
A change in the same direction on at least two nights counts. A verdict of "the same" cancels an earlier change.
For a change on one night alone, every agreeing session must clear the local limit. First answers and places
with a limit of DOUBLED or more cannot qualify on one night alone.
When no measurement has MIN_RUNS on both sides, thin() requires at least two runs on each side and disjoint ranges.
The change must exceed the directional limit for the machine class, processor and metric, with a floor of
twice ONE_NIGHT. All measurements must agree. First answers cannot qualify this way.
For these limits count_moves.py targets at most one false change in 200 comparisons within one version.

data/version_moves.json lists swings by device, processor, prompt length and speed. count_moves.py
computes them from comparisons within one version. Without local history, place_limit takes at least ONE_NIGHT and the
largest limit for the same prompt and metric on that processor, or any processor if none matches.
For two nights in agreement, night_limit uses MORE_NIGHTS when local history is missing.
The counts of a device of your own can stand in data/version_moves.local.json, a file of the
same form that git ignores (count_moves.py --own).
nights() groups starts less than NEW_NIGHT hours (12) from the first session start in each group.

For comparisons of session medians, repetition alone cannot overcome a restless place's limit. The stronger answer is two
versions in turns in one job, read pair by pair (lab_pairs.py): each launch is held only against the launch of the other version beside
it, so what the place does from one session to the next falls out. The jobs of a device lab's phones are read that way on their CPU.

TURNS: the limit for two versions in turns is counted from neighbouring launches of one version that were made before
the session (turns_there), so the change itself has no part in it. It decides only where it is tighter than the place's
night limit. Require both orders, free starting clocks and agreement across at least two nights.
A change of build, options or counted reply starts a new history (lab_pairs.way).

SIGNS: by_signs checks pairs from at least two nights, with each version first at least SIGNS_FIRST times.
Before the final look, require at least SIGNS_ALL unanimous pairs. At the first look with three or more nights, SIGNS_BUT_ONE pairs
or more and both order counts met, allow one dissent and stop. In either case the median must pass SIGNS in
the same direction. Later evidence can withdraw the call.

Two things could make pairs agree though the versions are alike, and both are looked at on each phone, in the way of measuring at hand.
Launches could go one way together for a night: leans() holds every two pairs of one night of one version against each other, and from LEAN percent
the same way on (50 by chance) the signs say nothing there. It needs LEAN_NIGHTS nights and LEAN_LEAST such comparisons first, and it reads the newest
LEAN_NEWEST nights. It cannot see what sticks to one side of the pairs, since those launches have only one side. The one
such thing known is the folder a build starts from: where the two sides start from unlike ones, one version has to have run from both in turns
first, FOLDER_PAIRS pairs from two nights, with the middle one under FOLDER percent for both speeds and not all of them one way (folders_alike).

A move is a ratio. From 100 to 150 and from 150 to 100 (-33.3 percent) is one swing, and two measurements of one version have no
order; so sizes and limits are swings (swing: the rise it is one way round), and a loss is held against the loss of the same
swing (least). Wait for another night when the single-night limit reaches DOUBLED, because variation within one version can mimic a large change.

What it cannot see: the file also says how many of the comparisons would have shown a real loss of 10 and of 20 percent, on
one night (`seen`) and on each of two nights (`apart`). Where blind() is true, more than half of the losses of 20 percent
are missed (prefill on the phones' CPUs first of all): there "no change" says nothing.

  where = device, changed.processor(platform, arm), changed.runtime(arm), task, "decode"
  v = changed.verdict([(start of the first run, old, new), ...], platform, where)      # old / new: dict(median, low, high, n)
  v["sign"], v["one_night"]                                 # -1 slower, 1 faster, 0 not called; True: one session so far
  changed.words(v)                                          # what stands beside the number

verdict() looks up every limit of the place itself. No table, page, list or command hands it one: with a limit left out in one of them,
one number would be called there and not in the others. judged() takes limits as numbers and is for count_moves.py, which makes them,
and for the tests.

The first answer after a program starts holds work that is done once per start, and on a phone it is often the only one on record.
Two versions are compared on it when both were timed on it, never with a later answer, and one session calls no change of it,
however large: verdict(..., first=True).

On the CPU of a device-lab phone two versions that ran in turns inside one job are read pair by pair (in_turns): lab_pairs.py says
whether a session shows a difference, and no limit of the place is laid against it. That limit is how far two separate sessions
of one version lie apart; the two launches of a pair share what moves between sessions. One session alone calls nothing there.

Two versions that never ran in one session are another question (regression_rule.confirmed): there the day is held against the day as
much as the version against the version, and one night can read low by itself. A move between them is a change when each version has
NIGHTS_EACH nights or more and every number of the one, over its newest NIGHTS_READ nights, lies beyond every number of the other by
more than the limit. Before that it is told as not confirmed, and the next session has to run both. Where a session has fewer than
MIN_RUNS counted runs, thin() is asked there too.
"""
import datetime
import functools
import itertools
import json
import math
import re
import statistics
from fractions import Fraction
from pathlib import Path

import lab_pairs

MIN_RUNS = 3
NEW_NIGHT = 12         # hours from the first start of one set of runs to that of the next: from here on they count as two
ONE_NIGHT = 5.0        # percent; also the limit of scripts/regression_rule.py (SPREAD_FLAG), which reads it here
MORE_NIGHTS = 3.0      # percent, what each of the two nights that decide has to show, but at a restless place
NIGHTS_EACH = 2        # two versions measured on different days: so many nights of each before a move between them is called, and anybody is told
NIGHTS_READ = 3        # and so many of the newest nights of each are read, at most (regression_rule.lies_beyond)
RESTLESS = 8.0         # percent, a swing: a place where one version alone moves further; there each of them has to pass its limit
JUMP = 20.0         # percent: what one session shows and only the second night can decide is told at once from here on, for every runtime and both
#                     directions. This sets when a person is called.
DOUBLED = 100.0        # percent, a swing: from here on one night judges nothing
THIRD = 50.0           # percent, a swing: a loss of a third of one version against its own earlier sessions is enough where the place's limit is
#                        higher.
WRONG = 0.05           # the share of one version's own moves that may pass the limit of a place
MIN_PAIRS = 15         # fewer comparisons than this say nothing about a place
ONE_NIGHT_WORDS = "one session so far"
COUNTED = {2: "two", 3: "three", 4: "four", 5: "five", 6: "six", 7: "seven", 8: "eight", 9: "nine", 10: "ten"}
RESTLESS_WORDS = "too small to tell: one version alone moves as far here"
TURNS = 0.1            # the share of the differences between neighbouring launches of one version that may pass the limit for pairs of a place
TURNS_LEAST = 30, 5    # differences and nights: with fewer a place has no limit for pairs
TURNS_BROKEN = 0.03    # one version called by three pairs of its own more often than this: the limit was too small
SIGNS = 3.0            # percent: what the middle one of all pairs has to pass where their directions decide (by_signs)
SIGNS_ALL = 8          # unanimous pairs required from the second night on
SIGNS_BUT_ONE = 12     # minimum pairs at the final look, from the third night on, with at most one dissent
SIGNS_FIRST = 2        # pairs at least in which each version ran first
LEAN = 56.0            # percent of the comparisons of two pairs of one night that point the same way: from here on launches lean (leans)
LEAN_LEAST = 60        # comparisons, and
LEAN_NIGHTS = 2        # nights, before anything is said about it
LEAN_PAIRS = 4         # a night with fewer pairs does not count
LEAN_NEWEST = 14       # nights that are read
FOLDER = 1.0           # percent: one version from two folders is alike under it (folders_alike)
FOLDER_PAIRS = 8
THIN_RUNS = 2          # counted runs on a side: with fewer, no size of a change says anything
THIN_WRONG = 0.005     # the share of one version's own moves, cut down to THIN_RUNS runs a side, that may pass the limit of a thin change
FEW_WORDS = f"cannot tell: fewer than {MIN_RUNS} counted runs"
FIRST_WORDS = "one session so far, and a change of the first answer after the start needs a second one"
OVERLAP_WORDS = "the runs of the two versions overlap"
THIN_WORDS = f"fewer than {MIN_RUNS} counted runs on a side, but a larger change than one version shows by itself"
MOVES = Path(__file__).resolve().parent / "data/version_moves.json"

RUNTIMES = (("litert-lm", "LiteRT-LM"), ("llama.cpp", "llama.cpp"), ("mlx", "MLX"), ("executorch", "ExecuTorch"),
            ("onnxruntime", "ONNX Runtime"), ("core-ai", "Core AI"))

# kinds of machine: a limit counted over all of them hides on a phone what only a Mac does by itself
MACHINES = {"android": "phone", "ios": "phone", "mac": "Mac", "windows": "PC", "linux": "Linux"}

_places, _thin = {}, {}
LAUNCHES = {}       # count_moves.neighbours() of the records at hand (learn); empty: the runs decide everywhere
DIRECTIONS, FOLDERS, _leaned = {}, {}, {}       # count_moves.directions() and folders(); without the first one the signs say nothing


def processor(platform, arm):
    """CPU, GPU or NPU: where an arm of the summary (`runtime`) computes on a platform."""
    if platform in ("mac", "ios"):
        return ("CPU" if arm.endswith("-cpu") or "xnnpack" in arm or "ynnpack" in arm else
                "NPU" if arm.endswith(("npu", "ane")) else "GPU")
    return "NPU" if "npu" in arm or "qnn" in arm else "GPU" if any(x in arm for x in ("gpu", "cuda", "vulkan")) else "CPU"


def runtime(arm):
    """The runtime of an arm, as scripts/data/version_moves.json names it; None for one it does not count."""
    return next((name for stem, name in RUNTIMES if arm.startswith(stem)), None)


def prompt(task):
    return "short" if task == "short-chat" else "long"


def percent(old, new):
    """The change of the new median against the old one, to the one decimal shown; None without both. Rounded once, from the exact
    quotient: a check that writes the formula another way gets the same decimal, also where the change lies half way between two."""
    return float(round((Fraction(new["median"]) / Fraction(old["median"]) - 1) * 100, 1)) if old and new else None


def tells(old, new):
    """Whether both sides have enough counted runs to say anything."""
    return bool(old and new) and min(old["n"], new["n"]) >= MIN_RUNS


def apart(old, new, runs=MIN_RUNS):
    """1 when every run of the new version is above every run of the old one, -1 when below, else 0; 0 too with fewer than `runs`
    counted runs on a side."""
    if not (old and new) or min(old["n"], new["n"]) < runs:
        return 0
    return 1 if new["low"] > old["high"] else -1 if new["high"] < old["low"] else 0


def thin(old, new, limit):
    """What a comparison with fewer than MIN_RUNS counted runs on a side still shows: 1 or -1 when each side has THIN_RUNS or more,
    the runs do not overlap and the change is past `limit` (thin_limit's), else 0; 0 too where both sides have enough runs."""
    if tells(old, new) or limit is None:
        return 0
    way = apart(old, new, THIN_RUNS)
    return way if way and abs(percent(old, new)) > needed(least(limit, way, 2 * ONE_NIGHT)) else 0


def moment(start):
    """A start as an instant: a datetime, or its ISO text; one without an offset is UTC. A day alone is refused: it does not
    say how far two nights lie apart."""
    if isinstance(start, str):
        if "T" not in start and ":" not in start:
            raise ValueError(f"a measurement needs the time of its first run, not a day: {start!r}")
        start = datetime.datetime.fromisoformat(start.replace("Z", "+00:00"))
    return start if start.tzinfo else start.replace(tzinfo=datetime.timezone.utc)


def nights(starts):
    """Which night each start belongs to, counted from 0, in the order given. This is the one place that cuts nights: a table with
    one point a night takes its points from here, not from a UTC day, which can hold two nights (05:10 and 23:10) and cut one in
    two. starts: when each measurement began; a session that runs longer than NEW_NIGHT is one start, not its runs."""
    starts, first, night, out = [moment(s) for s in starts], None, -1, {}
    for at in sorted(starts):
        if first is None or at - first >= datetime.timedelta(hours=NEW_NIGHT):
            first, night = at, night + 1
        out[at] = night
    return [out[at] for at in starts]


def swing(old, new):
    """The size of a change as the rise it is one way round, in percent: 100 -> 150 and 150 -> 100 are both 50."""
    a, b = sorted((old["median"], new["median"]))
    return (b / a - 1) * 100 if a else float("inf")


def least(limit, percent, floor=ONE_NIGHT):
    """The percent that a change of this direction has to pass at a limit: a loss is the same swing seen from the other side."""
    return max(floor, limit if percent > 0 else limit / (1 + limit / 100))


def needed(percent):
    """A limit rounded up to the one decimal that a change is shown with."""
    return math.ceil(round(percent * 10, 6)) / 10


def move_limit(pairs, sizes):
    """The swing a change must pass where `pairs` comparisons of one version fell apart by `sizes` (swings): all but WRONG of
    the comparisons stay at or below it."""
    allowed = int(WRONG * pairs)
    return sorted(sizes, reverse=True)[allowed] if len(sizes) > allowed else 0.0


OWN_TABLES = {}     # device -> results folder, assigned by render_leaderboard.use_results


def table_for(device, shared):
    folder = OWN_TABLES.get(device)
    if folder:
        path = Path(folder) / Path(shared).name
        if path.is_file():
            return path
    return shared


@functools.cache
def folder_moves(path):
    data = json.loads(path.read_text(encoding="utf-8"))
    return ({(p["device"], p["processor"], p["runtime"], p["prompt"], p["metric"]): p for p in data["places"]},
            {(p["machine"], p["processor"], p["metric"]): p["limit"] for p in data.get("thin", ())})


def own_moves():
    """The file for the counts of your own devices, beside the shared one."""
    return MOVES.with_name("version_moves.local.json")


def places():
    if not _places:
        _places.update(folder_moves(MOVES)[0])
        if own_moves().exists():
            shared = {k[0] for k in _places}
            _places.update({k: p for k, p in folder_moves(own_moves())[0].items() if k[0] not in shared})
    return _places


def place(device, processor, runtime, task, metric):
    """The count of a place: the runtime's own before that of all runtimes; None for a place without history."""
    where = lambda who: (device, processor, who, prompt(task), metric)
    path = table_for(device, MOVES)
    table = places() if path == MOVES else folder_moves(path)[0]
    return table.get(where(runtime)) or table.get(where(None))


def known(*where):
    return place(*where) is not None


def place_limit(*where):
    """The swing one night must pass on a place: ONE_NIGHT, or the place's own moves where they are larger. Without history: the
    largest limit of any device for that processor, prompt and speed (of any processor where none has a count, as for an NPU)."""
    p, (_, processor, _, task, metric) = place(*where), where
    others = [x for x in places().values() if (x["prompt"], x["metric"]) == (prompt(task), metric)]
    found = [p] if p else [x for x in others if x["processor"] == processor] or others
    return max([ONE_NIGHT, *(move_limit(x["pairs"], x["sizes"]) for x in found)])


def night_limit(*where):
    """The swing that each of the two sessions that decide has to pass on a place: MORE_NIGHTS, or the place's own limit where that is
    over RESTLESS. A place without history gets MORE_NIGHTS: what other devices do is no reason to pass over two sessions that agree."""
    own = place_limit(*where) if known(*where) else MORE_NIGHTS
    return own if own > RESTLESS else MORE_NIGHTS


def learn(neighbours, directions=(), folders=()):
    """What launches of one version did on the phones of the bench: count_moves.learnt(), for turns_limit and by_signs."""
    for known, new in ((LAUNCHES, neighbours), (DIRECTIONS, directions), (FOLDERS, folders), (_leaned, ())):
        known.clear()
        known.update(new)


def turns_known(launches):
    """dict(differences, nights, starts, limit) of what neighbouring launches of one version did at one place. Only those known to have
    begun at a free clock count where TURNS_LEAST of them are there, else all of them. limit: None with fewer than TURNS_LEAST."""
    enough = lambda by: sum(map(len, by)) >= TURNS_LEAST[0] and len(by) >= TURNS_LEAST[1]
    size = lambda by: max(ONE_NIGHT, math.ceil(round(sorted(sum(by, []), reverse=True)[int(TURNS * sum(map(len, by)))] * 10, 6)) / 10)
    for starts in ("free", "not recorded"):
        found, by_night = [x for x in launches if x[2] or starts != "free"], {}
        for night, (_, one, _) in zip(nights([at for at, *_ in found]), found):
            by_night.setdefault(night, []).append(one)
        by = [by_night[night] for night in sorted(by_night)]
        if enough(by):
            break
    out = dict(differences=len(found), nights=len(by), starts=starts, limit=size(by) if enough(by) else None)
    before, newest = by[:-TURNS_LEAST[1]], by[-TURNS_LEAST[1]:]
    if enough(before) and by_chance(sum(one > size(before) for one in sum(newest, [])) / sum(map(len, newest))) > TURNS_BROKEN:
        out["limit"] = max(out["limit"], size(newest))
    return out


def turns_there(where, way, before=None):
    """turns_known() of a place and a way of measuring, from the nights before that moment."""
    device, processor, runtime, task, metric = where
    return turns_known([x for x in LAUNCHES.get((device, processor, runtime, prompt(task), metric, way), []) if before is None or x[0] < before])


def turns_limit(where, way, before=None):
    """The swing that the middle pair of launches has to pass where two versions ran in turns on a phone of the bench. None: the runs of
    both sides decide there (verdict), because two sessions of one version lie no further apart than its neighbouring launches do, or
    because too few of those are known."""
    own = turns_there(where, way, before)["limit"]
    return own if own is not None and own < night_limit(*where) else None


def by_chance(share):
    """How often three pairs of launches of ONE version all point one way with the middle one past a limit that this share of the
    single differences passes: one of the two ways in 2 of 8 cases, and two of the three past it."""
    return (3 * share ** 2 - 2 * share ** 3) / 4


def thin_limit(platform, processor, metric, device=""):
    """The swing that a change must pass where a side has fewer than MIN_RUNS counted runs (thin); metric: "prefill", "decode" or
    "memory". A kind of machine (MACHINES) with too few comparisons of one version gets the largest limit that another kind has for
    the processor. None for a processor with too few on every kind: there such a change is never called."""
    if not _thin:
        for p in json.loads(MOVES.read_text(encoding="utf-8")).get("thin", ()):
            _thin[p["machine"], p["processor"], p["metric"]] = p["limit"]
    path = table_for(device, MOVES)
    at = MACHINES.get(platform), processor, metric
    own = folder_moves(path)[1].get(at, _thin.get(at)) if path != MOVES else _thin.get(at)
    return own if own is not None else max((v for (_, *of), v in _thin.items() if of == [processor, metric]), default=None)


def sees(*where, nights=1):
    """The share of real losses of 20 percent that the rule calls on a place after so many nights, the two newest of which have to
    show it; None without history."""
    p = place(*where)
    return None if not p else p["seen"]["20"] / p["pairs"] if nights == 1 else (p["apart"]["20"] / p["pairs"]) ** 2


def blind(*where, nights=1):
    """Whether more than half of the real losses of 20 percent are missed there. Without history nobody knows: False, and
    whoever shows the place says that it has none (known)."""
    share = sees(*where, nights=nights)
    return share is not None and share < 0.5


def night_least(limit, way):
    """The percent that a change of this direction has to pass on each of the two nights that decide. limit: night_limit's."""
    return needed(least(limit, way)) if limit > MORE_NIGHTS else MORE_NIGHTS


def says(old, new, limit=MORE_NIGHTS):
    """What one session says of the newer version: 1 faster, -1 slower, 0 the same, None nothing. limit: night_limit's."""
    if not tells(old, new):
        return None
    way, size = apart(old, new), abs(percent(old, new))
    if way and size > night_least(limit, way):
        return way
    if size > ONE_NIGHT:
        return None
    near = 1 + ONE_NIGHT / 100
    return None if new["low"] * near < old["high"] and new["high"] > old["low"] * near else 0


def together(starts, said):
    """What several sessions say together. starts: when each began; said: the word of each, None = nothing.
    -> (the newest word, or None; which sessions say it, the newest first, back to the last one that says another; on how many
    nights they do). A version is faster or slower when that is on two nights or more."""
    newest = [i for i in sorted(range(len(said)), key=lambda i: moment(starts[i]), reverse=True) if said[i] is not None]
    now = said[newest[0]] if newest else None
    alike = list(itertools.takewhile(lambda i: said[i] == now, newest))
    return now, alike, len(set(nights([starts[i] for i in alike])))


def verdict(measurements, platform, where, *, first=False):
    """The word about two versions, for every reader. measurements: [(start of the first run, old side, new side)] of one configuration and
    one number; where: (device, processor, runtime, task, metric), metric "decode", "prefill" or "memory"; first: as in judged.
    -> judged's dict and what was looked up: limit, the swing that a single night has to pass (few: thin_limit's); each, night_limit's;
    known, whether the place has a history. The memory of one version hardly moves, and has no count for each place here: ONE_NIGHT."""
    limit, each, has = (ONE_NIGHT, MORE_NIGHTS, True) if where[-1] == "memory" else (place_limit(*where), night_limit(*where), known(*where))
    few_limit = thin_limit(platform, where[1], where[-1], where[0])
    found = judged(measurements, limit, few_limit, each=each, first=first)
    return dict(found, limit=few_limit if found["few"] and found["sign"] else limit, each=each, known=has)


def complete(measurements):
    """Whether two versions met often enough in one session for "no difference seen": in as many sessions and pairs of runs as a place takes
    for a limit of its own (TURNS_LEAST). Before that a small difference is one "so far"."""
    enough = [(start, min(old["n"], new["n"])) for start, old, new in measurements if tells(old, new)]
    return len(set(nights([start for start, _ in enough]))) >= TURNS_LEAST[1] and sum(n for _, n in enough) >= TURNS_LEAST[0]


def own_limit(*where):
    """The swing by which a session of one version has to lie below an earlier one of the same version: the place's limit, or a THIRD."""
    return min(place_limit(*where), THIRD)


def against_itself(measurements, where):
    """The same for sessions of one version, each held against an earlier one of its own: own_limit for one night."""
    limit = own_limit(*where)
    return dict(judged(measurements, limit, each=min(night_limit(*where), limit)), limit=limit)


def whole_task(measurements, *where):
    """verdict() for the time of a whole task, its prompt and its reply. where: (device, processor, runtime, task). The larger one of the limits of its two speeds counts."""
    return judged(measurements, max(place_limit(*where, metric) for metric in ("prefill", "decode")))


def judged(measurements, limit, few_limit=None, *, each=MORE_NIGHTS, first=False):
    """verdict() with its limits as numbers. measurements: [(start of the first run, old side, new side)] of one configuration and one speed; limit: place_limit's;
    few_limit: thin_limit's, for the measurements with fewer than MIN_RUNS runs on a side, which count only where no other is there;
    each: night_limit's; first: both sides are first answers after the start, of which one night calls nothing.
    -> dict(sign: 1 faster, -1 slower, 0 not called; word: what the newest session that says anything says, None without one; nights: on
    how many nights in a row that is said, without a word how many have enough runs; alike: the places of the sessions that say the word in measurements, the newest first; one_night: called on what the newest night alone shows; under: the percent that a change did not pass although its runs are apart, else None; open: one night cannot
    judge this place, and a second one that says the same is not there; restless: several nights lie one way, and none further than the
    place moves by itself; few: no measurement has enough runs; first: as given)."""
    now, alike, same_word = together([start for start, _, _ in measurements], [says(old, new, each) for _, old, new in measurements])
    found = dict(sign=0, word=now, alike=alike, nights=same_word, one_night=False, under=None, open=False, restless=False, few=False, first=first)
    enough = [m for m in measurements if tells(*m[1:])]
    if not enough:
        signs = {thin(old, new, few_limit) for _, old, new in measurements}
        sign = signs.pop() if len(signs) == 1 and not first else 0
        return dict(found, sign=sign, one_night=bool(sign), few=True)
    if now and same_word > 1:
        return dict(found, sign=now)
    count = len(set(nights([start for start, _, _ in enough])))
    # what one night shows; where it says "the same" or nothing, a single night still states what a small change did not pass, and so
    # do several nights that all lie the same way at a restless place
    signs = {apart(old, new) for _, old, new in enough}
    restless = count > 1 and now is None and each > MORE_NIGHTS and len(signs) == 1 and 0 not in signs
    way = now or (signs.pop() if restless or count == len(signs) == 1 else 0)
    # the medians of runs that lie apart lie the same way, so the sign of the runs is the sign of the change. The number judged is the
    # one shown, against a limit of one decimal too: with a limit of 5.7 percent no "+5.7 %" is called and no "-5.4 %" (the same swing),
    # whatever stands behind the decimal. So no comparison that a place's limit was counted from is called by its rounding
    large = bool(now) and not first and limit < DOUBLED and all(abs(percent(*measurements[i][1:])) > needed(least(limit, now)) for i in alike)
    return dict(found, sign=now if large else 0, nights=same_word if now else count, one_night=large, under=least(limit, way) if way and not large else None,
                open=limit >= DOUBLED and not restless and (count == 1 or bool(way)), restless=restless)


def word(launches, read):
    """What one session on a lab phone says of the newer version: 1 faster, -1 slower, 0 the same: enough pairs count, and the
    middle one lies within lab_pairs.APART. None = it says nothing: too few pairs count, or they lie further apart than that in
    both directions, or the side that is ahead ran first in every pair. read: lab_pairs.verdict of its launches."""
    if read.faster is not None:
        return 1 if read.faster else -1
    near = 1 + lab_pairs.APART / 100
    if not read.decided or max(read.ratio, 1 / read.ratio) > near:
        return None
    speed = {(x["round"], x["side"]): x["value"] for x in launches if x["round"] not in read.left_out}
    ratios = [speed[n, 1] / speed[n, 0] for n, side in speed if side]
    return None if min(ratios) < 1 / near and max(ratios) > near else 0


def pairs_limit(launches, *where):
    """turns_limit() of one session, from its launches: what was known before it began, for the one way in which all of them were measured.
    None: its runs decide. So the way in which a session is read is fixed before it, and a page adds the sessions of each way up by
    themselves: the newest one that says anything has the word, and a called change stands while the other way says the same."""
    ways = {x["way"] for x in launches}
    return turns_limit(where, ways.pop(), min(moment(x["at"]) for x in launches)) if len(ways) == 1 else None


def own_turns(sessions, *where):
    """in_turns() for the sessions of a phone of the bench that have a limit for pairs, each held against its own (pairs_limit), with the
    `limit` of the session it shows."""
    limits = [pairs_limit(launches, *where) for launches in sessions]
    found = in_turns(sessions, limits, own=True)
    return dict(found, limit=limits[found["shown"]])


def turns_missing(sessions, *where):
    """Why the runs decide although the versions ran in turns, for a place where the pairs could see more; "" elsewhere."""
    if not sessions:
        return ""
    began, newest = max(((min(moment(x["at"]) for x in launches), launches) for launches in sessions), key=lambda s: s[0])
    ways = {x["way"] for x in newest}
    if len(ways) != 1:
        return f"Pairs of launches are not compared: {ways_apart(newest)}."
    if said := _signs_missing(sessions, where):
        return said
    if night_limit(*where) <= ONE_NIGHT:
        return ""
    known = turns_there(where, *ways, began)
    return "" if known["limit"] else (
        f"Compared session with session. Pairs of launches inside one session decide only after {TURNS_LEAST[1]} sessions and {TURNS_LEAST[0]} pairs of one "
        f"version measured this way; so far {known['nights']} and {known['differences']}.")


def ways_apart(launches):
    """What keeps the launches of two versions apart, where they were not measured in one way (lab_pairs.way). A record that does not hold
    the command says nothing of the options, so nobody can say that they were other ones."""
    lost = list(dict.fromkeys(x.get("engine") or "one of the versions" for x in launches if x.get("command") is False))
    if lost and any(x.get("command") for x in launches):
        return f"the records of {' and '.join(lost)} do not hold the command that started the engine"
    parts = lambda way: [one for part in (way or "").split(", ") if part for one in (re.findall(r"-\S+ \S+", part) or [part])]      # noqa: E731
    old, new = (list(dict.fromkeys(part for x in launches if x["side"] == side for part in parts(x["way"]))) for side in (0, 1))
    one, other = [part for part in old if part not in new], [part for part in new if part not in old]
    said = " and ".join(", ".join(parts) or "none" for parts in (one, other))
    return f"the two versions {'ran with other options' if all(part.startswith(('-', 'threads-')) for part in one + other) else 'were not measured alike'} ({said})"


def turns_words(found):
    """What pairs of launches say of the newer version, in a sentence. found: in_turns' or by_signs'."""
    if "signs" in found:
        return _signs_words(found)
    last, way = found["last"], found["sign"] or found["way"]
    size = f"{100 * abs(last.ratio - 1):.1f} %" if last.ratio else ""
    if found["sign"]:
        return f"{'Faster' if way > 0 else 'Slower'}: by {size} in the middle pair, in {COUNTED.get(found['sessions'], found['sessions'])} sessions."
    if way:
        so_far = ("One session so far; it takes two." if found["sessions"] == 1 else
                  f"{found['sessions']} sessions less than {NEW_NIGHT} hours apart so far; it takes two further apart.")
        return f"Not decided yet: {'faster' if way > 0 else 'slower'} in {last.counted} of {last.counted} pairs, by {size} in the middle one. {so_far}"
    if not last.decided:
        return (f"Not decided: {'only ' + str(last.counted) if last.counted else 'no'} pair{'s' * (last.counted > 1)} "
                f"count{'s' * (last.counted < 2)}, and it takes {lab_pairs.MIN_PAIRS}.")
    if found["word"] == 0:
        return f"The same: the middle pair is not more than {lab_pairs.APART:g} % apart."
    return "Too small to tell: the same version alone moves this much between launches here." if found["small"] else f"No answer: {last.why}."


def _measured(launches):
    """(the way in which all launches of a session were measured, None where there are several; when it began)."""
    ways = {x["way"] for x in launches}
    return ways.pop() if len(ways) == 1 else None, min(moment(x["at"]) for x in launches)


def _newest(sessions):
    return max(range(len(sessions)), key=lambda i: _measured(sessions[i])[1])


def pairs_that_count(launches):
    """[(when it began, how many times as fast side 1 was as side 0, the side that ran first)] of the pairs of one session on a phone of the
    bench that count (lab_pairs.verdict), oldest first."""
    out, rounds = lab_pairs.verdict(launches, own=True).left_out, {}
    for x in launches:
        if x["round"] not in out:
            rounds.setdefault(x["round"], []).append(x)
    found = []
    for two in rounds.values():
        first, second = sorted(two, key=lambda x: moment(x["at"]))
        new, old = (first, second) if first["side"] else (second, first)
        found.append((moment(first["at"]), new["value"] / old["value"], first["side"]))
    return sorted(found)


def leans(device, reply, until=None):
    """Do launches of one version point one way together on this phone, for as long as a night lasts? Every two pairs of launches of one night are held against each
    other, the roles of the two in a pair swapped from pair to pair as in a comparison of versions. A night weighs by its pairs less one: by its
    comparisons, one night with many rows would say it alone. -> dict(nights, comparisons, share={speed: percent the same way}, enough, leans)"""
    if (device, reply, until) in _leaned:
        return _leaned[device, reply, until]
    counts, share = [], {}
    for speed, pairs in DIRECTIONS.get((device, reply), {}).items():
        pairs, by_night = sorted(x for x in pairs if until is None or x[0] < until), {}
        for night, (_, way) in zip(nights([at for at, _ in pairs]), pairs):
            by_night.setdefault(night, []).append(way)
        ways = [[way * (-1) ** i for i, way in enumerate(by_night[night])] for night in sorted(by_night)]
        ways = [(some.count(1), some.count(-1)) for some in ways]
        ways = [two for two in ways if sum(two) >= LEAN_PAIRS][-LEAN_NEWEST:]
        counts.append((len(ways), sum(math.comb(sum(two), 2) for two in ways)))
        if ways:
            alike = [sum(math.comb(n, 2) for n in two) / math.comb(sum(two), 2) for two in ways]
            share[speed] = 100 * sum(x * (sum(two) - 1) for x, two in zip(alike, ways)) / sum(sum(two) - 1 for two in ways)
    found = dict(nights=min((n for n, _ in counts), default=0), comparisons=min((n for _, n in counts), default=0), share=share)
    found["enough"] = found["nights"] >= LEAN_NIGHTS and found["comparisons"] >= LEAN_LEAST
    found["leans"] = found["enough"] and max(share.values()) >= LEAN
    _leaned[device, reply, until] = found
    return found


def _leans_from(device, reply, began, known):
    """leans() with the night of the session that began then, or with the first later night that gives enough, as far as it was `known`: what
    is seen only after a call has been made does not take it back."""
    night = datetime.timedelta(hours=NEW_NIGHT)
    later = sorted({min(at + night, known) for pairs in DIRECTIONS.get((device, reply), {}).values() for at, _ in pairs if began < at < known})
    for until in [min(began + night, known), *later]:
        found = leans(device, reply, until)
        if found["enough"]:
            break
    return found


def folders_alike(device, processor, runtime, reply, until=None):
    """Is a build that starts from a folder of its own as fast as from beside the tools? All pairs of one version that ran from both in turns, over all
    rows of the runtime. -> dict(nights, pairs, percent={speed: the middle one, from its own folder}, enough, alike)"""
    found = {speed: sorted(x for x in pairs if until is None or x[0] < until) for speed, pairs in FOLDERS.get((device, processor, runtime, reply), {}).items()}
    middle = {speed: _middle([ratio for _, ratio in pairs]) for speed, pairs in found.items() if pairs}
    out = dict(nights=min((len(set(nights([at for at, _ in pairs]))) for pairs in found.values()), default=0),
               pairs=min(map(len, found.values()), default=0), percent={speed: 100 * (one - 1) for speed, one in middle.items()})
    out["enough"] = out["pairs"] >= FOLDER_PAIRS and out["nights"] >= LEAN_NIGHTS
    out["alike"] = out["enough"] and all(_off(one) < FOLDER for one in middle.values()) \
        and all(min(ratio for _, ratio in pairs) < 1 < max(ratio for _, ratio in pairs) for pairs in found.values())
    return out


def _middle(ratios):
    """The middle one of some ratios; of an even number the one half way between the two, which is the same seen from either side."""
    return math.exp(statistics.median(map(math.log, ratios)))


def _off(ratio):
    """How many percent a ratio is away from 1; a number on a line is on it, whatever the last digits say."""
    return round(100 * abs(ratio - 1), 6)


def _looks(sessions):
    """Every look at the pairs of the sessions that were measured as the newest one was, oldest first, one a session from the second night on, up to
    the last one that counts: dict(shown: which session came last, began, sessions, nights, pairs: pairs_that_count's, ahead: how many
    point the way of most, way, ratio: the middle one, last: no later session is asked, calls)."""
    ways, looks, pairs, starts, formed, left_out = [_measured(launches) for launches in sessions], [], [], [], 0, []
    newest = _newest(sessions)
    if not ways[newest][0]:
        return []
    for i in sorted((i for i, (way, _) in enumerate(ways) if way == ways[newest][0]), key=lambda i: ways[i][1]):
        read = lab_pairs.verdict(sessions[i], own=True)
        some = pairs_that_count(sessions[i])
        formed, left_out = formed + read.formed, left_out + list(read.left_out.values())
        if not some:
            continue
        starts.append(ways[i][1])
        pairs = pairs + some
        up, down = (sum(way * (ratio - 1) > 0 for _, ratio, _ in pairs) for way in (1, -1))
        way, ratio, seen = (up > down) - (up < down), _middle([ratio for _, ratio, _ in pairs]), len(set(nights(starts)))
        swapped = min(sum(first == side for *_, first in pairs) for side in (0, 1)) >= SIGNS_FIRST
        last = seen >= 3 and len(pairs) >= SIGNS_BUT_ONE and swapped
        one_way = max(up, down) == len(pairs) >= SIGNS_ALL and seen >= 2 or last and max(up, down) >= len(pairs) - 1
        looks.append(dict(shown=i, began=ways[i][1], sessions=len(starts), nights=seen, pairs=pairs, ahead=max(up, down), way=way, ratio=ratio, last=last,
                          formed=formed, left_out=list(left_out), calls=bool(way and swapped and one_way and way * (ratio - 1) > 0 and _off(ratio) > SIGNS)))
        if last:
            break
    return looks


def by_signs(sessions, *where):
    """What the directions of all pairs of launches say of a newer version on a phone of the bench, by what was known when the last launch of the
    newest of these sessions began: what an earlier page said can be read again, and a proof that comes later is news of the next session. None: they decide nothing (yet, or on this phone). -> in_turns' dict, with
      way      1 or -1 where only the proof is missing that the directions can be trusted here
      said     when the session began that brought this word
      before   True: called before the way of measuring changed, and the pairs of the new way have not decided yet
      signs    dict(pairs, ahead: how many point the way of most, middle: the middle one of all, waits: what the phone has to show first, gone: why a call does not stand, or "")
    The ratio in last is the middle one of all pairs where a change is called, else that of the session shown.
    A call can survive an inconclusive session but must qualify again at the final look in _looks.
    At any stage, at least SIGNS_ALL pairs from at least two later nights overturn the call
    if no more than half point its way. Evidence that the folders differ can also overturn it."""
    looks = _looks(sessions) if sessions else []
    while looks and not (looks[-1]["calls"] or looks[-1]["last"]) and any(look["calls"] for look in looks):
        looks.pop()
    if not looks or not (looks[-1]["calls"] or looks[-1]["last"]):
        return _called_before(sessions, where)
    device, processor, runtime = where[:3]
    now, newest = looks[-1], max(began for _, began in map(_measured, sessions))
    known, way = max(moment(x["at"]) for x in sessions[_newest(sessions)]), _measured(sessions[now["shown"]])[0]
    alike = [launches for launches in sessions if _measured(launches)[0] == way]
    reply = alike[0][0].get("reply")
    if (device, reply) not in DIRECTIONS:
        return None
    # the call stands from the first look on that made it and could be trusted
    states = [_leans_from(device, reply, look["began"], known) for look in looks if look["calls"] or look is now]
    trusted = any(state["enough"] and not state["leans"] for state in states)
    if not trusted and any(state["leans"] for state in states):
        return None
    waits, gone = "" if trusted else _lean_words(states[-1]), ""
    if {x.get("own_folder") for launches in alike for x in launches} not in ({True}, {False}):
        folder = folders_alike(device, processor, runtime, reply, known)
        if folder["enough"] and not folder["alike"]:
            gone = "one version alone is not as fast from the folder that the newer one starts from"
        waits = waits or ("" if folder["alike"] else _folder_words(folder))
    if (waits or gone) and not now["calls"]:
        return None
    shown, ratio, said = now["shown"], now["ratio"], newest if gone else now["began"]
    since = [i for i, launches in enumerate(sessions) if _measured(launches)[0] == way and _measured(launches)[1] > now["began"] and pairs_that_count(launches)]
    later = [ratio for i in since for _, ratio, _ in pairs_that_count(sessions[i])]
    ahead = sum(now["way"] * (ratio - 1) > 0 for ratio in later)
    if now["calls"] and not waits and len(later) >= SIGNS_ALL and len(set(nights([_measured(sessions[i])[1] for i in since]))) >= 2 and 2 * ahead <= len(later):
        gone = (f"{'faster' if now['way'] > 0 else 'slower'} in {now['ahead']} of {len(now['pairs'])} pairs of launches up to {now['began'].day} {now['began']:%B}, "
                f"but in {ahead or 'none'} of the {len(later)} since then")
        shown = max(since, key=lambda i: _measured(sessions[i])[1])
        said = _measured(sessions[shown])[1]
    sign, way = (now["way"] if now["calls"] and not waits and not gone else 0), (now["way"] if waits and not gone else 0)
    if not sign:
        ratio = _middle([one for _, one, _ in pairs_that_count(sessions[shown])])
    last = lab_pairs.Verdict((1 if now["way"] > 0 else 0) if sign or way else None, True, ratio, len(now["pairs"]), now["formed"],
                             dict(enumerate(now["left_out"], 1)), "")
    found = dict(sign=sign, way=way, word=sign or way, nights=now["nights"], sessions=now["sessions"], shown=shown, last=last, limit=SIGNS, small=False, said=said,
                 before=False, signs=dict(pairs=len(now["pairs"]), ahead=now["ahead"], middle=now["ratio"], waits=waits, gone=gone))
    return dict(found, why="" if sign or way else _signs_words(found).rstrip("."))


def _called_before(sessions, where):
    """by_signs() of the sessions before the way of measuring changed, where they called a change. A new way of measuring starts its own count
    of pairs, and what was called stays until something else is seen. So it does where the two versions of the newest session had unlike options."""
    ways = [_measured(launches)[0] for launches in sessions]
    newest = ways[_newest(sessions)] if sessions else None
    older = [i for i, way in enumerate(ways) if way and way != newest]
    found = by_signs([sessions[i] for i in older], *where) if older else None
    return dict(found, shown=older[found["shown"]], before=True) if found and found["sign"] else None


def _some(count, what):
    return f"{COUNTED.get(count, count) if count > 1 else 'one' if count else 'no'} {what}{'s' * (count != 1)}"


def _lean_words(state):
    return (f"First this phone has to show that its launches do not point one way by themselves: that takes {LEAN_NIGHTS} nights and {LEAN_LEAST} "
            f"comparisons of launches of one version; so far {state['nights']} and {state['comparisons']}.")


def _folder_words(folder):
    return (f"The two versions start from unlike folders here, and first one version has to show that this makes no difference: that takes "
            f"{FOLDER_PAIRS} pairs from {LEAN_NIGHTS} nights; so far {folder['pairs']} from {folder['nights']}.")


def _signs_words(found):
    said, way = found["signs"], found["sign"] or found["way"]
    if said["gone"]:
        return f"{said['gone'][0].upper()}{said['gone'][1:]}."
    size, them = f"{100 * abs(said['middle'] - 1):.1f} %", f"{said['ahead']} of {said['pairs']} pairs"
    if way:
        word = "faster" if way > 0 else "slower"
        return (f"Not decided yet: {word} in {them}, by {size} in the middle one. {said['waits']}" if said["waits"] else
                f"{word.capitalize()}: in {them}, by {size} in the middle one, in {_some(found['sessions'], 'session')}.")
    if said["ahead"] < said["pairs"] - 1:
        return f"No order: {them} of launches point one way in {_some(found['sessions'], 'session')}, and it takes {said['pairs'] - 1}."
    return f"Too small to tell: {them} of launches point one way in {_some(found['sessions'], 'session')}, but the middle one is not more than {SIGNS:g} % apart."


def _signs_missing(sessions, where):
    """What the pairs of launches lack for their directions to decide; "" where these say nothing on the phone, or have said all."""
    looks = _looks(sessions)
    device, reply = where[0], sessions[_newest(sessions)][0].get("reply")
    if (device, reply) not in DIRECTIONS or leans(device, reply)["leans"] or looks and (looks[-1]["last"] or looks[-1]["calls"]):
        return ""
    so_far = f"{looks[-1]['ahead']} of {len(looks[-1]['pairs'])} from {_some(looks[-1]['nights'], 'session')}" if looks else "no pair"
    return (f"Pairs of launches decide once {SIGNS_ALL} of {SIGNS_ALL} from two sessions, or all but one of {SIGNS_BUT_ONE} from three, point one way; "
            f"so far {so_far}.")


def _last_night(by_speed):
    """(when the newest night of these pairs began, when its last pair did)."""
    found = sorted(at for pairs in by_speed.values() for at, _ in pairs)
    night = nights(found)
    return found[night.index(night[-1])], found[-1]


def _folder_percent(state):
    return ", ".join(f"{state['percent'][speed]:+.1f} % {word}" for speed, word in (("prefill", "prompt"), ("decode", "reply")) if speed in state["percent"])


def signs_lines(since=None):
    """One line for each phone: may the directions of its pairs decide, in the newest way of measuring? since: only what the newest night
    has taken away, where it went on after that moment, for a sheet that says it once."""
    lines, newest, by_phone = [], {}, {}
    for (device, reply), by in DIRECTIONS.items():
        at = max((at for pairs in by.values() for at, _ in pairs), default=None)
        if at and (device not in newest or at > newest[device][0]):
            newest[device], by_phone[device] = (at, reply), by
    for device, (at, reply) in sorted(newest.items()):
        now = leans(device, reply)
        share = ", ".join(f"{now['share'][speed]:.0f} % of the {word}" for speed, word in (("prefill", "prompts"), ("decode", "replies")) if speed in now["share"])
        checked = [key for key in sorted(FOLDERS) if (key[0], key[3]) == (device, reply)]
        if since is not None:
            last = _last_night(by_phone[device])
            if last[1] >= since and now["leans"] and not leans(device, reply, last[0])["leans"]:
                lines.append(f"{device}: since the night of {last[1]:%m-%d} launches of one version point one way together ({share} the same way, the line is "
                             f"{LEAN:g} %), so the directions of pairs decide nothing there until that passes; the limits and the whole sessions do")
            for key in checked:
                last = _last_night(FOLDERS[key])
                unlike = [one["enough"] and not one["alike"] for one in (folders_alike(*key), folders_alike(*key, last[0]))]
                if last[1] >= since and unlike == [True, False]:
                    lines.append(f"{device}: {key[2]} is not as fast from a folder of its own as from beside the tools ({_folder_percent(folders_alike(*key))}), so the "
                                 "directions of pairs decide nothing there between two versions that start from unlike folders")
            continue
        word = (f"no, launches lean: {share} the same way" if now["leans"] else f"yes, {share} the same way in {now['nights']} nights" if now["enough"] else
                f"not yet, {now['nights']} of {LEAN_NIGHTS} nights and {now['comparisons']} of {LEAN_LEAST} comparisons")
        for key in checked:
            one = folders_alike(*key)
            word += f"; {key[2]} from its own folder: {_folder_percent(one)} in {one['pairs']} pairs, " + ("alike" if one["alike"] else "a difference" if one["enough"] else "not enough yet")
        lines.append(f"{device} ({reply}): {word}")
    return lines


def in_turns(sessions, apart=lab_pairs.APART, own=False):
    """Two versions that ran in turns on a phone. sessions: for each the launches of its job (lab_pairs.launch, side 0 = the older
    version); apart: what the middle pair has to pass, one number or one for each session; own: a phone of the bench (own_turns). Every
    session says one word (word()), and together() adds them up. -> dict:
      sign    1 faster, -1 slower, else 0
      way     the same for a word that is on one night only; else 0
      word    the newest word: 1, -1, 0 the same, None when no session says anything
      nights, sessions   how many say that word, back to the last one that says another
      shown   which session to show: the newest one that says faster or slower where that is the word, else the newest one
      last    the lab_pairs.Verdict of that session; small = all its pairs one way, but not past the limit
      said    when the newest session that says the word began; without a word, when the newest one did
      why     the reason of a 0 in both, for a reader"""
    each = apart if isinstance(apart, list) else [apart] * len(sessions)
    read = [lab_pairs.verdict(launches, apart=limit, own=own) for launches, limit in zip(sessions, each)]
    starts = [min(moment(x["at"]) for x in launches) for launches in sessions]
    said = [word(launches, one) for launches, one in zip(sessions, read)]
    now, alike, count = together(starts, said)
    sign = now if now and count > 1 else 0
    shown = alike[0] if now else starts.index(max(starts))      # a session that says nothing after it hides no word
    way, last = now if now and not sign else 0, read[shown]
    small = last.decided and last.faster is None and last.why.startswith("the middle pair") and said[shown] is None
    why = ("" if sign or way else f"the middle pair of launches is not more than {lab_pairs.APART:g} % apart" if said[shown] == 0
           else RESTLESS_WORDS if small          # all pairs one way, and less than one version shows by itself
           else last.why.replace(f"not decided yet ({lab_pairs.TOO_FEW})", lab_pairs.TOO_FEW))
    return dict(sign=sign, way=way, word=now, nights=count, sessions=len(alike), shown=shown, last=last, small=small,
                said=starts[alike[0]] if alike else max(starts), why=why)


def no_history(under):
    """Why a change on a place without history is not called after one night. under: the percent it had to pass."""
    return f"not enough history on this device yet, so a change counts only above {under:.0f} %, what the most restless device we know needs"


def cannot_judge(has_history=True):
    return ("one session cannot judge this: one version alone has doubled or halved here" if has_history else
            "one session cannot judge this: there is not enough history on this device yet, and on others one version alone has doubled or halved")


def undecided_words(v, measurements):
    """Why two versions whose medians lie more than ONE_NIGHT percent apart are not called: words(), else what their runs say. v: verdict's of
    these measurements. One text for the page and for the sheet of a release."""
    told = [(old, new) for _, old, new in measurements if tells(old, new)]
    lapped = sum(not apart(old, new) for old, new in told)
    if words(v):
        return words(v)
    if v["word"] == 0 and told and apart(*told[-1]):        # a session before this one showed the same speed
        return RESTLESS_WORDS
    return f"the {len(told)} sessions do not agree" if not lapped else OVERLAP_WORDS + (f" in {lapped} of {len(told)} sessions" if len(told) > 1 else "")


def words(v):
    """What stands beside a change that rests on one night, or on too few runs; "" for every other one."""
    has_history = v.get("known", True)
    if v["few"]:
        return THIN_WORDS if v["sign"] else FEW_WORDS
    if v["one_night"]:
        return ONE_NIGHT_WORDS
    if v["restless"]:
        return RESTLESS_WORDS
    if v["under"] is None:
        return ""
    if v["first"]:
        return FIRST_WORDS
    if v["open"]:
        return cannot_judge(has_history)
    return f"{ONE_NIGHT_WORDS}, too small to tell" if has_history else f"{ONE_NIGHT_WORDS}; {no_history(v['under'])}"

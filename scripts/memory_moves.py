#!/usr/bin/env python3
"""May a tool say that a version needs more or less memory than another one, and from which difference on?

  python3 scripts/memory_moves.py [--root DIR] [--until YYYY-MM-DD]     # print the counts
  python3 scripts/memory_moves.py --write                               # and write scripts/data/memory_moves.json
  python3 scripts/memory_moves.py --check                               # count again up to the file's own day; exit 1 = a difference

Every program asks the same two questions:

  line, counted = memory_moves.line_for(platform, device, runtime, model_id, task, state, way)      # percent, or None = no word there
  memory_moves.moved(olds, news, line)                                                              # percent (+ = more memory), or None

counted: False where there are too few pairs to know how far the number moves there by itself. The line is then UNCOUNTED percent, and whoever
shows the change says it in grey, with NOT_COUNTED beside it. limit() is the line of the counted places alone.

olds and news are the memory numbers of the sessions of each side, two or more each, all read in one way (`way`) with the GPU's programs in one
state (`state`): the caller sees to that. The memory moved where the nearest two numbers of the two sides lie more than the line apart, so the
sides do not overlap either. The answer is the difference of the middles.

Both come from the records: how far do sessions of ONE version lie apart (one build, model file, task and prompt text, every recorded setting
the same)? A word on them would be a false alarm.

`groups`: platform, device, runtime, model_id as in results/summary/device-runs.csv, `state` and `way`. A version is tried when it has four
sessions: two against two in every way, and the test speaks where the sides do not overlap and their means lie more than PERCENT apart (looser
than moved(), so a "yes" holds for it too). `sessions`; `versions`: how many have four sessions, the numbers after it are theirs; `pairs`: every
two sessions of one version; `largest`: how far the farthest two lie apart in percent, null = no pair; `draws`: how often two sessions were held
against two others; `false_alarms`: how often the test spoke; `say`: "yes" (it never did), "no" (once or more), "not enough sessions" (no version
has four); `line`: from how many whole percent on moved() never speaks on one of these versions, never under PERCENT (so PERCENT wherever `say` is
"yes"), null = no version has four sessions, or over WIDEST; `last`: the day of the newest session. said() gives the word.

`lines`: what holds for a group without four sessions, from all versions of its `place` (the platform; of Android, the phone's family), runtime,
`form` (text, or a benchmark of set lengths), `state` and `way`. Each version has one voice, however many sessions it has. `pairs`, `middle`,
`nine_of_ten` and `largest`: how far two sessions lie apart, in percent. `line`: nine_of_ten in whole percent, never under PERCENT, and higher
where moved() would still speak on one version in more than one of a hundred draws; null = fewer than PAIRS pairs, or it would have to be over
WIDEST. `false_alarms`: how often moved() speaks at that line, of `draws`.

limit(): the group's own line; where no version of the group has four sessions, the line of the place.

`state`: did the launches find the GPU's compiled programs (`mem_state`), or BUILT, the launch built LiteRT-LM's weight cache: such a number is
held against its own kind only. `way`: "middle" (the steady value, `mem`) or "peak" (`mem_peak`), each read from two counted runs or more. A memory
that a new engine in each run made (`mem_apart`) is left out.

Not a CI check, as count_moves.py: the file keeps its day while the records grow. Count again after a new device, and about once a month.
"""
import argparse
import bisect
import collections
import csv
import functools
import itertools
import json
import math
import os
from pathlib import Path
import statistics
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MOVES = Path(__file__).with_name("data") / "memory_moves.json"
PERCENT, SITTINGS, RUNS = 5, 4, 2       # what counts as a change; sessions that a version needs; counted runs that a session needs
PAIRS, WIDEST, ONE_IN = 20, 25, 100     # pairs that a line needs; the widest line that still says something; false alarms it may have: one in so many
UNCOUNTED = 10                          # percent; the line of a place with fewer pairs, until it has enough
NOT_COUNTED = "how far this number moves by itself here has not been counted yet"
YES, NO, FEW = "yes", "no", "not enough sittings"
MIDDLE, PEAK, BUILT = "middle", "peak", "built"
GROUP = ("platform", "device", "runtime", "model_id", "state", "way")
LINE = ("place", "runtime", "form", "state", "way")
FAMILIES = {"SM-S942": "Galaxy S26", "SM-S938": "Galaxy S25 Ultra", "Pixel": "Pixel"}


def place(platform, device):
    """The device family that has one line: the platform, or of an Android phone its make. Another phone has its own name: no line of others."""
    return next((name for start, name in FAMILIES.items() if device.startswith(start)), device) if platform == "android" else platform


def form(task):
    return "benchmark" if task.startswith("native-benchmark") else "text"


@functools.lru_cache(maxsize=4)
def _kept(path):
    d = json.loads(Path(path).read_text(encoding="utf-8"))
    return {tuple(g[k] for k in GROUP): (g["say"], g["line"]) for g in d["groups"]}, {tuple(x[k] for k in LINE): (x["line"], x["pairs"]) for x in d["lines"]}


def device_table(device, path):
    if path == MOVES:
        from changed import table_for
        path = table_for(device, path)
    return _kept(path)


def said(platform, device, runtime, model_id, state, way=MIDDLE, path=MOVES):
    """May a change of memory be called more or less there, with two sessions on each side? YES, NO or FEW. With fewer the caller says FEW itself."""
    return device_table(device, path)[0].get((platform, device, runtime, model_id, state, way), (FEW, None))[0]


def limit(platform, device, runtime, model_id, task, state=None, way=MIDDLE, path=MOVES):
    """From how many percent on a change of memory has a word there, as far as it was counted. None = no word, however large it is."""
    line, counted = line_for(platform, device, runtime, model_id, task, state, way, path)
    return line if counted else None


def line_for(platform, device, runtime, model_id, task, state=None, way=MIDDLE, path=MOVES):
    """(from how many percent on a change of memory has a word there, whether that was counted). (None, True) = no word, however large it is: one
    version alone moves further than WIDEST there. (UNCOUNTED, False) = too few pairs to know. A caller that does not know the state leaves it
    out, and then there is no word where the engine has more than one there."""
    groups, lines = device_table(device, path)
    if state is None:
        if any(x[:2] == (place(platform, device), runtime) and x[3] for x in lines):
            return None, True
        state = ""
    word, own = groups.get((platform, device, runtime, model_id, state, way), (FEW, None))
    line, pairs = lines.get((place(platform, device), runtime, form(task), state, way), (None, 0)) if word == FEW else (own, PAIRS)
    return (line, True) if pairs >= PAIRS else (UNCOUNTED, False)


def moved(olds, news, line):
    """The difference between the middles of two sides in percent, + = the newer side needs more. None = no word: no line, fewer than two sessions
    on a side, or the nearest two numbers of the two sides lie no more than the line apart."""
    if line is None or min(len(olds), len(news)) < 2:
        return None
    low, high = sorted((olds, news), key=max)
    return 100 * (statistics.median(news) / statistics.median(olds) - 1) if min(high) > max(low) * (1 + line / 100) else None


def tried(values):
    """(pairs, how far the farthest two lie apart in percent, how often two of these sessions can be held against two others, how often
    the test speaks then) of one version's sessions. Two against two that do not overlap are four values in order, i <= j < k <= l."""
    n, v, spoke = len(values), sorted(values), 0
    for j in range(1, n - 2):
        for k in range(j + 1, n - 1):
            if v[j] < v[k]:
                for i in range(j):
                    line = (v[i] + v[j]) * (1 + PERCENT / 100) - v[k]       # the higher side's other value has to be above it
                    spoke += n - max(k + 1, bisect.bisect_right(v, line))
    return math.comb(n, 2), 100 * (v[-1] / v[0] - 1), draws(n), spoke


def draws(n):
    """How often two of n sessions can be held against two others."""
    return math.comb(n, 2) * math.comb(n - 2, 2) // 2 if n >= SITTINGS else 0


def spoken(values, line):
    """How often moved() speaks when two of one version's sessions are held against two others."""
    n, v = len(values), sorted(values)
    return sum(j * (n - 1 - k) for j in range(1, n - 2) for k in range(j + 1, n - 1) if v[k] > v[j] * (1 + line / 100))


def source(key, versions, pair=None):
    """The pair at the weighted limit, or the most separated two against two that can speak (spoken)."""
    if pair is None:
        four = [sorted(v) for v in versions if len(v) >= SITTINGS]
        if not four:
            return
        v = max(four, key=lambda x: x[-2][0] / x[1][0])
        pair = v[:2] + v[-2:]
    print("SOURCE", json.dumps([*key, " and ".join(f"{name} {mb:g} MB" for mb, name in pair)]))


def judged(sittings, sources=None):
    """[(group, version, day, MB)] -> the groups of the file."""
    groups = collections.defaultdict(lambda: collections.defaultdict(list))
    for group, version, day, mb in sittings:
        groups[group][version].append((day, mb))
    out = []
    for group, versions in sorted(groups.items()):
        if sources is not None:
            source(group, (sources[group, v] for v in versions))
        counted = [tried([mb for _, mb in v]) for v in versions.values() if len(v) >= SITTINGS]
        pairs, largest, draws_, alarms = zip(*counted) if counted else ((), (), (), ())
        four = [[mb for _, mb in v] for v in versions.values() if len(v) >= SITTINGS]
        line = next((x for x in range(PERCENT, WIDEST + 1) if not any(spoken(v, x) for v in four)), None) if four else None
        out.append(dict(zip(GROUP, group), sittings=sum(map(len, versions.values())), versions=len(counted), pairs=sum(pairs),
                        largest=round(max(largest), 1) if largest else None, draws=sum(draws_), false_alarms=sum(alarms),
                        say=FEW if not counted else NO if any(alarms) else YES, line=line, last=max(day for v in versions.values() for day, _ in v)))
    return out


def weighted(values, share):
    """The value under which `share` of the weight lies, of [(value, weight)]."""
    values, run = sorted(values), 0
    total = sum(w for _, w in values)
    for value, w in values:
        run += w
        if run >= share * total - 1e-9:
            return value


def lined(sittings, sources=None):
    """[(group, version, day, MB)] -> the lines of the file. version[2] is the task."""
    places = collections.defaultdict(lambda: collections.defaultdict(list))
    for group, version, _, mb in sittings:
        g = dict(zip(GROUP, group))
        key = place(g["platform"], g["device"]), g["runtime"], form(version[0][2]), g["state"], g["way"]
        places[key][group, version].append(mb)
    out = []
    for key, versions in sorted(places.items()):
        several = [v for v in versions.values() if len(v) > 1]
        apart, pairs = [], {}
        for version, v in versions.items():
            for (i, a), (j, b) in itertools.combinations(enumerate(v), 2):
                size = 100 * (max(a, b) / min(a, b) - 1)
                apart.append((size, 1 / math.comb(len(v), 2)))
                if sources is not None:
                    pairs[size] = sources[version][i], sources[version][j]
        if not apart:
            continue
        four = [v for v in several if len(v) >= SITTINGS]
        nine, line = weighted(apart, .9), None
        if len(apart) >= PAIRS:
            line = next((x for x in range(max(PERCENT, math.ceil(nine)), WIDEST + 1)
                         if not four or statistics.mean(spoken(v, x) / draws(len(v)) for v in four) <= 1 / ONE_IN), None)
            if sources is not None:
                source(key, (sources[v] for v in versions), pairs[nine] if (line or WIDEST + 1) <= math.ceil(nine) else None)
        out.append(dict(zip(LINE, key), versions=len(several), pairs=len(apart), middle=round(weighted(apart, .5), 1), nine_of_ten=round(nine, 1),
                        largest=round(max(x for x, _ in apart), 1), line=line, draws=sum(draws(len(v)) for v in four),
                        false_alarms=None if line is None else sum(spoken(v, line) for v in four)))
    return out


def sittings(root, until=None, sources=None):
    """[(group, version, day, MB)] of every admitted session, once for its steady memory and once for its peak. A lab phone counts under its
    own name only."""
    sys.path.insert(0, os.path.join(ROOT, "scripts"))       # only the count needs the bench around this file
    from count_moves import Records, alike, timestamp
    from bench_common import in_cells
    from regression_watch import load_admission
    from render_dashboard import ctx_key
    from render_leaderboard import CACHE_BUILT, arm_row
    admitted, records = load_admission(root), Records(root)
    found = collections.defaultdict(list)
    with open(os.path.join(root, "results", "summary", "device-runs.csv"), newline="") as fh:
        for r in in_cells(csv.DictReader(fh)):
            if (admitted.get(r["campaign"], True) and r["engine_version"] and timestamp(r) is not None and (not until or r["timestamp"][:10] <= until)
                    and ("ddp" not in os.path.basename(r["campaign"]) or "(DDP" in r["device"])):
                version = (r["engine_version"], r["engine_artifact"], r["task"], ctx_key(r["context_tokens"]), r["prompt_version"], r["harness_stamp"],
                           "_beside" in os.path.basename(r["source"]))
                found[(r["platform"], r["device"], r["runtime"], r["model_id"]), version, r["campaign"]].append(r)
    out = []
    for (group, version, campaign), rows in found.items():
        a = arm_row(rows)
        if a["mem_apart"] and a["mem_apart"] != CACHE_BUILT:
            continue
        state, kept, day = BUILT if a["mem_apart"] else a["mem_state"], (version, alike(rows, records)), max(r["timestamp"][:10] for r in rows)
        for way, mb, n in ((MIDDLE, a["mem"], a["mem_n"]), (PEAK, a["mem_peak"], a["mem_peak_n"])):
            if mb and n >= RUNS:
                out.append(((*group, state, way), kept, day, mb))
                if sources is not None:
                    sources[(*group, state, way), kept].append((mb, os.path.basename(campaign)))
    return out


def by_limit(sittings, groups):
    """(draws, how often moved() speaks at limit()'s own answer) over every version with four sessions."""
    line = {tuple(g[k] for k in GROUP): g["line"] for g in groups}
    versions = collections.defaultdict(list)
    for group, version, _, mb in sittings:
        versions[group, version].append(mb)
    n = alarms = 0
    for (group, _), v in versions.items():
        if len(v) >= SITTINGS and line[group] is not None:
            n, alarms = n + draws(len(v)), alarms + spoken(v, line[group])
    return n, alarms


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", default=ROOT, help="the checkout whose records are counted (default: this one)")
    ap.add_argument("--until", help="the last day (UTC) to count; without it the newest record's")
    ap.add_argument("--sources", action="store_true", help="name the sessions behind the limits")
    ap.add_argument("--write", action="store_true")
    ap.add_argument("--check", action="store_true")
    args = ap.parse_args()
    kept = json.loads(MOVES.read_text(encoding="utf-8")) if args.check else None
    until = kept["until"] if kept else args.until
    if not until:
        from bench_common import in_cells       # as in sittings(): only the count needs the bench around this file
        with open(os.path.join(args.root, "results", "summary", "device-runs.csv"), newline="") as fh:
            until = max(r["timestamp"][:10] for r in in_cells(csv.DictReader(fh)))
    sources = collections.defaultdict(list) if args.sources else None
    counted = sittings(args.root, until, sources)
    found, lines = judged(counted, sources), lined(counted, sources)
    for g in found:
        if g["versions"]:
            print(f"{', '.join(g[k] for k in GROUP if g[k])}: {g['say']}; {g['versions']} versions with four sessions, two against two {g['draws']} times, "
                  f"{g['false_alarms']} false alarms; the farthest two sessions {g['largest']} % apart; line {g['line']}")
    for x in lines:
        print(f"{', '.join(x[k] for k in LINE if x[k])}: {'no line' if x['line'] is None else str(x['line']) + ' %'}; {x['pairs']} pairs, nine of ten within "
              f"{x['nine_of_ten']} %, the farthest {x['largest']} %; two against two {x['draws']} times, {x['false_alarms']} false alarms at the line")
    print(f"{len(found)} groups to {until}:", ", ".join(f"{n} {word}" for word, n in collections.Counter(g["say"] for g in found).most_common()))
    print("with limit() and moved(): two against two of one version %d times, %d false alarms" % by_limit(counted, found))
    if args.check:
        same = found == kept["groups"] and lines == kept["lines"] and kept["percent"] == PERCENT
        print("PASS" if same else "FAIL the file does not hold what the records give")
        return 0 if same else 1
    if args.write:
        listed = {k: ",\n".join("  " + json.dumps(g) for g in v) for k, v in (("groups", found), ("lines", lines))}
        MOVES.write_text(f'{{\n "schema": 2,\n "until": {json.dumps(until)},\n "percent": {PERCENT},\n "groups": [\n{listed["groups"]}\n ],\n "lines": [\n{listed["lines"]}\n ]\n}}\n', encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())

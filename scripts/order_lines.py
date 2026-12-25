#!/usr/bin/env python3
"""Count, from the runs of one results folder, how far two sides have to lie apart before one of them is ahead, and write it as <folder>/order-lines.tsv.

    scripts/order_lines.py RESULTS                 RESULTS holds raw/ and summary/device-runs.csv; writes RESULTS/order-lines.tsv
    scripts/order_lines.py RESULTS --out FILE      writes FILE instead; "-" prints the table and writes nothing

A gap is the distance in % between the ends that face each other: the slowest launch of the faster side and the fastest launch of the slower side. The table says for each
device, place of compute, task, number and count of launches a side (1 to 4) which gap ONE program shows against itself: with 100 independent pairs or
more the gap that at most 1 of 100 comparisons go over, with fewer the largest gap seen. Every comparison here is therefore of a program with itself:
  - inside one set of runs: the launches of a row are dealt out to two sides, in every way (at most WAYS, drawn with a fixed seed);
  - between two sets of runs of the same program (engine, version, build, model file, context, wording, harness), where the first kind is too little. They lie further apart
    than two sides of one set, so the line is on the safe side. Left out: another checksum or revision of the model file, a set from before a repair of this
    benchmark (devices/repairs.tsv), an update of the device's system in between, and the CPUs of phones, where an order stands inside one set of runs only.
A number gets a line from PAIRS independent pairs of PROGRAMS programs on. Launches that were used twice are not independent: a row with 5 launches gives 2 pairs of one launch
a side, a program with 4 sets of runs gives 3. With fewer there is no row, and render_leaderboard.py goes on reading the table of the repository
(devices/order-lines.tsv) there. With fewer than 100 independent pairs the largest gap is the line, and it promises less: of 12 pairs that are alike and
independent, one new comparison in 13 may still go over it. The column false_in_100 is empty there.
Where the folder has too few pairs with n launches a side, but enough with k: n launches a side lie apart only where n / k pairs of k lie apart, all in one
direction, which halves the share with every launch more: the line is the gap that 2^(n - k) of 100 pairs of k launches go over. Never under SMALLEST %; a first
token has to be FIRST_TOKEN_MS apart too; more than 100 % = "no order".
"""
import argparse
import collections
import csv
import itertools
import math
import os
import random
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bench_common  # noqa: E402
import count_sittings_differ as differ  # noqa: E402
import render_leaderboard as board  # noqa: E402

PAIRS, PROGRAMS, WAYS, SMALLEST, FIRST_TOKEN_MS = 12, 4, 40, 5.0, 10
MANY = 100          # independent pairs, from which on a share of 1 in 100 can be read off them
LAUNCHES = (1, 2, 3, 4)
NUMBERS = {"decode_tps": "reply", "prefill_tps": "prompt", "ttft_ms": "first token"}
FIELDS = ("platform", "device", "device_id", "processor", "task", "number", "metric", "state", "launches_a_side", "gap_pct", "false_in_100", "false_in_100_at_5",
          "launches_behind", "sittings_behind", "basis", "note", "form", "models")

Launch = collections.namedtuple("Launch", "middle low high")            # the middle of its counted passes, and their ends
Row = collections.namedtuple("Row", "cell program sitting launches")    # cell: (platform, device, place, task, metric, state)
Pair = collections.namedtuple("Pair", "gap weight program sitting")
Line = collections.namedtuple("Line", "gap pairs independent basis allowed")


def by_launch(rows):
    """The rows of a set of runs, launch by launch, as bench_common.launch_rows puts them together."""
    named, others = {}, []
    for r in rows:
        if r.get("counted_pass"):
            named.setdefault((r.get("source"), r.get("timestamp")), []).append(r)
        else:
            others.append(r)
    return list(named.values()) + [[r for _, r in passes] for _, passes in bench_common._places(others)]


def number_of(rows):
    """{metric: Launch}, the state of one launch, and whether its later passes are the number, read by the leaderboard's own function: what is no
    measurement there is none here."""
    platform, task = rows[0]["platform"], rows[0]["task"]
    a = board.arm_row(rows)
    warm = board._reads_warm(platform, task, a)
    middle = {"decode_tps": a["warm" if warm else "cold_median"], "prefill_tps": a["prefill"], "ttft_ms": a["ttft"]}
    return {m: Launch(v, *(a["ranges"].get(m) or (v, v))[:2]) for m, v in middle.items() if v}, board.headline_state(platform, task, a), warm


def rows_of(records):
    """Every row of the folder with its records: one number of one program in one set of runs, with its launches."""
    sets = collections.defaultdict(list)
    for r in records:
        if r["runtime"] and r["task"] and "(DDP" not in r["device"]:
            sets[(r["platform"], r["device"], board.place(r["platform"], r["runtime"]), r["task"]),
                 (*(r[k] for k in differ.KEY), r.get("model_sha256") or ""), r["campaign"]].append(r)
    for (where, program, sitting), runs in sorted(sets.items()):
        found, warm = collections.defaultdict(list), number_of(runs)[2]
        for launch in by_launch(runs):
            values, state, later = number_of(launch)
            if later != warm:       # a first pass that stands beside the number of its set
                continue
            for metric, value in values.items():
                if where[3] != "short-chat" or metric != "prefill_tps":     # too few prompt tokens for a speed: no order on it
                    found[metric, state].append(value)
        for (metric, state), launches in found.items():
            yield Row((*where, metric, state), program, sitting, launches), runs


def ends(launches, middles=False):
    """(lowest, highest) of a side: of its launches' middles, or of the passes of its only one (prompt_clock.middle). middles: also there its middle."""
    if len(launches) == 1 and not middles:
        return launches[0].low, launches[0].high
    values = [x.middle for x in launches]
    return min(values), max(values)


def gap(metric, one, other, middles=False):
    """The gap between two sides in %, 0 where they overlap (or a first token is too near)."""
    (a, b), (c, d) = ends(one, middles), ends(other, middles)
    far, near = (a, d) if a > d else (c, b) if c > b else (0, 0)
    if not near or metric == "ttft_ms" and far - near <= FIRST_TOKEN_MS:
        return 0.0
    return 100 * (far / near - 1)


def inside(row, n, middles=False):
    """(the pairs of one row with n launches a side, how many of them are independent)."""
    size = range(len(row.launches))
    if math.comb(len(size), n) * math.comb(len(size) - n, n) <= 2 * WAYS:
        ways = [(p, q) for p in itertools.combinations(size, n) for q in itertools.combinations([i for i in size if i not in p], n) if p < q]
    else:       # drawn, always the same ones
        draw = random.Random(len(size))
        ways = [(both[:n], both[n:]) for both in (draw.sample(size, 2 * n) for _ in range(WAYS))]
    pick = lambda side: [row.launches[i] for i in side]  # noqa: E731
    return [Pair(gap(row.cell[4], pick(p), pick(q), middles), 1 / len(ways), row.program, row.sitting) for p, q in ways], len(size) // (2 * n)


def between(one, other, n, middles=False):
    """The pairs of two rows of one program with n launches a side."""
    if min(len(one.launches), len(other.launches)) < n:
        return []
    if math.comb(len(one.launches), n) * math.comb(len(other.launches), n) <= WAYS:
        ways = list(itertools.product(itertools.combinations(one.launches, n), itertools.combinations(other.launches, n)))
    else:
        draw = random.Random(n)
        ways = [(draw.sample(one.launches, n), draw.sample(other.launches, n)) for _ in range(WAYS)]
    return [Pair(gap(one.cell[4], p, q, middles), 1 / len(ways), one.program, f"{one.sitting} / {other.sitting}") for p, q in ways]


def comparable(rows, revisions, system):
    """The sets of runs of one program that may be compared, two by two, as count_sittings_differ.py takes them. rows: [(Row, its records)]."""
    kept = [(row, runs) for row, runs in rows if not any(map(board.before_repair, runs))]
    mark = [(revisions(os.path.basename(row.sitting.rstrip("/")), runs[0]) - {""}, system(runs[0]) or (runs[0]["os_version"], "")) for row, runs in kept]
    return [(kept[i][0], kept[j][0]) for i, j in itertools.combinations(range(len(kept)), 2)
            if mark[i][1] == mark[j][1] and not (len(mark[i][0]) == len(mark[j][0]) == 1 and mark[i][0] != mark[j][0])]


def shares(pairs):
    """[(gap, in how many of 100 comparisons it is this one)], the widest first, where every program weighs the same."""
    weight = collections.Counter()
    for p in pairs:
        weight[p.program] += p.weight
    return sorted(((p.gap, 100 * p.weight / weight[p.program] / len(weight)) for p in pairs), reverse=True)


def share_over(pairs, line):
    """In how many of 100 comparisons the gap is over the line."""
    return sum(share for width, share in shares(pairs) if width > line + 1e-9)


def line_of(pairs, independent, allowed=1):
    """The gap that at most `allowed` of 100 comparisons go over; with too few independent pairs to say that of any other, the largest."""
    found, over = shares(pairs), 0
    line = found[0][0]
    if independent * allowed < MANY:
        return line
    for width, same in itertools.groupby(found, key=lambda x: x[0]):
        if over > allowed + 1e-9:
            break
        line, over = width, over + sum(share for _, share in same)
    return line


def count(cell, rows, revisions, system):
    """{launches a side: Line} of the rows of one cell; {} = too little for any line."""
    programs = collections.defaultdict(list)
    for row, runs in rows:
        programs[row.program].append((row, runs))
    phone_cpu = cell[0] in ("android", "ios") and cell[2] == "CPU"
    apart = [] if phone_cpu else [(program, pair) for program, some_rows in programs.items() for pair in comparable(some_rows, revisions, system)]

    def counted(n, middles=False):
        """(pairs, how many are independent, how) with n launches a side, None = too few."""
        pairs, independent = [], collections.Counter()
        for row, _ in rows:
            if len(row.launches) >= 2 * n:
                found, free = inside(row, n, middles)
                pairs += found
                independent[row.program] += free
        how = "counted inside one set of runs"
        if sum(independent.values()) < PAIRS or len(independent) < PROGRAMS:
            sittings = collections.defaultdict(set)
            for program, (one, other) in apart:
                found = between(one, other, n, middles)
                pairs += found
                if found:
                    sittings[program] |= {one.sitting, other.sitting}
            for program, names in sittings.items():
                independent[program] += len(names) - 1
            how = "counted between two sets of runs too, which lie further apart than two sides of one"
        enough = sum(independent.values()) >= PAIRS and len(independent) >= PROGRAMS
        return (pairs, sum(independent.values()), how) if enough else None

    out, last = {}, None
    for n in LAUNCHES:
        if found := counted(n):
            out[n], last = Line(line_of(found[0], found[1]), *found, 1), n
        elif last:
            pairs, independent, how = counted(last, middles=True)
            allowed = 2 ** (n - last)
            out[n] = Line(line_of(pairs, independent, allowed), pairs, independent, f"{how}, with {last} launch{'es' if last > 1 else ''} a side: "
                          + (f"at most {allowed} of 100 pairs go over it" if independent * allowed >= MANY else "the largest gap of them"), allowed)
    return out


def table(rows, revisions, system):
    """The lines of the table, as dictionaries with FIELDS."""
    cells = collections.defaultdict(list)
    for row, runs in rows:
        cells[row.cell].append((row, runs))
        cells[(*row.cell[:5], "any")].append((row, runs))
    counted = {cell: found for cell, some_rows in cells.items() if (found := count(cell, some_rows, revisions, system))}
    lines = []
    for cell in sorted(counted):
        platform, device, place, task, metric, state = cell
        found = dict(counted[cell])
        if state == "any":      # it stands for the states that have no line of their own as well: the widest
            for other in (v for c, v in counted.items() if c[:5] == cell[:5]):
                found = {n: max((v[n] for v in (found, other) if n in v), key=lambda x: x.gap) for n in LAUNCHES if n in found or n in other}
        wider = SMALLEST
        for n in reversed(LAUNCHES):        # more launches never need the wider gap
            if n not in found:
                continue
            line = found[n]
            wider = max(wider, line.gap)
            value = math.ceil(wider * 10 - 1e-9) / 10
            rule = n == 1 and place == "CPU" and platform in ("android", "ios")
            widest = max(line.pairs, key=lambda p: p.gap)
            said = "no order" if rule or value > 100 else f"{value:.1f}"
            lines.append(dict(zip(FIELDS, (
                platform, board.device_name(device), device, place, task, NUMBERS[metric], metric, state, n, said,
                "" if said == "no order" or line.independent * line.allowed < MANY else f"{share_over(line.pairs, value) / line.allowed:.1f}", f"{share_over(line.pairs, SMALLEST) / line.allowed:.1f}",
                sum(len(row.launches) for row, _ in cells[cell]), len({row.sitting for row, _ in cells[cell]}), "no order by rule" if rule else line.basis,
                "a phone's CPU needs two launches a side" if rule else
                f"{line.independent} independent pairs of {len({p.program for p in line.pairs})} programs, largest gap {widest.gap:.1f}, in {widest.sitting}",
                "this folder", ""))))
    return sorted(lines, key=lambda x: tuple(str(x[k]) for k in ("platform", "device_id", "processor", "task", "metric", "state", "launches_a_side")))


def main():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("folder", help="a results folder: raw/ and summary/device-runs.csv")
    ap.add_argument("--out", metavar="FILE", help="write FILE instead of <folder>/order-lines.tsv; - = print only")
    a = ap.parse_args()
    summary = os.path.join(a.folder, "summary", "device-runs.csv")
    if not os.path.isfile(summary):
        raw, made = os.path.join(a.folder, "raw"), os.path.join(a.folder, "summary")
        ap.error(f"{summary} is missing. This makes it: python3 scripts/build_summary.py --raw-dir {raw} --out-dir {made}")
    # the repository with all records has a table for them already; a copy with the harness alone has only its owner's runs in results/
    if not a.out and os.path.realpath(a.folder) == os.path.realpath(os.path.join(root, "results")) and os.path.exists(os.path.join(root, "scripts", "render_results.py")):
        ap.error("these are the results of the repository, and their table is devices/order-lines.tsv: name a file with --out")
    csv.field_size_limit(10 ** 9)
    with open(summary, newline="") as file:
        records = bench_common.in_cells(csv.DictReader(file))
    rows = list(rows_of(records))
    systems = differ.systems_of(os.path.join(root, "methodology", "device-systems.tsv"))
    lines = table(rows, differ.revisions_of(os.path.join(a.folder, "raw")), systems)
    out = a.out or os.path.join(a.folder, "order-lines.tsv")
    with (sys.stdout if out == "-" else open(out, "w", newline="")) as file:
        writer = csv.DictWriter(file, FIELDS, delimiter="\t", lineterminator="\n")
        writer.writeheader()
        writer.writerows(lines)
    places = {tuple(x[k] for k in ("device_id", "processor", "task", "metric")) for x in lines}
    every = {row.cell[1:5] for row, _ in rows}
    print(f"{len(lines)} lines for {len(places)} of {len(every)} numbers ({len(rows)} rows, {len(records)} runs); the others have fewer than {PAIRS} independent pairs of "
          f"{PROGRAMS} programs, and there the table of the repository counts", file=sys.stderr)


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Count how far the number of one row has moved between two of its sets of runs that were not measured alike, and write devices/conditions-differ.tsv,
and beside it devices/collapsed-replies.tsv, the sets in which a reply collapsed.

    scripts/count_conditions.py              print what would change against the stored table
    scripts/count_conditions.py --write      write the table; exit 3 where a line became more than a tenth wider: somebody has to look at that pair
    scripts/count_conditions.py --check      exit 1 where the records make a line more than a tenth wider than the stored table has it, or a line or a collapsed reply is not in it

A row = device by the name a page shows, place, runtime, release, model id, model file, task and kind of prompt. A set = its runs in one folder, on one device, with one
context length; its number is the one a page would show for that set alone (render_leaderboard.cell_row). Two sets of one row are a pair, whatever was not alike between
them. Paired sets must have the same recorded device identifier. No pair: two known context lengths that differ, two checksums under one file name, Google's package for Windows and our own build of its
release (render_leaderboard.of_package), llama.cpp with and without its attention in a phone's on-chip memory (both are never one set either), and two known states of the engine (render_leaderboard.state_line has what those are worth, and
an order allows for it before it reads this table).

The conditions count excludes runs with a DDP device marker and runs from the first unmarked lab folder (render_leaderboard.from_a_lab). The table supplies no fallback orders
for either.

A line of the table = a device, place, task and number with FEWEST pairs or more. `times` = the largest ratio of the two numbers of a pair. The lines "every chat task"
and "every long task" hold all tasks of that kind, for a task with fewer pairs. `conditions` = what was not alike in those pairs (render_leaderboard.unlike), each with
its number of pairs and of rows. An order of two rows that were not measured alike takes a lead larger than this by render_leaderboard.CONDITION_ROOM. Each difference
handled by the table must appear in at least two rows. Warm starts and heavy models have separate allowances (render_leaderboard.beyond_conditions).

An estimated time to the first token counts here as LiteRT-LM's own sum (prompt_clock.as_reported).

Also left out of the count: runs that failed the text check or count nowhere, sets of runs in devices/disturbed-runs.tsv, runs from before a repair that moved the number itself
(`moved` in devices/repairs.tsv), the sets in devices/conditions-left-out.tsv with their reasons, and on an Android phone's CPU the sets of llama.cpp in which a
reply collapsed: a run below 0.15 of the best reply speed of that phone, release and file."""
import argparse
import collections
import csv
import itertools
import os
import statistics
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from record_conditions import prompt_words  # noqa: E402
import render_leaderboard as board  # noqa: E402
from bench_common import in_cells  # noqa: E402

FEWEST, WIDER, COLLAPSED = 5, 1.1, 0.15
FELL = ("campaign", "device", "runtime", "release", "model_id", "model_file", "task", "lowest", "best")
FIELDS = ("device", "place", "task", "number", "times", "pairs", "rows", "middle", "runtime", "release", "model_id", "model_file", "set_a", "value_a", "set_b", "value_b", "conditions", "prompt")
Row = collections.namedtuple("Row", "device place runtime release model_id model_file task prompt")
Pair = collections.namedtuple("Pair", "times row a b conditions")


def collapsed(rows):
    """{(folder, device, runtime, release, model id, model file, task): (lowest, best)} of the sets of llama.cpp on an Android phone's CPU in which a reply collapsed:
    the lowest reply speed of the set and the best of that phone, release and file. A lab's phone is another one, also where its device column does not say so."""
    best, sets = collections.defaultdict(float), collections.defaultdict(list)
    for r in rows:
        if r["platform"] == "android" and r["runtime"].startswith("llama.cpp") and board.place("android", r["runtime"]) == "CPU" and (speed := board.fnum(r["decode_tps"])):
            file = r["device"], r["runtime"], r["engine_version"], r["model_id"], os.path.basename(r["model_file"].rstrip("/"))
            phone = board.from_a_lab(r), *file
            best[phone] = max(best[phone], speed)
            sets[(os.path.basename(r["campaign"].rstrip("/")), *file, r["task"]), phone].append(speed)
    return {key: (f"{min(speeds):.6g}", f"{best[phone]:.6g}") for (key, phone), speeds in sets.items() if min(speeds) < COLLAPSED * best[phone]}


def numbers(rows, out=frozenset()):
    """{(Row, metric): {(folder, device, context length, program): (number, arm_row result, checksums, first start)}}."""
    disturbed, moved = board._disturbed_runs(board.DISTURBED_RUNS_TSV), {x["name"] for x in board._repairs(board.REPAIRS_TSV) if x["moved"] == "yes"}
    sets = collections.defaultdict(list)
    for r in rows:
        name, where = os.path.basename(r["campaign"].rstrip("/")), board.place(r["platform"], r["runtime"])
        if not board.from_a_lab(r) and (name, where) not in disturbed and board.before_repair(r) not in moved and not {(name, r["runtime"], "all"), (name, "*", "all")} & out:
            row = Row(board.shown_device(r["device"]), where, r["runtime"], r["engine_version"], r["model_id"], os.path.basename(r["model_file"].rstrip("/")), r["task"], prompt_words(r))
            sets[row, (name, r["device"], r["context_tokens"], board.program(r))].append(r)
    found, fell = collections.defaultdict(dict), collapsed(rows)       # the whole set of a collapsed reply gives its row no number
    for (row, one), runs in sets.items():
        a = board.cell_row(runs)
        if board.text_fail_reason(a):
            continue
        if (*one[:2], row.runtime, row.release, row.model_id, row.model_file, row.task) in fell:
            continue
        for metric in board.SPEEDS:
            value = board.ordered_number(runs[0]["platform"], row.task, (row.runtime, a), metric)
            if value and not (metric == "prefill_tps" and row.task.startswith(board.HEADLINE_TASK)):        # too few prompt tokens for a speed
                found[row, metric][one] = value, dict(a, platform=runs[0]["platform"]), {r.get("model_sha256") or "" for r in runs} - {""}, min(r["timestamp"] for r in runs)
    return found


def pairs(found):
    """{(device, place, metric): [Pair]}."""
    out = collections.defaultdict(list)
    for (row, metric), some in found.items():
        for (one, x), (other, y) in itertools.combinations(sorted(some.items(), key=lambda s: (s[1][3], s[0])), 2):
            lengths = [board.fnum(s[2]) for s in (one, other)]
            if one[1] != other[1] or None not in lengths and lengths[0] != lengths[1] or len(x[2]) == len(y[2]) == 1 and x[2] != y[2] or one[3] != other[3]:
                continue
            states = [board.headline_state(s[1]["platform"], row.task, s[1]) for s in (x, y)]
            if all(states) and states[0] != states[1]:
                continue
            unlike = board.unlike(x[1]["platform"], row.task, (row.runtime, x[1]), (row.runtime, y[1]), metric)
            if x[1]["platform"] == "mac" and row.runtime == "executorch-xnnpack":
                counts = [{part for stamp in side["stamps"] for part in stamp.split("+")[1:] if part.startswith("threads-")}
                          for side in (x[1], y[1])]
                if counts[0] != counts[1]:
                    unlike.append(("the number of threads is another one", "", ""))
            out[row.device, row.place, metric].append(Pair(max(x[0], y[0]) / min(x[0], y[0]), row, (one[0], x[0]), (other[0], y[0]),
                                                           frozenset(map(board.condition_name, board._whys(unlike)))))
    return out


def table(found):
    """{(device, place, task or kind, metric): a line of the table}."""
    lines = {}
    for (device, place, metric), some in sorted(found.items()):
        groups = collections.defaultdict(list)
        for p in some:
            groups[p.row.task].append(p)
            groups[board.kind_of_task(p.row.task)].append(p)
        for task, these in sorted(groups.items()):
            if len(these) < FEWEST:
                continue
            top, rows, seen = max(these, key=lambda p: (p.times, p.row)), {p.row for p in these}, collections.defaultdict(list)
            for p in these:
                for name in p.conditions:
                    seen[name].append(p.row)
            words = " | ".join(f"{name} ({len(its)} pairs, {len(set(its))} rows)" for name, its in sorted(seen.items(), key=lambda s: (-len(s[1]), s[0])))
            lines[device, place, task, metric] = dict(zip(FIELDS, (
                device, place, task, metric, f"{top.times:.4f}", len(these), len(rows), f"{statistics.median(p.times for p in these):.4f}", top.row.runtime, top.row.release, top.row.model_id,
                top.row.model_file, top.a[0], f"{top.a[1]:.6g}", top.b[0], f"{top.b[1]:.6g}", words, top.row.prompt)))
    return lines


def stored(path, key=FIELDS[:4]):
    if not os.path.isfile(path):
        return {}
    with open(path, encoding="utf-8", newline="") as file:
        return {tuple(r[k] for k in key): r for r in csv.DictReader(file, delimiter="\t")}


def write(path, fields, lines):
    with open(path, "w", encoding="utf-8", newline="") as file:
        writer = csv.writer(file, delimiter="\t", lineterminator="\n")
        writer.writerow(fields)
        writer.writerows(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--summary", default=os.path.join(board.SUMMARY, "device-runs.csv"), help="default: results/summary/device-runs.csv")
    ap.add_argument("--table", default=board.CONDITIONS_TSV, help="default: devices/conditions-differ.tsv")
    does = ap.add_mutually_exclusive_group()
    does.add_argument("--write", action="store_true", help="write the table")
    does.add_argument("--check", action="store_true", help="exit 1 where the records make a line more than a tenth wider than the table")
    args = ap.parse_args(argv)
    csv.field_size_limit(10 ** 9)
    with open(args.summary, encoding="utf-8", newline="") as file:
        rows = in_cells(board.prompt_clock.as_reported(csv.DictReader(file)))
    new, fell, fallen = table(pairs(numbers(rows, board._lines_of(board.CONDITIONS_LEFT_OUT_TSV, "campaign", "runtime", "number")))), collapsed(rows), os.path.join(os.path.dirname(args.table), "collapsed-replies.tsv")
    old, wide = stored(args.table), sorted(set(fell) - set(stored(fallen, FELL[:7])))
    for key in wide:
        print("LOOK", *key, "a reply collapsed: {} tokens per second beside {}".format(*fell[key]), sep=" | ")
    for key in sorted(set(old) | set(new)):
        was, now = (float(some[key]["times"]) if key in some else None for some in (old, new))
        if was == now:
            continue
        look = now is not None and (was is None or now > was * WIDER)
        if look:
            wide.append(key)
        if look or not args.check:
            line = new.get(key) or old[key]
            print("LOOK" if look else "    ", *key, f"{was} -> {now}", f"{line['runtime']} {line['release']} {line['model_id']}: {line['value_a']} ({line['set_a']}) and "
                  f"{line['value_b']} ({line['set_b']})", sep=" | ")
    print(f"{len(new)} lines and {len(fell)} collapsed replies, {len(wide)} of both new or more than a tenth wider than in the tables")
    if args.write:
        write(args.table, FIELDS, ([new[key][k] for k in FIELDS] for key in sorted(new)))
        write(fallen, FELL, ((*key, *fell[key]) for key in sorted(fell)))
    return (3 if args.write else 1 if args.check else 0) if wide else 0


if __name__ == "__main__":
    sys.exit(main())

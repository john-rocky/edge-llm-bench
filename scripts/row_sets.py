#!/usr/bin/env python3
"""Do the numbers of a row on the results page come from one set of runs? Read stored runs only.

    python3 scripts/row_sets.py            # how many pairs of numbers are of two sets, and what lies too far apart
    python3 scripts/row_sets.py --pairs    # the pairs of files that the next run has to measure in turns
"""
import argparse
import collections
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "history_page"))

import news  # noqa: E402
import records  # noqa: E402
from names import PIVOT  # noqa: E402
import standings  # noqa: E402
from bench_common import left_out_records  # noqa: E402


def check(data):
    """The line of the check. It counts front rows alone."""
    rows = [row for group in ("tables", "pairs") for found in data[group].values() for row in found]
    apart = [common for row in rows for *_, common in row["apart"]]
    far = sum(why == standings.FAR_FROM_ITSELF for *_, why in standings.apart(data))
    return (f"Pairs of two runtimes whose numbers are of two sets of runs: {len(apart)}; of them without a set in common: {apart.count(False)}. "
            f"Numbers below a row that lie too far from the row's own: {far}.")


def file_check(data):
    """Count front speeds whose colours depend on the file, by LiteRT-LM's front colour."""
    counts = collections.Counter()
    for group in ("tables", "pairs"):
        for rows in data[group].values():
            for row in rows:
                if not row.get("other_files"):
                    continue
                cells = standings.now(row)["cells"]
                for metric in (*standings.SPEEDS, "ttft_ms"):
                    for processor, found in standings.file_colours(row, metric).items():
                        pivot = next((rt for rt in sorted(cells, key=lambda rt: (rt != PIVOT, rt))
                                      if cells[rt]["family"] == PIVOT and standings.judge.place(row["platform"], cells[rt]["arm"]) == processor
                                      and standings.printed(cells[rt]["current"], metric)[0]), None)
                        counts[found["before"].get(pivot)] += 1
    total = sum(counts.values())
    return (f"Front speeds whose colours depend on the file: {total}. LiteRT-LM was green in {counts['best']}, red in {counts['worst']}, "
            f"neither or absent in {total - counts['best'] - counts['worst']}.")


def pairs(data):
    """One line for each pair: where, then runtime, file, version and set of runs of both sides, and why."""
    for (_, device, _, task), row, *sides, why in standings.apart(data):
        yield (device, task, row["model"], *(x for rt, line in sides for x in (rt, standings.file_title(line), line["current"]["engine"], line["current"]["sitting"])), why)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--pairs", action="store_true", help="the pairs of files that the next run has to measure in turns")
    a = ap.parse_args(argv)
    folder = records.read(os.path.join(records.ROOT, "results"))
    if absent := left_out_records(records.ROOT):    # a clone without results/raw: from the summary
        records.add_from_summary(folder, absent)
    data = news.compute(folder)
    if a.pairs:
        print("device", "task", "model", *(f"{side} {name}" for side in ("one", "other") for name in ("runtime", "file", "version", "set of runs")), "why", sep="\t")
        for line in pairs(data):
            print(*line, sep="\t")
    print(check(data), file=sys.stderr if a.pairs else sys.stdout)
    print(file_check(data), file=sys.stderr if a.pairs else sys.stdout)
    return 0


if __name__ == "__main__":
    sys.exit(main())

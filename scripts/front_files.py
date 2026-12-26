#!/usr/bin/env python3
"""Show faster files waiting for a count on the results page. Read stored runs only."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "history_page"))

import news  # noqa: E402
import records  # noqa: E402
from standings import TRIAL_SHORTER, file_title  # noqa: E402


def waiting(data):
    for group in ("tables", "pairs"):
        for key, rows in sorted(data[group].items()):
            for row in rows:
                for rt, waits in sorted(row["waiting"].items()):
                    line = row["cells"][rt]
                    for other, seconds, front, why in waits:
                        yield (*key, row["model"], rt, file_title(line), f"{front:.4f}",
                               file_title(other), f"{seconds:.4f}", why)


def trials(data):
    """How many trials of a setting stand in folds, and how many of them took less time than the same program with its present setting."""
    found = [trial for group in ("tables", "pairs") for rows in data[group].values() for row in rows for trial in row["trials"]]
    shorter = sum((trial["shorter"] or 0) >= TRIAL_SHORTER for trial in found)
    alone = sum(trial["shorter"] is None for trial in found)
    return (f"Trials of a setting in folds: {len(found)}, of them at least {100 * TRIAL_SHORTER:.0f} % shorter than the same program with its present setting: {shorter}"
            + (f", with nothing to hold them against: {alone}" if alone else "") + ".")


def main():
    data = news.compute(records.read(os.path.join(records.ROOT, "results")))
    print("platform\tdevice\tprocessor\ttask\tmodel\truntime\tfront\tseconds\twaiting\tseconds\treason")
    rows = list(waiting(data))
    for row in rows:
        print(*row, sep="\t")
    if not rows:
        print("No faster files are waiting.")
    print(trials(data))


if __name__ == "__main__":
    main()

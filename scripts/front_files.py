#!/usr/bin/env python3
"""Show faster files waiting for a count or a run on the results page. Read stored runs only.

    python3 scripts/front_files.py                  # each file that is faster than the one in front, and what it waits for;
                                                    # exit 1 when one that waits for its right answers is in no list of files to count,
                                                    # when that list begins with another file, or when it does not follow models/not-asked.tsv
    python3 scripts/front_files.py --waiting        # only those that ran only with an older release than the file in front
    python3 scripts/front_files.py --cells DEVICE   # the same of one machine, as rows of a .cells file
    python3 scripts/front_files.py --week           # line 1: the front cells that show another file than the machine's newest week ran;
                                                    # line 2: the front cells where a file with a number of an older release is faster.
                                                    # exit 1 when a cell of line 1 is not a shorter file that waits for its first week,
                                                    # or when one of line 2 has waited for more than one round of its machine
"""
import argparse
import collections
import datetime
import os
import re
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "history_page"))

import answers  # noqa: E402
import asked  # noqa: E402
import news  # noqa: E402
import records  # noqa: E402
import remeasure  # noqa: E402
import render_leaderboard as board  # noqa: E402
from bench_common import left_out_records  # noqa: E402
from standings import TRIAL_SHORTER, file_title  # noqa: E402
from validate_cells import load_schedule_devices  # noqa: E402

ROUNDS = 1      # so many rounds of a machine may go by before a waiting file has run with the release in front


def every_wait(data):
    """(platform, device, processor, task), row, runtime, (line, its seconds, the front's, what it waits for)"""
    for group in ("tables", "pairs"):
        for key, rows in sorted(data[group].items()):
            for row in rows:
                for rt, waits in sorted(row["waiting"].items()):
                    for wait in waits:
                        yield key, row, rt, wait


def trials(data):
    """How many trials of a setting stand in folds, and how many of them took less time than the same program with its present setting."""
    found = [trial for group in ("tables", "pairs") for rows in data[group].values() for row in rows for trial in row["trials"]]
    shorter = sum((trial["shorter"] or 0) >= TRIAL_SHORTER for trial in found)
    alone = sum(trial["shorter"] is None for trial in found)
    return (f"Trials of a setting in folds: {len(found)}, of them at least {100 * TRIAL_SHORTER:.0f} % shorter than the same program with its present setting: {shorter}"
            + (f", with nothing to hold them against: {alone}" if alone else "") + ".")


def counting(data):
    """(how many files wait for their right answers and how many of them no list of files to count holds, may the program end with 0)."""
    found = answers.waiting(data["tables"], data["pairs"])
    few = sorted(f"{rt} {file}" for (rt, file, _), listed in found.items() if listed is None)
    found = {key: listed for key, listed in found.items() if listed is not None}
    left = sorted(f"{rt} {file}" for (rt, file, _), listed in found.items() if not listed)
    other = answers.begins(data["tables"], data["pairs"])
    return (f"Files that wait for their right answers: {len(found)}, of them in no list of files to count: {len(left)}"
            + (f" ({', '.join(left)})" if left else "") + "." + (f" The list of files to count begins with a file that does not wait: {other}." if other else "")
            + (f" Files with too few right answers of all questions to judge them by: {len(few)} ({', '.join(few)})." if few else "")), not left and not other


def not_asked(data):
    """(does the list of files to count follow models/not-asked.tsv, may the program end with 0)."""
    wrong, lacking = answers.by_the_table(data["tables"], data["pairs"])
    named = [str(len(refs)) + (f" ({', '.join(refs)})" if refs else "") for refs in (wrong, lacking)]
    return (f"Models that are not asked for right answers: {len(answers.right_answers.not_asked_lines(records.ROOT))}, of their files in the list of files "
            f"to count: {named[0]}. Files of the other models of the model list that have no count and are missing there: {named[1]}."), not wrong + lacking


def waiting(data):
    for key, row, rt, (other, seconds, front, why) in every_wait(data):
        yield (*key, row["model"], rt, file_title(row["cells"][rt]), f"{front:.4f}", file_title(other), f"{seconds:.4f}", why)


def shown(line):
    return line["stands"] or line


def for_a_run(data):
    """The files that wait because they ran only with an older release: as every_wait, with the line in front."""
    for key, row, rt, wait in every_wait(data):
        if wait[3].startswith(board.RAN_ONLY):
            yield key, row, rt, wait, shown(row["cells"][rt])


def release(line):
    engine = line["current"]["engine"]
    return board.RELEASE_TAGS.get(engine, engine)


def week_of(day):
    return tuple(datetime.date.fromisoformat(day[:10]).isocalendar())[:2]


def rounds(data, key, row, rt, other):
    """How many rounds of its machine a file has waited: the calendar weeks with a run there that are over by the day of the newest record, after the one in
    which a newer release began to be slower than this file's number and stayed so. 0 = no such week is over. A file that ran only with a release
    tried beside the one in front waits from its own number on."""
    old, front, releases = other["current"], shown(row["cells"][rt])["current"], collections.defaultdict(list)
    for line in (row["cells"][rt], *(x for x in row["older"] if x["runtime"] == rt)):
        for p in line["every"]:     # a release that only ran beside the one in front does not stand
            if (p["decode_tps"] and board.by_number(p["engine"]) and board.older_release(old["engine"], p["engine"])
                    and not board.older_release(front["engine"], p["engine"])):
                releases[board.release_key(p["engine"])].append(p)
    since = old["captured"] if board.older_release(front["engine"], old["engine"]) else None
    for _, points in sorted(releases.items(), reverse=True):
        sums = board.front_seconds({None: old, **dict(enumerate(points))})
        if since and min(sums[k] for k in sums if k is not None) <= sums[None]:
            break
        since = min(p["captured"] for p in points)
    now = max(week_of(p["captured"]) for line in data["lines"] for p in line["every"])
    weeks = {week_of(p["captured"]) for line in data["lines"] if line["device"] == key[1] for p in line["every"]}
    return sum(now > week > week_of(since) for week in weeks) if since else 0


def by_hand(data):
    """The front cells of machines without rounds whose number is of an older release than one of another file that may lead."""
    failed = collections.defaultdict(set)
    for line in data["lines"]:
        if line["current"]["a"]["text_fail_n"]:
            failed[line["platform"], line["device"]].add((line["arm"], board.file_of(line["current"]["a"])))
    for group in ("tables", "pairs"):
        for (platform, device, _, task), rows in sorted(data[group].items()):
            for row in rows if not board.measured_regularly(device) else ():
                for rt in sorted(row["eligible"] - row["week"].keys()):
                    front = shown(row["cells"][rt])
                    if any(board.older_release(front["current"]["engine"], shown(x)["current"]["engine"]) and not board.only_tried(x)
                           and board.front_file(platform, task, [x], failed[platform, device], asked.identity, data["last"])[0]
                           for x in row["older"] if x["runtime"] == rt):
                        yield f"{row['model']}, {rt}, {task}, {device}", file_title(front), release(front)


def cells(data, device):
    """[a row of a .cells file] for the waiting files of one machine, each with the build of the row in front."""
    commands, lists, out = data["folder"].commands, remeasure.listed_lines(records, data["folder"]), []
    for key, _, _, (other, *_), front in for_a_run(data):
        if key[1] == device:
            build = re.search(r" engine-build=\S+", remeasure.cells_line(front, commands, lists))
            text = re.sub(r" (engine-build|beside)=\S+", "", remeasure.cells_line(other, commands, lists))
            out.append(re.sub(r"(?= runs=)", build.group() if build else "", text, count=1))
    return list(dict.fromkeys(out))


def beside_the_week(tables):
    """(how many front cells of runtimes that a week measured, [(where, file, is it a shorter one that waits for its first week)])."""
    count, found = 0, []
    for (_, device, _, task), rows in sorted(tables.items()):
        for row in rows:
            for rt, (front, ran) in sorted(row["week"].items()):
                line = row["cells"][rt]
                content = asked.identity(line["stands"] or line)
                count += 1
                if content not in ran and shown(line)["current"]["decode_tps"]:
                    found.append((f"{row['model']}, {rt}, {task}, {device}", file_title(line), rt in row["eligible"] and content == front))
    return count, found


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--week", action="store_true", help="compare the front row with the files of the newest week, and count the numbers of older releases")
    ap.add_argument("--waiting", action="store_true", help="the files that ran only with an older release than the one in front")
    ap.add_argument("--cells", metavar="DEVICE", help="the waiting files of this machine as rows of a .cells file: its key in "
                                                      "ops/dashboard-v1/schedule.json, or its name in the records")
    a = ap.parse_args(argv)
    folder = records.read(os.path.join(records.ROOT, "results"))
    if absent := left_out_records(records.ROOT):    # a clone without results/raw: from the summary
        records.add_from_summary(folder, absent)
    data = news.compute(folder)
    if a.week:
        count, found = beside_the_week(data["tables"])
        print(f"{len(found)} of {count} front cells show another file than the newest week ran" + "".join(
            f"; {where}: {name} ({'shorter, waits for its first week' if shorter else 'the file of the week has no number that can lead here'})"
            for where, name, shorter in found))
        older = list(by_hand(data))
        waits = [(f"{row['model']}, {rt}, {key[3]}, {key[1]}", file_title(other), why, rounds(data, key, row, rt, other))
                 for key, row, rt, (other, _, _, why), _ in for_a_run(data)]
        print(f"A faster number of an older release: on machines without rounds: {len(older)}, waiting for a run: {len({where for where, *_ in waits})}"
              + "".join(f"; {where}: {name} ({number})" for where, name, number in older)
              + "".join(f"; {where}: {name} ({why}, waits since {n} round{'s' * (n != 1)})" for where, name, why, n in waits))
        return int(not all(shorter for *_, shorter in found) or any(n > ROUNDS for *_, n in waits))
    if a.cells:
        device = load_schedule_devices().get(a.cells, {}).get("identifier", a.cells)
        if not any(line["device"] == device for line in data["lines"]):
            ap.error(f"no machine {a.cells} in the records")
        for text in cells(data, device):
            print(text)
        return 0
    if a.waiting:
        print("device\truntime\tmodel\tfile\ttask\tran with\tin front\tseconds\tfront seconds")
        for key, row, _, (other, seconds, front, _), first in for_a_run(data):
            print(key[1], other["arm"], row["model"], file_title(other), key[3], release(other), release(first), f"{seconds:.4f}", f"{front:.4f}", sep="\t")
        return 0
    print("platform\tdevice\tprocessor\ttask\tmodel\truntime\tfront\tseconds\twaiting\tseconds\treason")
    rows = list(waiting(data))
    for row in rows:
        print(*row, sep="\t")
    if not rows:
        print("No faster files are waiting.")
    said, fine = zip(counting(data), not_asked(data))
    print(*said, trials(data), sep="\n")
    return 0 if all(fine) else 1


if __name__ == "__main__":
    sys.exit(main())

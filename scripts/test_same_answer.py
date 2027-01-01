"""Two numbers get one answer, wherever they stand side by side: in the leaderboard, on the dashboard, on `bench page` (whose rows
`bench digest` reads, too) and in the report of `bench compare`. Each of them makes its numbers from the stored records in its own way
and then asks render_leaderboard which one is ahead. Here all four do that on the same Mac and iPhone captures.

  python3 scripts/test_same_answer.py"""
import collections
import contextlib
import csv
import datetime
import itertools
import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path[:0] = [os.path.join(os.path.dirname(os.path.abspath(__file__)), "history_page"), os.path.dirname(os.path.abspath(__file__))]
if __name__ == "__main__":
    from frozen_records import checkout
    checkout()

import build_summary  # noqa: E402
import compare  # noqa: E402
import news  # noqa: E402
import pair_orders  # noqa: E402
import records  # noqa: E402
import render_dashboard  # noqa: E402
import render_leaderboard as board  # noqa: E402
import standings  # noqa: E402
from validate_cells import stamped_release  # noqa: E402

RAW = Path(board.ROOT, "results", "raw")
SETS = 150      # the newest sets of runs that scripts/records_fit.py asks: some 10 seconds of records

# said of a whole line (render_leaderboard.settled), and a row of bench page is a shorter one: the numbers of one processor
OF_THE_LINE = "a reply repeats itself or does not address the question"
# said of a whole line, too: which of its files a runtime is read with (render_leaderboard.read_files). One set of runs holds other files than a table
WHICH_FILE = ("other_file", "replaced")
PAGE = {"ahead": (0, board.SAME_BITS), "behind": (1, board.SAME_BITS)}


def shown(platform, task, a, metric):
    """The value of a number as every table shows it."""
    return a[{"prefill_tps": "prefill", "ttft_ms": "ttft"}.get(metric) or ("warm" if board._reads_warm(platform, task, a) else "cold_median")]


def number(arm, a):
    """What tells one number from another: the runtime, the model file, the version, the set of runs, the context length. A row beside the
    pinned one on llama.cpp's file for Snapdragon has two names, its stamp in the tables and the file's on `bench page`: here it is the file's."""
    built = {str(c.get("engineBuild") or "") for c in board._record_conditions(a)} if re.fullmatch(r"b\d+", a["engine"] or "") else ()
    engine = next((build for build in sorted(built) if stamped_release(build, a["engine"]) == a["engine"]), a["engine"])
    return (a["device"], arm.split(" ")[0], a["model_id"], os.path.basename(a["model_file"] or ""), engine,
            os.path.basename(os.path.normpath(a["campaign"] or "")), tuple(sorted(map(str, a["contexts"]))))


def plain(reasons):
    """Reasons without the words in brackets, which name the two sides in the order they were asked in, and without the one that
    depends on what else stands in the line."""
    return frozenset(words.split(" (")[0] for words in reasons) - {OF_THE_LINE}


PLAIN = {}      # the same pairs, as board.own_order answers: bench page has no place for the words that the other orders need beside them


def answers(platform, task, line):
    """{(number, number, metric): (which one is ahead and what that says, why nothing is said)} of one line of a table."""
    out, line = {}, {key: (arm, {k: v for k, v in a.items() if k not in WHICH_FILE}) for key, (arm, a) in board.settled(platform, task, line).items()}
    for one, other in itertools.combinations(sorted(line.values(), key=lambda x: number(*x)), 2):
        if board.place(platform, one[0]) == board.place(platform, other[0]) and number(*one) != number(*other):
            for metric in board.SPEEDS:
                if None not in (shown(platform, task, x[1], metric) for x in (one, other)):
                    asked = one, other
                    if any(words.startswith(OF_THE_LINE) for words in board.not_ranked(platform, task, one, other, metric)):
                        # these words keep the order back and leave the clocks unasked: what is compared is what stands without them
                        asked = [(arm, dict(a, warm_told="", cold_told="")) for arm, a in asked]
                    out[number(*one), number(*other), task, metric] = (board.order(platform, task, *asked, metric),
                                                                       plain(board.not_ranked(platform, task, *asked, metric)))
                    PLAIN[number(*one), number(*other), task, metric] = (board.own_order(platform, task, *asked, metric),
                                                                         plain(board.not_ranked(platform, task, *asked, metric, plain=True)))
    return out


def tables(module, draw):
    """The answers in every line that a page hands to unlike_marks, the step in which it compares a line's numbers."""
    out, marks = {}, board.unlike_marks

    def seen(platform, task, line):
        out.update(answers(platform, task, line))
        return marks(platform, task, line)
    with patch.object(module, "unlike_marks", seen):
        draw()
    return out


def page(results):
    out = {}
    for rows in news.compute(records.read(results))["tables"].values():
        for row in filter(None, map(standings.now, rows)):
            points = [dict(p, a={k: v for k, v in p["a"].items() if k not in WHICH_FILE}) for p in standings.settled(row).values() if p["decode_tps"]]
            for one, other in itertools.combinations(sorted(points, key=lambda p: number(p["arm"], p["a"])), 2):
                for metric in standings.SPEEDS:
                    word, why = standings.order(one, other, metric)
                    ahead = next((side for side in (0, 1) if any(x[1 + side] == standings.HIGHER for x in why)), None)
                    if word or why:
                        out[number(one["arm"], one["a"]), number(other["arm"], other["a"]), row["task"], metric] = (
                            PAGE.get(word) or (None if ahead is None else (ahead, board.AS_PUBLISHED)), plain(x[0] for x in why))
    return out


def listed(rows):
    """{(device, task, metric, the two numbers): the lines of scripts/pair_orders.py} of these rows of the summary."""
    out, found = collections.defaultdict(list), [(c, runs) for c, runs in pair_orders.of_summary(rows) if runs]
    numbers = [(c, a, runs) for c, runs in found if (a := board.cell_row(runs, board.on_lab_phone(runs[0])))]
    numbers = pair_orders.with_sets(pair_orders.answered(numbers, rows), rows, ())
    for line in pair_orders.pairs(numbers):
        out[line["device"], line["task"], line["metric"], frozenset(_in_list(r) for r in line["rows"])].append(line)
    return out


def _in_list(r):
    return r["arm"], r["model_id"], r["artifact_file"], str(r["context_tokens"] or ""), r["campaign"]


def _on_page(point):
    a = point["a"]
    return point["arm"], a["model_id"], os.path.basename(a["model_file"] or ""), str(next(iter(a["contexts"]), "") or ""), os.path.basename(os.path.normpath(a["campaign"] or ""))


def cards(results, lines):
    """What the card of each row says of two runtimes beside what the list says: (how many pairs have an order in the list, how many of them the card names with words,
    [the pairs where the two say the opposite])."""
    orders, worded, apart = 0, 0, []
    for (_, device, _, task), rows in news.compute(records.read(results))["tables"].items():
        for row in filter(None, (standings.now(r) for front in rows for r in (front, *front.get("fold", ())))):      # with the releases that stand in it
            points = standings.settled(row)
            for rt, metric in itertools.product(standings.named(row)[1:], standings.SPEEDS):
                two = {_on_page(points[name]): name for name in (row["against"], rt)}
                found = lines.get((points[rt]["a"]["device"], task, metric, frozenset(two)), ())
                if len(found) != 1 or found[0]["leads"] is None:
                    continue
                line, = found
                reasons, words = standings.no_order(row, rt, metric), standings.order_with_words(row, rt, metric)
                ahead = two[_in_list(line["rows"][line["leads"]])]
                word = standings.stands(row, rt, metric)[0]
                said = {"ahead": row["against"], "behind": rt}.get(word) or words and words[0] or next(
                    (name for side, name in enumerate((row["against"], rt)) if any(x[1 + side] == standings.HIGHER for x in reasons)), None)
                orders, worded = orders + 1, worded + bool(words)
                if said != ahead and (said or reasons):
                    apart.append(f"{device} | {row['model']} {row['label']} | {task} | {metric} | {row['against']} and {rt}: the list has {ahead} ahead, the card {said or [why for why, *_ in reasons]}")
    return orders, worded, apart


def report(directory):
    """bench compare on one set of runs, as compare.report_phone and compare.report_campaign read it."""
    out, rows, cells = {}, [], collections.defaultdict(list)
    for row, record in compare.stored_rows(directory):
        if row["model_id"] and not (row["platform"] == "mac" and not row["made_again"]
                                    and row["thermal_initial"] not in {*compare.cell_gate.OK_THERMAL.split(","), "", None}):
            rows.append((row, record))
            cells[row["platform"], row["device"], render_dashboard.model_row(row["model_id"]) or row["model_id"], row["task"]].append(build_summary.as_csv_row(row))
    told = compare.reply_words(rows)
    for (platform, _, _, task), found in cells.items():
        arms = collections.defaultdict(list)
        for row in found:
            arms[row["runtime"], row["model_id"], row["model_file"], row["context_tokens"]].append(row)
        read = compare.warm_arm if platform in ("mac", "linux") else board.arm_row
        # own_run: compare has the files of the runs it has just made at hand. These are stored ones, whose files a reader has to get
        out.update(answers(platform, task, {arm: (arm[0], dict(compare.with_replies(read(some), compare.record_cell(some[-1]), told), own_run=False)) for arm, some in arms.items()}))
    return out


@contextlib.contextmanager
def newest_sets(every):
    """A results folder with the newest SETS sets of runs, and their rows of the summary."""
    board._first_steps()        # kept from here on: the ends of an estimated first token come from every run on record, as in the summary
    every = board.in_cells(every)
    newest = set(sorted({row["campaign"] for row in every if row["campaign"]}, key=os.path.basename)[-SETS:])
    rows = [row for row in every if row["campaign"] in newest]
    with tempfile.TemporaryDirectory(prefix="same-answer-") as tmp:
        Path(tmp, "raw").mkdir()
        for name in map(os.path.basename, newest):
            Path(tmp, "raw", name).symlink_to(RAW / name, target_is_directory=True)
        with open(Path(tmp, "device-runs.csv"), "w", encoding="utf-8", newline="") as fh:
            out = csv.DictWriter(fh, list(rows[0]) if rows else [])
            out.writeheader()
            out.writerows(rows)
        yield tmp, rows


def asked_everywhere(rows, results, today):
    """All four places on these rows of the summary -> (how many pairs each of them shares with another, the pairs with two answers, the
    pairs that all four have, the long prompts that three have). results: the folder with raw/ and, where it is not this checkout's, device-runs.csv."""
    PLAIN.clear()
    load, own = board.load, Path(results, "device-runs.csv")
    with patch.object(board, "load", lambda name: rows if name == "device-runs.csv" else load(name)):
        said = {"leaderboard": tables(board, board.generate), "bench compare": {}}
        for folder in sorted(Path(results, "raw").iterdir()):   # in here: whether a long prompt was answered is read from the same runs in both
            said["bench compare"].update(report(RAW / folder.name))
    said["dashboard"] = tables(render_dashboard, lambda: render_dashboard.build(
        os.path.join(board.ROOT, render_dashboard.DEFAULT_CELLS), os.path.join(board.ROOT, render_dashboard.DEFAULT_SCHEDULE),
        10, today, **({"summary_csv": str(own)} if own.exists() else {})))
    said["bench page"] = page(str(results))
    shared, apart = collections.Counter(), []
    all_four = long_prompts = 0
    for pair in set().union(*said.values()):
        found = {place: answer[pair] for place, answer in said.items() if pair in answer}
        if len(found) > 1:
            shared.update(found.keys())
            all_four += len(found) == 4
            if pair[2].startswith("long-context") and {"bench compare", "dashboard", "bench page"} <= found.keys():
                long_prompts += 1
            if found.get("bench page", found) == PLAIN.get(pair):
                found["bench page"] = next(answer for place, answer in found.items() if place != "bench page")
            if len(set(found.values())) > 1:
                apart.append("\n    ".join([" | ".join(map(str, pair)), *(f"{place}: {order}, {sorted(why)}" for place, (order, why) in found.items())]))
    return shared, sorted(apart), all_four, long_prompts


class OneAnswer(unittest.TestCase):
    def test_rejected_sets_do_not_displace_a_counted_set(self):
        row = board.load("device-runs.csv")[0]
        rows = [dict(row, campaign=f"results/raw/set-{i:03d}") for i in range(SETS)]
        excluded = [dict(row, campaign="results/raw/z", session_rejected="1"), dict(rows[-1], beside="b9")]
        with newest_sets(rows + excluded) as (_, selected):
            self.assertEqual(len(selected), SETS)
            self.assertEqual(selected[0], rows[0])

    def test_the_stored_runs(self):
        shared, apart, all_four, long_prompts = asked_everywhere(board.load("device-runs.csv"), RAW.parent, datetime.date(2026, 12, 31))
        self.assertEqual(apart, [], f"{len(apart)} pairs of numbers with two answers:\n" + "\n".join(apart[:8]))
        # each of the four has to take part, or the line above says nothing about it
        self.assertGreaterEqual(all_four, 20, dict(shared))
        self.assertGreater(long_prompts, 0)

    def test_the_card_of_a_row_never_denies_an_order_of_the_list(self):
        """scripts/pair_orders.py gives an order with words beside it, and the card has the place for them: it does not say "no certain order" there."""
        orders, worded, apart = cards(str(RAW.parent), listed(board.load("device-runs.csv")))
        self.assertEqual(apart, [], f"{len(apart)} of {orders} orders of the list are denied by a card:\n" + "\n".join(apart))
        self.assertGreaterEqual(orders, 5)
        self.assertGreater(worded, 0)  # iPhone CPU, ONNX Runtime and LiteRT-LM, one launch each

    def test_a_number_has_one_name(self):
        """The leaderboard names a row beside the pinned one by its stamp, `bench page` by the file it ran: one number all the same."""
        one = dict(device="d", model_id="m", model_file="f", campaign="results/raw/c", contexts=[2048], records=[("results/raw/c/1.json", "")])
        for stamp, build, same in (("b2", "b2-snapdragon", True), ("b2", "b2", False), ("b2", None, False), ("b2", "b3-snapdragon", False)):
            with patch.object(board, "_raw_file", lambda source, b=build: {"": {"conditions": {"engineBuild": b}}}):
                self.assertEqual(number("llama.cpp", {**one, "engine": stamp}) == number("llama.cpp", {**one, "engine": "b2-snapdragon"}), same, build)

    def test_compare_opens_the_stored_reply_again(self):
        """What only the stored reply says (it goes round in circles) is asked by the place of the record, which no column of it holds."""
        task, text = "long-context-1024-gen256", {"a": "The report names three causes. " * 60, "b": " ".join(chr(97 + n // 26) + chr(97 + n % 26) + "on" for n in range(260))}
        with tempfile.TemporaryDirectory(prefix="same-answer-") as tmp:
            folder = Path(tmp, "raw", "2026-12-23-fixture-mac")
            folder.mkdir(parents=True)
            for arm, name in (("litert-lm", "a"), ("mlx-swift", "b")):
                (folder / f"{name}.txt").write_text(text[name])
                (folder / f"{arm}.jsonl").write_text("".join(json.dumps({
                    "id": f"{name}{n}", "runtime": arm, "task": task, "timestamp": f"2026-12-23T01:0{n}:00Z", "engineVersion": "v1", "outputSample": text[name][:200],
                    "provenance": {"decodedText": f"{name}.txt"}, "model": {"id": "org/m", "file": name}, "conditions": {"iterationIndex": n},
                    "device": {"modelIdentifier": "Mac16,9", "systemName": "macOS"},
                    "metrics": {"decodeTokensPerSecond": 100 + n, "coldRun": n == 1}}) + "\n" for n in (1, 2, 3)))
            said = report(folder)
        self.assertTrue(said)
        for pair, (order, why) in said.items():
            self.assertIn("one reply went round in circles", why, pair)
            self.assertIsNone(order)

    def test_a_row_asked_with_a_text_is_looked_up_by_its_whole_name(self):
        """A benchmark that read a real text says so in its row's name. What is open about its reply is found all the same."""
        task = "native-benchmark-4096x256"
        with tempfile.TemporaryDirectory(prefix="same-answer-") as tmp:
            folder = Path(tmp, "raw", "2026-12-23-fixture-mac")
            folder.mkdir(parents=True)
            for name in ("a", "b"):
                (folder / f"{name}.jsonl").write_text("".join(json.dumps({
                    "id": f"{name}{n}", "runtime": "litert-lm", "task": task, "timestamp": f"2026-12-23T01:0{n}:00Z", "engineVersion": "v1",
                    "model": {"id": "org/m", "file": name}, "conditions": {"iterationIndex": n, "nativePrompt": "text"},
                    "device": {"modelIdentifier": "Mac16,9", "systemName": "macOS"},
                    "metrics": {"decodeTokensPerSecond": 100 + n, "coldRun": n == 1}}) + "\n" for n in (1, 2, 3)))
            said = report(folder)
        self.assertTrue(said)
        for pair, (order, why) in said.items():
            self.assertIn("no answer at this length", why, pair)
            self.assertIsNone(order)


if __name__ == "__main__":
    unittest.main()

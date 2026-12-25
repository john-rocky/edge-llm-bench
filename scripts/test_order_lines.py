#!/usr/bin/env python3
"""order_lines.py: the table of gaps that a results folder counts from its own runs, and the leaderboard's function that reads it."""
import contextlib
import csv
import io
import math
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import order_lines as lines  # noqa: E402
import pair_orders  # noqa: E402
import render_leaderboard as board  # noqa: E402
from history_page import history  # noqa: E402
from test_same_state import FOUR, NATIVE, row  # noqa: E402

SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "order_lines.py")
COLUMNS = next(csv.reader(open(os.path.join(board.ROOT, "results", "summary", "device-runs.csv"), newline="")))
NOTHING = lambda *_: set()  # noqa: E731
SAME = lambda r: ("1", "", "")  # noqa: E731


def runs(program, sitting, launches, plat="mac", arm="llama.cpp", hour=0, **extra):
    """The rows of one set of runs: launches of four passes, the first one cold; each launch with its value or with its three counted passes."""
    out = []
    for n, value in enumerate(launches):
        three = value if isinstance(value, list) else [value] * 3
        for i, v in enumerate([three[0], *three]):
            stamp = f"2026-12-20T{hour + n:02d}:{i if plat in ('mac', 'ios') else 0:02d}:00Z"
            out.append({**dict.fromkeys(COLUMNS, ""), **row(plat, arm, NATIVE, i == 0, timestamp=stamp,
                        **{**FOUR, "decode_tps": str(v), "campaign": sitting, "model_id": program, "model_file": f"{program}.gguf", **extra})})
    return out


def table(rows, revisions=NOTHING, system=SAME):
    return lines.table(list(lines.rows_of(rows)), revisions, system)


def gaps(found, metric="decode_tps", state="any"):
    return [x["gap_pct"] for x in found if x["metric"] == metric and x["state"] == state]


SIX = [100, 101, 102, 103, 104, 105]     # one launch a side: 105 against 100 is 5 %, the largest
WIDE = [100, 101, 102, 103, 104, 112]    # 112 against 100


class Counting(unittest.TestCase):
    def test_a_gap_is_between_the_ends_that_face_each_other(self):
        one = lambda *v: [lines.Launch(x, x, x) for x in v]  # noqa: E731
        self.assertAlmostEqual(lines.gap("decode_tps", one(110, 120), one(100, 104)), 100 * (110 / 104 - 1))
        self.assertAlmostEqual(lines.gap("decode_tps", one(100, 104), one(110, 120)), 100 * (110 / 104 - 1))
        self.assertEqual(lines.gap("decode_tps", one(100, 120), one(104, 130)), 0)
        # a single launch has its passes for its two ends, of two launches each is its middle pass
        passes = lines.Launch(126, 122, 130)
        self.assertAlmostEqual(lines.gap("decode_tps", [passes], one(100)), 22)
        self.assertAlmostEqual(lines.gap("decode_tps", [passes, passes], one(100, 100)), 26)
        self.assertEqual(lines.gap("ttft_ms", one(29), one(20)), 0)           # 45 %, but 9 ms
        self.assertAlmostEqual(lines.gap("ttft_ms", one(31), one(20)), 55)

    def test_launches_that_were_used_twice_are_not_independent(self):
        found = lines.Row(("mac", "M", "GPU", NATIVE, "decode_tps", "s"), ("p",), "a", [lines.Launch(v, v, v) for v in (1, 2, 3, 4, 5)])
        for n, ways, free in ((1, 10, 2), (2, 15, 1), (3, 0, 0)):
            pairs, independent = lines.inside(found, n)
            self.assertEqual((len(pairs), independent), (ways, free), n)
            self.assertAlmostEqual(sum(p.weight for p in pairs), 1 if ways else 0)

    def test_the_line_leaves_at_most_one_in_a_hundred(self):
        pair = lambda gap, program: lines.Pair(gap, 1, program, "a")  # noqa: E731
        pairs = [pair(g / 10, "a") for g in range(200)] + [pair(1, "b")] * 1000
        self.assertEqual(lines.line_of(pairs, 99), 19.9)            # nobody can say it of 99 pairs: the largest
        line = lines.line_of(pairs, 1200)
        self.assertLessEqual(lines.share_over(pairs, line), 1)
        self.assertGreater(lines.share_over(pairs, line - 0.1), 1)
        self.assertEqual(line, 19.5)                                 # every program weighs the same: 2 of the 100 pairs of "a" are 1 of 100

    def test_twelve_pairs_of_four_programs(self):
        four = [r for p in "abcd" for r in runs(p, "one", WIDE if p == "a" else SIX)]
        found = table(four)
        self.assertEqual(gaps(found), ["12.0"] * 4)
        self.assertEqual({x["state"] for x in found}, {"any", found[0]["state"], found[-1]["state"]})
        self.assertEqual([x["basis"] for x in found if (x["state"], x["metric"]) == ("any", "decode_tps")],
                         ["counted inside one set of runs"] + ["counted inside one set of runs, with 1 launch a side: the largest gap of them"] * 3)
        self.assertEqual({x["false_in_100"] for x in found}, {""}, "twelve pairs cannot promise 1 in 100")
        self.assertIn("12 independent pairs of 4 programs, largest gap 12.0, in one", found[0]["note"])
        self.assertEqual(gaps(table([r for p in "abcd" for r in runs(p, "one", SIX)])), ["5.0"] * 4)              # never under 5 %
        self.assertEqual(table([r for p in "abc" for r in runs(p, "one", SIX * 2)]), [])                          # three programs
        self.assertEqual(table([r for p in "abcd" for r in runs(p, "one", SIX[:5] if p == "a" else SIX)]), [])    # eleven pairs

    def test_more_launches_never_need_the_wider_gap(self):
        # with two launches a side counted from other rows than with one
        found = table([r for p in "abcdef" for r in runs(p, "one", [100, 101] * 6 if p != "a" else [100, 120] * 6)])
        values = [float(x) for x in gaps(found)]
        self.assertEqual(values, sorted(values, reverse=True))
        self.assertGreaterEqual(values[0], 20)

    def test_the_line_of_more_launches_from_pairs_of_fewer(self):
        # one of 50 pairs is wide. With one launch a side it is the line; two launches a side leave half of it, so 2 of 100 pairs may go over theirs
        pairs = [lines.Pair(40 if n == 0 else n / 20, 1, f"p{n}", "a") for n in range(50)]
        self.assertEqual([lines.line_of(pairs, 50, allowed) for allowed in (1, 2, 4)], [40, 2.45, 2.4])
        # the ends of a single launch are its passes, those of two are their middles: here no pair of launches lies apart, and every pair of middles does
        found = table([r for p in "abcd" for r in runs(p, "one", [[94, 100, 108], [100, 110, 118]] * 3)])
        self.assertEqual(gaps(found), ["10.0"] * 4)

    def test_the_cpu_of_a_phone_is_never_compared_across_two_sets_of_runs(self):
        sets = lambda arm: [r for p in "abcd" for n in range(4) for r in runs(p, f"set-{n}", [100 + n], hour=n, plat="android", arm=arm)[-1:]]  # noqa: E731
        self.assertEqual((len(gaps(table(sets("llama.cpp-gpu")))), table(sets("llama.cpp-cpu"))), (4, []))

    def test_two_sets_of_runs_count_where_one_says_too_little(self):
        def sets(**of_last):
            return [r for p in "abcd" for n, v in enumerate((100, 101, 102, 109)) for r in runs(p, f"set-{n}", [v], hour=n, **(of_last if n == 3 else {}))]
        found = table(sets())
        self.assertEqual(gaps(found), ["9.0"] * 4)
        self.assertIn("between two sets of runs", found[0]["basis"])
        # the last set is another file, another program, of before a repair, or the device was updated before it: nine pairs are left
        self.assertEqual(table(sets(model_sha256="f" * 64)), [])
        self.assertEqual(table(sets(engine_version="b9999")), [])
        self.assertEqual(table(sets(), revisions=lambda name, r: {name == "set-3"}), [])
        self.assertEqual(table(sets(), system=lambda r: (r["campaign"] == "set-3",)), [])
        with patch.object(board, "before_repair", lambda r: "a repair" if r["campaign"] == "set-3" else ""):
            self.assertEqual(table(sets()), [])

    def test_what_gets_no_order_from_one_launch_a_side(self):
        cpu = [r for p in "abcd" for r in runs(p, "one", SIX, plat="android", arm="llama.cpp-cpu", counted_pass="", launch_pass="")]
        for x in table(cpu):
            self.assertEqual(x["gap_pct"] == "no order", x["launches_a_side"] == 1, x)
        self.assertEqual(gaps(table([r for p in "abcd" for r in runs(p, "one", [100, 101, 102, 103, 104, 205 if p == "a" else 105])])), ["no order"] * 4)    # over 100 %

    def test_a_first_pass_beside_the_number_is_not_the_number(self):
        # an Android phone: the first passes scatter, the later ones are the number of this task
        rows = [r for p in "abcd" for r in runs(p, "one", SIX, plat="android", arm="llama.cpp-gpu")]
        for n, r in enumerate(x for x in rows if x["cold_run"] == "True"):
            r["decode_tps"] = str(50 + 30 * (n % 6))
        self.assertEqual({x["state"] for x in table(rows)} - {"any"}, {board.pass_state(rows[-1])})
        self.assertEqual(gaps(table(rows)), ["5.0"] * 4)

    def test_a_run_that_is_no_measurement_is_none_here(self):
        bad = [r for p in "abcd" for r in runs(p, "one", SIX) + runs(p, "one", [300], hour=12, text_check="FAIL: empty")]
        self.assertEqual(gaps(table(bad)), ["5.0"] * 4)


class Command(unittest.TestCase):
    def setUp(self):
        held = tempfile.TemporaryDirectory(prefix="order-lines-")
        self.addCleanup(held.cleanup)
        self.folder = pathlib.Path(held.name, "results")
        (self.folder / "raw").mkdir(parents=True)
        (self.folder / "summary").mkdir()

    def write(self, rows):
        with open(self.folder / "summary" / "device-runs.csv", "w", newline="") as file:
            writer = csv.DictWriter(file, COLUMNS, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(rows)

    def call(self, *more):
        return subprocess.run([sys.executable, SCRIPT, str(self.folder), *more], capture_output=True, text=True)

    def test_a_folder_gets_its_own_table_and_the_leaderboard_reads_it_first(self):
        self.assertIn(f"build_summary.py --raw-dir {self.folder}/raw --out-dir {self.folder}/summary", self.call().stderr)
        self.write([r for p in "abcd" for r in runs(p, "one", WIDE, prefill_tps="", ttft_ms="")])     # the reply alone
        got = self.call("--out", "-")
        self.assertEqual((got.returncode, got.stderr.count("\n")), (0, 1), got.stderr)
        self.assertFalse((self.folder / "order-lines.tsv").exists())
        self.assertEqual(self.call().returncode, 0)
        self.assertEqual((self.folder / "order-lines.tsv").read_text(), got.stdout)
        self.assertEqual(got.stdout.splitlines()[0].split("\t"), list(lines.FIELDS))

        device = runs("a", "one", [100])[0]["device"]
        head = "platform device device_id processor task metric state launches_a_side gap_pct".split()
        shared = [("mac", "Mac", device, "GPU", NATIVE, m, "any", n, "30.0") for m in ("decode_tps", "prefill_tps") for n in lines.LAUNCHES]
        shared += [("any", "any computer", "", "GPU", NATIVE, "ttft_ms", "any", n, "40.0") for n in lines.LAUNCHES]
        table_of_all = self.folder.parent / "all.tsv"
        table_of_all.write_text("\n".join("\t".join(map(str, r)) for r in [head, *shared]) + "\n")
        number = lambda arm, metric, v: (arm, board.arm_row(runs("a", "one", [v] * 2, arm=arm, **{metric: str(v)})))  # noqa: E731
        both = lambda metric: (number("llama.cpp", metric, 120), number("mlx-swift", metric, 100))  # noqa: E731
        with patch.object(board, "ORDER_LINES", True), patch.object(board, "ORDER_LINES_TSV", str(table_of_all)):
            board._order_lines.cache_clear()
            self.addCleanup(board._order_lines.cache_clear)
            asked = lambda metric: board._gap("mac", NATIVE, *both(metric), metric)  # noqa: E731
            self.assertEqual([asked(m) for m in ("decode_tps", "prefill_tps")], [30, 30])
            with patch.object(board, "ORDER_LINES_OWN", str(self.folder / "order-lines.tsv")):
                # its own number first; for a number it did not count the table of the repository goes on speaking
                self.assertEqual([asked(m) for m in ("decode_tps", "prefill_tps")], [12, 30])
                table_of_all.write_text("\n".join("\t".join(map(str, r)) for r in [head, *shared[8:]]) + "\n")
                board._order_lines.cache_clear()
                self.assertEqual([asked(m) for m in ("decode_tps", "ttft_ms", "prefill_tps")], [12, 40, math.inf])

    def test_the_results_of_the_repository_keep_their_table(self):
        """The repository with all records refuses to write a second table beside its own. A copy with the harness alone has only its owner's runs there."""
        self.write([r for p in "abcd" for r in runs(p, "one", WIDE)])
        os.makedirs(self.folder.parent / "scripts")
        said = []
        for archive in (True, False):
            if archive:
                (self.folder.parent / "scripts" / "render_results.py").touch()
            else:
                (self.folder.parent / "scripts" / "render_results.py").unlink()
            with patch.object(sys, "argv", ["order_lines.py", str(self.folder)]), patch.object(lines, "__file__", str(self.folder.parent / "scripts" / "order_lines.py")), \
                    contextlib.redirect_stderr(io.StringIO()) as told:
                try:
                    lines.main()
                    said.append("written")
                except SystemExit:
                    said.append("name a file with --out" in told.getvalue())
        self.assertEqual((said, (self.folder / "order-lines.tsv").exists()), ([True, "written"], True))

    def test_a_program_that_reads_another_folder_reads_its_table(self):
        self.write([r for p in "abcd" for r in runs(p, "one", WIDE)])
        with patch.object(board, "ORDER_LINES_OWN", ""), contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            pair_orders.main(["--summary", str(self.folder / "summary" / "device-runs.csv")])
            self.assertEqual(board.ORDER_LINES_OWN, str(self.folder / "order-lines.tsv"))
            history.main(["page", "--results", str(self.folder), "--out", str(self.folder / "page.html")])
            self.assertEqual(board.ORDER_LINES_OWN, str(self.folder / "order-lines.tsv"))


if __name__ == "__main__":
    unittest.main()

#!/usr/bin/env python3
"""render_leaderboard.arm_row reads prefill and TTFT over the runs of the regime the cell headlines
(headline_regime), as the surfaces read decode (cold-warm-split; 2026-11-06). Pooled over both
regimes, a cell whose cold and warm prefill read apart moved with the mix of its runs: the Pixel 11 Pro
Qwen3 0.6B CPU long-context-1024 cell read 168.6 tok/s on 2026-11-05 and 119.3 on the 2026-11-06 retake
(prefill-drop held the post) where cold against cold read -3.5 %.

  python3 scripts/test_prefill_regime.py

Synthetic rows, and the cells of the committed summary in PoolsByName (no device, no network)."""
import collections
import csv
import datetime
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import build_summary  # noqa: E402
import bench_common  # noqa: E402
import render_dashboard  # noqa: E402
import render_leaderboard  # noqa: E402
from render_leaderboard import arm_row  # noqa: E402


def row(prefill, cold, first_ever=False, platform="android", task="long-context-1024-gen256",
        minute=0, ttft=None):
    """One device-runs.csv row as csv.DictReader returns it (every value a string): the columns
    arm_row reads, one session (one campaign), a fixed decode."""
    campaign = "results/raw/2026-11-06-fixture-android"
    return {
        "source": f"{campaign}/app-path-android/r{minute}.json", "campaign": campaign,
        "platform": platform, "timestamp": f"2026-11-06T09:{minute:02d}:00Z",
        "runtime": "litert-lm-cpu", "engine_version": "v0.19.0", "model_id": "org/model",
        "model_file": "model.litertlm", "quantization": "INT4 (fixture)", "task": task,
        "decode_tps": "20.0", "prefill_tps": str(prefill),
        "ttft_ms": str(ttft if ttft is not None else round(1339 / prefill * 1000, 1)),
        "mem_footprint_median_mb": "", "mem_resident_median_mb": "800.0",
        "mem_footprint_peak_mb": "", "mem_resident_peak_mb": "830.0",
        "thermal_initial": "nominal", "cold_run": str(cold),
        "first_ever": "True" if first_ever else "", "text_check": "PASS",
        "cpu_capped": "false", "cpu_cap_drop_pct": "0.0", "backend_registered": "",
    }


def launches(pairs, first_ever_first=False):
    """Two-iteration launches, (cold prefill, warm prefill) each, in order."""
    rows = []
    for i, (c, w) in enumerate(pairs):
        rows += [row(c, True, first_ever=first_ever_first and i == 0, minute=2 * i),
                 row(w, False, minute=2 * i + 1)]
    return rows


class PrefillRegime(unittest.TestCase):
    def test_the_pixel_11_pro_case_reads_cold_against_cold(self):
        # the Qwen3 0.6B CPU long-context-1024 cell (results/raw/2026-11-05-dashboard-v1-pixel11pro-
        # a-android: its first-ever cold run 114.1 out of the pool; results/raw/2026-11-06-dashboard-
        # v1-pixel11pro-retake-4cells-android: no first-ever run, one warm run at 115.21)
        nov5 = arm_row(launches([(114.1, 169.05), (119.15, 172.38), (120.36, 168.62)], True))
        nov6 = arm_row(launches([(122.99, 115.21), (113.17, 176.23), (115.52, 175.88)]))
        self.assertEqual(nov5["prefill_regime"], "cold")
        self.assertAlmostEqual(nov5["prefill"], 119.755)   # pooled with the warm runs: 168.62
        self.assertAlmostEqual(nov6["prefill"], 115.52)    # pooled: 119.255
        self.assertAlmostEqual((nov6["prefill"] / nov5["prefill"] - 1) * 100, -3.54, places=2)
        # TTFT is read over the same runs
        self.assertAlmostEqual(nov6["ttft"], round(1339 / 115.52 * 1000, 1))

    def test_apple_text_cells_read_warm(self):
        rows = [row(p, c, platform="ios", task="short-chat", minute=i)
                for i, (p, c) in enumerate([(50.0, True), (300.0, False), (310.0, False), (320.0, False)])]
        a = arm_row(rows)
        self.assertEqual((a["prefill_regime"], a["prefill"]), ("warm", 310.0))

    def test_a_protocol_cell_reads_warm_where_its_session_has_warm_runs(self):
        task = "native-benchmark-1024x256"
        warm = [row(p, c, task=task, minute=i)
                for i, (p, c) in enumerate([(700.0, True), (900.0, False), (910.0, False)])]
        a = arm_row(warm)
        self.assertEqual((a["prefill_regime"], a["prefill"]), ("warm", 905.0))
        cold = [row(p, True, task=task, minute=i) for i, p in enumerate([700.0, 720.0, 740.0])]
        a = arm_row(cold)
        self.assertEqual((a["prefill_regime"], a["prefill"]), ("cold", 720.0))

    def test_a_cold_only_cell_does_not_move(self):
        rows = [row(p, True, task="short-chat", minute=i) for i, p in enumerate([20.4, 26.9, 11.2])]
        a = arm_row(rows)
        self.assertEqual((a["prefill_regime"], a["prefill"]), ("cold", 20.4))

    def test_a_session_of_two_platforms_keeps_the_pool_of_all_its_runs(self):
        rows = [row(100.0, True, minute=0), row(300.0, False, platform="ios", minute=1),
                row(200.0, True, minute=2)]
        a = arm_row(rows)
        self.assertEqual((a["prefill_regime"], a["prefill"]), ("", 200.0))

    def test_a_windows_row_of_two_passes_keeps_its_older_number(self):
        # Gemma 4 E2B on the RTX 5080 (results/raw/2026-11-10-windows-qos-e2b-litert, (prefill, decode) of the two passes
        # of each launch; launch 1 built the caches, and the records mark its first pass)
        launches_ = [((35.07, 132.47), (1285.25, 153.38)), ((21.25, 130.58), (1279.85, 153.58)),
                     ((20.99, 130.24), (1252.52, 152.59))]
        rows = [dict(row(prefill, k == 0, first_ever=n == 0 and k == 0, platform="windows", task="short-chat",
                         minute=2 * n + k, ttft=20.0 if k else 950.0), decode_tps=str(decode), runtime="litert-lm-gpu")
                for n, passes in enumerate(launches_) for k, (prefill, decode) in enumerate(passes)]
        a = arm_row(rows)
        self.assertEqual(render_leaderboard.headline_regime("windows", "short-chat", a), "cold")
        self.assertEqual((a["prefill_regime"], a["cold_n"], a["ttft"], a["second_pass_due"]), ("cold", 2, 950.0, False))
        self.assertAlmostEqual(a["prefill"], 21.12)
        self.assertAlmostEqual(a["cold_median"], 130.41)

    def test_a_windows_cell_without_a_valid_second_pass_has_no_number(self):
        def launches_(**second):
            return [{**row(21.0 if k == 1 else 1266.0, k == 1, platform="windows", task="short-chat", minute=n, ttft=950.0),
                     "source": "one.jsonl", "runtime": "litert-lm-gpu", "counted_pass": "5", "launch_pass": str(k), **(second if k > 1 else {})}
                    for n in range(3) for k in range(1, 6)]
        gone = [r for r in launches_() if r["cold_run"] == "True"]
        for why, rows in (("missing", gone), ("text check failed", launches_(text_check="FAIL:text-repetition-loop")),
                          ("no reply speed", launches_(decode_tps=""))):
            with self.subTest(why):
                a = arm_row(rows)
                self.assertEqual(render_leaderboard.headline_regime("windows", "short-chat", a), "warm")
                self.assertEqual((a["warm"], a["warm_n"], a["prefill"], a["ttft"]), (None, 0, None, None))
                # the first passes are still there, under their own name
                self.assertEqual((a["cold_median"], a["cold_prefill"], a["cold_n"]), (20.0, 21.0, 3))
        # one launch without its later passes: the other two still give the number
        a = arm_row(launches_()[:11])
        self.assertEqual((a["prefill"], a["warm_n"]), (1266.0, 2))
        # the table says why the cell is empty, and a cell with its later passes says nothing of the kind
        for rows, want in ((gone, "— (no valid later pass: 3 launches have a valid first one)"),
                           (launches_(), "20.0 (warm)")):
            with tempfile.TemporaryDirectory(prefix="prefill-regime-") as tmp:
                rows = [{**r, "device": "PC", "context_tokens": "2048"} for r in rows]
                with open(os.path.join(tmp, "runs.csv"), "w", newline="") as fh:
                    writer = csv.DictWriter(fh, fieldnames=list(rows[0]))
                    writer.writeheader()
                    writer.writerows(rows)
                with open(os.path.join(tmp, "one.cells"), "w") as fh:
                    fh.write("windows litert-lm org/model short-chat backend=gpu file=model.litertlm context-tokens=2048 runs=4\n")
                (cell,), _ = render_dashboard.build(
                    os.path.join(tmp, "one.cells"), os.path.join(tmp, "none.json"), 9999, datetime.date(2026, 11, 7),
                    summary_csv=os.path.join(tmp, "runs.csv"), raw_dirs=[tmp])
                self.assertTrue(render_dashboard.grid_text(cell).startswith(want), render_dashboard.grid_text(cell))

    def many_passes(self, launches_, first_ever=(), **bad):
        """Windows text rows of launches of n passes, (prompt, reply, first token) each, as the summary holds them;
        bad = {"n<launch>p<pass>": columns}."""
        return [{**row(prompt, k == 1, first_ever=n in first_ever, platform="windows", task="short-chat", minute=n, ttft=ttft),
                 "source": "one.jsonl", "decode_tps": str(reply), "runtime": "llama.cpp-cuda", "counted_pass": str(len(passes)),
                 "launch_pass": str(k), **bad.get(f"n{n}p{k}", {})}
                for n, passes in enumerate(launches_) for k, (prompt, reply, ttft) in enumerate(passes, 1)]

    FIVE = [[(90, 100, 300), (900, 480, 31), (700, 470, 30), (1000, 460, 29), (1010, 481, 30)],
            [(80, 110, 310), (990, 500, 27), (980, 490, 28), (600, 495, 40), (2000, 500, 28)],
            [(70, 120, 320), (800, 400, 33), (810, 410, 34), (820, 420, 32), (825, 415, 33)]]

    def test_five_passes_give_the_middle_of_two_to_four_and_the_cell_the_middle_of_its_launches(self):
        rows = self.many_passes(self.FIVE)
        kept = [dict(r) for r in rows]
        a = arm_row(rows)
        # launch by launch: prompt 900, 980, 810; reply 470, 495, 410; first token 30, 28, 33, each its own middle
        self.assertEqual((a["prefill"], a["warm"], a["ttft"], a["warm_n"], a["prefill_regime"]), (900.0, 470.0, 30.0, 3, "warm"))
        self.assertAlmostEqual(a["spread"], (495 - 410) / 470 * 100)
        self.assertEqual((a["cold_prefill"], a["cold_median"], a["cold_ttft"], a["cold_n"]), (80.0, 110.0, 310.0, 3))
        self.assertEqual(a["n"], 6)
        # one launch whose fifth pass jumps does not make a rising cell: the middle one of the three is 1.12, 2.04, 1.02
        self.assertEqual({m: round(v) for m, v in a["rising"].items()}, {"prefill_tps": 12})
        self.assertEqual(render_leaderboard.rising_reason(a),
                         "still rising: pass 5 over the middle of passes 2 to 4, prompt 12 %")
        self.assertEqual(rows, kept)  # the summary keeps every pass as it was
        once = bench_common.launch_rows(rows)
        self.assertEqual(([r["launch_pass"] for r in once], bench_common.launch_rows(once)), (["1", "2-4"] * 3, once))
        # the fifth pass is in no number: without it, or with another one, the same cell
        four = arm_row(self.many_passes([passes[:4] for passes in self.FIVE]))
        other = arm_row(self.many_passes([passes[:4] + [(1, 1, 9999)] for passes in self.FIVE]))
        for b in (four, other):
            self.assertEqual(b["rising"], {})
            self.assertEqual({k: v for k, v in b.items() if k != "rising"}, {k: v for k, v in a.items() if k != "rising"})
        # a shorter first token is the faster one; 5 % is not more than 5 %
        for fifth, want in (((900, 480, 20), {"ttft_ms": 50}), ((945, 504, 30), {}), ((900, 505, 30), {"decode_tps": 5})):
            b = arm_row(self.many_passes([[(90, 100, 300)] + [(900, 480, 30)] * 3 + [fifth]] * 3))
            self.assertEqual({m: round(v) for m, v in b["rising"].items()}, want, fifth)

    def test_the_last_of_five_passes_makes_no_lead(self):
        # passes 2 to 5 = 103, 104, 107, 109 beside another runtime's steady 100: the last pass would lead by 9 %, the launch's
        # number by 4 %, less than two numbers of one sitting have to lie apart for an order (5 %)
        a = arm_row(self.many_passes([[(50, 50, 90), (103, 103, 90), (104, 104, 90), (107, 107, 90), (109, 109, 90)]] * 3))
        other = arm_row(self.many_passes([[(50, 50, 90)] + [(100, 100, 90)] * 4] * 3))
        self.assertEqual([(x["prefill"], x["warm"]) for x in (a, other)], [(104.0, 104.0), (100.0, 100.0)])
        self.assertLess(a["warm"] / other["warm"], 1.05)
        self.assertGreater(109 / other["warm"], 1.05)
        self.assertEqual((a["rising"], other["rising"]), ({}, {}))  # 109 is 4.8 % over 104, not more than 5 %

    def test_the_cell_is_the_middle_of_the_launches_not_of_all_their_passes(self):
        # launch by launch 10, 20 and 30; one middle over the nine passes would be 21
        rows = self.many_passes([[(5, 5, 9)] + [(v, v, 9) for v in vs] for vs in ((9, 10, 25), (19, 20, 21), (22, 30, 31))])
        self.assertEqual((arm_row(rows)["prefill"], arm_row(rows)["warm"], arm_row(rows)["warm_n"]), (20.0, 20.0, 3))

    def test_a_launch_that_lacks_one_of_passes_two_to_four_gives_no_number(self):
        for bad in ({"text_check": "FAIL:text-repetition-loop"}, {"run_flags": "prompt-cache-used"}, {"decode_tps": ""}):
            for k in (2, 3, 4):
                a = arm_row(self.many_passes(self.FIVE, **{f"n1p{k}": bad}))
                self.assertEqual((a["warm_n"], a["warm"], a["prefill"]), (2, 440.0, 855.0), (bad, k))
            # of the fifth pass nothing is asked
            a = arm_row(self.many_passes(self.FIVE, n1p5=bad))
            self.assertEqual((a["warm_n"], a["warm"], a["prefill"]), (3, 470.0, 900.0), bad)
        a = arm_row([r for r in self.many_passes(self.FIVE) if r["launch_pass"] != "3"])
        self.assertEqual((a["warm"], a["prefill"], a["ttft"], a["cold_n"], a["second_pass_due"]), (None, None, None, 3, True))
        # the launch that built the caches is out with all its passes, and with its fifth
        a = arm_row(self.many_passes(self.FIVE, first_ever=(0,)))
        self.assertEqual((a["warm_n"], a["warm"], a["prefill"], a["cold_n"]), (2, 452.5, 895.0, 2))

    def test_two_or_three_passes_read_the_first_one(self):
        for n in (2, 3):
            a = arm_row(self.many_passes([passes[:n] for passes in self.FIVE]))
            self.assertEqual(render_leaderboard.headline_regime("windows", "short-chat", a), "cold")
            self.assertEqual((a["prefill"], a["cold_median"], a["ttft"], a["cold_n"], a["rising"]), (80.0, 110.0, 310.0, 3, {}))
        # a row that names no last pass is its own run, whatever stands beside it
        plain = [row(100.0, True), row(200.0, False)]
        self.assertEqual(bench_common.launch_rows(plain), plain)

    def test_launches_of_one_second_are_told_apart_by_their_passes(self):
        rows = [dict(r, timestamp="2026-11-06T09:00:00Z") for r in self.many_passes(self.FIVE)]
        self.assertEqual((arm_row(rows)["warm_n"], arm_row(rows)["warm"]), (3, 470.0))

    def test_a_windows_launch_of_one_pass_keeps_it(self):
        rows = [dict(row(p, True, platform="windows", task="short-chat", minute=i), runtime="llama.cpp-cuda")
                for i, p in enumerate([323.9, 309.7])]
        a = arm_row(rows)
        self.assertEqual(render_leaderboard.headline_regime("windows", "short-chat", a), "cold")
        self.assertEqual((a["prefill_regime"], a["warm"]), ("cold", None))
        self.assertAlmostEqual(a["prefill"], 316.8)

    def test_a_phones_text_cell_keeps_its_first_pass(self):
        # there a second pass is often the slower one (the clock ceiling falls): not this rule's to change
        a = arm_row(launches([(481.8, 270.0), (480.0, 268.0)]))
        self.assertEqual(render_leaderboard.headline_regime("android", "long-context-1024-gen256", a), "cold")
        self.assertEqual((a["prefill_regime"], a["prefill"]), ("cold", 480.9))

    def test_the_rule_is_render_dashboards(self):
        # one rule: render_dashboard's names are render_leaderboard's objects
        self.assertIs(render_dashboard.headline_regime, render_leaderboard.headline_regime)
        self.assertIs(render_dashboard.REGIME, render_leaderboard.REGIME)
        self.assertIs(render_dashboard.PROTOCOL_TASK_PREFIX, render_leaderboard.PROTOCOL_TASK_PREFIX)


class PoolsByName(unittest.TestCase):
    """Whoever shows a number may take the runs behind it from arm_row's own lists, by their names, when it returns. A name that holds the
    finished number there instead of the runs breaks that."""
    POOLS = {"warm": "warm", "cold": "cold_median", "prefill": "prefill", "ttft": "ttft", "mem": "mem", "mem_peak": "mem_peak"}

    def read(self, rows):
        """-> (arm_row's result, its lists by name)."""
        kept = {}

        def at_return(frame, event, _):
            if event == "return" and frame.f_code is arm_row.__code__:
                kept.update({name: frame.f_locals.get(name) for name in self.POOLS})

        before = sys.getprofile()
        sys.setprofile(at_return)
        try:
            return arm_row(rows), kept
        finally:
            sys.setprofile(before)

    def test_two_launches_leave_the_runs_of_both(self):
        rows = [row(p, i % 4 == 0, platform="mac", task="short-chat", minute=i, ttft=t)
                for i, (p, t) in enumerate([(50.0, 90), (300.0, 31), (310.0, 33), (320.0, 32),
                                            (55.0, 95), (330.0, 41), (340.0, 45), (350.0, 42)])]
        a, pools = self.read(rows)
        self.assertEqual(pools["ttft"], [31, 33, 32, 41, 45, 42])
        self.assertEqual(pools["prefill"], [300, 310, 320, 330, 340, 350])
        self.assertEqual(a["ttft"], 37)          # the middle one of 32 and 42, the launches' own numbers

    def test_every_cell_of_the_table_has_lists(self):
        cells = collections.defaultdict(list)
        for r in render_leaderboard.load("device-runs.csv"):
            cells[tuple(r[k] for k in ("device", "runtime", "model_id", "task", "context_tokens"))].append(r)
        self.assertGreater(len(cells), 100)
        for cell, rows in cells.items():
            a, pools = self.read(rows)
            for name, number in self.POOLS.items():
                runs = pools[name]
                self.assertIsInstance(runs, list, (cell, name))
                self.assertTrue(all(isinstance(v, float) for v in runs), (cell, name))
                if a[number] is not None:
                    self.assertTrue(runs and min(runs) <= a[number] <= max(runs), (cell, name, a[number], runs))


if __name__ == "__main__":
    unittest.main()

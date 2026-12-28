"""Whole-machine load, from a Mac record to the loss table and the order."""
import os
import sys
import unittest
from unittest.mock import patch

import build_summary
import count_beside_cost as count
import record_forms
import render_leaderboard as board

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "history_page"))
import standings  # noqa: E402


class WholeMac(unittest.TestCase):
    def test_records(self):
        folder = "results/raw/2026-12-29-test-mac"
        log = {("2026-12-29-test-mac", "a.jsonl"): [("2026", "2027", 0, 8)]}
        for runtime, threads, host, want in (
                ("litert-lm-cpu", {"threads": 4}, {"pass": {"othersCores": 0}, "launch": {"othersCores": 4}}, 0),
                ("executorch-xnnpack", {"cpuThreads": 8}, {"launch": {"othersCores": 3.2}}, 3.2),
                ("onnxruntime-genai-cpu", {"threads": "engine default"}, {"pass": {"othersCores": 2.4}}, 2.4),
                ("litert-lm-cpu", {}, {"beforeLaunch": {"busyCores": 1}}, None),
                ("litert-lm-gpu", {}, {"pass": {"othersCores": 2}}, None),
                ("coreml-ane", {}, {"launch": {"othersCores": 2}}, None)):
            d = {"runtime": runtime, "timestamp": "2026-12-29T09:00:00Z", "device": {"systemName": "macOS", "modelIdentifier": "Mac16,9"},
                 "metrics": {"decodeTokensPerSecond": 21}, "conditions": dict(threads, busyOthers=["x:90%"], hostLoad=host)}
            with patch.object(build_summary, "_beside_counted", return_value=log):
                r = build_summary.device_row(folder + "/a.jsonl", d, {}, campaign=folder)
            self.assertEqual((r["beside_cores"], r["beside_read"]), (8, "counted passes") if want is None else (want, "whole machine"))
            self.assertEqual(board._load_unread(r), runtime == "litert-lm-cpu" and want is None)
            self.assertEqual(build_summary.beside_unread([r]), {})
        self.assertIn(("word", "beside_read", "whole machine"), record_forms.listed().ways)
        self.assertTrue(board._load_unread(dict(r, runtime="litert-lm-cpu", beside_read="", beside_cores="")))

    def test_counted_passes_of_the_summary(self):
        def run(n, cores, speed, **more):
            r = dict.fromkeys(build_summary.DEVICE_FIELDS, "")
            r.update(platform="mac", runtime="litert-lm-cpu", device="Mac16,9", campaign="test", engine_version="v1", model_file="a",
                     source=f"{n // 4}.jsonl", timestamp=str(n), prompt_tokens="1024", cold_run=str(n % 4 == 0),
                     beside_cores=str(cores), beside_read="whole machine", decode_tps=str(speed), cpu_threads="4")
            return dict(r, **more)
        rows = [run(0, 3, 1), run(1, 1, 100), run(2, 2, 110), run(3, 2.5, 100), run(4, 4, 10), run(5, 4, 105),
                run(6, 4, 84), run(7, 6, 75), run(9, 3, 1, beside_read="counted passes"), run(10, 3, 1, text_check="FAIL"),
                run(11, 3, 1, model_file="b"), run(13, 3, 1, beside="two-samplers"), run(14, 9, 1)]
        costs = count.costs(count.rows(rows, []))
        self.assertEqual([(x["cores_from"], x["launches"], x["passes"], x["cost_pct"]) for x in costs],
                         [(2.5, 1, 1, "5.0"), (4, 1, 2, "25.0"), (6, 1, 1, "40.0")])

    def test_impossible_load_is_not_evidence(self):
        for value in (17, -1, True, float("inf"), float("nan")):
            record = {"device": {"processorCount": 16}, "conditions": {"hostLoad": {"pass": {"othersCores": value}}}}
            self.assertIsNone(build_summary.beside_host_of(record), value)

    def test_zero_ticks_are_not_a_quiet_pass(self):
        ticks = dict(user=0, idle=0, system=0, nice=0)
        record = {"conditions": {"hostLoad": {"pass": dict(ticks=ticks, othersCores=0, engineCores=7.77)}}}
        self.assertIsNone(build_summary.beside_host_of(record))
        ticks["idle"] = 1
        self.assertEqual(build_summary.beside_host_of(record), 0)

    def test_the_reply_has_one_line_for_both_prompt_lengths(self):
        runs = [count.Pass(i, cores, speed, speed, tokens) for i, (cores, speed, tokens) in
                enumerate([(1, 100, 19), (2, 100, 19), (3, 80, 19), (3, 50, 1024)])]
        costs = list(count.costs({("Mac16,9", "litert-lm", "4"): runs}))
        self.assertEqual([(x["task"], x["launches"], x["cost_pct"]) for x in costs],
                         [("1K and longer", 1, "100.0"), ("short chat", 1, "25.0"), ("any", 2, "100.0")])

    def test_a_runtime_measured_more_often_gets_no_more_room(self):
        """From twenty passes on the one in twenty that lost most is left out; below that the largest loss counts."""
        self.assertEqual([count.within(range(n)) for n in (1, 19, 20, 40, 41)], [0, 18, 18, 37, 38])

    def test_each_pass_has_its_own_loss(self):
        from test_same_state import row, LONG, FOUR
        import colour_evidence
        runtime = "onnxruntime-genai-cpu"

        def number(groups):
            return runtime, board.arm_row([row("mac", runtime, LONG, n == 0, speed, 4 * i + n, **FOUR, device="Mac16,9",
                                                beside_read="whole machine", beside_cores=str(load), ttft_ms="100")
                                           for i, group in enumerate(groups) for n, (speed, load) in enumerate([(100, 17), *group])])

        def evidence(one):
            effects, _ = colour_evidence.collect(board, "mac", LONG, "CPU", {"a": one}, {"a": 100}, "decode_tps", {})
            return [float(e.high) for e in effects["a"] if e.kind == "other programs"]

        line = dict(platform="mac", machine="Mac16,9", engine="onnxruntime-genai", threads="default", number="reply",
                    reading="whole machine", task="any", cores_from="2.5", cores_to="4", cost_pct="10")
        with patch.object(board, "_beside_costs", return_value=[line, dict(line, number="prompt", task="1K and longer", cost_pct="25")]):
            quiet, open_run = [(100, 1)] * 3, [(103, 12)] * 3
            busy = [(99, 12), (100, 3), (104, 1)]
            one = number([quiet, busy])
            self.assertEqual(one[1]["few_beside"], {})
            self.assertAlmostEqual(board.beside_cost("mac", one, "decode_tps"), 5)
            self.assertAlmostEqual(board.beside_cost("mac", one, "ttft_ms"), 100 / 90 * 100 - 100)
            self.assertIn("12.0 cores", board.beside_mark("mac", *one))
            self.assertIn("10.3 %", board.beside_mark("mac", *one))
            self.assertEqual(evidence(one), [105])
            best, span = board._ends("mac", LONG, one, "decode_tps")[2]
            self.assertAlmostEqual(best, 105)
            self.assertAlmostEqual(span[1], 110)
            one = number([quiet, quiet, quiet, open_run])
            self.assertEqual(board._ends("mac", LONG, one, "decode_tps")[2], (100, [100, 103, 12]))
            one = number([quiet, open_run])
            self.assertIsNone(board.beside_cost("mac", one, "decode_tps"))
            self.assertIsNone(board.beside_cost("mac", one, "ttft_ms"))
            self.assertEqual(evidence(one), [])

    def test_renew_a_folders_own_lines(self):
        import contextlib
        import csv
        import io
        import json
        from pathlib import Path
        import tempfile
        import renew_lines

        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            table = folder / "beside-cost.tsv"
            summary = folder / "device-runs.csv"
            table.write_bytes(Path(board.BESIDE_COST_TSV).read_bytes())
            with summary.open("w", newline="") as out:
                write = csv.DictWriter(out, build_summary.DEVICE_FIELDS)
                write.writeheader()
                for n in range(20):
                    write.writerow(dict(device="Another Mac", platform="mac", runtime="litert-lm-cpu", cpu_threads="4",
                                        campaign="2026-12-29-night", source=f"{n // 4}.jsonl", timestamp=f"{n:02d}", cold_run=n % 4 == 0,
                                        prompt_tokens=1024, decode_tps=80 if n % 4 == 3 else 100,
                                        beside_read="whole machine", beside_cores=3 if n % 4 == 3 else 1))
            output = io.StringIO()
            with patch.object(count, "SUMMARY", summary), patch.object(board, "BESIDE_COST_TSV", table), contextlib.redirect_stdout(output):
                with patch.object(sys, "argv", ["count", "--own", "--check", "--sources"]), self.assertRaises(SystemExit):
                    count.main()
                with patch.object(sys, "argv", ["count", "--own", "--write", "--sources"]):
                    count.main()
            *key, evidence = json.loads(output.getvalue().splitlines()[0].removeprefix("SOURCE "))
            self.assertIn("2026-12-29-night", evidence)
            self.assertEqual(renew_lines.lines(table), {tuple(key): (25, "quiet")})
            self.assertNotIn("Mac16,9", table.read_text())
            one = "litert-lm-cpu", dict(device="Another Mac", cpu_threads=["4"], beside_read="whole machine", beside_cores=3, prompt_tokens=19)
            with patch.dict(board.changed.OWN_TABLES, {"Another Mac": tmp}):
                self.assertEqual(board.beside_cost("mac", one, "decode_tps"), 25)

    def test_a_different_context_cannot_supply_a_quiet_reference(self):
        def run(n, context, cores, speed):
            r = dict.fromkeys(build_summary.DEVICE_FIELDS, "")
            r.update(platform="mac", runtime="litert-lm-cpu", device="Mac16,9", campaign="test", engine_version="v1",
                     context_tokens=str(context), source=f"{n}.jsonl", timestamp=str(n), prompt_tokens="1024",
                     cold_run="False", beside_read="whole machine", beside_cores=str(cores), decode_tps=str(speed))
            return r
        records = [run(1, 2048, 1, 100), run(2, 2048, 1, 100), run(3, 4096, 3, 50)]
        self.assertEqual(list(count.costs(count.rows(records, []))), [])

    def test_load_cost_uses_the_same_sampler(self):
        def run(sampler, n, cores, speed):
            return dict(set="sampler", engine="litert-lm", threads="4", model="m", version="v1", task="short-chat",
                        launch=f"m_sampler-{sampler}_ctx2048.jsonl#{n}", others_cores=cores, cold="0",
                        reply_tps=speed, prompt_tps="", prompt_tokens="19")
        trial = [run("file", 1, "1", 200), run("file", 2, "1", 200),
                 run("top1", 1, "1", 100), run("top1", 2, "1", 100), run("top1", 3, "3", 80)]
        line, = count.costs(count.rows([], trial))
        self.assertEqual(line["cost_pct"], "25.0")

    def test_reference(self):
        def losses(low):
            runs = [count.Pass(i, cores, speed, None, 19) for i, cores, speed in [(0, low, 100), (1, 4, 80)]]
            return [(loss, ref) for _, loss, ref in count.losses(runs, 2.5, "reply")]
        self.assertEqual(losses(2), [])     # only one quiet pass
        self.assertEqual(losses(3.49), [(25, "least load")])
        self.assertEqual(losses(3.5), [])

    def test_readings_stay_apart(self):
        def point(read, cores):
            return {"platform": "mac", "arm": "litert-lm-cpu",
                    "a": dict(device="Mac16,9", cpu_threads=["default"], beside_read=read, beside_cores=cores, prompt_tokens=1024)}
        old, new = point("counted passes", 1.2), point("whole machine", 2.49)
        self.assertEqual(standings.load_beside(old), 1.2)
        self.assertIsNone(standings.load_beside(new))
        self.assertFalse(board._beside_others("mac", new))
        for first, second in ((old, new), (new, old)):
            self.assertEqual(standings.loads_apart(first, second), board.LOAD_UNKNOWN)
        line = dict(platform="mac", machine="Mac16,9", engine="litert-lm", threads="default", number="reply",
                    task="1K and longer", cores_from="2.5", cores_to="4", reading="programs", cost_pct="50")
        with patch.object(board, "_beside_costs", return_value=[line, dict(line, reading="whole machine", cost_pct="7")]):
            def cost(cores, read="whole machine"):
                return board.beside_cost("mac", ("litert-lm-cpu", point(read, cores)["a"]), "decode_tps")
            self.assertEqual([cost(n) for n in (2.49, 2.5, 3.99, 4, 9)], [0, 7, 7, None, None])
            self.assertEqual(cost(3, "before the start"), 50)


if __name__ == "__main__":
    unittest.main()

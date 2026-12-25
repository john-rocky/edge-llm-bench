#!/usr/bin/env python3
"""Device-free checks of the same-pass-rule (methodology/fairness-rules.md; CI: leaderboard-check): which
repetition of a llama-bench test counts, from the record and its log to the summary row, the cell, the pair and the
regression watch, and what the runners ask llama-bench for.

  python3 scripts/test_same_pass.py
"""
import contextlib
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import build_summary  # noqa: E402
import pair  # noqa: E402
import bench_common  # noqa: E402
import parsers  # noqa: E402
import regression_watch  # noqa: E402
import render_dashboard  # noqa: E402
import render_dashboard_html  # noqa: E402
import run_cell  # noqa: E402
from render_leaderboard import arm_row, would_pool  # noqa: E402

RAW = ROOT / "results" / "raw"
TASK = "native-benchmark-1024x256"
# the Galaxy S26 of 2026-12-23, Qwen3.5 0.8B on the CPU, llama.cpp b13368: the samples_ts of three runs' two launches
S26 = [([154.418, 95.1845, 54.1936, 57.8669, 108.103], [57.3619, 48.4607, 48.0362, 45.3212, 41.1625]),
       ([152.502, 126.102, 126.339, 118.971, 121.297], [56.0414, 46.9528, 44.6574, 49.2758, 44.8048]),
       ([155.8, 125.604, 125.743, 118.781, 60.5356], [55.2461, 48.5091, 49.9559, 45.4477, 48.9453])]


def test_of(samples, prompt=1024, gen=0, depth=0):
    """One test of llama-bench's JSON, as far as the reader looks at it."""
    return {"backends": "CPU", "devices": "auto", "n_gpu_layers": -1, "n_prompt": prompt, "n_gen": gen,
            "n_depth": depth, "avg_ts": sum(samples) / len(samples), "stddev_ts": 0.0, "samples_ts": list(samples)}


def console(*tests, head=""):
    """One launch's console: the sampler's lines, the build's, the array, the exit code."""
    body = json.dumps(list(tests), indent=2) + "\nEXIT_CODE=0\n" if tests else "error: failed to load model\nEXIT_CODE=1\n"
    return "CPUMAX 3628800 4742400\n===ENGINE_OUTPUT===\n" + head + body


def two_launches(prefill, decode):
    return f"===LAUNCH 1/2 prefill===\n{prefill}\n===LAUNCH 2/2 decode===\n{decode}"


def record(prefill, decode, minute=0, **extra):
    """A record as the runner wrote it until 2026-12-23: the two means, no samples."""
    metrics = {"coldRun": False, "firstEver": False, "harnessStamp": "2026-08-android-cli-v1+llama-bench-d1024"}
    if prefill is not None:
        metrics.update(promptTokensPerSecond=prefill, promptTokenCount=1024)
    if decode is not None:
        metrics.update(decodeTokensPerSecond=decode, generatedTokenCount=256)
    return {"schemaVersion": 1, "id": f"r{minute}", "runtime": "llama.cpp", "engineVersion": "b13368", "task": TASK,
            "timestamp": f"2026-12-22T23:{minute:02d}:00Z", "model": {"id": "o/m", "file": "m.gguf"},
            "device": {"systemName": "Android", "modelIdentifier": "SM-TEST"},
            "conditions": {"sampler": parsers.LLAMA_BENCH_SAMPLER},
            "metrics": metrics, "provenance": {"rawLog": f"r{minute}.log"}, **extra}


def mean(samples):
    return sum(samples) / len(samples)


class SamePass(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="same-pass-")
        self.addCleanup(tmp.cleanup)
        self.dir = pathlib.Path(tmp.name) / "raw" / "c" / "app-path-android"
        self.dir.mkdir(parents=True)

    def row(self, rec, log):
        """The summary row of a record stored with its log (None: no log beside it), as a reader gets it."""
        path = self.dir / f"{rec['id']}.json"
        path.write_text(json.dumps(rec))
        if log is not None:
            (self.dir / rec["provenance"]["rawLog"]).write_text(log)
        before = path.read_bytes()
        row = build_summary.as_csv_row(build_summary.device_row(str(path), rec, {}, raw_dirs=[str(self.dir.parents[1])]))
        self.assertEqual(path.read_bytes(), before)  # a stored record is never edited
        self.assertEqual(json.loads(before), rec)
        return row

    def rates(self, row):
        return row["prefill_tps"], row["decode_tps"], row["bench_pass"]

    def s26_rows(self):
        return [self.row(record(mean(p), mean(d), i),
                         two_launches(console(test_of(p)), console(test_of(d, 0, 256, 1024))))
                for i, (p, d) in enumerate(S26)]

    def test_several_samples(self):
        rows = self.s26_rows()
        self.assertEqual([r["prefill_tps"] for r in rows], ["154.418", "152.502", "155.8"])
        self.assertEqual([r["decode_tps"] for r in rows], ["48.4607", "46.9528", "48.5091"])
        self.assertEqual({r["bench_pass"] for r in rows}, {"prefill 1 of 5; decode 2 of 5"})
        self.assertEqual([round(float(r["prefill_tps_mean"]), 1) for r in rows], [94.0, 129.0, 117.3])
        self.assertEqual([round(float(r["decode_tps_mean"]), 2) for r in rows], [48.07, 48.35, 49.62])
        cell = arm_row(rows)  # the cell: the median of the three runs
        self.assertEqual((cell["prefill"], cell["warm"], cell["warm_n"]), (154.418, 48.4607, 3))
        self.assertEqual((cell["bench_other"], cell["bench_left_out_n"]), ("", 0))

    def runner_record(self, prefill, decode, minute=0):
        """A record of the runner since 2026-12-23: the counted rates, every repetition in conditions.launches."""
        rec = record(prefill[0], decode[-1], minute)
        rec["conditions"]["launches"] = [{"phase": "prefill", "llamaBenchTests": [test_of(prefill)]},
                                         {"phase": "decode", "llamaBenchTests": [test_of(decode, 0, 256, 1024)]}]
        return rec

    def test_the_runners_record(self):
        # -r 1 and -r 2, the samples in the record; its log is not needed
        row = self.row(self.runner_record([154.418], [57.3619, 48.4607]), None)
        self.assertEqual(self.rates(row), ("154.418", "48.4607", "prefill 1 of 1; decode 2 of 2"))
        self.assertEqual(round(float(row["decode_tps_mean"]), 4), 52.9113)
        # the repetition before the one that counts: the phone slowed down in between, and an order has to hold for both
        self.assertEqual(row["decode_tps_before"], "57.3619")
        fall, best, last = arm_row([self.row(self.runner_record([154.418], [57.3619, 48.4607], i), None) for i in range(3)])["slowed"]["decode_tps"]
        self.assertEqual([round(v, 3) for v in (fall, *best, *last)], [.845, 1.184, 1.184, 1.184, 1, 1, 1])
        self.assertEqual(arm_row([self.row(self.runner_record([154.418], [48.4607, 57.3619], i), None) for i in range(3)])["slowed"], {})

    def test_the_runners_record_after_a_change_of_the_switch(self):
        # its generation rate is the second repetition: neither the mean nor the one the switch then names
        rec = self.runner_record([154.418], [57.3619, 48.4607])
        for log in (None, two_launches(console(test_of([154.418])), console(test_of([57.3619, 48.4607], 0, 256, 1024)))):
            if log is not None:
                del rec["conditions"]["launches"]  # the same repetitions, from the log alone
            with self.counted(prefill=None, decode=None):
                row = self.row(rec, log)
                self.assertEqual((row["prefill_tps"], round(float(row["decode_tps"]), 4), row["bench_pass"]),
                                 ("154.418", 52.9113, "prefill mean of 1; decode mean of 2"))
            with self.counted(decode=1):
                self.assertEqual(self.rates(self.row(rec, log)), ("154.418", "57.3619", "prefill 1 of 1; decode 1 of 2"))

    def test_one_generation_repetition_is_marked_and_never_pooled_with_second_ones(self):
        one = self.row(self.runner_record([154.418], [57.3619], 8), None)
        self.assertEqual(self.rates(one), ("154.418", "57.3619", "prefill 1 of 1; decode first of 1"))
        # and one whose log alone has the one sample
        log = two_launches(console(test_of([154.418])), console(test_of([57.3619], 0, 256, 1024)))
        self.assertEqual(self.rates(self.row(record(154.418, 57.3619, 9), log)), self.rates(one))
        # alone the number stands, and says what it is
        cell = arm_row([one])
        self.assertEqual((cell["warm"], cell["bench_other"], cell["bench_left_out_n"]), (57.3619, "first repetition only", 0))
        # beside second repetitions it leaves the pool: the cell is what it is without it
        rows = self.s26_rows()
        cell, without = arm_row(rows + [one]), arm_row(rows)
        self.assertEqual((cell["warm"], cell["warm_n"], cell["prefill"], cell["spread"]),
                         (without["warm"], 3, without["prefill"], without["spread"]))
        self.assertEqual((cell["bench_other"], cell["bench_left_out_n"]), ("", 1))
        self.assertEqual((would_pool(cell), would_pool(without)), (4, 3))   # the N of "k of N runs" holds it
        self.assertEqual(regression_watch.harness_of([one]), "2026-08-android-cli-v1+llama-bench-d1024 (first repetition only)")

    def test_the_dashboard_says_what_the_number_is(self):
        for bench_pass, mark in (("prefill 1 of 1; decode 2 of 2", ""),
                                 ("prefill 1 of 1; decode first of 1", "(first repetition only)"),
                                 ("prefill mean, no log; decode mean, no log", "(mean of repetitions)")):
            rows = [dict(r, bench_pass=bench_pass) for r in self.s26_rows()]
            a = arm_row(rows)
            cell = {"status": "measured", "platform": "android", "device": "SM-TEST", "device_display": "Test phone",
                    "regime": "warm", "model": "M", "arm": "llama.cpp", "model_id": "o/m", "task": TASK, "quant": "Q4_K_M",
                    "engine": "b13368", "n": a["warm_n"], "captured": a["date"], "campaign": "results/raw/c", "stale": False,
                    "decode_tps": a["warm"], "spread_pct": 0.0, "prefill_tps": a["prefill"], "ttft_ms": None, "mem_mb": None,
                    "thermal_initial": "nominal", "bw_util_pct": None, "bench_other": a["bench_other"], "state_mark": "",
                    "bench_left_out_n": a["bench_left_out_n"]}
            self.assertEqual(render_dashboard.pass_mark(cell), mark)
            self.assertEqual(render_dashboard.grid_text(cell).endswith(mark or "(warm)"), True)
            # the page: the grid's tooltip and flag, and the number of the detail table
            page = render_dashboard_html.render([cell], {}, "2026-12-23T00:00:00", 10, [], False, "")
            marks = ("(first repetition only)", "(mean of repetitions)")    # the legend names both, without brackets
            self.assertEqual([page.count(m) for m in marks], [3 if m == mark else 0 for m in marks])
            self.assertIn(f"<td class=\"n\">{' '.join(filter(None, ('48.5', mark)))}</td>", page)
        self.assertEqual(render_dashboard.pass_mark({"bench_left_out_n": 2}), "(2 runs of another repetition left out)")

    def test_no_log_keeps_the_mean_and_says_so(self):
        p, d = S26[0]
        rows = self.s26_rows()
        lost = self.row(record(mean(p), mean(d), 9), None)
        self.assertEqual(self.rates(lost), (str(mean(p)), str(mean(d)), "prefill mean, no log; decode mean, no log"))
        self.assertEqual((arm_row([lost])["bench_other"], arm_row(rows + [lost])["bench_left_out_n"]),
                         ("mean of repetitions", 1))
        # the watch never compares such a point with one that reads the repetition
        self.assertNotEqual(regression_watch.harness_of([lost]), regression_watch.harness_of(rows))
        self.assertEqual(regression_watch.harness_of(rows), "2026-08-android-cli-v1+llama-bench-d1024")

    def test_log_with_a_wrong_count(self):
        p, d = S26[0]
        log = two_launches(console(test_of(p, 512)), console(test_of(d, 0, 256, 1024)))
        self.assertEqual(self.rates(self.row(record(mean(p), mean(d)), log)),
                         (str(mean(p)), "48.4607", "prefill mean, no such test in the log; decode 2 of 5"))

    def test_log_of_another_run(self):
        (p, d), (other_p, other_d) = S26[0], S26[1]
        log = two_launches(console(test_of(other_p)), console(test_of(other_d, 0, 256, 1024)))
        self.assertEqual(self.rates(self.row(record(mean(p), mean(d)), log))[:2], (str(mean(p)), str(mean(d))))

    def test_a_launch_that_failed(self):
        # the decode launch printed no JSON: the record has no decode rate, and none is made up from anywhere
        p, d = S26[0]
        log = two_launches(console(test_of(p)), console())
        self.assertEqual(self.rates(self.row(record(mean(p), None), log)), ("154.418", "", "prefill 1 of 5"))
        # both failed
        self.assertEqual(self.rates(self.row(record(None, None, 1), two_launches(console(), console()))), ("", "", ""))
        # a log cut inside its second array
        cut = two_launches(console(test_of(p)), console(test_of(d, 0, 256, 1024)))[:-120]
        self.assertEqual(self.rates(self.row(record(mean(p), mean(d), 2), cut)),
                         ("154.418", str(mean(d)), "prefill 1 of 5; decode mean, no such test in the log"))

    def test_october_logs(self):
        # one launch, both tests in one array (-p 1024 -n 256), the decode on an empty context; a side build's
        # own lines hold brackets before the array
        p, d = S26[0]
        for i, head in enumerate(("", "ggml-hex: FASTRPC_GET_DOMAINS[0]: 3 [cdsp]\n")):
            log = console(test_of(p), test_of(d, 0, 256, 0), head=head)
            self.assertEqual(self.rates(self.row(record(mean(p), mean(d), i), log)),
                             ("154.418", "48.4607", "prefill 1 of 5; decode 2 of 5 after 5 prompt passes"))

    def test_stored_records(self):
        # the sitting the rule was read on: three runs and their cell, from the files as they are stored
        rows = [build_summary.as_csv_row(build_summary.device_row(str(p), json.loads(p.read_text()), {}))
                for p in sorted((RAW / "2026-12-23-dashboard-v1-s26-native-t-android/app-path-android").glob(
                    "llama.cpp_bartowski_Qwen_Qwen3.5-0.8B-GGUF_native-benchmark-1024x256_*.json"))]
        self.assertEqual([self.rates(r) for r in rows],
                         [("154.418", "48.4607", "prefill 1 of 5; decode 2 of 5"),
                          ("152.502", "46.9528", "prefill 1 of 5; decode 2 of 5"),
                          ("155.8", "48.5091", "prefill 1 of 5; decode 2 of 5")])
        cell = arm_row(rows, include_cpu_capped=True)
        self.assertEqual((cell["prefill"], cell["warm"], cell["warm_n"]), (154.418, 48.4607, 3))
        # October's one launch with both tests: on the CPU, and a side build whose own lines hold brackets
        for name, runtime in (
                ("2026-10-06-dashboard-protocol1024-v1-s26-a1-android/app-path-android/llama.cpp_unsloth_Qwen3-0.6B-GGUF_"
                 "native-benchmark-1024x256_*_run1", "llama.cpp"),
                ("2026-10-08-dashboard-npu-v1-s26-qwen06-bench-android/app-path-android/llama.cpp-npu_*_run1",
                 "llama.cpp-npu")):
            path = sorted(RAW.glob(name + ".json"))[0]
            rec = json.loads(path.read_text())
            row = build_summary.device_row(str(path), rec, {})
            tests = parsers.parse_llama_bench_json((path.parent / rec["provenance"]["rawLog"]).read_text())
            self.assertEqual((rec["runtime"], len(tests)), (runtime, 2))
            self.assertEqual((row["prefill_tps"], row["decode_tps"], row["bench_pass"]),
                             (tests[0]["samples_ts"][0], tests[1]["samples_ts"][1],
                              "prefill 1 of 5; decode 2 of 5 after 5 prompt passes"))
            self.assertEqual(row["decode_tps_before"], tests[1]["samples_ts"][0])
            self.assertEqual((row["prefill_tps_mean"], row["decode_tps_mean"]),
                             (rec["metrics"]["promptTokensPerSecond"], rec["metrics"]["decodeTokensPerSecond"]))

    def test_other_records_are_left_alone(self):
        # the Mac and iPhone runner's own llama.cpp benchmark, and a prompt task: no llama-bench record
        for change in ({"conditions": {"sampler": "greedy"}}, {"task": "short-chat"}, {"runtime": "litert-lm-cpu"}):
            rec = {**record(100.0, 10.0), **change}
            self.assertIsNone(parsers.llama_bench_counted(rec, None))
            self.assertEqual(self.rates(self.row(rec, None)), ("100.0", "10.0", ""))

    def test_a_launch_of_five_passes_keeps_its_own_number(self):
        def test(prompt, reply, samples):
            return {"n_prompt": prompt, "n_gen": reply, "n_depth": 0 if prompt else 1024, "avg_ts": sum(samples) / 5, "samples_ts": samples}
        record = {"runtime": "llama.cpp-cuda", "task": "native-benchmark-1024x256",
                  "metrics": {"promptTokensPerSecond": 103.0, "decodeTokensPerSecond": 12.0, "promptTokenCount": 1024, "generatedTokenCount": 256},
                  "conditions": {"sampler": parsers.LLAMA_BENCH_SAMPLER, "launchPasses": [{"pass": 2}], "launches": [
                      {"llamaBenchTests": [test(1024, 0, [101.0, 103.0, 104.0, 107.0, 110.0])]},
                      {"llamaBenchTests": [test(0, 256, [8.0, 11.0, 12.0, 13.0, 16.0])]}]}}
        got = parsers.llama_bench_counted(record, None)
        self.assertEqual((got["prefill"], got["decode"], got["prefillMean"], got["decodeMean"]), (103.0, 12.0, 105.0, 12.0))
        self.assertEqual(bench_common.other_pass(got["pass"]), "")
        del record["conditions"]["launchPasses"]  # the same record without them: repetition 1 and repetition 2
        got = parsers.llama_bench_counted(record, None)
        self.assertEqual((got["prefill"], got["decode"]), (101.0, 11.0))

    def test_the_pair_reads_the_same_repetition(self):
        self.s26_rows()
        runs = pair.load_runs(self.dir.parent, ["llama.cpp"], 0, pair.Audit(), set())
        self.assertEqual([str(r.data["metrics"]["promptTokensPerSecond"]) for r in runs], ["154.418", "152.502", "155.8"])
        self.assertEqual([str(r.data["metrics"]["decodeTokensPerSecond"]) for r in runs], ["48.4607", "46.9528", "48.5091"])

    def test_the_runners_stop_at_the_counted_repetition(self):
        self.assertEqual(run_cell.llama_bench_counts(TASK, "prefill"), "-p 1024 -n 0 -r 1")
        self.assertEqual(run_cell.llama_bench_counts(TASK, "decode"), "-p 0 -n 256 -d 1024 -r 2")
        self.assertEqual(run_cell.llama_bench_counts(TASK), "-p 1024 -n 256 -r 2")
        # the record keeps every repetition llama-bench printed, and takes the counted one
        p, d = S26[0]
        launches = [{"phase": "prefill", "console": console(test_of(p))},
                    {"phase": "decode", "console": console(test_of(d, 0, 256, 1024))}]
        metrics, flags = run_cell.llama_bench_rates(launches, (1024, 256))
        self.assertEqual((metrics["promptTokensPerSecond"], metrics["decodeTokensPerSecond"], flags), (154.418, 48.4607, []))
        self.assertEqual(run_cell.llama_bench_tests(launches[0])[0]["samples_ts"], p)

    def test_the_gate_reads_the_counted_repetition(self):
        # two runs whose five decode repetitions have one mean and whose second ones are 10 % apart: the spread gate
        # (cell_gate.py, 5 %) reads the record's rate, so it asks for the re-run
        for i, decode in enumerate(([45.0, 50.0, 45.0, 45.0, 45.0], [46.25, 45.0, 46.25, 46.25, 46.25])):
            launches = [{"phase": "prefill", "console": console(test_of(S26[0][0]))},
                        {"phase": "decode", "console": console(test_of(decode, 0, 256, 1024))}]
            rec = record(None, None, i)
            rec["metrics"].update(run_cell.llama_bench_rates(launches, (1024, 256))[0], initialThermalState="nominal")
            (self.dir / f"g{i}.json").write_text(json.dumps(rec))
        gate = subprocess.run([sys.executable, str(ROOT / "scripts/cell_gate.py"), "--runs", "2",
                               str(self.dir / "g0.json"), str(self.dir / "g1.json")], capture_output=True, text=True)
        self.assertEqual(gate.stdout.strip(), "SPREAD 10.5")

    def test_the_one_switch(self):
        # LLAMA_BENCH_COUNTED_PASS alone moves the commands and the reading: another repetition, or the mean again
        with self.counted(prefill=1, decode=3):
            self.assertEqual(run_cell.llama_bench_counts(TASK, "decode"), "-p 0 -n 256 -d 1024 -r 3")
            self.assertEqual([r["decode_tps"] for r in self.s26_rows()], ["48.0362", "44.6574", "49.9559"])
            self.assertEqual(self.s26_rows()[0]["bench_pass"], "prefill 1 of 5; decode 3 of 5")
            self.assertEqual(run_cell.llama_bench_counts(TASK, "prefill"), "-p 1024 -n 0 -r 1")
        with self.counted(prefill=None, decode=None):
            self.assertEqual(run_cell.llama_bench_counts(TASK, "prefill"), "-p 1024 -n 0")
            row = self.s26_rows()[0]
            self.assertEqual((round(float(row["prefill_tps"]), 1), row["bench_pass"]),
                             (94.0, "prefill mean of 5; decode mean of 5"))

    @staticmethod
    @contextlib.contextmanager
    def counted(**passes):
        with patch.dict(parsers.LLAMA_BENCH_COUNTED_PASS, passes):
            yield


if __name__ == "__main__":
    os.environ.pop("BENCH_SESSION_DEADLINE", None)
    unittest.main(verbosity=2)

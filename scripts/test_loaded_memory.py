#!/usr/bin/env python3
"""The middle memory value of an Android run is one of a loaded model (parsers.rss_after_load_mb, build_summary.resident_median_of),
and a cell's steady memory is read in the runs of its headline speed (render_leaderboard.arm_row). No phone, no model."""
import collections
import csv
import json
import os
import statistics
import sys
import tempfile
import types
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "scripts"), os.path.join(ROOT, "android", "bench")]
import build_summary  # noqa: E402
import parsers  # noqa: E402
import render_leaderboard  # noqa: E402
from test_render_rules import row as summary_row  # noqa: E402

S26, MIB = "SM-S942Q", 1024
T0 = 1790000000.0


def reads(*mib):
    return "".join(f"VmHWM:\t {int(x * MIB)} kB\nVmRSS:\t {int(x * MIB)} kB\n" for x in mib)


def litert(load_ms, end_s, glog=True):
    stamp = lambda s: f"I0000 00:00:{T0 + s:.6f}   10550 litert_lm_lib.cc:1] " if glog else ""  # noqa: E731
    return f"{stamp(0)}Choose backend: cpu\na reply\n{stamp(end_s)}BenchmarkInfo:\n    - Init Total: {load_ms} ms\nEXIT_CODE=0\n"


def console(rss, output):
    return "CPUMAX 1\n" + reads(*rss) + "===ENGINE_OUTPUT===\n" + output


ORT = ("ORTGENAI prompt_tokens=19 gen_tokens=128 prefill_ms=47.7 ttft_ms=47.9 decode_ms_total=1283.8 load_ms=843.5 "
       "generator_ms=65.7\nEXIT_CODE=0\n")
ET = ("EXIT_CODE=0\n===ENGINE_STDERR===\nI 00:00:01.103532 executorch:text_llm_runner.cpp:92] RSS after loading model: 1028.1 MiB\n"
      "I 00:00:02.141057 executorch:text_llm_runner.cpp:261] RSS after finishing text generation: 1031.5 MiB\n")
GEMMA4 = ("EXIT_CODE=0\nI 00:00:03.534676 executorch:gemma4_runner.cpp:98] Model loaded successfully\n"
          "  Generation:        4.19 s (128 tokens, 31 tok/s)\n")


class Window(unittest.TestCase):
    def value(self, rss, output, **more):
        return parsers.rss_after_load_mb(console(rss, output), S26, **more)

    def test_the_reads_of_the_load_do_not_count(self):
        """The Galaxy S26's Qwen3-0.6B short chat of 2026-12-22: the middle of all five reads is a model half loaded."""
        rss = (301, 436, 1064, 1455, 1456)
        self.assertEqual(statistics.median(rss), 1064)
        self.assertEqual(self.value(rss, litert(1911.2, 3.29)), 1455)

    def test_the_reads_after_the_last_token_do_not_count(self):
        rss = [500] * 4 + [900] * 6 + [100] * 60      # a launch that stays for half a minute after its reply
        self.assertEqual(self.value(rss, litert(3000, 6.2)), 900)
        self.assertEqual(self.value((952, 1010, 260), ET), 1010)
        self.assertEqual(self.value((845, 1322, 1295, 815), ORT), 1322)

    def test_every_engine_says_or_is_counted_back(self):
        self.assertEqual(self.value([10] * 5 + [20] * 8, GEMMA4), 20)
        self.assertEqual(self.value([10] * 5 + [20] * 3, litert(3600, 0, glog=False)), 20)
        llama = "[ Prompt: 298.9 t/s | Generation: 102.7 t/s ]\nEXIT_CODE=0\n"
        self.assertEqual(self.value([10] * 9 + [20, 20, 20], llama, reply_s=1.3), 20)
        self.assertIsNone(self.value([10, 20], llama))
        self.assertIsNone(parsers.rss_after_load_mb("no read\n===ENGINE_OUTPUT===\n" + litert(1, 2), S26))

    def test_two_launches_of_llama_bench_count_together(self):
        bench = '"samples_ns": [ 500000000, 500000000 ],\nEXIT_CODE=0\n'
        text = console([5, 5, 5, 5, 40, 40], bench) + console([5, 5, 5, 5, 60, 60], bench)
        self.assertEqual(parsers.rss_after_load_mb(text, S26), 60)

    def test_a_window_between_two_reads_gives_the_nearest(self):
        self.assertEqual(self.value((10, 20, 30, 40), litert(2700, 2.72)), 40)


class Summary(unittest.TestCase):
    def row(self, folder, system="Android", log="run1.log", **metrics):
        with open(os.path.join(folder, "run1.log"), "w") as fh:
            fh.write(console((301, 436, 1064, 1455, 1456), litert(1911.2, 3.29)))
        record = {"runtime": "litert-lm-cpu", "task": "short-chat", "timestamp": "2026-12-22T19:11:47Z", "model": {"id": "m"},
                  "device": {"systemName": system, "modelIdentifier": S26}, "provenance": {"rawLog": log},
                  "metrics": {"memoryMedianResidentMB": 1064.0, "decodeTokensPerSecond": 123.9, "generatedTokenCount": 128, **metrics}}
        path = os.path.join(folder, "run1.json")
        with open(path, "w") as fh:
            json.dump(record, fh)
        return build_summary.device_row(path, record, {}, campaign="c")["mem_resident_median_mb"]

    def test_the_summary_reads_the_log_and_keeps_what_has_none(self):
        with tempfile.TemporaryDirectory() as folder:
            self.assertEqual(self.row(folder), 1455)
            self.assertEqual(self.row(folder, log="gone.log"), 1064.0)
            self.assertEqual(self.row(folder, system="macOS"), 1064.0)
            self.assertEqual(self.row(folder, memoryMedianResidentMB=None), 1455)        # 35 phone records of 2026-12-23 hold no middle
            self.assertIsNone(self.row(folder, log="gone.log", memoryMedianResidentMB=None))


    def test_the_summary_says_how_the_memory_is_read_and_in_which_state(self):
        def its(output=None, runtime="litert-lm-gpu", system="Android", log="run1.log", **metrics):
            with tempfile.TemporaryDirectory() as folder:
                with open(os.path.join(folder, "run1.log"), "w") as fh:
                    fh.write(output or console((301, 436, 1064, 1455, 1456), litert(1911.2, 3.29)))
                d = {"runtime": runtime, "task": "short-chat", "timestamp": "2026-12-22T10:00:00Z", "modelId": "org/m", "device": {"systemName": system, "modelIdentifier": S26},
                     "provenance": {"rawLog": log}, "metrics": {"decodeTokensPerSecond": 123.9, "generatedTokenCount": 128, "memoryPeakResidentMB": 1500.0, **metrics}}
                r = build_summary.device_row(os.path.join(folder, "run1.json"), d, {}, campaign="c")
            return r["mem_way"], r["mem_state"]
        self.assertEqual(its(), ("middle", ""))
        self.assertEqual(its(log="gone.log", memoryMedianResidentMB=1064.0), ("", ""))       # its middle has the load in it
        self.assertEqual(its(system="macOS", runtime="litert-lm", memoryMedianMB=900.0), ("middle", ""))
        self.assertEqual(its(system="windows", runtime="litert-lm-gpu"), ("", ""))
        made, found = "Initializing OpenCL-based something\n", "Created InferenceContext from serialized data\n"
        for lines, state in ((made * 2, "compiled"), (made * 2 + found * 2, "cache"), (made * 2 + found, "partly"), (found, "")):
            text = console((301, 1455, 1456), lines + litert(500, 3.29))
            self.assertEqual((its(text), its(text, runtime="litert-lm-cpu")), (("middle", state), ("middle", "")), lines)

    def test_a_console_that_mixes_reads_and_reply(self):
        """Those of 2026-08-17 have no line between the reads and the engine's output."""
        mixed = reads(301, 436, 1064) + "a reply" + reads(1455, 1456) + "\nBenchmarkInfo:\n    - Init Total: 1911.2 ms\n"
        self.assertEqual(parsers.rss_after_load_mb(mixed, S26), 1455)


class Cell(unittest.TestCase):
    """One launch of four passes. The first holds 1,000 MB, the later ones 700, 710 and 720."""

    def cell(self, platform, steady=("1000.0", "700.0", "710.0", "720.0"), task="native-benchmark-1024x256",
             peaks=("3000.0", "800.0", "810.0", "820.0")):
        apple = platform in ("mac", "ios")
        return render_leaderboard.arm_row([
            dict(summary_row(speed, cold=not i, minute=i), platform=platform, task=task,
                 **({"mem_footprint_median_mb": mb, "mem_resident_median_mb": "", "mem_footprint_peak_mb": peak,
                     "mem_resident_peak_mb": ""} if apple else
                    {"mem_resident_median_mb": mb, "mem_resident_peak_mb": peak}))
            for i, (speed, mb, peak) in enumerate(zip((40.0, 50.0, 51.0, 52.0), steady, peaks))])

    def test_the_steady_value_is_of_the_passes_behind_the_speed(self):
        for platform, task, speed, want in (("mac", "short-chat", "warm", 710.0), ("ios", "short-chat", "warm", 710.0),
                                            ("mac", "native-benchmark-1024x256", "warm", 710.0),
                                            ("android", "native-benchmark-1024x256", "warm", 710.0),
                                            ("android", "short-chat", "cold_median", 1000.0)):
            with self.subTest(platform=platform, task=task):
                a = self.cell(platform, task=task)
                self.assertEqual((a["mem"], a["mem_left_out"]), (want, ""))
                self.assertEqual(a[speed], 51.0 if speed == "warm" else 40.0)
                self.assertEqual((a["mem_peak"], a["mem_peak_n"]), (810.0, 3) if speed == "warm" else (3000.0, 1))

    def test_no_other_pass_stands_in_for_the_counted_ones(self):
        a = self.cell("mac", steady=("1000.0", "", "", ""))
        self.assertIsNone(a["mem"])
        self.assertEqual(a["mem_left_out"], "none in the counted runs, only in 1 other")
        self.assertEqual((a["warm"], a["mem_peak"]), (51.0, 810.0))
        self.assertEqual(render_leaderboard.mem_note(a["mem_left_out"]), " (none in the counted runs, only in 1 other)")
        nowhere = self.cell("mac", steady=("", "", "", ""))
        self.assertEqual((nowhere["mem"], nowhere["mem_left_out"]), (None, ""))

    def test_no_other_pass_gives_the_peak(self):
        a = self.cell("mac", peaks=("3000.0", "", "", ""))
        self.assertEqual((a["mem"], a["mem_peak"], a["mem_peak_n"]), (710.0, None, 0))
        self.assertEqual(a["mem_peak_left_out"], "none in the counted runs with a steady value, only in 1 other")

    def test_a_run_that_lacks_one_of_the_two_is_out_of_both(self):
        # the steady values 700, 710, 720 against the one peak of the 700 run would show 710 beside 705
        a = self.cell("mac", peaks=("3000.0", "705.0", "", ""))
        self.assertEqual((a["mem"], a["mem_peak"], a["mem_peak_n"]), (700.0, 705.0, 1))
        self.assertEqual(a["mem_left_out"], "2 of 3 counted runs left out: no peak or no steady value")
        a = self.cell("mac", steady=("1000.0", "", "710.0", ""))
        self.assertEqual((a["mem"], a["mem_peak"], a["mem_peak_n"]), (710.0, 810.0, 1))
        # no run with both: the steady value alone, never beside a peak of another run
        a = self.cell("mac", steady=("1000.0", "", "710.0", ""), peaks=("3000.0", "705.0", "", ""))
        self.assertEqual((a["mem"], a["mem_peak"], a["mem_peak_left_out"]), (710.0, None, "none in the counted runs with a steady value, only in 2 other"))

    def test_a_peak_is_never_below_the_steady_value(self):
        # iPhone 17 Pro, Qwen3 4B, short chat: over all four passes the peak read 1,421 beside a steady 1,564
        a = self.cell("ios", steady=("981.0", "985.0", "2128.0", "1564.0"), peaks=("1257.0", "1002.0", "2150.0", "1584.0"), task="short-chat")
        self.assertEqual((a["mem"], a["mem_peak"]), (1564.0, 1584.0))
        cells = collections.defaultdict(list)
        with open(os.path.join(ROOT, "results", "summary", "device-runs.csv"), encoding="utf-8", newline="") as fh:
            for r in csv.DictReader(fh):
                cells[tuple(r[k] for k in ("campaign", "platform", "runtime", "model_id", "task", "context_tokens"))].append(r)
        read = {key: render_leaderboard.arm_row(rows) for key, rows in cells.items()}
        self.assertGreater(sum(a["mem"] is not None and a["mem_peak"] is not None for a in read.values()), 500)
        self.assertEqual([(key, a["mem"], a["mem_peak"]) for key, a in read.items() if a["mem_peak"] and a["mem"] and a["mem_peak"] < a["mem"]], [])

    def test_a_memory_that_the_way_of_running_made_says_so(self):
        """LiteRT-LM's forced passes on the Mac and the iPhones each opened an engine; the Mac's launches since 2026-12-19 built the
        GPU weight cache. The words come from the counted runs and go by themselves where a record says that it was otherwise."""
        def word(platform, runtime, task="native-benchmark-1024x256", colds=(True, False, False, False), day="2026-12-18T10", **more):
            a = render_leaderboard.arm_row([dict(summary_row(50.0, cold=cold, minute=i, runtime=runtime), platform=platform, task=task,
                                                 **{"mem_footprint_median_mb": "700.0", "mem_footprint_peak_mb": "800.0", "mem_resident_median_mb": "",
                                                    "mem_resident_peak_mb": "", "timestamp": f"{day}:0{i}:00Z", "first_ever": "", **more})
                                            for i, cold in enumerate(colds)])
            self.assertEqual((a["mem"], a["mem_peak"]), (None, None) if "mem_footprint_median_mb" in more else (700.0, 800.0))
            return a["mem_apart"]
        engine, cache = render_leaderboard.NEW_ENGINE_MEMORY, render_leaderboard.CACHE_BUILT
        for platform in ("mac", "ios"):
            self.assertEqual(word(platform, "litert-lm"), engine)
            for more in ({"harness_stamp": "r4+litert-one-engine"}, {"task": "short-chat"}, {"mem_footprint_median_mb": "", "mem_footprint_peak_mb": ""}):
                self.assertEqual(word(platform, "litert-lm", **more), "", more)
            for runtime in ("mlx-swift", "llama.cpp"):
                self.assertEqual(word(platform, runtime, day="2026-12-21T10"), "")
        self.assertEqual(word("mac", "litert-lm-cpu", colds=(True,)), "")         # the command line: a process for every run
        self.assertEqual(word("android", "litert-lm-gpu", day="2026-12-21T10"), "")
        for day, want in (("2026-12-19T09", ""), ("2026-12-19T11", cache), ("2026-12-22T01", cache)):
            self.assertEqual(word("mac", "litert-lm", task="short-chat", day=day), want, day)
        self.assertEqual(word("mac", "litert-lm", day="2026-12-21T10"), engine)    # the later engines find the cache of the first
        self.assertEqual(word("mac", "litert-lm", day="2026-12-21T10", harness_stamp="r4+litert-one-engine"), cache)
        self.assertEqual(word("mac", "litert-lm", day="2026-12-24T10", harness_stamp="r4+litert-one-engine", first_ever="False"), "")
        for runtime, platform, want in (("litert-lm", "ios", ""), ("litert-lm-cpu", "mac", ""), ("litert-lm-metal", "mac", cache)):
            self.assertEqual(word(platform, runtime, task="short-chat", day="2026-12-21T10"), want)
        updates = {"campaign": f"results/raw/{render_leaderboard.CACHES_NEW_IN[0]}", "day": "2026-12-19T09", "task": "long-context-1024-gen256"}
        for model, want in (("litert-community/LFM3-1.7B-LiteRT/mixed_int4_ekv2048", cache), ("litert-community/LFM3-1.7B-LiteRT/mixed_int4_gpu_ekv2048", "")):
            self.assertEqual(word("mac", "litert-lm", model_id=model, **updates), want)
        self.assertEqual(word("mac", "litert-lm", task="short-chat", day="2026-12-02T21", campaign=f"results/raw/{render_leaderboard.CACHES_NEW_IN[1]}"), cache)
        # a phone's cell of which every launch built the cache: the reply has its note, and so has the memory
        rows = [dict(summary_row(20.0 + i, minute=i, runtime="litert-lm-gpu"), platform="android", task="short-chat", first_ever="True",
                     mem_resident_median_mb="1400.0", mem_resident_peak_mb="2900.0") for i in range(3)]
        a = render_leaderboard.cell_row(rows)
        self.assertEqual((a["cold_median"], a["mem"], a["mem_peak"], a["mem_apart"]), (21.0, 1400.0, 2900.0, cache))
        self.assertEqual([render_leaderboard.cell_row([dict(r, first_ever="False") for r in rows])["mem_apart"], render_leaderboard.arm_row(rows)["mem_apart"]], ["", ""])
        for runtime, want in (("litert-lm-cpu", cache), ("litert-lm-npu", ""), ("llama.cpp-gpu", "")):      # the others keep no weight cache
            a = render_leaderboard.cell_row([dict(r, runtime=runtime) for r in rows])
            self.assertEqual((a["mem"], a["mem_apart"], render_leaderboard.memory_apart(dict(rows[0], runtime=runtime))), (1400.0, want, want), runtime)
        for text in (engine, cache):
            self.assertIn(f'"{text}": {render_leaderboard.MEM_APART[text]}', render_leaderboard.MEM_APART_NOTE)

    def test_no_change_is_read_from_such_a_memory(self):
        import check_against
        import regression_watch

        def points(*words):
            out = [{"campaign": str(i), "status": "measured", "prompt": "", "harness": "h", "regime": "warm", "engine": f"v{i}",
                    "decode_tps": 50.0 + i, "mem_peak_mb": 500.0 * i, "mem_apart": word, "vs_prev": {}} for i, word in enumerate(words, 1)]
            regression_watch.link_previous(out, ("decode_tps", "mem_peak_mb"), {"decode_tps": "higher", "mem_peak_mb": "lower"})
            return [(p["vs_prev"]["decode_tps"]["prev_campaign"], (p["vs_prev"].get("mem_peak_mb") or {}).get("prev_campaign")) for p in out]
        x = render_leaderboard.CACHE_BUILT
        self.assertEqual(points("", ""), [(None, None), ("1", "1")])
        self.assertEqual(points(x, x), [(None, None), ("1", None)])
        self.assertEqual(points(x, "", ""), [(None, None), ("1", None), ("2", "2")])
        self.assertEqual(points("", x, ""), [(None, None), ("1", None), ("2", "1")])

        given = [types.SimpleNamespace(medians={("memory", "footprint"): 700.0}, mem_apart=word) for word in ("", x)]
        self.assertEqual(check_against.pick_memory(given[0], given[0]), (("memory", "footprint"), None))
        for pair in (given, given[::-1]):
            self.assertEqual(check_against.pick_memory(*pair), (None, render_leaderboard.MEM_APART[x]))

    def test_one_function_chooses_the_number_and_says_how_it_is_read(self):
        def cell(ways, states=("cache",) * 3):
            return render_leaderboard.arm_row([dict(summary_row(20.0, minute=i, runtime="litert-lm-gpu"), platform="android", task="short-chat", first_ever="False",
                                                    mem_resident_median_mb=str(700 + i), mem_resident_peak_mb=str(1500 + i), mem_way=way, mem_state=state)
                                               for i, (way, state) in enumerate(zip(ways, states))])
        number = render_leaderboard.memory_number
        for ways, want in ((("middle",) * 3, (701, "middle")), (("",) * 3, (1501, "")), (("middle", "", "middle"), (701, "middle"))):
            self.assertEqual(number(cell(ways)), want, ways)
        self.assertEqual(cell(("middle", "", "middle"))["mem_n"], 2)
        self.assertEqual([cell(("middle",) * 3, s)["mem_state"] for s in (("cache",) * 3, ("cache", "compiled", "cache"), ("",) * 3)], ["cache", "mixed", ""])
        self.assertEqual(number({"mem": None, "mem_peak": None, "mem_way": ""}), (None, ""))

    def test_every_table_prints_the_reason(self):
        for script, words in (("render_leaderboard.py", "{marked_value(a, a['mem'], fmt(a['mem']))}{mem_note(a['mem_left_out'])}{mem_note(a['mem_apart'])} |"),
                              ("render_dashboard.py", 'marked_value(c, c["mem_mb"], fmt(c["mem_mb"], 0)) + mem_note(c["mem_left_out"]) + mem_note(c["mem_apart"]),'),
                              ("render_dashboard_html.py", "{marked_value(c, c['mem_mb'], fmt(c['mem_mb'], 0))}{esc(mem_note(c.get('mem_left_out')) + mem_note(c.get('mem_apart')))}</td>")):
            with open(os.path.join(ROOT, "scripts", script), encoding="utf-8") as fh:
                self.assertIn(words, fh.read())


class SinceStart(unittest.TestCase):
    """The highest value since the start of a launch is a field of its own, and empty where no record holds it."""

    def test_a_record_holds_it_or_does_not(self):
        app = {"memoryPeakDuringDecodeMB": 1388.0, "memoryPeakResidentMB": 9999.0}
        forced, chat = "native-benchmark-1024x256", "short-chat"
        for runtime, task, metrics, want in (
                ("llama.cpp", chat, {"memoryPeakResidentMB": 1264.0}, 1264.0),           # Android, Windows: the kernel's own mark
                ("executorch-mlx", chat, {"memoryPeakResidentMB": 601.0}, 601.0),
                ("litert-lm", forced, app, 1388.0),                                        # an engine in every pass
                ("litert-lm", forced, {**app, "harnessStamp": "x+litert-one-engine"}, None),
                ("litert-lm", chat, app, None), ("mlx-swift", forced, app, None), ("llama.cpp", forced, app, None),
                ("core-ai-ane", forced, {**app, "prepareFootprintPeakMB": 2100.0}, 2100.0),
                ("core-ai-ane", forced, {**app, "prepareFootprintPeakMB": 300.0}, 1388.0),
                ("onnxruntime-genai-cpu", chat, {**app, "memoryLifetimePeakMB": 1700.0}, 1700.0), ("litert-lm-cpu", chat, {}, None)):
            with self.subTest(runtime=runtime, task=task, metrics=metrics):
                self.assertEqual(build_summary.peak_since_start_of({"runtime": runtime, "task": task, "metrics": metrics}), want)

    def cell(self, platform, launches, runtime="litert-lm-gpu"):
        rows = [dict(summary_row(50.0, cold=not i, minute=10 * n + (i if platform in ("mac", "ios") else 0), runtime=runtime),
                     platform=platform, task="native-benchmark-1024x256",
                     mem_resident_peak_mb=str(mb), mem_peak_since_start_mb="" if mb is None else str(mb))
                for n, passes in enumerate(launches) for i, mb in enumerate(passes)]
        return render_leaderboard.arm_row(rows)["mem_peak_since_start"]

    def test_a_launch_gives_its_highest_value_and_a_cell_the_middle_launch(self):
        self.assertEqual(self.cell("ios", [(2849.0, 1388.0, 1380.0, 1390.0)]), 2849.0)
        self.assertEqual(self.cell("android", [(1400.0, 1500.0), (1300.0, 1600.0)]), 1550.0)
        self.assertEqual(self.cell("windows", [(4435.0, 4435.0), (4436.0, 4436.0), (4500.0, 4500.0)]), 4436.0)
        self.assertEqual(self.cell("mac", [(600.0, 640.0, 620.0)], runtime="executorch-mlx"), 630.0)    # a process for every run
        self.assertIsNone(self.cell("mac", [(None, None, None)]))

    def test_the_passes_of_one_executorch_launch_are_one_value(self):
        def peaks(stamp, ends, **more):
            rows = [dict(summary_row(50.0, cold=not i, minute=10 * n + at, runtime="executorch-mlx"), platform="mac", harness_stamp=stamp, mem_peak_since_start_mb=str(mb), **more)
                    for n, mb in enumerate((900.0, 960.0)) for i, at in enumerate(ends[n])]
            return render_leaderboard.peaks_since_start(rows, [r for r in rows if r["cold_run"] != "True"])
        apart = (0, 1, 2, 3), (0, 1, 2, 3)
        self.assertEqual(peaks("executorch-mac-v1-2026-10-08+passes", ((0, 1, 2, 3), (0, 1, 2, 2))), [900.0, 960.0])    # the last two passes ended in one second
        self.assertEqual(peaks("executorch-mac-v1-2026-10-08+passes+threads-8", apart), [900.0, 960.0])
        for more in ({}, {"compare_start": "1"}):       # a process for every run, in a comparison too
            self.assertEqual(peaks("executorch-mac-v1-2026-10-08", apart, **more), [900.0] * 3 + [960.0] * 3, more)

    def test_every_launch_of_several_passes_weighs_the_same(self):
        def cell(stamp, second="20", failed=(), launches=(900.0, 960.0)):
            rows = [dict(summary_row(50.0, cold=not i, runtime="executorch-mlx"), platform="mac", harness_stamp=stamp, source="results/raw/x/a.jsonl",
                         timestamp=f"2026-12-30T10:{at}Z", mem_footprint_median_mb="", mem_resident_median_mb="", mem_footprint_peak_mb="", mem_resident_peak_mb=str(mb), mem_peak_since_start_mb=str(mb), text_check="FAIL" if (mb, i) in failed else "PASS")
                    for mb, ends in zip(launches, (("00:00", "00:05", "00:10", "00:20"), (f"00:{second}", "00:40", "00:45", "00:50"))) for i, at in enumerate(ends)]
            a = render_leaderboard.arm_row(rows)
            return a["mem_peak"], a["mem_peak_n"], a["mem_peak_since_start"], render_leaderboard.memory_number(a)[0]
        several, each = "executorch-mac-v1-2026-10-08+passes", "executorch-mac-v1-2026-10-08"
        self.assertEqual(cell(several, "35"), (930.0, 6, 930.0, 930.0))
        self.assertEqual(cell(several, "35", failed={(960.0, 3)}), (930.0, 5, 930.0, 930.0))    # two counted passes against three
        self.assertEqual(cell(several, "20", launches=(960.0, 900.0)), (930.0, 6, 930.0, 930.0))    # the second launch's first pass ends in the first one's last second
        self.assertEqual(cell(each, "35", failed={(960.0, 3)})[:2], (900.0, 5))                 # a process for every run: each is a launch


if __name__ == "__main__":
    unittest.main()

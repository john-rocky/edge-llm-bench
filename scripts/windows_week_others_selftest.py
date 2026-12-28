#!/usr/bin/env python3
"""run_job.ps1 -RepeatBesideOthers in a weekly list, on the stand-in PC of scripts/windows_week_selftest.py: a run beside which other
programs worked is made again, as long as the rest of the list still ends in time. Needs what that test needs, and says so.

  python3 scripts/windows_week_others_selftest.py [test ...]
  python3 scripts/windows_week_others_selftest.py --jobs N      each in a process of its own, N at a time
"""
import datetime
import json
import os
import re
import sys
import types
import unittest

import windows_week_selftest as week
from windows_week_selftest import KEY, native, windows_week

CPU, GPU, IGPU, LLAMA, *_ = [row.replace("runs=3", "runs=1") for row in native.SIX.strip().splitlines()]


class Others(week.Week):
    def rows(self, *rows):
        (self.repo / "matrices" / "c.cells").write_text("\n".join(rows) + "\n", encoding="utf-8")
        return KEY, "--cells", "matrices/c.cells", "--suffix", "others"

    def others(self, cores):
        (self.scene / "others").write_text(cores, encoding="utf-8")

    def slowly(self, seconds):
        (self.scene / "engine-seconds").write_text(seconds, encoding="utf-8")

    def of(self, runtime):
        """The records of one row, by the runtime its file name starts with."""
        return next(v for (_, name), v in self.records().items() if name.startswith(f"{runtime}_"))

    def ended(self, job, reason):
        self.assertEqual(job.wait(timeout=240 * week.SLOW), 0, self.said())
        self.no_trace()
        self.assertEqual(self.ledger()[-1]["reason"], reason, self.said())

    def time_left(self, minutes):
        """Every launch of the lists here is reckoned at five minutes; so many are left until the PC goes back (at most one less)."""
        rows = {**dict.fromkeys(("litert-lm-cpu", "litert-lm-gpu", "litert-lm-gpu-igpu"), "litert-community_Qwen3-0.6B"), "llama.cpp": "unsloth_Qwen3-0.6B-GGUF"}
        path = self.repo / "logs" / "dashboard-job" / f"{KEY}-seconds.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({f"{arm}_{model}_{native.TASK}{'__warm' if 'litert' in arm else ''}": {"launches": 1, "seconds": 255, "longest": 255, "passes": 5}
                                    for arm, model in rows.items()}), encoding="utf-8")
        self.schedule["devices"][KEY]["release_by"] = f"{datetime.datetime.now() + datetime.timedelta(minutes=minutes):%H:%M}"
        self.write()

    def test_a_release_beside_the_pinned_one_has_the_same_line(self):
        words = f"""$ast = [Management.Automation.Language.Parser]::ParseFile('{week.ROOT / "windows" / "run_job.ps1"}', [ref]$null, [ref]$null)
foreach ($f in $ast.FindAll({{ $args[0] -is [Management.Automation.Language.FunctionDefinitionAst] -and $args[0].Name -in 'Get-OthersBeside', 'Get-OthersWords', 'Test-OnProcessor' }}, $false)) {{
    . ([scriptblock]::Create($f.Extent.Text))
}}
function Get-RowKey {{ 'a row' }}
function Get-TimeForAnother {{ '' }}
$BetweenRunsSeconds, $Repeats, $Pace, $Repeated, $TookSeconds = 30, 2, @{{}}, @{{}}, @{{}}
foreach ($t in 'llama-cpu', 'llama-cpu@b99999', 'llama-gpu@b99999', 'litert@v9.9.9 --backend=cpu', 'litert@v9.9.9 --backend=gpu') {{
    $tool, $arg = $t -split ' '
    $x = foreach ($cores in 0, 0.59, 0.6, 1.99, 2) {{ Get-OthersBeside @{{ tool = $tool; args = @("$arg") }} 'r00_run1' 1 @{{ topProcesses = @() }} @{{ topProcesses = @() }} @{{ cores = $cores }} }}
    "$($x[0].line) $($x[0].insideLine) $(@($x | Where-Object {{ $_.again }}).Count)"
}}
Get-OthersWords @{{ line = 0.5; beforeCores = 0.5; afterCores = 0.1 }} @{{ cores = 3 }}
Get-OthersWords @{{ line = 0.5; beforeCores = 0.4; afterCores = 0.1 }} @{{ cores = 3 }}"""
        got = week.subprocess.run([week.PWSH, "-NoProfile", "-NonInteractive", "-Command", words], capture_output=True, text=True, timeout=60 * week.SLOW)
        cpu, gpu = "0.5 0.6 3", "1 2 1"
        self.assertEqual(got.stdout.splitlines(), [cpu, cpu, gpu, cpu, gpu, "other programs at 0.5 of a core beside it", "other programs at 3 cores inside it"], got.stderr)

    def test_the_run_is_made_again(self):
        self.time_left(240)
        self.one_by_one()
        job = self.start(*self.rows(CPU.replace("runs=1", "runs=2"), LLAMA))
        self.until(self.running("r00_run1 start"))
        # The first engine is held until its after sample is set, and the sample is consumed before any retry.
        (self.scene / "others-once").write_text("0.7", encoding="utf-8")
        self.ends("r00_run1")
        self.as_they_come()
        self.ended(job, "2 of 2 rows, 1 disturbed run made again")
        aside = "disturbed/r00_run1-1.log"
        why = "other programs at 0.7 of a core beside it"
        earlier, first, second = self.assert_litert_launches(self.of("litert-lm-cpu"), [aside, "r00_run1.log", "r00_run2.log"],
                                                             [True, False, False])
        self.assertEqual(earlier["madeAgainFor"], why)
        self.assertNotIn("repeated", earlier)
        self.assertFalse({"madeAgainFor", "repeated"} & second.keys())
        self.assert_repeated(first, (aside, why))
        self.assertEqual(first["othersBeside"], {"line": 0.5, "beforeCores": 0.05, "afterCores": 0.05, "insideLine": 0.6, "over": False})
        log = next((self.repo / "results" / "raw" / self.ledger()[-1]["campaign"] / "host-logs").glob(f"*/{aside}"))
        raw_beside = native.rwm.read_json(log.with_suffix(".json"))["othersBeside"]
        beside = earlier["othersBeside"]
        self.assertEqual(beside, raw_beside)
        self.assertEqual((beside["afterCores"], beside["over"], beside["again"]), (0.7, True, True))

    def test_twice_at_most_and_a_gpu_run_has_a_whole_core(self):
        self.time_left(240)
        self.others("0.7")
        self.ended(self.start(*self.rows(CPU, GPU, LLAMA)), "3 of 3 rows, 6 disturbed runs made again")
        cpu_logs = ["disturbed/r00_run1-1.log", "disturbed/r00_run1-2.log", "r00_run1.log"]
        cpu = self.assert_litert_launches(self.of("litert-lm-cpu"), cpu_logs, [True, False, False])
        llama = self.of("llama.cpp")
        self.assertEqual(len({r["id"] for r in llama}), 3)
        self.assertEqual([r["conditions"]["launchFirstEver"] for r in llama], [False] * 3)
        self.assertEqual([r["provenance"]["rawLog"].split("/", 2)[2] for r in llama], [f"r02_run{n}.log" for n in (1, 2, 3)])
        pairs = [r["conditions"]["launches"] for r in llama]
        self.assertEqual([[x["phase"] for x in pair] for pair in pairs], [["prefill", "decode"]] * 3)
        groups = [(cpu, cpu_logs)]
        for attempts, name in zip(zip(*pairs), ("r02-1-prefill_run1", "r02-1-decode_run1")):
            names = [f"disturbed/{name}-1.log", f"disturbed/{name}-2.log", f"{name}.log"]
            self.assert_launch_logs([(x["rawLog"], x["startedAt"]) for x in attempts], names)
            groups.append((attempts, names))
        why = "other programs at 0.7 of a core beside it"
        for attempts, names in groups:
            self.assertEqual([x.get("madeAgainFor") for x in attempts], [why, why, None])
            self.assertEqual(["repeated" in x for x in attempts], [False, False, True])
            self.assertEqual([x["othersBeside"]["again"] for x in attempts], [True, True, False])
            self.assertEqual(attempts[-1]["othersBeside"]["notAgain"], "it was made 3 times")
            self.assert_repeated(attempts[-1], (names[0], why), (names[1], why))
        gpu, = self.assert_litert_launches(self.of("litert-lm-gpu"), ["r01_run1.log"], [True])
        self.assertEqual((gpu["othersBeside"]["line"], gpu["othersBeside"]["over"], "repeated" in gpu), (1, False, False))
        self.assertNotIn("madeAgainFor", gpu)

    def test_work_inside_a_run_that_was_quiet_before_and_after(self):
        """One core all the time: too much inside a run on the processor, not inside one on the GPU."""
        self.time_left(240)
        (self.scene / "working").write_text("1", encoding="utf-8")
        self.ended(self.start(*self.rows(CPU, GPU)), "2 of 2 rows, 2 disturbed runs made again")
        names = ["disturbed/r00_run1-1.log", "disturbed/r00_run1-2.log"]
        earlier, again, last = self.assert_litert_launches(self.of("litert-lm-cpu"), names + ["r00_run1.log"],
                                                           [True, False, False])
        reasons = []
        for x in (earlier, again):
            self.assertNotIn("repeated", x)
            why = x["madeAgainFor"]
            self.assertRegex(why, r"^other programs at \d+(\.\d+)? cores inside it$")
            self.assertGreater(x["othersInside"]["cores"], 0.6)      # one core; on a computer with more to do it gets less of it
            cores = str(x["othersInside"]["cores"]).removesuffix(".0")
            self.assertEqual(why, f"other programs at {cores} cores inside it")
            beside = x["othersBeside"]
            self.assertEqual((beside["beforeCores"], beside["afterCores"], beside["over"], beside["again"]),
                             (0.05, 0.05, True, True))
            reasons.append(why)
        self.assert_repeated(last, *zip(names, reasons))
        beside = last["othersBeside"]
        self.assertEqual((beside["afterCores"], beside["over"], beside["again"], beside["notAgain"]), (0.05, True, False, "it was made 3 times"))
        gpu, = self.assert_litert_launches(self.of("litert-lm-gpu"), ["r01_run1.log"], [True])
        self.assertGreater(gpu["othersInside"]["cores"], 0.6)
        self.assertEqual((gpu["othersBeside"]["insideLine"], gpu["othersBeside"]["over"], "repeated" in gpu), (2, False, False))
        self.assertNotIn("madeAgainFor", gpu)
        self.assertIn(" stays, with other programs at ", next(self.repo.glob("results/raw/*/host-logs/*/job.log")).read_text(encoding="utf-8"))

    def test_the_rest_of_the_list_comes_first(self):
        self.time_left(14)          # less than the list takes, enough for each of its rows
        self.others("0.7")
        self.ended(self.start(*self.rows(CPU, GPU, LLAMA)), "3 of 3 rows, 4 disturbed runs made again")
        kept = self.of("litert-lm-cpu")[0]["conditions"]
        self.assertNotIn("repeated", kept)
        self.assertRegex(kept["othersBeside"]["notAgain"], r"^the rest of the list and one more take 18 min, 1\d are left$")

    def test_a_run_on_the_processor_waits_after_a_long_one_on_the_gpu(self):
        for name, old, new in (("windows/run_job.ps1", "$LongGpuSeconds = 15 ", "$LongGpuSeconds = 1 "),
                               ("scripts/windows_week.py", "AFTER_LONG_GPU = 90 ", f"AFTER_LONG_GPU = {int(6 * week.SLOW)} ")):
            path = self.repo / name
            text = path.read_text(encoding="utf-8")
            self.assertEqual(text.count(old), 1)
            path.write_text(text.replace(old, new), encoding="utf-8")
        self.time_left(240)
        self.slowly("1.5")
        self.ended(self.start(*self.rows(CPU, GPU.replace("runs=1", "runs=2"), LLAMA)), "3 of 3 rows")
        log = next(self.repo.glob("results/raw/*/host-logs/*/job.log"))
        self.assertEqual(re.findall(r"(\S+) waits \d+ s: on the processor", log.read_text(encoding="utf-8")), ["r02-1-prefill_run1"], "the first one on the processor alone, and none on the GPU")
        gpu, llama = (json.loads((log.parent / f"{name}.json").read_text(encoding="utf-8-sig")) for name in ("r01_run2", "r02-1-prefill_run1"))
        start = [datetime.datetime.fromisoformat(re.sub(r"(\.\d{6})\d*", r"\1", x["start"])) for x in (gpu, llama)]
        self.assertGreaterEqual((start[1] - start[0]).total_seconds(), gpu["elapsedSeconds"] + int(6 * week.SLOW) - 0.5)

    def test_a_low_clock_is_counted(self):
        logs = self.repo / "clocks"
        logs.mkdir()
        row = types.SimpleNamespace
        def launches(at, stem, *clocks):
            for n, clock in enumerate(clocks, 1):
                read = {"0,0": clock - 5, "0,1": clock + 5, "0,2": clock if n > 1 else 0, "_Total": 0} if clock else {}
                (logs / f"r0{at}-{n}-prefill_run1.json").write_text(json.dumps({"hostCpu": {"performancePercent": read}}), encoding="utf-8")
            return row(stem=stem, runs=len(clocks), run_logs=lambda k: [("prefill", f"r0{at}-{k}-prefill_run1")])
        count = lambda *rows: windows_week.low_clocks(row(rows=rows), logs)
        self.assertEqual(count(launches(0, "llama.cpp_a", 155, 186, 187)), 1)
        self.assertEqual(count(launches(0, "llama.cpp_a", 155, 159, 187), launches(1, "litert-lm-cpu_a", 177, 190, 190)), 2)
        self.assertEqual(count(launches(0, "llama.cpp_a", 187, 187, 186)), 0, "a processor that was not read is no low clock")
        self.assertEqual(count(launches(0, "llama.cpp-cuda_a", 155, 186, 187)), 0, "a GPU does the work there")
        self.assertEqual(count(launches(0, "llama.cpp_a", None, None, None)), 0, "a PC that gives no such read")
        said = []
        me = row(tries_path=self.repo / "no-tries", next_words=lambda: "", line=lambda code, words, campaign: said.append(words))
        for low in ({}, {"low_clock_runs": 2}):
            windows_week.Week.lines(me, [({"tag": "", "cells": "c", "campaign": "c"}, {"cells_with_records": 3, "cells_expected": 3, "repeated_runs": 1,
                                                                                    "gate_deferred": [], "admitted": True, **low})], "OK", 0)
        self.assertEqual(said, ["3 of 3 rows, 1 disturbed run made again", "3 of 3 rows, 1 disturbed run made again, 2 runs on the processor at a low clock"])

    def test_the_wait_is_in_the_time_a_list_takes(self):
        self.time_left(30)
        me = windows_week.Week({}, KEY, {}, None)
        me.seconds_path = self.repo / "logs" / "dashboard-job" / f"{KEY}-seconds.json"
        took = []
        for n, rows in enumerate(((CPU, GPU), (GPU, CPU))):
            path = self.repo / f"order-{n}.cells"
            path.write_text("\n".join(rows) + "\n", encoding="utf-8")
            took.append(sum(me.minutes([{"cells": path}])))
        self.assertAlmostEqual(took[1] - took[0], 1.5)

    def test_a_login_is_made_good_twice(self):
        self.time_left(240)
        self.slowly("1.5")
        job = self.start(*self.rows(CPU))
        for n in (1, 2):
            self.until(lambda: self.said().count("r00_run1 start") == n)
            with open(self.pc / "ssh.log", "a", encoding="utf-8") as fh:
                fh.write(datetime.datetime.now().isoformat() + "\n")
        self.ended(job, "1 of 1 row, 2 disturbed runs made again")

    def test_a_login_waits_for_the_end_when_time_is_short(self):
        self.time_left(14)          # less than the list takes, enough for each of its rows
        self.slowly("1.5")
        job = self.start(*self.rows(CPU, GPU, LLAMA))
        self.until(self.running("r00_run1 start"))
        with open(self.pc / "ssh.log", "a", encoding="utf-8") as fh:
            fh.write(datetime.datetime.now().isoformat() + "\n")
        self.until(self.running(re.compile(r"r00_run1 is not made again at once: the rest of the list and one more take 18 min")))
        self.slowly("0.2")
        self.ended(job, "3 of 3 rows, 1 disturbed run made again")
        log = next(self.repo.glob("results/raw/*/host-logs/*/job.log")).read_text(encoding="utf-8")
        self.assertLess(log.index("r01_run1 exit"), log.rindex("r00_run1 start"), "the list first")

    def test_a_run_that_built_the_caches_a_second_time_is_made_again(self):
        """Put off behind a run of its model on the other GPU, whose caches have the same names."""
        self.time_left(14)          # less than the list takes, enough for each of its rows
        self.slowly("1.5")
        job = self.start(*self.rows(GPU.replace("runs=1", "runs=2"), IGPU, LLAMA))
        self.until(self.running("r00_run2 start"))
        with open(self.pc / "ssh.log", "a", encoding="utf-8") as fh:
            fh.write(datetime.datetime.now().isoformat() + "\n")
        self.until(self.running("r00_run2 is not made again at once"))
        self.slowly("0.2")
        self.ended(job, "3 of 3 rows, 2 disturbed runs made again")
        login, build = "1 SSH connection inside it", "it built the model's GPU caches"
        aside = ["disturbed/r00_run2-1.log", "disturbed/r00_run2-2.log"]
        runs = self.assert_litert_launches(self.of("litert-lm-gpu"), ["r00_run1.log", *aside, "r00_run2.log"],
                                          [True, False, True, False])
        self.assertEqual([x.get("madeAgainFor") for x in runs], [None, login, build, None])
        self.assertEqual([x["sshConnections"]["accepted"] for x in runs], [0, 1, 0, 0])
        self.assertEqual(["repeated" in x for x in runs], [False, False, False, True])
        self.assert_repeated(runs[-1], (aside[0], login), (aside[1], build))

    def test_a_run_that_built_the_caches_comes_back_when_the_time_is_over(self):
        """The row keeps its other launch; the one that built the caches is in no number."""
        self.time_left(14)
        self.slowly("1.5")
        job = self.start(*self.rows(GPU.replace("runs=1", "runs=2"), IGPU, LLAMA))
        self.until(self.running("r00_run2 start"))
        with open(self.pc / "ssh.log", "a", encoding="utf-8") as fh:
            fh.write(datetime.datetime.now().isoformat() + "\n")
        self.until(self.running(re.compile(r"r00_run2 put off.*r00_run2 start", re.S)))
        next(self.pc.glob("bench/week-*/logs/*/job.log")).with_name("job.stop").touch()
        self.until(self.running("r00_run2 is back, with the caches it built"))
        self.assertEqual(job.wait(timeout=240 * week.SLOW), 0, self.said())
        self.assertRegex(self.ledger()[-1]["reason"], "^3 of 3 rows, 1 disturbed run made again")
        aside = "disturbed/r00_run2-1.log"
        login = "1 SSH connection inside it"
        runs = self.assert_litert_launches(self.of("litert-lm-gpu"), ["r00_run1.log", aside, "r00_run2.log"],
                                          [True, False, True])
        self.assertEqual([x.get("madeAgainFor") for x in runs], [None, login, None])
        self.assertEqual([x["sshConnections"]["accepted"] for x in runs], [0, 1, 0])
        self.assertEqual(["repeated" in x for x in runs], [False, False, True])
        self.assert_repeated(runs[-1], (aside, login))

    def test_which_run_comes_back(self):
        """The last one that only other programs worked beside; else the last one that only built the caches; else none."""
        folder = self.repo / "aside"
        (folder / "disturbed").mkdir(parents=True)
        beside, built, login = "other programs at 0.7 of a core beside it", "it built the model's GPU caches", "1 SSH connection inside it"
        cases = ([built, beside], [beside, built], [built, login], [login, f"{login}, {built}"], [built, built])
        for n, whys in enumerate(cases):
            for k, _ in enumerate(whys, 1):
                for end, text in (("json", json.dumps({"was": k})), ("log", "")):
                    (folder / "disturbed" / f"r0{n}_run2-{k}.{end}").write_text(text, encoding="utf-8")
        lists = "\n".join(f"$Repeated['r0{n}_run2'] = @(" + ", ".join(f"""@{{ why = '{why.replace("'", "''")}'; log = 'disturbed/r0{n}_run2-{k}.log' }}""" for k, why in enumerate(whys, 1)) + ")"
                          for n, whys in enumerate(cases))
        words = f"""$ast = [Management.Automation.Language.Parser]::ParseFile('{week.ROOT / "windows" / "run_job.ps1"}', [ref]$null, [ref]$null)
foreach ($f in $ast.FindAll({{ $args[0] -is [Management.Automation.Language.FunctionDefinitionAst] -and $args[0].Name -in 'Restore-Aside', 'Write-Utf8' }}, $false)) {{
    . ([scriptblock]::Create($f.Extent.Text))
}}
function Say {{ }}
$LogDir, $Repeated = '{folder}', @{{}}
{lists}
foreach ($n in 0..{len(cases) - 1}) {{ Restore-Aside "r0${{n}}_run2" 'the time was up' }}"""
        got = week.subprocess.run([week.PWSH, "-NoProfile", "-NonInteractive", "-Command", words], capture_output=True, text=True, timeout=60 * week.SLOW)
        self.assertEqual(got.stdout.split(), ["True", "True", "True", "False", "True"], got.stderr)
        back = [json.loads(p.read_text(encoding="utf-8-sig"))["was"] if (p := folder / f"r0{n}_run2.json").exists() else None for n in range(len(cases))]
        self.assertEqual(back, [2, 1, 1, None, 2])

    def test_only_a_run_whose_next_one_finds_caches_is_made_again_for_them(self):
        folder = self.repo / "job"
        folder.mkdir()
        for name, wrote in (("r00_run1", True), ("r00_run2", True), ("r00_run3", False), ("r00_run11", True)):
            (folder / f"{name}.json").write_text(json.dumps({"gpuCacheWrite": wrote}), encoding="utf-8")
        words = f"""$ast = [Management.Automation.Language.Parser]::ParseFile('{week.ROOT / "windows" / "run_job.ps1"}', [ref]$null, [ref]$null)
foreach ($f in $ast.FindAll({{ $args[0] -is [Management.Automation.Language.FunctionDefinitionAst] -and $args[0].Name -eq 'Get-Disturbance' }}, $false)) {{
    . ([scriptblock]::Create($f.Extent.Text))
}}
function Get-MovedWork {{ }}
$LogDir, $OthersCoresLimit, $MemoryFloorGiB = '{folder}', 0, 0
foreach ($caches in 1, 0) {{
    function Get-GpuCaches {{ if ($caches) {{ 'a cache' }} }}
    foreach ($n in 1, 2, 3, 11) {{ "$caches $n $(Get-Disturbance @{{ modelFile = 'm' }} "r00_run$n")" }}
}}"""
        got = week.subprocess.run([week.PWSH, "-NoProfile", "-NonInteractive", "-Command", words], capture_output=True, text=True, timeout=60 * week.SLOW)
        why = " it built the model's GPU caches"
        self.assertEqual([x.rstrip() for x in got.stdout.splitlines()], ["1 1", f"1 2{why}", "1 3", f"1 11{why}", "0 1", "0 2", "0 3", "0 11"], got.stderr)

    def test_it_comes_back_when_no_better_one_came_about(self):
        self.time_left(240)
        self.slowly("1.5")
        job = self.start(*self.rows(CPU, GPU))
        self.until(self.running("r00_run1 start"))
        self.others("0.7")
        self.until(self.running("r00_run1 disturbed: other programs"))
        (self.scene / "indexer").touch()        # and it stays: nothing more can run
        (self.scene / "others").unlink()
        self.until(self.running("r00_run1 is back, with other programs beside it"))
        self.assertEqual(job.wait(timeout=240 * week.SLOW), 0, self.said())
        self.no_trace()
        self.assertRegex(self.ledger()[-1]["reason"], r"^1 of 2 rows.*; 1 left out \(Windows' search indexer at work\)")
        kept = self.of("litert-lm-cpu")[0]["conditions"]["othersBeside"]
        self.assertEqual((kept["afterCores"], kept["over"], kept["again"]), (0.7, True, False))
        self.assertRegex(kept["notAgain"], "^the new one did not come about: Windows' search indexer")

    def test_a_list_nobody_has_timed_is_not_put_at_risk(self):
        self.others("0.7")
        self.ended(self.start(*self.rows(CPU, LLAMA)), "2 of 2 rows, 2 disturbed runs made again")      # the last launch has nothing behind it
        self.assertEqual(self.of("litert-lm-cpu")[0]["conditions"]["othersBeside"]["notAgain"], "nobody knows what the rest of the list takes")

    def test_no_other_list_does_it(self):
        row = types.SimpleNamespace
        self.assertEqual(windows_week.repeat_beside_others(row(rows=[row(native=True), row(native=False)])), [])
        self.assertEqual(windows_week.repeat_beside_others(row(rows=[])), [])
        self.assertEqual(windows_week.repeat_beside_others(row(rows=[row(native=True)])), ["-RepeatBesideOthers"])
        path = self.repo / "scripts" / "windows_week.py"
        path.write_text(path.read_text(encoding="utf-8").replace("            options += repeat_beside_others(plan)\n", ""), encoding="utf-8")
        self.others("3")
        self.ended(self.start(*self.rows(CPU)), "1 of 1 row")
        self.assertFalse({"othersBeside", "repeated"} & set(self.of("litert-lm-cpu")[0]["conditions"]))


for name in [n for n in dir(week.Week) if n.startswith("test")]:
    setattr(Others, name, None)         # its own tests run in its own file


if __name__ == "__main__":
    if not week.PWSH or not sys.platform.startswith("linux"):
        print("windows_week_others_selftest: skipped, it needs Linux and PowerShell 7 (pwsh, or BENCH_PWSH)")
        sys.exit(1 if os.environ.get("CI") else 0)      # a check that tested nothing is not a green one
    if sys.argv[1:2] == ["--jobs"]:
        sys.exit(week.side_by_side(__file__, Others, int(sys.argv[2])))
    unittest.main(verbosity=2)

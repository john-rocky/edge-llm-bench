"""Offline checks of the weekly Linux list's launches: the wait for a quiet machine, other work beside a run, and what each engine reports."""
import ast
import contextlib
import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import build_summary
import linux_engines as engines
import linux_launch as cpu
import record_truth
import run_linux_cpu
import stored_reply

CONSOLE = (engines.ROOT / "android/bench/testdata/litert-lm/"
           "linux-x86_64-v0.21.0-package-cpu-qwen3-0.6b-native-benchmark-1024x256.console.txt")


class LaunchTest(unittest.TestCase):
    def test_gate_waits_for_quiet_readings_in_a_row(self):
        """One quiet second between two busy ones is not a quiet host; the load average, which still counts the launch
        before, is recorded and does not hold a launch up."""
        with patch.object(cpu.os, "getloadavg", return_value=(9, 4, 5)), \
                patch.object(cpu, "busy_cores", side_effect=[1, 0.3, 4, 0.5, 0.3, 0.2]) as reading, \
                patch.object(cpu.time, "sleep") as pause, contextlib.redirect_stdout(io.StringIO()) as printed:
            before = cpu.gate(3600)
        self.assertEqual((before["loadAverage"], before["busyCoresBeforeLaunch"]), ((9, 4, 5), 0.2))
        self.assertEqual((reading.call_count, pause.call_count), (6, 2))
        said = [line for line in printed.getvalue().splitlines() if line.startswith("waiting")]
        self.assertEqual(said, ["waiting for a quiet machine: other work uses 1.0 cores and at most 0.5 may be in use. It waits up to 60 minutes."])

    def test_gate_gives_up_on_a_busy_host(self):
        with patch.object(cpu.os, "getloadavg", return_value=(9, 9, 9)), \
                patch.object(cpu, "busy_cores", return_value=9), \
                patch.object(cpu.time, "sleep"), \
                patch.object(cpu.time, "monotonic", side_effect=[0, 5, 11]):
            with self.assertRaisesRegex(cpu.HostBusy, "stayed busy"):
                cpu.gate(10)

    def test_other_work_is_what_the_engine_and_the_runner_did_not_use(self):
        tick = cpu.os.sysconf("SC_CLK_TCK")
        # Two readings one second apart: 7 cores in use, the engine 4 of them, this runner 1.
        readings = [(10.0, 0, 0, 0.0), (11.0, 7 * tick, 4 * tick, 1.0), (12.0, 7 * tick, None, 1.0)]
        watch = cpu.Watch(1)
        with patch.object(watch, "reading", side_effect=readings), patch.object(cpu, "WATCH_SECONDS", 0):
            watch.watch()   # ends by itself at the reading in which the engine is gone
        self.assertEqual(watch.readings, [(10.0, 11.0, 2.0, None)])

    # A run from 10 to 45: the load, then 17 s of prefill to 35, then 10 s of decode.
    PHASES = dict(promptTokenCount=1700, promptTokensPerSecond=100, generatedTokenCount=100, decodeTokensPerSecond=10)

    def judged(self, *busy, start=10, end=45, readings=None, metrics=None):
        """The conditions of that run when other work used these cores in these spans: (from, to, cores)."""
        watch = cpu.Watch(1)
        watch.readings = readings or [(t / 2, t / 2 + 0.5, sum(c for a, b, c in busy if a <= t / 2 < b), 4000 + t) for t in range(100)]
        return watch.during(start, end, metrics or self.PHASES)

    def test_each_phase_is_judged_on_its_own_time(self):
        quiet = self.judged()
        self.assertEqual((quiet["othersCores"], quiet["othersCoresPrefill"], quiet["othersCoresDecode"], quiet["othersCoresPeak"]), (0, 0, 0, 0))
        self.assertNotIn("notAlone", quiet)
        self.assertEqual(quiet["cpuMHzMedian"], 4054)
        # 8 cores for 2 of the 17 seconds of the prefill: 0.46 over the run, 0.94 over the prefill.
        burst = self.judged((20, 22, 8))
        self.assertLess(burst["othersCores"], cpu.OTHERS_LIMIT)
        self.assertEqual((burst["othersCoresPrefill"], burst["othersCoresDecode"], burst["othersCoresPeak"]), (0.941, 0, 8))
        self.assertEqual(burst["notAlone"], "0.94 cores of other work beside the prefill")
        self.assertEqual(self.judged((40, 41, 8))["notAlone"], "0.80 cores of other work beside the decode")
        # What ran during the load, or before the run, is beside neither speed.
        self.assertNotIn("notAlone", self.judged((10, 17, 8), (0, 10, 8)))
        # The limit itself is still alone.
        self.assertNotIn("notAlone", self.judged((0, 50, cpu.OTHERS_LIMIT)))
        self.assertIn("notAlone", self.judged((0, 50, cpu.OTHERS_LIMIT + 0.01)))

    def test_a_phase_shorter_than_a_reading_is_judged_on_the_second_it_ends(self):
        short = dict(self.PHASES, promptTokenCount=5)   # 0.05 s, from 34.95
        self.assertEqual(self.judged((34.5, 35, 4), metrics=short)["othersCoresPrefill"], 2)
        self.assertNotIn("notAlone", self.judged((33, 34, 4), metrics=short))
        # A model that loads in half a second: there is nothing to read before it, and that is no gap.
        self.assertNotIn("notAlone", self.judged(metrics=short, readings=[(34.5 + t / 2, 35 + t / 2, 0.0, None) for t in range(21)]))

    def test_time_the_host_takes_away_counts_as_work(self):
        """Of /proc/stat: user, nice, system, irq, softirq and steal; not idle, waiting for the disk, or a guest counted in user."""
        with patch.object(Path, "read_text", return_value="cpu  1 20 300 4000 50000 600000 7000000 80000000 900000000 1\ncpu0 1\n"):
            self.assertEqual(cpu.host_ticks(), 1 + 20 + 300 + 600000 + 7000000 + 80000000)

    @unittest.skipUnless(sys.platform == "linux", "starts a process with a Linux tool")
    def test_a_runner_that_stops_takes_the_package_with_it(self):
        script = f"import time; print({cpu.RUN_MARK!r}, flush=True); time.sleep(60)"
        started = []

        def popen(*args, **options):
            started.append(subprocess.Popen(*args, **options))
            return started[0]
        with tempfile.TemporaryDirectory() as temp, patch.object(cpu, "gate", return_value={}), patch.object(cpu, "Popen", popen), \
                patch.object(cpu.Watch, "mark", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            list(cpu.litert_runs([sys.executable, "-c", script], None, Path(temp) / "x.log", 1))
        self.assertIsNotNone(started[0].poll())
        started[0].stdout.close()

    @unittest.skipUnless(sys.platform == "linux", "reads /proc")
    def test_an_engine_that_hangs_is_ended(self):
        """Both engines: one that never says a word, and one that stops in the middle."""
        silent, one_run = "import time; time.sleep(60)", f"import time; print({cpu.RUN_MARK!r}, flush=True); time.sleep(60)"
        for run in (lambda log, until: cpu.litert_runs([sys.executable, "-c", silent], None, log, 1, until=until),
                    lambda log, until: cpu.litert_runs([sys.executable, "-c", one_run], None, log, 1, until=until),
                    lambda log, until: cpu.llama_runs([sys.executable, "-c", silent], None, cpu.NATIVE, None, log, 1, until=until)):
            with tempfile.TemporaryDirectory() as temp, patch.object(cpu, "gate", return_value={}), \
                    self.assertRaisesRegex(ValueError, "still at work after 0 minutes and was ended"):
                begun = cpu.time.monotonic()
                list(run(Path(temp) / "x.log", begun + 0.5))
            self.assertLess(cpu.time.monotonic() - begun, 30)

    def test_llama_cpp_is_told_not_to_guess_ahead(self):
        """No helper model writes tokens for the large one: the command says so (LiteRT-LM: test_instrument_asks_for_a_reply)."""
        asked = []

        def popen(command, **_):
            asked.append(command)
            raise OSError("not started")

        with tempfile.TemporaryDirectory() as temp, patch.object(cpu, "gate", return_value={}), patch.object(cpu, "Popen", popen), \
                self.assertRaisesRegex(OSError, "not started"):
            next(cpu.llama_runs(["llama-server"], {}, cpu.NATIVE, None, Path(temp) / "log", 1))
        self.assertIn(("--spec-type", "none"), list(zip(asked[0], asked[0][1:])))

    def test_a_run_that_was_not_watched_does_not_count(self):
        every = [(t / 2, t / 2 + 0.5, 0.0, None) for t in range(100)]
        self.assertEqual(self.judged(readings=every[:69])["notAlone"], "the readings cover 0% of the decode")   # it ended at 34.5
        self.assertIn("cover 70% of the decode", self.judged(readings=every[:84])["notAlone"])
        self.assertNotIn("notAlone", self.judged(readings=every[:86]))
        self.assertIn("of the prefill; ", self.judged(readings=every[:1])["notAlone"])
        self.assertIsNone(self.judged(readings=every[:1])["othersCores"])

    def test_an_engine_on_other_cpus_does_not_count(self):
        """The host narrowed the login while the run lasted: taskset says nothing, the speed is another one."""
        watch = cpu.Watch(1, "0123")
        readings = [(float(t), t, t, 0.0) for t in range(1, 6)] + [(6.0, 6, None, 0.0)]
        allowed = [{0, 1, 2, 3}, {0, 1, 2, 3}, {0, 2}, {0, 1, 2, 3}]
        with patch.object(watch, "reading", side_effect=readings), patch.object(cpu, "WATCH_SECONDS", 0), \
                patch.object(watch, "clock", return_value=None), \
                patch.object(cpu.os, "sched_getaffinity", side_effect=allowed, create=True):
            watch.watch()
        self.assertEqual(watch.moved, [(3.0, 4.0)])
        run = dict(promptTokenCount=1, promptTokensPerSecond=2, generatedTokenCount=1, decodeTokensPerSecond=2)
        self.assertEqual(watch.during(2, 4.5, run)["notAlone"], "the engine was allowed other CPUs than its record names")
        self.assertNotIn("notAlone", watch.during(1, 2.9, run))
        self.assertNotIn("notAlone", watch.during(2, 5.1, run))   # it had them back when the prefill began
        with patch.object(cpu.os, "sched_getaffinity", side_effect=ProcessLookupError, create=True):
            self.assertFalse(watch.elsewhere())

    @unittest.skipUnless(sys.platform == "linux", "a Linux tool")
    def test_the_engine_ends_with_a_runner_that_is_killed(self):
        runner = subprocess.Popen([sys.executable, "-c", "import subprocess, sys, time; p = subprocess.Popen(sys.argv[1:]); "
                                   "print(p.pid, flush=True); time.sleep(60)", *cpu.WITH_ME, "taskset", "-c",
                                   str(min(cpu.os.sched_getaffinity(0))), "sleep", "60"], stdout=subprocess.PIPE, text=True)
        engine = int(runner.stdout.readline())
        end = cpu.time.monotonic() + 30
        while Path(f"/proc/{engine}/comm").read_text().strip() != "sleep":   # setpriv, then taskset, then the engine
            self.assertLess(cpu.time.monotonic(), end)
            cpu.time.sleep(0.02)
        runner.kill()
        runner.wait()
        runner.stdout.close()
        while cpu.process_ticks(engine) is not None:
            self.assertLess(cpu.time.monotonic(), end, "the engine is still there")
            cpu.time.sleep(0.02)

    def test_the_way_of_measuring_has_its_own_word(self):
        """The records of two ways of measuring are not one series: whoever changes the code below gives STAMP a new word, or,
        when the change does not touch what is measured, only the new sum here."""
        measuring = {"machine", "host_ticks", "process_ticks", "busy_cores", "gate", "Watch", "llama_plan", "llama_request", "llama_result",
                     "llama_runs", "litert_results", "litert_runs", "capture_alone", "launch", "engine_env"}
        limits = {"RUNS", "CONTEXT", "OTHERS_LIMIT", "PHASE_SECONDS", "COVERED", "QUIET_READINGS", "WATCH_SECONDS", "LAUNCHES"}
        found, seen = hashlib.sha256(), set()
        shared = {Path(cpu.__file__).with_name("litertlm_timing.py"): {"chat_times", "_positive", "first_times"},
                  Path(cpu.__file__).with_name("engine_settings.py"): {"server", "server_drafting", "request", "package", "conversation"},
                  Path(cpu.cpu_weights.__file__): {"Launch", "evidence", "snapshot", "missing", "folder", "BUILD", "LOAD"},
                  Path(run_linux_cpu.__file__): {"machine"},
                  Path(run_linux_cpu.__file__).with_name("llama_server.py"): {"request"}}   # what a launch takes from the comparison's file
        for path in (Path(cpu.__file__), *shared, Path(engines.__file__), cpu.INSTRUMENT):
            text = path.read_text()
            lines = text.splitlines()
            for node in ast.parse(text).body:
                name = getattr(node, "name", None) or (getattr(node.targets[0], "id", None) if isinstance(node, ast.Assign) else None)
                if name not in shared.get(path, measuring | limits) and path != cpu.INSTRUMENT:
                    continue
                seen.add(name)
                words = {n for part in ast.walk(node) if isinstance(part, (ast.FunctionDef, ast.ClassDef)) and ast.get_docstring(part)
                         for n in range(part.body[0].lineno, part.body[0].end_lineno + 1)}   # words are no way of measuring
                for n in range(node.lineno, node.end_lineno + 1):
                    if n not in words and not lines[n - 1].lstrip().startswith("#"):
                        found.update(" ".join(lines[n - 1].split()).encode())
        self.assertLessEqual(measuring | limits, seen)
        found = found.hexdigest()[:12]
        # Mac and Windows share the helper switches. Linux still sends --spec-type none and the same request.
        # The Python package on a Mac's GPU has a kind of conversation of its own. The one that Linux asks for is the same.
        # Adding the unit after measurement leaves the clocks and the engine calls unchanged.
        # The answer check asks llama-server for no prompt cache and may ask for a longer log. What Linux asks for is the same.
        self.assertEqual((cpu.STAMP, found), ("2026-12-linux-alone-v4+cpu-weight-cache", "133f06de9317"))

    @unittest.skipUnless(sys.platform == "linux", "reads /proc")
    def test_other_work_on_this_host_is_seen(self):
        """Real processes: a Watch on an idle one reads the other one, which keeps one core busy."""
        spin = subprocess.Popen([sys.executable, "-c", "while True: pass"])
        idle = subprocess.Popen(["sleep", "60"])
        try:
            with cpu.Watch(idle.pid) as watch:
                start = cpu.time.monotonic()
                cpu.time.sleep(4 * cpu.WATCH_SECONDS)
                end = cpu.time.monotonic()
                watch.mark()
                watch.reach(end)
                seen = watch.during(start, end, dict(promptTokenCount=1, promptTokensPerSecond=1, generatedTokenCount=1,
                                                     decodeTokensPerSecond=1))
        finally:
            for process in (spin, idle):
                process.kill()
                process.wait()
        self.assertGreater(seen["othersCores"], 0.3)
        self.assertGreaterEqual(watch.readings[-1][1], end)
        self.assertIsNone(cpu.process_ticks(idle.pid))

    def launches(self, *loads):
        """capture_alone over launches whose runs ran beside these many cores: (records or the error, files left)."""
        tries = iter(loads)

        def launch(directory, stem):
            (directory / f"{stem}.log").write_text("log")
            (directory / f"{stem}.jsonl").write_text("{}")
            return [dict(conditions=dict(run=n, **({"notAlone": why} if why else {}))) for n, why in enumerate(next(tries))]

        with tempfile.TemporaryDirectory() as temp, patch.object(cpu, "launch", launch), \
                patch("sys.stdout", io.StringIO()):
            try:
                result = cpu.capture_alone(Path(temp), "cell")
            except ValueError as exc:
                result = exc
            return result, sorted(p.name for p in Path(temp).iterdir())

    def test_a_disturbed_launch_is_set_aside_and_repeated(self):
        records, left = self.launches(["", "0.51 cores", "", ""], ["not watched", "", "", ""], [""] * 4)
        self.assertEqual(len(records), 4)
        self.assertEqual(left, ["cell.jsonl", "cell.jsonl.quarantine-busy-host-1", "cell.jsonl.quarantine-busy-host-2",
                                "cell.log", "cell.log.quarantine-busy-host-1", "cell.log.quarantine-busy-host-2"])

    def test_a_cell_disturbed_every_time_has_no_record(self):
        result, left = self.launches(*[["9 cores beside the decode"] * 4] * cpu.LAUNCHES)
        self.assertIsInstance(result, cpu.Disturbed)
        self.assertIn("9 cores beside the decode", str(result))
        self.assertFalse([name for name in left if name.endswith((".log", ".jsonl"))])

    def test_short_chat_has_its_own_prompt_and_budget(self):
        prompt, budget = cpu.gen_task_prompts.PROMPTS["short-chat"]
        _, payload = cpu.llama_request("short-chat", False)
        self.assertEqual((payload["messages"][0]["content"], payload["max_tokens"]), (prompt, budget))
        speeds = dict(promptTokensPerSecond=9, decodeTokensPerSecond=9)
        cpu.check_metrics(dict(speeds, promptTokenCount=20, generatedTokenCount=budget), "short-chat")
        for p, d in ((20, budget + 1), (0, 5), (20, 0)):
            with self.assertRaises(ValueError):
                cpu.check_metrics(dict(speeds, promptTokenCount=p, generatedTokenCount=d), "short-chat")
        with self.assertRaisesRegex(ValueError, "1K text task"):
            cpu.check_metrics(dict(speeds, promptTokenCount=20, generatedTokenCount=5), cpu.TEXT)

    def test_incomplete_cached_or_off_target(self):
        for response in ({"timings": {"cache_n": 200}}, {"truncated": True, "timings": {}}):
            with self.assertRaises(ValueError):
                cpu.llama_result(cpu.TEXT, response)
        for p, d, rate in ((1023, 256, 200), (1024, 255, 200), (1024, 256, float("nan"))):
            with self.assertRaises(ValueError):
                cpu.check_metrics(dict(promptTokenCount=p, generatedTokenCount=d,
                                       promptTokensPerSecond=rate, decodeTokensPerSecond=30), cpu.NATIVE)

    @patch("which_unit.this_computer", return_value="0123456789")
    def test_a_record_says_why_its_reply_ended_and_what_it_was_allowed(self, unit):
        """Both together tell a short answer from one that was cut."""
        timings = {"prompt_n": 20, "predicted_n": 40, "prompt_per_second": 300, "predicted_per_second": 30, "prompt_ms": 70}
        reply = "The phone answers without a network. " * 4 + "It also works on"
        for said, cut in (("stop", False), ("length", True), (None, True)):
            run = cpu.llama_result("short-chat", {"timings": timings, "choices": [{"finish_reason": said, "message": {"content": reply}}]})
            self.assertEqual((run[0].get("stopReason"), run[1]), (said, reply))
            self.assertEqual(cpu.llama_result(cpu.NATIVE, {"timings": timings})[1], None)
            with self.subTest(said=said), tempfile.TemporaryDirectory() as folder, \
                    patch.object(cpu, "llama_runs", return_value=[(dict(run[0]), run[1], {}, i == 0) for i in range(cpu.RUNS)]):
                records = cpu.launch(Path(folder), "x", engines.LLAMA, "llama.cpp", Path("m"), dict(id="org/a", sha256="b" * 64), "short-chat",
                                     dict(cpusAllowedList="0,1", cpuThreads=2, maxOutputTokens=256), dict(systemName="Linux"), None,
                                     engines.releases()[engines.LLAMA], (Path("llama-server"), "b1"), 1)
                self.assertEqual({r.get("unit") for r in records}, {"0123456789"})
                budget = cpu.gen_task_prompts.PROMPTS["short-chat"][1]
                self.assertEqual({r["conditions"]["outputTokenBudget"] for r in records}, {budget})
                found = {record_truth.reply_whole(record_truth.Run("", r, reply=r["outputSample"])) for r in records}
                self.assertEqual(len(found), 1)
                self.assertEqual("the reply stops in the middle" in found.pop(), cut)

    def test_one_text_has_one_verdict_whichever_engine_wrote_it(self):
        """LiteRT-LM does not say why a reply ended. One that ends with an item of a list is whole for both."""
        reply = "On-device AI helps in three ways.\n1. Privacy: the text stays on the phone\n2. Speed: no round trip to a server\n3. Offline use: it works without a network"
        speeds = dict(promptTokenCount=20, generatedTokenCount=38, promptTokensPerSecond=300.0, decodeTokensPerSecond=30.0)
        for runtime, runs, says in ((engines.LLAMA, "llama_runs", {"stopReason": "stop"}), (engines.LITERT, "litert_runs", {})):
            with self.subTest(runtime=runtime), tempfile.TemporaryDirectory() as folder, \
                    patch.object(cpu, runs, return_value=[(dict(speeds, **says), reply, {}, i == 0) for i in range(cpu.RUNS)]):
                with patch.object(cpu.cpu_weights, "root", return_value=Path(folder)):
                    directory = cpu.cpu_weights.folder("b1", engines.releases()[runtime]["artifact_sha256"], "b" * 64)
                    directory.mkdir(parents=True)
                    path = directory / "m.xnnpack_cache"
                    path.write_bytes(b"weights")
                    (Path(folder) / "x.log").write_text(f"XNNPack weight cache loaded from '{path}'")
                    records = cpu.launch(Path(folder), "x", runtime, runtime, Path("m"), dict(id="org/a", sha256="b" * 64), "short-chat",
                                     dict(cpusAllowedList="0,1", cpuThreads=2, maxOutputTokens=256), dict(systemName="Linux"), None,
                                     engines.releases()[runtime], (Path("program"), "b1"), 1)
                self.assertEqual({record_truth.reply_whole(record_truth.Run("", r, reply=r["outputSample"])) for r in records}, {""})

    def test_package_console(self):
        console = CONSOLE.read_text()
        self.assertEqual({k: v for k, v in cpu.launch_checks(console).items() if k != "ynnpackLines"},
                         {"ynnpackRequested": "default", "ynnpackMode": None, "cpuKernels": "xnnpack"})
        taken = console.replace("(TfLiteXNNPackDelegate) node, yielding", "(YNNPackDelegate) node, yielding", 1)
        self.assertEqual(cpu.launch_checks(taken)["cpuKernels"], "ynnpack")
        rows, replies = zip(*cpu.litert_results(console))
        self.assertEqual((len(rows), set(replies)), (4, {None}))
        for metrics in rows:
            cpu.check_metrics(metrics, cpu.NATIVE)
        # Each run carries its own numbers, not one average.
        self.assertEqual(len({m["decodeTokensPerSecond"] for m in rows}), 4)
        self.assertGreater(min(m["firstTokenLatencyMS"] for m in rows), 0)
        # At most the first reply step: a step of the reply (1,000 / tok/s) was 519, 654, 447 and 491 ms on the busy host of this console.
        self.assertEqual([round(m["firstStepAtMostMS"]) for m in rows], [654, 888, 760, 564])

    def test_package_runs_that_do_not_match_are_refused(self):
        console = CONSOLE.read_text()
        with self.assertRaisesRegex(ValueError, "printed 3 runs"):
            list(cpu.litert_results(console.replace(cpu.RUN_MARK, "", 1)))
        # The engine's own counts are checked, not the ones asked for: a context that is too small cuts the answer.
        for old, new, seen in (('"last_decode_token_count": 256', '"last_decode_token_count": 56', "1024x56"),
                               ('"last_prefill_token_count": 1024', '"last_prefill_token_count": 128', "128x256")):
            with self.subTest(seen=seen):
                self.assertIn(old, console)
                (metrics, _), *_ = cpu.litert_results(console.replace(old, new))
                with self.assertRaisesRegex(ValueError, f"expected 1024x256, got {seen}"):
                    cpu.check_metrics(metrics, cpu.NATIVE)

    def test_a_chat_reply_is_timed_by_a_clock(self):
        """The first text by the runner's clock, and the engine's first step as at most what the prompt leaves of it."""
        run = dict(last_prefill_token_count=20, last_prefill_tokens_per_second=200.0, last_decode_token_count=128,
                   last_decode_tokens_per_second=50.0, time_to_first_token_in_second=0.12, first_token_in_second=0.13, first_text_in_second=0.18, reply="It runs here.",
                   prefill_turns=1, init_time_in_second=2.0)
        lines = lambda **more: "\n".join([cpu.RUN_MARK + json.dumps(dict(run, **more))] * cpu.RUNS)
        (metrics, reply), *_ = cpu.litert_results(lines())
        self.assertEqual((reply, metrics["firstTokenLatencyMS"], metrics["firstTextLatencyMS"], round(metrics["firstStepAtMostMS"], 6)),
                         ("It runs here.", 130, 180, 30))
        cpu.check_metrics(metrics, "short-chat")
        (metrics, _), *_ = cpu.litert_results(lines(first_token_in_second=0.09))   # before the engine's own prompt time: no bound
        self.assertNotIn("firstStepAtMostMS", metrics)
        self.assertEqual(metrics["prefillTurns"], 1)
        for wrong in (dict(first_token_in_second=0.2), dict(first_token_in_second=-1.0), dict(first_text_in_second=None)):
            with self.subTest(wrong=wrong), self.assertRaisesRegex(ValueError, "does not go with its first text"):
                list(cpu.litert_results(lines(**wrong)))
        for turns in (0, 2):   # the package's prompt speed is the last pass's
            with self.subTest(turns=turns), self.assertRaisesRegex(ValueError, rf"in {turns} prompt passes, not in 1.*\(20 tokens\)"):
                list(cpu.litert_results(lines(prefill_turns=turns)))

    def test_launch_on_another_backend_is_refused(self):
        console = CONSOLE.read_text()
        with self.assertRaisesRegex(ValueError, "signatures on LITERT_CL"):
            cpu.launch_checks(console.replace("(TfLiteXNNPackDelegate) node, yielding", "(LITERT_CL) node, yielding", 1))
        without = "\n".join(line for line in console.splitlines() if "with delegate (" not in line)
        with self.assertRaisesRegex(ValueError, "named no delegate"):
            cpu.launch_checks(without)
        with self.assertRaisesRegex(ValueError, "invalid decode"):
            cpu.launch_checks(console + "ERROR: invalid decode at step 3\n")

    def test_instrument_asks_for_a_reply(self):
        """--prompt: one engine, a new conversation for every run, the pieces of the thinking and of the answer in their order."""
        stand_in = '''
import dataclasses, enum, json
class LogSeverity(enum.Enum):
    VERBOSE = 0
def set_min_log_severity(level): pass
class SpeculativeDecodingMode(enum.Enum):
    OFF = 0
class SpeculativeDecodingConfig:
    def __init__(self, mode): self.mode = mode
class interfaces:
    @dataclasses.dataclass
    class CPU:
        thread_count: int
    @dataclasses.dataclass
    class ThinkingConfig:
        enable_thinking: bool
@dataclasses.dataclass
class Info:
    last_prefill_token_count: int
    init_time_in_second: float = 2.0
    init_to_first_token_time_in_second: float = 2.5
class Piece:
    def __init__(self, text, **channels): self.text, self.channels = text, channels
    def __str__(self): return self.text
class Library:
    def litert_lm_benchmark_info_delete(self, info): print("deleted", info)
class Conversation:
    _lib, _ptr = Library(), "it"
    def __init__(self, **options): print("conversation", json.dumps(options, default=lambda config: config.enable_thinking))
    def __enter__(self): return self
    def __exit__(self, *_): print("over")
    def send_message_stream(self, prompt):
        print("sent", prompt)
        yield from (Piece("", thought="Hm. "), Piece("On "), Piece("device."))
    def get_benchmark_info(self): return Info(20)
class Engine:
    def __init__(self, model, **options):
        options["backend"] = dataclasses.asdict(options["backend"])
        options["speculative_decoding_config"] = options["speculative_decoding_config"].mode.name
        print("asked", json.dumps([model, options]))
    def __enter__(self): return self
    def __exit__(self, *_): print("closed")
    def create_conversation(self, **options): return Conversation(**options)
class Benchmark(Engine):
    def _get_or_create_engine(self): pass
    def run(self): return Info(1024)
'''
        with tempfile.TemporaryDirectory() as temp:
            (Path(temp) / "litert_lm").mkdir()
            (Path(temp) / "litert_lm/__init__.py").write_text(stand_in)
            (Path(temp) / "litert_lm/_ffi.py").write_text("""
def create_checked(lib, name, *args): return " ".join([name, *args])
def get_checked(lib, name, kind, info): print(name, kind.__name__); return 1
""")
            ask = lambda *more: subprocess.run([sys.executable, str(cpu.INSTRUMENT), "--model", "m", "--cache-dir", "weights", "--threads", "4", "--context",
                                                "2048", "--prompt", "What is it?", "--decode", "128", "--runs", "2", *more],
                                               env=engines.engine_env(engines.LITERT, Path(temp)), capture_output=True, text=True)
            done = ask()
            for extra in ([], ["--native-prompt", "text"]):
                native = subprocess.run([sys.executable, str(cpu.INSTRUMENT), "--model", "m", "--cache-dir", "weights",
                                         "--threads", "4", "--context", "2048", "--prefill", "1024", "--decode", "256",
                                         "--runs", "1", *extra], env=engines.engine_env(engines.LITERT, Path(temp)), capture_output=True, text=True)
                self.assertEqual(native.returncode, 0, native.stderr)
                options = json.loads(native.stdout.splitlines()[0].removeprefix("asked "))[1]
                self.assertEqual((options["prefill_tokens"], options["decode_tokens"]), (1024, 256))
                self.assertEqual(options.get("prompt"), cpu.gen_task_prompts.native_text(1024) if extra else None)
            told = [ask("--thinking", word).stdout.splitlines()[1] for word in ("true", "false")]
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(told, [f'conversation {{"max_output_tokens": 128, "thinking_config": {word}}}' for word in ("true", "false")])
        lines = done.stdout.splitlines()
        self.assertEqual(json.loads(lines[0].removeprefix("asked ")), ["m", {
            "backend": {"thread_count": 4}, "max_num_tokens": 2048, "cache_dir": "weights", "speculative_decoding_config": "OFF",
            "enable_benchmark": True}])
        self.assertEqual(lines[1:6] + lines[-1:], [
            'conversation {"max_output_tokens": 128}', "sent What is it?", "litert_lm_benchmark_info_get_num_prefill_turns c_ulong",
            "deleted litert_lm_conversation_get_benchmark_info it", "over", "closed"])
        runs = [json.loads(line.removeprefix(cpu.RUN_MARK)) for line in lines if line.startswith(cpu.RUN_MARK)]
        self.assertEqual([(run["reply"], run["last_prefill_token_count"], run["prefill_turns"], run["first_text_in_second"] > 0) for run in runs],
                         [("Hm. On device.", 20, 1, True)] * 2)
        # half a second after the engine was ready, less what went by until the call
        self.assertTrue(all(0.4 < run["first_token_in_second"] <= 0.5 for run in runs), runs)

    def test_a_reply_that_repeats_itself_keeps_its_number(self):
        line = "On-device AI keeps the recording on the phone instead of a cloud server."
        rest = " It also works offline, keeps data private, and answers without a network round trip."
        items = " ".join(f"On-device AI keeps {what} on the phone instead of a cloud server." for what in (
            "the recording of a meeting", "every photo from the trip", "a message to the doctor", "heartbeat data at night",
            "that signed rental contract", "his diary with private thoughts", "our weekly shopping list", "new voice memos about work"))
        loop = "text-repetition-loop"
        self.assertEqual(cpu.parsers.text_integrity(" ".join([line] * 12))["status"], "PASS")   # which counts lines only
        self.assertTrue(stored_reply.alike(items))              # a healthy list whose items begin and end alike
        for text, flags, said in ((" ".join([line] * 12), [loop], "MARKED:reply-repeats-itself"),
                                  ("\n".join([line] * 12), [loop], "MARKED:reply-repeats-itself"),
                                  (items, [], "PASS"), (line + rest, [], "PASS"),
                                  ("", ["text-empty-or-degenerate", "text-off-task-screen"], "FAIL:text-empty-or-degenerate")):
            verdict = cpu.text_check(text)
            self.assertEqual((verdict["status"], verdict["flags"]), ("FAIL" if flags else "PASS", flags), text[:60])
            # and what the summary makes of such a record
            record = dict(task="short-chat", conditions=dict(textCheck=verdict), metrics={}, outputSample=text)
            self.assertEqual(stored_reply.verdict(build_summary.text_check_of(record), stored_reply.run_flags_of("x.jsonl", record)), said)

    def test_a_record_names_the_systems_build(self):
        with patch.object(run_linux_cpu, "machine", return_value=({"systemName": "Linux"}, {"cpuThreads": 8})), \
                patch.object(cpu.platform, "version", return_value="#1-Example"), \
                patch.object(cpu.platform, "freedesktop_os_release", side_effect=[{"PRETTY_NAME": "Example 1"}, OSError], create=True):
            for name in ("Example 1", None):
                self.assertEqual(cpu.machine(), (dict(systemName="Linux", systemBuild="#1-Example", systemDistribution=name), {"cpuThreads": 8}))


if __name__ == "__main__":
    unittest.main()

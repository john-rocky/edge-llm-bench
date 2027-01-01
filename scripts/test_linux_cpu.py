"""Offline release, launch, cell and per-iteration checks for the Linux CPU comparison arm."""
import contextlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tarfile
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zipfile

import compare_screen
import llama_server
import linux_engines as engines
import run_linux_cpu as cpu

CONSOLE = (engines.ROOT / "android/bench/testdata/litert-lm/"
           "linux-x86_64-v0.21.0-package-cpu-qwen3-0.6b-native-benchmark-1024x256.console.txt")


class LinuxTest(unittest.TestCase):
    def test_a_cache_replaced_between_launches(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory, previous = Path(tmp), {}
            cache, log = directory / "model.xnnpack_cache", directory / "run.log"
            log.write_text(f"XNNPack weight cache loaded from '{cache}'")
            cache.write_bytes(b"old")
            cpu.cpu_weights.Launch(directory, previous).finish(log, [])
            other = directory / "another"
            other.write_bytes(b"new")
            other.replace(cache)
            with self.assertRaisesRegex(ValueError, "CPU weight cache changed between launches"):
                cpu.cpu_weights.Launch(directory, previous).finish(log, [{"metrics": {}, "conditions": {}}])
            self.assertTrue(log.with_suffix(".jsonl.rejected").read_text())
            cpu.cpu_weights.Launch(directory, previous).finish(log, [])

    def test_disk_reserve_and_cleanup_after_the_last_copy_goes(self):
        weights = cpu.cpu_weights
        with tempfile.TemporaryDirectory() as tmp, patch.object(weights, "root", return_value=Path(tmp)):
            folder = weights.folder("v1", "wheel", "a" * 64)
            one, two = Path(tmp) / "one", Path(tmp) / "two"
            for model in (one, two):
                model.write_bytes(b"model")
                weights.remember(folder, model)
            cache = folder / "model.xnnpack_cache"
            cache.write_bytes(b"cache")
            other = folder / "other"
            other.touch()
            one.unlink()
            weights.prune()
            self.assertTrue(cache.exists())
            two.write_bytes(b"replacement")
            weights.prune()
            self.assertFalse(cache.exists())
            self.assertTrue(other.exists())
            with patch.object(weights.shutil, "disk_usage", return_value=SimpleNamespace(free=12)):
                weights.require_space(5, 7)
                with self.assertRaisesRegex(ValueError, "for downloads"):
                    weights.require_space(5, 7, (Path(tmp) / "hub", 1))
                with self.assertRaisesRegex(ValueError, "CPU weight cache"):
                    weights.require_space(6, 7)

    def test_disk_and_log_must_agree_before_a_start_counts(self):
        weights = cpu.cpu_weights
        with tempfile.TemporaryDirectory() as tmp, patch.object(weights, "root", return_value=Path(tmp)):
            folder = weights.folder("v1", "wheel", "a" * 64)
            self.assertEqual(len({folder, weights.folder("v1", "wheel", "b" * 64),
                                  weights.folder("v2", "wheel", "a" * 64), weights.folder("v1", "build", "a" * 64)}), 4)
            path = folder / "reader's a.xnnpack_cache"
            empty = weights.Launch(folder)
            (folder / "marker").touch()
            path.touch()
            loaded = f"VERBOSE: XNNPack weight cache loaded from '{path}'."
            self.assertEqual(empty.state(loaded), "absent")
            path.write_bytes(b"weights")
            self.assertEqual(empty.state(loaded), "built")
            again = weights.Launch(folder)
            self.assertEqual(again.state(loaded), "loaded")
            self.assertEqual(again.state("no evidence"), "absent")
            self.assertEqual(again.state(loaded.replace("a.xnnpack", "other.xnnpack")), "absent")
            self.assertEqual(again.state("LITERTLM_RUN {}\n" + loaded), "absent")
            for said in (" build for", ": written to"):
                self.assertEqual(again.state(loaded + "\nXNNPack weight cache" + said), "built")
            path.write_bytes(b"other weights")
            self.assertEqual(again.state(loaded), "built")
            log = folder / "x.log"
            log.write_text(loaded)
            runs = [dict(metrics={}, conditions={}) for _ in range(4)]
            with self.assertRaisesRegex(ValueError, "Not counted"):
                again.finish(log, runs)
            self.assertTrue(all(r["metrics"]["firstEver"] for r in runs))
            self.assertEqual(len(log.with_suffix(".jsonl.rejected").read_text().splitlines()), 4)
            path.unlink()
            self.assertEqual(again.state(loaded), "absent")

    def test_pins_name_a_recorded_linux_file(self):
        found = engines.releases()
        self.assertEqual(set(found), {engines.LLAMA, engines.LITERT})
        llama, litert = found[engines.LLAMA], found[engines.LITERT]
        self.assertEqual(llama["artifact"], f"llama-{llama['tag']}-bin-ubuntu-x64.tar.gz")
        self.assertTrue(litert["artifact"].startswith(f"litert_lm_api-{litert['tag'][1:]}-"))
        for asset in found.values():
            self.assertRegex(asset["artifact_sha256"], "^[0-9a-f]{64}$")
            self.assertTrue(asset["url"].endswith("/" + asset["artifact"]))
            self.assertIn(asset["tag"].lstrip("v"), asset["url"])
        for table, runtime in ((engines.LLAMA_LINUX, engines.LLAMA), (engines.LITERT_LINUX, engines.LITERT)):
            with self.subTest(runtime=runtime), patch.dict(table, clear=True):
                with self.assertRaisesRegex(ValueError, f"{runtime} .*no Linux x86-64 file in ops/linux-engines.json"):
                    engines.releases()

    def test_bad_release_digest(self):
        for asset in engines.releases().values():
            with self.subTest(asset=asset["artifact"]), tempfile.TemporaryDirectory() as temp:
                with patch.object(engines, "urlopen", return_value=io.BytesIO(b"wrong")) as get:
                    with self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
                        engines.download(asset, Path(temp))
                self.assertEqual(get.call_args.args[0], asset["url"])
                archive = Path(temp) / asset["tag"] / asset["artifact"]
                self.assertFalse(archive.exists())
                archive.write_bytes(b"corrupt")
                with self.assertRaisesRegex(ValueError, rf"^{re.escape(str(archive))} is damaged\. To load it again: \./bench setup$"):
                    engines.download(asset, Path(temp))

    def test_package_is_unpacked_and_its_version_read(self):
        asset = engines.releases()[engines.LITERT]
        with tempfile.TemporaryDirectory() as temp:
            wheel = Path(temp) / "package.whl"
            for version, tag in ((asset["tag"][1:], asset["tag"]), ("0.0.1", None)):
                with self.subTest(version=version):
                    with zipfile.ZipFile(wheel, "w") as archive:
                        archive.writestr("litert_lm/__init__.py", "")
                        archive.writestr(f"litert_lm_api-{version}.dist-info/METADATA",
                                         f"Metadata-Version: 2.4\nName: litert-lm-api\nVersion: {version}\n")
                    folder = Path(temp) / version
                    with patch.object(engines, "download", return_value=wheel), \
                            patch.object(engines.sys, "version_info", (3, 12)):
                        if tag is None:
                            with self.assertRaisesRegex(ValueError, "unexpected LiteRT-LM package version: 0.0.1"):
                                engines.install(engines.LITERT, asset, folder)
                            continue
                        package, reported = engines.install(engines.LITERT, asset, folder)
                    self.assertEqual(reported, tag)
                    self.assertTrue((package / "litert_lm/__init__.py").is_file())
            with patch.object(engines, "download", side_effect=AssertionError), \
                    patch.object(engines.sys, "version_info", (3, 10)):
                with self.assertRaisesRegex(ValueError, "Python 3.11 or newer"):
                    engines.install(engines.LITERT, asset, Path(temp))

    def install_llama(self, script):
        """engines.install with an archive whose llama-server is this shell script."""
        with tempfile.TemporaryDirectory() as temp:
            server = Path(temp) / "llama-b1" / "llama-server"
            server.parent.mkdir()
            server.write_text(f"#!/bin/sh\n{script}\n")
            server.chmod(0o755)
            archive = Path(temp) / "llama.tar.gz"
            with tarfile.open(archive, "w:gz") as packed:
                packed.add(server.parent, "llama-b1")
            (Path(temp) / "unpacked").mkdir()
            with patch.object(engines, "download", return_value=archive):
                return engines.install(engines.LLAMA, {"tag": "b1"}, Path(temp) / "unpacked")

    def test_a_python_without_the_filter_for_archives(self):
        unpack = tarfile.TarFile.extractall
        with patch.object(llama_server, "tarfile", SimpleNamespace(open=tarfile.open)), \
                patch.object(tarfile.TarFile, "extractall", lambda archive, path: unpack(archive, path)):
            self.assertEqual(self.install_llama("echo 'build 1, commit abc'")[1], "b1")

    NEEDS = ("llama.cpp needs the library {}, which this computer does not have: install the package that holds it{}, "
             "then run ./bench setup again.")

    def test_a_program_that_the_loader_does_not_start(self):
        """The loader's line, made up here -> what to type."""
        lacks = "llama-server: error while loading shared libraries: {}: cannot open shared object file: No such file or directory"
        too_old = "llama-server: /lib/x86_64-linux-gnu/libc.so.6: version `GLIBC_2.34' not found (required by llama-server)"
        for line, words in ((lacks.format("libgomp.so.1"), self.NEEDS.format("libgomp.so.1", " (Ubuntu, Debian: sudo apt install libgomp1)")),
                            (lacks.format("libother.so.3"), self.NEEDS.format("libother.so.3", "")),
                            (too_old, f"llama.cpp b1 does not start on this system: {too_old}")):
            with self.subTest(line):
                with self.assertRaises(ValueError) as stopped:
                    self.install_llama(f"cat >&2 <<'END'\n{line}\nEND\nexit 127")
                self.assertEqual(str(stopped.exception), words)

    def test_a_missing_library_stops_before_the_download(self):
        line = "ERROR: ld.so: object 'libgomp.so.1' from LD_PRELOAD cannot be preloaded (cannot open shared object file): ignored.\n"
        for runtime, stops in ((engines.LLAMA, True), (engines.LITERT, False)):
            with self.subTest(runtime), patch.object(engines, "LITERT_PYTHON", (3, 9)), patch.object(engines, "missing", return_value=[]), \
                    patch.object(engines, "damaged", return_value=None), patch.object(engines, "install"), \
                    patch.object(engines, "download") as download, \
                    patch.object(engines.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, None, line)):
                if stops:
                    with self.assertRaises(ValueError) as stopped:
                        engines.fetch([runtime], "./bench setup")
                    self.assertEqual(str(stopped.exception), self.NEEDS.format("libgomp.so.1", " (Ubuntu, Debian: sudo apt install libgomp1)"))
                else:
                    engines.fetch([runtime], "./bench setup")
                self.assertEqual(download.called, not stops)

    @unittest.skipUnless(sys.platform.startswith("linux"), "asks the loader of Linux")
    def test_the_loader_of_this_system_is_asked(self):
        with patch.object(engines, "LIBRARIES", {"libc.so.6": "libc6"}):
            engines.require_libraries("./bench setup")
        with patch.object(engines, "LIBRARIES", {"libc.so.6": "libc6", "libnot-there.so.9": "libnot-there9"}), \
                self.assertRaises(ValueError) as stopped:
            engines.require_libraries("./bench setup")
        self.assertEqual(str(stopped.exception), self.NEEDS.format("libnot-there.so.9", " (Ubuntu, Debian: sudo apt install libnot-there9)"))

    def test_engine_env_ignores_shell_overrides(self):
        shell = {"PYTHONPATH": "/other", "PYTHONHOME": "/other", "LD_PRELOAD": "x.so", "GGML_N": "1", "OMP_THREAD_LIMIT": "1",
                 "GOMP_SPINCOUNT": "0", "KMP_AFFINITY": "none", "HOME": "/h"}
        with patch.dict(engines.os.environ, shell, clear=True):
            self.assertEqual(engines.engine_env(engines.LITERT, Path("/p")), {
                "HOME": "/h", "PYTHONPATH": "/p", "PYTHONNOUSERSITE": "1", "PYTHONDONTWRITEBYTECODE": "1"})
            self.assertEqual(engines.engine_env(engines.LLAMA, Path("/b/llama-server")),
                             {"HOME": "/h", "LD_LIBRARY_PATH": "/b"})

    beside = 0.5    # the cores of other programs from which on the report's rule holds a number back, in these tests

    def gate(self, looks, max_wait=3600, now=False, cores=8, first=True, patience=300):
        """cpu.gate() on [(one-minute load, busy cores)], one per look -> its record, the printed lines, the seconds it took.
        The clock moves only while it looks."""
        looks, clock = iter(looks), [0]
        current = []

        def busy(seconds):
            current[:] = next(looks)
            clock[0] += seconds
            return current[1], [("cc1plus", current[1] - 0.6), ("bash", 0.6), ("top", 0.04)]

        printed = io.StringIO()
        with patch.object(cpu.os, "getloadavg", side_effect=lambda: (current[0], 0, 0)), \
                patch.object(cpu, "order_line", return_value=self.beside), patch.object(cpu, "busy_cores", side_effect=busy), patch.object(cpu.os, "cpu_count", return_value=24), \
                patch.object(cpu.time, "monotonic", side_effect=lambda: clock[0]), contextlib.redirect_stdout(printed):
            launch = cpu.gate(max_wait, now, cores, first, patience)
        return launch, printed.getvalue().splitlines(), clock[0]

    def test_gate_waits_until_quiet(self):
        launch, printed, waited = self.gate([(2.1, 0.3), (1, 0.9), (2, 0.4)])
        self.assertEqual((launch["loadAverage"], launch["quietHost"], waited), ((2, 0, 0), True, 21))
        self.assertEqual(printed[-1], compare_screen.QUIET)
        # nothing was waited for: nothing is said
        launch, printed, waited = self.gate([(0.4, 0.3)])
        self.assertEqual((launch["quietHost"], waited, len(printed)), (True, 1, 1))
        self.assertRegex(printed[0], "^load average ")
        # What is quiet goes by the cores: a load of 2 is half of a small laptop.
        for cores, load, busy in ((4, 2, 0.1), (4, 0.5, 0.5)):
            self.assertFalse(self.gate([(load, busy)], now=True, cores=cores)[0]["quietHost"])
        self.assertTrue(self.gate([(1, 0.4)], cores=4)[0]["quietHost"])
        # Behind another start its load says nothing: ten seconds of the other programs do.
        launch, _, waited = self.gate([(7.5, 0.2)], first=False)
        self.assertEqual((launch["quietHost"], waited), (True, 10))
        self.assertFalse(self.gate([(7.5, 0.9)], first=False, now=True)[0]["quietHost"])

    def test_the_waiting_line_moves(self):
        """Once a minute: the load of that minute, the programs behind it, how long it has waited, when it gives up."""
        _, printed, waited = self.gate([(20 + look, 23) for look in range(14)] + [(3.5, 0.4)] * 6 + [(1, 0.3)])
        said = [line for line in printed if compare_screen.WAITING.match(line)]
        self.assertEqual(waited, 201)
        self.assertEqual(len(said), 4)
        self.assertRegex(said[0], r"machine: its load is 20\.0, 23\.0 of its 24 processor threads are busy \(another app 22\.4, bash "
                                  r"0\.6\)\. Quiet is a load of 2 and 0\.8 busy threads at most\. Which programs they are: other-programs\.local\.txt in the run's folder\. It waits until \d\d:\d\d at most\. To measure at once, stop with Ctrl-C and add --now: the numbers are then marked as no result\.$")
        for line, load, minute in zip(said[1:3], (26, 32), (1, 2)):
            self.assertRegex(line, rf"its load is {load}\.0, .* Waited {minute} of 60 minutes; it gives up at \d\d:\d\d\.$")
        self.assertRegex(said[3], r"machine: its load is 3\.5, it is still falling, and no program uses much of the processor now\. "
                                  r"Quiet is .* Waited 3 of 60 minutes; ")
        _, printed, _ = self.gate([(9, 3), (9, 0.1)], first=False)
        self.assertRegex(printed[1], r"machine: 3\.0 of its 24 .* busy \(another app 2\.4, bash 0\.6\)\. Quiet is 0\.8 busy threads at most\. Which programs they are: other-programs\.local\.txt in the run's folder\. It ")

    def test_gate_gives_up_on_a_busy_host(self):
        with self.assertRaisesRegex(ValueError, r"^the machine stayed busy for 1 minute: its load is 9\.0, .*\(another app 8\.4, "):
            self.gate([(9, 9)] * 10, max_wait=60)

    def test_now_measures_a_busy_host_and_its_record_says_so(self):
        launch, printed, waited = self.gate([(9, 9)], now=True)
        self.assertEqual((launch["quietHost"], launch["loadAverage"], waited), (False, (9, 0, 0), 1))
        self.assertRegex(printed[-1], r"^busy machine, measured at once: its load is 9\.0, ")
        self.assertTrue(self.gate([(1, 0.5)], now=True)[0]["quietHost"])

    def test_other_programs_that_only_cost_the_order(self):
        """A browser on more than the report's limit for an order, and on less than a tenth of eight cores: the start waits a while for less,
        then it runs and counts."""
        for beside, share in ((0.5, 0.6), (0.7, 0.75)):
            with self.subTest(beside), patch.object(self, "beside", beside):
                launch, printed, waited = self.gate([(1, share)] * 40)
                self.assertEqual((launch["quietHost"], waited, cpu.why_busy([launch, {}, {}, {}])), (True, 301, ""))
                said = [line for line in printed if not line.startswith("load average ")]
                self.assertRegex(said[0], rf"^waiting for a quiet machine: other programs take {share:.1f} processor threads \(.*bash 0\.6\)\. "
                                          rf"From {beside} on the report may not say which engine is faster\. It waits 5 minutes for less, then ")
                self.assertRegex(said[-1], "^quiet enough for a speed: other programs take ")
                self.assertEqual([re.sub("^.* faster\\. ", "", line) for line in said[:-1]],
                                 ["It waits 5 minutes for less, then it measures all the same."] +
                                 [f"Waited {minute} of 5 minutes; then it measures all the same." for minute in (1, 2, 3, 4)])
                self.assertEqual(self.gate([(1, share)] * 9, first=False, patience=30)[2], 30)
                launch, printed, waited = self.gate([(1, share)], patience=0)     # a start that gives no order
                self.assertEqual((launch["quietHost"], waited, len(printed)), (True, 1, 1))
                self.assertEqual(self.gate([(1, share)], now=True)[2], 1)
                said = [line for line in self.gate([(9, 7)] * 9 + [(1, share)] * 30)[1] if not line.startswith("load average ")]
                self.assertRegex(said[0], r"its load is 9\.0, .* It waits until \d\d:\d\d at most\. To measure at once, stop with Ctrl-C and add --now: the numbers are then marked as no result\.$")     # busy first, then this
                self.assertRegex(said[2], r"other programs take .* Waited 2 of 5 minutes; then it measures all the same\.$")
                self.assertRegex(said[-1], "^quiet enough for a speed: ")
                launch, printed, waited = self.gate([(1, share), (1, share), (1, beside - 0.1)])
                self.assertEqual((launch["quietHost"], waited, printed[-1]), (True, 21, compare_screen.QUIET))

    def test_the_log_names_no_program_of_a_person(self):
        """What is printed goes into compare.log, beside the records. The exact name goes into a file that git ignores."""
        names = cpu.program_names
        with tempfile.TemporaryDirectory() as folder, patch.object(names, "_log", None):
            names.log_beside(folder)
            _, printed, _ = self.gate([(1, 0.79)] * 40)
            said = [line for line in printed if not line.startswith("load average ")]
            self.assertEqual([line.split(":")[0] for line in said], ["waiting for a quiet machine"] * 5 + ["quiet enough for a speed"])
            for line in said:
                self.assertIn("other programs take 0.8 processor threads (another app 0.2, bash 0.6). ", line)
            self.assertNotIn("cc1plus", "".join(printed))
            self.assertEqual((Path(folder) / names.LOCAL_LOG).read_text().count("cc1plus"), len(said))

    def test_the_guide_names_the_report_s_limit(self):
        words = {0.5: "half a core", 1: "one core"}[cpu.order_line()]
        guide = " ".join((Path(cpu.matrix.REPO) / "docs/compare.md").read_text().split())
        self.assertIn(f"With other programs on {words} or more, the speeds stand", guide)
        self.assertIn(f"waits up to {compare_screen.pause(cpu.FOR_AN_ORDER[0])} for less than {words}, and each later one up to "
                      f"{compare_screen.pause(cpu.FOR_AN_ORDER[1])}.", guide)

    def test_other_programs_on_the_engines_cores(self):
        """Two cores with two threads each, of a processor with more. What the engine used itself is not another program's."""
        with tempfile.TemporaryDirectory() as temp:
            top, clock = Path(temp), [0]
            for number, beside in ((0, "0-1"), (2, "2,3")):
                (top / f"cpu{number}/topology").mkdir(parents=True)
                (top / f"cpu{number}/topology/thread_siblings_list").write_text(beside + "\n")
            (top / "77").mkdir()

            def write(first, third, elsewhere, own):
                (top / "stat").write_text(f"cpu  9 9 9 9 9 9 9 9 0 0\ncpu0 {first} 0 0 900 0 0 0 0 0 0\ncpu1 0 0 0 900 0 0 0 0 0 0\n"
                                          f"cpu2 0 0 0 900 0 0 0 0 0 0\ncpu3 0 0 {third} 900 0 0 0 0 0 0\ncpu4 {elsewhere} 0 0 0 0 0 0 0 0 0\n")
                (top / "77/stat").write_text(f"77 (llama (x) server) S 1 1 1 0 -1 0 0 0 0 0 {own} 0 0 0 20 0 1 0 1 1 1\n")

            with patch.object(cpu, "PROC", top), patch.object(cpu, "CPUS", top), patch.object(cpu.os, "sysconf", return_value=100), \
                    patch.object(cpu.time, "monotonic", side_effect=lambda: clock[0]):
                write(0, 0, 0, 0)
                others = cpu.Others("0,2", 77)
                for seconds, state, share in ((10, (1000, 0, 5000, 1000), 0), (20, (2000, 400, 9000, 2000), 20), (30, (2100, 400, 9000, 2200), 0)):
                    clock[0] = seconds
                    write(*state)
                    self.assertEqual(others.run(), {"runSeconds": 10, "othersCpuPercent": share})
        run = {"quietHost": True, "loadAverage": [1, 1, 1], "othersCpuPercent": 0}
        self.assertEqual(cpu.why_busy([dict(run, othersCpuPercent=90), run, dict(run, othersCpuPercent=10)]), "")
        self.assertEqual(cpu.why_busy([dict(run, quietHost=False, busyCoresBeforeLaunch=3), run, dict(run, othersCpuPercent=10.4), run]),
                         "before it started (load 1.0, 3.0 busy threads) and while it ran (other programs took 10.4 % of the engine's cores)")

    @unittest.skipUnless(sys.platform == "linux", "reads /proc")
    def test_the_memory_of_an_engine_while_it_runs(self):
        """A real process that takes 200 MB when it is told to: each run keeps its own reads, laid over its parts."""
        code = ("import sys; print(0, flush=True); sys.stdin.readline(); data = bytearray(b'x') * (200 << 20); print(1, flush=True); "
                "sys.stdin.readline(); print(2, flush=True); sys.stdin.readline()")
        engine = subprocess.Popen([sys.executable, "-c", code], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)

        def go_on():
            engine.stdin.write("\n")
            engine.stdin.flush()

        def read_twice():
            """Two more reads: the second began after this call."""
            count, end = len(memory.reads) + 2, time.monotonic() + 60
            while len(memory.reads) < count and time.monotonic() < end:
                time.sleep(0.01)
        engine.stdout.readline()
        with patch.object(cpu.Memory, "EVERY", 0.05):
            memory = cpu.Memory(engine.pid)
            metrics = dict(promptTokenCount=10, promptTokensPerSecond=200, generatedTokenCount=10, decodeTokensPerSecond=100)
            read_twice()
            go_on()
            engine.stdout.readline()
            read_twice()
            first = memory.of_run(metrics)
            go_on()
            engine.stdout.readline()
            read_twice()
            second = memory.of_run(metrics)
            go_on()
            engine.wait()
            memory.join(60)
        engine.stdin.close()
        engine.stdout.close()
        self.assertFalse(memory.is_alive(), "it ends with the engine")
        self.assertEqual([part for part, *_ in first["parts"]], ["load", "prompt", "reply"])
        self.assertEqual([part for part, *_ in second["parts"]], ["prompt", "reply"], "the second run loads nothing")
        self.assertEqual(second["parts"][0][1], first["parts"][-1][2], "one run begins where the other ended")
        self.assertAlmostEqual(first["parts"][-1][2] - first["parts"][-1][1], 0.1, delta=0.011)
        self.assertLess(first["reads"][0][1], 100)
        self.assertGreater(first["reads"][-1][1], 200)
        self.assertGreater(second["reads"][0][0], first["reads"][-1][0], "no read stands in two records")
        self.assertTrue(all(now <= top + 0.2 for _, now, top in first["reads"] + second["reads"]))
        json.dumps(first, allow_nan=False)

    def test_a_run_without_counts_keeps_its_reads(self):
        """check_metrics refuses such a run in its own words; the memory does not come before it with another error."""
        memory = cpu.Memory(os.getpid())
        self.addCleanup(memory.ended.set)
        for metrics in ({}, dict(promptTokenCount=1, promptTokensPerSecond=0, generatedTokenCount=1, decodeTokensPerSecond=1),
                        dict(promptTokenCount=1, promptTokensPerSecond=None, generatedTokenCount=1, decodeTokensPerSecond=1),
                        dict(promptTokenCount=1, promptTokensPerSecond=1, generatedTokenCount=1, decodeTokensPerSecond=float("nan"))):
            self.assertEqual(memory.of_run(metrics)["parts"], [])

    def test_an_engine_that_is_not_steady_within_its_starts(self):
        """No run comes after the last one, so it shows whether the numbers still climb. Where the last runs say the same as the
        numbers about who is ahead, the order stands."""
        def start(*speeds):
            runs = {run: {"prompt_tokens": "1024", "prefill_tps": "500", "decode_tps": str(speed), "ttft_ms": "2060", "text_check": "", "run_flags": ""}
                    for run, speed in enumerate(speeds, 1)}
            with patch.object(cpu.compare_starts.render_leaderboard, "run_ended_flags", return_value=[]):
                return cpu.Start(("llama.cpp", "m", cpu.NATIVE), 1, False, 1, runs, cpu.compare_starts.start_row(runs), "")

        for speeds, word in (((12, 18, 24, 30), "faster"), ((30, 28, 24, 20), "slower"), ((12, 30, 12, 12), "slower"),
                             ((12, 30, 29, 30.5), None)):
            words = word and f"llama.cpp still gets {word} from run to run at writing the answer, in each of its starts"
            for starts, rival, said in (([start(*speeds)] * 3, speeds[-1], words), ([start(*speeds)] * 3, 5, None),
                                        ([start(*speeds)] * 3, 90, None),
                                        ([start(*speeds), start(30, 30, 30, 30), start(*speeds)], speeds[-1], None)):
                side, other = (cpu.compare_starts.Side(name, [one.row for one in ran], "", {}, True, [], launches=[one.runs for one in ran])
                               for name, ran in (("llama.cpp", starts), ("litert-lm", [start(*[rival] * 4)] * 3)))
                self.assertEqual(cpu.compare_starts.unsteady(side, other), said)
                self.assertEqual(cpu.compare_starts.unsteady(other, side), said)

    def test_the_programs_behind_the_load(self):
        """From /proc: the time that each program got while it looked, added up by name."""
        with tempfile.TemporaryDirectory() as temp:
            def write(ticks, busy):
                (Path(temp) / "stat").write_text(f"cpu  {busy} 0 0 500 0 0 0 0 0 0\n")
                for pid, (name, used) in ticks.items():
                    (Path(temp) / str(pid)).mkdir(exist_ok=True)
                    (Path(temp) / str(pid) / "stat").write_text(
                        f"{pid} ({name}) R 1 1 1 0 -1 0 0 0 0 0 {used} 10 0 0 20 0 1 0 1 1 1\n")

            write({1: ("init", 5), 2: ("a (b) c", 100), 3: ("a (b) c", 7000)}, 1000)
            clock = [0]

            def sleep(seconds):
                clock[0] += seconds
                write({1: ("init", 5), 2: ("a (b) c", 200), 3: ("a (b) c", 7050), 4: ("new", 900)}, 1160)

            with patch.object(cpu, "PROC", Path(temp)), patch.object(cpu.time, "sleep", side_effect=sleep), \
                    patch.object(cpu.time, "monotonic", side_effect=lambda: clock[0]), \
                    patch.object(cpu.os, "sysconf", return_value=100):
                busy, programs = cpu.busy_cores(1)
        self.assertEqual((busy, programs[0]), (1.6, ("a (b) c", 1.5)))

    def test_a_rough_time(self):
        files = [{"runtime": engines.LITERT, "bytes": 343_490_560}, {"runtime": engines.LLAMA, "bytes": 428_970_080}]
        tasks = [cpu.TEXT, cpu.NATIVE, cpu.NATIVE]
        starts = cpu.plan_starts(tasks, 3)
        self.assertEqual(starts, [(0, 1), (1, 1), (2, 1), (2, 2), (1, 2), (1, 3), (2, 3)])
        self.assertEqual(cpu.plan_starts(tasks, 1), [(0, 1), (1, 1), (2, 1)])
        # Rounds that a busy machine spoiled come again at the end, with both engines and in their own order.
        busy = []
        ran = [busy.append((place, number)) or (place, number, again) if (place, number) in ((0, 1), (1, 2)) else (place, number, again)
               for place, number, again in cpu.turns(starts, tasks, busy)]
        self.assertEqual(ran[7:], [(0, 1, True), (2, 2, True), (1, 2, True)])
        runtimes = [(engines.LLAMA, engines.LITERT, engines.LLAMA)[place] for place, _ in starts]
        times = [cpu.usual_seconds(files, runtimes, threads) for threads in (16, 8, 2)]
        self.assertEqual(times, sorted(times))
        self.assertTrue(240 < times[1] < 600, times)
        self.assertGreater(cpu.usual_seconds([dict(file, bytes=20 * file["bytes"]) for file in files], runtimes, 8), 1200)

    def test_machine_uses_one_socket_and_excludes_siblings(self):
        topology = {1: (1, 0), 2: (0, 1), 4: (0, 2), 8: (0, 1)}

        def read(path):
            if path.name == "cpuinfo":
                return "model name : A CPU"
            package, core = topology[int(path.parents[1].name[3:])]
            return str(package if path.name == "physical_package_id" else core)

        with patch.object(cpu.platform, "system", return_value="Linux"), \
                patch.object(cpu.platform, "machine", return_value="x86_64"), \
                patch.object(cpu.os, "sched_getaffinity", create=True, return_value=set(topology)), \
                patch.object(Path, "read_text", read), patch.object(cpu, "core_limit", side_effect=(None, 2.0, 1.5)):
            device, conditions = cpu.machine()
            self.assertEqual(cpu.machine(), (device, conditions))  # the time of two cores is enough for two threads
            with self.assertRaisesRegex(ValueError, r"^this container or service may use the time of 1\.5 cores, and the engines would "
                                                    r"start 2 threads, .* docker run --cpuset-cpus=0-0$"):
                cpu.machine()
        self.assertEqual(device["physicalCores"], 3)
        self.assertEqual(conditions["cpusAllowedList"], "2,4")
        self.assertEqual(conditions["cpuThreads"], 2)

    def test_the_limit_of_a_container(self):
        """Control groups, version 2 and 1: the smallest limit from the program's own group up to the top."""
        with tempfile.TemporaryDirectory() as temp, patch.object(cpu, "PROC", Path(temp) / "proc"), \
                patch.object(cpu, "CGROUPS", Path(temp) / "cgroup"):
            def write(name, text):
                (Path(temp) / name).parent.mkdir(parents=True, exist_ok=True)
                (Path(temp) / name).write_text(text)

            write("proc/self/cgroup", "0::/user.slice/one.scope\n")
            self.assertIsNone(cpu.core_limit())
            write("cgroup/user.slice/one.scope/cpu.max", "max 100000\n")
            self.assertIsNone(cpu.core_limit())
            write("cgroup/user.slice/cpu.max", "250000 100000\n")
            self.assertEqual(cpu.core_limit(), 2.5)
            write("cgroup/user.slice/one.scope/cpu.max", "400000 100000\n")
            self.assertEqual(cpu.core_limit(), 2.5)
            # A container sees its own group as the top one.
            write("proc/self/cgroup", "0::/\n")
            write("cgroup/cpu.max", "200000 100000\n")
            self.assertEqual(cpu.core_limit(), 2)
            # Version 1: the path is the host's, and only the container's own folder is there.
            write("proc/self/cgroup", "5:memory:/docker/abc\n4:cpu,cpuacct:/docker/abc\n")
            self.assertIsNone(cpu.core_limit())
            write("cgroup/cpu/cpu.cfs_period_us", "100000\n")
            write("cgroup/cpu/cpu.cfs_quota_us", "-1\n")
            self.assertIsNone(cpu.core_limit())
            write("cgroup/cpu/cpu.cfs_quota_us", "150000\n")
            self.assertEqual(cpu.core_limit(), 1.5)

    def test_cells_are_only_this_arms(self):
        good = "linux-cpu llama.cpp org/m long-context-1024-gen256 runs=4 context-tokens=2048 local=1\n"
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "compare.cells"
            path.write_text("# plan\n" + good)
            (row,) = cpu.read_cells(path)
            self.assertEqual(row[:4], ("linux-cpu", "llama.cpp", "org/m", "long-context-1024-gen256"))
            for bad in ("mac llama.cpp org/m long-context-1024-gen256 runs=4 context-tokens=2048",
                        "linux-cpu mlx-swift org/m long-context-1024-gen256 runs=4 context-tokens=2048",
                        "linux-cpu llama.cpp org/m short-chat runs=4 context-tokens=2048",
                        "linux-cpu litert-lm org/m long-context-1024-gen256 runs=4 context-tokens=2048",
                        "linux-cpu llama.cpp org/m long-context-1024-gen256 runs=3 context-tokens=2048",
                        "linux-cpu llama.cpp org/m long-context-1024-gen256 runs=4 context-tokens=1280",
                        "linux-cpu llama.cpp org/m long-context-1024-gen256 runs=4 context-tokens=long",
                        "linux-cpu llama.cpp org/m long-context-1024-gen256 runs=4 context-tokens=2048 anchor=1"):
                with self.subTest(bad=bad):
                    path.write_text(bad + "\n")
                    with self.assertRaisesRegex(ValueError, "compare.cells:1"):
                        cpu.read_cells(path)
            # The benchmark takes the length that LiteRT-LM's file is made for, the same for both engines.
            native = "linux-cpu {} org/m native-benchmark-1024x256 runs=4 context-tokens={}\n"
            path.write_text(good + native.format("llama.cpp", 4096) + native.format("litert-lm", 4096))
            self.assertEqual([row[-1]["context-tokens"] for row in cpu.read_cells(path)], ["2048", "4096", "4096"])
            path.write_text(good + native.format("llama.cpp", 2048) + native.format("litert-lm", 4096))
            with self.assertRaisesRegex(ValueError, "more than one context length"):
                cpu.read_cells(path)
            path.write_text(good + native.format("llama.cpp", 1279))
            with self.assertRaisesRegex(ValueError, "compare.cells:2"):
                cpu.read_cells(path)

    def test_no_answer_in_time(self):
        """llama.cpp under a heavy load: the reason in words, and the server is ended."""
        with tempfile.TemporaryDirectory() as temp, patch.object(cpu, "Others"), patch.object(cpu, "Popen") as launch, \
                patch.object(cpu, "request", side_effect=[True, {"default_generation_settings": {"n_ctx": 2048}}, cpu.socket.timeout("timed out")]):
            launch.return_value.poll.return_value = None
            runs = cpu.llama_runs(["llama-server"], {}, cpu.NATIVE, None, Path(temp) / "log", dict, "0")
            with self.assertRaisesRegex(ValueError, "^llama.cpp gave no answer in 10 minutes: this machine is too slow for the file, or other "
                                                    "programs keep it busy$"):
                next(runs)
            launch.return_value.terminate.assert_called_once()

    def test_incomplete_cached_or_off_target(self):
        for response in ({"timings": {"cache_n": 200}}, {"truncated": True, "timings": {}}):
            with self.assertRaises(ValueError):
                cpu.llama_result(cpu.TEXT, response)
        # What llama-server b13368 says of 1,024 tokens in and 256 out in a context of 1,280: whole. With a token less it is not.
        for n, whole in ((256, True), (255, False)):
            timings = {"prompt_n": 1024, "predicted_n": n, "prompt_per_second": 300, "predicted_per_second": 30}
            with contextlib.nullcontext() if whole else self.assertRaisesRegex(ValueError, "truncated"):
                metrics, _ = cpu.llama_result(cpu.NATIVE, {"truncated": True, "stop_type": "limit", "timings": timings})
                self.assertEqual(metrics["generatedTokenCount"], n)
        for p, d, rate in ((1023, 256, 200), (1024, 255, 200), (1024, 256, float("nan"))):
            with self.assertRaises(ValueError):
                cpu.check_metrics(dict(promptTokenCount=p, generatedTokenCount=d,
                                       promptTokensPerSecond=rate, decodeTokensPerSecond=30), cpu.NATIVE)

    def test_a_text_record_says_why_its_reply_ended(self):
        timings = {"prompt_n": 1100, "predicted_n": 40, "prompt_per_second": 300, "predicted_per_second": 30}
        for said, kept in (("stop", {"stopReason": "stop"}), ("length", {"stopReason": "length"}), (None, {})):
            answer = {"timings": timings, "choices": [{"finish_reason": said, "message": {"content": "- Works without a network"}}]}
            self.assertEqual(cpu.llama_result(cpu.TEXT, answer), (dict(promptTokenCount=1100, generatedTokenCount=40, promptTokensPerSecond=300,
                                                                       decodeTokensPerSecond=30, **kept), "- Works without a network"))

    def test_package_console(self):
        console = CONSOLE.read_text()
        found = cpu.launch_checks(console)
        self.assertEqual(found["ynnpackRequested"], "default")
        self.assertEqual(found["cpuLibraries"]["decode"], {"XNNPACK": [1242, 1306]})
        self.assertEqual((found["contextTokens"], found["contextRead"]), (2048, False))  # this log has no such line
        line = "INFO: [magic_number_utils.cc:124]   config[0]: magic_number=32771, target_number={}, signature_prefix=null\n"
        self.assertTrue(cpu.launch_checks(line.format(2048) + console)["contextRead"])
        self.assertEqual(cpu.launch_checks(line.format(4096) + console)["contextTokens"], 4096)
        # A file that is made for the length asked for has none in the log; what the log says goes before what the file says.
        self.assertEqual(cpu.made_context(console, 4096, 4096), (4096, "model file"))
        self.assertEqual(cpu.made_context(console, 2048, 4096), (None, None))
        self.assertEqual(cpu.made_context(line.format(2048) + console, 4096, 4096), (2048, "log"))
        # YNNPACK first, and XNNPACK of what it left: 9 of 400 operations is not what the engine can do.
        both = ("VERBOSE: Replacing 1921 out of 2091 node(s) with delegate (YNNPackDelegate) node, yielding 284 partitions for subgraph 2 "
                "(decode).\nVERBOSE: Replacing 113 out of 312 node(s) with delegate (TfLiteXNNPackDelegate) node, yielding 226 partitions "
                "for subgraph 2 (decode).\nVERBOSE: Replacing 3 out of 9 node(s) with delegate (TfLiteXNNPackDelegate) node, yielding 3 "
                "partitions for subgraph 283 (odml.cache_update.impl_56).\nVERBOSE: Replacing 1 out of 4 node(s) with delegate "
                "(TfLiteXNNPackDelegate) node, yielding 2 partitions for subgraph 0 (decode_embedder).\n")  # helpers, from real logs
        self.assertEqual(cpu.launch_checks(both)["cpuLibraries"], {"decode": {"YNNPACK": [1921, 2091], "XNNPACK": [113, 312]}})
        again = "VERBOSE: Replacing {} node(s) with delegate (YNNPackDelegate) node, yielding 3 partitions for subgraph 0 (prefill_128).\n"
        self.assertEqual(cpu.launch_checks(again.format("1349 out of 1385") + again.format("1 out of 62") * 18)["cpuLibraries"],
                         {"prefill_128": {"YNNPACK": [1367, 1385]}})  # Qwen3.5-0.8B's log
        self.assertEqual(cpu.launch_checks(again.format("940 out of 1044") + again.format("1104 out of 1256"))["cpuLibraries"],
                         {"prefill_128": {"YNNPACK": [1104, 1256]}})  # MiniCPM5-1B's
        with self.assertRaisesRegex(ValueError, "CPU library took 1242 of the 9306 operations of decode"):
            cpu.launch_checks(console.replace("1242 out of 1306", "1242 out of 9306"))
        rows = list(cpu.litert_results(console))
        self.assertEqual(len(rows), 4)
        for metrics in rows:
            cpu.check_metrics(metrics, cpu.NATIVE)
        # Each run carries its own numbers, not one average.
        self.assertEqual(len({m["decodeTokensPerSecond"] for m in rows}), 4)
        self.assertGreater(min(m["firstTokenLatencyMS"] for m in rows), 0)

    def test_speeds_against_the_clock(self):
        """1,024 tokens in 2 s and 256 in 4 s, in a run of 6.1 s. An engine with twice its real speed is refused, and one with
        half of it."""
        def run(prompt=1.0, answer=1.0):
            cpu.compare_starts.check_clock(dict(promptTokenCount=1024, promptTokensPerSecond=512 * prompt, generatedTokenCount=256,
                                                decodeTokensPerSecond=64 * answer), 6.1)
        for times in ((1, 1), (1.1, 1.1), (0.8, 0.8)):
            run(*times)
        for times in ((2, 2), (4, 4), (1, 2), (2, 1), (0.5, 0.5), (1000, 1000)):
            with self.subTest(times), self.assertRaisesRegex(ValueError, r"for the answer, and the run took 6\.100 s"):
                run(*times)

    def test_the_first_token_at_most(self):
        """The engine opened in 2 s and counts from there. The third run began 10 s after the opening, read its prompt in 0.5 s and had
        its first token 0.52 s after its start. A package without that counter gives no bound."""
        console = CONSOLE.read_text()
        row = {"init_time_in_second": 2.0, "time_to_first_token_in_second": 0.51, "last_prefill_token_count": 1024,
               "last_prefill_tokens_per_second": 2048.0, "last_decode_token_count": 256, "last_decode_tokens_per_second": 100.0}
        for more, bound in (({"init_to_first_token_time_in_second": 12.52, "after_open_in_second": 10.0}, 20.0),
                            ({"init_to_first_token_time_in_second": 0.0, "after_open_in_second": 10.0}, None),
                            ({"init_to_first_token_time_in_second": 12.52}, None)):
            with self.subTest(more):
                *_, last = cpu.litert_results("\n".join(cpu.RUN_MARK + json.dumps({**row, **more}) for _ in range(cpu.RUNS)))
                self.assertEqual(last.get("firstStepAtMostMS") and round(last["firstStepAtMostMS"], 6), bound)
        self.assertNotIn("firstStepAtMostMS", next(cpu.litert_results(console)))   # a record made before the instrument kept the clock

    def test_package_runs_that_do_not_match_are_refused(self):
        console = CONSOLE.read_text()
        with self.assertRaisesRegex(ValueError, "printed 3 runs"):
            list(cpu.litert_results(console.replace(cpu.RUN_MARK, "", 1)))
        # The engine's own counts are checked, not the ones asked for: a context that is too small cuts the answer.
        for old, new, seen in (('"last_decode_token_count": 256', '"last_decode_token_count": 56', "1024x56"),
                               ('"last_prefill_token_count": 1024', '"last_prefill_token_count": 128', "128x256")):
            with self.subTest(seen=seen):
                self.assertIn(old, console)
                metrics, *_ = cpu.litert_results(console.replace(old, new))
                with self.assertRaisesRegex(ValueError, f"expected 1024x256, got {seen}"):
                    cpu.check_metrics(metrics, cpu.NATIVE)

    def test_launch_on_another_backend_is_refused(self):
        console = CONSOLE.read_text()
        with self.assertRaisesRegex(ValueError, "signatures on LITERT_CL"):
            cpu.launch_checks(console.replace("(TfLiteXNNPackDelegate) node, yielding", "(LITERT_CL) node, yielding", 1))
        without = "\n".join(line for line in console.splitlines() if "with delegate (" not in line)
        with self.assertRaisesRegex(ValueError, "named no delegate"):
            cpu.launch_checks(without)
        with self.assertRaisesRegex(ValueError, "invalid decode"):
            cpu.launch_checks(console + "ERROR: invalid decode at step 3\n")

    def test_instrument_asks_the_package_for_fixed_counts(self):
        """The instrument against a stand-in package: the arguments it passes and the line it prints per run."""
        stand_in = '''
import dataclasses, enum, json, sys
class LogSeverity(enum.Enum):
    VERBOSE = 0
class SpeculativeDecodingMode(enum.Enum):
    OFF = 0
class SpeculativeDecodingConfig:
    def __init__(self, mode): self.mode = mode
def set_min_log_severity(level):
    print("severity", level.name)
class interfaces:
    @dataclasses.dataclass
    class CPU:
        thread_count: int
@dataclasses.dataclass
class Info:
    last_decode_token_count: int
class Benchmark:
    def __init__(self, model, **options):
        options["backend"] = dataclasses.asdict(options["backend"])
        options["speculative_decoding_config"] = options["speculative_decoding_config"].mode.name
        print("asked", json.dumps([model, options]))
    def __enter__(self): return self
    def __exit__(self, *_): print("closed")
    def _get_or_create_engine(self): print("opened")
    def run(self): return Info(256)
'''
        with tempfile.TemporaryDirectory() as temp:
            (Path(temp) / "litert_lm.py").write_text(stand_in)
            done = subprocess.run([sys.executable, str(cpu.INSTRUMENT), "--model", "m", "--cache-dir", "weights", "--threads", "3", "--context",
                                   "2048", "--prefill", "1024", "--decode", "256", "--runs", "4"],
                                  env=engines.engine_env(engines.LITERT, Path(temp)), capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        lines = done.stdout.splitlines()
        self.assertEqual(lines[0], "severity VERBOSE")
        self.assertEqual(json.loads(lines[1].removeprefix("asked ")), ["m", {
            "backend": {"thread_count": 3}, "prefill_tokens": 1024, "decode_tokens": 256, "max_num_tokens": 2048,
            "cache_dir": "weights", "speculative_decoding_config": "OFF"}])
        self.assertEqual((lines[2], lines[-1]), ("opened", "closed"))
        runs = [json.loads(line.removeprefix(cpu.RUN_MARK)) for line in lines[3:-1]]
        self.assertTrue(all(run.pop("seconds") >= 0 for run in runs))
        began = [run.pop("after_open_in_second") for run in runs]
        self.assertTrue(0 <= began[0] < began[1] < began[2] < began[3] < 60, began)
        for run in runs:
            self.assertEqual(run.pop("engineSettings"), {"backend": "cpu", "thread_count": 3, "prefill_tokens": 1024,
                                                       "decode_tokens": 256, "max_num_tokens": 2048, "cache_dir": "directory",
                                                       "speculative_decoding_config.mode": "OFF"})
        self.assertEqual(runs, [{"last_decode_token_count": 256}] * 4)

    def test_the_short_questions_to_the_package(self):
        """litertlm_answers.py against a stand-in package: how it asks, and which answers count as cut."""
        stand_in = """
import json
class SamplerConfig:
    def __init__(self, **options): self.options = options
class interfaces:
    class CPU:
        def __init__(self, thread_count): self.threads = thread_count
class Chat:
    def __init__(self, **options):
        print("asked", json.dumps(dict(options, sampler_config=options["sampler_config"].options)), end="")
    def __enter__(self): return self
    def __exit__(self, *_): pass
    _ptr = "chat"
    def send_message(self, question):
        self.token_count = 22  # without a hidden thought
        self._lib = Lib(1024 if "Monday" in question else 1023)
        self.contents = question[:12]
        return self
class Lib:
    def __init__(self, written): self.written = written
    def litert_lm_benchmark_info_delete(self, info): self.written = None
class _ffi:
    def create_checked(lib, name, of): return "info"
    def get_checked(lib, name, kind, info, turn): return lib.written
class Engine:
    def __init__(self, model, backend, **options): print("made", json.dumps([model, backend.threads, options]))
    def __enter__(self): return self
    def __exit__(self, *_): pass
    def create_conversation(self, **options): return Chat(**options)
"""
        with tempfile.TemporaryDirectory() as temp:
            (Path(temp) / "litert_lm.py").write_text(stand_in)
            env = engines.engine_env(engines.LITERT, Path(temp))
            texts = cpu.litert_answers([sys.executable, str(cpu.ASKS), "--model", "m", "--cache-dir", "weights", "--threads", "3", "--context", "2048"], env, Path(temp) / "log")
            printed = (Path(temp) / "log").read_text()
            self.assertEqual(texts, [["What is the ", False], ["What is 12 p", False], ["What day com", True], ["What is the ", False]])
            self.assertIn('made ["m", 3, {"max_num_tokens": 2048, "cache_dir": "weights", "enable_benchmark": true}]\n', printed)
            self.assertIn('asked {"sampler_config": {"top_k": 1, "temperature": 0.0}, "max_output_tokens": 1024, "extra_context": '
                          '{"enable_thinking": false}}', printed)
            with self.assertRaisesRegex(ValueError, r"^LiteRT-LM gave no answers \(exit code 3\), see "):
                cpu.litert_answers([sys.executable, "-c", "print('no such section'); raise SystemExit(3)"], env, Path(temp) / "log2")
            # a file whose chat template does not take what LiteRT-LM hands it
            said = ("Failed to apply template: invalid operation: tried to use + operator on unsupported types string and sequence (in template:4)")
            printed = ("litert_lm._ffi.LiteRtLmError: litert_lm_conversation_send_message failed with status INTERNAL (13): INTERNAL: "
                       f"{said}\nINFO: [accelerator_registry.cc:43] DestroyAccelerator: ptr=0x4138e870, name=CpuAccelerator")
            # a killed engine and one that leaves without a word: the ERROR line before that stands in every good run with a 4-bit file
            harmless = "ERROR: third_party/tensorflow/lite/delegates/ynnpack/utils.cc:559 allow_blockwise was not true."
            for number, (end, code) in enumerate((("os.kill(os.getpid(), 9)", -9), ("os.kill(os.getpid(), 4)", -4), ("sys.exit(3)", 3))):
                with self.assertRaisesRegex(ValueError, rf"^LiteRT-LM gave no answers \(exit code {code}\), see "):
                    cpu.litert_answers([sys.executable, "-c", f"import os, sys; print({harmless!r}, flush=True); {end}"], env, Path(temp) / f"killed{number}")
            printed = f"{harmless}\n{printed}\n{harmless}"
            with self.assertRaises(cpu.NoAnswer) as stopped:
                cpu.litert_answers([sys.executable, "-c", f"print({printed!r}); raise SystemExit(1)"], env, Path(temp) / "log3")
            self.assertEqual(str(stopped.exception), f"it stopped with an error before it answered: {said}")
            file = {"runtime": engines.LITERT, "ref": "a/m/m.litertlm"}
            with patch.object(cpu, "engine_command", return_value=([sys.executable, "-c", f"print({printed!r}); raise SystemExit(1)"], env)), \
                    contextlib.redirect_stdout(io.StringIO()) as out:
                why = cpu.ask(Path(temp), file, "program", "path", {"weights": temp}, None)
            self.assertEqual(why, f"LiteRT-LM with a/m/m.litertlm: it stopped with an error before it answered: {said}")
            self.assertEqual(out.getvalue(), f"=== QUESTIONS LiteRT-LM ===\nanswers: none: it stopped with an error before it answered: {said}\n")

    def test_a_cut_answer_is_not_called_wrong(self):
        """The limit ended it before the engine was done, so nobody knows its end. One that goes round in circles is wrong all the same."""
        questions = [question for question, _ in cpu.answer_check.QUESTIONS]
        right = ("The capital of France is Paris.", "42", "Tuesday", "H2O")

        def said(text, cut):
            answers = cpu.compare_starts.judged_answers([(text, cut), *((one, False) for one in right[1:])])
            return cpu.compare_starts.wrong_answer({answer["question"]: answer for answer in answers}, {})
        long = "Let me think about the question first. France is a country in Europe, and its government sits in one of its largest cities"
        cut = f'the answer was cut: it had not ended after 1,024 tokens, to "{questions[0]}"'
        self.assertEqual([said(long, True), said("", True), said(right[0], True), said(right[0], False)], [cut, cut, cut, None])
        for text, ended in (("Paris is the city. " * 60, True), ("", False)):
            self.assertTrue(said(text, ended).startswith("the answer was wrong: "), said(text, ended))

    def test_four_equal_answers_say_that_no_question_was_read(self):
        """Where the chat template in a file leaves the question out, each answer is the same."""
        def why(*texts, cpu_too=False):
            answers = {answer["question"]: answer for answer in cpu.compare_starts.judged_answers([(text, False) for text in texts])}
            good = {answer["question"]: answer for answer in cpu.compare_starts.judged_answers([(text, False) for text in ("Paris.", "42", "Tuesday", "H2O")])}
            return cpu.compare_starts.wrong_answer(answers, good if cpu_too else {})
        same = "I'm sorry for not being able to assist you. Could you please provide more details or clarify your request? I would be happy to help you in any way."
        self.assertEqual(why(*[same] * 4), 'all 4 answers are the same: "I\'m sorry for not being able to assist you. Could you please..." The question did not '
                                           "reach the model. Check the chat template in the file.")
        # another text to one question, no text at all, a text without an end, and a file that answers on the CPU: something else is wrong
        for texts, cpu_too in (([same] * 3 + ["Water."], False), ([""] * 4, False), (["the the the " * 60] * 4, False), ([same] * 4, True)):
            self.assertRegex(why(*texts, cpu_too=cpu_too), r"^the answer was wrong: ")

    def test_words_in_random_order_fail_the_text_check(self):
        salad = ("The phone of of cloud the was battery seven green to into local an ran quickly beside memory chair about offline zebra "
                 "when stone under it privacy makes river nine tall.")
        self.assertEqual(cpu.parsers.text_integrity(salad)["status"], "PASS")
        latin = " ".join(cpu.PROMPT.split()[:39])  # the filler text again
        for text, flag in ((salad, "text-empty-or-degenerate"), (latin, "text-off-task-screen")):
            with self.subTest(text=text[:30]):
                verdict = cpu.text_check(text)
                self.assertEqual((verdict["status"], verdict["flags"]), ("FAIL", [flag]))
        # Good English is none of it, with one slip in a whole reply too.
        good = ("1. Model A and model B both run on the phone. The IT team of a hospital keeps each recording on the device, so option A is "
                "safe, and vitamin A in a food photo is found offline.\n2. A to-do list can be read aloud without a network. The word "
                '"the" is no problem. ')
        self.assertEqual(cpu.word_slips(good), set())
        short = "A phone can translate speech offline, and it works on the the train. It can also sort photos without a cloud server."
        verdict = cpu.text_check(short)
        self.assertEqual((verdict["status"], verdict["wordSlips"]), ("PASS", 1), verdict)

    def test_a_way_of_spelling_is_not_garbled(self):
        """The subject of the question in each spelling, in every item of a right reply."""
        items = ("translates a street sign in a tunnel", "turns speech into text", "sorts pictures by their faces", "drafts a reply without a "
                 "network", "reads your pulse at night")
        for how, slips in (("on-device", 0), ("on\u2011device", 0), ("on\u2010device", 0), ("on device", 1)):
            with self.subTest(how=how):
                text = " ".join(f"{n}. An {how} model {does}, and the {how} data never leaves the phone." for n, does in enumerate(items, 1))
                self.assertEqual(len(cpu.word_slips(text)), slips)
                verdict = cpu.text_check(text + " An in app chat and a to do list work too.")
                self.assertEqual((verdict["status"], verdict["wordSlips"]), ("PASS", 1), verdict)

    def test_what_counts_as_an_answer_to_the_question(self):
        """The check asks the rule by which the report reads a reply, so a short list, one in German and one in other letters are none off it."""
        short = "\n".join(f"{n}. {what}" for n, what in enumerate((
            "AI-powered chatbots for customer support", "Real-time translation services", "Automated document editing",
            "Voice assistant integration", "Image recognition for product scanning", "Smart home automation systems",
            "Personalized workout plans", "Natural language processing for sentiment analysis"), 1))
        german = "Die KI auf dem Telefon \u00fcbersetzt Sprache offline, sortiert Fotos und filtert Ger\u00e4usche in einem Anruf, ganz ohne ein Netz."
        chinese = "\u624b\u673a\u53ef\u4ee5\u5728\u6ca1\u6709\u7f51\u7edc\u65f6\u7ffb\u8bd1\u8bed\u97f3\uff0c\u6574\u7406\u7167\u7247\uff0c\u4e5f\u80fd\u9605\u8bfb\u90ae\u4ef6\u3002"
        story = "The weather in Rome is sunny in the morning. Pasta is made of wheat and water, and most people eat it at noon with a salad."
        for text, off in ((short, False), (german, False), (chinese, False), (story, True)):
            with self.subTest(text=text[:20]):
                self.assertEqual("text-off-task-screen" in cpu.text_check(text)["flags"], off)
                self.assertEqual(cpu.stored_reply.off_task(text), off)
        self.assertEqual([cpu.text_check(text)["status"] for text in (short, german)], ["PASS", "PASS"])

    def test_one_line_loop_fails_the_text_check(self):
        line = "On-device AI keeps the recording on the phone instead of a cloud server."
        self.assertEqual(cpu.parsers.text_integrity(" ".join([line] * 12))["status"], "PASS")
        verdict = cpu.text_check(" ".join([line] * 12))
        self.assertEqual((verdict["status"], verdict["flags"]), ("FAIL", ["text-repetition-loop"]))
        self.assertEqual(cpu.text_check(line + " It also works offline, keeps data private, and answers "
                                        "without a network round trip.")["status"], "PASS")


if __name__ == "__main__":
    unittest.main()

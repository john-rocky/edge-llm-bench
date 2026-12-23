"""Offline release, launch, cell and per-iteration checks for the Linux CPU comparison arm."""
import contextlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import compare_screen
import linux_engines as engines
import run_linux_cpu as cpu

CONSOLE = (engines.ROOT / "android/bench/testdata/litert-lm/"
           "linux-x86_64-v0.21.0-package-cpu-qwen3-0.6b-native-benchmark-1024x256.console.txt")


class LinuxTest(unittest.TestCase):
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
                with self.assertRaisesRegex(ValueError, f"{runtime} .*no Linux x86-64 file recorded"):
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
                with self.assertRaisesRegex(ValueError, "cached release SHA-256 mismatch"):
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

    def test_a_missing_system_library_is_named(self):
        with tempfile.TemporaryDirectory() as temp:
            server = Path(temp) / "llama-b1" / "llama-server"
            server.parent.mkdir()
            words = "llama-server: error while loading shared libraries: libgomp.so.1: cannot open shared object file"
            server.write_text(f"#!/bin/sh\necho '{words}' >&2\nexit 127\n")
            server.chmod(0o755)
            archive = Path(temp) / "llama.tar.gz"
            with tarfile.open(archive, "w:gz") as packed:
                packed.add(server.parent, "llama-b1")
            (Path(temp) / "unpacked").mkdir()
            with patch.object(engines, "download", return_value=archive), \
                    self.assertRaisesRegex(ValueError, "^llama.cpp b1 does not start on this system: .*libgomp"):
                engines.install(engines.LLAMA, {"tag": "b1"}, Path(temp) / "unpacked")

    def test_engine_env_ignores_shell_overrides(self):
        shell = {"PYTHONPATH": "/other", "PYTHONHOME": "/other", "LD_PRELOAD": "x.so", "GGML_N": "1", "HOME": "/h"}
        with patch.dict(engines.os.environ, shell, clear=True):
            self.assertEqual(engines.engine_env(engines.LITERT, Path("/p")), {
                "HOME": "/h", "PYTHONPATH": "/p", "PYTHONNOUSERSITE": "1", "PYTHONDONTWRITEBYTECODE": "1"})
            self.assertEqual(engines.engine_env(engines.LLAMA, Path("/b/llama-server")),
                             {"HOME": "/h", "LD_LIBRARY_PATH": "/b"})

    def test_gate_waits_until_quiet(self):
        with patch.object(cpu.os, "getloadavg", side_effect=[(2.1, 0, 0), (1, 0, 0), (2, 4, 5)]), \
                patch.object(cpu, "busy_cores", side_effect=[1, 4, 0.3]), \
                patch.object(cpu.time, "sleep") as pause, contextlib.redirect_stdout(io.StringIO()) as printed:
            self.assertEqual(cpu.gate(3600)["loadAverage"], (2, 4, 5))
        self.assertEqual(pause.call_count, 2)
        said = [line for line in printed.getvalue().splitlines() if compare_screen.WAITING.match(line)]
        self.assertEqual(said, ["waiting for a quiet machine: its load is 2.1 and has to be 2 or less. It waits up to 60 minutes."])

    def test_gate_gives_up_on_a_busy_host(self):
        with patch.object(cpu.os, "getloadavg", return_value=(9, 9, 9)), \
                patch.object(cpu, "busy_cores", return_value=9), \
                patch.object(cpu.time, "sleep"), \
                patch.object(cpu.time, "monotonic", side_effect=[0, 5, 11]):
            with self.assertRaisesRegex(ValueError, "stayed busy"):
                cpu.gate(10)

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
                patch.object(Path, "read_text", read):
            device, conditions = cpu.machine()
        self.assertEqual(device["physicalCores"], 3)
        self.assertEqual(conditions["cpusAllowedList"], "2,4")
        self.assertEqual(conditions["cpuThreads"], 2)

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
                        "linux-cpu llama.cpp org/m long-context-1024-gen256 runs=4 context-tokens=4096",
                        "linux-cpu llama.cpp org/m long-context-1024-gen256 runs=4 context-tokens=2048 anchor=1"):
                with self.subTest(bad=bad):
                    path.write_text(bad + "\n")
                    with self.assertRaisesRegex(ValueError, "compare.cells:1"):
                        cpu.read_cells(path)

    def test_incomplete_cached_or_off_target(self):
        for response in ({"timings": {"cache_n": 200}}, {"truncated": True, "timings": {}}):
            with self.assertRaises(ValueError):
                cpu.llama_result(cpu.TEXT, response)
        for p, d, rate in ((1023, 256, 200), (1024, 255, 200), (1024, 256, float("nan"))):
            with self.assertRaises(ValueError):
                cpu.check_metrics(dict(promptTokenCount=p, generatedTokenCount=d,
                                       promptTokensPerSecond=rate, decodeTokensPerSecond=30), cpu.NATIVE)

    def test_package_console(self):
        console = CONSOLE.read_text()
        self.assertEqual(cpu.launch_checks(console)["ynnpackRequested"], "default")
        rows = list(cpu.litert_results(console))
        self.assertEqual(len(rows), 4)
        for metrics in rows:
            cpu.check_metrics(metrics, cpu.NATIVE)
        # Each run carries its own numbers, not one average.
        self.assertEqual(len({m["decodeTokensPerSecond"] for m in rows}), 4)
        self.assertGreater(min(m["firstTokenLatencyMS"] for m in rows), 0)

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
        print("asked", json.dumps([model, options]))
    def __enter__(self): return self
    def __exit__(self, *_): print("closed")
    def run(self): return Info(256)
'''
        with tempfile.TemporaryDirectory() as temp:
            (Path(temp) / "litert_lm.py").write_text(stand_in)
            done = subprocess.run([sys.executable, str(cpu.INSTRUMENT), "--model", "m", "--threads", "3", "--context",
                                   "2048", "--prefill", "1024", "--decode", "256", "--runs", "4"],
                                  env=engines.engine_env(engines.LITERT, Path(temp)), capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        lines = done.stdout.splitlines()
        self.assertEqual(lines[0], "severity VERBOSE")
        self.assertEqual(json.loads(lines[1].removeprefix("asked ")), ["m", {
            "backend": {"thread_count": 3}, "prefill_tokens": 1024, "decode_tokens": 256, "max_num_tokens": 2048,
            "cache_dir": ":nocache"}])
        self.assertEqual(lines[2:], [cpu.RUN_MARK + '{"last_decode_token_count": 256}'] * 4 + ["closed"])

    def test_one_line_loop_fails_the_text_check(self):
        line = "On-device AI keeps the recording on the phone instead of a cloud server."
        self.assertEqual(cpu.parsers.text_integrity(" ".join([line] * 12))["status"], "PASS")
        verdict = cpu.text_check(" ".join([line] * 12))
        self.assertEqual((verdict["status"], verdict["flags"]), ("FAIL", ["text-repetition-loop"]))
        self.assertEqual(cpu.text_check(line + " It also works offline, keeps data private, and answers "
                                        "without a network round trip.")["status"], "PASS")


if __name__ == "__main__":
    unittest.main()

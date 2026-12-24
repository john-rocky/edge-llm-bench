#!/usr/bin/env python3
"""llama.cpp's Snapdragon release files on the Adreno GPU: whether the engine has the GPU maker's kernel library in its memory,
and the runner's own reading of the pinned files. No device, no adb."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(1, str(Path(__file__).resolve().parents[2] / "scripts"))
import run_cell as cell  # noqa: E402
import run_flags  # noqa: E402
import test_longctx  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
KERNELS = "libadreno-opencl-kernels.so"
BUILD = "b13642-snapdragon"
OLD, NEW = "/e/b11469-snapdragon", f"/e/{BUILD}"


def command(engine_dir, task, two_pass=False):
    return cell.engine_command("llama.cpp", "gpu", "/m.gguf", task, "/p.txt", 128, None, None, engine_dir=engine_dir, two_pass=two_pass)[0]


class SnapdragonGpuTests(unittest.TestCase):
    def setUp(self):    # the repository's own registry, whatever the caller's environment names
        env = patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        for name in ("BENCH_TEST_PINS", "BENCH_EXTRA_PINS"):
            os.environ.pop(name, None)

    def test_only_the_threads_and_the_poll_value_differ_from_the_older_build(self):
        for task, two_pass in (("short-chat", False), ("short-chat", True), ("native-benchmark-1024x256", False)):
            self.assertEqual(command(NEW, task, two_pass), command(OLD, task, two_pass).replace(OLD, NEW).replace(" -t 6 ", " -t 4 "))
        self.assertEqual(cell.launch_env(NEW, "gpu"), cell.launch_env(OLD, "gpu").replace(OLD, NEW).replace(" GGML_HEXAGON_OPPOLL=1", ""))

    def test_only_a_build_that_pins_the_library_is_looked_at_and_only_on_the_gpu(self):
        self.assertEqual([cell.kernel_library(d, b) for d, b in ((NEW, "gpu"), (NEW, "npu"), (NEW, None), (OLD, "gpu"), (None, None))],
                         [KERNELS, None, None, None, None])
        # every other launch keeps the shell that the lab's script sends too, byte for byte
        self.assertNotIn("GPUKERNELS", cell.sampler_shell("./x", "x", "/o"))
        self.assertNotIn("kn=", cell.sampler_shell("./x", "x", "/o"))

    @unittest.skipUnless(os.path.exists("/proc/self/maps") and shutil.which("pgrep"), "reads a process as a phone does: Linux only")
    def test_the_sampler_looks_into_the_engines_own_memory(self):
        """The shell a phone gets, on a stand-in engine that maps a file of the library's name, or not. It lives until the look is
        printed, so that a busy machine changes nothing; "over" ends before the last look."""
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, KERNELS).write_bytes(b"x" * 4096)
            engine, end = Path(tmp, f"engine-{os.path.basename(tmp)}"), Path(tmp, "end")
            engine.write_text(f"#!{sys.executable}\nimport mmap, os, sys, time\n"
                              f"file = open({str(Path(tmp, KERNELS))!r}, 'rb')\n"
                              "held = mmap.mmap(file.fileno(), 0, access=mmap.ACCESS_READ) if sys.argv[1] == 'maps' else None\n"
                              f"while sys.argv[1] != 'over' and not os.path.exists({str(end)!r}):\n    time.sleep(0.05)\nprint('answer')\n")
            engine.chmod(0o755)
            for how, looks, want in (("maps", 1000, [f"GPUKERNELS {KERNELS}"]), ("without", 4, ["GPUKERNELS -"]), ("over", 1000, [])):
                end.unlink(missing_ok=True)
                with patch.object(cell, "start_dir", lambda _: tmp), patch.object(cell, "KERNEL_LOOKS", looks):
                    shell = cell.sampler_shell(f"{engine} {how}", engine.name, f"{tmp}/out.txt", kernels=KERNELS)
                said = []
                with subprocess.Popen(["bash", "-c", shell], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True) as run:
                    for line in run.stdout:
                        said.append(line.rstrip("\n"))
                        if line.startswith("GPUKERNELS"):
                            time.sleep(1.2)     # two more ticks: they print nothing more
                            end.touch()
                self.assertEqual([line for line in said if line.startswith("GPUKERNELS")], want, how)
                self.assertEqual(said[-2:], ["answer", "EXIT_CODE=0"])

    def test_no_line_no_field(self):
        loaded, missing = f"x\nGPUKERNELS {KERNELS}\ny\n", "x\nGPUKERNELS -\ny\n"
        flag = ["gpu-kernel-library-not-loaded"]
        for console, launches, want in ((loaded, 1, ("loaded", [])), (loaded * 2, 2, ("loaded", [])), (missing, 1, ("not loaded", flag)),
                                        (loaded + missing, 2, ("not loaded", flag)), ("x\n", 1, (None, [])), (loaded, 2, (None, []))):
            conditions, flags = cell.kernel_library_seen(console, launches)
            self.assertEqual((conditions.get("gpuKernelLibrary"), flags), want)
            self.assertEqual(len(conditions), want[0] is not None)

    def test_the_record_says_it_and_a_run_without_the_library_is_in_no_number(self):
        gpu = {"devices": "GPUOpenCL", "backends": "OpenCL", "gpu_info": "Adreno", "n_gpu_layers": 99, "flash_attn": -1, "n_ubatch": 512}
        for line, want, flags in ((f"GPUKERNELS {KERNELS}\n", "loaded", []), ("GPUKERNELS -\n", "not loaded", ["gpu-kernel-library-not-loaded"]),
                                  ("", None, [])):
            case = test_longctx.LongContextTests("run_mocked_bench")
            self.addCleanup(case.doCleanups)
            consoles = {"prefill": line + case.bench_console([case.bench_test(1024, 0, 0, 900.0, **gpu)]),
                        "decode": line + case.bench_console([case.bench_test(0, 256, 1024, 40.0, **gpu)])}
            with patch.object(cell, "kernel_library", lambda *_: KERNELS), \
                 patch.object(cell, "script_settings", lambda _: {"threads": 4, "GGML_HEXAGON_OPPOLL": None}):
                rc, row, _, _ = case.run_mocked_bench(consoles, backend="gpu")
            self.assertEqual((rc, row["conditions"].get("gpuKernelLibrary"), row["conditions"].get("protocolFlags", [])),
                             (1 if flags else 0, want, flags))
            self.assertEqual(all(run_flags.counts(f) for f in flags), not flags)

    def test_the_runner_knows_the_build_by_every_tool_a_row_starts(self):
        """run_cell.observed_engine with a phone that holds the pinned files: the tools are launchers of the same bytes in
        every release, so the libraries tell the build, the kernel library and the server's among them."""
        entry = json.loads((ROOT / "android/engine-pins.json").read_text())["llama.cpp"][BUILD]
        folder = f"{cell.ENGINES_DIR}/{BUILD}"
        phone = {f"{folder}/lib/{name}": sha for name, sha in entry["so_files"].items()}
        for tool in ("llama-cli", "llama-bench", "llama-server"):
            phone[f"{folder}/bin/{tool}"] = entry[cell.pin_key(tool)[1]]

        def adb(files):
            def answer(args, *_, **__):
                paths = [word for word in args[1].split() if word.startswith("/")]
                return "\n".join(f"{files[p]}  {p}" if p in files else f"sha256sum: {p}: No such file or directory" for p in paths)
            return answer
        for tool in ("llama-cli", "llama-bench", "llama-server"):
            with patch.object(cell, "adb", adb(phone)):
                self.assertEqual(cell.observed_engine(tool, cell.load_pins(), "S", folder)[0], BUILD)
            for lib in (KERNELS, "libllama-server-impl.so"):
                with patch.object(cell, "adb", adb({p: "0" * 64 if p.endswith(lib) else s for p, s in phone.items()})):
                    self.assertIn("unknown", cell.observed_engine(tool, cell.load_pins(), "S", folder)[0])

    def test_the_job_sends_every_tool_and_pinned_library(self):
        folder = f"{cell.ENGINES_DIR}/{BUILD}"
        sent = cell.side_build_pins(cell.side_build(f"{folder}/bin/llama-cli"), cell.load_pins())
        self.assertEqual({name for name in sent if name.startswith("bin/")}, {"bin/llama-cli", "bin/llama-bench", "bin/llama-server"})
        self.assertLessEqual({f"lib/{KERNELS}", "lib/libllama-server-impl.so"}, set(sent))

    def test_the_registry_names_the_library_of_the_release_that_brings_it(self):
        """No build before this one has the library; a later release may bring it too."""
        pins = json.loads((ROOT / "android/engine-pins.json").read_text())["llama.cpp"]
        having = [tag for tag, entry in pins.items() if KERNELS in entry.get("so_files", {})]
        self.assertEqual(min(having, key=lambda tag: int(tag[1:].split("-")[0])), BUILD)


if __name__ == "__main__":
    unittest.main()

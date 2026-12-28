#!/usr/bin/env python3
"""phone_settings: the cores, the threads and the start of a launch on a phone, in the commands and in the records. Every device
function is a stand-in: no phone, no adb."""
import collections
from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import phone_settings  # noqa: E402
import run_campaign as campaign  # noqa: E402
import run_cell as cell  # noqa: E402

sys.path.insert(0, os.path.join(cell.ROOT, "scripts"))
import build_summary  # noqa: E402
import device_ids  # noqa: E402
import hold_eta  # noqa: E402
import render_leaderboard  # noqa: E402

S26, PIXEL_8A, PIXEL_11_PRO = "SM-S942Q", "Pixel 8a", "Pixel 11 Pro"
LONG, SHORT, NATIVE = "long-context-1024-gen256", "short-chat", "native-benchmark-1024x256"
QWEN, GEMMA = "/d/models/own_Qwen3-0.6B-ET1.5.1.pte", "/d/models/own_gemma-4-E2B-it-ET1.5.1.pte"


def row(runtime, backend=None, task=LONG, file="m.gguf", **opts):
    return {"runtime": runtime, "model_id": "o/m", "task": task, "row": "",
            "opts": {"file": file, "context-tokens": "2048", **({"backend": backend} if backend else {}), **opts}}


def bench(cmd, _env=None):
    """llama-bench's answer to one of the row's two launches."""
    p, g, d = (0, 256, 1024) if " -d 1024 " in cmd else (1024, 0, 0)
    return json.dumps([{"n_prompt": p, "n_gen": g, "n_depth": d, "avg_ts": 50.0, "stddev_ts": 0.5, "samples_ts": [50.0, 50.0],
                        "devices": "none", "n_gpu_layers": 0}]) + "\n"


class LlamaOnTheCpu(unittest.TestCase):
    """android/phone-settings.json: which release file and which step llama.cpp's CPU rows get on a phone. The cases have a table of
    their own: a line of that file can change without them."""
    TABLE = {S26: {"file": "snapdragon", "ubatch": None}, "SM-S942U1": {"file": "snapdragon", "ubatch": None}}
    ANCHOR = "android llama.cpp unsloth/Qwen3-0.6B-GGUF short-chat file=Qwen3-0.6B-Q4_K_M.gguf"

    def setUp(self):
        table = patch.dict(phone_settings.LLAMA_CPU, self.TABLE, clear=True)
        table.start()
        self.addCleanup(table.stop)

    def plan(self, line, phone, folder):
        path = Path(folder) / "one.cells"
        path.write_text(line + "\n")
        anchors, payload, _ = campaign.parse_cells(path)
        with patch.object(campaign, "CPU_MASK", ""):
            return campaign.planned_command(*phone_settings.on_phone(anchors + payload, phone), phone=phone)[0]

    def test_a_row_and_an_anchor_run_the_same_command_from_every_list_and_alone(self):
        lists = sorted(Path(cell.ROOT, "matrices").glob("*.cells"))
        for phone, want in ((S26, phone_settings.llama_release() + "-snapdragon"), (PIXEL_8A, None), ("Some Phone", None), (None, None)):
            rows, commands = 0, {}
            for path in lists:
                if not any(line.startswith("android llama.cpp ") for line in path.read_text().splitlines()):
                    continue
                for one in phone_settings.on_phone(sum(campaign.parse_cells(path)[:2], []), phone):
                    opts = one["opts"]
                    if one["runtime"] != "llama.cpp" or opts.get("backend") or "engine-build=" in one["row"] or "ubatch=" in one["row"]:
                        continue
                    if one["task"].startswith("endurance-"):
                        self.assertNotIn("engine-build", opts)
                        continue
                    self.assertEqual(opts.get("engine-build"), want, (path.name, one["row"], phone))
                    key = (one["model_id"], one["task"], opts.get("file"), opts.get("context-tokens"), opts.get("max-tokens"))
                    commands.setdefault(key, set()).add(campaign.planned_command(one, phone=phone)[0])
                    rows += 1
            self.assertGreater(rows, 100)
            self.assertEqual([k for k, c in commands.items() if len(c) > 1], [], "a row runs another command in another list")
            anchor = commands["unsloth/Qwen3-0.6B-GGUF", "short-chat", "Qwen3-0.6B-Q4_K_M.gguf", None, None]
            # the single row, started without a list
            with patch.object(phone_settings, "phone_of", return_value=phone), patch.object(sys, "argv", [
                    "run_cell.py", "--runtime", "llama.cpp", "--model-id", "unsloth/Qwen3-0.6B-GGUF", "--task", SHORT, "--file",
                    "Qwen3-0.6B-Q4_K_M.gguf", "--out", "/nowhere", "--dry-run"]), patch("builtins.print") as said:
                cell.main()
            alone = json.loads(said.call_args.args[0])["command"]
            tail = lambda c: c[c.index("LD_LIBRARY_PATH="):].split(f" >{cell.DEV_DIR}/run_out.txt")[0]  # noqa: E731
            self.assertEqual({tail(c) for c in anchor}, {tail(alone)}, phone)
            self.assertEqual(f"/engines/{want}/bin" in alone and " -ngl 0 --device none" in alone, bool(want), alone)

    def test_a_word_in_the_row_wins_and_a_version_row_runs_the_same_kind_of_file(self):
        def got(phone, **opts):
            return phone_settings.row_options("llama.cpp", {k.replace("_", "-"): v for k, v in opts.items()}, phone, release="b2")
        self.assertEqual(got(S26), {"engine-build": "b2-snapdragon"})
        self.assertEqual(got("SM-S942U1"), got(S26))      # the lab's
        self.assertEqual(got(S26, engine_build="b1"), {"engine-build": "b1"})
        self.assertEqual(got(S26, ubatch="60"), {"ubatch": "60"})      # names the plain file
        self.assertEqual(got(S26, engine_build="b3", beside="b3"), {"engine-build": "b3-snapdragon"})
        self.assertEqual(got(S26, engine_build="b3-snapdragon", beside="b3"), {"engine-build": "b3-snapdragon"})
        self.assertEqual(got(S26, engine_build="b3-snapdragon", beside="b3-snapdragon"), {"engine-build": "b3-snapdragon"})
        self.assertEqual(got(S26, engine_build="b2-snapdragon", backend="gpu"), {"engine-build": "b2-snapdragon"})
        self.assertEqual(got(S26, engine_build="own-x1", beside="own-x1"), {"engine-build": "own-x1"})      # a build of ours has one file
        self.assertEqual(phone_settings.row_options("litert-lm", {"backend": "cpu"}, S26), {})
        for phone in (PIXEL_8A, None):
            self.assertEqual((got(phone), got(phone, engine_build="b3", beside="b3")), ({}, {"engine-build": "b3"}))
        with patch.dict(phone_settings.LLAMA_CPU, {PIXEL_8A: {"file": "", "ubatch": 60}}):
            self.assertEqual(got(PIXEL_8A), {"ubatch": "60"})
            self.assertEqual(got(PIXEL_8A, engine_build="b3", beside="b3"), {"engine-build": "b3", "ubatch": "60"})
            self.assertEqual(got(PIXEL_8A, engine_build="b2-snapdragon"), {"engine-build": "b2-snapdragon"})

    def test_two_releases_beside_each_other_run_the_same_file_on_every_phone(self):
        """The setting is the phone's and no release's: else a newer release looks slow for the file it was given."""
        for phone in (S26, "SM-S942U1", PIXEL_8A, None):
            kinds = {(phone_settings.row_options("llama.cpp", opts, phone, release="b13368").get("engine-build") or "b13368").removeprefix(tag)
                     for tag, opts in (("b13368", {}), ("b13642", {"engine-build": "b13642", "beside": "b13642"}))}
            self.assertEqual(len(kinds), 1, (phone, kinds))

    def test_a_release_without_that_file_is_not_run_with_the_other_one(self):
        """The row keeps the name of the file it needs, and whoever looks for it says that there is no entry: nobody falls back."""
        build = cell.side_build(cell.tool_in_own_folder("llama.cpp", "m", SHORT, phone_settings.row_options(
            "llama.cpp", {"engine-build": "b3", "beside": "b3"}, S26)))
        self.assertEqual((build.label, cell.side_build_pins(build, {"llama.cpp": {"b3": {"llama_cli_sha256": "0" * 64}}})), ("b3-snapdragon", {}))

    def test_a_version_row_reaches_the_runner_and_the_checker_with_its_file(self):
        with tempfile.TemporaryDirectory() as folder:
            line = self.ANCHOR + " engine-build=b3 beside=b3"
            self.assertIn("/engines/b3-snapdragon/bin", self.plan(line, S26, folder))
            self.assertIn("/engines/b3/bin", self.plan(line, PIXEL_8A, folder))
            self.assertIn("/engines/b3-snapdragon/bin", self.plan(line.replace("build=b3", "build=b3-snapdragon"), PIXEL_8A, folder))

    def test_a_version_row_stamps_its_release_and_no_other_build_does(self):
        self.assertEqual([cell.stamped_release(v, "b3") for v in ("b3", "b3-snapdragon", "b2-snapdragon", "b30", "unknown (…)")],
                         ["b3", "b3", "b2-snapdragon", "b30", "unknown (…)"])

    def test_the_pinned_release_has_the_file_of_every_phone(self):
        """A new pin without it would leave a phone without its llama.cpp rows."""
        with open(phone_settings.ENGINE_PINS, encoding="utf-8") as fh:
            entries = json.load(fh)["llama.cpp"]
        for phone, own in phone_settings.llama_cpu().items():
            self.assertIn(own["file"], ("", "snapdragon"), phone)
            self.assertRegex(own.get("libs") or "/", "^/[a-z0-9/]*$", phone)
            self.assertTrue(own["ubatch"] is None or type(own["ubatch"]) is int and own["ubatch"] > 0 and not own["file"], phone)
            entry = entries[phone_settings.llama_release() + (f"-{own['file']}" if own["file"] else "")]
            self.assertLessEqual({"llama_cli_sha256", "llama_bench_sha256", "llama_server_sha256", "so_files"}, set(entry), phone)

    def test_the_new_file_and_the_plain_one_stay_apart_and_the_newer_sitting_counts(self):
        """Under two names (the pinned row), and under one (a version row stamps its release whichever file it ran)."""
        def row_of(engine, day):
            return collections.defaultdict(str, engine_version=engine, timestamp=f"2026-12-{day}T03:00:00", campaign=f"c{day}", platform="android",
                                           runtime="llama.cpp", task=NATIVE, decode_tps="30", cold_run="True")
        plain, new = [row_of("b13368", 20)] * 3, [row_of("b13368-snapdragon", 25)] * 3
        sitting, day = render_leaderboard.latest_session(plain + new)
        self.assertEqual(({r["engine_version"] for r in sitting}, day), ({"b13368-snapdragon"}, "2026-12-25"))
        sitting, day = render_leaderboard.latest_session([row_of("b13642", 20)] * 3 + [row_of("b13642", 25)] * 3)
        self.assertEqual(({r["campaign"] for r in sitting}, day), ({"c25"}, "2026-12-25"))


LITERT_BENCH = ("BenchmarkInfo:\n  Time to first token: 1.2 s\n    Prefill Turn 1: Processed 1024 tokens in 1s duration.\n"
                "      Prefill Speed: 480.0 tokens/sec.\n    Decode Turn 1: Processed 256 tokens in 1s duration.\n      Decode Speed: 60.0 tokens/sec.\n")


class LlamaOnTheGpu(unittest.TestCase):
    PHONE = "Example GPU Phone"
    BUILD = "b13642-snapdragon"

    def setUp(self):
        table = patch.dict(phone_settings.LLAMA_GPU, {self.PHONE: {"from": "b13642"}}, clear=True)
        table.start()
        self.addCleanup(table.stop)

    def test_same_setting(self):
        for phone, value in ((self.PHONE, "1"), ("Other Phone", "0")):
            one = row("llama.cpp", "gpu", SHORT, **{"engine-build": self.BUILD, "set": f"onchip:{value}"})
            with self.assertRaisesRegex(SystemExit, "nothing to compare"):
                campaign.planned_command(one, phone=phone)

    def test_no_gpu_section(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "phone-settings.json"
            path.write_text("{}")
            with patch.object(phone_settings, "PHONES", path):
                self.assertEqual(phone_settings.llama_gpu(), {})

    def test_cache_builders(self):
        trial = [row("llama.cpp", "gpu", SHORT, **{"engine-build": self.BUILD, "set": f"onchip:{n}"}) for n in (0, 1)]
        with patch.object(campaign, "CACHES_FIRST", 30), patch.object(cell, "TWO_PASS", True):
            self.assertEqual(campaign.cache_builders(trial * 2), trial)

    def test_the_phone_setting_starts_at_its_release(self):
        for build, wanted in ((self.BUILD, True), ("b13643-snapdragon", True), ("b13642", True),
                              ("b13641-snapdragon", False), ("b9999-snapdragon", False), ("own-build", False), (None, False)):
            self.assertEqual(phone_settings.llama_gpu_onchip("llama.cpp", "gpu", self.PHONE, build), wanted, build)
        for runtime, backend, phone in (("llama.cpp", None, self.PHONE), ("llama.cpp", "npu", self.PHONE),
                                        ("litert-lm", "gpu", self.PHONE), ("llama.cpp", "gpu", "Other Phone")):
            self.assertFalse(phone_settings.llama_gpu_onchip(runtime, backend, phone, self.BUILD))

    def test_the_plan_uses_the_phone_setting_and_the_list_can_turn_it_off(self):
        one = row("llama.cpp", "gpu", NATIVE, **{"engine-build": self.BUILD})
        for phase in ("prefill", "decode"):
            ordinary, _, _ = campaign.planned_command(one, bench_phase=phase)
            on, _, _ = campaign.planned_command(one, phone=self.PHONE, bench_phase=phase)
            self.assertEqual(on, ordinary.replace("/clcache ", "/clcache GGML_OPENCL_FA_GMEM=1 GGML_OPENCL_KERNEL_CACHE_DEBUG=1 "))
            off = {**one, "opts": {**one["opts"], "set": "onchip:0"}}
            self.assertEqual(campaign.planned_command(off, phone=self.PHONE, bench_phase=phase)[0],
                             on.replace("GGML_OPENCL_FA_GMEM=1", "GGML_OPENCL_FA_GMEM=0"))
        older = row("llama.cpp", "gpu", NATIVE, **{"engine-build": "b13641-snapdragon"})
        with patch.object(cell, "script_settings", return_value={"threads": 4, "GGML_HEXAGON_OPPOLL": None}):
            self.assertEqual(campaign.planned_command(older, phone=self.PHONE), campaign.planned_command(older))

    def test_the_gpu_settings_file_requires_a_supported_release(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "phone-settings.json"
            with patch.object(phone_settings, "PHONES", path):
                for release in ("b13642", "b13700", "b13368"):
                    table = {self.PHONE: {"from": release}}
                    path.write_text(json.dumps({"llama.cpp on the GPU": table}))
                    if release == "b13368":
                        with self.assertRaisesRegex(ValueError, "Example GPU Phone.*b13642.*b13368"):
                            phone_settings.llama_gpu()
                    else:
                        self.assertEqual(phone_settings.llama_gpu(), table)

    def test_beside_rows_use_the_same_phone_setting_as_the_pinned_row(self):
        argv = ["run_cell.py", "--runtime", "llama.cpp", "--backend", "gpu", "--model-id", "org/m",
                "--task", NATIVE, "--file", "m.gguf", "--out", "/nowhere", "--dry-run"]
        script = {"threads": 4, "GGML_HEXAGON_OPPOLL": None}
        with patch.object(phone_settings, "phone_of", return_value=self.PHONE), \
                patch.object(cell, "script_settings", return_value=script):
            for release, beside, want in (("b13642", False, True), ("b13700", True, True), ("b13368", True, False)):
                with self.subTest(release=release):
                    build = release + "-snapdragon"
                    opts = {"engine-build": build, **({"beside": release} if beside else {})}
                    one = row("llama.cpp", "gpu", NATIVE, **opts)
                    args = [word for key, value in opts.items() for word in ("--" + key, value)]
                    out = io.StringIO()
                    with patch.object(sys, "argv", argv + args), redirect_stdout(out):
                        self.assertEqual(cell.main(), 0)
                    launches = json.loads(out.getvalue())["launches"]
                    planned = [campaign.planned_command(one, phone=self.PHONE, bench_phase=phase)[0]
                               for phase in ("prefill", "decode")]
                    for cmd in [*planned, *(launch["command"] for launch in launches)]:
                        self.assertIn(f"/engines/{build}/", cmd)
                        self.assertEqual("GGML_OPENCL_FA_GMEM=1 " in cmd, want)
                        self.assertEqual("GGML_OPENCL_KERNEL_CACHE_DEBUG=1 " in cmd, want)

    def test_runner_and_validator_refuse_onchip_on_older_releases(self):
        from validate_cells import validate_file
        line = f"android llama.cpp org/m {NATIVE} file=m.gguf backend=gpu"
        argv = ["run_cell.py", "--runtime", "llama.cpp", "--backend", "gpu", "--model-id", "org/m",
                "--task", NATIVE, "--file", "m.gguf", "--out", "/nowhere", "--dry-run"]
        with tempfile.TemporaryDirectory() as folder, \
                patch.object(phone_settings, "llama_release", return_value="b13368"), \
                patch.object(cell, "adb", side_effect=AssertionError("unsupported launch called adb")):
            path = Path(folder) / "onchip.cells"
            for opts, build in (({}, "b13368"), ({"engine-build": "b11469-snapdragon"}, "b11469-snapdragon"),
                                ({"engine-build": "b13368-snapdragon", "beside": "b13368"}, "b13368-snapdragon")):
                args = [word for name, value in opts.items() for word in ("--" + name, value)]
                words = " ".join(f"{key}={value}" for key, value in opts.items())
                for value in ("0", "1"):
                    want = f"set=onchip:{value} requires llama.cpp b13642 or newer. This row uses {build}."
                    with self.subTest(program="validator", opts=opts, value=value):
                        path.write_text(f"{line} {words} set=onchip:{value}\n")
                        errors, _ = validate_file(path)
                        self.assertIn(want, "\n".join(errors))
                    with self.subTest(program="runner", opts=opts, value=value):
                        out = io.StringIO()
                        with patch.object(sys, "argv", argv + args + ["--set", f"onchip:{value}"]), \
                                redirect_stdout(io.StringIO()), redirect_stderr(out):
                            with self.assertRaises(SystemExit) as refused:
                                cell.main()
                        self.assertEqual(refused.exception.code, 2)
                        self.assertIn(want, out.getvalue())

    def test_planner_refuses_onchip_on_an_older_build(self):
        one = row("llama.cpp", "gpu", NATIVE, **{"engine-build": "b11469-snapdragon", "set": "onchip:1"})
        with self.assertRaisesRegex(SystemExit, "requires llama.cpp b13642 or newer.*b11469-snapdragon"):
            campaign.planned_command(one, bench_phase="prefill")

    def test_the_lab_refuses_rows_that_ask_for_the_switch(self):
        with patch.object(sys, "path", [os.path.join(cell.ROOT, "android", "ddp"), *sys.path]):
            import run_ddp
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "onchip.cells"
            line = f"android llama.cpp org/m {NATIVE} file=m.gguf backend=gpu engine-build={self.BUILD}"
            for text, phone in ((line, self.PHONE), (line + " set=onchip:0", self.PHONE), (line + " set=onchip:1", None)):
                path.write_text(text + "\n")
                kept, skips = run_ddp.select_cells(path, "test-lab", None, all_runtimes=True, gpu="adreno", phone=phone)
                self.assertEqual(kept, [])
                self.assertEqual([why for _, why, _ in skips], ["The lab runner cannot verify OpenCL on-chip attention."])
            path.write_text(line + "\n")
            kept, skips = run_ddp.select_cells(path, "test-lab", None, all_runtimes=True, gpu="adreno")
            self.assertEqual((len(kept), skips), (1, []))

    def test_the_lab_names_the_onchip_row_in_a_refused_pair(self):
        with patch.object(sys, "path", [os.path.join(cell.ROOT, "android", "ddp"), *sys.path]):
            import run_ddp
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "onchip.cells"
            line = f"android llama.cpp org/m {NATIVE} file=m.gguf backend=gpu pair=old-new"
            old = line + " engine-build=b13368-snapdragon"
            new = line + " engine-build=b13642-snapdragon beside=b13642"
            path.write_text(f"{old}\n{new}\n")
            with self.assertRaises(SystemExit) as refused:
                run_ddp.select_cells(path, "test-lab", None, all_runtimes=True, gpu="adreno", phone=self.PHONE)
            self.assertIn("pair=old-new", str(refused.exception))
            self.assertIn(new, str(refused.exception))
            self.assertIn("The lab runner cannot verify OpenCL on-chip attention.", str(refused.exception))


class Commands(unittest.TestCase):
    def test_executorch_gets_four_threads_from_every_program_on_the_cpu(self):
        for task, model in ((SHORT, QWEN), (LONG, QWEN), (LONG, GEMMA), (NATIVE, QWEN)):
            command = cell.engine_command("executorch", "xnnpack", model, task, "/p.txt", 128, None, 2048)[0]
            self.assertEqual(command.count(" --cpu_threads=4"), 1, command)
            self.assertNotIn("--cpu_threads", cell.engine_command("executorch", "vulkan", model, task, "/p.txt", 128, None, 2048)[0])

    def test_another_count_of_one_phone_reaches_the_command_and_the_stamp_there_only(self):
        et = row("executorch", "xnnpack", SHORT, file="Qwen3-0.6B-x.pte")
        plan = lambda phone: campaign.planned_command(et, phone=phone)[0]  # noqa: E731
        with patch.dict(phone_settings.EXECUTORCH_CPU, {}, clear=True):
            before = plan(S26)
        self.assertIn(" --cpu_threads=4", before)
        with patch.dict(phone_settings.EXECUTORCH_CPU, {S26: {"threads": 6}}, clear=True):
            self.assertEqual(plan(S26), before.replace("--cpu_threads=4", "--cpu_threads=6"))
            self.assertIn(" --cpu_threads=4", plan(None))
            self.assertIn(" --cpu_threads=4", plan(PIXEL_8A))
            self.assertEqual([cell.executorch_stamp("xnnpack", phone)[-10:] for phone in (S26, PIXEL_8A, None)], ["+threads-6", "+threads-4", "+threads-4"])
            self.assertIsNone(phone_settings.threads("executorch", "vulkan", S26))
            self.assertEqual(phone_settings.threads("llama.cpp", None, S26), 4)

    def test_the_settings_file_names_counts_with_their_reason_and_no_phone_of_the_lab(self):
        """android/ddp builds and reads its commands without a phone's own count: an entry for a lab phone needs that part first."""
        with open(os.path.join(cell.ROOT, "android", "ddp", "devices.json"), encoding="utf-8") as fh:
            lab = fh.read()
        for phone, line in phone_settings.EXECUTORCH_CPU.items():
            self.assertEqual({"threads", "why"}, set(line), phone)
            self.assertIsInstance(line["threads"], int)
            self.assertNotIn(f'"{phone}"', lab)

    def test_llama_cpp_gets_four_threads_and_the_other_two_their_own(self):
        for task in (SHORT, LONG, NATIVE):
            for two_pass in (False, True):
                self.assertIn(" -t 4 ", cell.engine_command("llama.cpp", None, "/m.gguf", task, "/p.txt", 128, None, 2048,
                                                            two_pass=two_pass and task != NATIVE)[0])
        for runtime, model in (("litert-lm", "/m.litertlm"), ("onnxruntime-genai", "/m")):
            self.assertNotRegex(cell.engine_command(runtime, "cpu", model, LONG, "/p.txt", 256, None, 2048)[0], r"thread| -t ")

    def test_ubatch_reaches_every_llama_cpp_tool_of_the_plain_file_and_no_other_row(self):
        for task in (SHORT, LONG, NATIVE):
            old, new = (campaign.planned_command(row("llama.cpp", task=task, **opts))[0] for opts in ({}, {"ubatch": "60"}))
            self.assertNotIn("-ub", old)
            self.assertEqual(new, old.replace(" -t 4 ", " -t 4 -ub 60 "), task)
            self.assertEqual(new.count(" -ub 60 "), 1, new)
        for phase in cell.LLAMA_BENCH_PHASES:       # a protocol row's two launches
            self.assertIn(" -t 4 -ub 60 ", cell.engine_command("llama.cpp", None, "/m.gguf", NATIVE, None, None, None, None,
                                                               bench_phase=phase, ubatch=60)[0])
        beside = {"engine-build": "b13642", "beside": "b13642"}      # the plain file of a newer release, in its own folder
        old, new = (campaign.planned_command(row("llama.cpp", task=LONG, **beside, **opts))[0] for opts in ({}, {"ubatch": "60"}))
        self.assertEqual(new, old.replace(" -t 4 ", " -t 4 -ub 60 "))
        self.assertIn("/engines/b13642/bin", new)
        for runtime, opts in (("llama.cpp", {"engine-build": "b13368-snapdragon"}), ("litert-lm", {"backend": "cpu"}),
                              ("llama.cpp", {"engine-build": "b13368-snapdragon", "backend": "gpu"})):
            with self.assertRaises(SystemExit):
                campaign.planned_command(row(runtime, task=NATIVE, ubatch="60", **opts))

    def test_the_checker_takes_ubatch_on_a_row_the_runner_takes(self):
        import validate_cells
        head = "android llama.cpp o/m native-benchmark-1024x256 file=m-Q4_K_M.gguf ubatch="
        for line, red in ((head + "60", 0), (head + "0", 1), (head + "60 engine-build=b13368-snapdragon", 1),
                          (head + "60 engine-build=b13368-snapdragon backend=gpu", 1),
                          ("android litert-lm o/m native-benchmark-1024x256 backend=cpu file=m.litertlm ubatch=60", 1)):
            with tempfile.TemporaryDirectory() as d:
                path = Path(d) / "x.cells"
                path.write_text(line + "\n")
                self.assertEqual(sum("ubatch=" in e for e in validate_cells.validate_file(str(path))[0]), red, line)

    def test_a_phones_mask_is_for_every_engine_that_does_not_set_its_cores(self):
        rows = [row("llama.cpp"), row("executorch", "xnnpack", file="Qwen3-0.6B.pte"), row("onnxruntime-genai", "cpu", file="a/b")]
        litert = [row("litert-lm", backend, file="m.litertlm") for backend in ("cpu", "gpu")]
        with patch.object(campaign, "CPU_MASK", "f0"):
            for phone in (PIXEL_8A, S26, None):
                for one in rows:
                    self.assertIn(" taskset f0 ", campaign.planned_command(one, phone=phone)[0])
            for one in litert:
                self.assertNotIn("taskset", campaign.planned_command(one, phone=PIXEL_8A)[0])
                # nothing sets LiteRT-LM's cores there: a mask found for that phone holds for it too
                self.assertIn(" taskset f0 ", campaign.planned_command(one, phone=S26)[0])
        with patch.object(campaign, "CPU_MASK", ""):
            for one in rows + litert:
                self.assertNotIn("taskset", campaign.planned_command(one, phone=S26)[0])

    def test_without_a_mask_from_the_caller_a_phone_gets_its_own(self):
        for phone, want in ((S26, ""), (PIXEL_8A, "f0"), (PIXEL_11_PRO, ""), ("SM-S942B", ""), ("Some Phone", ""), (None, "")):
            self.assertEqual(phone_settings.cpu_mask("llama.cpp", phone), want, phone)
            self.assertEqual(phone_settings.cpu_mask("litert-lm", phone), "", phone)
            self.assertEqual(phone_settings.cpu_mask("llama.cpp", phone, "ff"), "ff", phone)
            with patch.object(campaign, "CPU_MASK", None):
                command = campaign.planned_command(row("llama.cpp"), phone=phone)[0]
            self.assertEqual(" taskset f0 " in command, want == "f0", command)
            self.assertEqual("taskset" in command, bool(want), command)

    def test_the_printed_line_tells_a_known_phone_from_an_unknown_one(self):
        for runtime, phone, want in (("llama.cpp", PIXEL_8A, "taskset f0, as this bench measures this phone"), ("llama.cpp", S26, "no mask, as this bench measures"),
                                     ("llama.cpp", "SM-S942B", "no mask, because this bench has not measured this phone"),
                                     ("litert-lm", PIXEL_8A, "no mask, LiteRT-LM sets its own cores")):
            self.assertIn(want, phone_settings.mask_words(runtime, phone))

    def test_the_masks_of_our_phones(self):
        with open(phone_settings.SCHEDULE, encoding="utf-8") as fh:
            devices = json.load(fh)["devices"]
        self.assertEqual({key: dev["cpu_mask"] for key, dev in devices.items() if "cpu_mask" in dev},
                         {"s26": "", "pixel8a": "f0", "pixel11pro": ""})
        self.assertLessEqual(set(phone_settings.LITERT_SETS_ITS_CORES), {dev["identifier"] for dev in devices.values()})

    def test_a_plan_finds_its_phone_by_the_serial(self):
        with patch.object(device_ids, "load", return_value={"pixel8a": {"serial": "MADE-UP-8A"}}):
            self.assertEqual(phone_settings.phone_of("MADE-UP-8A"), PIXEL_8A)
            self.assertIsNone(phone_settings.phone_of("ANOTHER"))
        self.assertIsNone(phone_settings.phone_of(None))

    def test_only_an_anchor_row_on_the_cpu_waits_less(self):
        def passed(one):
            with patch.object(campaign.subprocess, "call", return_value=0) as call, tempfile.TemporaryDirectory() as tmp, \
                    patch("builtins.print"):
                campaign.run_cell_once(one, tmp, 1)
            cmd = call.call_args.args[0]
            return cmd[cmd.index("--clock-wait") + 1] if "--clock-wait" in cmd else None
        self.assertEqual(passed(row("llama.cpp", anchor="1")), str(phone_settings.ANCHOR_CLOCK_WAIT))
        self.assertIsNone(passed(row("llama.cpp")))
        self.assertIsNone(passed(row("litert-lm", "gpu", anchor="1")))

    def test_the_same_numbers_stand_where_they_are_read(self):
        # the start an order asks for
        self.assertAlmostEqual(1 - phone_settings.CLOCK_BACK, render_leaderboard.START_DROP / 100)
        # the threads an order asks for: the number each engine is given here, no number for the others
        self.assertLessEqual(set(phone_settings.THREADS), set(render_leaderboard.THREADS))
        for engine, asked in render_leaderboard.THREADS.items():
            given = phone_settings.threads(engine, "cpu")
            self.assertEqual(asked, (str(given),)) if given else self.assertIn("default", asked, engine)


class Records(unittest.TestCase):
    """run_cell.main with stand-ins for the phone: the launch and the records it leaves."""

    def run_main(self, args, console=bench, phone=S26, mask="", temperatures=(27.5,), ceilings=({},), env=(),
                 adb_output="present"):
        tmp = tempfile.TemporaryDirectory(prefix="phone-settings-")
        self.addCleanup(tmp.cleanup)
        folder = Path(tmp.name)
        model = folder / "model.gguf"
        model.write_bytes(b"offline fixture")
        temps, caps, clock = list(temperatures), list(ceilings), [1_000_000.0]

        def sleep(seconds):
            clock[0] += seconds

        def battery(_serial):
            return {"batteryLevel": 0.9, "batteryState": "charging", "temperatureC": temps.pop(0) if len(temps) > 1 else temps[0]}

        def launch(cmd, _binary, _serial, _timeout, engine_env, **_):
            text = console(cmd, engine_env) if callable(console) else console
            return "===ENGINE_OUTPUT===\n" + text + "EXIT_CODE=0\n", 0, 371.0

        argv = ["run_cell", "--model-id", "fixture/model", "--runs", "1", "--file", str(model), "--out", str(folder),
                "--serial", "NEVER-CONNECT", *args]
        with patch.object(sys, "argv", argv), patch.dict(os.environ), patch.object(cell, "CPU_MASK", mask), \
             patch.object(cell, "ensure_model", return_value=("/fixture/model.gguf", str(model))), \
             patch.object(cell, "push_prompt", return_value=("/fixture/prompt", 128)), \
             patch.object(cell, "push_two_pass", return_value={}), \
             patch.object(cell, "observed_engine", return_value=("b13368", "fixture-sha")), \
             patch.object(cell, "adb", return_value=adb_output, side_effect=adb_output if callable(adb_output) else None), \
             patch.object(cell, "device_info", return_value={"systemName": "Android", "modelIdentifier": phone}), \
             patch.object(cell, "thermal_status", return_value=(0, "nominal")), \
             patch.object(cell, "screen_conditions", return_value={"screen": "on-usb", "screenSource": "measured"}), \
             patch.object(cell, "battery", side_effect=battery), \
             patch.object(cell, "cpu_policies", side_effect=lambda _: caps.pop(0) if len(caps) > 1 else caps[0]), \
             patch.object(cell.time, "sleep", side_effect=sleep), patch.object(cell.time, "time", side_effect=lambda: clock[0]), \
             patch.object(cell, "run_once", side_effect=launch) as run, patch("builtins.print"):
            for name in ("BENCH_SESSION_DEADLINE", "CPUCAP_WAIT"):
                os.environ.pop(name, None)
            os.environ.update(env)
            with patch.object(cell, "CPUCAP_WAIT", int(dict(env).get("CPUCAP_WAIT", 300))):
                cell.main()
        rows = [json.loads(p.read_text()) for p in sorted(folder.glob("*.json"))]
        return rows, run.call_args_list, folder

    def test_the_gpu_default_uses_the_live_model_name_and_records_the_programs(self):
        phone, build = LlamaOnTheGpu.PHONE, LlamaOnTheGpu.BUILD
        plain = ["--runtime", "llama.cpp", "--backend", "gpu", "--engine-build", build, "--task", NATIVE]

        def console(cmd, env):
            tests = [dict(test, devices="GPUOpenCL", backends="OpenCL,HTP", n_gpu_layers=99) for test in json.loads(bench(cmd))]
            kernel = ""
            if {"GGML_OPENCL_FA_GMEM=1", "GGML_OPENCL_KERNEL_CACHE_DEBUG=1"} <= set(env.split()):
                kernel = "ggml_opencl: fa_cache HIT ms=1 ok=1 tag=kernel_flash_attn_gmem\n"
            return kernel + json.dumps(tests) + "\n"

        with patch.dict(phone_settings.LLAMA_GPU, {phone: {"from": "b13642"}}, clear=True):
            for extra, value in (([], "1"), (["--set", "onchip:0"], "0")):
                rows, runs, _ = self.run_main(plain + extra, phone=phone, console=console)
                self.assertEqual(len(runs), 2)
                self.assertTrue(all(f"GGML_OPENCL_FA_GMEM={value}" in run.args[4] for run in runs))
                (record,) = rows
                c = record["conditions"]
                self.assertEqual(c["engineSettings"]["GGML_OPENCL_FA_GMEM"], value)
                self.assertEqual(c["engineSettings"]["GGML_OPENCL_KERNEL_CACHE_DEBUG"], "1")
                self.assertEqual(c.get("settings"), extra[-1] if extra else None)
                self.assertEqual(c.get("openclFaGmem"), ["kernel_flash_attn_gmem"] if value == "1" else None)
                self.assertFalse(c.get("protocolFlags"), c.get("protocolFlags"))

    def test_cache_switch(self):
        args = ["--runtime", "llama.cpp", "--backend", "gpu", "--engine-build", LlamaOnTheGpu.BUILD, "--task", SHORT]
        console = ("llama_prepare_model_devices: using device GPUOpenCL (Adreno)\n"
                   "load_tensors: offloaded 29/29 layers to GPU\nload_tensors: OpenCL model buffer size = 372.75 MiB\n"
                   "ggml_opencl: compiling kernel_flash_attn_gmem\n" +
                   Path(cell.ROOT, "android/bench/testdata/llama/two-pass-b13368-stories260k-short-chat.console.txt").read_text())

        markers = set()

        def adb(cmd, serial):
            if "&& touch " in cmd[1]:
                markers.add(cmd[1].split()[-1])
            if "*.clbin" in cmd[1] and cmd[1].split()[1] not in markers:
                return "absent"
            return "present"

        with patch.object(cell, "TWO_PASS", True):
            self.run_main(args, phone="Other", console=console.replace("gmem", "other"), adb_output=adb)
            rows, runs, _ = self.run_main(args + ["--set", "onchip:1"], phone="Other", console=console, adb_output=adb)
            self.assertEqual(len(runs), 2)
            self.assertEqual([r["metrics"]["firstEver"] for r in rows], [True, True, False, False])
            self.assertEqual(len(markers), 2)
            self.assertEqual(sum(m.endswith(".onchip.cachebuilt") for m in markers), 1)      # the other side's name is the one that the phones have already
            _, again, _ = self.run_main(args + ["--set", "onchip:1"], phone="Other", console=console, adb_output=adb)
            self.assertEqual(len(again), 1)

    def test_trial_microbatch(self):
        args = ["--runtime", "llama.cpp", "--backend", "gpu", "--engine-build", LlamaOnTheGpu.BUILD,
                "--task", SHORT, "--set", "onchip:1+ubatch:512"]
        console = Path(cell.ROOT, "android/bench/testdata/llama/two-pass-b13368-stories260k-short-chat.console.txt").read_text()
        with patch.object(cell, "TWO_PASS", True):
            rows, runs, _ = self.run_main(args, phone="Other", console=console)
        self.assertIn("-ub 512", runs[0].args[0])
        self.assertEqual([r["conditions"]["ubatch"] for r in rows], [512, 512])

    def test_the_server_cache_warmup_uses_the_phone_setting(self):
        phone, build = LlamaOnTheGpu.PHONE, LlamaOnTheGpu.BUILD
        args = ["--runtime", "llama.cpp", "--backend", "gpu", "--engine-build", build, "--task", SHORT]
        console = Path(cell.ROOT, "android/bench/testdata/llama/two-pass-b13368-stories260k-short-chat.console.txt").read_text()
        with patch.dict(phone_settings.LLAMA_GPU, {phone: {"from": "b13642"}}, clear=True), patch.object(cell, "TWO_PASS", True):
            _, runs, _ = self.run_main(args, phone=phone, console=console, adb_output="absent")
        self.assertEqual(len(runs), 2)
        self.assertTrue(all(run.args[1] == "llama-server" and
                            {"GGML_OPENCL_FA_GMEM=1", "GGML_OPENCL_KERNEL_CACHE_DEBUG=1"} <= set(run.args[4].split())
                            for run in runs))

    def test_the_launch_and_its_record_have_the_mask_of_the_engine(self):
        for args, phone, want in ((["--runtime", "llama.cpp", "--task", SHORT], PIXEL_8A, "f0"),
                                  (["--runtime", "llama.cpp", "--task", NATIVE], PIXEL_8A, "f0"),
                                  (["--runtime", "litert-lm", "--backend", "cpu", "--task", SHORT], PIXEL_8A, ""),
                                  (["--runtime", "litert-lm", "--backend", "gpu", "--task", LONG], PIXEL_8A, ""),
                                  (["--runtime", "litert-lm", "--backend", "cpu", "--task", SHORT], S26, "f0")):
            rows, runs, _ = self.run_main(args, phone=phone, mask="f0")
            self.assertEqual({r.kwargs["mask"] for r in runs}, {want}, (args, phone))
            self.assertEqual({r["conditions"]["cpuAffinity"] for r in rows}, {"taskset f0" if want else "none"}, (args, phone))
        for phone, want in ((PIXEL_8A, "f0"), (S26, ""), ("Some Phone", "")):   # nobody sets BENCH_CPU_MASK
            rows, runs, _ = self.run_main(["--runtime", "llama.cpp", "--task", SHORT], phone=phone, mask=None)
            self.assertEqual({r.kwargs["mask"] for r in runs}, {want}, phone)
            self.assertEqual({r["conditions"]["cpuAffinity"] for r in rows}, {"taskset f0" if want else "none"}, phone)

    def test_the_record_says_ubatch(self):
        for task in (NATIVE, SHORT):
            for more, want in (([], None), (["--ubatch", "60"], 60)):
                rows, _, _ = self.run_main(["--runtime", "llama.cpp", "--task", task, *more], phone=PIXEL_8A, mask="f0")
                self.assertEqual({r["conditions"].get("ubatch") for r in rows}, {want}, (task, more))

    def test_a_record_names_the_cores_and_the_threads_an_order_asks_for(self):
        for args, phone, mask, threads in ((["--runtime", "llama.cpp", "--task", SHORT], PIXEL_8A, "f0", "4"),
                                           (["--runtime", "llama.cpp", "--task", NATIVE], PIXEL_8A, "f0", "4"),
                                           (["--runtime", "litert-lm", "--backend", "cpu", "--task", SHORT], PIXEL_8A, "none", "default"),
                                           (["--runtime", "litert-lm", "--backend", "cpu", "--task", NATIVE], PIXEL_8A, "none", "default"),
                                           (["--runtime", "litert-lm", "--backend", "gpu", "--task", NATIVE], PIXEL_8A, "none", "default"),
                                           (["--runtime", "litert-lm", "--backend", "cpu", "--task", SHORT], S26, "f0", "default")):
            rows, _, _ = self.run_main(args, phone=phone, mask="f0", console=bench if "llama.cpp" in args else LITERT_BENCH)
            self.assertTrue(rows)
            for r in rows:
                c = r["conditions"]
                self.assertEqual(c["cpuSetupForm"], cell.CPU_SETUP_FORM)
                self.assertTrue(all(x["engineCommand"] for x in c.get("launches") or [c]), args)
                self.assertEqual(build_summary.cpu_setup_of(r), (mask, threads), (args, phone))
                self.assertIn(threads, render_leaderboard.THREADS[args[1]])

    def test_a_cpu_launch_waits_for_the_clock(self):
        args = ["--runtime", "llama.cpp", "--task", NATIVE]
        low, full = ({"policy0": {"hw": 3628800, "max": now}} for now in (2400000, 3628800))
        near = {"policy0": {"hw": 3628800, "max": 3456000}, "policy6": {"hw": 4742400, "max": 4512000}}  # both 95 %

        def waits(**kw):
            (one,), _, folder = self.run_main(kw.pop("args", args), **kw)
            return [x["clockWait"] for x in one["conditions"]["launches"]], one["conditions"].get("protocolFlags") or [], folder
        # each of llama-bench's two launches waits for itself
        got, flags, _ = waits(ceilings=[low] * 40 + [full, low, full])
        self.assertEqual([x["waitedSeconds"] for x in got], [400.0, 10.0])
        self.assertEqual((got[0]["limitSeconds"], got[0]["timedOut"], flags), (1200, False, []))
        # a phone that never comes back: the launch runs after 20 minutes and says so
        got, flags, folder = waits(ceilings=[low])
        self.assertEqual(got[0], {"waitedSeconds": 1200.0, "limitSeconds": 1200, "timedOut": True})
        self.assertEqual(flags, ["cpu-capped-at-start"])
        self.assertIn("cpu cap gate timeout after 1200s", (folder / "THERMAL_GATE.txt").read_text())
        # 95 % of each maximum is back; an anchor row waits less; the environment's limit holds for all
        self.assertEqual(waits(ceilings=[near])[0][0]["waitedSeconds"], 0.0)
        self.assertEqual(waits(ceilings=[low], args=args + ["--clock-wait", "240"])[0][0]["waitedSeconds"], 240.0)
        self.assertEqual(waits(ceilings=[low], env={"CPUCAP_WAIT": "20"})[0][0]["waitedSeconds"], 20.0)

    def test_a_gpu_launch_waits_as_before(self):
        with patch.object(cell, "wait_cpu_uncapped", return_value=False) as wait:
            rows, _, _ = self.run_main(["--runtime", "litert-lm", "--backend", "gpu", "--task", SHORT])
        self.assertEqual({c.args[2:] for c in wait.call_args_list}, {(300, 1.0)})
        self.assertTrue(rows and all("clockWait" not in r["conditions"] for r in rows))

    def test_the_wait_is_in_both_records_of_a_launch_of_two_passes(self):
        rows, _, _ = self.run_main(["--runtime", "llama.cpp", "--task", LONG, "--context-tokens", "2048"])
        self.assertEqual([r["conditions"]["clockWait"]["waitedSeconds"] for r in rows], [0.0, 0.0])

    def test_the_batterys_temperature_is_in_every_record(self):
        (one,), _, _ = self.run_main(["--runtime", "llama.cpp", "--task", NATIVE], temperatures=(31.0, 32.5, 34.0))
        c = one["conditions"]
        self.assertEqual((c["batteryTemperatureInitialC"], c["batteryTemperatureFinalC"]), (31.0, 34.0))
        self.assertEqual([x["batteryTemperatureInitialC"] for x in c["launches"]], [31.0, 32.5])


if __name__ == "__main__":
    unittest.main()

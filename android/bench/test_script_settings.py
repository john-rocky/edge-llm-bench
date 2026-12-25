#!/usr/bin/env python3
"""A Snapdragon build of llama.cpp runs with what its own release's start script passes (scripts/snapdragon/run.py at that tag):
the threads and the Hexagon poll value beside the build in android/engine-pins.json. No device, no adb, no network."""
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import run_cell as cell  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
# read in scripts/snapdragon/run.py at each tag: (the number behind "-t", the default of --hex-oppoll; None = it sets no variable)
SCRIPT = {"b11469": (6, "1"), "b11721": (6, "1"), "b12110": (6, "1"), "b12986": (6, None), "b13098": (6, None), "b13132": (6, None),
          "b13368": (4, None), "b13642": (4, None)}
TASKS = (("short-chat", False), ("short-chat", True), ("long-context-1024-gen256", True), ("native-benchmark-1024x256", False))


def registry():
    return {tag: entry for tag, entry in json.loads((ROOT / "android/engine-pins.json").read_text())["llama.cpp"].items()
            if tag.endswith("-snapdragon")}


def problem(tag, entry):
    """What is wrong with the two values of a build's entry, "" when nothing is. A release that is not in SCRIPT was entered by a program,
    which read them in that release's own script: then the form is all that can be held here. An entry without them is a build for the CPU
    alone; test_every_list_names_a_build_that_has_them holds that no list runs it elsewhere."""
    said, known = entry.get("script_settings"), SCRIPT.get(tag.removesuffix("-snapdragon"))
    if known:
        return "" if said == {"threads": known[0], "GGML_HEXAGON_OPPOLL": known[1]} else f"{tag}: {said}, its script passes {known}"
    if said is None:
        return ""
    threads, poll = said.get("threads"), said.get("GGML_HEXAGON_OPPOLL", "")
    right = set(said) == {"threads", "GGML_HEXAGON_OPPOLL"} and type(threads) is int and threads > 0 and (
        poll is None or type(poll) is str and re.fullmatch(r"\d+", poll))
    return "" if right else f"{tag}: {said} is not a number of threads and a poll value"


def command(tag, task, two_pass, backend):
    return cell.engine_command("llama.cpp", backend, "/m/x.gguf", task, "/p/x.txt", 128, None, 2048,
                               engine_dir=f"{cell.ENGINES_DIR}/{tag}", two_pass=two_pass)[0]


class ScriptSettingsTests(unittest.TestCase):
    def setUp(self):    # the repository's own registry, whatever the caller's environment names
        env = patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        for name in ("BENCH_TEST_PINS", "BENCH_EXTRA_PINS"):
            os.environ.pop(name, None)

    def test_the_registry_says_what_each_releases_script_passes(self):
        self.assertIn("b13368-snapdragon", registry())
        self.assertEqual([said for tag, entry in registry().items() if (said := problem(tag, entry))], [])

    def test_a_new_releases_entry_is_held_to_its_form(self):
        def said(tag, **values):
            return problem(tag, {"script_settings": values} if values else {})
        new, old = "b99999-snapdragon", "b13368-snapdragon"
        for poll in (None, "0", "1", "20"):
            self.assertEqual(said(new, threads=4, GGML_HEXAGON_OPPOLL=poll), "")
        self.assertEqual(said(new), "", "a build for the CPU alone")
        for wrong in (dict(threads="4", GGML_HEXAGON_OPPOLL=None), dict(threads=0, GGML_HEXAGON_OPPOLL=None), dict(threads=4),
                      dict(threads=4, GGML_HEXAGON_OPPOLL=1), dict(threads=4, GGML_HEXAGON_OPPOLL="on"),
                      dict(threads=4, GGML_HEXAGON_OPPOLL=None, more=1), dict(GGML_HEXAGON_OPPOLL="1")):
            self.assertIn("is not a number of threads and a poll value", said(new, **wrong), wrong)
        # a release whose script was read by hand stays compared with what it says
        self.assertEqual(said(old, threads=4, GGML_HEXAGON_OPPOLL=None), "")
        self.assertIn("its script passes", said(old, threads=6, GGML_HEXAGON_OPPOLL=None))
        self.assertIn("its script passes", said(old))

    def test_every_launch_and_its_record_have_the_builds_own_values(self):
        for tag, entry in registry().items():
            if "script_settings" not in entry:
                self.assertRaises(cell.NoScriptSettings, command, tag, "short-chat", True, "gpu")
                continue
            threads, poll = entry["script_settings"]["threads"], entry["script_settings"]["GGML_HEXAGON_OPPOLL"]
            for backend in ("gpu", "npu"):
                for task, two_pass in TASKS:
                    said = re.findall(r" -t (\d+)\b", command(tag, task, two_pass, backend))
                    self.assertEqual(said, [str(threads)], (tag, backend, task, two_pass))
                env = cell.launch_env(f"{cell.ENGINES_DIR}/{tag}", backend).split()
                self.assertEqual([word for word in env if word.startswith("GGML_HEXAGON_OPPOLL=")],
                                 [f"GGML_HEXAGON_OPPOLL={poll}"] if poll else [], (tag, backend))
                for task, two_pass in TASKS:
                    ran = f"{' '.join(env)} {command(tag, task, two_pass, backend)}"
                    self.assertEqual(cell.script_conditions(ran), {"threads": threads, "hexagonOpPoll": int(poll) if poll else "engine default"})

    def test_a_record_says_what_ran_not_what_the_registry_says_now(self):
        # a lab job of b13368 planned before this table, written into records after it
        ran = f"{cell.launch_env(f'{cell.ENGINES_DIR}/b11469-snapdragon', 'gpu')} {command('b11469-snapdragon', *TASKS[3], 'gpu')}"
        self.assertEqual(cell.script_conditions(ran.replace("b11469", "b13368")), {"threads": 6, "hexagonOpPoll": 1})

    def test_a_build_without_them_is_not_launched(self):
        for start in (lambda: command("b1-snapdragon", "short-chat", True, "gpu"), lambda: command("b1-snapdragon", *TASKS[3], "npu"),
                      lambda: cell.launch_env(f"{cell.ENGINES_DIR}/b1-snapdragon", "gpu")):
            with self.assertRaises(cell.NoScriptSettings) as stop:
                start()
            for word in ("b1-snapdragon", "script_settings", "scripts/snapdragon/run.py", "android/engine-pins.json"):
                self.assertIn(word, str(stop.exception))
        # on the CPU nothing of the script is used: the bench's own thread count
        self.assertIn(" -t 4 ", command("b1-snapdragon", "short-chat", True, None))

    def test_half_an_entry_is_none(self):
        for half in ({"threads": 4}, {"GGML_HEXAGON_OPPOLL": None}, {}):
            with patch.object(cell, "load_pins", lambda *_: {"llama.cpp": {"b1-snapdragon": {"script_settings": half}}}):
                self.assertRaises(cell.NoScriptSettings, cell.script_settings, f"{cell.ENGINES_DIR}/b1-snapdragon")

    def test_another_harness_states_them_for_its_own_build(self):
        with tempfile.TemporaryDirectory() as tmp:
            extra = Path(tmp, "extra.json")
            extra.write_text(json.dumps({"llama.cpp": {"src-1-snapdragon": {"script_settings": {"threads": 5, "GGML_HEXAGON_OPPOLL": "20"}}}}))
            os.environ["BENCH_EXTRA_PINS"] = str(extra)
            self.assertIn(" -t 5 ", command("src-1-snapdragon", "short-chat", True, "gpu"))
            self.assertIn(" GGML_HEXAGON_OPPOLL=20 ", cell.launch_env(f"{cell.ENGINES_DIR}/src-1-snapdragon", "gpu"))

    def test_every_list_names_a_build_that_has_them(self):
        """Builds that this registry does not hold are another harness's (BENCH_EXTRA_PINS)."""
        pins, rows = registry(), 0
        for path in sorted((ROOT / "matrices").glob("*.cells")):
            for line in path.read_text().splitlines():
                tag = re.search(r"^android llama\.cpp .* engine-build=(\S+-snapdragon)\b", line)
                if tag and re.search(r" backend=(gpu|npu)\b", line) and tag[1] in pins:
                    rows += 1
                    self.assertIn("script_settings", pins[tag[1]], f"{path.name}: {line}")
        self.assertGreater(rows, 100)

    def test_the_fetch_script_reads_them_from_the_releases_own_script(self):
        """android/scripts/fetch_llama_android.sh on a folder that is unpacked already; curl is a stand-in that has no network."""
        poll = 'parser.add_argument("--hex-oppoll", default=%s, help="x")\nset_env("GGML_HEXAGON_OPPOLL", args.hex_oppoll)\n'
        text = poll + '            cmd_args += ["-t", "%s"]\n'
        old = {"threads": 9, "GGML_HEXAGON_OPPOLL": None}
        kernels = "libadreno-opencl-kernels.so"
        for script, before, want in ((text % ('"1"', 6), None, {"threads": 6, "GGML_HEXAGON_OPPOLL": "1"}),
                                     (text % ("None", 4), old, {"threads": 4, "GGML_HEXAGON_OPPOLL": None}),
                                     (poll % "None", None, None),       # no thread count in it: not guessed
                                     (None, old, old), (None, None, None)):
            with self.subTest(script=script, before=before), tempfile.TemporaryDirectory() as tmp:
                folder = Path(tmp, "bin", "llama-b7-snapdragon")
                for name in ["bin/llama-bench", "bin/llama-cli", "bin/llama-server"] + ["lib/" + lib for lib in (
                        "libggml-hexagon.so libggml-htp-v81.so libggml-opencl.so libggml-cpu.so libllama.so libllama-cli-impl.so "
                        "libllama-server-impl.so libllama-bench-impl.so " + (kernels if before else "")).split()]:
                    (folder / name).parent.mkdir(parents=True, exist_ok=True)
                    (folder / name).write_text(name)
                    (folder / name).chmod(0o755)
                pins = Path(tmp, "pins.json")
                pins.write_text(json.dumps({"llama.cpp": {"b7-snapdragon": {"script_settings": before}} if before else {}}))
                curl = Path(tmp, "path", "curl")
                curl.parent.mkdir()
                Path(tmp, "run.py").write_text(script or "")
                curl.write_text("#!/bin/bash\n" + ("exit 22\n" if script is None else
                                f'case "$*" in *raw.githubusercontent.com/ggml-org/llama.cpp/b7/scripts/snapdragon/run.py*) ;; *) exit 9;; esac\n'
                                f'while [ $# -gt 0 ]; do [ "$1" = -o ] && cp "{tmp}/run.py" "$2"; shift; done\n'))
                curl.chmod(0o755)
                ran = subprocess.run(["bash", str(ROOT / "android/scripts/fetch_llama_android.sh")], capture_output=True, text=True, env=dict(
                    os.environ, PATH=f"{curl.parent}:{os.environ['PATH']}", LLAMA_TAG="b7", LLAMA_FLAVOR="snapdragon",
                    BENCH_BIN_ROOT=str(Path(tmp, "bin")), LLAMA_PINS_FILE=str(pins)))
                self.assertEqual(ran.returncode, 0, ran.stderr)
                self.assertEqual(json.loads(pins.read_text())["llama.cpp"]["b7-snapdragon"].get("script_settings"), want)
                self.assertEqual("is not launched on the GPU or the NPU" in ran.stdout, want is None, ran.stdout)
                # an archive without Qualcomm's kernel library says so, and one with it has the library in its entry
                self.assertEqual([x for x in ran.stdout.splitlines() if x.startswith("note: ")], [] if before else [
                    f"note: llama-b7-bin-android-arm64-snapdragon.tar.gz has no lib/{kernels} (Qualcomm's kernels for the Adreno GPU, in llama.cpp's releases from "
                    "b13400 on): a GPU row reads the prompt with the built-in kernels"])
                self.assertEqual(kernels in json.loads(pins.read_text())["llama.cpp"]["b7-snapdragon"]["so_files"], bool(before))


if __name__ == "__main__":
    unittest.main()

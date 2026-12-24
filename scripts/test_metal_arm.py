#!/usr/bin/env python3
"""LiteRT-LM on a Mac in two libraries of one release: the released one (WebGPU) and the Metal build of the release's source.

Both stamp the same runtime, version and model file, and only engineArtifact tells them apart. A record of the one must never stand in
a number, an order or a history of the other, and a row of the build says what it is.

  python3 scripts/test_metal_arm.py
"""
import csv
import datetime
import io
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts" / "history_page"))

import bench_common
import build_summary
import compare
import dashboard_job
import history
import mac_program
import render_dashboard
import render_dashboard_html
import render_leaderboard as rl
import session_check
import validate_cells

patch.object(rl.public_files, "not_public", return_value="").start()      # the made-up records name files that no table has

RELEASE = "v0.21.0"
ZIP = "CLiteRTLM_mac.xcframework.zip@v0.21.0 sha256:66eaa42d"
METAL = ("built from LiteRT-LM v0.21.0 (a38b9962f), target //c:litert-lm, flags --config=macos_arm64 -c opt "
         "--//runtime/executor:gpu_accelerator=metal, sha256 as built:55a4cc60")
# as ios/BenchmarkApp/scripts/release/make_variant.py writes it
VARIANT = ("built from LiteRT-LM tag v0.21.0 (a38b9962f), target //swift:CLiteRTLM_dylib, flags --config=macos_arm64 -c opt "
           "--//runtime/executor:gpu_accelerator=metal; one test rule's attribute line removed from swift/BUILD so that the package loads "
           "(no library source changed); GPU backend Metal; libCLiteRTLM_mac.dylib sha256:8d3d78f5")
MODEL, FILE = "litert-community/Qwen3-0.6B", "Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm"
GGUF = ("ggml-org/Qwen3-0.6B-GGUF", "Qwen3-0.6B-Q4_0.gguf")
WORDS = "Metal build of the release's source (the released package runs on WebGPU, which uses Metal underneath)"
REPLY = "On-device AI runs a language model on the phone itself: it works offline, keeps private data local and answers without a network."
LINE = f"mac litert-lm {MODEL} short-chat context-tokens=2048"
METAL_LINE = f"{LINE} engine-build={RELEASE}-metal"
RIVAL = f"mac llama.cpp {GGUF[0]} short-chat context-tokens=2048"


def record(name, run, decode, day="2026-12-24", runtime="litert-lm", artifact=ZIP, version=RELEASE, system="macOS", task="short-chat"):
    repo, file = GGUF if runtime == "llama.cpp" else (MODEL, FILE)
    return {"schemaVersion": 1, "id": f"{name}-{day}-{run}", "runtime": runtime, "engineVersion": version, "engineArtifact": artifact,
            "task": task, "timestamp": f"{day}T03:{len(name):02d}:{run:02d}Z",
            "model": {"id": repo, "primaryFile": file, "quantization": "INT4"},
            "device": {"modelIdentifier": "Mac16,9" if system == "macOS" else "iPhone19,2", "systemName": system, "systemVersion": "27.0"},
            "conditions": {"run": run, "runs": 4}, "outputSample": REPLY,
            "metrics": {"coldRun": run == 1, "promptTokensPerSecond": decode * 10, "decodeTokensPerSecond": decode, "firstTokenLatencyMS": 50,
                        "promptTokenCount": 19, "generatedTokenCount": 128, "contextTokensConfigured": 2048, "harnessStamp": "h",
                        "initialThermalState": "nominal", "memoryMedianMB": 900}}


class MetalArm(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve()
        self.raw = self.root / "results" / "raw"

    def sitting(self, campaign, *sides, **changes):
        """One set of runs: sides = (name, decode, {what the records say}), each a file of its own."""
        folder = self.raw / campaign
        folder.mkdir(parents=True, exist_ok=True)
        for name, decode, says in sides:
            lines = [json.dumps(record(name, run, decode + run / 10, **{**changes, **says})) for run in (1, 2, 3, 4)]
            (folder / f"{name}.jsonl").write_text("\n".join(lines) + "\n")

    def both(self, **changes):
        self.sitting("2026-12-24-dashboard-v1-mac", ("released", 100, {}), ("built", 130, {"artifact": METAL}),
                     ("llama", 115, {"runtime": "llama.cpp", "artifact": "llama-b13368", "version": "b13368"}), **changes)

    def summary(self):
        out = self.root / "results" / "summary"
        with patch.object(build_summary, "ROOT", str(self.root)):
            build_summary.main(["--raw-dir", str(self.raw), "--out-dir", str(out)])
        with open(out / "device-runs.csv", newline="") as fh:
            return list(csv.DictReader(fh))

    def dashboard(self, *lines):
        self.summary()
        cells = self.root / "mac.cells"
        cells.write_text("\n".join(lines) + "\n")
        self.assertEqual(validate_cells.validate_file(str(cells))[0], [])
        out = self.root / "dash"
        self.assertEqual(render_dashboard.main([
            "--cells", str(cells), "--summary-csv", str(self.root / "results/summary/device-runs.csv"), "--raw-dir", str(self.raw),
            "--schedule", str(self.root / "none.json"), "--md", str(out / "DASHBOARD.md"), "--out-dir", str(out)]), 0)
        return json.loads((out / "dashboard-v1.json").read_text())["cells"], (out / "DASHBOARD.md").read_text()

    # ---------------------------------------------------------------- the summary

    def test_the_summary_names_two_arms_for_one_file(self):
        self.both()
        rows = self.summary()
        found = {arm: [r for r in rows if r["runtime"] == arm] for arm in {r["runtime"] for r in rows}}
        self.assertEqual({arm: len(of) for arm, of in found.items()}, {"litert-lm": 4, "litert-lm-metal": 4, "llama.cpp": 4})
        for column in ("engine_version", "model_id", "model_file", "task", "context_tokens", "device", "campaign"):
            self.assertEqual({r[column] for r in found["litert-lm"]}, {r[column] for r in found["litert-lm-metal"]}, column)
        self.assertEqual({r["engine_artifact"] for r in found["litert-lm-metal"]}, {METAL})
        self.assertEqual([rl.arm_row(found[arm])["warm"] for arm in ("litert-lm", "litert-lm-metal")], [100.3, 130.3])

    def test_the_build_is_known_by_its_flag_on_a_mac_alone(self):
        for says, want in (({}, "litert-lm"), ({"artifact": METAL}, "litert-lm-metal"), ({"artifact": VARIANT}, "litert-lm-metal"),
                           ({"artifact": None}, "litert-lm"), ({"artifact": VARIANT.replace("=metal", "=webgpu").replace("Metal", "WebGPU")}, "litert-lm"),
                           # the build's CPU path is not the released library's either
                           ({"artifact": METAL, "runtime": "litert-lm-cpu"}, "litert-lm-cpu-metal"),
                           # the iPhone's released package is Metal by itself
                           ({"artifact": METAL, "system": "iOS"}, "litert-lm"),
                           # another engine's record keeps its name, whatever its words say
                           ({"artifact": METAL, "runtime": "llama.cpp"}, "llama.cpp")):
            with self.subTest(says=says):
                self.assertEqual(build_summary.record_arm(record("x", 1, 1.0, **says)), want)
        self.assertEqual(build_summary.record_arm({"runtime": "litert-lm", "engineArtifact": METAL}), "litert-lm-metal")   # a score without a device
        self.assertEqual((rl.place("mac", "litert-lm-metal"), rl.place("mac", "litert-lm-cpu-metal")), ("GPU", "CPU"))
        self.assertEqual({rl._engine(arm) for arm in ("litert-lm", "litert-lm-metal", "litert-lm-cpu-metal")}, {"litert-lm"})

    def test_no_stored_record_moved(self):
        """The committed summary has no row of the build whose record does not name it."""
        with open(ROOT / "results/summary/device-runs.csv", newline="", encoding="utf-8") as fh:
            for r in csv.DictReader(fh):
                named = bool(bench_common.METAL_FLAG.search(r["engine_artifact"])) and r["platform"] == "mac"
                self.assertEqual(r["runtime"].startswith("litert-lm") and r["runtime"].endswith("-metal"), named, r["source"])

    def test_both_run_one_file(self):
        """What is known of a model file holds for both libraries: its size, and the right name of its weights."""
        with open(bench_common.ARTIFACT_BYTES_JSON) as fh:
            known = [e for e in json.load(fh)["artifacts"] if e.get("arm") == "litert-lm" and e.get("platform", "mac") == "mac"]
        self.assertTrue(known)
        for e in known:
            asked = (e["model_id"], "mac", "", e.get("since", ""))
            self.assertEqual(bench_common.artifact_entry("litert-lm-metal", *asked), bench_common.artifact_entry("litert-lm", *asked))
        row = {"platform": "mac", "device": "Mac16,9", "model_file": "x.litertlm", "timestamp": "2026-12-24T03:00:00Z"}
        for model in ("litert-community/gemma-4-E2B-it-litert-lm", "litert-community/Qwen3-4B", bench_common.QWEN3_06B_APPLE_DYNAMIC_INT4):
            for label in ("INT4 (QAT)", "", "INT4"):
                self.assertEqual(bench_common.corrected_quant("litert-lm-metal", model, label, row), bench_common.corrected_quant("litert-lm", model, label, row))

    # ---------------------------------------------------------------- the rows of the pages

    def test_the_leaderboard_has_a_row_for_each(self):
        self.both()
        self.summary()
        with patch.object(rl, "SUMMARY", str(self.root / "results/summary")):
            text = rl.generate()
        rows = [[cell.strip() for cell in line.split("|")[1:-1]] for line in text.splitlines() if line.startswith("| ") and MODEL in line]
        self.assertEqual({r[0]: (r[3], r[4].split(" ")[0]) for r in rows},
                         {"litert-lm (GPU)": (RELEASE, "100.3"), "litert-lm-metal (GPU)": (f"{RELEASE}, {WORDS}", "130.3")})

    def test_the_dashboard_has_a_cell_for_each(self):
        self.both()
        cells, text = self.dashboard(LINE, METAL_LINE, RIVAL)
        self.assertEqual({c["arm"]: (c["status"], c["decode_tps"], c["n"], c["engine"]) for c in cells},
                         {"litert-lm": ("measured", 100.3, 3, RELEASE), "litert-lm-metal": ("measured", 130.3, 3, RELEASE),
                          "llama.cpp": ("measured", 115.3, 3, "b13368")})
        self.assertIn(f"| {RELEASE} |", text)
        self.assertIn(f"| {RELEASE}, {WORDS} |", text)
        (built,) = (c for c in cells if c["arm"] == "litert-lm-metal")
        tip, _ = render_dashboard_html.grid_entry(built, 200)
        self.assertIn(f"engine {RELEASE}, {WORDS}", tip)

    def test_a_cell_never_takes_the_other_ones_runs(self):
        """The build alone is measured on a later day: the released library keeps its number of the day before."""
        self.both(day="2026-12-23")
        self.sitting("2026-12-25-dashboard-v1-mac", ("built", 150, {"artifact": METAL}), day="2026-12-25")
        numbers = lambda *lines: {c["arm"]: (c["status"], c["decode_tps"], c["captured"]) for c in self.dashboard(*lines)[0]}
        self.assertEqual(numbers(LINE, METAL_LINE), {"litert-lm": ("measured", 100.3, "2026-12-23"), "litert-lm-metal": ("measured", 150.3, "2026-12-25")})
        self.assertEqual(numbers(LINE), {"litert-lm": ("measured", 100.3, "2026-12-23")})
        # and with no run of its own a cell stays empty
        for file in self.raw.glob("*/released.jsonl"):
            file.unlink()
        self.assertEqual(numbers(LINE), {"litert-lm": ("missing", None, "")})
        with patch.object(dashboard_job, "ROOT", str(self.root)), patch.object(dashboard_job, "load_rows", self.summary):
            self.assertEqual(dashboard_job.cells_with_records("results/raw/2026-12-25-dashboard-v1-mac", "mac.cells", "mac", "Mac16,9"), (1, 0))

    # ---------------------------------------------------------------- the orders

    def test_each_has_its_own_order_with_a_rival(self):
        self.both()
        rows = self.summary()
        released, built, llama = ((arm, rl.arm_row([r for r in rows if r["runtime"] == arm])) for arm in ("litert-lm", "litert-lm-metal", "llama.cpp"))
        self.assertEqual([rl.order("mac", "short-chat", side, llama)[0] for side in (released, built)], [1, 0])
        # in one table: three numbers, each beside its own arm
        line = {arm: (arm, a) for arm, a in (released, built, llama)}
        self.assertEqual({arm: a["warm"] for arm, (_, a) in rl.settled("mac", "short-chat", line).items()},
                         {"litert-lm": 100.3, "litert-lm-metal": 130.3, "llama.cpp": 115.3})

    # ---------------------------------------------------------------- the history

    def history(self):
        """-> (the lines of the history, the page, what the digest calls changed)"""
        import records
        import standings
        lines = standings.build_lines(records.read(str(self.root / "results")))
        with patch("sys.stdout", io.StringIO()), patch("sys.stderr", io.StringIO()):
            for command in ("page", "digest"):
                history.main([command, "--subject", "litert-lm", "--results", str(self.root / "results")])
        page = self.root / "results" / "page"
        return lines, (page / "index.html").read_text(), json.loads((page / "changes.json").read_text())

    def test_the_history_has_a_line_for_each(self):
        """A faster build is no faster release: nothing changed for the released library, and the build has a line of its own."""
        first = datetime.date(2026, 11, 1)
        for week in range(6):
            day = str(first + datetime.timedelta(days=7 * week))
            self.sitting(f"{day}-weekly-mac", ("released", 100, {}), day=day)
        self.sitting("2026-12-24-weekly-mac", ("built", 130, {"artifact": METAL}))
        self.sitting("2026-12-24-weekly-mac", ("released", 100, {}))
        lines, page, changes = self.history()
        self.assertEqual({line["runtime"]: (line["processor"], len(line["points"]), line["current"]["decode_tps"]) for line in lines},
                         {"LiteRT-LM": ("GPU", 7, 100.3), "LiteRT-LM (Metal build)": ("GPU", 1, 130.3)})
        self.assertEqual((changes["changed"], changes["cells"]), (False, []))
        self.assertIn("LiteRT-LM (Metal build)", page)
        self.assertEqual(page.count(bench_common.build_words("litert-lm-metal").replace("'", "&#x27;")), 1)

    # ---------------------------------------------------------------- the session check, the lists and the runner

    def test_a_comparison_of_ones_own_says_which_library_ran(self):
        def said(*records):
            out = io.StringIO()
            with patch("sys.stdout", out):
                compare.print_mac_engines([({"runtime": r.get("runtime"), "engine_version": RELEASE}, r) for r in records])
            return [line for line in out.getvalue().splitlines() if not line.startswith("Engines: ")]
        self.assertEqual(said(record("x", 1, 1.0), {}), [])
        self.assertEqual(said(record("x", 1, 1.0, artifact=METAL), record("x", 2, 1.0, artifact=METAL)), [f"LiteRT-LM here is a {WORDS}."])

    def test_the_session_check_reads_two_cells(self):
        built, released = record("built", 1, 130, artifact=METAL), record("released", 1, 100)
        self.assertNotEqual(session_check.cell_of(built), session_check.cell_of(released))
        self.assertTrue(session_check.cell_of(built).startswith("litert-lm-metal "))
        day, lock = datetime.date(2026, 12, 24), {"arms": {"litert-lm": {"default_tag": RELEASE}}}
        for arm in ("litert-lm-metal", "litert-lm-cpu-metal"):
            self.assertEqual(session_check.registry_pin("mac", arm, {}, lock, day)[0], RELEASE)
        recs = [("a", built), ("b", released), ("c", released), ("d", record("cpu", 1, 20, artifact=METAL, runtime="litert-lm-cpu"))]
        count = session_check.Check.cell_records
        self.assertEqual(count(f"FAIL litert-lm {MODEL} short-chat round=1", recs), 2)
        # as for the released library, a line counts the runs of both processors
        self.assertEqual(count(f"FAIL litert-lm {MODEL} short-chat engine-build={RELEASE}-metal backend=cpu round=1", recs), 2)
        self.assertEqual(count(f"FAIL llama.cpp {MODEL} short-chat round=1", recs), 0)

    def test_a_line_of_the_build_is_a_cell_of_its_own(self):
        def errors(*lines):
            path = self.root / "x.cells"
            path.write_text("\n".join(lines) + "\n")
            return validate_cells.validate_file(str(path))[0]
        self.assertEqual(errors(LINE, METAL_LINE, f"{METAL_LINE} backend=gpu"), [])
        self.assertIn("duplicate cell", errors(METAL_LINE, METAL_LINE)[0])
        for line in (f"{LINE} engine-build={RELEASE}", f"{LINE} engine-build=metal", f"{METAL_LINE} backend=cpu", f"{METAL_LINE} backend=cpu ynnpack=1",
                     f"{RIVAL} engine-build=v1.0-metal", METAL_LINE.replace("mac ", "ios ", 1)):
            with self.subTest(line=line):
                self.assertTrue(any("engine-build=" in e for e in errors(line)), errors(line))
        cells = self.root / "x.cells"
        cells.write_text(f"{LINE}\n{METAL_LINE}\n{LINE} backend=cpu\n")
        self.assertEqual([c["arm"] for c in render_dashboard.load_cells(str(cells))], ["litert-lm", "litert-lm-metal", "litert-lm-cpu"])

    def runner(self, lines, artifact, version=RELEASE, dry=True):
        """The Mac runner on a list of rows with a program of this library -> (its output, the folder of its captures)"""
        pins, program, cells, out = (self.root / name for name in ("engine-pins.json", "yardstick", "two.cells", "out"))
        pins.write_text(json.dumps({"litert-lm": {"version": version, "artifact": ZIP, "artifact_mac": artifact}}))
        cells.write_text("\n".join(lines) + "\n")
        # a program that writes what it was asked for: one record a launch, with the words of its engine-pins.json
        program.write_text(f"""#!{sys.executable}
import json, os, sys
if sys.argv[1:2] == ["version"]:
    sys.exit(print("yardstick flavor=full"))
asked = dict(zip(sys.argv[2:], sys.argv[3:]))
pin = json.load(open(os.environ["BENCH_ENGINE_PINS_FILE"]))["litert-lm"]
with open(asked["--output"], "a") as fh:
    for run in range(int(asked["--runs"])):
        print(json.dumps({{"task": asked["--task"], "runtime": "litert-lm", "engineVersion": pin["version"], "engineArtifact": pin["artifact_mac"]}}), file=fh)
""")
        program.chmod(program.stat().st_mode | stat.S_IXUSR)
        done = subprocess.run(["bash", str(ROOT / "scripts/bench_matrix_mac.sh"), "run", str(cells), *(["--dry-run"] if dry else [])], capture_output=True, text=True,
                              env={**os.environ, "YS_BIN": str(program), "BENCH_ENGINE_PINS_FILE": str(pins), "BENCH_OUT_DIR": str(out), **({} if dry else self.quiet())})
        self.assertEqual(done.returncode, 0, done.stdout[-2000:] + done.stderr[-2000:])
        return done.stdout, out

    def quiet(self):
        """What a run with stand-in programs needs: no look at the machine's other programs, no rest, no cache folder but its own."""
        tools = self.root / "tools-on-path"
        tools.mkdir(exist_ok=True)
        for name in ("ps", "pgrep"):
            (tools / name).write_text("#!/bin/sh\necho S idle\n")
            (tools / name).chmod(0o755)
        return {"PATH": f"{tools}:{os.environ['PATH']}", "BASE_COOLDOWN": "0", "GATE_RETRY": "0", "BENCH_LEG_MARK": "0", "BENCH_LITERT_CACHE_DIR": str(tools)}

    def planned(self, *lines):
        """The capture file of each row, as the job that reads them names it."""
        cells = self.root / "planned.cells"
        cells.write_text("\n".join(lines) + "\n")
        return [dashboard_job.mac_capture_name(c) for c in render_dashboard.load_cells(str(cells))]

    def test_the_runner_never_runs_the_released_library_under_the_builds_name(self):
        def runs(*program):
            said = self.runner((LINE, METAL_LINE), *program)[0].splitlines()
            return [line.split("--output ")[1].rsplit("/", 1)[1] for line in said if "--output " in line], [line for line in said if "SKIPPED" in line]
        released, metal = self.planned(LINE, METAL_LINE)
        self.assertNotEqual(released, metal)
        left = f"DRY-RUN SKIPPED litert-lm {MODEL} short-chat engine-build={RELEASE}-metal reason=not-this-programs-litert-lm (%s)"
        for artifact in (METAL, VARIANT):
            self.assertEqual(runs(artifact), ([metal, metal], []))      # one file: the second row finds it done
        self.assertEqual(runs(ZIP), ([released], [left % RELEASE]))
        # another release's build is not this row's, and its own runs lie in a file of their own
        self.assertEqual(runs(METAL, "v0.22.0"), ([metal.replace("v0_21_0", "v0_22_0")], [left % "v0.22.0-metal"]))
        self.assertFalse((self.root / "out").exists())
        self.assertEqual(mac_program.litert_build(self.root / "none.json"), "")

    def test_a_task_with_a_program_of_its_own_has_one_file(self):
        """The speech and image rows do not run in this program's library: with either program such a row is one cell."""
        for task in ("asr-rtf-librispeech-82s", "vl-describe-catcouch-gen64"):
            row, out = f"mac litert-lm {MODEL} {task} backend=cpu file={FILE}", self.root / "out"
            name = self.planned(row)[0]
            out.mkdir()
            (out / name).write_text('{"task": 1}\n' * 9)
            for artifact in (METAL, ZIP):
                with self.subTest(task=task, artifact=artifact):
                    said, _ = self.runner((row,), artifact, dry=False)
                    self.assertIn("(already captured; FORCE=1 to redo)", said)
                    self.assertEqual([file.name for file in out.glob("*.jsonl")], [name])
            shutil.rmtree(out)

    def test_two_programs_in_one_folder_keep_their_runs_apart(self):
        """Whichever program comes first, no cell is called captured with the other library's runs, and none is measured twice."""
        anchor, alone = f"mac litert-lm {MODEL} short-chat anchor=1 runs=3", f"mac litert-lm {MODEL} long-context-1024-gen256 context-tokens=2048"
        asked, build = (anchor, LINE, alone), f" engine-build={RELEASE}-metal"
        want = {name: [words] * runs for words, more in ((ZIP, ""), (METAL, build))
                for name, runs in zip(self.planned(*(line + more for line in asked)), (3, 4, 4))}
        self.assertEqual(len(want), 6)
        for order in ((METAL, ZIP), (ZIP, METAL)):
            with self.subTest(first=order[0]):
                for artifact in order:
                    _, out = self.runner((*asked, METAL_LINE), artifact, dry=False)
                found = {file.name: [json.loads(line)["engineArtifact"] for line in file.read_text().splitlines()] for file in out.glob("*.jsonl")}
                self.assertEqual(found, want)
                self.assertEqual((out / "SKIPPED.txt").read_text(), f"SKIPPED litert-lm {MODEL} short-chat{build} reason=not-this-programs-litert-lm ({RELEASE})\n")
                self.assertFalse((out / "FAILURES.txt").exists())
                shutil.rmtree(out)

if __name__ == "__main__":
    unittest.main()

#!/usr/bin/env python3
"""Every capture of the Mac runner holds a mark of its own while it runs: the runner tells the host that it marks each one
(bench_matrix_mac.sh leg_setup), so other work of the host waits for the marks alone. The runner itself runs here, with
stand-ins for the drivers and the mark helper; no Mac program, no model, no network (runs on Linux).

  python3 scripts/test_mac_marks.py
"""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

REPO = Path(__file__).resolve().parent.parent
# the program the runner asks for its version and its models before the first row; no row here runs it
PROGRAM = """#!/bin/sh
case "$1" in version) echo "yardstick flavor=xcodebuild harness=r4" ;; list) echo '{"models": {}}' ;; *) exit 9 ;; esac
"""
# the mark helper's three calls, as leg_setup, leg_open and leg_close make them
MARK = """import pathlib, sys, time
marks, call = pathlib.Path(__file__).with_name("marks"), sys.argv[1]
marks.mkdir(exist_ok=True)
if call == "cell-open" and "--help" not in sys.argv:
    assert sys.argv[sys.argv.index("--leg") + 1], "a mark names its capture"
    mark = marks / str(time.time_ns())
    mark.touch()
    print(mark)
elif call == "cell-close":
    pathlib.Path(sys.argv[2]).unlink()
"""
# a capture: which marks are open while it runs, and its records at a thermal state that asks for one more try
DRIVER = """#!/usr/bin/env python3
import json, os, pathlib, sys
work = pathlib.Path(os.environ["MARKS_WORK"])
if "--check" in sys.argv or "--dry-run" in sys.argv or "--print-python" in sys.argv:
    sys.exit(0)
with open(work / "ran", "a") as fh:
    fh.write(f"{pathlib.Path(__file__).name} {len(list((work / 'marks').glob('*')))}\\n")
if "--output" in sys.argv and os.environ.get("MARKS_HOT"):
    row = {"task": "t", "outputSample": "One. Two. Three.", "metrics": {"initialThermalState": "serious", "decodeTokensPerSecond": 10.0}}
    with open(sys.argv[sys.argv.index("--output") + 1], "a") as fh:
        fh.write((json.dumps(row) + "\\n") * 4)
sys.exit(int(os.environ.get("MARKS_EXIT", "0")))
"""
DRIVERS = {"executorch_mac.py": "mac executorch own-export/m-ctx2048 short-chat backend=xnnpack local=1 file=m.pte recipe=r runs=4",
           "uzu_mac.py": "mac uzu own-export/m short-chat local=1 recipe=r file=m thinking=off runs=1",
           "asr_rtf_mac.py": "mac litert-lm org/m asr-rtf-librispeech-82s backend=cpu file=m.litertlm runs=3",
           "vl_response_mac.py": "mac litert-lm org/m vl-describe-catcouch-gen64 backend=cpu file=m.litertlm runs=3",
           "tts_rtf_mac.py": "mac litert org/m tts-rtf-libri1272-2sent file=m.tflite runs=3",
           "coreai_mac_wrapper.sh": "mac core-ai core-ai/own native-benchmark-1024x256 runs=4"}


class Marks(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name).resolve()    # macOS: /var is a link, and the runner prints the real path
        self.repo = self.work / "repo"
        for name in ("scripts", "prompts/text", "schema", "android/scripts"):
            shutil.copytree(REPO / name, self.repo / name, ignore=shutil.ignore_patterns("__pycache__"))
        for name in ("android/bench/parsers.py", "ops/dashboard-v1/schedule.json", "environment.lock.json", "releases/index.json",
                     "models/tracked-models.json"):
            (self.repo / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(REPO / name, self.repo / name)
        build = self.repo / ".build/dd-mac/Build/Products/Release"
        build.mkdir(parents=True)
        (self.work / "tmp").mkdir()
        (self.work / "bin").mkdir()
        # the runner asks this computer for its temporary folder and for heavy work beside it: neither belongs in a test
        for path, text in ((build / "yardstick", PROGRAM), (self.work / "bin/getconf", f'#!/bin/sh\necho "{self.work}/tmp/"\n'),
                           (self.work / "bin/ps", '#!/bin/sh\ncase "$1" in -Awwo) echo "S init" ;; *) echo "0.0 1 0 init" ;; esac\n')):
            path.write_text(text)
            path.chmod(0o755)
        for name in DRIVERS:
            (self.repo / "scripts" / name).write_text(DRIVER)
            (self.repo / "scripts" / name).chmod(0o755)
        (self.work / "mark.py").write_text(MARK)
        (self.work / "uzu/m").mkdir(parents=True)
        (self.work / "uzu/m/config.json").write_text("{}")

    def run_cells(self, *cells, **env):
        """One run of the Mac runner over these lines."""
        path = self.work / "x.cells"
        path.write_text("\n".join(cells) + "\n")
        done = subprocess.run(
            ["bash", str(self.repo / "scripts/bench_matrix_mac.sh"), "run", str(path)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, env={**{k: v for k, v in os.environ.items() if not k.startswith(("BENCH_", "YS_", "DD_"))},
                            "CAMPAIGN": "camp", "BENCH_COOLDOWN": "0", "BASE_COOLDOWN": "0", "GATE_COOLDOWN": "0", "GUARD_WAIT": "0",
                            "TMPDIR": str(self.work / "tmp"), "PATH": f"{self.work}/bin:{os.environ['PATH']}", "LEG_MARK": "",
                            "RESULTS": "", "BENCH_EXTRA_CATALOG": "", **env})
        self.output, self.camp = done.stdout, self.repo / "results/raw" / env.get("CAMPAIGN", "camp")
        self.assertEqual(done.returncode, 0, done.stdout[-3000:])

    def told(self, name):
        path = self.camp / name
        return path.read_text().splitlines() if path.exists() else []

    def captured(self, *cells, **env):
        """[(driver, marks open while it ran)]; every mark is closed after the run."""
        self.run_cells(*cells, LEG_MARK=str(self.work / "mark.py"), MARKS_WORK=str(self.work),
                       UZU_MODEL_DIR=str(self.work / "uzu"), ET_PYTHON="python3", UZU_PYTHON="python3", **env)
        self.assertIn("leg marks: declared", self.output)
        self.assertEqual(list((self.work / "marks").glob("*")), [], "a mark stays open")
        ran = self.work / "ran"
        out = [tuple(line.split()) for line in ran.read_text().splitlines()] if ran.exists() else []
        ran.unlink(missing_ok=True)
        return out

    def test_a_list_from_outside_the_checkout_is_named_by_the_copy_of_its_rows(self):
        row = next(iter(DRIVERS.values()))
        self.run_cells("# made for one evening", row)
        self.assertEqual([line for line in self.told("session_provenance.txt") if line.startswith("cells: ")], ["cells: results/raw/camp/list.cells"])
        self.assertEqual(self.told("list.cells"), [row])

    def test_each_kind_of_capture_has_one_mark(self):
        self.assertEqual(self.captured(*DRIVERS.values()), [(name, "1") for name in DRIVERS], self.output)
        self.assertEqual((self.told("FAILURES.txt"), self.told("SKIPPED.txt")), ([], []))
        self.assertEqual(self.output.count("leg mark close"), len(DRIVERS))

    def test_the_second_try_after_the_gate_has_its_own(self):
        self.assertEqual(self.captured(DRIVERS["executorch_mac.py"], MARKS_HOT="1"), [("executorch_mac.py", "1")] * 2, self.output)
        self.assertIn("GATE_FAIL executorch", self.told("FLAGGED.txt")[0])

    def test_a_capture_that_fails_closes_it_and_keeps_its_verdict(self):
        """The exit code goes through the mark: 75 is a row whose inputs are not there, any other a failure."""
        rows = [DRIVERS[n] for n in ("executorch_mac.py", "vl_response_mac.py")]
        for code, failed, skipped in (("75", 0, 2), ("1", 2, 0)):
            self.captured(*rows, MARKS_EXIT=code, CAMPAIGN=f"camp{code}")
            told = {n: self.told(n) for n in ("FAILURES.txt", "SKIPPED.txt")}
            self.assertEqual([len(x) for x in told.values()], [failed, skipped], told)

    def test_no_helper_no_mark(self):
        self.run_cells(DRIVERS["executorch_mac.py"], MARKS_WORK=str(self.work), ET_PYTHON="python3")
        self.assertEqual((self.work / "ran").read_text(), "executorch_mac.py 0\n")
        self.assertNotIn("leg mark", self.output)


if __name__ == "__main__":
    unittest.main()

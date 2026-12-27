#!/usr/bin/env python3
"""Tests of iphone_screen.py: a launch behind a box of iOS is ended, and the box is named from the screen's text."""

import io
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import iphone_screen as sc  # noqa: E402

TOOL = str(Path(__file__).resolve().parent / "iphone_screen.py")
# what a launch prints before its view: the process runs, the app has begun nothing
STARTED = "print('Launched application with com.x bundle identifier.'); print('YARDSTICK_METAL_DEVICE name=GPU', flush=True); "


def app(code):
    return [sys.executable, "-c", "import sys, time; " + STARTED + code]


class Launch(unittest.TestCase):
    def run_it(self, cmd, **kw):
        out, start = io.BytesIO(), time.monotonic()
        rc = sc.launch(cmd, out=out, **kw)
        return rc, out.getvalue().decode(), time.monotonic() - start

    def test_a_launch_that_begins_nothing_is_ended(self):
        rc, out, took = self.run_it(app("time.sleep(60)"), within=1)
        self.assertEqual(rc, 125)
        self.assertIn("YARDSTICK_SILENT the app started nothing in 1 s", out)
        self.assertIn("YARDSTICK_METAL_DEVICE", out)
        self.assertLess(took, 30)

    def test_a_launch_that_began_runs_as_long_as_it_needs(self):
        for line in ("YARDSTICK_BEGIN runtime=x", "YARDSTICK_BEGIN native_benchmark model=x", "YARDSTICK_THERMAL_DEFER task=energy"):
            rc, out, _ = self.run_it(app(f"print({line!r}, flush=True); time.sleep(2.5); print('YARDSTICK_ALL_DONE'); sys.exit(7)"),
                                     within=1.5)
            self.assertEqual((rc, "YARDSTICK_SILENT" in out, "YARDSTICK_ALL_DONE" in out), (7, False, True), line)

    def test_a_console_that_arrives_in_one_block_ends_nothing(self):
        late = "import sys, time; time.sleep(2.5); print('YARDSTICK_METAL_DEVICE name=GPU'); print('YARDSTICK_BEGIN'); print('YARDSTICK_ALL_DONE')"
        rc, out, _ = self.run_it([sys.executable, "-c", late], within=0.5)
        self.assertEqual((rc, "YARDSTICK_SILENT" in out, "YARDSTICK_ALL_DONE" in out), (0, False, True))
        self.assertRegex(out, r"LAUNCH_TIMING first_line_s=[23]\.\d begin_s=[23]\.\d end_s=[23]\.\d\n$")
        rc, out, _ = self.run_it([sys.executable, "-c", "import time; time.sleep(2)"], within=0.5)      # not one line of the app
        self.assertEqual((rc, "YARDSTICK_SILENT" in out, "first_line_s=none begin_s=none" in out), (0, False, True))

    def test_a_launch_that_ends_by_itself_is_not_silent(self):
        rc, out, _ = self.run_it(app("sys.exit(1)"), within=5)
        self.assertEqual((rc, "YARDSTICK_SILENT" in out), (1, False))

    def test_a_busy_phone_is_asked_again(self):
        with tempfile.TemporaryDirectory() as tmp:
            n = Path(tmp) / "n"
            code = (f"import pathlib; n = pathlib.Path({str(n)!r}); k = len(n.read_text()) if n.exists() else 0; n.write_text('x' * (k + 1)); "
                    "print('ERROR: The application failed to launch. (com.apple.dt.CoreDeviceError error 10002 (0x2712))') if k < 2 "
                    "else print('YARDSTICK_BEGIN'); sys.exit(1 if k < 2 else 0)")
            slept = []
            rc, out, _ = self.run_it([sys.executable, "-c", "import sys; " + code], sleep=slept.append)
            self.assertEqual((rc, slept, out.count("10002")), (0, [15, 15], 2))
            n.unlink()
            self.addCleanup(setattr, sc, "REFUSED_S", sc.REFUSED_S)
            sc.REFUSED_S = -1       # its time is up
            rc, out, _ = self.run_it([sys.executable, "-c", "import sys; " + code], sleep=slept.append)
            self.assertEqual((rc, len(slept)), (1, 2))

    def test_a_stopped_watcher_ends_its_launch(self):
        for stop in (signal.SIGTERM, signal.SIGINT):
            p = subprocess.Popen([sys.executable, TOOL, "launch", "--", sys.executable, "-c",
                                  "import os, time; print('YARDSTICK_BEGIN', os.getpid(), flush=True); time.sleep(60)"],
                                 stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
            child = int(p.stdout.readline().split()[1])
            for again in (True, True, True, False):     # a stop in the instant between two lines of the app is seen with the next line or the next stop
                p.send_signal(stop)
                try:
                    p.communicate(timeout=5)
                    break
                except subprocess.TimeoutExpired:
                    if not again:
                        raise
            for _ in range(100):
                try:
                    os.kill(child, 0)
                except ProcessLookupError:
                    break
                time.sleep(0.1)
            else:
                os.kill(child, signal.SIGKILL)
                self.fail(f"the launch outlived its watcher ({stop.name})")

    def test_the_command_line_keeps_the_app_s_own_arguments(self):
        r = subprocess.run([sys.executable, TOOL, "launch", "--within", "5", "--", sys.executable, "-c",
                            "import sys; print('YARDSTICK_BEGIN', sys.argv[1:])", "--", "--yardstick-autorun", "--within", "9"],
                           capture_output=True, text=True)
        self.assertEqual((r.returncode, r.stdout.splitlines()[0]), (0, "YARDSTICK_BEGIN ['--', '--yardstick-autorun', '--within', '9']"))


class Screen(unittest.TestCase):
    ICONS = ["20:31", "Photos", "Settings", "App Store", "LLMBench", "Safari", "Messages"]
    BOX = ["iOS 27.3 Release", "Candidate Not Installed", "The update will try again later.", "OK"]

    def test_the_box_is_named_by_its_own_words(self):
        self.assertEqual(sc.box_of(self.ICONS + self.BOX),
                         "iOS 27.3 Release Candidate Not Installed The update will try again later.")
        self.assertEqual(sc.box_of(self.ICONS + ["Software Update", "iOS 27.3 is ready to install.", "Install Now", "Later"]),
                         "Software Update iOS 27.3 is ready to install.")
        self.assertEqual(sc.box_of(["OK", "Enter Passcode to Update Tonight"]), "Enter Passcode to Update Tonight")

    def test_a_home_screen_and_the_app_itself_have_no_box(self):
        self.assertEqual(sc.box_of(self.ICONS), "")
        self.assertEqual(sc.box_of(["yardstick headless: starting...", "YARDSTICK_BEGIN runtime=litert-lm model=x"]), "")
        self.assertEqual(sc.box_of([]), "")

    def test_pictures_are_kept_by_number_and_a_failed_one_is_said(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "screens"

            def call(cmd, timeout=0):
                Path(cmd[cmd.index("--destination") + 1]).write_bytes(b"png")
                return 0, ""
            for n in range(sc.KEEP + 3):
                self.assertEqual(sc.picture(call, {"udid": "FAKE"}, str(folder / f"p-{n:03d}.png")), "")
            names = sorted(p.name for p in folder.iterdir())
            self.assertEqual((len(names), names[-1]), (sc.KEEP, f"p-{sc.KEEP + 2:03d}.png"))
            self.assertEqual(sc.picture(lambda cmd, timeout=0: (1, "ERROR: no\n tunnel"), {"udid": "FAKE"}, str(folder / "q.png")),
                             "ERROR: no tunnel")

    def test_the_reader_is_built_again_when_its_source_is_newer(self):
        with tempfile.TemporaryDirectory() as tmp:
            tool = str(Path(tmp) / "bin" / "screen_words")
            self.assertFalse(sc.reader_ready(tool))

            def call(cmd, timeout=0):
                Path(cmd[cmd.index("-o") + 1]).write_text("binary")
                return 0, ""
            self.assertEqual(sc.build_reader(call, tool), "")
            self.assertTrue(sc.reader_ready(tool))
            self.assertEqual(sc.build_reader(lambda cmd, timeout=0: (1, "error: no Vision"), tool), "error: no Vision")
            os.utime(tool, (1, 1))
            self.assertFalse(sc.reader_ready(tool))


if __name__ == "__main__":
    unittest.main()

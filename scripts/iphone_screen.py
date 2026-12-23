#!/usr/bin/env python3
"""A box of iOS over the bench app: how a run notices it, and what it says (docs/dashboard-recurring-job-v1.md §17).

  python3 scripts/iphone_screen.py launch [--within 120] -- <the command of one app launch>

A box such as "iOS 27.3 Release Candidate Not Installed" stays over every app until a person taps it. The launch
returns and the process starts, but the app behind the box may never become active, and then it runs nothing until the
time limit of the cell. Neither the lock state nor the list of apps shows it: only the screen does.

- `launch` passes the console through and ends a launch that has not begun its work in time. The app prints a first line
  when its process starts, and YARDSTICK_BEGIN (or why it stops) from its window, before it loads anything, so the wait
  does not depend on the model. It counts from that first line: a console that arrives late, in blocks, ends nothing.
  Its last line, LAUNCH_TIMING, says when both came.
- `picture` and `words` read the screen: a picture (devicectl), then its text (screen_words.swift, compiled once).
  The pictures stay in the job's log folder: a phone's screen is nothing to publish.
"""

import argparse
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

SOURCE = Path(__file__).resolve().parent / "screen_words.swift"
WITHIN_S = 120          # a launch that has begun nothing so long after the app's first line
REFUSED_S, REFUSED_WAIT_S = 300, 15     # a launch refused as busy is tried again this long, this often
BEGUN = re.compile(rb"YARDSTICK_(?:BEGIN|FATAL|THERMAL_DEFER)\b")
FIRST = re.compile(rb"YARDSTICK_")
SILENT = "YARDSTICK_SILENT"
# after a push of several GB, or an app ended while it loaded, the phone refuses launches for some minutes
BUSY = re.compile(rb"CoreDeviceError error 10002|failed preflight checks")
# what the boxes of iOS say, in the words of its English screens
BOX = re.compile(r"Not Installed|Software Update|Update Tonight|ready to install|Remind Me Later|Would Like to|"
                 r"Trust This Computer|Storage (?:Almost )?Full|Enter Passcode|Apple Account|Verification", re.I)
BUTTON = re.compile(r"(?:OK|Later|Close|Cancel|Settings|Install(?: Now)?|Allow|Don.t Allow|Trust|Don.t Trust|Not Now)", re.I)
KEEP = 20               # pictures


def launch(cmd, within=WITHIN_S, out=None, sleep=time.sleep):
    """Run one launch, its console passed to `out` -> its exit code; 125 when it was ended because nothing began."""
    out = sys.stdout.buffer if out is None else out
    refused_until = time.monotonic() + REFUSED_S
    while True:
        first, begun, silent, busy, start, at = threading.Event(), threading.Event(), threading.Event(), False, time.monotonic(), {}
        p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)

        def watch():
            first.wait()
            if not begun.wait(within) and p.poll() is None:
                silent.set()
                p.terminate()
                try:
                    p.wait(30)
                except subprocess.TimeoutExpired:
                    p.kill()
        watcher = threading.Thread(target=watch, daemon=True)
        watcher.start()
        try:
            for line in p.stdout:
                busy = busy or bool(BUSY.search(line))
                for seen, pattern in ((first, FIRST), (begun, BEGUN)):
                    if not seen.is_set() and pattern.search(line):
                        at[seen] = time.monotonic() - start
                        seen.set()
                out.write(line)
                out.flush()
            rc = p.wait()
        finally:
            if p.poll() is None:        # this process was stopped: its launch ends with it
                p.terminate()
        spoke = begun.is_set()
        begun.set()
        first.set()
        watcher.join()
        if silent.is_set():
            out.write(f"{SILENT} the app started nothing in {within:g} s: the launch was ended\n".encode())
            out.flush()
            return 125
        if spoke or not busy or time.monotonic() > refused_until:
            out.write("LAUNCH_TIMING first_line_s={} begin_s={} end_s={:.1f}\n".format(
                *(f"{at[e]:.1f}" if e in at else "none" for e in (first, begun)), time.monotonic() - start).encode())
            out.flush()
            return rc
        sleep(REFUSED_WAIT_S)


def picture(call, dev, path):
    """The phone's screen as a PNG at `path` -> '' or what went wrong (over Wi-Fi alone there may be none)."""
    folder = os.path.dirname(path)
    os.makedirs(folder, exist_ok=True)
    rc, said = call(["xcrun", "devicectl", "device", "capture", "screenshot", "--device", dev["udid"], "--destination", path],
                    timeout=60)
    for old in sorted(p for p in os.listdir(folder) if p.endswith(".png"))[:-KEEP]:
        os.unlink(os.path.join(folder, old))
    return "" if rc == 0 and os.path.exists(path) else " ".join(said.split())[-160:] or f"exit {rc}"


def reader_ready(tool):
    return os.path.exists(tool) and os.stat(tool).st_mtime >= SOURCE.stat().st_mtime


def build_reader(call, tool):
    """Compile the reader of the pictures (a heavy step) -> '' or what went wrong."""
    os.makedirs(os.path.dirname(tool), exist_ok=True)
    rc, said = call(["xcrun", "swiftc", "-O", "-o", tool + ".new", str(SOURCE)], timeout=600)
    if rc:
        return " ".join(said.split())[-160:] or f"exit {rc}"
    os.replace(tool + ".new", tool)
    return ""


def words(call, tool, path):
    """The lines of text on a picture, or None when it cannot be read."""
    rc, said = call([tool, path], timeout=60)
    return [" ".join(line.split()) for line in said.splitlines() if line.strip()] if rc == 0 else None


def box_of(lines):
    """What a box on the screen says, '' without one: from the line before the one that names it to its button."""
    for n, line in enumerate(lines):
        if BOX.search(line):
            start = n - 1 if n and not BUTTON.fullmatch(lines[n - 1]) and re.match(r"iOS\b|iPhone\b", lines[n - 1], re.I) else n
            said = []
            for text in lines[start:start + 4]:
                if BUTTON.fullmatch(text):
                    break
                said.append(text)
            return " ".join(said)[:160]
    return ""


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("what", choices=["launch"])
    ap.add_argument("--within", type=float, default=WITHIN_S, help="seconds until the app has to begin its work")
    at = argv.index("--") if "--" in argv else len(argv)    # the launch's own arguments hold a second "--"
    args, cmd = ap.parse_args(argv[:at]), argv[at + 1:]
    if not cmd or not shutil.which(cmd[0]):
        ap.error("no command of a launch")
    for stop in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(stop, lambda number, _: sys.exit(128 + number))
    return launch(cmd, args.within)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

"""The lines a person reads while ./bench compare runs (compare_screen.py), and what Ctrl-C leaves behind.

Real child processes stand in for the runner and the engine. The whole command, from the plan to the report, is in
test_compare.py (test_screen_of_...).
"""
import contextlib
import io
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

import compare_screen
from compare_screen import Screen

SCRIPTS = Path(__file__).resolve().parent
CELLS = """mac mlx-swift org/reference short-chat anchor=1 runs=3
mac litert-lm org/m/litert long-context-1024-gen256 runs=4 context-tokens=2048
mac llama.cpp org/m/llama native-benchmark-1024x256 runs=4 context-tokens=2048
"""
FILES = [{"runtime": "litert-lm", "model_id": "org/m/litert", "repo": "org/m", "file": "m.litertlm", "bytes": 343_490_560},
         {"runtime": "llama.cpp", "model_id": "org/m/llama", "repo": "org/m", "file": "m.gguf", "bytes": 428_969_632}]
START = "=== CELL {} / {} / {} ctx=2048 runs=4 round=1 (10:00:00) ==="
# The runner as far as signals go: the engine runs under gtimeout, in a process group of its own, and ignores SIGTERM
# when IGNORE is set. Its line in compare.log says that the program under test has read everything before it: the engine
# writes STARTED first. It prints a second line when the test asks for it.
RUNNER = """#!/bin/bash
[ "$1" = --dry-run ] && { echo "DRY-RUN env x"; exit 0; }
echo "=== CELL mlx-swift / org/reference / short-chat runs=3 round=1 (10:00:00) ==="
echo "=== cooldown 30s ==="
echo "=== CELL litert-lm / org/m/litert / long-context-1024-gen256 ctx=2048 runs=4 round=1 (10:00:40) ==="
"$TIMEOUT" 600 "$PYTHON" -c "
import os, signal, sys, time
if os.environ.get('IGNORE'):
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
with open(os.environ['STARTED'], 'w') as file:
    file.write(f'{os.getpid()} {os.getppid()} $$')
print('engine at work', flush=True)
for _ in range(6000):
    if os.path.exists(os.environ['STARTED'] + '.more'):
        print('engine still at work', flush=True)
        break
    time.sleep(0.05)
time.sleep(300)"
"""
DRIVER = """import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import compare, compare_screen
compare_screen.STOP_SECONDS = 1
compare_screen.this_mac = lambda: ""
compare.read_speed = lambda directory, row: (row.runs, None, 300.0)
screen = compare_screen.Screen()
with screen.planning():
    screen.plan({"base": "org/M"}, "w4", FILES, [], {}, CELLS)
runner = ["bash", sys.argv[2]]
sys.exit(compare.run_direct((("dry run", [*runner, "--dry-run"]), ("run", runner)), 1200, Path(sys.argv[3]), screen))
"""


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    # a zombie that nobody has waited for yet is gone as far as the Mac's load goes
    state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], stdout=subprocess.PIPE, text=True).stdout.strip()
    return bool(state) and not state.startswith("Z")


HARMLESS = "ERROR: third_party/tensorflow/lite/delegates/ynnpack/utils.cc:559 allow_blockwise was not true."     # LiteRT-LM v0.21.0 with a 4-bit file on Linux
TEMPLATE = ("Failed to apply template: invalid operation: tried to use + operator on unsupported types string and sequence (in template:4)")
# The end of a log at the first question, LiteRT-LM v0.21.0, with a file whose chat template does not take what the engine hands it
TEMPLATE_ERROR = f"""Traceback (most recent call last):
  File "litertlm_answers.py", line 23, in answers
    text = str(chat.send_message(question).contents)
  File "litert_lm/_ffi.py", line 1608, in check_status
    raise LiteRtLmError(
litert_lm._ffi.LiteRtLmError: litert_lm_conversation_send_message failed with status INTERNAL (13): INTERNAL: {TEMPLATE}
INFO: [accelerator_registry.cc:43] DestroyAccelerator: ptr=0x4138e870, name=CpuAccelerator
"""


class ScreenTest(unittest.TestCase):
    LIMIT = 240     # seconds; only a program that hangs meets it

    def wait_for_line(self, log, line, run):
        """Until the program under test has written this last line into its log."""
        limit = time.monotonic() + self.LIMIT
        while not (log.exists() and log.read_text().endswith(f"{line}\n")):
            self.assertIsNone(run.poll(), f"it ended before {line!r}")
            self.assertLess(time.monotonic(), limit, f"no {line!r} in its log")
            time.sleep(0.05)

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name).resolve()
        self.seconds = 0

    def screen(self, verbose=False, cells=CELLS, speed=(4, 8819.0, 365.05)):
        self.out = io.StringIO()
        with contextlib.redirect_stdout(self.out), patch.object(compare_screen, "this_mac", return_value=""):
            screen = Screen(verbose, clock=lambda: self.seconds)
            screen.plan({"base": "org/M"}, "w4", FILES, [], {"litert-lm": "v2.1.0"}, cells)
            screen.start(self.work, 1200, lambda row: speed)
        self.addCleanup(screen.log.close)
        self.out.truncate(0)
        self.out.seek(0)
        return screen

    def test_time_in_words(self):
        self.assertEqual([compare_screen.minutes(s) for s in (1, 60, 61, 239)],
                         ["1 minute", "1 minute", "2 minutes", "4 minutes"])
        self.assertEqual([compare_screen.pause(s) for s in (30, 60, 90, 180)],
                         ["30 seconds", "1 minute", "90 seconds", "3 minutes"])

    def test_usual_time(self):
        """The README's comparison took 4 minutes on 2026-12-23 without its two repeats (7 measurements)."""
        cells = CELLS.splitlines()[0] + "".join(
            f"\nmac {file['runtime']} {file['model_id']} {task} runs=4"
            for task in ("long-context-1024-gen256", "native-benchmark-1024x256") for file in (*FILES, FILES[0]))
        screen = self.screen(cells=cells)
        self.assertEqual(len(screen.rows), 7)
        self.assertEqual(compare_screen.minutes(screen.usual()), "4 minutes")
        # a file of 9 GB runs about 9.5 s instead of 0.8 s
        big = [{**file, "bytes": 9_000_000_000} for file in FILES]
        with contextlib.redirect_stdout(io.StringIO()):
            screen.plan({"base": "org/M"}, "w8", big, [], {}, cells)
        self.assertGreater(screen.usual(), 239 + 6 * 4 * 8)

    def test_time_left_follows_this_mac(self):
        screen = self.screen()
        screen.read(START.format("mlx-swift", "org/reference", "short-chat"))
        self.seconds = 20
        screen.read("=== cooldown 30s ===")
        self.assertIn("        Writes 365 tokens per second.\n", self.out.getvalue())  # the reference says little of the rest
        self.seconds = 50
        screen.read(START.format("litert-lm", "org/m/litert", "long-context-1024-gen256"))
        self.seconds = 50 + 10 * screen.rows[1].expected  # ten times slower than the estimate
        screen.read("=== cooldown 30s ===")
        left = compare_screen.minutes(30 + 10 * screen.rows[2].expected)
        self.assertIn(f"        Reads 8,819 and writes 365 tokens per second. About {left} left.\n", self.out.getvalue())

    def test_linux_waits_before_the_cache_and_during_measurement(self):
        screen = self.screen(cells="linux litert-lm org/m/litert native-benchmark-1024x256 runs=4 start=1")
        busy = "5.0 of its 32 processor threads are busy. Waited 1 of 60 minutes. It gives up at 17:02."
        for line in ("LiteRT-LM on the CPU keeps its weight cache. The launch that wrote it does not count.",
                     "=== CELL litert-lm / org/m/litert / native-benchmark-1024x256 runs=4 start=1 ==="):
            screen.read(line)
            screen.read(f"waiting for a quiet machine: {busy}")
            screen.read("quiet machine again: measuring")
            self.assertTrue(self.out.getvalue().endswith(
                f"        Waiting for a quiet machine: {busy}\n        The machine is quiet now. Measuring.\n"))
        self.assertEqual(self.out.getvalue().count("Waiting for a quiet machine"), 2)
        self.assertEqual(screen.done, 1)

    def test_every_verdict_in_words(self):
        for line, words in (
                ("=== gate: HOT serious — quarantine + cooldown 180s, re-run once ===",
                 "The Mac was already hot when a run began. Waiting 3 minutes, then measuring this file once more."),
                ("=== gate: DEAD 2 — quarantine + cooldown 90s, re-run once ===",
                 "2 of the 4 runs gave no speed. Waiting 90 seconds, then measuring this file once more."),
                ("=== gate: COLLAPSE 1 — quarantine + cooldown 180s, re-run once ===",
                 "One run was less than half as fast as the others. Waiting 3 minutes,"),
                ("GATE_FAIL litert-lm org/m/litert long-context-1024-gen256 first='HOT serious' retry='SPREAD 12.0' (x)",
                 "The repeat was no better: the 3 counted runs were 12.0 % apart. Take its speed as a rough one."),
                ("GATE_FAIL litert-lm org/m/litert long-context-1024-gen256 verdict='DEGENERATE 3' (x)",
                 "The answer repeats itself in 3 of the 4 runs. Read its speed only together with that."),
                ("SKIPPED litert-lm org/m/litert long-context-1024-gen256 reason=no-mac-arm",
                 "This Mac cannot run it, so it is left out. The log has the reason."),
                ("waiting for a quiet machine: its load is 11.8. Waited 3 of 60 minutes; it gives up at 17:02.",
                 "Waiting for a quiet machine: its load is 11.8. Waited 3 of 60 minutes; it gives up at 17:02.\n"),
                (compare_screen.QUIET, "The machine is quiet now. Measuring.\n"),
                ("quiet enough for a speed: other programs take 0.6 processor threads.",
                 "Measuring, though other programs take 0.6 processor threads.\n"),
                ("busy machine, measured at once: its load is 9.0.",
                 "The machine is busy: its load is 9.0. Measured all the same (--now).\n")):
            with self.subTest(line=line):
                screen = self.screen()
                screen.read(START.format("litert-lm", "org/m/litert", "long-context-1024-gen256"))
                screen.read(line)
                self.assertIn(f"\n        {words}", self.out.getvalue())

    def test_the_closing_line_claims_only_what_was_checked(self):
        """On Linux LiteRT-LM runs its own benchmark only, and nobody reads its answers."""
        cells = CELLS.splitlines()[1:]
        for rows, words in ((cells, "every answer that was checked passed the text check"),
                            ([*cells, cells[1].replace("native-benchmark-1024x256", "long-context-1024-gen256")],
                             "every answer passed the text check")):
            rows = self.screen(cells="\n".join(rows)).rows
            lines = compare_screen.verdict(rows, compare_screen.checked(rows, {}, {}, {row.key: row.runs for row in rows}))
            self.assertIn(f"All checks passed: every run finished, {words}, ", lines[0])

    def test_what_ends_with_2_and_what_does_not(self):
        """A number that is missing or must not be used ends with 2 and "Not all checks passed"; a rough one ends with 0 and its name."""
        row = self.screen(cells=CELLS.splitlines()[1]).rows[0]
        good = {"warm": 80.0, "prefill": 800.0, "warm_n": 3, "spread": 5.0, "prefill_spread": 5.0, "text_fail_n": 0, "text_checked_n": 4, "records": []}
        said = {"arm": good, "problems": {}, "runs": {row.key: row.runs}}
        loops = "the reply repeats itself"
        again = {"flagged": {row.key: ("DEGENERATE", "the answer repeats itself in 3 of the 4 runs")}}
        for change, begins, ends in (
                ({}, "All checks passed: ", None), ({"arm": dict(good, warm_told=loops, every_reply=True)}, "All checks passed: ", None),
                ({"arm": dict(good, warm_told=loops)}, "Not all checks passed.", "Its speeds are as measured but are not ranked."),
                ({"arm": dict(good, warm_told="the reply uses almost no word of the question (2 of 4 runs)")}, "Everything was measured. LiteRT-LM: ",
                 "Its speeds are as measured but are not ranked."),
                ({"arm": dict(good, warm_told=f"the reply uses almost no word of the question; {loops}")}, "Not all checks passed.", "not ranked."),
                ({"arm": dict(good, spread=5.04)}, "Everything was measured. One speed is rough: ",
                 ", writing the answer, its runs lie 5.04 % apart; run it again when the computer is quiet."),
                ({"arm": dict(good, text_fail_n=1)}, "Not all checks passed.", "Those runs are not counted."),
                (again, "Not all checks passed.", "the answer repeats itself in 3 of the 4 runs: read its speed only together with that."),
                ({**again, "arm": dict(good, warm_told=loops)}, "Not all checks passed.", "Its speeds are as measured but are not ranked."),
                ({**again, "arm": dict(good, warm_told=loops, every_reply=True)}, "All checks passed: ", None),
                ({"flagged": {row.key: ("DEAD", "2 of the 4 runs gave no speed")}}, "Not all checks passed.", "in the repeat too: that speed is not a result."),
                ({"problems": {row.key: "a reason"}}, "Not all checks passed.", ": a reason."),
                ({"runs": {row.key: 2}}, "Not all checks passed.", "finished."),
                ({"busy": True}, "Not all checks passed.", "without --now."),
                ({"more": ["2 of the 3 starts count."]}, "Not all checks passed.", "2 of the 3 starts count."),
                ({"failed": {row.key}}, "Everything was measured. The program of ", "the log has the error."),
                ({"arm": dict(good, spread=5.1)}, "Everything was measured. One speed is rough: ",
                 ", writing the answer, its runs lie 5.1 % apart; run it again when the computer is quiet."),
                ({"arm": dict(good, spread=9, prefill_spread=7)}, "Everything was measured. These speeds are rough: ",
                 ", reading the prompt and writing the answer, its runs lie 7.0 % and 9.0 % apart; run it again when the computer is quiet."),
                ({"arm": dict(good, spread=9, unsteady="one run was slow")}, "Everything was measured. These speeds are rough: ",
                 ", reading the prompt and writing the answer, one run was slow and its runs lie 9.0 % apart; run it again when the computer is "
                 "quiet."),
                ({"arm": dict(good, spread=9, text_fail_n=1)}, "Not all checks passed.", ", writing the answer, its runs lie 9.0 % apart.")):
            with self.subTest(change):
                checks = compare_screen.checked([row], **{"arms": {row.key: change.get("arm", good)}, **{
                    key: value for key, value in {**said, **change}.items() if key != "arm"}})
                first, last = compare_screen.verdict([row], checks)[0], compare_screen.last_line(checks)
                self.assertTrue(first.startswith(begins), first)
                self.assertEqual(compare_screen.exit_code(checks), 2 if begins.startswith("Not") else 0)
                self.assertTrue(last.startswith(begins) and last.endswith(ends) if ends else last == "All checks passed.", last)
                # what was found stands behind it, where nothing but a rough speed is in the way
                more = compare_screen.last_line(checks._replace(found=("A is faster.", "B is not.")))
                self.assertEqual(more, last if checks.wrong or checks.notes else f"{last} A is faster. B is not.")

    def test_what_the_reference_answers_says_nothing_about_the_mac(self):
        row = compare_screen.Measurement(compare_screen.model_list.MAC_ANCHOR)
        for kind, notes in (("SPREAD", 1), ("DEGENERATE", 0)):
            checks = compare_screen.checked([row], {}, {}, {row.key: row.runs}, flagged={row.key: (kind, "a reason")})
            self.assertEqual((sum("This Mac was not steady" in line for line in checks.notes), checks.wrong), (notes, []))

    def test_a_runtime_with_one_of_the_two_speeds(self):
        """The table shows the speed it has, so the sentence names the other one."""
        rows = self.screen(cells=CELLS.splitlines()[1]).rows
        name = compare_screen.NAMES[rows[0].runtime]
        for writes, reads, why, words in (
                (88.0, None, compare_screen.NOT_COUNTED, "no prompt speed below: none of its runs gave one."),
                (None, 4100.0, compare_screen.NOT_COUNTED, "no writing speed below: none of its runs gave one."),
                (None, None, compare_screen.NOT_COUNTED, "no speed below: none of its runs can be counted."),
                (88.0, 4100.0, compare_screen.NOT_COUNTED, "no speed below: none of its runs can be counted."),
                (88.0, None, "another reason", "no speed below: another reason.")):
            with self.subTest(words=words):
                arm = {"warm": writes, "prefill": reads, "spread": 0, "prefill_spread": 0, "text_fail_n": 0}
                lines = compare_screen.verdict(rows, compare_screen.checked(
                    rows, {rows[0].key: arm}, {rows[0].key: why}, {row.key: row.runs for row in rows}))
                self.assertIn(f"{name} has {words}", "\n".join(lines))

    def test_short_and_missing_results(self):
        for speed, words in (((2, None, 300.0), "Writes 300 tokens per second. Only 2 of 4 runs finished."),
                             ((4, None, None), "No speed: none of its 4 runs gave one. The log has what the program said."),
                             (None, "No speed: the measurement did not finish. The log has what the program said.")):
            screen = self.screen(speed=speed)
            screen.read(START.format("litert-lm", "org/m/litert", "long-context-1024-gen256"))
            screen.read("=== cooldown 30s ===")
            self.assertIn(f"\n        {words}", self.out.getvalue())

    def test_answers_that_failed_the_text_check(self):
        for speed, words in (((4, None, None), "No speed: 4 of 4 answers failed the text check. The report shows how the answer starts."),
                             ((4, None, 300.0), "Writes 300 tokens per second.")):
            screen = self.screen(speed=speed)
            screen.read(START.format("litert-lm", "org/m/litert", "long-context-1024-gen256"))
            screen.read("answers failed the text check: 4 of 4")
            screen.read("=== cooldown 30s ===")
            self.assertIn(f"\n        {words}", self.out.getvalue())

    def test_a_step_is_logged_whole(self):
        output = b"plain\n\xff not UTF-8\nprogress\rprogress\n\x1b[1mno newline"
        for verbose in (False, True):
            with self.subTest(verbose=verbose):
                screen = self.screen(verbose)
                before = screen.log_path.read_bytes()
                code = screen.step("run", [sys.executable, "-c", "import os\n"
                                           f"os.write(1, {output[:6]!r}); os.write(2, {output[6:]!r}); raise SystemExit(7)"],
                                   self.work)
                self.assertEqual(code, 7)
                self.assertEqual(screen.log_path.read_bytes()[len(before):], b"Starting the run.\n" + output)
                shown = self.out.getvalue()
                self.assertEqual(shown, "Starting the run.\n" + output.decode("utf-8", "replace") if verbose else "")
                screen.log_path.unlink()

    def test_a_failed_step_shows_the_end_of_the_log(self):
        screen = self.screen()
        screen.write(b"".join(f"line {n}\n".encode() for n in range(40)))
        text = screen.failure("run", 9)
        self.assertRegex(text, r"^The measurement stopped \(exit code 9\)\. The last lines of the log:\n  line 25\n")
        self.assertRegex(text, r"  line 39\nThe whole log: .*compare\.log\nOpen an issue with the log: .*issues$")
        self.assertRegex(screen.failure("run", -9), r"\nA program was ended from outside\. Run the command again\. If .* too little memory for the file\.$")
        # an engine that was killed, and one that crashed; the line of LiteRT-LM before it stands in every good run
        for end, advice in (("LiteRT-LM gave no answers (exit code -9), see /a/log", "A program was ended from outside. Run the command again."),
                            ("LiteRT-LM ended after 0 of its 4 runs (exit code -9)", "A program was ended from outside. Run the command again."),
                            ("LiteRT-LM gave no answers (exit code -4), see /a/log", "Open an issue with the log: ")):
            screen.write(f"Starting the run.\n{HARMLESS}\nrun_linux_cpu: {end}\n".encode())
            text = screen.failure("run", 2)
            self.assertTrue(text.split("compare.log\n")[1].startswith(advice), text)
            self.assertNotIn("The last error in it", text)
        screen.write(b"Starting the run.\n" + b"".join(f"line {n}\n".encode() for n in range(40)))
        # an error of the engine comes again each time: it is said, and a second run is not the advice
        screen.write(TEMPLATE_ERROR.encode())
        text = screen.failure("run", 2)
        self.assertTrue(text.split("compare.log\n")[1].startswith(f"The last error in it: {TEMPLATE}\nIf that is about a model file, a second run ends the same way: "
                                                                  "take another file with --file, or other bits with --set. If not, open an issue with the log: "), text)
        self.assertNotIn("un the command again", text)
        screen.write(f"run_linux_cpu: no usable answers: LiteRT-LM with a/m/m.litertlm: it stopped with an error before it answered: {TEMPLATE}\n".encode())
        self.assertRegex(screen.failure("run", 2), r"^No comparison, and nothing was measured\. LiteRT-LM with a/m/m\.litertlm: it stopped with an error before it answered: "
                                                   r"Failed to apply template: .*\(in template:4\)\nThe speed of a file that .*\nThe whole log: \S+$")
        screen.write(b"Starting the run.\nurllib.error.URLError: <urlopen error [Errno 104] Connection reset by peer>\n")
        self.assertRegex(screen.failure("run", 1), r"The network failed\. Run the command again when it works\.$")
        screen.write(b"Starting the run.\n" + b"".join(f"line {n}\n".encode() for n in range(40)))
        screen.write(b"refusing to start: heavy pipeline running (unified-memory contention): 77 export.py\n")
        self.assertRegex(screen.failure("run", 1), "Another heavy program is running on this machine. Wait until it has ended")
        # the marks between the programs' own lines say nothing to a reader
        screen.write(b"=== CELL a / b / c runs=4 ===\nload average 1.00 1.00 1.00, busy cores 0.20\n\nthe last words\n")
        self.assertRegex(screen.failure("run", 1), r"77 export\.py\n  the last words\nThe whole log")
        screen.write(b"run_linux_cpu: the machine stayed busy for 60 minutes: its load is 42.0.\n")
        self.assertRegex(screen.failure("run", 2), r"^No comparison: this machine stayed busy for 60 minutes: its load is 42\.0\.\nWait "
                                                   r"until the other programs have ended, .*With --now it measures at once")
        # The plan stands before the step in the log. It is not what stopped the step.
        screen.write(b"Records: /a/folder\nStarting the run.\nOSError: [Errno 28] No space left on device\n")
        self.assertRegex(screen.failure("run", 1), r"The last lines of the log:\n  OSError: .*\nThe whole log: .*\nThe disk is full\. Free some "
                                                   r"space, then run the command again\.$")

    def test_stopped_from_outside(self):
        """Through ./bench, as a person starts it. A terminal sends Ctrl-C to every process of the command."""
        (self.work / "runner.sh").write_text(RUNNER)
        shutil.copy2(SCRIPTS.parent / "bench", self.work / "bench")
        (self.work / "scripts").mkdir()
        (self.work / "scripts/compare.py").write_text(f"CELLS = {CELLS!r}\nFILES = {FILES!r}\n{DRIVER}")
        for number, ignore, nohup in ((signal.SIGINT, "", False), (signal.SIGTERM, "", False), (signal.SIGHUP, "", False),
                                      (signal.SIGINT, "1", False), (signal.SIGTERM, "", True)):
            with self.subTest(signal=number.name, engine_ignores_it=bool(ignore), nohup=nohup):
                directory = self.work / f"{number.name}{ignore}{'nohup' if nohup else ''}"
                directory.mkdir()
                started, log = directory / "started", directory / "compare.log"
                run = subprocess.Popen(
                    [sys.executable, str(self.work / "bench"), "compare", str(SCRIPTS), str(self.work / "runner.sh"),
                     str(directory)],
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, cwd=self.work, start_new_session=True,
                    env={**os.environ, "STARTED": str(started), "PYTHON": sys.executable, "IGNORE": ignore,
                         "TIMEOUT": str(SCRIPTS / "lib/stand-in/gtimeout")},
                    preexec_fn=lambda: (signal.signal(signal.SIGINT, signal.default_int_handler),
                                        signal.signal(signal.SIGHUP, signal.SIG_IGN if nohup else signal.SIG_DFL)))
                said = "engine at work"
                self.wait_for_line(log, said, run)
                family = [int(pid) for pid in started.read_text().split()]
                self.assertTrue(all(map(alive, family)))
                if nohup:
                    run.send_signal(signal.SIGHUP)
                    # a program that the signal ends or stops reads nothing after it
                    said = "engine still at work"
                    (directory / "started.more").touch()
                    self.wait_for_line(log, said, run)
                    self.assertTrue(run.poll() is None and all(map(alive, family)))
                if number == signal.SIGINT:
                    os.killpg(run.pid, number)
                else:
                    run.send_signal(number)
                out = run.communicate(timeout=self.LIMIT)[0]
                self.assertEqual(run.returncode, 128 + number, out)
                self.assertEqual([pid for pid in family if alive(pid)], [])
                name = f"{directory.name}/compare.log"
                self.assertIn("2 of 3  LiteRT-LM reads a long text and writes an answer\n"
                              "compare: Stopped after 1 of 3 measurements. A comparison cannot be continued: run the command "
                              f"again to start a new one. What the programs printed so far is in {name}\n", out)
                self.assertIn(f"Everything the programs print is in {name}\n", out)
                self.assertTrue(log.read_text().endswith(f"{said}\n"))
                self.assertEqual(re.findall(r"[\x00-\x09\x0b-\x1f\x7f]", out), [])  # a pipe gets plain lines

    def test_a_process_that_no_signal_ends_is_named(self):
        """One that hangs in the kernel ignores even a kill. Here the signals are swallowed; its output stays open too.

        The clock is the program's own pauses: how long this machine takes for a `ps` between them changes nothing."""
        screen, real, children, pauses = self.screen(), subprocess.Popen, [], []

        def popen(command, *args, **options):
            child = real(command, *args, **options)
            if command[0] == "sleep":
                children.append(child)
                signal.raise_signal(signal.SIGTERM)
            return child

        said = io.StringIO()
        with patch.object(compare_screen.subprocess, "Popen", side_effect=popen), contextlib.redirect_stderr(said), \
                patch.multiple(compare_screen, STOP_SECONDS=1, GIVE_UP_SECONDS=2), patch.object(compare_screen.os, "kill") as kill, \
                patch.object(compare_screen, "time", Mock(monotonic=lambda: sum(pauses), sleep=pauses.append)), \
                self.assertRaises(compare_screen.Stopped):
            screen.step("run", ["sleep", str(self.LIMIT)], self.work)
        # it gave up, and did not wait for the end of the output
        self.assertTrue(alive(children[0].pid))
        self.assertRegex(said.getvalue(), rf"^compare: Still running 2 seconds after the stop, .*: sleep \(process {children[0].pid}\)\.")
        # one signal before each pause: the friendly one for the first second, the kill in the next
        clock = [sum(pauses[:n]) for n in range(len(pauses))]
        self.assertEqual([call.args for call in kill.call_args_list],
                         [(children[0].pid, signal.SIGKILL if now > 1 else signal.SIGTERM) for now in clock])
        self.assertTrue(clock[-1] > 1 and sum(pauses) > 2)
        children[0].kill()
        children[0].wait()

    def test_a_process_that_has_ended_is_not_waited_for(self):
        """Its parent has not asked yet how it ended, so its number is still there, and no signal can end it again."""
        child = subprocess.Popen(["true"], start_new_session=True)
        deadline = time.monotonic() + self.LIMIT
        while compare_screen.session_members(child.pid) and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual(compare_screen.session_members(child.pid), {})
        self.assertIsNone(child.returncode)
        child.wait()

    def test_stopped_while_a_step_starts(self):
        """Ctrl-C between the start of the child and the moment this program knows its number."""
        screen, real, children = self.screen(), subprocess.Popen, []

        def popen(*args, **options):
            children.append(real(*args, **options))
            os.kill(os.getpid(), signal.SIGINT)
            return children[-1]

        before = signal.getsignal(signal.SIGINT)
        with patch.object(compare_screen.subprocess, "Popen", side_effect=popen), \
                self.assertRaises(compare_screen.Stopped) as stopped:
            screen.step("run", ["sleep", "60"], self.work)
        self.assertEqual(stopped.exception.args, (signal.SIGINT,))
        self.assertFalse(alive(children[0].pid))
        self.assertEqual(signal.getsignal(signal.SIGINT), before)


if __name__ == "__main__":
    unittest.main()

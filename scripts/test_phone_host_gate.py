"""Exercise phone host admission without a quiet-window service or a phone."""

import argparse
import contextlib
import datetime
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import ExitStack, redirect_stderr
from types import SimpleNamespace
from unittest.mock import patch

import dashboard_job
import phone_host_gate as gate

REAL_DATETIME = datetime.datetime

FAKE_WAIT = """
import json
import os
from pathlib import Path
import sys
import time

assert sys.argv[-2:] == ["--", "true"]
with open(os.environ["WAIT_EVENTS"] + ".asked", "a") as asked:
    asked.write("asked\\n")
lock = Path(os.environ["QUIET_LOCK"])
assert lock.is_file()
assert not list(lock.parent.glob(lock.name + ".transfers/[0-9]*"))
window = json.loads(lock.read_text())
Path(os.environ["WAIT_EVENTS"]).write_text(json.dumps({
    "argv": sys.argv[1:], "class": os.environ.get("QUIET_CLASS"),
    "lane": os.environ.get("QUIET_LANE"), "window": window,
}))
if window:
    assert "--waiting-windows" not in sys.argv
    assert "--lane" in sys.argv and os.environ.get("QUIET_CLASS") == "bench"
    if not os.environ.get("QUIET_LANE"):
        time.sleep(window["wait_s"])
        Path(os.environ["WAIT_EVENTS"] + ".waited").touch()
    sys.exit(window.get("rc", 0))
"""

FAKE_XCRUN = """
import json
import os
from pathlib import Path
import sys

args = sys.argv[1:]
lock = Path(os.environ["QUIET_LOCK"])
marks = list(lock.parent.glob(lock.name + ".transfers/[0-9]*"))
if args[:4] == ["devicectl", "device", "info", "files"]:
    assert args[args.index("--subdirectory") + 1] == "Documents/results"
    assert not marks
    if os.environ.get("FAKE_LISTINGS"):
        with open(os.environ["FAKE_LISTINGS"], "a") as seen:
            seen.write("listed\\n")
    if os.environ.get("FAKE_LISTING_FAILS"):
        sys.exit(1)
    sizes = [1024, int(os.environ["FAKE_RESULTS_SIZE"]) - 1024]
    entries = [{"relativePath": f"file{i}", "resources": {"isDirectory": False},
                "metadata": {"size": size}} for i, size in enumerate(sizes)]
    Path(args[args.index("-j") + 1]).write_text(json.dumps({"result": {"files": entries}}))
elif args[:4] == ["devicectl", "device", "copy", "from"]:
    waited = Path(os.environ["WAIT_EVENTS"]).is_file()
    if int(args[args.index("--timeout") + 1]) < 300:
        assert not waited and os.environ.get("FAKE_LISTING_FAILS")
        if os.environ.get("FAKE_COPY_SLOW"):
            sys.exit(1)
    elif os.environ.get("FAKE_LISTING_FAILS"):
        assert waited
    else:
        assert waited == (int(os.environ["FAKE_RESULTS_SIZE"]) >= 64 * 1024 * 1024)
    assert args[args.index("--source") + 1] == "Documents/results"
    result = Path(args[args.index("--destination") + 1]) / "copy-observed"
    result.write_text(marks[0].read_text() if marks else "null")
else:
    sys.exit(2)
"""


FAKE_PHONE = """
import datetime
import json
import os
from pathlib import Path
import shutil
import sys

args, phone, top = sys.argv[1:], Path(os.environ["FAKE_PHONE"]), "Documents/results"
arg = lambda name: args[args.index(name) + 1]
if args[:4] == ["devicectl", "device", "info", "files"]:
    folder = phone / arg("--subdirectory")[len(top) + 1:]
    entries = []
    for p in sorted(folder.iterdir()):
        when = datetime.datetime.fromtimestamp(p.stat().st_mtime, datetime.timezone.utc)
        entries.append({"relativePath": p.name, "resources": {"isDirectory": p.is_dir()}, "metadata": {"size": p.stat().st_size, **(
            {} if p.name.endswith(os.environ.get("FAKE_UNDATED", "/")) else {"lastModDate": when.replace(microsecond=0).isoformat(timespec="milliseconds").replace("+00:00", "Z")})}})
    Path(arg("-j")).write_text(json.dumps({"result": {"files": entries}}))
elif args[:4] == ["devicectl", "device", "copy", "from"]:
    with open(os.environ["FAKE_ASKED"], "a") as seen:
        seen.write(arg("--source") + "\\t" + arg("--timeout") + "\\n")
    name = arg("--source")[len(top) + 1:]
    if not name:
        assert not any(p.is_file() for p in Path(arg("--destination")).rglob("*"))
        shutil.copytree(phone, arg("--destination"), dirs_exist_ok=True)
        if cut := os.environ.get("FAKE_CUTS"):
            for one in cut.split():
                p = Path(arg("--destination")) / one
                p.write_bytes(p.read_bytes()[:-3])
            sys.exit(1)
    elif name == os.environ.get("FAKE_REFUSES"):
        sys.exit("ERROR: The file could not be copied.")
    else:       # like a copy of the folder, it keeps the file's time
        shutil.copy2(phone / name, arg("--destination"))
else:
    sys.exit(2)
"""


class PhoneHostGateTest(unittest.TestCase):
    def setUp(self):
        contexts = ExitStack()
        self.addCleanup(contexts.close)
        temp = contexts.enter_context(tempfile.TemporaryDirectory())
        self.root = Path(temp)
        self.tool = self.root / "quiet_wait.py"
        self.tool.write_text(FAKE_WAIT)
        self.table = self.root / "ranks"
        self.table.write_text("slot 6-10 0-60\nslot 19-21 0-60\n")
        self.lock = self.root / "lock"
        self.window(None)
        self.events = self.root / "events"
        self.marks = self.root / "lock.transfers"
        self.log = contexts.enter_context(redirect_stderr(io.StringIO()))
        contexts.enter_context(patch.dict(os.environ, {
            gate.WAIT_TOOL: str(self.tool), gate.RELEASE_BY: "",
            "BENCH_QUIET_TOOLS": str(self.root), "QUIET_LOCK": str(self.lock),
            "QUIET_RANKS": str(self.table), "WAIT_EVENTS": str(self.events),
        }))
        self.clock = contexts.enter_context(patch.object(gate.datetime, "datetime"))
        self.at(7)

    def at(self, hour, minute=0):
        self.clock.now.return_value = REAL_DATETIME(2026, 12, 3, hour, minute)

    def window(self, value):
        self.lock.write_text(json.dumps(value))

    def asked(self):
        """How often the wait tool was started."""
        path = self.root / "events.asked"
        return len(path.read_text().splitlines()) if path.exists() else 0

    def test_waiting_window_delays_step(self):
        self.window({"state": "waiting", "rank": 3, "wait_s": 0.2})
        start = time.monotonic()
        with gate.host_stage("summary"):
            self.assertGreaterEqual(time.monotonic() - start, 0.2)
            self.assertTrue(self.events.is_file())

    def test_clear_window_does_not_poll(self):
        """One question and no pause of the gate's own, here and in the helper process it starts (wait_as_bench)."""
        with patch.object(gate.time, "sleep") as nap:
            with gate.host_stage("render"):
                self.assertEqual(self.asked(), 1)
            self.assertEqual(gate.wait_as_bench(str(self.tool), "", "render"), 0)
        self.assertEqual(self.asked(), 2)
        nap.assert_not_called()
        self.assertIsNone(json.loads(self.events.read_text())["window"])

    def test_known_small_step_never_waits(self):
        self.window({"state": "open", "rank": 1, "wait_s": 5})
        with patch.object(gate.time, "sleep") as nap:
            for size in (0, 48, gate.MIN_TRANSFER - 1):
                with gate.host_stage("push short-chat.txt", size):
                    pass
        nap.assert_not_called()
        self.assertEqual(self.asked(), 0)
        self.assertFalse(self.events.exists())
        self.assertFalse(self.marks.exists())

    def test_cached_hub_file_counts_as_nothing_to_fetch(self):
        android = Path(__file__).resolve().parents[1] / "android" / "bench"
        with patch.object(sys, "path", [str(android), *sys.path]):
            import run_cell
        sha = "a" * 64
        repo = self.root / "hub" / "models--org--model"
        (repo / "blobs").mkdir(parents=True)
        (repo / "blobs" / sha).write_bytes(b"x" * 10)
        (repo / "snapshots" / "r1").mkdir(parents=True)
        (repo / "snapshots" / "r1" / "m").symlink_to(repo / "blobs" / sha)
        for name, model, hub_sha, size, want in (
                ("same blob", "org/model", sha, 10, 0), ("moved on the Hub", "org/model", "b" * 64, 10, 10),
                ("cut short", "org/model", sha, 11, 11), ("not cached", "org/other", sha, 10, 10)):
            with self.subTest(name), patch.dict(os.environ, {"HF_HUB_CACHE": str(self.root / "hub")}):
                entry = SimpleNamespace(rfilename="m", size=size, lfs=SimpleNamespace(sha256=hub_sha))
                self.assertEqual(run_cell.bytes_to_fetch(model, entry), want)
        self.assertIsNone(run_cell.bytes_to_fetch("org/model", SimpleNamespace(rfilename="m", size=None, lfs=None)))

    def test_outside_band_skips_wait_and_marks_large_stage(self):
        self.at(10)
        with gate.host_stage("model push", gate.MIN_TRANSFER):
            mark = json.loads((self.marks / str(os.getpid())).read_text())
            self.assertEqual(mark["bytes"], gate.MIN_TRANSFER)
            self.assertEqual(mark["stage"], "model push")
            self.assertEqual(mark["kind"], "hold")
        self.assertFalse(list(self.marks.iterdir()))
        self.assertFalse(self.events.exists())
        self.assertIn("marked 67108864 bytes", self.log.getvalue())

    def test_long_in_band_stage_warns_once_and_cleans_up_on_failure(self):
        with patch.object(gate, "wait_for_step"), patch.object(gate.time, "monotonic", side_effect=[0, 300.1]):
            with self.assertRaisesRegex(ValueError, "fixture"):
                with gate.host_stage("model hash", gate.MIN_TRANSFER):
                    self.assertTrue((self.marks / str(os.getpid())).is_file())
                    raise ValueError("fixture")
        self.assertFalse(list(self.marks.iterdir()))
        warnings = [line for line in self.log.getvalue().splitlines() if line.startswith("WARN")]
        self.assertEqual(len(warnings), 1)
        self.assertIn("model hash: 67108864 bytes, 300.100 s, band 06:00-10:00", warnings[0])

    def test_hand_run_gives_an_open_lower_ranked_window_its_turn(self):
        self.window({"state": "open", "rank": 4, "wait_s": 0.2})
        with patch.dict(os.environ, {"QUIET_LANE": "rank-one-hand-run"}):
            start = time.monotonic()
            with gate.host_stage("post"):
                self.assertGreaterEqual(time.monotonic() - start, 0.2)
        event = json.loads(self.events.read_text())
        self.assertIsNone(event["lane"])
        self.assertEqual(event["class"], "bench")
        self.assertIn("--lane", event["argv"])

    def test_declared_leg_marks_wait_for_legs_only(self):
        (self.root / "leg_mark.py").write_text("def declared():\n    return True\n")
        with gate.host_stage("results pull"):
            pass
        argv = json.loads(self.events.read_text())["argv"]
        self.assertIn("--legs", argv)
        self.assertNotIn("--lane", argv)

    def test_undeclared_or_broken_leg_marks_keep_window_wait(self):
        for body in ("def declared():\n    return False\n", "def declared():\n    raise OSError('fixture')\n"):
            with self.subTest(body=body):
                (self.root / "leg_mark.py").write_text(body)
                with gate.host_stage("results pull"):
                    pass
                argv = json.loads(self.events.read_text())["argv"]
                self.assertIn("--lane", argv)
                self.assertNotIn("--legs", argv)

    def test_release_deadline_ends_wait_and_stage_runs(self):
        for seconds in (1, 5, 25, 60):      # a busy computer may need longer than the first ones until the wait has begun
            self.log.seek(0)
            self.log.truncate()
            self.window({"state": "waiting", "rank": 2, "wait_s": seconds + 20})
            with patch.dict(os.environ, {gate.RELEASE_BY: str(time.time() + seconds)}):
                with gate.host_stage("model push", gate.MIN_TRANSFER):
                    self.assertTrue((self.marks / str(os.getpid())).is_file())
            self.assertFalse(list(self.marks.iterdir()))
            if self.events.exists() and self.events.read_text():
                break
        self.assertFalse((self.root / "events.waited").exists(), "the wait went on after the deadline")
        self.assertIn("--max-wait", json.loads(self.events.read_text())["argv"])
        self.assertEqual(self.log.getvalue().count("release_by ended wait"), 1)

    def test_passed_deadline_runs_stage_without_starting_wait(self):
        with patch.dict(os.environ, {gate.RELEASE_BY: str(time.time() - 10)}):
            with gate.host_stage("summary rebuild"):
                self.assertFalse(self.events.exists())
        self.assertEqual(self.log.getvalue(), "")

    def test_wait_failure_warns_once_and_stage_runs(self):
        self.window({"state": "waiting", "rank": 2, "wait_s": 0, "rc": 23})
        with gate.host_stage("summary rebuild"):
            self.assertTrue(self.events.exists())
        warnings = self.log.getvalue().splitlines()
        self.assertEqual(len(warnings), 1)
        self.assertIn("WARN phone host summary rebuild: wait failed (quiet_wait exit 23)", warnings[0])

    def test_missing_tool_logs_once_and_disables_gate(self):
        self.tool.unlink()
        args = argparse.Namespace(dry_run=False)
        dev = {"platform": "android"}
        with patch.object(dashboard_job, "_quiet_tool_missing_logged", False), patch.object(dashboard_job, "log") as log:
            settings = dashboard_job.phone_gate_env(dev, args)
            with gate.host_stage("hash", gate.MIN_TRANSFER, env=settings):
                pass
            dashboard_job.phone_gate_env(dev, args)
        log.assert_called_once()
        self.assertIn("quiet tools unavailable", log.call_args.args[0])
        self.assertEqual(settings, {})
        self.assertFalse(self.events.exists())
        self.assertFalse(self.marks.exists())

    def test_configured_bands_and_fallback(self):
        self.assertIsNone(gate.band_at(REAL_DATETIME(2026, 12, 3, 5, 59)))
        self.assertEqual(gate.band_at(REAL_DATETIME(2026, 12, 3, 19)), "19:00-21:00")
        self.table.write_text("slot off\n")
        self.assertIsNone(gate.band_at(REAL_DATETIME(2026, 12, 3, 7)))
        self.table.unlink()
        self.assertEqual(gate.band_at(REAL_DATETIME(2026, 12, 3, 7)), "06:00-10:00")
        self.assertEqual(gate.band_at(REAL_DATETIME(2026, 12, 3, 7), {}), "06:00-10:00")

    def test_sitting_passes_tool_and_release_deadline(self):
        args = argparse.Namespace(dry_run=False, started_at=REAL_DATETIME(2026, 12, 3, 5, 30))
        dev = {"platform": "iphone", "release_by": "08:00"}
        settings = dashboard_job.phone_gate_env(dev, args)
        self.assertEqual(settings[gate.WAIT_TOOL], str(self.tool))
        self.assertEqual(float(settings[gate.RELEASE_BY]), REAL_DATETIME(2026, 12, 3, 8).timestamp())

    def test_sitting_resolves_table_and_lock_from_configured_rank_tool(self):
        local_paths = self.root / "local-paths.json"
        local_paths.write_text(json.dumps({"quiet_tools": str(self.root)}))
        (self.root / "quiet_rank.py").write_text(f"TABLE = {str(self.table)!r}\nLOCK = {str(self.lock)!r}\n")
        dev = {"platform": "android"}
        args = argparse.Namespace(dry_run=False)
        with (patch.dict(os.environ, {"QUIET_RANKS": "", "QUIET_LOCK": "", "BENCH_QUIET_TOOLS": ""}),
              patch.object(dashboard_job, "LOCAL_PATHS", str(local_paths))):
            settings = dashboard_job.phone_gate_env(dev, args)
        self.assertEqual(settings["QUIET_RANKS"], str(self.table))
        self.assertEqual(settings["QUIET_LOCK"], str(self.lock))

    def test_post_wait_ignores_release_deadline_and_failure(self):
        self.window({"state": "open", "rank": 3, "wait_s": 0, "rc": 23})
        dev = {"platform": "iphone", "release_by": "08:00"}
        args = argparse.Namespace(dry_run=False, started_at=REAL_DATETIME(2026, 12, 3, 5, 30))
        ran = self.root / "post-ran"
        post = self.root / "post.py"
        post.write_text(f"from pathlib import Path\nPath({str(ran)!r}).touch()\n")
        with (patch.object(dashboard_job, "ROOT", str(self.root)), patch.object(dashboard_job, "POST", str(post)),
              patch.object(dashboard_job, "LOG_DIR", str(self.root)), patch.object(dashboard_job, "log") as log,
              patch.dict(os.environ, {gate.RELEASE_BY: str(time.time() - 10)})):
            self.assertNotIn(gate.RELEASE_BY, dashboard_job.phone_gate_env(dev, args, after_release=True))
            dashboard_job.leave_post("fixture", dev, args, dashboard_job.EXIT_OK, ["fixture"])
            self.assertFalse(ran.exists())
            dashboard_job.after_phone()
        self.assertTrue(ran.is_file())
        self.assertNotIn("--max-wait", json.loads(self.events.read_text())["argv"])
        self.assertEqual(sum(call.args[0].startswith("WARN phone host post-sitting") for call in log.call_args_list), 1)

    def test_a_machine_of_its_own_waits_like_a_phone(self):
        """Its engines run elsewhere, but the summary and the post run on this Mac, beside whatever is timed here."""
        args = argparse.Namespace(dry_run=False)
        with patch.dict(os.environ, {"BENCH_QUIET_TOOLS": str(self.tool.parent)}):
            for platform in ("android", "iphone", *dashboard_job.HOST_RUNNERS):
                with self.subTest(platform=platform):
                    settings = dashboard_job.phone_gate_env({"platform": platform}, args, after_release=True)
                    self.assertEqual(settings[gate.WAIT_TOOL], str(self.tool))
            self.assertEqual(dashboard_job.phone_gate_env({"platform": "mac"}, args, after_release=True), {})
            self.assertEqual(dashboard_job.phone_gate_env({"platform": "windows"}, argparse.Namespace(dry_run=True)), {})

    @staticmethod
    def nothing(module):
        raise module.End(0, "nothing pending this week")

    def repository(self, root, folder):
        (Path(root) / folder).mkdir(parents=True)
        for words in (["init", "-q"], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "t"]):
            subprocess.run(["git", "-C", root, *words], check=True)

    def test_a_noted_list_is_its_own_firings(self):
        """A list is noted before its folder is in place, and while that firing lives no other one takes the note up."""
        job, asks = dashboard_job, ("import sys; sys.path.insert(0, sys.argv[1]); import dashboard_job as job; job.LOG_DIR = sys.argv[2]; "
                                    "print('mine' if job._try_lock('.post.lock.pc') is None else 'another one is at it')")
        with tempfile.TemporaryDirectory() as logs, tempfile.TemporaryDirectory() as root, patch.multiple(
                job, ROOT=root, LOG_DIR=logs, _LOG=None, _LOCKS={}, NO_POST=False):
            other = lambda: subprocess.run([sys.executable, "-B", "-c", asks, str(Path(__file__).parent), logs], capture_output=True, text=True).stdout.strip()
            noted = lambda: [(o["dirs"], o["extra"], o["tries"]) for o in json.loads((Path(logs) / "pc-post.json").read_text())]
            job.note_posts("pc", [([], ["--x"])])
            self.assertEqual((os.listdir(logs), other()), ([], "mine"))      # nothing to post: no note, no lock
            job.note_posts("pc", [(["results/raw/a"], ("--x",))])
            self.assertEqual((noted(), other()), ([(["results/raw/a"], ["--x"], 0)], "another one is at it"))
            self.repository(root, "results/raw/a")
            job.note_posts("pc", [(["results/raw/b"], [])])
            self.assertEqual([dirs for dirs, _, _ in noted()], [["results/raw/a"], ["results/raw/b"]])     # an earlier list's stays
            job.note_posts("pc", [(["results/raw/b"], [])], instead_of=["results/raw/a", "results/raw/b"])
            self.assertEqual([dirs for dirs, _, _ in noted()], [["results/raw/b"]])      # of a sitting: a part's goes
            job._unlock(".post.lock.pc")
            self.assertEqual(other(), "mine")        # as when that firing has ended, however it ended
            with patch.object(job, "NO_POST", True):
                job.note_posts("pc", [(["results/raw/c"], [])])
            self.assertEqual([dirs for dirs, _, _ in noted()], [["results/raw/b"]])

    def test_a_post_waits_while_main_is_kept_still(self):
        """In the hours of no_push a list keeps its note and no try is counted; after them, and without hours that can be read, it is posted."""
        job, now = dashboard_job, REAL_DATETIME.now()
        at = lambda hours: (now + datetime.timedelta(hours=hours)).strftime("%Y-%m-%d %H:%M")
        with tempfile.TemporaryDirectory() as logs, tempfile.TemporaryDirectory() as root:
            paths, mine = Path(logs, "local-paths.json"), (["results/raw/a"], ["--x"])
            noted = lambda: [(o["dirs"], o["extra"], o["tries"]) for o in json.loads((Path(logs) / "pc-post.json").read_text())]
            self.repository(root, "results/raw/a")
            with patch.multiple(job, ROOT=root, LOG_DIR=logs, LOCAL_PATHS=str(paths), _LOG=None, _LOCKS={}, NO_POST=False), \
                    patch.object(job, "post_sitting") as sent, patch.object(job, "say_unlooked"), patch.object(job, "ledger"), \
                    patch.object(job, "log") as said, patch.object(gate.datetime, "datetime", REAL_DATETIME):      # the clock of this class stands
                paths.write_text(json.dumps({"no_push": [[at(-1), at(1)]]}))
                job.post_owed("pc", *mine)          # its own list, noted by nobody yet
                self.assertEqual(noted(), [(*mine, 0)])
                job.post_owed("pc")
                job.post_noted("pc", *mine)
                self.assertEqual((sent.call_count, noted()), (0, [(*mine, 0)]))
                self.assertEqual([c for c in map(str, said.call_args_list) if "nothing goes onto main until then" not in c], [])
                for settings in ({"no_push": [[at(-3), at(-1)]]}, {}, {"no_push": "Sunday"}, []):
                    paths.write_text(json.dumps(settings))
                    sent.reset_mock()
                    job.post_noted("pc", *mine)
                    self.assertEqual(sent.call_count, 1, settings)
                paths.unlink()
                job.post_noted("pc", *mine)
                self.assertEqual(sent.call_count, 2)
                job._unlock(".post.lock.pc")

    def test_a_post_counts_when_the_child_starts(self):
        job = dashboard_job
        folder = "results/raw/week"
        self.repository(self.root, folder)
        post = self.root / "post.py"
        post.write_text("from pathlib import Path\nPath('started').touch()\nraise SystemExit(1)\n")
        note = self.root / "pc-post.json"
        def tries():
            return json.loads(note.read_text())[0]["tries"]
        with patch.multiple(job, ROOT=str(self.root), LOG_DIR=str(self.root), POST=str(post), _LOG=None,
                            _LOCKS={}, NO_POST=False), patch.object(job, "log"), patch.object(job, "posts_wait", return_value=False):
            job._write_owed("pc", [dict(dirs=[folder], extra=[], tries=0)])
            with patch.object(job, "host_stage", side_effect=KeyboardInterrupt):
                for _ in range(3):
                    with self.assertRaises(KeyboardInterrupt):
                        job.post_owed("pc", gate={})
            self.assertEqual(tries(), 0)
            self.assertFalse((self.root / "started").exists())
            with patch.object(job, "PY", str(self.root / "no-python")):
                job.post_owed("pc")
                job.post_noted("pc", [folder])
            self.assertEqual(tries(), 0)
            with patch.object(job, "host_stage", return_value=contextlib.nullcontext()):
                job.post_owed("pc", gate={})
            self.assertTrue((self.root / "started").exists())
            self.assertEqual(tries(), 1)
            post.write_text("import time\ntime.sleep(30)\n")
            with patch.object(job, "POST_TIMEOUT_S", 0.1):
                job.post_noted("pc", [folder])
            self.assertEqual(tries(), 2)

    def test_the_windows_weeks_last_steps_wait(self):
        import windows_week
        session = dict(admitted=True, cells_with_records=1, cells_expected=1, repeated_runs=0, gate_deferred=[])
        asked, want, said = [], {"wait": "{'after_release': True}"}, []

        def stage(step, *, env, logger):
            asked.append((step, env))
            return contextlib.nullcontext()
        with tempfile.TemporaryDirectory() as logs, tempfile.TemporaryDirectory() as root, patch.multiple(
                dashboard_job, ROOT=root, LOG_DIR=logs, _LOG=None, open_log=lambda *a: None, host_stage=stage, sh=lambda *a, **k: (0, ""), write_session=lambda *a: None,
                post_args=lambda *a: ["--x"], phone_gate_env=lambda *a, **k: {"wait": str(k)}), \
                patch.object(dashboard_job, "post_sitting") as post, patch.multiple(
                windows_week, host_facts=lambda key: {}, give_hold=lambda *a: False), patch.multiple(
                windows_week.Week, environment=lambda *a: None, attend=lambda *a: "OK", fetch=lambda *a: None,
                record=lambda *a: session, lines=lambda *a: None):
            week = windows_week.Week({}, "pc", {"platform": "windows", "display": "a PC"}, argparse.Namespace(device="auto", cells=None, dry_run=False))
            self.assertEqual(week.close({"id": "w", "runs": [{"campaign": "results/raw/w"}]}, None), 0)
            self.assertEqual(asked, [("summary rebuild", want)])
            self.assertEqual((post.call_args.args[1], post.call_args.kwargs["gate"]), (["results/raw/w"], want))
            # a firing that dies while its post waits leaves the post to the next one, which has nothing to run
            post.reset_mock()
            post.side_effect = KeyboardInterrupt
            self.repository(dashboard_job.ROOT, "results/raw/w2")
            with self.assertRaises(KeyboardInterrupt):
                week.close({"id": "w", "runs": [{"campaign": "results/raw/w2"}]}, None)
            post.side_effect = lambda *a, on_start, **kw: on_start()
            with patch.object(windows_week.Week, "run", side_effect=lambda: self.nothing(windows_week)), \
                    patch.object(windows_week.Week, "end", lambda self, why: said.append(why.words) or why.code):
                for _ in range(4):
                    windows_week.firing({}, "pc", week.dev, argparse.Namespace(device="auto", cells=None, dry_run=False, no_post=False))
            self.assertEqual([c.args[1] for c in post.call_args_list], [["results/raw/w2"]] * (1 + dashboard_job.POST_TRIES))
            self.assertIn("the post of results/raw/w2 had not ended, it follows now", said[0])
            self.assertIn("NOT PUBLIC after 3 posts, a person runs: python3 scripts/dashboard_post.py results/raw/w2", said[-1])
            post.reset_mock()
            asked.clear()
            week.close({"id": "w", "runs": [{"campaign": "results/raw/w"}]}, None)
            week.rebuild = False    # closed by a process that is no sitting: the post alone writes the summary
            week.close({"id": "w", "runs": [{"campaign": "results/raw/w"}]}, None)
            self.assertEqual((len(asked), post.call_count), (1, 2))

    def test_android_model_download_hash_and_push_are_marked_separately(self):
        android = Path(__file__).resolve().parents[1] / "android" / "bench"
        with patch.object(sys, "path", [str(android), *sys.path]):
            import run_cell

        model = self.root / "fixture.litertlm"
        with model.open("wb") as file:
            file.truncate(gate.MIN_TRANSFER)
        ran = []

        def record(stage, returned):
            mark = json.loads((self.marks / str(os.getpid())).read_text())
            self.assertEqual(mark["bytes"], gate.MIN_TRANSFER)
            self.assertEqual(mark["stage"], f"{stage} fixture.litertlm")
            ran.append(stage)
            return returned

        hub = SimpleNamespace(
            list_repo_files=lambda repo: [model.name],
            HfApi=lambda: SimpleNamespace(model_info=lambda *a, **k: SimpleNamespace(
                siblings=[SimpleNamespace(rfilename=model.name, size=gate.MIN_TRANSFER)])),
            hf_hub_download=lambda *a, **k: record("download", str(model)))
        with (patch.dict(sys.modules, {"huggingface_hub": hub}),
              patch.object(run_cell.ortgenai_recipe, "sha256", side_effect=lambda p: record("hash", "digest")),
              patch.object(run_cell, "device_file_state", side_effect=[(None, None), ((gate.MIN_TRANSFER, 1), None)]),
              patch.object(run_cell, "device_sha256", return_value="digest"),
              patch.object(run_cell, "adb", side_effect=lambda args, *a, **k:
                           record("push", "") if args[0] == "push" else "")):
            run_cell.ensure_model("org/model", model.name, "litert-lm", "fixture")
        self.assertEqual(ran, ["download", "hash", "push"])
        self.assertFalse(list(self.marks.iterdir()))

    def test_a_large_file_is_read_for_its_hash_once(self):
        """Every launch asks for the hash of its model file: the first one reads the file and waits for its turn, the next
        ones do neither. A file with other bytes is read again, also with its size and its time as before."""
        android = Path(__file__).resolve().parents[1] / "android" / "bench"
        with patch.object(sys, "path", [str(android), *sys.path]):
            import run_cell

        model, notes, read = self.root / "fixture.litertlm", self.root / "file-hashes", run_cell.ortgenai_recipe.sha256
        with model.open("wb") as file:
            file.truncate(gate.MIN_TRANSFER)
        with (patch.object(run_cell, "KNOWN_HASHES", str(notes)),
              patch.object(run_cell.ortgenai_recipe, "sha256", side_effect=read) as reads):
            first = run_cell.sha256_file(str(model))
            self.assertEqual((first, reads.call_count, self.asked()), (read(str(model)), 1, 1))
            self.assertEqual({run_cell.sha256_file(str(model)) for _ in range(3)}, {first})
            self.assertEqual((reads.call_count, self.asked()), (1, 1))
            before = model.stat()
            with model.open("r+b") as file:
                file.write(b"other")
            os.utime(model, ns=(before.st_atime_ns, before.st_mtime_ns))
            self.assertEqual((model.stat().st_size, model.stat().st_mtime_ns), (before.st_size, before.st_mtime_ns))
            second = run_cell.sha256_file(str(model))
            self.assertEqual((second, second != first, reads.call_count), (read(str(model)), True, 2))
            for note in notes.iterdir():
                note.write_text("")                                 # cut while it was written
            self.assertEqual((run_cell.sha256_file(str(model)), reads.call_count), (second, 3))
            small = self.root / "short-chat.txt"
            small.write_text("one")
            run_cell.sha256_file(str(small))
            self.assertEqual(len(list(notes.iterdir())), 2)         # the two contents of the large file
        with patch.object(run_cell, "KNOWN_HASHES", str(small / "file-hashes")):      # no place to keep it
            self.assertEqual(run_cell.sha256_file(str(model)), second)
        self.assertIn("phone host hash fixture.litertlm: not kept for the next launch", self.log.getvalue())

    def test_iphone_pull_marks_full_source_directory_only_at_threshold(self):
        xcrun = self.root / "xcrun"
        xcrun.write_text(f"#!{sys.executable}\n" + FAKE_XCRUN)
        xcrun.chmod(0o755)
        for size in (gate.MIN_TRANSFER - 1, gate.MIN_TRANSFER):
            with self.subTest(size=size):
                dest = self.root / str(size)
                dest.mkdir()
                with patch.dict(os.environ, {"PATH": str(self.root) + os.pathsep + os.environ["PATH"],
                                             "FAKE_RESULTS_SIZE": str(size)}):
                    self.assertEqual(gate.iphone_pull("fake", "org.fixture", str(dest)), 0)
                observed = json.loads((dest / "copy-observed").read_text())
                if size < gate.MIN_TRANSFER:
                    self.assertIsNone(observed)
                else:
                    self.assertEqual(observed["bytes"], size)
                    self.assertEqual(observed["stage"], "iPhone results pull")
                    self.assertFalse(list(self.marks.iterdir()))

    def pull(self, name, **env):
        xcrun = self.root / "xcrun"
        xcrun.write_text(f"#!{sys.executable}\n" + FAKE_XCRUN)
        xcrun.chmod(0o755)
        dest = self.root / name
        dest.mkdir()
        with patch.dict(os.environ, {"PATH": str(self.root) + os.pathsep + os.environ["PATH"], "FAKE_RESULTS_SIZE": "4096",
                                     "FAKE_LISTINGS": str(self.root / "listings"), **env}):
            self.assertEqual(gate.iphone_pull("fake", "org.fixture", str(dest)), 0)
        self.assertTrue((dest / "copy-observed").is_file())
        listings = self.root / "listings"
        return len(listings.read_text().splitlines()) if listings.is_file() else 0

    def test_iphone_pull_of_unknown_size_does_not_wait_unless_it_is_long(self):
        self.window({"state": "open", "rank": 1, "wait_s": 5})
        self.assertEqual(self.pull("unknown", FAKE_LISTING_FAILS="1"), 2)
        self.assertEqual(self.asked(), 0)
        self.assertFalse(self.events.exists())
        self.window({"state": "waiting", "rank": 2, "wait_s": 0})
        self.pull("slow", FAKE_LISTING_FAILS="1", FAKE_COPY_SLOW="1")
        self.assertTrue(self.events.is_file())
        self.assertIn("again as a large copy", self.log.getvalue())

    def phone_with(self, records):
        """A phone that holds these records {name: seconds since 1970}, and what it was asked: a line for each copy, its source and its limit."""
        self.clock.fromisoformat = REAL_DATETIME.fromisoformat
        phone, asked = self.root / "phone", self.root / "asked"
        shutil.rmtree(phone, ignore_errors=True)
        phone.mkdir()
        for name, when in records.items():
            (phone / name).parent.mkdir(parents=True, exist_ok=True)
            (phone / name).write_text(json.dumps({"name": name}) + "\n" + (json.dumps({"turn": 2}) + "\n" if name.endswith(".ndjson") else ""))
            os.utime(phone / name, (when, when))
        asked.write_text("")
        xcrun = self.root / "xcrun"
        xcrun.write_text(f"#!{sys.executable}\n" + FAKE_PHONE)
        xcrun.chmod(0o755)
        return asked

    def new_records(self, name, stamp, campaign=None, code=0, **env):
        """The files of one pull, as {name: seconds since 1970}."""
        dest = self.root / name
        dest.mkdir()
        with patch.dict(os.environ, {"PATH": str(self.root) + os.pathsep + os.environ["PATH"], "FAKE_PHONE": str(self.root / "phone"),
                                     "FAKE_ASKED": str(self.root / "asked"), **env}):
            self.assertEqual(gate.iphone_pull("fake", "org.fixture", str(dest), str(stamp), campaign and str(campaign)), code)
        return {str(p.relative_to(dest)): round(p.stat().st_mtime, 3) for p in dest.rglob("*") if p.is_file()}

    def test_iphone_pull_brings_only_what_is_new(self):
        """An app keeps every record it ever wrote. A copy of the whole folder takes longer with each week of them, and a row waited for it."""
        start = 1_798_000_000.0
        stamp, run = self.root / "stamp", self.root / "run"
        for kept in ("device-jsonl", "device-jsonl-flagged"):
            (run / kept).mkdir(parents=True)
        stamp.touch()
        os.utime(stamp, (start, start))
        old = {f"old_{n}.json": start - 86400 * (1 + n % 30) for n in range(200)}
        asked = self.phone_with({**old, "one.json": start + 40, "one.turns.ndjson": start + 41})
        whole = lambda: [line for line in asked.read_text().splitlines() if line.split("\t")[0] == "Documents/results"]
        for again in ("first", "not-taken"):        # one that did not reach the run's folder, on a full disk say, comes once more
            self.assertEqual({"one.json": start + 40, "one.turns.ndjson": start + 41}, self.new_records(again, stamp, run))
        self.assertEqual([], whole())
        self.assertEqual(4, len(asked.read_text().splitlines()))
        # What the run has is not fetched again, wherever it lies there. A file that is no record is not asked for its time.
        (run / "device-jsonl/one.json").write_text("{}")
        (run / "device-jsonl-flagged/one.turns.ndjson").write_text("{}")
        asked = self.phone_with({**old, "one.json": start + 40, "one.turns.ndjson": start + 41, "two.json": start + 300, "deep/three.json": start + 301,
                                 "one.turns.ndjson.attempt1": start + 302})
        self.assertEqual({"two.json": start + 300, "deep/three.json": start + 301}, self.new_records("second", stamp, run, FAKE_UNDATED=".attempt1"))
        self.assertEqual([], whole())
        for name in ("two.json", "three.json"):
            (run / "device-jsonl" / name).write_text("{}")
        self.assertEqual({}, self.new_records("third", stamp, run))
        self.assertFalse(self.events.exists())

    def test_iphone_pull_that_breaks_off_leaves_no_cut_record(self):
        """The runner takes what is there after a copy that failed. Half a record is none, and the next copy brings it whole."""
        records = {"one.json": 1_798_000_001.0, "two.json": 1_798_000_002.0, "two.turns.ndjson": 1_798_000_003.0, "three.turns.ndjson": 1_798_000_004.0}
        self.phone_with(records)
        whole = {name: records[name] for name in ("one.json", "three.turns.ndjson")}
        self.assertEqual(whole, self.new_records("cut", self.root / "no-stamp", code=1, FAKE_CUTS="two.json two.turns.ndjson"))
        self.assertIn("the copy ended with 1, only its whole records are kept", self.log.getvalue())

    def test_iphone_pull_copies_the_folder_where_that_is_better(self):
        start = 1_798_000_000.0
        stamp = self.root / "stamp"
        stamp.touch()
        os.utime(stamp, (start, start))
        many = {f"new_{n}.json": start + 1 + n for n in range(25)}
        fits = dict(list(many.items())[:24])
        asked = self.phone_with(fits)
        self.assertEqual(fits, self.new_records("fits", stamp))
        self.assertEqual([f"Documents/results/{name}\t30" for name in sorted(fits)], asked.read_text().splitlines())
        whole = [["Documents/results", "900"]]
        for name, records, env in (("many", many, {}), ("refused", {"one.json": start + 1, "two.json": start + 2}, {"FAKE_REFUSES": "two.json"}),
                                   ("undated", {"one.json": start + 1}, {"FAKE_UNDATED": ".json"})):
            with self.subTest(name):
                asked = self.phone_with(records)
                self.assertEqual(records, self.new_records(name, stamp, **env))
                self.assertEqual(whole, [line.split("\t") for line in asked.read_text().splitlines() if line.startswith("Documents/results\t")])

    def test_light_step_never_waits_and_says_when_it_is_not_light(self):
        self.window({"state": "open", "rank": 1, "wait_s": 5})
        for used, warned in ((gate.LIGHT_CPU_S, False), (gate.LIGHT_CPU_S + 0.1, True)):
            with self.subTest(used=used), patch.object(gate, "cpu_seconds", side_effect=[7.0, 7.0 + used]):
                with gate.light_step("admission scan"):
                    pass
                self.assertEqual("WARN phone host admission scan" in self.log.getvalue(), warned)
        self.assertFalse(self.events.exists())

    def test_window_open_asks_without_waiting(self):
        self.window({"state": "waiting", "rank": 2, "wait_s": 0, "rc": 75})
        self.assertTrue(gate.window_open())
        argv = json.loads(self.events.read_text())["argv"]
        self.assertEqual(argv[argv.index("--max-wait") + 1], "1")
        self.window(None)
        self.assertFalse(gate.window_open())
        self.window({"state": "waiting", "rank": 2, "wait_s": 0, "rc": 75})
        self.at(12)     # outside the host's measurement bands nothing waits (host_stage)
        self.assertFalse(gate.window_open())
        self.at(7)
        self.assertFalse(gate.window_open({}))

    def test_timed_android_launch_and_sampler_do_not_use_host_gate(self):
        android = Path(__file__).resolve().parents[1] / "android" / "bench"
        with patch.object(sys, "path", [str(android), *sys.path]):
            import run_cell

        with patch.object(run_cell, "adb", return_value="VmRSS 1024\nEXIT_CODE=0") as adb:
            _, rc, rss = run_cell.run_once("fixture-engine", "fixture-engine", "fixture", 10)
        adb.assert_called_once()
        self.assertEqual((rc, rss), (0, 1))
        self.assertFalse(self.events.exists())
        self.assertFalse(self.marks.exists())


if __name__ == "__main__":
    unittest.main()

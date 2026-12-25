"""Approval at each lab submission, with a local command and stand-ins for the lab and bucket."""
import contextlib
import io
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "scripts/cloud_week"), str(ROOT / "ios/ddp")]
import cloud
import before_paid_job
import run_ddp
import run_ddp_ios_lm as ios
import week
from cloud_week import settings
from store import Folder


class Approval(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        env = patch.dict(os.environ, HOME=temp.name, HF_TOKEN="private", BENCH_CLOUD_PROJECT="lab-project")
        env.start().pop("EDGE_LLM_BENCH_DEVICE_IDS", None)
        self.addCleanup(env.stop)
        self.file = self.root / ".config/edge-llm-bench/before-paid-job"
        self.file.parent.mkdir(parents=True)
        self.calls = self.root / "calls"
        self.args = SimpleNamespace(project="lab-project", bucket="gs://lab-bucket", endpoint="lab")

    def install(self, body):
        self.file.write_text('#!/bin/sh\necho "$#|$1|$2|$HF_TOKEN|$BENCH_CLOUD_PROJECT" >> "$HOME/calls"\n' + body + '\n')
        self.file.chmod(0o700)

    def android(self, folder, allowed):
        (folder / "ddp").mkdir()
        session = {"index": 1, "request": {}, "jobs": [{"displayName": "job with spaces", "executionTimeout": 750}]}
        with patch.object(run_ddp, "rest", return_value=(200, {"name": "operation"})) as send:
            if allowed:
                self.assertEqual(run_ddp.create_session(session, folder, self.args), "operation")
            else:
                with self.assertRaises(SystemExit) as stopped:
                    run_ddp.create_session(session, folder, self.args)
                print(stopped.exception)
                self.assertFalse(run_ddp.sent_sessions(folder))
            self.assertEqual(send.call_count, int(allowed))

    def iphone(self, folder, allowed, dry=False):
        plan = dict(run="one-run", timeoutMinutes=20, device="iphone", project=self.args.project,
                    campaignDir=str(folder), argsFile=str(folder / "args.json"), args=[],
                    models=[{"sha256": "checked", "url": "model"}], archive={"local": "app", "url": "archive"})
        args = ["--device", "iphone", "--model-id", "private", "--backend", "cpu"]
        with patch.object(ios, "plan", return_value=plan), patch.object(ios, "print_plan"), \
                patch.object(ios, "catalog_device", return_value={"platform": "ios"}), patch.object(ios, "ensure_object"), \
                patch.object(ios, "submit_command", return_value=["submit"]), patch.object(ios.billing, "hide_names"), \
                patch.object(ios, "gcloud_json", side_effect=ios.GcloudError("lab refused")) as send:
            code = ios.main(args + (["--dry-run"] if dry else []))
            self.assertEqual(code, 0 if dry else ios.EXIT_GCLOUD)
            self.assertEqual(send.call_count, int(allowed))

    def weekly(self, folder, allowed):
        s = dict(project="lab-project", dollars_per_minute=0.25, dollars_per_week=100)
        job = dict(name="weekly", minutes=2, most_minutes=12, request={}, rows=[])
        with patch.object(run_ddp, "rest", side_effect=[(404, {}), (403, {})]) as lab:
            for start in range(2):
                run = cloud.Cloud(s, Folder(folder), "run", {"nonce": "fixed"}, Mock(), [], print, self.fail)
                run.run_all([job])
                self.assertFalse(run.items["weekly"].end["again"])
                self.assertEqual(run.spent(), 0)
                self.assertEqual(lab.call_count, 1 + int(allowed))
                if not start:
                    run.run_all([job])
            self.assertEqual([c.args[0] for c in lab.call_args_list], ["GET", "POST"] if allowed else ["GET"])

    def test_submissions(self):
        cases = [(None, True, ""), ("echo allowed", True, "allowed"),
                 ("echo full >&2; echo details; exit 1", False, "(exit 1): full"),
                 ("kill -TERM $$", False, "exit -15"), ("exec sleep 60", False, "timed out"),
                 ("unexecutable", False, "cannot run")]
        self.assertEqual(before_paid_job.TIMEOUT, 30)
        clock = Mock()
        clock.time.return_value = settings.NEXT_FROM - 1
        for submit, cost, name in [(self.android, 12.5 * settings.PRICE, "job with spaces"),
                                   (self.iphone, 20 * settings.PRICE, "one-run"), (self.weekly, 3, "weekly")]:
            for body, allowed, message in cases:
                out = io.StringIO()
                with self.subTest(submit=submit.__name__, body=body), contextlib.redirect_stdout(out), \
                        contextlib.redirect_stderr(out), patch.object(before_paid_job, "time", clock), \
                        patch.object(before_paid_job, "TIMEOUT", 0.3):
                    self.file.unlink(missing_ok=True)
                    self.calls.unlink(missing_ok=True)
                    if body:
                        self.install(body)
                        if body == "unexecutable":
                            self.file.chmod(0o600)
                    submit(Path(tempfile.mkdtemp(dir=self.root)), allowed)
                    self.assertIn(message, out.getvalue())
                    self.assertEqual(out.getvalue().count("not sent: before-paid-job said no"), int(not allowed))
                    if body and body != "unexecutable":
                        self.assertEqual(self.calls.read_text(), f"2|{cost:.2f}|{name}||\n")
                    else:
                        self.assertFalse(self.calls.exists())
                    if not body:
                        self.assertNotIn("before-paid-job", out.getvalue())

    def test_week_asks_again_after_an_unbilled_failure_but_never_after_a_no(self):
        self.install('test "$(wc -l < "$HOME/calls")" -eq 1')
        s = dict(project="lab-project", dollars_per_minute=0.25, dollars_per_week=100)
        job = dict(name="iphone", minutes=2, most_minutes=12, limit=9, request={}, rows=[])
        done = {"sessionReport": {"status": {"statusType": "DONE"}, "result": {"resultType": "FAILED"}}}
        run = cloud.Cloud(s, Folder(self.root), "run", {"nonce": "fixed"}, Mock(), [], Mock(), Mock())
        answers = [(404, {}), (200, {}), (200, done), (404, {})]
        with patch.object(run_ddp, "rest", side_effect=answers) as lab:
            run.run_all([job])
            run.run_all([job])
        self.assertEqual([c.args[0] for c in lab.call_args_list], ["GET", "POST", "GET", "GET"])
        self.assertEqual(self.calls.read_text().splitlines(), ["2|2.25|iphone||"] * 2)
        self.assertIn("not sent", run.items["iphone"].end["reason"])
        self.assertFalse(run.items["iphone"].end["again"])

    def test_price_change_and_missing_price(self):
        self.install("exit 0")
        with patch.object(before_paid_job, "time") as clock:
            clock.time.return_value = settings.NEXT_FROM
            self.assertFalse(before_paid_job.ask("new", 10))
        with patch.object(settings, "price_of", return_value=None), contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertFalse(before_paid_job.ask("unknown", 10))
        self.assertIn("highest known price", out.getvalue())
        high = max(settings.PRICE, settings.NEXT_PRICE)
        self.assertEqual(self.calls.read_text().splitlines(), [f"2|{10 * settings.NEXT_PRICE:.2f}|new||", f"2|{10 * high:.2f}|unknown||"])

    def test_one_no_holds_the_whole_session_and_keeps_the_earlier_operation(self):
        self.install('test "$2" != last')
        (self.root / "ddp").mkdir()
        first, last = [dict(displayName=n, executionTimeout=600) for n in ("first", "last")]
        with patch.object(run_ddp, "rest", return_value=(200, {"name": "old"})) as send:
            run_ddp.create_session(dict(index=1, jobs=[first], request={}), self.root, self.args)
            with self.assertRaisesRegex(SystemExit, "not sent: .*--resume old"):
                run_ddp.create_session(dict(index=2, jobs=[first, last], request={}), self.root, self.args)
            send.assert_called_once()
        self.assertEqual(run_ddp.sent_sessions(self.root), {"1": "old"})
        self.assertEqual(len(self.calls.read_text().splitlines()), 3)

    def test_dry_runs(self):
        self.install("exit 1")
        out = io.StringIO()
        with contextlib.redirect_stdout(out), patch.object(run_ddp, "plan"), patch.object(run_ddp, "print_plan"), \
                patch.object(week, "show", return_value=0), patch.object(week.signal, "signal"):
            self.assertEqual(run_ddp.main(["list", "--device", "phone", "--dry-run"]), 0)
            self.iphone(self.root, False, dry=True)
            self.assertEqual(week.main(["--dry-run"]), 0)
        self.assertEqual(out.getvalue().count("before-paid-job"), 3)
        self.assertFalse(self.calls.exists())


if __name__ == "__main__":
    unittest.main()

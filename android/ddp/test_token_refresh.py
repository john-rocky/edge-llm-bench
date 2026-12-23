"""Run with python android/ddp/test_token_refresh.py. All HTTP responses and tokens are synthetic."""

import contextlib
import io
import json
import os
from pathlib import Path
import shlex
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError

import run_ddp
import short_waits


GCLOUD = """import os
from pathlib import Path
import sys

args = sys.argv[1:]
assert args in [
    ["auth", "print-access-token"],
    ["auth", "application-default", "print-access-token"],
], args
log = Path(os.environ["DDP_TEST_GCLOUD_LOG"])
with log.open("a+") as fh:
    fh.seek(0)
    call = len(fh.readlines()) + 1
    fh.write(" ".join(args) + "\\n")
if str(call) in os.environ["DDP_TEST_GCLOUD_FAILURES"].split(","):
    sys.exit("stub token command failed")
print(f"fake-token-{call}")
"""


class TokenRefreshTest(unittest.TestCase):
    def setUp(self):
        artifacts = os.environ.get("DDP_TEST_ARTIFACTS")
        if artifacts:
            self.root = Path(artifacts) / self._testMethodName
            self.root.mkdir(parents=True, exist_ok=False)
        else:
            self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.ddp = self.root / "ddp"
        self.ddp.mkdir()
        self.gcloud_log = self.root / "gcloud.log"
        gcloud = self.root / "gcloud"
        gcloud.write_text(f"#!/bin/sh\nexec {shlex.quote(sys.executable)} -B -c {shlex.quote(GCLOUD)} \"$@\"\n")
        gcloud.chmod(0o700)
        self.enterContext(patch.dict(os.environ, {
            "PATH": f"{self.root}:/usr/bin:/bin",
            "DDP_TEST_GCLOUD_LOG": str(self.gcloud_log),
            "DDP_TEST_GCLOUD_FAILURES": "",
        }))
        self.enterContext(patch.object(tempfile, "tempdir", str(self.root)))
        self.enterContext(patch.dict(run_ddp._TOKEN_CACHE, token=None, ts=0.0, use_adc=None, path=None))
        self.args = SimpleNamespace(endpoint="https://ddp.invalid", project="test-project",
                                    bucket="gs://test-bucket", resume=None, poll_seconds=0)
        self.operation = "projects/test-project/locations/global/operations/test"
        self.target = "projects/test-project/locations/global/sessions/test"
        self.done = {"done": True, "metadata": {"target": self.target}}
        self.report = {"name": self.target, "sessionReport": {"jobReports": []}}
        self.stderr = self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        self.stdout = self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.addCleanup(self.show_output)
        self.requests = []

    def show_output(self):
        print(self.stderr.getvalue() + self.stdout.getvalue(), end="", file=sys.__stderr__)

    def stub_responses(self, *responses):
        remaining = iter(responses)

        def urlopen(req, timeout):
            self.requests.append((req.method, req.full_url, req.get_header("Authorization"), req.data))
            status, payload = next(remaining)
            if isinstance(status, Exception):
                raise status
            response = io.BytesIO(json.dumps(payload).encode())
            if status >= 400:
                raise HTTPError(req.full_url, status, "stub HTTP error", {}, response)
            response.status = status
            return response

        self.enterContext(patch.object(run_ddp.urllib.request, "urlopen", side_effect=urlopen))

    def check_polls(self, *tokens):
        self.assertEqual(self.requests[:len(tokens)], [
            ("GET", f"{self.args.endpoint}/{self.operation}", f"Bearer fake-token-{n}", None)
            for n in tokens
        ])

    def test_poll_refreshes_and_retries(self):
        self.stub_responses((401, {"error": "first token rejected"}), (200, self.done), (200, self.report))
        with patch.object(run_ddp, "gcloud") as pull, patch.object(run_ddp, "scrub_campaign", return_value={
                "files": 0, **dict.fromkeys(run_ddp.scrub.KINDS, 0)}):
            self.assertEqual(run_ddp.run_session({"index": 1}, self.root, self.args, self.operation), self.report)
        self.check_polls(1, 2)
        self.assertEqual(self.requests[2][2], "Bearer fake-token-2")
        self.assertEqual(len(self.requests), 3)
        self.assertEqual(self.gcloud_log.read_text().splitlines(), ["auth print-access-token"] * 2)
        # the stored answer names the Cloud project $PROJECT (scrub.nameless)
        self.assertEqual(json.loads((self.ddp / "operation-1.json").read_text()),
                         {"done": True, "metadata": {"target": self.target.replace("test-project", "$PROJECT")}})
        self.assertIn("Refreshing the access token and retrying once", self.stderr.getvalue())
        pull.assert_called_once()
        print("poll 401 -> 200 on fake-token-1 -> fake-token-2; two token calls, one report GET")

    def test_second_401_stops_and_saves_response(self):
        rejected = {"error": {"code": 401, "message": "refreshed token rejected"}}
        self.stub_responses((401, {"error": "first token rejected"}), (401, rejected))
        with self.assertRaisesRegex(SystemExit, r"GET operation answered 401 \(ddp/operation-2\.json\)") as failure:
            run_ddp.run_session({"index": 2}, self.root, self.args, self.operation)
        self.check_polls(1, 2)
        self.assertEqual(len(self.requests), 2)
        self.assertEqual(self.gcloud_log.read_text().splitlines(), ["auth print-access-token"] * 2)
        self.assertEqual(json.loads((self.ddp / "operation-2.json").read_text()), rejected)
        self.assertIn("HTTP 401 after token refresh. Stopping.", self.stderr.getvalue())
        print(f"{failure.exception}. Two HTTP attempts, two token calls.")

    def test_adc_refreshes_without_switching_modes(self):
        os.environ["DDP_TEST_GCLOUD_FAILURES"] = "1"
        self.stub_responses((401, {}), (200, self.done))
        self.assertEqual(run_ddp.rest("GET", f"{self.args.endpoint}/{self.operation}"), (200, self.done))
        self.check_polls(2, 3)
        self.assertEqual(self.gcloud_log.read_text().splitlines(), [
            "auth print-access-token", "auth application-default print-access-token",
            "auth application-default print-access-token",
        ])
        _, env = run_ddp._ensure_token_env()
        self.assertEqual(Path(env["CLOUDSDK_AUTH_ACCESS_TOKEN_FILE"]).read_text(), "fake-token-3\n")
        print("ADC poll 401 -> 200 on fake-token-2 -> fake-token-3")

    def test_failed_refresh_keeps_401_and_next_request_retries_token(self):
        rejected = {"error": "first token rejected"}
        os.environ["DDP_TEST_GCLOUD_FAILURES"] = "2"
        self.stub_responses((401, rejected), (200, self.done))
        url = f"{self.args.endpoint}/{self.operation}"
        self.assertEqual(run_ddp.rest("GET", url), (401, rejected))
        self.assertEqual(len(self.requests), 1)
        self.assertIn("token refresh failed after HTTP 401", self.stderr.getvalue())
        self.assertEqual(run_ddp.rest("GET", url), (200, self.done))
        self.check_polls(1, 3)
        print("failed refresh returned the original 401, next request used fake-token-3")

    def test_get_is_asked_again_and_post_is_not(self):
        url = f"{self.args.endpoint}/{self.operation}"
        lost = run_ddp.http.client.RemoteDisconnected("no response")
        self.stub_responses((lost, None), (503, {}), (200, self.done), (lost, None), (503, {}), (lost, None), (200, self.done))
        with patch.object(run_ddp.time, "sleep") as sleep:
            self.assertEqual(run_ddp.rest("GET", url), (200, self.done))
            self.assertEqual([call.args[0] for call in sleep.call_args_list], [5, 15])
            with self.assertRaises(run_ddp.http.client.RemoteDisconnected):
                run_ddp.rest("POST", url, {})
            self.assertEqual(run_ddp.rest("POST", url, {}), (503, {}))
            self.assertEqual(sleep.call_count, 2)
            self.assertEqual(run_ddp.rest("POST", url, {}, again=True), (200, self.done))
        print("a lost connection and a 503 are asked again for a GET, for a POST only when the caller allows it")

    def test_failed_scheduled_refresh_logs_and_keeps_refresh_due(self):
        os.environ["DDP_TEST_GCLOUD_FAILURES"] = "2"
        self.stub_responses((200, self.done), (200, self.done))
        self.assertEqual(run_ddp.access_token(), "fake-token-1")
        run_ddp._TOKEN_CACHE["ts"] -= 601
        url = f"{self.args.endpoint}/{self.operation}"
        self.assertEqual(run_ddp.rest("GET", url), (200, self.done))
        self.assertIn("retrying refresh on the next request", self.stderr.getvalue())
        self.assertEqual(run_ddp.rest("GET", url), (200, self.done))
        self.check_polls(1, 3)

    def test_post_replays_the_same_request_only_after_401(self):
        body = {"sessionConfig": {"displayName": "test"}}
        self.stub_responses((401, {}), (200, self.done), (400, {"error": "bad request"}))
        url = f"{self.args.endpoint}/projects/test-project/locations/global/sessions"
        self.assertEqual(run_ddp.rest("POST", url, body), (200, self.done))
        self.assertEqual(run_ddp.rest("POST", url, body), (400, {"error": "bad request"}))
        self.assertEqual(self.requests, [
            ("POST", url, f"Bearer fake-token-{n}", json.dumps(body).encode()) for n in (1, 2, 2)
        ])

    def lose(self, *answers):
        """urlopen gives these answers in turn, an exception to raise or a JSON document; nothing sleeps, self.slept has the waits."""
        remaining, self.slept = iter(answers), []

        def urlopen(req, timeout):
            self.requests.append((req.method, req.full_url, req.get_header("Authorization"), req.data))
            got = next(remaining)
            if isinstance(got, Exception):
                raise got
            response = io.BytesIO(json.dumps(got).encode())
            response.status = 200
            return response

        self.enterContext(patch.object(run_ddp.urllib.request, "urlopen", side_effect=urlopen))
        self.enterContext(patch.object(run_ddp.time, "sleep", side_effect=self.slept.append))

    def test_the_network_may_be_away_for_half_an_hour(self):
        waits = len(run_ddp.LOOK_S)
        self.lose(*[URLError("network is unreachable")] * waits, self.done)
        self.assertEqual(run_ddp.look("https://ddp.invalid/x"), (200, self.done))
        self.assertTrue(1700 <= sum(self.slept) <= 1800, self.slept)
        self.lose(*[URLError("network is unreachable")] * (waits + 1))
        with self.assertRaises(URLError):
            run_ddp.look("https://ddp.invalid/x")
        for method, again in (("GET", None), ("GET", True), ("POST", True)):      # any other caller: ./bench cloud-week has a lease of 15 minutes
            self.lose(*[URLError("network is unreachable")] * (waits + 1))
            with self.assertRaises(URLError):
                run_ddp.rest(method, "https://ddp.invalid/x", again=again)
            self.assertTrue(300 <= sum(self.slept) <= 360, self.slept)

    def test_no_test_waits_for_real(self):
        """The one helper of this suite, android/ddp/selftest.py and scripts/cloud_week/test_week.py: it finds each list of waits itself,
        and a wait it does not know stops the test instead of being waited."""
        self.assertEqual({name for _, name in short_waits.lists(run_ddp)}, {"RETRY_S", "LOOK_S"})
        before = run_ddp.RETRY_S, run_ddp.LOOK_S, run_ddp.time.sleep
        other = SimpleNamespace(THIRD_S=(600, 600), SPEEDS=("a", "b"), POLL_S=5)
        with short_waits.short(run_ddp, other):
            self.assertLess(sum(run_ddp.RETRY_S + run_ddp.LOOK_S + other.THIRD_S), short_waits.LONGEST)
            self.assertEqual((other.SPEEDS, other.POLL_S), (("a", "b"), 5))
            started = run_ddp.time.monotonic()
            with patch.object(run_ddp, "LOOK_S", (120,)), patch.object(run_ddp.urllib.request, "urlopen", side_effect=URLError("away")), \
                    self.assertRaisesRegex(short_waits.LongWait, "120 s"):
                run_ddp.look("https://ddp.invalid/x")
            self.assertLess(run_ddp.time.monotonic() - started, short_waits.LONGEST)
        self.assertEqual((run_ddp.RETRY_S, run_ddp.LOOK_S, run_ddp.time.sleep, other.THIRD_S), (*before, (600, 600)))

    def test_an_error_whose_text_is_cut_is_asked_again(self):
        class CutBody(io.BytesIO):
            def read(self, *a):
                raise ConnectionResetError("cut in the error's text")
        self.lose(HTTPError("https://ddp.invalid", 502, "bad gateway", {}, CutBody()), self.done)
        self.assertEqual(run_ddp.rest("GET", "https://ddp.invalid/x"), (200, self.done))
        self.assertEqual(len(self.slept), 1)

    def test_main_imports_finished_session_before_the_next_fails(self):
        sessions = [{"index": n, "jobs": [], "request": {}} for n in (1, 2)]
        plan = {"jobs": [{}], "skips": [], "sessions": sessions}
        os.environ["BENCH_RAW_ROOT"] = str(self.root)
        with patch.object(run_ddp, "plan", return_value=plan), patch.object(run_ddp, "print_plan"), \
                patch.object(run_ddp, "uploads", return_value=[]), patch.object(run_ddp, "ensure_uploaded"), \
                patch.object(run_ddp, "run_session", side_effect=[self.report, SystemExit("later poll failed")]), \
                patch.object(run_ddp.record, "write_session", return_value=([], [])) as importer:
            with self.assertRaisesRegex(SystemExit, "later poll failed"):
                run_ddp.main(["test.cells", "--campaign", "test", "--device", "test", "--project", "test-project"])
        importer.assert_called_once_with(sessions[0], self.report, str(self.root / "test"),
                                         str(self.root / "test" / "app-path-android"))


if __name__ == "__main__":
    unittest.main(verbosity=2)

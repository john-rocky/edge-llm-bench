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
from urllib.error import HTTPError

import run_ddp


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

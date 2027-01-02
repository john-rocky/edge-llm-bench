#!/usr/bin/env python3
"""docs/examples of ./bench cloud-week, as a repository of somebody else has them: the daily settings, the message to a chat, and
the workflow around both. Stand-ins of fake_cloud.py; no account, no network.

    python3 scripts/cloud_week/test_examples.py
"""
import http.server
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import threading
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import schedule
import settings
import test_week

ROOT = Path(__file__).resolve().parents[2]
EXAMPLES, WORKFLOW = ROOT / "docs/examples", ROOT / ".github/workflows/cloud-week.yml"
CLOUD = {"BENCH_CLOUD_PROJECT": "made-up-project", "BENCH_CLOUD_BUCKET": "made-up-bucket"}
# the S26 runs llama.cpp's file for Snapdragon phones on its CPU too (android/phone-settings.json)
FIRST_NIGHT = (r"Not decided yet: 5\.1 times as high in one session \(4 of 4 pairs the same way\); .* llama\.cpp prompt speed .* "
               r"161 with b13368-snapdragon, 822 .* with b14000-snapdragon")
TEXT = "Slower: \"made up\" is 38 % slower.\nÜber 2 nights\n"


def steps():
    """{the name of a step: its script}, as the workflow has them."""
    parts = re.split(r"^      - name: ", WORKFLOW.read_text(), flags=re.M)[1:]
    return {part.splitlines()[0]: textwrap.dedent(part.split("run: |\n")[1]) for part in parts if "run: |\n" in part}


class Chat:
    """A chat that takes messages on this computer, or refuses them."""

    def __init__(self, case, status=200):
        got = self.got = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                got.append((self.headers["Content-Type"], json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
                self.send_response(status)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *_):
                pass
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        case.addCleanup(server.server_close)
        case.addCleanup(server.shutdown)
        self.address = f"http://127.0.0.1:{server.server_port}/made-up-room?key=made-up-key"


class ExamplesTest(unittest.TestCase):
    def setUp(self):
        class Week(test_week.WeekTest):     # its stand-in cloud, without its tests
            def runTest(self):
                pass
        self.cloud = Week()
        self.cloud.setUp()
        self.addCleanup(self.cloud.doCleanups)
        self.folder, self.fake = self.cloud.folder, self.cloud.fake
        self.env(**CLOUD)
        # three launches a row: one alone never counts as a change
        self.cloud.write_list([f"{row} turns=a".replace("runs=1", "runs=3") for row in (
            test_week.LITERT.format(test_week.CPU, "tiny"), test_week.LLAMA.format("", "tiny"))])

    def env(self, **more):
        patch = mock.patch.dict(os.environ, more)
        patch.start()
        self.addCleanup(patch.stop)

    def message(self, address):
        (self.folder / "news.txt").write_text(TEXT, encoding="utf-8")
        return subprocess.run(["sh", str(EXAMPLES / "tell-chat.sh"), "news.txt"], cwd=self.folder, text=True,
                              capture_output=True, env={**os.environ, "TELL_TO": address})

    def test_a_message_reaches_the_chat_whole(self):
        chat = Chat(self)
        done = self.message(chat.address)
        self.assertEqual((done.returncode, done.stdout, done.stderr), (0, "", ""))
        self.assertEqual(chat.got, [("application/json", {"text": TEXT})])

    def test_a_message_that_does_not_arrive_is_a_failure(self):
        for address in (Chat(self, 404).address, "http://127.0.0.1:9/made-up-room", ""):
            done = self.message(address)
            self.assertNotEqual(done.returncode, 0, address)
            self.assertNotIn("made-up", done.stdout + done.stderr)
            self.assertNotIn("38 %", done.stdout + done.stderr)

    def caller(self):
        """The last step of the workflow, as a runner starts it in the calling repository -> (exit code, log, summary)."""
        shutil.copy(EXAMPLES / "tell-chat.sh", self.folder)
        self.cloud.settings(devices=["m1q-36"], tell="sh tell-chat.sh", project="", bucket="")
        with mock.patch.object(subprocess, "Popen") as started:     # the variables that lead the command to the stand-ins
            self.fake.start("cloud-week.json")
        with tempfile.TemporaryDirectory(prefix="runner-") as runner:
            Path(runner, "bench").mkdir()
            Path(runner, "bench/bench").write_text('#!/bin/sh\nshift; exec "$PYTHON" "$FAKE" week "$@"\n')
            Path(runner, "bench/bench").chmod(0o755)
            script = steps()["What is due today"]
            self.assertIn("../bench/bench cloud-week", script)
            done = subprocess.run(
                ["bash", "-e", "-c", script.replace("../bench/bench", f"{runner}/bench/bench")], cwd=self.folder, text=True,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                env={**started.call_args.kwargs["env"], "PYTHON": sys.executable, "FAKE": test_week.fake_cloud.__file__,
                     "RUNNER_TEMP": runner, "SETTINGS": "cloud-week.json", "GITHUB_STEP_SUMMARY": f"{runner}/summary", "CI": "true"})
            log, summary = done.stdout, Path(runner, "summary").read_text()
        self.cloud.no_speed(log + summary)
        self.assertNotIn("tokens per second", log + summary, "the text for the chat")
        self.assertNotIn("made-up", log + summary, "a name of the account or the address of the chat")
        return done.returncode, log, summary.splitlines()

    def faster_llama(self):
        """A week later there is a new llama.cpp, much faster: the bench tells that on its first night, as not decided yet."""
        self.fake.llama("b14000", 822.5, 91.25, cpu=7)
        self.fake.llama("b14000-snapdragon", 4701.25, 151.25)     # the same release has both builds
        self.cloud.index(litert=["v0.21.0"], llama="b14000")
        self.fake.ahead += 7 * test_week.DAY

    def test_a_slowdown_of_the_same_version_makes_the_first_run_red(self):
        """No new version, half the prompt speed: told in the first run as not decided, in the second as lower, then no more."""
        chat = Chat(self)
        self.env(TELL_TO=chat.address)
        # four launches: LiteRT-LM's first one builds the cache and does not count
        self.cloud.write_list([f"{row} turns=a".replace("runs=1", "runs=4") for row in (
            test_week.LITERT.format(test_week.CPU, "tiny"), test_week.LLAMA.format("", "tiny"))])
        self.assertEqual(self.caller()[0], 0)
        self.fake.litert("v0.21.0", 201.25, 31.75)
        told = [r"Not decided yet: 50 % lower in one session.*LiteRT-LM v0\.21\.0 prompt speed",
                r"Lower: LiteRT-LM v0\.21\.0 prompt speed .* in 2 runs in a row"]
        for n, words in enumerate(told, 1):
            self.fake.ahead += 7 * test_week.DAY
            code, log, summary = self.caller()
            self.assertEqual((code, len(summary), len(chat.got)), (10, 2, n), f"run {n} after the drop\n{log}")
            self.assertRegex(chat.got[-1][1]["text"], words)
        self.fake.ahead += 7 * test_week.DAY
        code, log, summary = self.caller()
        self.assertEqual((code, len(summary), len(chat.got)), (0, 1, 2), f"old news\n{log}")

    def test_the_job_is_red_when_a_number_changed(self):
        chat = Chat(self)
        self.env(TELL_TO=chat.address)
        code, log, summary = self.caller()
        self.assertEqual((code, len(summary), chat.got), (0, 1, []), log)
        code, log, summary = self.caller()
        self.assertEqual((code, len(summary), chat.got), (0, 1, []), log)
        self.assertIn("nothing due", summary[0])
        self.faster_llama()
        code, log, summary = self.caller()
        self.assertEqual((code, summary[1:]), (10, ["A number changed, may have changed, is missing or came late: see the page."]), log)
        self.assertIn("complete", summary[0])
        self.assertIn(summary[1], log)
        self.assertEqual(len(chat.got), 1)
        first = chat.got[0][1]["text"]
        self.assertRegex(first, FIRST_NIGHT)
        self.assertNotIn("Faster", first)
        code, log, summary = self.caller()      # the same day again: the old text is no news
        self.assertEqual((code, len(summary), len(chat.got)), (0, 1, 1), log)
        self.fake.ahead += 7 * test_week.DAY    # the second night shows the same
        code, log, summary = self.caller()
        self.assertEqual((code, len(chat.got)), (10, 2), log)
        self.assertRegex(chat.got[1][1]["text"], r"Faster: llama\.cpp b14000-snapdragon .*\d")

    def test_a_chat_that_refuses_does_not_hide_the_news(self):
        self.env(TELL_TO=Chat(self, 500).address)
        self.assertEqual(self.caller()[0], 0)
        self.faster_llama()
        code, log, summary = self.caller()
        self.assertEqual((code, summary[1:]), (1, ["A number changed, may have changed, is missing or came late: see the page."]), log)
        self.assertIn("the command of the setting tell failed", log)
        chat = Chat(self)
        self.env(TELL_TO=chat.address)      # the next start reaches the chat
        for _ in range(2):
            code, log, summary = self.caller()
            self.assertEqual((code, len(summary), len(chat.got)), (0, 1, 1), log)
        self.assertRegex(chat.got[0][1]["text"], FIRST_NIGHT)

    def test_a_daily_run_beside_the_weekly_one(self):
        daily = json.loads((EXAMPLES / "cloud-daily.json").read_text())
        for path in daily["lists"].values():
            self.assertTrue((ROOT / path).is_file(), path)
        shutil.copy(EXAMPLES / "cloud-daily.json", self.folder)
        (self.folder / "matrices").mkdir()
        self.cloud.write_list([test_week.LITERT.format(test_week.CPU, "tiny"), test_week.LLAMA.format("", "tiny")],
                              "matrices/ddp-first-v1")
        self.cloud.settings(devices=["m1q-36"], project="", bucket="")

        def start(name):
            before = len(self.fake.paid)
            code, text = self.fake.week(self.folder / name)
            self.assertEqual(code, 0, text)
            return len(self.fake.paid) - before
        self.assertGreater(start("cloud-week.json"), 0)
        self.assertGreater(start("cloud-daily.json"), 0, "the weekly run does not use up the day")
        self.assertEqual((start("cloud-daily.json"), start("cloud-week.json")), (0, 0))
        for _ in range(3):
            self.fake.ahead += test_week.DAY
            self.assertGreater(start("cloud-daily.json"), 0)
            self.assertEqual(start("cloud-week.json"), 0, "a daily run does not start the week again")
        for name, results in (("week", "cloud-week-results"), ("daily", daily["results"])):
            self.assertTrue((self.folder / results / "page/index.html").is_file(), name)
            self.assertTrue([key for key in self.fake.objects if key.endswith(f"edge-llm-bench/{name}/page/index.html")], name)
            self.assertFalse([p.name for p in (self.folder / results / "raw").iterdir() if f"-cloud-{name}-" not in p.name], name)


class WorkflowTextTest(unittest.TestCase):
    """What the example says in its comments has to work once the # is away."""
    caller = (EXAMPLES / "weekly-phones.yml").read_text()

    def test_another_clock_can_name_the_settings_file(self):
        self.assertIn("  workflow_dispatch:\n    inputs:\n      settings:\n", self.caller)
        self.assertIn("        type: string\n        default: cloud-week.json", self.caller)
        value = "${{ inputs.settings || 'cloud-week.json' }}"
        self.assertIn(f"\nrun-name: LLM speed on cloud phones ({value})\n", self.caller)
        self.assertIn(f"    with:\n      settings: {value}\n", self.caller)
        self.assertEqual(self.caller.count("\n    with:\n"), 1)

    def test_the_lines_for_a_daily_run(self):
        self.assertIn("# strategy: {fail-fast: false, matrix: {settings: [cloud-week.json, cloud-daily.json]}}", self.caller)
        self.assertIn("#   settings: ${{ matrix.settings }}", self.caller)
        self.assertIn("group: cloud-week-${{ inputs.settings }}", WORKFLOW.read_text(), "the two do not wait for each other")
        given = json.loads((EXAMPLES / "cloud-daily.json").read_text())
        self.assertFalse(set(given) - set(settings.DEFAULTS))
        self.assertNotEqual(given["name"], settings.DEFAULTS["name"])
        self.assertNotEqual(given["results"], settings.DEFAULTS["results"], "on one computer the two pages are not mixed")

    def test_the_lines_for_a_copy(self):
        text = WORKFLOW.read_text()
        inputs = re.findall(r"^      ([\w-]+):$", text.split("    secrets:\n")[0], re.M)
        for name, own in (("bench-repository", "repository"), ("bench-ref", "sha")):
            self.assertIn(name, inputs)
            self.assertIn(f"${{{{ inputs.{name} || job.workflow_{own} }}}}", text)
            self.assertRegex(self.caller, rf"#   {name}: \S+")
        self.assertIn(f"#   uses: ./.github/workflows/{WORKFLOW.name}", self.caller)
        for text in (self.caller, text):
            for name in ("TELL_TO", "HF_TOKEN"):
                self.assertRegex(text, rf"\n +{name}: \$\{{\{{ secrets\.{name} \}}\}}")

    def test_an_example_gives_the_workflow_what_it_takes(self):
        """GitHub refuses a file that names an input or a secret the called workflow does not have, or leaves out a secret it requires."""
        inputs, secrets = WORKFLOW.read_text().split("\npermissions:")[0].split("    secrets:\n")
        inputs = set(re.findall(r"^      ([\w-]+):$", inputs, re.M))
        required = set(re.findall(r"^      (\w+): \{required: true", secrets, re.M))
        secrets = set(re.findall(r"^      (\w+): \{required: ", secrets, re.M))
        self.assertTrue(inputs and required)
        callers = []
        for path in sorted(EXAMPLES.glob("*.yml")):
            text = re.sub(r"^ *#.*\n", "", path.read_text(), flags=re.M)
            if not re.search(rf"^    uses: .*/{re.escape(WORKFLOW.name)}(@|$)", text, re.M):
                continue
            callers.append(path.name)
            given = {part: set(re.findall(r"^      ([\w-]+):", "".join(re.findall(rf"^    {part}:\n((?:      .*\n)+)", text, re.M)), re.M))
                     for part in ("with", "secrets")}
            self.assertLessEqual(given["with"], inputs, path.name)
            self.assertLessEqual(required, given["secrets"], path.name)
            self.assertLessEqual(given["secrets"], secrets, path.name)
        self.assertIn("weekly-phones.yml", callers)

    def test_the_example_for_a_mac_starts_the_command_of_the_schedule(self):
        """On a self-hosted Mac: the settings on the Mac, and the hours of the settings only when the clock started it."""
        text, guide = (EXAMPLES / "week-on-your-own-mac.yml").read_text(), (ROOT / "docs/weekly-on-your-mac.md").read_text()
        self.assertIn("runs-on: [self-hosted, macOS, ARM64]\n", text)
        self.assertIn(f"          {schedule.SCHEDULED}: ${{{{ github.event_name == 'schedule' && '1' || '0' }}}}\n", text)
        self.assertIn(re.search(r"uses: (actions/checkout@[0-9a-f]{40})", WORKFLOW.read_text())[1], text)
        with tempfile.TemporaryDirectory(prefix="mac-") as folder:
            Path(folder, "bench").write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n')
            Path(folder, "bench").chmod(0o755)
            said = subprocess.run(["bash", "-e", "-c", re.search(r"^      - run: (.*)$", text, re.M)[1]], cwd=folder, text=True,
                                  stdout=subprocess.PIPE, env={**os.environ, "HOME": folder}).stdout.splitlines()
            self.assertEqual(said, schedule.command(Path(folder, "edge-llm-bench-week/cloud-week.json"))[1:])
        self.assertIn("cp cloud-week.example.json ~/edge-llm-bench-week/cloud-week.json ", guide)

    def test_without_a_bench_the_job_says_what_is_missing(self):
        script = steps()["Is it the bench?"]
        with tempfile.TemporaryDirectory(prefix="workflow-") as folder:
            done = subprocess.run(["bash", "-e", "-c", script], cwd=folder, stdout=subprocess.PIPE, text=True)
            self.assertEqual(done.returncode, 2)
            self.assertRegex(done.stdout, r"^::error::.*bench-repository and bench-ref")
            Path(folder, "bench").mkdir()
            Path(folder, "bench/bench").touch(mode=0o755)
            self.assertEqual(subprocess.run(["bash", "-e", "-c", script], cwd=folder).returncode, 0)

    def test_the_bench_comes_by_a_full_sha_only(self):
        """A branch or a tag can move to other code, and that code would run with the sign-in."""
        text, script = WORKFLOW.read_text(), steps()["Is it the bench?"]
        self.assertIn("REF: ${{ inputs.bench-ref }}", text)
        self.assertLess(text.index("Is it the bench?"), text.index("Sign in to Google Cloud"))
        with tempfile.TemporaryDirectory(prefix="workflow-") as folder:
            Path(folder, "bench").mkdir()
            Path(folder, "bench/bench").touch(mode=0o755)
            sha = "0123456789abcdef0123456789abcdef01234567"
            for ref, code in (("", 0), (sha, 0), ("main", 2), ("v1", 2), (sha[:12], 2), (f"refs/heads/{sha}", 2), (f"{sha}\nmain", 2), (f"main\n{sha}", 2)):
                done = subprocess.run(["bash", "-e", "-c", script], cwd=folder, env={**os.environ, "REF": ref}, stdout=subprocess.PIPE, text=True)
                self.assertEqual(done.returncode, code, repr(ref))
                self.assertRegex(done.stdout, r"\A::error::bench-ref [^\n]*\n\Z" if code else r"\A\Z")


if __name__ == "__main__":
    import in_parts
    sys.exit(in_parts.main(small=True))

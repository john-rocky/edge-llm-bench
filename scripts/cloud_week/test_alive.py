#!/usr/bin/env python3
"""The two commands of the guide and the daily check as written, with stand-ins for curl and gh. No network."""
import base64
import datetime
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import textwrap
import unittest

DOCS = Path(__file__).resolve().parents[2] / "docs"
WORKFLOW = (DOCS / "examples/still-alive.yml").read_text()
HOURS = re.search(r"^  HOURS: (\d+)$", WORKFLOW, re.M)[1]
SCRIPT = textwrap.dedent(WORKFLOW.split("run: |\n")[1])


class AliveTest(unittest.TestCase):
    def setUp(self):
        place = tempfile.TemporaryDirectory()
        self.addCleanup(place.cleanup)
        self.folder = Path(place.name)
        self.env = {"HOME": place.name, "PATH": place.name + os.pathsep + os.environ["PATH"], "GITHUB_REPOSITORY": "mine/week"}
        guide = (DOCS / "weekly-on-your-mac.md").read_text().split("## When the Mac does not start at all\n")[1]
        self.assertIn('"alive": "sh alive.sh"', guide)
        self.url, self.github = guide.split("```bash\n")[1].split("```")[0].splitlines()
        self.now = datetime.datetime.now(datetime.timezone.utc)

    def tool(self, name, text):
        path = self.folder / name
        path.write_text("#!/bin/sh\nset -eu\n" + text)
        path.chmod(0o755)

    def send(self, command, hours=0, **more):
        source = command.split()[1]
        self.assertEqual(command, f"cp {source} alive.sh")
        subprocess.run(["cp", DOCS.parent / source, "alive.sh"], cwd=self.folder, check=True)
        at = self.now - datetime.timedelta(hours=hours)
        (self.folder / "line").write_text(f"{at:%Y-%m-%dT%H:%M:%SZ} idle -\n")
        return subprocess.run(["sh", "alive.sh", "line"], cwd=self.folder, env={**self.env, **more}, capture_output=True)

    def test_the_address_stays_with_its_owner(self):
        self.tool("curl", 'echo "$@" >> visits\nexit "${CODE:-0}"\n')
        (self.folder / ".edge-llm-bench-url").write_text("https://example.invalid/one\n")
        self.assertEqual(self.send(self.url).returncode, 0)
        self.assertNotEqual(self.send(self.url, ALIVE_URL="https://example.invalid/two", CODE="22").returncode, 0)
        self.assertEqual([line.split()[-1] for line in (self.folder / "visits").read_text().splitlines()],
                         ["https://example.invalid/one", "https://example.invalid/two"])

    def look(self, red, days=None):
        pause = "" if days is None else (self.now.date() + datetime.timedelta(days=days)).isoformat()
        clock = "\nnow = datetime.datetime.now(datetime.timezone.utc)\n"        # the check gets the test's own time: midnight may pass in between
        self.assertEqual((SCRIPT.count(clock), SCRIPT.count(".now(")), (1, 1), "docs/examples/still-alive.yml reads the clock in another way")
        script = SCRIPT.replace(clock, f"\nnow = datetime.datetime.fromisoformat({self.now.isoformat()!r})\n")
        ran = subprocess.run([sys.executable, "-c", script], cwd=self.folder, capture_output=True, text=True,
                             env={**self.env, "HOURS": HOURS, "PAUSED_UNTIL": pause})
        self.assertEqual(ran.returncode, int(red), ran.stdout + ran.stderr)
        self.assertNotIn("Traceback", ran.stderr)
        return ran.stderr

    def test_the_private_branch_and_the_daily_check(self):
        self.assertLess(len(WORKFLOW.splitlines()), 60)
        self.assertRegex(WORKFLOW, r'cron: "\d+ \d+ \* \* \*"')
        self.assertIn("vars.WATCH_PAUSED_UNTIL", WORKFLOW)
        (self.folder / ".edge-llm-bench-repo").write_text("mine/week\n")
        self.tool("gh", """case "$*" in
    "api repos/mine/week --jq .private") echo "${PRIVATE:-true}" ;;
    "api repos/mine/week/contents/alive.txt?ref=alive --jq .sha") echo tip ;;
    "api -X PUT repos/mine/week/contents/alive.txt -f branch=alive -f message=Heartbeat -f sha=tip -f content="*)
        echo "${12#content=}" > sent ;;
    "api repos/mine/week/contents/alive.txt?ref=alive -H Accept: application/vnd.github.raw+json") cat alive.txt ;;
    *) exit 2 ;;
esac
""")
        self.assertIn("Cannot read", self.look(True))
        self.assertNotEqual(self.send(self.github, PRIVATE="false").returncode, 0)
        self.assertFalse((self.folder / "sent").exists())
        for hours in (int(HOURS) - 1, int(HOURS) + 1, -2):
            ran = self.send(self.github, hours)
            self.assertEqual(ran.returncode, 0, ran.stderr)
            sent = base64.b64decode((self.folder / "sent").read_bytes())
            self.assertEqual(sent, (self.folder / "line").read_bytes())
            (self.folder / "alive.txt").write_bytes(sent)
            self.look(hours < 0 or hours > int(HOURS))
            if hours > int(HOURS):
                self.look(False, 2)
                self.look(True, 0)
                self.look(True, 15)


if __name__ == "__main__":
    unittest.main()

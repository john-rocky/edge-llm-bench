#!/usr/bin/env python3
"""A test file cannot be left out of CI unseen (scripts/every_test_runs.py), on small repositories made here, and the reader of the
workflow (version_trigger.py checks) runs the same steps.

  python3 scripts/test_every_test_runs.py
"""
import contextlib
import io
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import every_test_runs  # noqa: E402
import version_trigger  # noqa: E402

START, END = every_test_runs.START, every_test_runs.END
WORKFLOW = f"""name: checks
on:
  push:

jobs:
  first:
    runs-on: ubuntu-latest
    timeout-minutes: 15
    steps:
      - name: written by hand
        run: python tool.py --check
{START}
{END}

  second:
    runs-on: ubuntu-latest
    timeout-minutes: 15
    steps:
{START}
{END}
"""
TABLE = """# a comment
first\t3\tpython scripts/test_a.py -v\tthe a: with a colon
second\t5\tMODE="x y" bash scripts/test_b.sh\tthe b
none\t-\tapp/PhoneTest.kt\tit needs a phone
"""


class Repository(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.git("init", "-q")
        self.put(every_test_runs.TABLE, TABLE)
        self.put(every_test_runs.WORKFLOW, WORKFLOW)
        self.put("tool.py", "print('a tool')\n")
        self.put("scripts/test_a.py", 'import unittest\nif __name__ == "__main__":\n    unittest.main()\n')
        self.put("scripts/test_b.sh", "true\n")
        self.put("app/PhoneTest.kt", "@Test\n")
        self.assertEqual(self.call("--write"), 0, self.said)

    def git(self, *args):
        subprocess.run(["git", "-C", str(self.root), *args], check=True)

    def put(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        self.git("add", "-f", name)

    def change(self, name, old, new):
        text = (self.root / name).read_text(encoding="utf-8")
        self.assertEqual(text.count(old), 1, old)
        self.put(name, text.replace(old, new))

    def call(self, *args):
        with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(out):
            code = every_test_runs.main(["--root", str(self.root), *args])
        self.said = out.getvalue()
        return code

    def refused(self, *words, args=()):
        self.assertEqual(self.call(*args), 1, self.said)
        for word in words:
            self.assertIn(word, self.said)

    def test_written_steps(self):
        self.assertIn("2 test files run in CI, 1 do not", self.said)
        path = self.root / every_test_runs.WORKFLOW
        text = path.read_text(encoding="utf-8")
        self.assertIn("        run: python tool.py --check\n" + START + """
      - name: "the a: with a colon"
        if: ${{ !cancelled() }}
        run: python scripts/test_a.py -v
""" + END + "\n", text)
        self.assertEqual(list(version_trigger.workflow_steps(path)),
                         [("first", "python tool.py --check"), ("first", "python scripts/test_a.py -v"),
                          ("second", 'MODE="x y" bash scripts/test_b.sh')])
        self.assertEqual(self.call("--write"), 0)
        self.assertEqual(path.read_text(encoding="utf-8"), text)

    def test_a_test_file_without_a_line(self):
        for name, text in (("scripts/test_new.py", ""), ("deep/er/new_selftest.py", ""), ("ios/selftest.py", ""),
                           ("tools/new_test.sh", ""), ("ios/NewTests.swift", ""), ("tools/verify.py", "x = 1\nimport unittest\n"),
                           ("app/Speed.kt", "  @Test\n")):
            with self.subTest(name):
                self.put(name, text)
                self.refused(f"{name}: no line in")
                self.git("rm", "-qf", name)
        self.assertEqual(self.call(), 0, self.said)

    def test_files_that_are_no_tests(self):
        for name in ("results/raw/x/test_old.py", "scripts/testdata/test_input.py", "scripts/latest.py", "scripts/contest.py",
                     "scripts/test_b.md"):
            self.put(name, "import unittest\n" if name.startswith(("results", "scripts/testdata")) else "")
        self.assertEqual(self.call(), 0, self.said)

    def test_a_line_without_its_file(self):
        self.git("rm", "-qf", "scripts/test_a.py")
        self.refused("scripts/test_a.py is not in this repository")

    def test_a_file_that_starts_no_test(self):
        self.put("scripts/test_a.py", "import unittest\n\n\ndef test_x():\n    assert False\n")
        self.refused("would be green without running a test")

    def test_no_reason_and_two_lines(self):
        self.change(every_test_runs.TABLE, "it needs a phone", "")
        self.refused("four fields", "app/PhoneTest.kt: no line in")
        self.put(every_test_runs.TABLE, TABLE + "none\t-\tscripts/test_a.py\tslow\n")
        self.refused("scripts/test_a.py has two lines")

    def parts(self, *options):
        old = next(line for line in TABLE.splitlines() if line.startswith("first"))
        rows = [old.replace(" -v", " -v" + (" " + option if option else "")) for option in options]
        self.put(every_test_runs.TABLE, TABLE.replace(old, "\n".join(rows)))

    def test_every_part_is_written_and_counted(self):
        self.parts("--part 2/2", "--part 1/2")
        self.assertEqual(self.call("--write", "--list"), 0, self.said)
        self.assertIn("first: 2 tests, 6 s", self.said)
        self.assertIn("2 test files run in CI", self.said)
        for part in ("1/2", "2/2"):
            self.assertIn(f"test_a.py -v --part {part}", self.said)
        self.assertEqual(self.call(), 0, self.said)
        self.change(every_test_runs.TABLE, "3\tpython scripts/test_a.py -v --part 1/2", "478\tpython scripts/test_a.py -v --part 1/2")
        self.refused("tests of job first take 481 s", args=["--write"])

    def test_missing_repeated_or_mixed_parts(self):
        for parts in (("1/2",), ("1/3", "3/3"), ("1/2", "1/2"), ("1/2", "2/3"), ("1/2", ""),
                      ("0/2", "1/2"), ("1/2", "2/2 -f"), ("1/2 --part 1/2", "2/2")):
            with self.subTest(parts):
                self.parts(*(f"--part {p}" if p else "" for p in parts))
                self.refused("test_a.py", "--part", args=["--write"])

    def test_a_command_that_does_not_run_the_file(self):
        for command in ("python -m py_compile scripts/test_a.py", "echo scripts/test_a.py", "python scripts/test_a.py || true",
                        "true && python scripts/test_a.py"):
            with self.subTest(command):
                self.put(every_test_runs.TABLE, TABLE.replace("python scripts/test_a.py -v", command))
                self.refused("scripts/test_a.py: no line in", args=["--write"])

    def test_the_workflow_does_not_hold_the_table(self):
        good = (self.root / every_test_runs.WORKFLOW).read_text(encoding="utf-8")
        step = "        run: python scripts/test_a.py -v"
        for old, new in ((step + "\n", ""), (step, step.replace("run", "# run")), (step, step + " || true"),
                         (START + "\n      - name: the b", "      - name: the b"), ("  second:\n", "  other:\n")):
            with self.subTest(new or old):
                self.change(every_test_runs.WORKFLOW, old, new)
                self.refused("every-test-runs:")
                self.put(every_test_runs.WORKFLOW, good)
        self.assertEqual(self.call(), 0, self.said)

    def test_a_job_that_is_off_or_never_red(self):
        for line in ("if: false", "continue-on-error: true", "if: github.event_name == 'push'", "strategy: {}"):
            with self.subTest(line):
                self.put(every_test_runs.WORKFLOW, WORKFLOW.replace("  second:\n", f"  second:\n    {line}\n"))
                self.refused("does not apply", args=["--write"])

    def test_the_time_of_a_job(self):
        self.change(every_test_runs.TABLE, "first\t3", f"first\t{every_test_runs.JOB_SECONDS + 1}")
        self.refused("the tests of job first take")
        # a job that may run twice as long holds twice as much
        self.put(every_test_runs.WORKFLOW, WORKFLOW.replace("timeout-minutes: 15", "timeout-minutes: 30", 1))
        self.assertEqual(self.call("--write"), 0, self.said)
        self.put(every_test_runs.TABLE, TABLE)
        self.put(every_test_runs.WORKFLOW, WORKFLOW.replace("    timeout-minutes: 15\n", "", 1))
        self.refused("job first needs timeout-minutes", args=["--write"])


class ThisRepository(unittest.TestCase):
    def test_the_workflow_runs_the_check(self):
        steps = list(version_trigger.workflow_steps(every_test_runs.ROOT / every_test_runs.WORKFLOW))
        self.assertIn("python scripts/every_test_runs.py", [command for _, command in steps])

    def test_checks_go_on_after_a_red_step(self):
        """What `if: ${{ !cancelled() }}` says in the workflow is what version_trigger.py checks does."""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "w.yml"
            path.write_text("jobs:\n  one:\n    timeout-minutes: 15\n    steps:\n      - name: red\n        run: exit 3\n"
                            "      - name: next\n        if: ${{ !cancelled() }}\n        run: touch ran\n", encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()):
                result = version_trigger.run_checks(Path(tmp), path, version_trigger.STEP_LIMITS)
            self.assertEqual((result["passed"], result["failed_steps"], (Path(tmp) / "ran").exists()), (1, ["exit 3"], True))


if __name__ == "__main__":
    unittest.main()

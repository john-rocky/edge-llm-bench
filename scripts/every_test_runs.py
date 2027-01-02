#!/usr/bin/env python3
"""The tests of this repository and the CI job that runs each: .github/tests.tsv.

  python3 scripts/every_test_runs.py            exit 1 when a test file has no line in the table, when a line's file is gone, or when
                                         the workflow does not run what the table says (CI runs this on every push)
  python3 scripts/every_test_runs.py --write    writes the table's tests into the jobs of the workflow
  python3 scripts/every_test_runs.py --list     each job with its tests and their time

A new test: add one line to the table, run --write, commit both files.
A long test can have one line per --part K/N, each with the same command apart from K.

A test file is a tracked file, outside results/ and testdata/, that is named like one (test_x.py, x_selftest.py, selftest.py,
test_x.sh, XTests.swift, XTest.kt) or that uses a test framework under another name (unittest, pytest, XCTest, JUnit's @Test).
"""
import argparse
import json
from pathlib import Path
import re
import subprocess
import sys
from typing import NamedTuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
import version_trigger  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
TABLE = ".github/tests.tsv"
WORKFLOW = ".github/workflows/data-pipeline.yml"
NO_JOB = "none"
# By the table the tests of a job that GitHub stops after 15 minutes may take this long, and those of a job with another limit as much
# of theirs: the rest is for a slow day.
JOB_SECONDS = 480
START = f"      # the tests of {TABLE}, written by scripts/every_test_runs.py --write"
END = "      # end of the tests"
SUFFIXES = (".py", ".sh", ".swift", ".kt", ".java", ".js", ".mjs", ".ps1")
NAMED = re.compile(r"(^|/)((self)?test([_-][^/]*)?|[^/]*[_-](self)?tests?)\.(py|sh|js|mjs|ps1)$|(^|/)[^/]*Tests?\.(swift|kt|java)$")
WRITTEN = re.compile(rb"^\s*(import (unittest|pytest|XCTest|Testing)\b|from (unittest|pytest)\b|@Test\b)", re.M)
COMMAND = re.compile(r"(?:[A-Z_]+=(?:\"[^\"]*\"|[^\s\"]*) )*(?:python|bash) ([^\s;&|]+)( [^;&|]*)?")


class Row(NamedTuple):
    job: str
    seconds: int
    command: str
    what: str
    file: str


def test_files(root):
    """Every test file git tracks in ROOT."""
    listed = subprocess.run(["git", "-C", str(root), "ls-files", "-z"], check=True, capture_output=True).stdout
    names = [name for name in listed.decode().split("\0") if name.endswith(SUFFIXES)
             and not name.startswith("results/") and "/testdata/" not in name]
    return {name for name in names if NAMED.search(name)
            or (root / name).is_file() and WRITTEN.search((root / name).read_bytes())}


def read_table(root):
    """(rows, problems)"""
    rows, problems = [], []
    for number, line in enumerate((root / TABLE).read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip() or line.startswith("#"):
            continue
        fields = [field.strip() for field in line.split("\t")]
        where = f"{TABLE}:{number}"
        if len(fields) != 4 or not all(fields):
            problems.append(f"{where}: four fields with a tab between them: job, seconds, command, what it checks")
            continue
        job, seconds, command, what = fields
        if job == NO_JOB:
            rows.append(Row(job, 0, command, what, command))
            continue
        runs = COMMAND.fullmatch(command)
        if not runs or not seconds.isdecimal():
            problems.append(f"{where}: seconds is a whole number, and the command is `python <test file>` or `bash <test file>`, "
                            f"with VARIABLE=value before it and options after it if it needs them: {command!r}")
            continue
        rows.append(Row(job, int(seconds), command, what, runs[1]))
    by_file = {}
    for row in rows:
        by_file.setdefault(row.file, []).append(row.command)
    for name, commands in by_file.items():
        if len(commands) == 1 and not re.search(r" --part(?:[ =]|$)", commands[0]):
            continue
        if not complete(commands):
            why = "has two lines without a complete set of parts" if len(commands) == 2 else "has a missing or invalid part"
            problems.append(f"{TABLE}: {name} {why}: use the same command with --part K/N once for each K from 1 to N")
    return rows, problems


def complete(commands):
    """Only the part number may change. The number of lines gives the denominator."""
    parts, rest = [], set()
    for command in commands:
        if len(re.findall(r" --part(?:[ =]|$)", command)) != 1:
            return False
        match = re.search(rf" --part ([1-9][0-9]*)/{len(commands)}(?= |$)", command)
        if not match:
            return False
        parts.append(match[1])
        rest.add(command[:match.start()] + command[match.end():])
    return len(rest) == 1 and set(parts) == {str(k + 1) for k in range(len(commands))}


def scalar(text):
    """TEXT as a YAML value on one line."""
    plain = re.match(r"[A-Za-z0-9.(]", text) and ": " not in text and " #" not in text and not text.endswith(":")
    return text if plain else json.dumps(text, ensure_ascii=False)


def with_tests(workflow, rows):
    """(the workflow's text with the table's tests in its jobs, problems)"""
    out, problems, job, filled, inside = [], [], None, set(), False
    for line in workflow.splitlines():
        name = re.fullmatch(r"  ([A-Za-z0-9_-]+):\s*", line)
        if name:
            if inside:
                problems.append(f"{WORKFLOW}: job {job} has no line {END.strip()!r}")
                inside = False
            job = name[1]
        if line == END:
            inside = False
        if not inside:
            out.append(line)
        if line == START:
            inside = True
            filled.add(job)
            for row in rows:
                if row.job == job:
                    # a red test does not hide the ones after it
                    out += [f"      - name: {scalar(row.what)}", "        if: ${{ !cancelled() }}", f"        run: {scalar(row.command)}"]
    problems += [f"{TABLE}: the workflow has no job {job} with a line {START.strip()!r}"
                 for job in sorted({row.job for row in rows} - {NO_JOB} - filled)]
    return "\n".join(out) + "\n", problems


def job_texts(workflow):
    parts = re.split(r"^  ([A-Za-z0-9_-]+):[ \t]*$", workflow.partition("\njobs:\n")[2], flags=re.M)
    return dict(zip(parts[1::2], parts[2::2]))


def check(root):
    """Every reason why a test file may not run in CI."""
    rows, problems = read_table(root)
    files = [row.file for row in rows]
    problems += [f"{name}: no line in {TABLE}: CI does not run it. Add one line, then: python3 scripts/every_test_runs.py --write"
                 for name in sorted(test_files(root) - set(files))]
    problems += [f"{TABLE}: {name} is not in this repository" for name in sorted(set(files)) if not (root / name).is_file()]
    problems += [f"{name}: no `if __name__ == \"__main__\":`: its line in {TABLE} would be green without running a test"
                 for name in sorted(set(files)) if name.endswith(".py") and (root / name).is_file()
                 and not re.search(r"^if __name__ == ", (root / name).read_text(encoding="utf-8"), re.M)]
    path = root / WORKFLOW
    workflow = path.read_text(encoding="utf-8")
    written, more = with_tests(workflow, rows)
    problems += more
    if written != workflow and not more:
        problems.append(f"{WORKFLOW} does not hold the tests as {TABLE} has them: python3 scripts/every_test_runs.py --write")
    try:
        # what a runner would do, read without the lines above: a job that is switched off is refused there
        steps = set(version_trigger.workflow_steps(path))
    except ValueError as error:
        problems.append(f"{error}: this may keep a test from running or from being red")
    else:
        problems += [f"{WORKFLOW}: job {row.job} does not run {row.command!r}" for row in rows
                     if row.job != NO_JOB and (row.job, row.command) not in steps and written == workflow]
    for job, text in job_texts(workflow).items():
        seconds = sum(row.seconds for row in rows if row.job == job)
        minutes = re.search(r"^    timeout-minutes: (\d+)", text, re.M)
        most = JOB_SECONDS * int(minutes[1]) // 15 if minutes else JOB_SECONDS
        if seconds > most:
            problems.append(f"{TABLE}: the tests of job {job} take {seconds} s, more than {most}: move some to another job")
        if START in text and not minutes:
            problems.append(f"{WORKFLOW}: job {job} needs timeout-minutes: without it a test that hangs is red after six hours")
    return rows, problems


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--write", action="store_true", help="write the table's tests into the workflow")
    parser.add_argument("--list", action="store_true", help="print the table by job")
    parser.add_argument("--root", type=Path, default=ROOT, help="another checkout (default: this one)")
    args = parser.parse_args(argv)
    if args.write:
        rows, problems = read_table(args.root)
        path = args.root / WORKFLOW
        written, more = with_tests(path.read_text(encoding="utf-8"), rows)
        if not problems and not more:
            path.write_text(written, encoding="utf-8")
    rows, problems = check(args.root)
    if args.list:
        for job in dict.fromkeys(row.job for row in rows):
            mine = [row for row in rows if row.job == job]
            print(f"{job}: {len(mine)} " + ("files, run by no job" if job == NO_JOB else f"tests, {sum(row.seconds for row in mine)} s"))
            for row in mine:
                print(f"  {'' if job == NO_JOB else f'{row.seconds:4} s  '}{row.command}  ({row.what})")
    for problem in problems:
        print(f"every-test-runs: {problem}", file=sys.stderr)
    if not problems:
        without = sum(row.job == NO_JOB for row in rows)
        print(f"OK: {len({row.file for row in rows}) - without} test files run in CI, {without} do not and {TABLE} says why")
    return int(bool(problems))


if __name__ == "__main__":
    sys.exit(main())

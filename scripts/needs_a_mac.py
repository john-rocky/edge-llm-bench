#!/usr/bin/env python3
"""Do the tests that need macOS have to run for this push? Writes mac=yes or mac=no for the workflow.

GitHub has few Macs, and a push that waits too long for one ends red. Most pushes bring only records and lists, which those tests
never read: for these the answer is no. Whatever cannot be read, a pull request and a new branch are a yes.
"""
import json
import os
import subprocess

import ask_again

RECORDS = ("results/", "devices/", "docs/", "matrices/", "methodology/", "models/", "next/", "ops/", "releases/", "scripts/data/")


def answer(files):
    return "no" if files and all(name.startswith(RECORDS) for name in files) else "yes"


def checked(event):
    """The commit from which on the files count. The runs of older pushes may have been stopped for this one, before a Mac had their files,
    so it is the newest commit whose run ended well. A push of records alone stops none but those of its kind, and says nothing for them."""
    if event["head_commit"]["message"] in ask_again.RECORDS:
        return event["before"]
    runs = ask_again.get(f"repos/{os.environ['GITHUB_REPOSITORY']}/actions/workflows/data-pipeline.yml/runs"
                         "?branch=main&event=push&status=success&per_page=100")["workflow_runs"]
    return [run["head_sha"] for run in runs if run["head_commit"]["message"] not in ask_again.RECORDS][0]


def pushed():
    """The files of the push and of those that were not checked before it, None where they cannot be read."""
    if os.environ.get("GITHUB_EVENT_NAME") != "push":
        return None
    try:
        with open(os.environ["GITHUB_EVENT_PATH"], encoding="utf-8") as fh:
            event = json.load(fh)
        return subprocess.run(["git", "diff", "--name-only", "--no-renames", "-z", checked(event), event["after"]],
                              capture_output=True, text=True, check=True).stdout.split("\0")[:-1]
    except (OSError, ValueError, LookupError, TypeError, subprocess.SubprocessError):
        return None


def main():
    files = pushed()
    said = answer(files)
    print(f"mac={said} ({'the files of the push could not be read' if files is None else f'{len(files)} files'})")
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as fh:
            print(f"mac={said}", file=fh)


if __name__ == "__main__":
    main()

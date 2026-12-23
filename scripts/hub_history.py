#!/usr/bin/env python3
"""Which contents a file of a public Hugging Face repository has had under its name, and since when.

A model file is its sha256. Its name is not enough: a repository may put new bytes under an old name. The Hub keeps every
older state, so repository, name and date (or revision) lead to one hash. One `git` fetch brings the history of a repository
without its files, about 100 KB; a large file stands in it as a small text with its sha256. A repository that asks for a
sign-in is read only when git knows a login for huggingface.co.

  python3 scripts/hub_history.py litert-community/Qwen3-0.6B Qwen3-0.6B.litertlm
"""
import collections
import os
import re
import subprocess
import sys
import tempfile
import threading

HUB = os.environ.get("BENCH_HUB_ENDPOINT", "https://huggingface.co")
SECONDS = 60       # for one repository

# one content of a file: its hash and the UTC times of the commits that brought it and took it away (until None: it is there today)
Content = collections.namedtuple("Content", "sha256 since until")


class NoAnswer(Exception):
    """The Hub cannot be reached. Another try may help."""


class NotFound(Exception):
    """The Hub answered, and this file cannot be found there; the text says why."""


def fetch(name, folder):
    """The history of a repository, without files over 1 KB, as a bare git repository in `folder`."""
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_ASKPASS": "true", "LC_ALL": "C"}  # it never asks a person for a password
    try:
        done = subprocess.run(["git", "clone", "-q", "--bare", "--no-tags", "--single-branch", "--filter=blob:limit=1k", f"{HUB}/{name}", folder],
                              env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace", timeout=SECONDS)
    except subprocess.TimeoutExpired:
        raise NoAnswer(f"the Hub did not answer within {SECONDS} seconds")
    except OSError as e:
        raise NoAnswer(f"git cannot be started ({e.strerror})")
    if done.returncode == 0:
        return
    if re.search(r"rate limit|error: 429", done.stderr, re.I):
        raise NoAnswer("the Hub has had too many questions from this address; try again in five minutes")
    if re.search(r"authentication|could not read (username|password)|error: 40[134]|not found|does not (exist|appear to be a git repo)", done.stderr, re.I):
        raise NotFound(f"the Hub shows no repository {name} without a sign-in")
    raise NoAnswer("the Hub cannot be reached")


class Repository:
    """The history of one repository; it is fetched once, with the first question."""

    def __init__(self, name):
        self.name, self._folder, self._error, self._first = name, None, None, threading.Lock()

    def git(self, *args):
        with self._first:  # two rows of a sheet may ask at the same time
            if self._folder is None:
                self._folder = tempfile.TemporaryDirectory(prefix="hub-history-")
                try:
                    fetch(self.name, os.path.join(self._folder.name, "r"))
                except (NoAnswer, NotFound) as e:
                    self._error = e
        if self._error:
            raise self._error
        # GIT_NO_LAZY_FETCH: what the fetch left out is no small text with a hash, and is not asked for later
        done = subprocess.run(["git", "-C", os.path.join(self._folder.name, "r"), *args], capture_output=True, text=True, errors="replace",
                              env={**os.environ, "TZ": "UTC", "GIT_NO_LAZY_FETCH": "1", "GIT_TERMINAL_PROMPT": "0"})
        if done.returncode:
            raise NotFound("the history of this repository cannot be read")
        return done.stdout

    def path_of(self, name):
        """The path of a file, also of one that is no longer there, when a person gives its name without the folder."""
        paths = {p for p in self.git("-c", "core.quotePath=off", "log", "--format=", "--name-only", "--first-parent", "-m", "HEAD").split("\n") if p}
        if name in paths:
            return name
        found = [p for p in paths if p.lower() == name.lower()] or [p for p in paths if p.split("/")[-1].lower() == name.lower()]
        if len(found) > 1:
            raise NotFound(f"{len(found)} files of this repository have this name")
        if not found:
            raise NotFound("this repository never had a file of this name")
        return found[0]

    def sha256(self, blob):
        """The hash that the small text of a large file gives."""
        try:
            said = re.search(r"^oid sha256:([0-9a-f]{64})$", self.git("cat-file", "blob", blob), re.M)
        except NotFound:
            said = None
        if not said:
            raise NotFound("the Hub gives no sha256 for this file")
        return said[1]

    def at(self, revision, name):
        """The sha256 of a file in one state of the repository."""
        try:
            listed = self.git("ls-tree", revision, "--", self.path_of(name)).split()
        except NotFound:
            listed = None
        if not listed:
            raise NotFound(f"revision {revision[:8]} of this repository holds no such file")
        return self.sha256(listed[2])

    def contents(self, name):
        """Every content the file has had, the oldest first."""
        log = self.git("log", "--first-parent", "-m", "--no-renames", "--raw", "--no-abbrev", "--format=@%cd", "--date=format-local:%Y-%m-%dT%H:%M:%SZ", "HEAD", "--",
                       ":(top,literal)" + self.path_of(name))
        steps, when = [], None
        for line in log.split("\n"):
            if line.startswith("@"):
                when = line[1:]
            elif line.startswith(":"):
                _, _, _, blob, change = line.split("\t")[0].split(" ")
                steps.append((when, None if change == "D" else blob))
        out = []
        for when, blob in reversed(steps):
            if out and out[-1].until is None:
                out[-1] = out[-1]._replace(until=when)
            if blob:
                out.append(Content(self.sha256(blob), when, None))
        return out


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    try:
        for c in Repository(argv[0]).contents(argv[1]):
            print(f"{c.sha256}  from {c.since[:16]} {f'to {c.until[:16]}' if c.until else 'until today'}")
    except (NoAnswer, NotFound) as e:
        print(e, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())

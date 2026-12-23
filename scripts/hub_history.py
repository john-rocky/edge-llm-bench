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
SECONDS = 30       # for one repository
# who commits when a file is uploaded, edited or merged on the Hub: the time is then the time it became public. A commit that somebody
# made on their own computer carries the time it was made, and it may have been pushed weeks later
HUB_COMMITS = ("system@huggingface.co", "system@users.noreply.huggingface.co", "noreply@huggingface.co")

# a git hook names its own repository in these, and every git that it starts would read that one
PLACES = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES")

# one content of a file: its hash, the UTC time it was public at the earliest, and the time it was gone at the latest (None: it is there
# today, or nobody can say when it went)
Content = collections.namedtuple("Content", "sha256 since until")


class NoAnswer(Exception):
    """The Hub cannot be reached. Another try may help."""


class NotFound(Exception):
    """The Hub answered, and this file cannot be found there; the text says why."""


def environment(**more):
    """For a git that never asks a person for a password."""
    return {**{k: v for k, v in os.environ.items() if k not in PLACES}, "GIT_TERMINAL_PROMPT": "0", **more}


def fetch(name, folder):
    """The history of a repository, without files over 1 KB, as a bare git repository in `folder`."""
    try:
        done = subprocess.run(["git", "clone", "-q", "--bare", "--no-tags", "--single-branch", "--filter=blob:limit=1k", f"{HUB}/{name}", folder],
                              env=environment(GIT_ASKPASS="true", LC_ALL="C"), stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace", timeout=SECONDS)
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
                              env=environment(TZ="UTC", GIT_NO_LAZY_FETCH="1"))
        if done.returncode:
            raise NotFound("the history of this repository cannot be read")
        return done.stdout

    def paths_of(self, name, paths):
        """Those of `paths` that a person may mean by a file's name. Without its folder that is every file of this name."""
        exact = [p for p in paths if p == name] if "/" in name else []
        same = str.lower if "/" in name else lambda p: p.split("/")[-1].lower()
        return exact or sorted(p for p in paths if same(p) == name.lower())

    def sha256(self, blob):
        """The hash that the small text of a large file gives."""
        try:
            said = re.search(r"^oid sha256:([0-9a-f]{64})$", self.git("cat-file", "blob", blob), re.M)
        except NotFound:
            said = None
        if not said:
            raise NotFound("the Hub gives no sha256 for this file")
        return said[1]

    def one(self, name, hashes):
        """The only hash of a set, or the reason why there is not one."""
        if len(hashes) > 1:
            raise NotFound(f"{len(hashes)} different files of this repository have this name: give the folder too")
        return next(iter(hashes))

    def at(self, revision, name):
        """The sha256 of a file in one state of the repository. revision: a commit, also by its first digits."""
        self.git("rev-parse", "HEAD")  # an error of the fetch is said as it is
        try:
            commit = self.git("rev-parse", "--verify", "--quiet", revision + "^{commit}").strip()
        except NotFound:
            raise NotFound(f"revision {revision[:12]} is not in the history of the repository's main branch")
        files = {path: about.split()[2] for about, path in (x.split("\t", 1) for x in self.git("ls-tree", "-r", "-z", commit).split("\0") if x)}
        paths = self.paths_of(name, files)
        if not paths:
            raise NotFound(f"revision {revision[:12]} of this repository holds no such file")
        return self.one(name, {self.sha256(files[p]) for p in paths})

    def contents(self, name):
        """Every content the file has had, the oldest first."""
        steps, when, hub = [], None, None  # (time, whether the Hub made the commit, [(path, blob or None)]), the newest first
        for line in self.git("-c", "core.quotePath=off", "log", "--first-parent", "-m", "--no-renames", "--raw", "--no-abbrev", "--format=@%cd %ce",
                             "--date=format-local:%Y-%m-%dT%H:%M:%SZ", "HEAD").split("\n"):
            if line.startswith("@"):
                when, hub = line[1:].split(" ", 1)
                steps.append((when, hub in HUB_COMMITS, []))
            elif line.startswith(":"):
                about, path = line.split("\t", 1)
                _, _, _, blob, change = about.split(" ")
                steps[-1][2].append((path, None if change == "D" else blob))
        paths = self.paths_of(name, {p for _, _, changed in steps for p, _ in changed})
        if not paths:
            raise NotFound("this repository never had a file of this name")
        found, latest = {p: [] for p in paths}, None  # latest: when a commit was public at the latest, by the next one that the Hub made
        for when, by_hub, changed in steps:
            latest = when if by_hub else latest
            for path, blob in changed:
                if path in found:
                    found[path].append((min(when, latest) if latest else when, latest, blob))
        spans = {}
        for path, changes in found.items():
            spans[path] = []
            for since, latest, blob in reversed(changes):
                if spans[path] and spans[path][-1] is not None:
                    spans[path][-1] = spans[path][-1]._replace(until=latest)
                spans[path].append(Content(self.sha256(blob), since, None) if blob else None)
            spans[path] = [c for c in spans[path] if c]
        if len(spans) == 1:
            return spans[paths[0]]
        every = [c for cs in spans.values() for c in cs]  # the same name in several folders, or a file that was moved
        return [Content(self.one(name, {c.sha256 for c in every}), min(c.since for c in every), None)]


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

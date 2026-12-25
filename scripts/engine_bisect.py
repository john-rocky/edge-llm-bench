#!/usr/bin/env python3
"""From an alert to the change behind it: which release, which library, which commit.

  ./bench bisect <alert id | cells file:line | changes.json[:N]> [--good v0.18.0 --bad v0.19.0] --route ddp:<id> | adb:<key>
      [--metric prefill|decode] [--operator fully-connected] [--build-host <ssh name> --build-work DIR --build-ndk DIR]
      [--dry-run] [--go] [--replay <folder of records>]...

A slower speed is walked by scripts/engine_bisect_lib/walk.py: the builds launched in turns on one unit, the cheap
questions first (does the drop come back, is it our own build, which library moved), then releases, then commits, each
step measured beside the fast and the slow build, and the found commit taken out of the slow version as the proof.
docs/engine-bisect-v1.md has the rules, the files it writes and the exit codes. A changed answer is one commit per
session, below: a text does not depend on the unit's heat, so its probes need no turns.

  scripts/engine_bisect.py --good 945edf3 --bad 8cd9c91e \\
      --cells matrices/dashboard-0180-s26-s3.cells --row 13 \\
      --verdict 'text:contains=on-device ai' --route ddp:m1q-36 \\
      [--runs 1] [--max-sessions 10] [--campaign <name>] [--dry-run]

Range. --good and --bad are refs of one local LiteRT-LM clone (--src, default
~/.cache/apple-silicon-llm-bench/litert-lm-bisect): a sha (short or full), a tag or a branch.
The older of the two (an ancestor on the newer one's first-parent line) is the old side, and the
search is for the first commit in the new side's state: the first bad commit when the good build
is the older (a regression), the first good one when the bad build is (a fix). The candidates are
the commits after the old ref up to the new ref on the first-parent line (git rev-list
--first-parent old..new): a merge is probed as one commit.

Probes. The two refs first (the bad one first), then git bisect's procedure: the median of the interior
commits not yet skipped; a commit that cannot be judged is skipped (git bisect skip) and the
median of the rest is taken, so judged probes <= ceil(log2(commits)), plus one per skip. A probe:
  1. build: android/scripts/build_litert_lm_main.sh with LITERTLM_REF=<sha> LITERTLM_LOCAL_CHECKOUT=1
     LITERTLM_SRC=<clone> (one clone, one bazel output base) -> android/bin/main-<sha9>/ and the
     litert-lm.main-<sha9> entry of android/engine-pins.json; a build whose files match their
     entry is reused; a failed build is a skip;
  2. run: the row with runs=--runs as one session on the route: ddp:<id> runs
     android/ddp/run_ddp.py by path (--engine-build <label>, output in <campaign>/probes/<probe>/;
     it writes no summary); adb:<serial> is named and refused (not wired in v1);
  3. verdict from the probe's records and raw logs;
  4. the probe's line in bisect.json and BISECT.md.

Verdicts.
  text:contains=<words>  good when the answer (the engine output after the raw log's input_prompt:
                         line, log lines dropped, up to BenchmarkInfo) contains <words>, case
                         ignored, bad when it does not; with --runs > 1 every run must agree.
  speed:decode<=-5%      (decode or prefill, any negative percentage) goes the way of ./bench bisect above; the
                         percentage is the drop the alert saw.
Every run must exit 0 with the build's own engine on the unit (the record's engineArtifact = the
build's tool sha256, and its engineVersion matched in android/engine-pins.json) and, on a
backend=gpu row, the GPU accelerator registered with every partition on the delegate (N out of N
nodes); a run that fails one of these makes the probe a skip.

Exit codes: 0 the boundary commit found; 1 inconclusive (the boundary lies among skipped commits,
listed); 2 usage; 3 an endpoint does not give its verdict; 4 three builds in a row failed;
5 --max-sessions reached before a conclusion; 6 the route refused or failed (its output in the
probe's run.log); 7 a session ran past --session-timeout (cancelled); 8 (speed) the walk ended before any search:
the drop did not come back, or came from the run's state or from our own build; 1 (speed) also a walk that stops before
a build or a billed session because the change is not decided yet (--go).

Outputs in results/raw/<campaign>/ (BENCH_RAW_ROOT moves results/raw): bisect.json (range; every
probe: sha, date, subject, label, LITERT_REF, the GPU accelerator's sha256, session, verdict, the
answer's first 80 characters or the number, evidence paths; result, sessions, total time),
BISECT.md, ISSUE.en.md and ISSUE.ja.md (drafts, never posted), row.cells (the probes' row),
probes/<probe>/ (build.log, run.log and the route's own output) and .gitignore (the lab's
unscrubbed logcats and each execution's whole-unit logcat stay on disk, out of git). A campaign
dir whose bisect.json holds the same range, row, verdict and route resumes: its judged probes
stand, and a cloud session that was started before the search stopped is taken up again, never
paid for twice.

--dry-run prints the range, the first probes with their build and run commands and the route's
plan of the first one, and writes nothing: no subprocess, no network (the clone's refs, packs
and loose objects are read in process; the plan is run_ddp.plan in process, which looks the
model up in the local Hugging Face cache only).
"""
import argparse
import datetime
import glob
import json
import math
import os
import re
import shlex
import struct
import subprocess
import sys
import tempfile
import time
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, "android", "bench"))
sys.path.insert(0, os.path.join(ROOT, "android", "ddp"))

from engine_bisect_lib import digest_falls  # noqa: E402

BUILD = os.path.join(ROOT, "android", "scripts", "build_litert_lm_main.sh")
RUN_DDP = os.path.join(ROOT, "android", "ddp", "run_ddp.py")
HOME = os.path.expanduser("~")
DEFAULT_SRC = os.path.join(HOME, ".cache", "apple-silicon-llm-bench", "litert-lm-bisect")
SO_DIR = "prebuilt/android_arm64"
GPU_SO = "libLiteRtGpuAccelerator.so"
TOOLS = ("litert_lm_main", "litert_lm_advanced_main")
MAX_BUILD_FAILURES = 3
POLL_S = 10
UPLOAD_LIMIT_S = 1800  # run_ddp's uploads before the POST

EXIT = {"found": 0, "inconclusive": 1, "usage": 2, "endpoint": 3, "builds": 4, "sessions": 5, "dollars": 5,
        "route": 6, "timeout": 7, "no-change": 8, "word": 1}


class Stop(Exception):
    """A stop condition: exit code key (EXIT) and the reason, recorded in bisect.json."""

    def __init__(self, key, reason):
        super().__init__(reason)
        self.key, self.reason = key, reason


# ---------------------------------------------------------------- the clone, read in process

class GitError(Exception):
    pass


OBJ_TYPES = {1: "commit", 2: "tree", 3: "blob", 4: "tag"}


def apply_delta(base, delta):
    """A git pack delta (copy / insert instructions) applied to its base object."""
    pos = 0

    def varint():
        nonlocal pos
        value = shift = 0
        while True:
            b = delta[pos]
            pos += 1
            value |= (b & 0x7F) << shift
            shift += 7
            if not b & 0x80:
                return value
    if varint() != len(base):
        raise GitError("delta base size mismatch")
    size = varint()
    out = bytearray()
    while pos < len(delta):
        op = delta[pos]
        pos += 1
        if op & 0x80:
            off = length = 0
            for k in range(4):
                if op & (1 << k):
                    off |= delta[pos] << (8 * k)
                    pos += 1
            for k in range(3):
                if op & (0x10 << k):
                    length |= delta[pos] << (8 * k)
                    pos += 1
            out += base[off:off + (length or 0x10000)]
        elif op:
            out += delta[pos:pos + op]
            pos += op
        else:
            raise GitError("delta opcode 0")
    if len(out) != size:
        raise GitError("delta result size mismatch")
    return bytes(out)


class GitRepo:
    """Read-only access to a local clone's objects without a git process: refs (refs/ and
    packed-refs), loose objects, pack files with v2 indexes (offset and ref deltas), alternates.
    Enough for the bisect: resolve a ref, read commits, trees and blobs, walk first parents."""

    def __init__(self, path):
        self.path = os.path.abspath(path)
        gitdir = os.path.join(self.path, ".git")
        if os.path.isfile(gitdir):  # a linked worktree: "gitdir: <dir>"
            with open(gitdir) as fh:
                line = fh.read().strip()
            if not line.startswith("gitdir:"):
                raise GitError(f"{gitdir}: no gitdir line")
            gitdir = os.path.normpath(os.path.join(self.path, line[len("gitdir:"):].strip()))
        elif not os.path.isdir(gitdir):
            gitdir = self.path
        if not os.path.isdir(os.path.join(gitdir, "objects")) and not os.path.isfile(os.path.join(gitdir, "commondir")):
            raise GitError(f"{path}: not a git clone")
        self.gitdir = gitdir
        common = os.path.join(gitdir, "commondir")
        self.common = (os.path.normpath(os.path.join(gitdir, open(common).read().strip()))
                       if os.path.isfile(common) else gitdir)
        self.object_dirs = []
        self._add_object_dir(os.path.join(self.common, "objects"))
        self.packs = []
        for od in self.object_dirs:
            for idx in sorted(glob.glob(os.path.join(od, "pack", "*.idx"))):
                if os.path.isfile(idx[:-4] + ".pack"):
                    self.packs.append(self._load_idx(idx))
        self._cache = {}
        self._files = {}
        self._refs = None

    def _add_object_dir(self, od):
        od = os.path.normpath(od)
        if od in self.object_dirs or not os.path.isdir(od):
            return
        self.object_dirs.append(od)
        alt = os.path.join(od, "info", "alternates")
        if os.path.isfile(alt):
            for line in open(alt):
                line = line.strip()
                if line and not line.startswith("#"):
                    self._add_object_dir(line if os.path.isabs(line) else os.path.join(od, line))

    @staticmethod
    def _load_idx(path):
        with open(path, "rb") as fh:
            data = fh.read()
        if data[:4] != b"\xfftOc" or struct.unpack(">I", data[4:8])[0] != 2:
            raise GitError(f"{path}: not a version 2 pack index")
        fanout = struct.unpack(">256I", data[8:1032])
        n = fanout[255]
        return {"pack": path[:-4] + ".pack", "data": data, "fanout": fanout, "n": n,
                "off32": 1032 + 24 * n, "off64": 1032 + 28 * n}

    @staticmethod
    def _idx_range(idx, first_byte):
        lo = idx["fanout"][first_byte - 1] if first_byte else 0
        return lo, idx["fanout"][first_byte]

    @staticmethod
    def _idx_name(idx, i):
        return idx["data"][1032 + 20 * i:1052 + 20 * i]

    def _idx_offset(self, idx, i):
        d = idx["data"]
        off = struct.unpack(">I", d[idx["off32"] + 4 * i:idx["off32"] + 4 * i + 4])[0]
        if off & 0x80000000:
            j = idx["off64"] + 8 * (off & 0x7FFFFFFF)
            off = struct.unpack(">Q", d[j:j + 8])[0]
        return off

    def _find(self, sha):
        """-> ("loose", path) or ("pack", idx, offset) or None."""
        for od in self.object_dirs:
            p = os.path.join(od, sha[:2], sha[2:])
            if os.path.isfile(p):
                return ("loose", p)
        name = bytes.fromhex(sha)
        for idx in self.packs:
            lo, hi = self._idx_range(idx, name[0])
            while lo < hi:
                mid = (lo + hi) // 2
                cur = self._idx_name(idx, mid)
                if cur < name:
                    lo = mid + 1
                elif cur > name:
                    hi = mid
                else:
                    return ("pack", idx, self._idx_offset(idx, mid))
        return None

    def _file(self, path):
        if path not in self._files:
            self._files[path] = open(path, "rb")
        return self._files[path]

    def _inflate(self, fh, pos):
        fh.seek(pos)
        d = zlib.decompressobj()
        out = []
        while not d.eof:
            chunk = fh.read(1 << 16)
            if not chunk:
                raise GitError("truncated pack entry")
            out.append(d.decompress(chunk))
        return b"".join(out)

    def _pack_object(self, idx, offset, depth=0):
        if depth > 1000:
            raise GitError("delta chain too deep")
        fh = self._file(idx["pack"])
        fh.seek(offset)
        head = fh.read(64)
        i = 1
        b = head[0]
        kind = (b >> 4) & 7
        while b & 0x80:
            b = head[i]
            i += 1
        if kind == 6:  # offset delta
            b = head[i]
            i += 1
            rel = b & 0x7F
            while b & 0x80:
                b = head[i]
                i += 1
                rel = ((rel + 1) << 7) | (b & 0x7F)
            delta = self._inflate(fh, offset + i)
            base_kind, base = self._pack_object(idx, offset - rel, depth + 1)
            return base_kind, apply_delta(base, delta)
        if kind == 7:  # ref delta
            base_sha = head[i:i + 20].hex()
            delta = self._inflate(fh, offset + i + 20)
            base_kind, base = self.read(base_sha)
            return base_kind, apply_delta(base, delta)
        if kind not in OBJ_TYPES:
            raise GitError(f"pack entry type {kind}")
        return OBJ_TYPES[kind], self._inflate(fh, offset + i)

    def read(self, sha):
        """-> (type, bytes) of an object, by its full hex name."""
        if sha in self._cache:
            return self._cache[sha]
        where = self._find(sha)
        if where is None:
            raise GitError(f"object {sha} not in {self.path}")
        if where[0] == "loose":
            with open(where[1], "rb") as fh:
                raw = zlib.decompress(fh.read())
            nul = raw.index(b"\0")
            obj = (raw[:nul].split(b" ")[0].decode(), raw[nul + 1:])
        else:
            obj = self._pack_object(where[1], where[2])
        if len(self._cache) > 20000:
            self._cache.clear()
        self._cache[sha] = obj
        return obj

    def has(self, sha):
        return self._find(sha) is not None

    def refs(self):
        """{full ref name: sha} from packed-refs and the loose refs (symbolic refs followed)."""
        if self._refs is not None:
            return self._refs
        refs = {}
        packed = os.path.join(self.common, "packed-refs")
        if os.path.isfile(packed):
            for line in open(packed):
                line = line.strip()
                if line and not line.startswith(("#", "^")):
                    sha, _, name = line.partition(" ")
                    refs[name] = sha
        base = os.path.join(self.common, "refs")
        for dirpath, _, files in os.walk(base):
            for f in files:
                p = os.path.join(dirpath, f)
                name = "refs/" + os.path.relpath(p, base).replace(os.sep, "/")
                text = open(p).read().strip()
                if re.fullmatch(r"[0-9a-f]{40}", text):
                    refs[name] = text
                elif text.startswith("ref: "):
                    refs[name] = ("ref", text[5:].strip())
        for name, val in list(refs.items()):
            hops = 0
            while isinstance(val, tuple) and hops < 10:
                val, hops = refs.get(val[1]), hops + 1
            if isinstance(val, str):
                refs[name] = val
            else:
                del refs[name]
        self._refs = refs
        return refs

    def _prefix(self, prefix):
        found = set()
        for od in self.object_dirs:
            d = os.path.join(od, prefix[:2])
            if os.path.isdir(d):
                found |= {prefix[:2] + f for f in os.listdir(d) if (prefix[:2] + f).startswith(prefix)}
        first = int(prefix[:2], 16)
        for idx in self.packs:
            lo, hi = self._idx_range(idx, first)
            for i in range(lo, hi):
                h = self._idx_name(idx, i).hex()
                if h.startswith(prefix):
                    found.add(h)
        return found

    def peel(self, sha):
        """A tag object's target, followed to the commit."""
        for _ in range(10):
            kind, data = self.read(sha)
            if kind == "commit":
                return sha
            if kind != "tag":
                raise GitError(f"{sha} is a {kind}, not a commit")
            m = re.match(rb"object ([0-9a-f]{40})", data)
            if not m:
                raise GitError(f"tag {sha}: no object line")
            sha = m.group(1).decode()
        raise GitError(f"{sha}: tag chain too long")

    def resolve(self, ref):
        """A sha (4-40 hex digits), HEAD, a tag, a branch or a full ref name -> the commit's sha."""
        ref = ref.strip()
        if ref == "HEAD":
            text = open(os.path.join(self.gitdir, "HEAD")).read().strip()
            if text.startswith("ref: "):
                sha = self.refs().get(text[5:].strip())
                if not sha:
                    raise GitError(f"HEAD -> {text[5:]}: no such ref")
                return self.peel(sha)
            return self.peel(text)
        refs = self.refs()
        for name in (ref, f"refs/tags/{ref}", f"refs/heads/{ref}", f"refs/remotes/{ref}"):
            if name in refs:
                return self.peel(refs[name])
        if re.fullmatch(r"[0-9a-fA-F]{40}", ref):
            if not self.has(ref.lower()):
                raise GitError(f"{ref}: not in {self.path}")
            return self.peel(ref.lower())
        if re.fullmatch(r"[0-9a-fA-F]{4,39}", ref):
            hits = set()
            for sha in self._prefix(ref.lower()):
                try:
                    hits.add(self.peel(sha))
                except GitError:
                    continue
            if len(hits) == 1:
                return hits.pop()
            raise GitError(f"{ref}: {'ambiguous' if hits else 'no commit'} in {self.path}")
        raise GitError(f"{ref}: no such ref in {self.path}")

    def commit(self, sha):
        """-> {sha, tree, parents, subject, date (author's, YYYY-MM-DD), authorDate (ISO 8601)}."""
        kind, data = self.read(sha)
        if kind != "commit":
            raise GitError(f"{sha} is a {kind}")
        head, _, message = data.partition(b"\n\n")
        tree, parents, author = None, [], b""
        for line in head.split(b"\n"):
            if line.startswith(b"tree "):
                tree = line[5:].decode()
            elif line.startswith(b"parent "):
                parents.append(line[7:].decode())
            elif line.startswith(b"author "):
                author = line[7:]
        date = iso = ""
        m = re.search(rb"(\d+) ([+-])(\d\d)(\d\d)$", author)
        if m:
            off = (int(m.group(3)) * 60 + int(m.group(4))) * (1 if m.group(2) == b"+" else -1)
            when = datetime.datetime.fromtimestamp(int(m.group(1)), datetime.timezone(datetime.timedelta(minutes=off)))
            date, iso = when.strftime("%Y-%m-%d"), when.isoformat()
        subject = message.decode(errors="replace").strip().split("\n", 1)[0].strip()
        return {"sha": sha, "tree": tree, "parents": parents, "subject": subject, "date": date, "authorDate": iso}

    def first_parent_path(self, old, new, limit=50000):
        """The commits after old up to new on new's first-parent line, oldest first; None when old
        is not on that line (or the line ends first: a root commit or a shallow boundary)."""
        path, cur = [], new
        while cur != old:
            if len(path) >= limit:
                return None
            path.append(cur)
            try:
                parents = self.commit(cur)["parents"]
            except GitError:
                return None
            if not parents:
                return None
            cur = parents[0]
        return path[::-1]

    def tree(self, sha):
        """-> {name: (mode, sha)} of a tree object."""
        kind, data = self.read(sha)
        if kind != "tree":
            raise GitError(f"{sha} is a {kind}")
        out, i = {}, 0
        while i < len(data):
            sp = data.index(b" ", i)
            nul = data.index(b"\0", sp)
            out[data[sp + 1:nul].decode(errors="replace")] = (data[i:sp].decode(), data[nul + 1:nul + 21].hex())
            i = nul + 21
        return out

    def entry(self, commit, path):
        """(mode, sha) of a path in a commit's tree, None when absent."""
        sha, mode = self.commit(commit)["tree"], "40000"
        for part in [p for p in path.strip("/").split("/") if p]:
            if mode != "40000":
                return None
            hit = self.tree(sha).get(part)
            if hit is None:
                return None
            mode, sha = hit
        return mode, sha

    def blob(self, commit, path):
        hit = self.entry(commit, path)
        if hit is None or hit[0] == "40000":
            return None
        kind, data = self.read(hit[1])
        return data if kind == "blob" else None

    def listdir(self, commit, path):
        hit = self.entry(commit, path)
        return self.tree(hit[1]) if hit and hit[0] == "40000" else {}

    def changed_paths(self, a, b):
        """Paths whose entry differs between two commits' trees, sorted."""
        out = []

        def walk(ta, tb, prefix):
            ea = self.tree(ta) if ta else {}
            eb = self.tree(tb) if tb else {}
            for name in sorted(set(ea) | set(eb)):
                xa, xb = ea.get(name), eb.get(name)
                if xa == xb:
                    continue
                da = xa is not None and xa[0] == "40000"
                db = xb is not None and xb[0] == "40000"
                if da or db:
                    walk(xa[1] if da else None, xb[1] if db else None, prefix + name + "/")
                    if xa is not None and not da:
                        out.append(prefix + name)
                    if xb is not None and not db:
                        out.append(prefix + name)
                else:
                    out.append(prefix + name)
        walk(self.commit(a)["tree"], self.commit(b)["tree"], "")
        return sorted(set(out))


def workspace_refs(repo, commit):
    """{LITERT_REF, TENSORFLOW_REF: value} of the commit's WORKSPACE (absent keys left out)."""
    text = (repo.blob(commit, "WORKSPACE") or b"").decode(errors="replace")
    out = {}
    for key in ("LITERT_REF", "TENSORFLOW_REF"):
        m = re.search(rf'^{key}\s*=\s*"([0-9A-Za-z._-]+)"', text, re.M)
        if m:
            out[key] = m.group(1)
    return out


def lfs_pointer(data):
    """(sha256, size) of a git-lfs pointer blob, None for anything else."""
    if not data or not data.startswith(b"version https://git-lfs"):
        return None
    oid = re.search(rb"^oid sha256:([0-9a-f]{64})$", data, re.M)
    size = re.search(rb"^size (\d+)$", data, re.M)
    return (oid.group(1).decode(), int(size.group(1)) if size else None) if oid else None


def so_set(repo, commit):
    """{file: (sha256, size)} of prebuilt/android_arm64/*.so at a commit, from the LFS pointers
    (a file stored whole: its blob sha in place of the sha256, size None)."""
    out = {}
    for name, (mode, sha) in sorted(repo.listdir(commit, SO_DIR).items()):
        if not name.endswith(".so") or mode == "40000":
            continue
        kind, data = repo.read(sha)
        out[name] = lfs_pointer(data) or (f"git-blob:{sha}", None)
    return out


# ---------------------------------------------------------------- range and procedure

def plan_range(repo, good_ref, bad_ref):
    good, bad = repo.resolve(good_ref), repo.resolve(bad_ref)
    if good == bad:
        raise Stop("usage", f"--good {good_ref} and --bad {bad_ref} are the same commit {good}")
    path = repo.first_parent_path(good, bad)
    if path is not None:
        old, new, search = good, bad, "first-bad"
    else:
        path = repo.first_parent_path(bad, good)
        if path is None:
            raise Stop("usage", f"neither {good_ref} nor {bad_ref} lies on the other's first-parent line in {repo.path}")
        old, new, search = bad, good, "first-good"
    commits = [old] + path
    merges = sum(1 for s in path if len(repo.commit(s)["parents"]) > 1)
    return {"good": good, "bad": bad, "old": old, "new": new, "search": search,
            "commits": commits, "count": len(path), "merges": merges,
            "maxProbes": math.ceil(math.log2(len(path))) if len(path) > 1 else 0}


def next_step(n, states):
    """states: {index: "old" | "new" | "skip"} over the commits 0..n (0 = the old ref, n = the new
    ref, both judged). -> ("probe", i), ("found", i) or ("inconclusive", [i...]): the median of the
    interior commits not skipped, as git bisect picks with skips."""
    lo = max(i for i, s in states.items() if s == "old")
    hi = min(i for i, s in states.items() if s == "new")
    if hi <= lo:
        raise ValueError(f"inconsistent states: old at {lo}, new at {hi}")
    if hi - lo == 1:
        return "found", hi
    rest = [i for i in range(lo + 1, hi) if states.get(i) != "skip"]
    if not rest:
        return "inconclusive", list(range(lo + 1, hi + 1))
    return "probe", rest[len(rest) // 2]


def to_state(rng, verdict):
    """good / bad -> old / new (the side of the range it belongs to); skip stays."""
    if verdict == "skip":
        return "skip"
    old_verdict = "bad" if rng["search"] == "first-good" else "good"
    return "old" if verdict == old_verdict else "new"


TEXT_SPEC = re.compile(r"text:contains=(.+)", re.S)
SPEED_SPEC = re.compile(r"speed:(decode|prefill)<=(-\d+(?:\.\d+)?)%")


def parse_verdict(spec):
    m = TEXT_SPEC.fullmatch(spec.strip())
    if m and m.group(1).strip():
        return {"kind": "text", "needle": m.group(1).strip(), "spec": spec}
    m = SPEED_SPEC.fullmatch(spec.replace(" ", ""))
    if m:
        return {"kind": "speed", "metric": m.group(1), "pct": float(m.group(2)), "spec": spec}
    raise Stop("usage", f"--verdict {spec!r}: text:contains=<words> or speed:decode<=-<pct>% "
                        "(speed:prefill<=-<pct>% too)")


def verdict_words(v):
    if v["kind"] == "text":
        return (f'text: good when the answer contains "{v["needle"]}" (case ignored), bad when it does not')
    return f"speed: {v['metric']}, the builds in turns on one unit (engine_bisect_lib/walk.py)"


# ---------------------------------------------------------------- the row

def select_row(cells, row):
    """(row text without its comment, 1-based line number) of the cells file: --row is a line
    number or a substring that exactly one row holds."""
    if not os.path.isfile(cells):
        raise Stop("usage", f"{cells}: no such file; it was looked for at {os.path.abspath(cells)}. Give its path from the folder you are in "
                            "(a changes.json names a list without its folder)")
    with open(cells) as fh:
        lines = fh.readlines()
    rows = [(n, raw.split("#", 1)[0].strip()) for n, raw in enumerate(lines, 1)]
    rows = [(n, text) for n, text in rows if text]
    if re.fullmatch(r"\d+", row):
        hit = [(n, t) for n, t in rows if n == int(row)]
        if not hit:
            raise Stop("usage", f"--row {row}: line {row} of {cells} is not a row")
    else:
        hit = [(n, t) for n, t in rows if row in t]
        if len(hit) != 1:
            raise Stop("usage", f"--row {row!r}: {len(hit)} rows of {cells} hold it (lines "
                                f"{', '.join(str(n) for n, _ in hit) or 'none'}): give one")
    n, text = hit[0]
    return text, n


ROW_OPTION = re.compile(r"([a-z][a-z0-9-]*)=([A-Za-z0-9_./:,+-]+)")


def probe_row(text, runs, extra=()):
    """The row with runs=<runs> and the --row-option settings (KEY=VALUE, replacing the row's own);
    refused when the DDP route would skip it."""
    parts = text.split()
    if len(parts) < 4 or parts[0] != "android" or parts[1] != "litert-lm":
        raise Stop("usage", f"row {text!r}: the bisect builds LiteRT-LM, so the row must be an android litert-lm row")
    sets = {}
    for item in extra:
        m = ROW_OPTION.fullmatch(item)
        if not m or m.group(1) == "runs":
            raise Stop("usage", f"--row-option {item!r}: KEY=VALUE without spaces (runs= is --runs)")
        sets[m.group(1)] = item
    parts = parts[:4] + [p for p in parts[4:] if p.partition("=")[0] not in sets] + list(sets.values())
    text = " ".join(parts)
    opts = dict(p.partition("=")[::2] for p in parts[4:])
    for key in ("anchor", "exclude", "manual", "engine-build", "exclude-on"):
        if opts.get(key):
            raise Stop("usage", f"row {text!r}: {key}={opts[key]} — the route would not run it as a probe")
    if opts.get("backend") == "npu":
        raise Stop("usage", f"row {text!r}: backend=npu is a side build the route does not run")
    if not opts.get("file"):
        raise Stop("usage", f"row {text!r}: no file= (the model file the probe pushes)")
    kept = [p for p in parts if not p.startswith("runs=")]
    return " ".join(kept + [f"runs={runs}"]), opts


# ---------------------------------------------------------------- reading a probe's runs

LOG_LINE = re.compile(r"^(?:INFO|WARNING|ERROR|VERBOSE|DEBUG|FATAL):|^[IWEF]\d{4} \d\d:\d\d:\d\d|"
                      r"^(?:VmRSS|VmHWM|Cpus_allowed_list|CPUMAX|CPUPOLICY|EXIT_CODE=)|^===")
GPU_REGISTERED = re.compile(r"gpu_registry\.cc:\d+\] (?:Dynamically loaded|Statically linked) GPU accelerator"
                            r"(?:\(([^)]*)\))? registered")
REGISTER = re.compile(r"RegisterAccelerator: ptr=\S+, name=(.+?)\s*$", re.M)
REPLACING = re.compile(r"Replacing (\d+) out of (\d+) node\(s\) with delegate \(([^)]+)\)")


def extract_answer(console):
    """The engine's reply in a raw log: the lines after the last input_prompt: line, log lines
    dropped, up to BenchmarkInfo (or the exit line). None when the log has no input_prompt: line."""
    lines = console.splitlines()
    starts = [i for i, line in enumerate(lines) if line.startswith("input_prompt:")]
    if not starts:
        return None
    out = []
    for line in lines[starts[-1] + 1:]:
        if line.startswith(("BenchmarkInfo:", "EXIT_CODE=")):
            break
        if not LOG_LINE.match(line):
            out.append(line)
    return "\n".join(out).strip()


def gpu_lines(console):
    """The GPU path of a raw log: the accelerator's registration line (not "could not be loaded and
    registered"), the accelerators registered, every delegate partition (N out of M nodes)."""
    reg = GPU_REGISTERED.findall(console)
    parts = REPLACING.findall(console)
    return {"registered": bool(GPU_REGISTERED.search(console)),
            "library": sorted({r for r in reg if r}),
            "accelerators": sorted(set(REGISTER.findall(console))),
            "partitions": [f"{a}/{b} {d}" for a, b, d in parts],
            "full": sum(1 for a, b, _ in parts if a == b), "total": len(parts)}


def one_line(text, width=80):
    return " ".join((text or "").split())[:width]


def load_json(path):
    with open(path) as fh:
        return json.load(fh)


def load_answer(path):
    """What the service answered, as run_ddp.py keeps it; {} when there is no answer yet or run_ddp.py was ended while it wrote it."""
    try:
        return load_json(path)
    except (FileNotFoundError, ValueError):
        return {}


def hold_log(fh):
    """Lock a probe's run.log -> False when the run_ddp.py of an earlier start has it. The lock goes with the open file to
    the run_ddp.py that writes to it, so it tells that one is at work also when the search that started it was killed."""
    try:
        import fcntl
    except ImportError:  # Windows has no such lock: not known
        return True
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    except OSError:  # a file system without locks: not known
        pass
    return True


def read_text(path):
    with open(path, errors="replace") as fh:
        return fh.read()


def unit_shas(probe_dir, rec):
    """{file name: sha256} the DDP wrapper read on the unit (provenance.txt of the record's execution),
    None when the probe has no such file."""
    sub = (rec.get("provenance") or {}).get("ddpSessionDir")
    path = os.path.join(probe_dir, sub, "artifacts", "data", "local", "tmp", "llmbench", "ddp-out",
                        "provenance.txt") if sub else None
    if not path or not os.path.isfile(path):
        return None
    import record
    return {os.path.basename(k): v for k, v in record.parse_provenance(read_text(path))["sha"].items()}


def engine_problems(probe_dir, rec, files):
    """The build's own engine on the unit: every file of its SHA256SUMS (both tools, the .so set) as the
    unit read it; without provenance.txt, the record's witness (engineArtifact one of the two tools,
    engineVersion matched in android/engine-pins.json). A commit that changes the .so set and not the
    binary passes the first and fails the second, so the first is used whenever it can be."""
    unit = unit_shas(probe_dir, rec)
    if unit is not None:
        off = [n for n in sorted(files) if unit.get(n) != files[n]]
        return [f"the unit's {n} is {str(unit.get(n))[:12]}, the build's {files[n][:12]}" for n in off[:2]] + (
            [f"and {len(off) - 2} more files differ"] if len(off) > 2 else [])
    problems = []
    if rec.get("engineArtifact") not in {files.get(t) for t in TOOLS if files.get(t)}:
        problems.append(f"the unit ran {str(rec.get('engineArtifact'))[:12]}, not a tool of the build")
    engine = str(rec.get("engineVersion") or "")
    if not engine or engine.startswith("unknown"):
        problems.append(f"witness: {engine or 'none'}")
    return problems


def probe_runs(probe_dir, files, backend, model_sha=None):
    """Every record the route wrote for the probe, with the checks a verdict needs; files = the build's
    {file name: sha256} (its SHA256SUMS), model_sha = the model file the row names (None: unchecked)."""
    runs = []
    for path in sorted(glob.glob(os.path.join(probe_dir, "app-path-*", "*.json"))):
        try:
            rec = load_json(path)
        except (OSError, ValueError):
            continue
        if not isinstance(rec, dict) or not rec.get("metrics"):
            continue
        cond, prov, met = rec.get("conditions") or {}, rec.get("provenance") or {}, rec.get("metrics") or {}
        log = os.path.join(os.path.dirname(path), prov["rawLog"]) if prov.get("rawLog") else None
        console = read_text(log) if log and os.path.isfile(log) else ""
        gpu = gpu_lines(console)
        problems = []
        if cond.get("exitCode") != 0:
            problems.append(f"engine exit {cond.get('exitCode')}")
        if not console:
            problems.append("no raw log")
        problems += engine_problems(probe_dir, rec, files)
        unit_model = (rec.get("model") or {}).get("sha256")
        if model_sha and unit_model != model_sha:
            problems.append(f"the unit's model is {str(unit_model)[:12]}, the row's {model_sha[:12]}")
        engine = str(rec.get("engineVersion") or "")
        if backend == "gpu":
            if not gpu["registered"]:
                problems.append("GPU accelerator not registered")
            elif not gpu["total"] or gpu["full"] != gpu["total"]:
                problems.append(f"GPU delegate partitions {', '.join(gpu['partitions']) or 'none'}")
        runs.append({"record": path, "log": log, "exitCode": cond.get("exitCode"), "engineVersion": engine,
                     "answer": extract_answer(console), "gpu": gpu, "problems": problems,
                     "promptTokens": met.get("promptTokenCount"), "model": unit_model,
                     "decode": met.get("decodeTokensPerSecond"), "firstEver": met.get("firstEver")})
    return runs


def judge_text(runs, needle):
    """-> (verdict, reason, answer head)."""
    if not runs:
        return "skip", "no record from the route", ""
    problems = sorted({p for r in runs for p in r["problems"]})
    head = one_line(runs[0]["answer"])
    if problems:
        return "skip", "; ".join(problems), head
    answers = [r["answer"] or "" for r in runs]
    if not all(answers):
        return "skip", "no answer after input_prompt: in a raw log", head
    hits = [needle.lower() in a.lower() for a in answers]
    if all(hits):
        return "good", f'the answer contains "{needle}"', head
    if not any(hits):
        return "bad", f'the answer lacks "{needle}"', head
    return "skip", f'runs disagree: {sum(hits)} of {len(hits)} answers contain "{needle}"', head


# ---------------------------------------------------------------- hygiene of the logs we write

USER = os.path.basename(HOME)


def scrub_text(text):
    """A log line names no user: the home dir as ~, the user name as USER, also inside bazel's
    /private/var/tmp/_bazel_<user>/ (an underscore is a word character, so not a \\b boundary)."""
    text = text.replace(HOME, "~")
    return re.sub(rf"(?<![A-Za-z0-9]){re.escape(USER)}(?![A-Za-z0-9])", "USER", text) if len(USER) > 2 else text


def nameless(text, project=None, bucket=None):
    """scrub_text, and without the names of the account's Cloud project and bucket."""
    import scrub
    return scrub.nameless(scrub_text(text), project, bucket)


def scrub_file(path, project=None, bucket=None):
    if os.path.isfile(path):
        text = read_text(path)
        clean = nameless(text, project, bucket)
        if clean != text:
            with open(path, "w") as fh:
                fh.write(clean)


def rel(path, base):
    return os.path.relpath(path, base) if path else None


def tail(path, n=12):
    if not path or not os.path.isfile(path):
        return ""
    return "\n".join(read_text(path).rstrip().splitlines()[-n:])


# ---------------------------------------------------------------- build and route

STALE_NAMED = re.compile(r"^\s+'(bazel-out/[^/']+/bin/external/[^']+)'\s*$", re.M)


def stale_outputs(log_text):
    """The generated files of an external repo that bazel's 'undeclared inclusion(s)' error names in
    a build log: outputs an earlier build in the same output base left where this commit's graph
    declares none (2026-10-18: 931ae69 moves sentencepiece's protos from src/ to the root, and the
    root-level .pb.h of a later commit's build breaks every older commit's compile)."""
    if "undeclared inclusion(s)" not in log_text:
        return []
    return sorted(set(STALE_NAMED.findall(log_text)))


class Builder:
    """android/scripts/build_litert_lm_main.sh in its one-clone mode; a build whose files match
    their android/engine-pins.json entry is reused. A build that fails on bazel's 'undeclared
    inclusion(s)' of generated files of an external repo is retried once with exactly those files
    removed from the output base (never a source file, never bazel clean: the cache stays warm)."""

    def __init__(self, src, bin_dir):
        self.src, self.bin_dir = src, bin_dir  # bin_dir = android/bin, where the script writes

    def command(self, sha):
        return {"LITERTLM_REF": sha, "LITERTLM_LOCAL_CHECKOUT": "1", "LITERTLM_SRC": self.src}, ["bash", BUILD]

    def files(self, label):
        """{name: sha256} of android/bin/<label>/SHA256SUMS, {} when absent."""
        sums = os.path.join(self.bin_dir, label, "SHA256SUMS")
        if not os.path.isfile(sums):
            return {}
        out = {}
        for line in read_text(sums).splitlines():
            parts = line.split()
            if len(parts) == 2:
                out[parts[1]] = parts[0]
        return out

    def reusable(self, label):
        import run_cell
        entry = run_cell.load_pins().get("litert-lm", {}).get(label)
        have = self.files(label)
        if not entry or not have:
            return False
        want = {"litert_lm_main": entry.get("litert_lm_main_sha256"),
                "litert_lm_advanced_main": entry.get("litert_lm_advanced_main_sha256"), **entry.get("so_files", {})}
        if set(want) != set(have) or any(have[k] != v for k, v in want.items()):
            return False
        return all(os.path.isfile(os.path.join(self.bin_dir, label, k))
                   and run_cell.sha256_file(os.path.join(self.bin_dir, label, k)) == v for k, v in want.items())

    def build(self, sha, label, log_path):
        if self.reusable(label):
            return {"result": "reused", "seconds": 0, "files": self.files(label)}
        env, cmd = self.command(sha)
        full = {k: v for k, v in os.environ.items() if k not in ("LITERTLM_TAG", "LITERTLM_DRY_RUN", "LITERTLM_REF")}
        full.update(env)
        t0 = time.time()
        removed = []
        with open(log_path, "w") as fh:
            for attempt in (1, 2):
                fh.write(f"$ {' '.join(f'{k}={v}' for k, v in env.items())} {' '.join(cmd)}\n")
                fh.flush()
                start = fh.tell()
                rc = subprocess.run(cmd, env=full, stdout=fh, stderr=subprocess.STDOUT, cwd=ROOT).returncode
                fh.flush()
                if attempt == 2:
                    fh.write(f"\nengine_bisect: the retry ended with exit {rc}\n")
                    break
                if rc == 0:
                    break
                with open(log_path, errors="replace") as again:
                    again.seek(start)
                    stale = self.remove_stale(stale_outputs(again.read()))
                if not stale:
                    break
                removed += stale
                fh.write(f"\nengine_bisect: removed {len(stale)} stale generated file(s) of an earlier build from the "
                         f"output base ({', '.join(stale)}); retrying once\n")
        scrub_file(log_path)
        seconds = round(time.time() - t0)
        extra = {"staleRemoved": removed} if removed else {}
        if rc != 0:
            return {"result": "failed", "seconds": seconds, "exit": rc, "tail": tail(log_path), **extra}
        files = self.files(label)
        if not files.get("litert_lm_main"):
            return {"result": "failed", "seconds": seconds, "exit": rc, "tail": "no SHA256SUMS after the build", **extra}
        return {"result": "built", "seconds": seconds, "files": files, **extra}

    def remove_stale(self, names):
        """Remove the named generated files (bazel-out/<config>/bin/external/...) through the clone's
        bazel-out link; anything that resolves outside that tree is left alone. -> the names removed."""
        top = os.path.realpath(os.path.join(self.src, "bazel-out"))
        done = []
        for name in names:
            path = os.path.realpath(os.path.join(self.src, name))
            if path.startswith(top + os.sep) and f"{os.sep}bin{os.sep}external{os.sep}" in path and os.path.isfile(path):
                os.remove(path)
                done.append(name)
        return done


class AdbRoute:
    """adb:<serial>, the attached phone: named, not wired in v1."""

    def __init__(self, serial):
        self.serial = serial

    def check(self):
        raise Stop("usage", f"--route adb:{self.serial}: not implemented in v1 (the attached-phone route needs the "
                            "device hold; use ddp:<id>)")

    def check_row(self, cells, probe_name, label, bin_dir, pending_so):
        self.check()

    def command(self, cells, probe_name, label, probes_root, bin_dir, resume=None):
        self.check()

    def run(self, cells, probe_dir, probe_name, label, bin_dir, log_path):
        self.check()


class DdpRoute:
    """ddp:<id>: android/ddp/run_ddp.py by path, one session per probe, its campaign dir the probe dir
    (BENCH_RAW_ROOT = <campaign>/probes)."""

    def __init__(self, device, args):
        self.device = device
        self.job_timeout = args.job_timeout
        self.session_timeout = args.session_timeout
        self.project, self.bucket, self.endpoint = args.project, args.bucket, args.endpoint

    def check(self):
        import run_ddp
        run_ddp.device_entry(self.device)

    def command(self, cells, probe_name, label, probes_root, bin_dir, resume=None):
        cmd = [sys.executable, RUN_DDP, cells, "--device", self.device, "--campaign", probe_name,
               "--engine-build", label, "--jobs-per-session", "1", "--job-timeout", str(self.job_timeout)]
        cmd += (["--project", self.project] if self.project else []) + (["--bucket", self.bucket] if self.bucket else [])
        cmd += ["--endpoint", self.endpoint] if self.endpoint else []
        cmd += ["--resume", resume] if resume else []
        return {"BENCH_RAW_ROOT": probes_root, "BENCH_ANDROID_BIN_DIR": bin_dir}, cmd

    def plan(self, cells, probe_name, label, bin_dir, pending_so=None):
        """run_ddp.plan in process, no subprocess and no network; pending_so = the .so set of a
        build that does not exist yet ({name: (sha256, size)}): its engine files stand in."""
        import run_ddp
        ns = argparse.Namespace(engine_build=label, bin_dir=bin_dir, job_timeout=self.job_timeout, jobs_per_session=1,
                                bucket=(self.bucket or f"gs://{run_ddp.PROJECT_PLACEHOLDER}-devicerun").rstrip("/"),
                                project=self.project or run_ddp.PROJECT_PLACEHOLDER, dry_run=True)
        saved_env, saved_files = dict(os.environ), run_ddp.engine_files
        if pending_so is not None:
            def pending(_bin_dir, tag, _pins):
                names = list(TOOLS) + sorted(pending_so)
                return [{"kind": "engine", "name": n, "local": None,
                         "bytes": (pending_so.get(n) or (None, None))[1], "sha256": (pending_so.get(n) or ("pending", None))[0],
                         "device": f"{run_ddp.run_cell.DEV_DIR}/{n}",
                         "object": f"{run_ddp.INPUTS}/engines/litert-lm/{tag}/<sha256>/{n}"} for n in names]
            run_ddp.engine_files = pending
        try:
            return run_ddp.plan(cells, self.device, probe_name, ns)
        finally:
            run_ddp.engine_files = saved_files
            os.environ.clear()
            os.environ.update(saved_env)

    def check_row(self, cells, probe_name, label, bin_dir, pending_so):
        """Before any build: the row is one job of the route's plan, and its model is in the local
        HF cache as the Hub serves it now (else run_ddp.py would download it: a stop, not a step)."""
        try:
            # imported before the plan: huggingface_hub reads HF_HUB_OFFLINE once, at import, and the plan's
            # cache lookup sets it for the lookup
            from huggingface_hub import HfApi
        except ImportError:
            raise Stop("route", "huggingface_hub is not installed: run_ddp.py needs it for a billed run")
        p = self.plan(cells, probe_name, label, bin_dir, pending_so=pending_so)
        if len(p["jobs"]) != 1:
            raise Stop("usage", f"the route plans {len(p['jobs'])} jobs for the row (skips: "
                                f"{[r for _, r, _ in p['skips']]})")
        job = p["jobs"][0]
        model = next(f for f in job["push"] if f["kind"] == "model")
        if model.get("uncached") or not model.get("sha256"):
            raise Stop("route", f"{job['modelId']} {job['file']} is not in the local Hugging Face cache "
                                f"({model.get('uncached')}): run_ddp.py would download it")
        rev = job["cell"]["opts"].get("revision")
        if rev:
            # the row names a Hub commit: the file the route pushes must be that commit's
            try:
                from huggingface_hub import hf_hub_download
                import run_cell
                want = run_cell.sha256_file(os.path.realpath(
                    hf_hub_download(job["modelId"], job["file"], revision=rev, local_files_only=True)))
            except Exception as exc:  # noqa: BLE001
                raise Stop("route", f"{job['modelId']} {job['file']} at revision {rev}: not in the local Hugging Face "
                                    f"cache ({type(exc).__name__})")
            if want != model["sha256"]:
                raise Stop("usage", f"the row names revision {rev[:12]} (sha256 {want[:12]}), the route would push "
                                    f"{model['sha256'][:12]}: android/ddp/run_ddp.py does not take revision=")
        try:
            info = HfApi().model_info(job["modelId"], revision=rev, files_metadata=True)
            entry = next((f for f in info.siblings if f.rfilename == job["file"]), None)
            hub = getattr(entry.lfs, "sha256", None) if entry and entry.lfs else None
        except Exception as exc:  # noqa: BLE001 — no answer from the Hub is a stop too
            raise Stop("route", f"the Hub's metadata of {job['modelId']} {job['file']}: {type(exc).__name__}: {exc}")
        if hub and hub != model["sha256"]:
            raise Stop("route", f"the Hub serves {job['file']}{' at ' + rev[:12] if rev else ''} as sha256 {hub}, the "
                                f"local cache holds {model['sha256']}: run_ddp.py would download the new file")
        return job

    def cancel(self, target):
        """target: a session's name from a stored operation, which has $PROJECT in the place of the project's name."""
        import run_ddp
        target = target.replace(run_ddp.PROJECT_PLACEHOLDER, self.project or "")
        try:
            return run_ddp.rest("POST", f"{self.endpoint or 'https://devicerun.googleapis.com/v1alpha'}/{target}:cancel", {})
        except (Exception, SystemExit) as exc:  # noqa: BLE001 — no answer is no cancel, and is said
            return None, f"{type(exc).__name__}: {exc}"

    def over(self, ddp, since, resume):
        """What of this run_ddp.py, started at `since`, takes too long now: "uploads", "session", "files" or None. The limit
        of a session counts from its POST. One that is taken up may be a day old: the service is asked first whether it
        has ended, and the files of one that has are fetched whatever its age."""
        posted, asked = (os.path.getmtime(f) if os.path.isfile(f) else None
                         for f in (os.path.join(ddp, "operation-create-1.json"), os.path.join(ddp, "operation-1.json")))
        answer = None
        if asked and asked >= since:
            answer = load_answer(os.path.join(ddp, "operation-1.json")) or None     # None: it is being written
        if posted is None or (resume and answer is None):
            return ("uploads" if posted is None else "session") if time.time() - since > UPLOAD_LIMIT_S else None
        if answer and answer.get("done"):
            return "files" if time.time() - asked > UPLOAD_LIMIT_S else None
        return "session" if time.time() - posted > self.session_timeout else None

    def run(self, cells, probe_dir, probe_name, label, bin_dir, log_path):
        """-> {session, operation, result, seconds, created, error, timedOut, cancelled}. A session on record is paid for:
        it is taken up (--resume <operation>), never started again, whether run_ddp.py ended without it (once more,
        here) or the search was stopped while it ran (Bisect.take_up)."""
        probes_root = os.path.dirname(probe_dir)
        out = {"created": False, "timedOut": False}
        op_create = os.path.join(probe_dir, "ddp", "operation-create-1.json")
        for attempt in (1, 2):
            out.pop("error", None)
            resume = load_json(op_create).get("name") if os.path.isfile(op_create) else None
            if attempt == 2 and not resume:
                break
            env, cmd = self.command(cells, probe_name, label, probes_root, bin_dir, resume)
            full = {k: v for k, v in os.environ.items() if k not in ("CAMPAIGN", "HF_HUB_OFFLINE")}
            full.update(env)
            t0 = time.time()
            with open(log_path, "a") as fh:
                hold_log(fh)
                fh.write(nameless(f"$ {' '.join(f'{k}={v}' for k, v in env.items())} {shlex.join(cmd)}\n", self.project, self.bucket))
                fh.flush()
                proc = subprocess.Popen(cmd, env=full, stdout=fh, stderr=subprocess.STDOUT, cwd=ROOT)
                while proc.poll() is None:
                    time.sleep(POLL_S)
                    late = self.over(os.path.dirname(op_create), t0, resume)
                    if late:
                        proc.kill()
                        proc.wait()
                        out["timedOut"] = True
                        if late == "session":
                            target = (load_json(op_create).get("metadata") or {}).get("target")
                            status, body = self.cancel(target) if target else (None, "no target")
                            out["cancelled"] = status is not None and status < 400
                            out["why"] = ("session over --session-timeout: cancelled" if out["cancelled"] else
                                          f"session over --session-timeout, and the service did not take the cancel ({status}): it "
                                          "may run on and be paid for; the same command takes it up again")
                            fh.write(f"\nengine_bisect: session over {self.session_timeout} s: cancel {target} -> "
                                     f"{status} {json.dumps(body)[:400]}\n")
                        elif late == "files":
                            out["why"] = (f"the session ended and its files did not come within {UPLOAD_LIMIT_S} s: the same command "
                                          "fetches them")
                        else:
                            out["why"] = f"no session after {UPLOAD_LIMIT_S} s of uploads"
                        fh.write(f"\nengine_bisect: {out['why']}\n")
                rc = proc.returncode
            scrub_file(log_path, self.project, self.bucket)
            out["seconds"] = out.get("seconds", 0) + round(time.time() - t0)
            out["created"] = out["created"] or os.path.isfile(op_create)
            info = self.session_info(probe_dir)
            out.update({k: v for k, v in info.items() if v})
            if out["timedOut"]:
                return out
            # run_ddp.py writes the records, or FAILURES.txt for a job that left none, only once the session's files are here
            got = os.path.join(probe_dir, "app-path-android")
            fetched = rc == 0 or bool(glob.glob(os.path.join(got, "*.json"))) or os.path.isfile(os.path.join(got, "FAILURES.txt"))
            if info.get("finished") and fetched:
                out["exit"] = rc
                return out
            if not out["created"]:
                out["error"] = f"run_ddp.py exit {rc} before any session:\n{tail(log_path)}"
                return out
            out["error"] = (f"run_ddp.py exit {rc} " + ("and the session's files did not come" if info.get("finished") else
                                                        "with the session unfinished") + f" (attempt {attempt}):\n{tail(log_path)}")
        return out

    @staticmethod
    def session_info(probe_dir):
        """Session id, operation, result and times from the probe's ddp/ files."""
        ddp = os.path.join(probe_dir, "ddp")
        info = {}
        if os.path.isfile(os.path.join(ddp, "operation-create-1.json")):
            op = load_json(os.path.join(ddp, "operation-create-1.json"))
            info["operation"] = op.get("name")
            info["session"] = ((op.get("metadata") or {}).get("target") or "").rsplit("/", 1)[-1] or None
        sess = load_answer(os.path.join(ddp, "session-1.json"))
        if not (isinstance(sess, dict) and "sessionReport" in sess):
            op = load_answer(os.path.join(ddp, "operation-1.json"))
            sess = op.get("response") if op.get("done") else None
            if op.get("done") and op.get("error"):
                info["failed"], info["result"] = True, f"operation error {json.dumps(op['error'])[:200]}"
        if isinstance(sess, dict) and "sessionReport" in sess:
            rep = sess["sessionReport"]
            info["finished"] = True
            info["result"] = (rep.get("result") or {}).get("resultType")
            info["start"], info["end"] = rep.get("startTime"), rep.get("endTime")
            info["createTime"] = sess.get("createTime")
        return info


# ---------------------------------------------------------------- the run

def now_iso():
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def stamp():
    return time.strftime("%H:%M:%S")


def say(text):
    print(f"[{stamp()}] {text}", flush=True)


def label_of(sha):
    return f"main-{sha[:9]}"


class Bisect:
    def __init__(self, args, repo, rng, verdict, row, opts, row_src, route, builder, campaign_dir, bin_dir):
        self.args, self.repo, self.rng, self.verdict = args, repo, rng, verdict
        self.row, self.opts, self.row_src, self.route, self.builder = row, opts, row_src, route, builder
        self.dir, self.bin_dir = campaign_dir, bin_dir
        self.cells = os.path.join(campaign_dir, "row.cells")
        self.stem = os.path.basename(campaign_dir)
        self.stem = self.stem[:-len("-android")] if self.stem.endswith("-android") else self.stem
        self.state = None

    # -------------------------------------------- persistence
    def key(self):
        a = self.args
        return {"good": self.rng["good"], "bad": self.rng["bad"], "row": self.row, "verdict": a.verdict,
                "route": a.route, "runs": a.runs}

    def load(self):
        path = os.path.join(self.dir, "bisect.json")
        if not os.path.isfile(path):
            return None
        old = load_json(path)
        if old.get("key") != self.key():
            raise Stop("usage", f"{path} holds another bisect ({json.dumps(old.get('key'))}): give a new --campaign")
        return old

    def save(self):
        self.state["updated"] = now_iso()
        path = os.path.join(self.dir, "bisect.json")
        with open(path + ".part", "w") as fh:
            json.dump(self.state, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
        os.replace(path + ".part", path)    # a write that breaks off leaves the last whole one
        write_reports(self.state, self.dir)

    def fresh_state(self):
        rng, a = self.rng, self.args
        info = {s: dict(self.repo.commit(s), **workspace_refs(self.repo, s)) for s in (rng["good"], rng["bad"])}
        return {
            "tool": "scripts/engine_bisect.py", "schema": 1, "campaign": os.path.basename(self.dir),
            "key": self.key(), "started": now_iso(), "updated": None,
            "args": {"good": a.good, "bad": a.bad, "cells": os.path.relpath(os.path.abspath(a.cells), ROOT),
                     "row": a.row, "rowOptions": a.row_option, "verdict": a.verdict, "route": a.route, "runs": a.runs,
                     "maxSessions": a.max_sessions, "jobTimeout": a.job_timeout, "sessionTimeout": a.session_timeout},
            "row": self.row, "rowSource": self.row_src, "verdictRule": verdict_words(self.verdict),
            "note": read_text(a.note).strip() if a.note else None,
            "src": scrub_text(self.repo.path),
            "range": {"search": rng["search"], "count": rng["count"], "merges": rng["merges"],
                      "maxProbes": rng["maxProbes"], "firstParentOnly": True,
                      "old": rng["old"], "new": rng["new"],
                      "good": {k: info[rng["good"]].get(k) for k in ("sha", "date", "subject", "LITERT_REF")},
                      "bad": {k: info[rng["bad"]].get(k) for k in ("sha", "date", "subject", "LITERT_REF")}},
            "probes": [], "result": {"status": "running"}}

    # -------------------------------------------- probes
    def states(self):
        out = {}
        for p in self.state["probes"]:
            if p.get("verdict") and not p.get("superseded"):
                out[p["index"]] = to_state(self.rng, p["verdict"])
        return out

    def sessions_used(self):
        return sum(1 for p in self.state["probes"] if (p.get("session") or {}).get("created"))

    def run_probe(self, index, role):
        if self.sessions_used() >= self.args.max_sessions:
            raise Stop("sessions", f"{self.sessions_used()} sessions used (--max-sessions {self.args.max_sessions}) "
                                   "before a conclusion")
        sha = self.rng["commits"][index]
        c = self.repo.commit(sha)
        n = len(self.state["probes"]) + 1
        label = label_of(sha)
        name = f"{self.stem}-p{n:02d}-{sha[:9]}"
        pdir = os.path.join(self.dir, "probes", name)
        os.makedirs(pdir, exist_ok=True)
        refs = workspace_refs(self.repo, sha)
        sos = so_set(self.repo, sha)
        probe = {"n": n, "role": role, "index": index, "sha": sha, "date": c["date"], "subject": c["subject"],
                 "label": label, "dir": rel(pdir, self.dir), "litertRef": refs.get("LITERT_REF"),
                 "tensorflowRef": refs.get("TENSORFLOW_REF"),
                 "gpuSoSha256": (sos.get(GPU_SO) or (None,))[0], "started": now_iso()}
        self.state["probes"].append(probe)
        say(f"probe {n} {sha[:9]} ({role}, {index}/{self.rng['count']}) {c['date']} {c['subject'][:60]}")
        build = self.builder.build(sha, label, os.path.join(pdir, "build.log"))
        probe["build"] = {k: v for k, v in build.items() if k != "files"}
        probe["build"]["log"] = "build.log" if os.path.isfile(os.path.join(pdir, "build.log")) else None
        if build["result"] == "failed":
            probe.update(verdict="skip", reason=f"build failed (exit {build.get('exit')})", finished=now_iso())
            say(f"  build failed in {build['seconds']} s: skip ({probe['dir']}/build.log)")
            self.save()
            return probe
        files = build["files"]
        probe["files"] = files
        probe["gpuSoSha256Built"] = files.get(GPU_SO)
        say(f"  build {build['result']} in {build['seconds']} s, GPU .so {str(files.get(GPU_SO))[:12]}, "
            f"LITERT_REF {str(refs.get('LITERT_REF'))[:8]}")
        self.save()
        return self.measure(probe)

    def take_up(self):
        """After a stop in the middle of a probe: the session its run_ddp.py started is paid for. It counts among the
        sessions, and the probe is finished with it; the commit gets no second one. A session that was cancelled, or
        that the service ended in an error, has nothing to take up."""
        for p in [p for p in self.state["probes"] if not p.get("verdict") and not p.get("superseded")]:
            pdir, who = os.path.join(self.dir, p["dir"]), f"probe {p['n']} {p['sha'][:9]}"
            self.wait_for_former(os.path.join(pdir, "run.log"), who)
            info = DdpRoute.session_info(pdir)
            if not info.get("operation"):
                continue
            p["session"] = {**(p.get("session") or {}), "id": info.get("session"), "operation": info["operation"],
                            "result": info.get("result"), "created": True, "log": "run.log"}
            self.save()
            if p["session"].get("cancelled") or info.get("failed"):
                continue
            say(f"{who}: its session was started before the search stopped: taken up again, not started a second time")
            if self.builder.build(p["sha"], p["label"], os.path.join(pdir, "build.log"))["result"] == "failed":
                raise Stop("builds", f"{who}: its session is paid for, and the build it ran is not here and failed ({p['dir']}/build.log)")
            self.measure(p)

    def wait_for_former(self, log, who):
        """A search that was killed leaves its run_ddp.py at work, which starts the session or fetches it: wait until it ended."""
        t0, told = time.time(), False
        while os.path.isfile(log):
            with open(log, "a") as fh:
                if hold_log(fh):
                    return
            if not told:
                told = True
                say(f"{who}: the run_ddp.py of the search before is still at work ({rel(log, self.dir)}): waiting for it")
            if time.time() - t0 > UPLOAD_LIMIT_S + self.args.session_timeout:
                raise Stop("timeout", f"{who}: the run_ddp.py of the search before is still at work ({rel(log, self.dir)})")
            time.sleep(POLL_S)

    def measure(self, probe):
        """The built probe's session and its verdict; a session that was started before is taken up (DdpRoute.run)."""
        n, sha, label, files = probe["n"], probe["sha"], probe["label"], probe["files"]
        pdir = os.path.join(self.dir, probe["dir"])
        run = self.route.run(self.cells, pdir, os.path.basename(pdir), label, self.bin_dir, os.path.join(pdir, "run.log"))
        probe["session"] = {"id": run.get("session"), "operation": run.get("operation"), "result": run.get("result"),
                            "created": run.get("created"), "seconds": run.get("seconds"),
                            "start": run.get("start"), "end": run.get("end"), "log": "run.log",
                            **({"cancelled": run["cancelled"]} if "cancelled" in run else {})}
        if run.get("timedOut"):
            probe.update(verdict=None, reason=run["why"], finished=now_iso())
            self.save()
            raise Stop("timeout", f"probe {n} {sha[:9]}: {run['why']} ({probe['dir']}/run.log)")
        if run.get("error"):
            probe.update(verdict=None, reason="the route failed", finished=now_iso())
            self.save()
            raise Stop("route", f"probe {n} {sha[:9]}: {run['error']}")
        runs = probe_runs(pdir, files, self.opts.get("backend"), self.state.get("modelSha256"))
        probe["runs"] = [{"record": rel(r["record"], self.dir), "log": rel(r["log"], self.dir),
                          "exitCode": r["exitCode"], "engineVersion": r["engineVersion"], "model": r["model"],
                          "promptTokens": r["promptTokens"], "gpu": r["gpu"], "decode": r["decode"],
                          "firstEver": r["firstEver"], "problems": r["problems"]} for r in runs]
        probe["evidence"] = sorted({x for r in probe["runs"] for x in (r["record"], r["log"]) if x})
        v, reason, head = judge_text(runs, self.verdict["needle"])
        probe.update(verdict=v, reason=reason, answerHead=head)
        probe["finished"] = now_iso()
        sess = probe["session"]
        say(f"  session {sess.get('id')} {sess.get('result')} in {sess.get('seconds')} s: {probe['verdict']} — "
            f"{probe['reason']}" + (f" — \"{probe.get('answerHead', '')[:60]}\"" if probe.get("answerHead") else ""))
        self.save()
        return probe

    def run(self):
        rng = self.rng
        n = rng["count"]
        ends = [rng["bad"], rng["good"]]
        resumed = self.load()
        # before any build: a row the route would not run, or a model it would download, stops here; the
        # model's sha256 is what every probe's records must name
        with tempfile.TemporaryDirectory() as tmp:
            cells = os.path.join(tmp, "row.cells")
            with open(cells, "w") as fh:
                fh.write(self.row + "\n")
            job = self.route.check_row(cells, f"{self.stem}-p01-{ends[0][:9]}", label_of(ends[0]), self.bin_dir,
                                       so_set(self.repo, ends[0]))
        self.model_sha = next((f["sha256"] for f in job["push"] if f["kind"] == "model"), None) if job else None
        if resumed and resumed.get("modelSha256") and self.model_sha and resumed["modelSha256"] != self.model_sha:
            raise Stop("usage", f"the route now pushes model {self.model_sha[:12]}, the bisect began with "
                                f"{resumed['modelSha256'][:12]}: give a new --campaign")
        os.makedirs(self.dir, exist_ok=True)
        self.state = resumed or self.fresh_state()
        self.state["modelSha256"] = self.model_sha or self.state.get("modelSha256")
        if resumed:
            # a build that failed before is tried again (no device time); its probe line stays, superseded
            for p in self.state["probes"]:
                if p.get("verdict") == "skip" and (p.get("build") or {}).get("result") == "failed":
                    p["superseded"] = True
            if self.args.note:
                self.state["note"] = read_text(self.args.note).strip()
        self.state.pop("finished", None)
        self.state["result"] = {"status": "running"}
        with open(self.cells, "w") as fh:
            fh.write(f"# scripts/engine_bisect.py: the row of {self.row_src}, runs={self.args.runs} for every probe\n"
                     f"{self.row}\n")
        gi = os.path.join(self.dir, ".gitignore")
        if not os.path.isfile(gi):
            with open(gi, "w") as fh:
                fh.write("# scripts/engine_bisect.py: on disk, out of git: the logcats as pulled before\n"
                         "# android/ddp/scrub.py (each probe's ddp-raw/) and each execution's whole-unit logcat\n"
                         "**/ddp-raw/\n**/execution-*/logcat.txt\n")
        self.save()
        failures = 0
        try:
            if resumed:
                self.take_up()
            for sha in ends:
                index = rng["commits"].index(sha)
                want = "bad" if sha == rng["bad"] else "good"
                done = [p for p in self.state["probes"] if p["index"] == index and p.get("verdict")
                        and not p.get("superseded")]
                p = done[-1] if done else self.run_probe(index, "endpoint")
                if p["verdict"] != want:
                    raise Stop("endpoint", f"the {want} ref {sha[:9]} gave {p['verdict']}: {p['reason']}")
            while True:
                step, value = next_step(n, self.states())
                if step != "probe":
                    break
                p = self.run_probe(value, "bisect")
                failures = failures + 1 if (p.get("build") or {}).get("result") == "failed" else 0
                if failures >= MAX_BUILD_FAILURES:
                    raise Stop("builds", f"{failures} builds in a row failed (the last: {p['dir']}/build.log)")
            self.conclude(step, value)
            return EXIT[step]
        except Stop as stop:
            self.state["result"].update(status="stopped", exit=EXIT[stop.key], stop=stop.key, reason=stop.reason)
            self.finish()
            raise

    def conclude(self, step, value):
        rng, commits, repo = self.rng, self.rng["commits"], self.repo
        res = self.state["result"]
        res.update(status=step, exit=EXIT[step])
        if step == "found":
            first, before = commits[value], commits[value - 1]
            side = "Good" if rng["search"] == "first-good" else "Bad"
            other = "Bad" if side == "Good" else "Good"
            res[f"first{side}"] = dict(repo.commit(first), index=value)
            res[f"last{other}"] = dict(repo.commit(before), index=value - 1)
            for d in (res[f"first{side}"], res[f"last{other}"]):
                d.pop("tree", None)
                d.pop("parents", None)
            res["change"] = change_of(repo, before, first)
        else:
            res["candidates"] = [dict(sha=commits[i], index=i, date=repo.commit(commits[i])["date"],
                                      subject=repo.commit(commits[i])["subject"]) for i in value]
        self.finish()

    def finish(self):
        st = self.state
        st["finished"] = now_iso()
        t0 = datetime.datetime.fromisoformat(st["started"])
        t1 = datetime.datetime.fromisoformat(st["finished"])
        st["result"].update(sessions=self.sessions_used(),
                            builds=sum(1 for p in st["probes"] if (p.get("build") or {}).get("result") == "built"),
                            buildSeconds=sum((p.get("build") or {}).get("seconds") or 0 for p in st["probes"]),
                            sessionSeconds=sum((p.get("session") or {}).get("seconds") or 0 for p in st["probes"]),
                            totalSeconds=round((t1 - t0).total_seconds()))
        self.save()


def change_of(repo, before, first):
    """What the boundary commit changes: the WORKSPACE refs, the android .so set, the other paths."""
    wa, wb = workspace_refs(repo, before), workspace_refs(repo, first)
    sa, sb = so_set(repo, before), so_set(repo, first)
    paths = repo.changed_paths(before, first)
    return {"workspace": {k: [wa.get(k), wb.get(k)] for k in sorted(set(wa) | set(wb)) if wa.get(k) != wb.get(k)},
            "androidSo": [{"file": f, "old": (sa.get(f) or (None,))[0], "new": (sb.get(f) or (None,))[0]}
                          for f in sorted(set(sa) | set(sb)) if sa.get(f) != sb.get(f)],
            "paths": len(paths), "pathsOutsidePrebuilt": [p for p in paths if not p.startswith("prebuilt/")]}


# ---------------------------------------------------------------- reports

def fmt_s(seconds):
    seconds = int(seconds or 0)
    h, m = divmod(seconds // 60, 60)
    return f"{h} h {m:02d} min" if h else f"{m} min {seconds % 60:02d} s"


def sha12(s):
    return (s or "")[:12] + ("…" if s and len(s) > 12 else "")


def device_of(state, base):
    """(model, os, build, ddp id, soc) from the first record of the probes."""
    for p in state["probes"]:
        for r in p.get("runs") or []:
            try:
                rec = load_json(os.path.join(base, r["record"]))
            except (OSError, ValueError, TypeError):
                continue
            dev = rec.get("device") or {}
            ddp = dev.get("ddp") or {}
            fp = ddp.get("buildFingerprint") or ""
            build = fp.split("/")[3] if fp.count("/") >= 4 else ""
            return {"model": dev.get("modelIdentifier"), "os": dev.get("systemVersion"), "soc": dev.get("soc"),
                    "build": build, "ddp": ddp.get("deviceId"), "fingerprint": fp,
                    "command": (rec.get("conditions") or {}).get("engineCommand"),
                    "modelId": (rec.get("model") or {}).get("id"), "modelSha": (rec.get("model") or {}).get("sha256")}
    return {}


def probe_table(state):
    head = ("| # | role | commit | date | subject | LITERT_REF | GPU accelerator sha256 | build | session | "
            "prompt tokens | verdict | answer (first 80 characters) / number | evidence |")
    lines = [head, "|" + "---|" * 13]
    for p in state["probes"]:
        sess = p.get("session") or {}
        b = p.get("build") or {}
        # the answer of a judged text probe; the reason of a skip and the number of a speed probe
        ans = p.get("answerHead") if p.get("verdict") in ("good", "bad") and p.get("answerHead") else p.get("reason")
        ev = ", ".join(f"`{e}`" for e in (p.get("evidence") or [])[:2]) or f"`{p['dir']}/`"
        prompt = ", ".join(str(r.get("promptTokens")) for r in p.get("runs") or [])
        build = f"{b.get('result', '')} {fmt_s(b.get('seconds')) if b.get('result') == 'built' else ''}".strip()
        if b.get("staleRemoved"):
            build += f", after removing {len(b['staleRemoved'])} stale generated file(s)"
        verdict = f"**{p.get('verdict') or '—'}**" + (" (superseded: built again on resume)" if p.get("superseded") else "")
        lines.append(f"| {p['n']} | {p['role']} | `{p['sha'][:9]}` | {p['date']} | {p['subject'][:70].replace('|', '/')} | "
                     f"`{(p.get('litertRef') or '')[:8]}` | `{sha12(p.get('gpuSoSha256Built') or p.get('gpuSoSha256'))}` | "
                     f"{build} | {sess.get('id') or ''} {sess.get('result') or ''} | {prompt} | {verdict} | "
                     f"{(ans or '').replace('|', '/')} | {ev} |")
    return "\n".join(lines)


def write_reports(state, base):
    with open(os.path.join(base, "BISECT.md"), "w") as fh:
        fh.write(bisect_md(state, base))
    if state["result"].get("status") == "found":
        for lang in ("en", "ja"):
            with open(os.path.join(base, f"ISSUE.{lang}.md"), "w") as fh:
                fh.write(issue_md(state, base, lang))


def result_line(state):
    res, rng = state["result"], state["range"]
    status = res.get("status")
    if status == "found":
        side = "first good" if rng["search"] == "first-good" else "first bad"
        f = res.get("firstGood") or res.get("firstBad")
        l = res.get("lastBad") or res.get("lastGood")
        return (f"**{side} commit: `{f['sha']}`** ({f['date']}, \"{f['subject']}\"); its parent `{l['sha'][:9]}` "
                f"is {'bad' if side == 'first good' else 'good'}.")
    if status == "inconclusive":
        return ("**inconclusive**: the boundary lies among " + ", ".join(f"`{c['sha'][:9]}`" for c in res["candidates"])
                + " (skipped commits and the first judged one after them).")
    if status == "stopped":
        return f"**stopped** (exit {res.get('exit')}, {res.get('stop')}): {res.get('reason')}"
    return "**running**"


def bisect_md(state, base):
    rng, res, a = state["range"], state["result"], state["args"]
    dev = device_of(state, base)
    search = ("the first good commit: the bad build is the older one (a fix)" if rng["search"] == "first-good"
              else "the first bad commit: the good build is the older one (a regression)")
    lines = [f"# Engine bisect `{state['campaign']}`", "",
             result_line(state), "",
             f"Row `{state['row']}` ({state['rowSource']}) on `{a['route']}`"
             + (f" ({dev.get('model')}, Android {dev.get('os')}, {dev.get('build')})" if dev else "")
             + f"; {res.get('sessions', 0)} sessions, {len(state['probes'])} probes, "
             f"total {fmt_s(res.get('totalSeconds'))} (builds {fmt_s(res.get('buildSeconds'))}, sessions "
             f"{fmt_s(res.get('sessionSeconds'))}). Generated by `scripts/engine_bisect.py` from `bisect.json`.", "",
             "## Range", "",
             f"- good: `{rng['good']['sha']}` ({rng['good']['date']}, \"{rng['good']['subject']}\"), "
             f"LITERT_REF `{(rng['good'].get('LITERT_REF') or '')[:8]}`",
             f"- bad: `{rng['bad']['sha']}` ({rng['bad']['date']}, \"{rng['bad']['subject']}\"), "
             f"LITERT_REF `{(rng['bad'].get('LITERT_REF') or '')[:8]}`",
             f"- searched: {search}; {rng['count']} commits after the old ref up to the new one on the first-parent "
             f"line ({rng['merges']} merges), so at most {rng['maxProbes']} judged probes after the two endpoints, "
             "plus one per skipped commit.", "",
             *(["## Note", "", state["note"], ""] if state.get("note") else []),
             "## Procedure", "",
             f"1. The two endpoints first, each must give its own verdict; then the median of the commits still "
             "between the last old-side and the first new-side verdict, skipped commits left out (git bisect's "
             "choice with skips).",
             f"2. Build: `LITERTLM_REF=<sha> LITERTLM_LOCAL_CHECKOUT=1 LITERTLM_SRC=<clone> "
             f"android/scripts/build_litert_lm_main.sh` in one clone (`{state['src']}`): `android/bin/main-<sha9>/` "
             "= both tools and the commit's own `prebuilt/android_arm64/*.so` (Git LFS), registered in "
             "`android/engine-pins.json`. A failed build is a skip.",
             f"3. Run: the row with runs={a['runs']} as one session on `{a['route']}`"
             + (" (`android/ddp/run_ddp.py --engine-build main-<sha9>`, each probe's dir its campaign dir)"
                if a["route"].startswith("ddp:") else "") + ".",
             f"4. Verdict, {state['verdictRule']}. Every run must exit 0 with the build's own engine on the unit "
             "(every file of the build's `SHA256SUMS` as the unit read it, `provenance.txt`; without that file the "
             "record's witness), the row's model file (`model.sha256`) and, on a GPU row, the GPU accelerator "
             "registered with every partition on the delegate; otherwise the probe is a skip.", "",
             "## Probes", "", probe_table(state), ""]
    if res.get("status") == "found":
        ch = res.get("change") or {}
        f = res.get("firstGood") or res.get("firstBad")
        lines += ["## Result", "", result_line(state), "",
                  f"What `{f['sha'][:9]}` changes against its parent ({ch.get('paths')} paths):"]
        for k, (x, y) in (ch.get("workspace") or {}).items():
            lines.append(f"- `WORKSPACE` {k} `{(x or '')[:8]}` → `{(y or '')[:8]}`")
        for s in ch.get("androidSo") or []:
            lines.append(f"- `prebuilt/android_arm64/{s['file']}` `{sha12(s['old'])}` → `{sha12(s['new'])}`")
        out = ch.get("pathsOutsidePrebuilt") or []
        lines.append(f"- outside `prebuilt/`: {', '.join(f'`{p}`' for p in out[:12]) or 'nothing'}"
                     + (f" and {len(out) - 12} more" if len(out) > 12 else ""))
        lines.append("")
    lines += ["## Limits", "",
              "- A probe is a self-consistent build: the binary and the `.so` set of the same commit. When the boundary "
              "commit moves both the LiteRT the runtime builds against and the prebuilt accelerator, the two cannot be "
              "separated from outside: a runtime built at one LiteRT with the accelerator `.so` of another does not "
              "load the accelerator in either direction, and the accelerator's source (ML Drift) is not in the OSS "
              "tree (`results/raw/2026-09-17-rope-composite-accel-swap-s26-android/NOTES.md`).",
              "- First-parent line only: a merge is one probe.",
              "- One unit per session: the route's device id is a pool, so probes may run on different physical "
              "units (each record names its unit).",
              "- The model file is the one the route pushes at run time (each record's `model.sha256`).",
              "- The verdict reads one substring of the answer.", "",
              "## Files", "",
              "- `bisect.json`: the machine-readable form of this page (range, probes, result).",
              "- `row.cells`: the row every probe ran.",
              "- `probes/<probe>/`: `build.log` (home dir as `~`), `run.log`, the route's `ddp/` and "
              "`app-path-android/` (records and raw logs).",
              "- `ISSUE.en.md`, `ISSUE.ja.md`: issue drafts (written when the boundary is found; not posted).", ""]
    return "\n".join(lines)


def issue_md(state, base, lang):
    rng, res, a = state["range"], state["result"], state["args"]
    dev = device_of(state, base)
    f = res.get("firstGood") or res.get("firstBad")
    l = res.get("lastBad") or res.get("lastGood")
    ch = res.get("change") or {}
    fix = rng["search"] == "first-good"
    kind = state["args"]["verdict"]
    needle = TEXT_SPEC.fullmatch(kind).group(1).strip() if kind.startswith("text:") else None
    rowp = state["row"].split()
    model_id, task = rowp[2], rowp[3]
    opts = dict(p.partition("=")[::2] for p in rowp[4:])
    backend, mfile, rev = opts.get("backend", "cpu"), opts.get("file", ""), opts.get("revision")
    devname = (f"{dev.get('model')} (SoC {dev.get('soc')}), Android {dev.get('os')}, build {dev.get('build')}"
               + (f"; Developer Device Platform lab unit, catalog id {dev.get('ddp')}" if dev.get("ddp") else "")
               if dev else a["route"])
    so_lines = [f"`{s['file']}` `{sha12(s['old'])}` → `{sha12(s['new'])}`" for s in ch.get("androidSo") or []]
    ws = [f"{k} `{(x or '')[:8]}` → `{(y or '')[:8]}`" for k, (x, y) in (ch.get("workspace") or {}).items()]
    probes = []
    for p in state["probes"]:
        if not p.get("verdict") or p.get("superseded"):
            continue
        shown = p.get("answerHead") if needle else p.get("reason")
        probes.append(f"| `{p['sha'][:9]}` | {p['date']} | `{(p.get('litertRef') or '')[:8]}` | "
                      f"`{sha12(p.get('gpuSoSha256Built') or p.get('gpuSoSha256'))}` | {(shown or '').replace('|', '/')} | "
                      f"{p['verdict']} |")
    camp = os.path.relpath(base, ROOT) if os.path.abspath(base).startswith(ROOT + os.sep) else state["campaign"]
    ev = [f"`{camp}/bisect.json`", f"`{camp}/BISECT.md`"] + [
        f"`{camp}/{e}`" for p in state["probes"] if p["sha"] in (f["sha"], l["sha"]) for e in (p.get("evidence") or [])
        if e.endswith(".log")]
    build_cmd = f"LITERTLM_REF={f['sha']} android/scripts/build_litert_lm_main.sh"
    run_cmd = (f"BENCH_ANDROID_BIN_DIR=android/bin ./bench matrix {camp}/row.cells --ddp {a['route'][4:]} "
               f"--engine-build main-{f['sha'][:9]}" if a["route"].startswith("ddp:") else "")
    if lang == "en":
        if needle:
            title = (f"{backend.upper()} backend, {model_id.split('/')[-1]} on {dev.get('model') or a['route']}: the answer "
                     f"{'contains' if fix else 'loses'} \"{needle}\" from {f['sha'][:9]} on ({f['subject'][:60]})")
            what = (f"LiteRT-LM built from source at `{rng['bad']['sha'][:9]}` gives a {backend.upper()} answer to the "
                    f"`{task}` prompt that does not contain \"{needle}\"; built at `{rng['good']['sha'][:9]}` it does.")
        else:
            title = (f"{backend.upper()} backend, {model_id.split('/')[-1]} on {dev.get('model') or a['route']}: "
                     f"{kind[6:]} from {f['sha'][:9]} on ({f['subject'][:60]})")
            what = (f"LiteRT-LM built at `{rng['bad']['sha'][:9]}` is slower than at `{rng['good']['sha'][:9]}` "
                    f"by the rule `{kind}`.")
        lines = [f"# {title}", "", "## Summary", "", what,
                 f"Bisecting the {rng['count']} commits between them (first-parent line) gives "
                 f"`{f['sha']}` ({f['date']}, \"{f['subject']}\") as the first {'good' if fix else 'bad'} commit; its "
                 f"parent `{l['sha']}` ({l['date']}, \"{l['subject']}\") is still {'bad' if fix else 'good'}.", "",
                 "## The boundary commit", ""]
        lines += [f"- WORKSPACE: {w}" for w in ws] or ["- WORKSPACE: unchanged"]
        lines += [f"- prebuilt/android_arm64: {len(so_lines)} file(s) replaced: " + "; ".join(so_lines)] if so_lines else \
                 ["- prebuilt/android_arm64: unchanged"]
        out = ch.get("pathsOutsidePrebuilt") or []
        lines += [f"- other paths: {', '.join(f'`{p}`' for p in out[:12]) or 'none'}", ""]
        if ws and so_lines:
            lines += ["The commit moves both the LiteRT revision the runtime builds against and the prebuilt GPU "
                      "accelerator. Each probe ran a commit's own binary with that commit's own `.so` set, so this "
                      "bisect does not tell the two apart.", ""]
        lines += ["## Device and engine", "", "| | |", "|---|---|", f"| device | {devname} |",
                  f"| model | `{model_id}`, `{mfile}`" + (f" at Hub revision `{rev[:12]}`" if rev else "")
                  + (f" (sha256 `{sha12(dev.get('modelSha'))}`)" if dev.get("modelSha") else "") + " |",
                  f"| command | `{dev.get('command') or ''}` |",
                  "| engine | `litert_lm_main` built from source at each commit for android_arm64 "
                  "(bazelisk, the checkout's `.bazelversion`; Android NDK), run with that commit's "
                  "`prebuilt/android_arm64/*.so` |", "",
                  "## Probes", "", "| commit | date | LITERT_REF | GPU accelerator sha256 | "
                  + ("answer (first 80 characters)" if needle else "number") + " | verdict |", "|---|---|---|---|---|---|"]
        lines += probes + ["", "## Reproduce", "", "With the harness repo (john-rocky/edge-llm-bench):", "", "```bash",
                           build_cmd, run_cmd, "```", "", "## Evidence", ""] + [f"- {e}" for e in ev] + [""]
    else:
        if needle:
            title = (f"{backend.upper()} バックエンド、{model_id.split('/')[-1]}、{dev.get('model') or a['route']}: "
                     f"{f['sha'][:9]} 以降、答えに \"{needle}\" が{'入る' if fix else '入らない'}({f['subject'][:60]})")
            what = (f"`{rng['bad']['sha'][:9]}` でソースからビルドした LiteRT-LM は、`{task}` のプロンプトへの "
                    f"{backend.upper()} の答えに \"{needle}\" を含みません。`{rng['good']['sha'][:9]}` でビルドすると含みます。")
        else:
            title = (f"{backend.upper()} バックエンド、{model_id.split('/')[-1]}、{dev.get('model') or a['route']}: "
                     f"{f['sha'][:9]} 以降 {kind[6:]}({f['subject'][:60]})")
            what = f"`{rng['bad']['sha'][:9]}` のビルドは `{rng['good']['sha'][:9]}` より遅い(規則 `{kind}`)。"
        lines = [f"# {title}", "", "## 要約", "", what,
                 f"その間の {rng['count']} コミット(first-parent の線)を二分探索すると、最初の"
                 f"{'良い' if fix else '悪い'}コミットは `{f['sha']}`({f['date']}、\"{f['subject']}\")で、"
                 f"親の `{l['sha']}`({l['date']}、\"{l['subject']}\")はまだ{'悪い' if fix else '良い'}側です。", "",
                 "## 境界のコミット", ""]
        lines += [f"- WORKSPACE: {w}" for w in ws] or ["- WORKSPACE: 変更なし"]
        lines += [f"- prebuilt/android_arm64: {len(so_lines)} ファイルの差し替え: " + "; ".join(so_lines)] if so_lines else \
                 ["- prebuilt/android_arm64: 変更なし"]
        out = ch.get("pathsOutsidePrebuilt") or []
        lines += [f"- その他のパス: {', '.join(f'`{p}`' for p in out[:12]) or 'なし'}", ""]
        if ws and so_lines:
            lines += ["このコミットは、ランタイムがビルド時に使う LiteRT の版と、同梱の GPU アクセラレータの両方を動かします。"
                      "各プローブはそのコミットのバイナリとそのコミットの `.so` 一式を組で動かしたので、この二分探索では二つを分けられません。", ""]
        lines += ["## 端末とエンジン", "", "| | |", "|---|---|", f"| 端末 | {devname} |",
                  f"| モデル | `{model_id}`、`{mfile}`" + (f"、Hub の revision `{rev[:12]}`" if rev else "")
                  + (f"(sha256 `{sha12(dev.get('modelSha'))}`)" if dev.get("modelSha") else "") + " |",
                  f"| コマンド | `{dev.get('command') or ''}` |",
                  "| エンジン | 各コミットで android_arm64 向けにソースからビルドした `litert_lm_main`(bazelisk、"
                  "チェックアウトの `.bazelversion`、Android NDK)と、そのコミットの `prebuilt/android_arm64/*.so` |", "",
                  "## プローブ", "", "| コミット | 日付 | LITERT_REF | GPU アクセラレータ sha256 | "
                  + ("答え(先頭 80 文字)" if needle else "数値") + " | 判定 |", "|---|---|---|---|---|---|"]
        lines += probes + ["", "## 再現", "", "ハーネスの repo(john-rocky/edge-llm-bench)で:", "", "```bash",
                           build_cmd, run_cmd, "```", "", "## 証拠", ""] + [f"- {e}" for e in ev] + [""]
    return "\n".join(lines)


# ---------------------------------------------------------------- dry run

def dry_run(args, repo, rng, verdict, row, row_src, route, builder, campaign_dir, bin_dir):
    """The plan: no subprocess, no network, nothing written (the plan's cells file is a temp file)."""
    order = [rng["bad"], rng["good"]]
    _, first = next_step(rng["count"], {0: "old", rng["count"]: "new"})
    side = "first good" if rng["search"] == "first-good" else "first bad"
    print(f"range: good {rng['good'][:9]} / bad {rng['bad'][:9]}: the {'bad' if rng['search'] == 'first-good' else 'good'}"
          f" build is the older, so the search is for the {side} commit")
    print(f"commits: {rng['count']} after {rng['old'][:9]} up to {rng['new'][:9]} on the first-parent line "
          f"({rng['merges']} merges); judged probes <= ceil(log2 {rng['count']}) = {rng['maxProbes']} after 2 endpoint "
          f"probes (+1 per skip): sessions <= {rng['maxProbes'] + 2} (--max-sessions {args.max_sessions})")
    print(f"verdict: {verdict_words(verdict)}")
    print(f"row: {row}  ({row_src})")
    print(f"campaign dir: {scrub_text(campaign_dir)}")
    stem = os.path.basename(campaign_dir)
    stem = stem[:-len('-android')] if stem.endswith('-android') else stem
    steps = [(order[0], "endpoint"), (order[1], "endpoint"), (rng["commits"][first], "bisect")]
    plan_p = None
    for n, (sha, role) in enumerate(steps, 1):
        c = repo.commit(sha)
        refs = workspace_refs(repo, sha)
        sos = so_set(repo, sha)
        label = label_of(sha)
        name = f"{stem}-p{n:02d}-{sha[:9]}"
        env, cmd = builder.command(sha)
        renv, rcmd = route.command(os.path.join(campaign_dir, "row.cells"), name, label,
                                   os.path.join(campaign_dir, "probes"), bin_dir)
        idx = rng["commits"].index(sha)
        print(f"\nprobe {n} ({role}, commit {idx} of {rng['count']}): {sha} {c['date']} \"{c['subject']}\"")
        print(f"  label {label}, LITERT_REF {refs.get('LITERT_REF')}, GPU accelerator sha256 (LFS pointer) "
              f"{(sos.get(GPU_SO) or ('none',))[0]}")
        reuse = os.path.isfile(os.path.join(bin_dir, label, "SHA256SUMS"))
        print(f"  build{' (reused if its files match the pins entry)' if reuse else ''}: "
              + scrub_text(" ".join(f"{k}={v}" for k, v in env.items()) + " " + " ".join(cmd)))
        print("  run: " + scrub_text(" ".join(f"{k}={v}" for k, v in renv.items()) + " " + shlex.join(rcmd)))
        if plan_p is None:
            with tempfile.TemporaryDirectory() as tmp:
                cells = os.path.join(tmp, "row.cells")
                with open(cells, "w") as fh:
                    fh.write(row + "\n")
                pending = None if reuse else sos
                plan_p = route.plan(cells, name, label, bin_dir, pending_so=pending)
            if len(plan_p["jobs"]) != 1:
                raise Stop("usage", f"the route plans {len(plan_p['jobs'])} jobs for the row (skips: "
                                    f"{[r for _, r, _ in plan_p['skips']]})")
            j = plan_p["jobs"][0]
            print(f"  route plan (run_ddp.plan in process): 1 job '{j['displayName']}' in session "
                  f"'{plan_p['sessions'][0]['displayName']}', runs={j['runs']}, executionTimeout {j['executionTimeout']} s, "
                  f"per-run timeout {j['perRunTimeout']} s, estimate {j['estimate']['jobSeconds']} s ({j['estimate']['basis']})")
            for f in j["push"]:
                print(f"    push {f['kind']:<6} {f['device']}  {f['bytes'] if f['bytes'] is not None else '?'} bytes  "
                      f"sha256 {f['sha256'] or f.get('uncached') or '?'}")
            if j.get("modelRevision"):
                print(f"    model at Hub revision {j['modelRevision']}")
            print(f"    command: {j['command']}")
    print(f"\n--max-sessions {args.max_sessions}, --session-timeout {args.session_timeout} s, --job-timeout "
          f"{args.job_timeout} s; nothing built, run or written (dry run)")
    return 0


# ---------------------------------------------------------------- main

def parse_args(argv):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("target", nargs="?", metavar="ALERT",
                    help="an id of logs/dashboard-job/bisect-requests.json, <cells file>:<line>, or the changes.json[:N] of ./bench digest, a path or its gs:// address")
    ap.add_argument("--good", help="the good version (v0.18.0), or its ref in the clone (sha, tag, branch)")
    ap.add_argument("--bad", help="the bad version or ref")
    ap.add_argument("--cells", help="a cells file")
    ap.add_argument("--row", help="the row: its 1-based line number, or a substring one row holds")
    ap.add_argument("--verdict", help="text:contains=<words> | speed:decode<=-<pct>%%")
    ap.add_argument("--route", help="ddp:<DDP device id> | adb:<key of ops/dashboard-v1/schedule.json> (speed only)")
    ap.add_argument("--runs", type=int, help="text: runs per probe (default 1)")
    ap.add_argument("--row-option", action="append", default=[], metavar="KEY=VALUE",
                    help="set one option of the row for every probe, e.g. revision=<Hub commit> (repeatable)")
    ap.add_argument("--note", metavar="FILE",
                    help="a markdown paragraph on the row or the range, kept in bisect.json and shown in BISECT.md")
    ap.add_argument("--dry-run", action="store_true", help="print the plan; nothing measured, built, billed or "
                    "written (a slower speed: public source files are read to name the commits)")
    ap.add_argument("--max-sessions", type=int, default=10, help="route sessions at most (default 10)")
    ap.add_argument("--campaign", help="campaign dir name under results/raw (default <date>-bisect-<route id>-android)")
    ap.add_argument("--src", default=DEFAULT_SRC, help="the LiteRT-LM clone the probes build in (default %(default)s)")
    ap.add_argument("--job-timeout", type=int, default=3600, help="ddp: run_ddp.py --job-timeout, s (default 3600)")
    ap.add_argument("--session-timeout", type=int, default=2700,
                    help="ddp: a session not done this long after its POST is cancelled, s (default 2700)")
    ap.add_argument("--project", help="ddp: the Cloud project that pays (default: $BENCH_CLOUD_PROJECT)")
    ap.add_argument("--bucket", help="ddp: gs://<bucket> (default: $BENCH_CLOUD_BUCKET, else gs://<project>-devicerun)")
    ap.add_argument("--endpoint", help=argparse.SUPPRESS)
    sp = ap.add_argument_group("a slower speed")
    sp.add_argument("--metric", choices=("prefill", "decode"), help="prompt or reply speed (default: the alert's)")
    sp.add_argument("--pass", dest="nth", type=int, default=1, metavar="N", help="which pass of a launch counts (default 1)")
    sp.add_argument("--operator", help="the operator that got slower, as a profile names it: commits that touch it are tried first")
    sp.add_argument("--requests", default=os.path.join(ROOT, "logs", "dashboard-job", "bisect-requests.json"),
                    help="the alerts' file (default %(default)s)")
    sp.add_argument("--clone", action="append", default=[], metavar="NAME=DIR",
                    help="a full-history clone: litert_lm (default: --src), XNNPACK, litert")
    sp.add_argument("--build-host", help="the Linux machine of the search builds, an ssh name; 'local' = this one")
    sp.add_argument("--build-work", help="its folder for sources, bazel's output and the builds")
    sp.add_argument("--build-ndk", help="its Android NDK folder")
    sp.add_argument("--jobs", type=int, help="bazel --jobs there")
    sp.add_argument("--max-builds", type=int, default=16, help="builds at most (default 16)")
    sp.add_argument("--max-dollars", type=float, metavar="N", help="ddp: the whole search stops before a session that could take its cost past "
                    "this, at Google's list price (default 20); whether it may cost more is a person's decision")
    sp.add_argument("--turns", type=int, default=2, help="rounds of a session, two launches of each build a round (default 2)")
    sp.add_argument("--release-by", help="adb: 'HH:MM' or none, in place of the phone's release_by")
    sp.add_argument("--go", action="store_true", help="a person's word: builds and billed sessions may start although "
                    "scripts/changed.py has not called the change yet")
    sp.add_argument("--replay", action="append", default=[], metavar="DIR", help="answer from records on disk only (repeatable)")
    sp.add_argument("--names", metavar="FILE", help="replay: JSON {name in the records: build label or {label, note}}")
    args = ap.parse_args(argv)
    return args


# ---------------------------------------------------------------- a slower speed

METRICS = digest_falls.METRICS


def changes_file(path):
    """What a changes.json holds, None when there is none: a file of this disk, or gs://..., the one that a run left in a bucket."""
    if not path.startswith("gs://"):
        return load_json(path) if os.path.isfile(path) else None
    import run_ddp
    try:
        return json.loads(run_ddp.gcloud(["storage", "cat", path]).stdout)
    except ValueError:
        return None
    except (SystemExit, FileNotFoundError) as exc:
        raise Stop("usage", f"{path} cannot be read: {exc}")


def listed_fall(path, number):
    """(row text, where it stands, the change) of one fall in the changes.json of ./bench digest: the Nth it lists, or the only
    one."""
    from engine_bisect_lib import builds
    data = changes_file(path)
    if not isinstance(data, dict) or data.get("schema") != "bench-changes.v1":
        raise Stop("usage", f"{path}: not a changes.json of ./bench digest")
    falls = digest_falls.falls(data)
    listed = [f"  {n}. {c['model']}, {c['task']}, {METRICS[c['metric']]}, {c['device_name']} {c['processor']}, {c['before']['version']} -> "
              f"{c['now']['version']}: {-c['change_pct']:.1f} % " + ("slower" if c["decided"] else "lower, not decided yet")
              + (f" ({c['cell'].get('list')}:{c['cell'].get('line')})" if (c.get("cell") or {}).get("row") else " (its row is not named)")
              for n, c in enumerate(falls, 1)]
    memory = sum(c.get("runtime") == "LiteRT-LM" and c.get("metric") == "mem_peak_mb" and c.get("worse") is True for kind in ("cells", "still", "open")
                 for c in data.get(kind, ()))
    left_out = (f"\nNot listed: LiteRT-LM needed more memory in {memory} row{'' if memory == 1 else 's'}. A search goes by speed; ./bench memory <record> "
                "shows where the memory of one run went" if memory else "")
    if not falls:
        raise Stop("usage", f"{path}: no prompt or reply speed of LiteRT-LM fell{left_out}")
    if number is None and len(falls) > 1 or number is not None and not 1 <= number <= len(falls):
        raise Stop("usage", f"{path} lists {len(falls)} falls of LiteRT-LM; name one, {path}:<number>:\n" + "\n".join(listed) + left_out)
    c = falls[(number or 1) - 1]
    cell = c.get("cell") or {}
    if why := digest_falls.refusal(c, path):
        raise Stop("usage", why + ("" if cell.get("row") else "\n" + listed[(number or 1) - 1]))
    row = cell["row"].split("#", 1)[0].strip()

    def side(p):
        """The label of the published build: the recorded name when it is one, else the version shown (a recorded commit)."""
        return p["engine"] if builds.LABEL.match(p.get("engine") or "") else p["version"]
    return row, f"{cell.get('list')}:{cell.get('line')}", {"id": f"{os.path.basename(path)}:{number or 1}", "good": side(c["before"]),
                                                          "bad": side(c["now"]), "metric": c["metric"], "pct": c["change_pct"], "decided": c["decided"]}

def alert_of(args):
    """(row text, where it stands, the request or None) of the walk's target."""
    if args.target and re.fullmatch(r".+\.cells:\d+", args.target):
        args.cells, _, args.row = args.target.rpartition(":")
    elif args.target and (m := re.fullmatch(r"(.+\.json)(?::(\d+))?", args.target)):
        return listed_fall(m.group(1), int(m.group(2)) if m.group(2) else None)
    elif args.target:
        entries = load_json(args.requests).get("requests", []) if os.path.isfile(args.requests) else []
        hit = next((e for e in entries if e.get("id") == args.target), None)
        if not hit:
            raise Stop("usage", f"{args.target}: neither <cells file>:<line> nor a changes.json nor an alert of {args.requests} "
                                f"({', '.join(e.get('id', '?') for e in entries[-6:]) or 'none there'})")
        return hit["row"].split("#", 1)[0].strip(), f"{hit['cells_file']}:{hit['line']}", hit
    if not args.cells or not args.row:
        raise Stop("usage", "name an alert, <cells file>:<line>, or --cells and --row")
    text, line = select_row(args.cells, args.row)
    return text, f"{os.path.relpath(os.path.abspath(args.cells), ROOT)}:{line}", None


def ddp_plan(args, versions):
    """row text, DDP device id -> run_ddp's plan of that one row, with no build of it at hand. How long a launch takes comes
    from this host's records of the row at these versions, else at any version, else what the phone's speeds give."""
    def plan(text, device):
        with tempfile.TemporaryDirectory() as tmp:
            cells = os.path.join(tmp, "row.cells")
            with open(cells, "w") as fh:
                fh.write(text + "\n")
            p = DdpRoute(device, args).plan(cells, "turns", "turns", tmp, pending_so={})
        import run_ddp
        for j in p["jobs"]:
            for tags in (versions, None):
                seconds, basis = run_ddp.elapsed_basis(j["cell"], j["stem"], p["device"].get("identifier"), tags,
                                                       sum(j["expectSeconds"]))
                if not basis.startswith("no local run"):
                    break
            j["estimate"].update(elapsedSeconds=seconds, basis=basis)
        return p
    return plan


def for_phone(row, kind, ident):
    """The row without its exclude-on=, which names single phones: refused on those, and no matter on any other."""
    m = re.search(r" exclude-on=([^:\s]*):?(\S*)", row)
    if not m:
        return row
    key = ident if kind == "adb" else (load_json(os.path.join(ROOT, "android", "ddp", "devices.json")).get(ident) or {}).get("scheduleKey")
    if key and key in m.group(1).split(","):
        raise Stop("usage", f"this row is not run on {key}" + (f": {m.group(2)}" if m.group(2) else ""))
    return row.replace(m.group(0), "")


def who_pays(args):
    """The first line of a search on lab phones. One that names no Cloud project ends here, before a build or a session."""
    import billing
    try:
        print(billing.who_pays(args), flush=True)
    except billing.NotNamed as why:
        raise Stop("usage", str(why))
    if args.dry_run:
        import before_paid_job
        before_paid_job.dry_run()
    if args.project:
        billing.hide_names(args)


def walk_main(args, parts=None):
    """./bench bisect for a speed. parts = {"route", "builder", "registry", "sources"} in place of the real ones (tests)."""
    from engine_bisect_lib import builds, report, routes, sources, walk
    parts = parts or {}
    text, where, alert = alert_of(args)
    spec = parse_verdict(args.verdict) if args.verdict else {}
    metric = args.metric or spec.get("metric") or METRICS.get((alert or {}).get("metric"))
    if not metric:
        raise Stop("usage", "--metric prefill or decode" + (f" (the alert is about {alert.get('metric')})" if alert else ""))
    good, bad = args.good or (alert or {}).get("good"), args.bad or (alert or {}).get("bad")
    if not good or not bad:
        raise Stop("usage", "--good and --bad: the version before the drop and the one that shows it")
    if alert and (good, bad, metric) != (alert.get("good"), alert.get("bad"), METRICS.get(alert.get("metric"))):
        alert = dict(alert, decided=False, pct=None)    # what was called is that pair and that speed, no other
    # the walk brings its own builds: the row's engine-build= only says which kind of build the alert was about
    ran = re.search(r" engine-build=(\S+)", text)
    route_id = args.route or (alert or {}).get("route") or ""
    kind, _, ident = route_id.partition(":")
    text = for_phone(text, kind, ident)
    row, opts = probe_row(re.sub(r" (engine-build|beside|pair)=\S+", "", text), 1, args.row_option)
    backend = opts.get("backend", "cpu")
    pct = spec.get("pct") or (alert or {}).get("pct")
    bin_dir = os.environ.get("BENCH_ANDROID_BIN_DIR") or os.path.join(ROOT, "android", "bin")
    registry = parts.get("registry") or builds.Registry([bin_dir])
    if backend == "gpu" or (ran and ran.group(1).endswith("-pregpu")):  # the bench's GPU rows run the -pregpu builds from v0.19.0 on
        good, bad = (v + "-pregpu" if v + "-pregpu" in registry.pins else v for v in (good, bad))
    if not args.replay and not parts.get("route") and (kind not in ("ddp", "adb") or not ident):
        raise Stop("usage", "--route ddp:<id> or adb:<key>, or --replay <folder>")
    if kind == "ddp" and not args.replay and not parts.get("route"):
        who_pays(args)
    campaign = args.campaign or f"{datetime.date.today().isoformat()}-bisect-{'replay' if args.replay else ident or 'walk'}-{good}-{bad}-{metric}"
    max_dollars = routes.MAX_DOLLARS if args.max_dollars is None else args.max_dollars
    if not 0 < max_dollars < math.inf:
        raise Stop("usage", f"--max-dollars {max_dollars:g}: a number above 0")
    if good == bad:
        raise Stop("usage", f"--good and --bad are both {good}: there is no change between them to look for")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", campaign):
        raise Stop("usage", f"--campaign {campaign!r}: letters, digits, . _ -")
    folder = os.path.join(os.environ.get("BENCH_RAW_ROOT") or os.path.join(ROOT, "results", "raw"), campaign)
    case = {"name": campaign, "alert": (alert or {}).get("id"), "good": good, "bad": bad, "row": row, "rowSource": where,
            "model": row.split()[2], "task": row.split()[3], "metric": metric, "pass": args.nth, "backend": backend,
            "drop": -math.log1p(pct / 100.0) if pct and -100 < pct < 0 else None, "operator": args.operator,
            "decided": bool((alert or {}).get("decided")), "go": args.go}
    clones = dict({"litert_lm": args.src}, **dict(c.split("=", 1) for c in args.clone))
    src = parts.get("sources") or sources.Sources(clones, os.path.join(HOME, ".cache", "edge-llm-bench", "bisect-sources"))
    linux = None
    if args.build_host:
        if not args.build_work or not args.build_ndk:
            raise Stop("usage", "--build-host needs --build-work and --build-ndk")
        linux = builds.LinuxBuilder(None if args.build_host == "local" else args.build_host, args.build_work, args.build_ndk, args.jobs)
    try:
        if not args.replay:  # a folder that holds another build is said now, not after an hour on the phone
            for label in registry.labels(good, bad):
                if label in registry.pins:
                    registry.facts(label)
        if parts.get("route"):
            route = parts["route"]
        elif args.replay:
            names = load_json(args.names) if args.names else None
            route = routes.Replay(args.replay, case, names)
        else:
            unit = ident
            if kind == "adb":  # the plan needs a catalog id of the same phone: for its command and CPU mask only
                ids = load_json(os.path.join(ROOT, "android", "ddp", "devices.json"))
                unit = next((k for k, v in ids.items() if isinstance(v, dict) and v.get("scheduleKey") == ident), None)
                if not unit:
                    keys = sorted({v["scheduleKey"] for v in ids.values() if isinstance(v, dict) and v.get("scheduleKey")})
                    raise Stop("usage", f"--route adb:{ident}: no phone with that key; there are {', '.join(keys)} (scheduleKey in android/ddp/devices.json)")
            near = registry.labels(good, bad)
            the_row = routes.Row(row, unit, ddp_plan(args, sorted({v for x in near for v in (x, re.sub(r"-pregpu.*", "", x))})))
            route = (routes.Ddp(ident, case, the_row, bin_dir, args.project, args.bucket, args.endpoint, max_dollars=max_dollars) if kind == "ddp"
                     else routes.Adb(ident, case, the_row, bin_dir, args.release_by))
        if isinstance(route, routes.Ddp):       # before anything else: a called change starts its first session without a question
            report.money(route, args, print if args.dry_run else say)
        if args.dry_run:
            return report.dry_run(case, registry, src, route, args, folder)
        if isinstance(route, routes.Adb):
            say(report.takes(case, route, args))
        if not route.replay:
            report.outlook(case, registry, src, route, args, say)
        w = walk.Walk(case, registry, src, route, parts.get("builder") or routes.Host(linux, os.path.join(folder, "builds")),
                      folder, args.max_sessions, args.max_builds, args.turns, say)
        result = w.run()
    except walk.Halt as h:
        raise Stop(h.key, h.words)
    except (builds.BuildError, sources.Unknown) as exc:
        raise Stop("usage", str(exc))
    report.write(w.state, folder)
    code = {"commit": 0, "merge": 0, "stopped": EXIT.get(result.get("stop"), 6)}.get(
        result["status"], EXIT["no-change"] if result["status"] in ("not-reproduced", "run-state", "own-build") else EXIT["inconclusive"])
    print(f"BISECT_DONE status={result['status']} exit={code} dir={scrub_text(folder)}", flush=True)
    return code


def make_route(args):
    kind, _, ident = args.route.partition(":")
    if kind == "ddp" and ident:
        return DdpRoute(ident, args)
    if kind == "adb" and ident:
        return AdbRoute(ident)
    raise Stop("usage", f"--route {args.route!r}: ddp:<DDP device id> (a text verdict runs there only)")


def main(argv=None, builder=None, route=None, parts=None):
    args = parse_args(argv)
    try:
        if args.target or args.replay or args.metric or (args.verdict and parse_verdict(args.verdict)["kind"] == "speed"):
            return walk_main(args, parts)
        if args.max_dollars is not None:
            raise Stop("usage", "--max-dollars bounds a search for a slower speed; one for a changed answer has --max-sessions")
        if not (args.good and args.bad and args.cells and args.row and args.verdict and args.route):
            raise Stop("usage", "an alert (./bench bisect <id>), or --good, --bad, --cells, --row, --verdict and --route")
        verdict = parse_verdict(args.verdict)
        args.runs = 1 if args.runs is None else args.runs
        if args.runs < 1:
            raise Stop("usage", f"--runs {args.runs}: >= 1")
        if not 1 <= args.max_sessions:
            raise Stop("usage", "--max-sessions >= 1")
        if route is None and args.route.startswith("ddp:"):
            who_pays(args)
        route = route or make_route(args)
        route.check()
        if args.note and not os.path.isfile(args.note):
            raise Stop("usage", f"--note {args.note}: no such file")
        text, lineno = select_row(args.cells, args.row)
        row, opts = probe_row(text, args.runs, args.row_option)
        row_src = f"{os.path.relpath(os.path.abspath(args.cells), ROOT)}:{lineno}" + (
            f" with {' '.join(args.row_option)}" if args.row_option else "")
        try:
            repo = GitRepo(args.src)
            rng = plan_range(repo, args.good, args.bad)
        except GitError as exc:
            raise Stop("usage", str(exc))
        raw_root = os.environ.get("BENCH_RAW_ROOT") or os.path.join(ROOT, "results", "raw")
        campaign = args.campaign or f"{datetime.date.today().isoformat()}-bisect-{args.route.split(':', 1)[1]}-android"
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", campaign):
            raise Stop("usage", f"--campaign {campaign!r}: letters, digits, . _ -")
        campaign_dir = os.path.join(raw_root, campaign)
        # the build script writes android/bin/<label>/; the route reads the same dir (BENCH_ANDROID_BIN_DIR)
        bin_dir = os.path.join(ROOT, "android", "bin")
        builder = builder or Builder(os.path.abspath(args.src), bin_dir)
        if args.dry_run:
            return dry_run(args, repo, rng, verdict, row, row_src, route, builder, campaign_dir, bin_dir)
        b = Bisect(args, repo, rng, verdict, row, opts, row_src, route, builder, campaign_dir, bin_dir)
        code = b.run()
        res = b.state["result"]
        found = res.get("firstGood") or res.get("firstBad")
        print(f"BISECT_DONE status={res['status']} "
              + (f"{'first-good' if res.get('firstGood') else 'first-bad'}={found['sha']} " if found else
                 f"candidates={','.join(c['sha'][:9] for c in res.get('candidates', []))} ")
              + f"sessions={res.get('sessions')} probes={len(b.state['probes'])} total={res.get('totalSeconds')}s "
              f"exit={code} dir={scrub_text(campaign_dir)}", flush=True)
        return code
    except Stop as stop:
        print(f"BISECT_STOP exit={EXIT[stop.key]} reason={stop.key}: {scrub_text(stop.reason)}", flush=True)
        return EXIT[stop.key]


if __name__ == "__main__":
    sys.exit(main())

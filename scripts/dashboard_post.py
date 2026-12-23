#!/usr/bin/env python3
"""dashboard_post — what follows a dashboard-job sitting: check it, commit it, build the page.

  python3 scripts/dashboard_post.py <campaign dir>... [--dry-run] [--switch SWITCH]
                                    [--page-out DIR] [--no-page-commit] [--allow-subset]
  python3 scripts/dashboard_post.py results/raw/2026-10-14-dashboard-v1-s26{-anchor,-b2}-android --allow-subset

Design: docs/dashboard-autopilot-v1.md. scripts/dashboard_job.py main() runs it after its ledger
line, outside the device hold, when the sitting exits 0, over the campaign dirs the sitting wrote
SESSION.json in; a person runs it the same way over any sitting's dirs. The dirs' checkout is the
repo it commits to. In this order:

  scrub    the account name -> USER in the dirs' text files, in the forms session_check.py's
           user-name rule reads (/Users/<name>, /home/<name>, -Users-<name>-, _bazel_<name>, ls
           owner columns), as people did before each commit (d25a9985..ceeaa362), and this host's
           device ids -> <serial> / <device-id> (scripts/device_ids.py); in a file named logcat
           a short link -> <link>; nothing else changes, and a JSON file must parse to the same values
           with only those strings changed
  check    scripts/session_check.py over the dirs; it writes text_screen.json in a dir with Mac /
           iPhone text cells (the reply proxies' verdict per run, which the commit carries and the
           summary reads into text_check). Every dir PASS, or nothing is committed: a
           REVIEW.md in each dir (rule ids, details, what a person does), one ledger line, exit 1.
           The default takes a sitting whole (the checker's pair rules hold an anchor phase whose
           payload is missing); --allow-subset commits the dirs given while the sitting's other
           dirs stay out, and names them in the message (only those links are let through)
  ff       with push_bench on and the checkout on main: fetch origin main, and when main is behind
           origin/main and holds no commit origin/main lacks, `git merge --ff-only` to it, so the
           commit lands on origin/main's tip and its push goes through (another checkout's push
           moves origin/main under a sitting: 2026-11-07 08:07, the push refused). Not while a
           sitting or a campaign driver runs from the checkout (its scripts and cells files would
           change between two of its steps), and never over a local change: git refuses the
           fast-forward when a path it changes is modified or staged, or an untracked or ignored
           file sits where it writes one. The one exception is results/summary modified on disk
           only (the rebuild every `./bench matrix` leaves, which the commit's summary replaces):
           set aside for the fast-forward, put back when nothing is committed. Anything else: no
           fast-forward (the ledger note says why), the commit on HEAD as before, the push decides
  commit   one local commit of HEAD + the dirs + results/summary rebuilt from that tree (a temp
           index: never the disk, never another process's staged files), the commit-msg hook run on
           a generated message; the tree committed is the one checked (commit-tree, then
           update-ref compare-and-swap: a HEAD that moved meanwhile is taken again from the top),
           so other staged and untracked files stay as they are; refused while a merge,
           rebase, cherry-pick or revert is in progress; with push_bench on the pre-push hook is asked
           first, and a commit it would stop is not made: that sitting is held (REVIEW.md, exit 1) and
           the later ones go out; a generated message with a percentage or
           a standing word (vs, faster, slower, than, beats, leads, outperforms) is never committed:
           held, one ledger line, exit 1, no REVIEW.md (the generator is at fault, not the dirs)
  push     push the bench when the switch is on. When origin/main advances, replay a linear chain
           of local results-only post commits in order if the histories have no overlapping changes
           outside results/summary/. Rebuild the summary once from the final replay index, at most
           three push attempts total. An unchanged sitting with unpushed results can retry the push.
           A post that commits nothing (held, or stopped by an error) pushes what earlier posts left here
           (push_left), so that the last post of a night leaves no good result behind; its line names them
           The fast-forward's branch, driver and checkout safety rules apply.
  page     wait up to 20 minutes for the shared page checkout's Git-directory lock, held from the
           build through publish. On timeout the page is held, with the bench push already attempted.
           The dashboard page (switch page_repo) is built from the final bench commit's tree into --page-out,
           then every check of the page repo runs on that build with --dist: each tools/check_*.py and
           tools/render_check.py (page_checks: the four people ran before 2026-12-22 first and required,
           render_check last; one the page repo names in tools/nightly-skip.json with its reason is not
           run and the ledger says so). Any exit but 0: no page commit, so no page push and no publish.
           With a page host named in ops/local-paths.json (page_host) the post stops before this step: the
           page job (scripts/page_job.py) builds, commits and publishes the page, outside every sitting.
           The cells that had a number before and have none now (and the reverse) go into the page
           message and the ledger note
  red      the commit's own scripts/regression_watch.py over its summary, the page's rule
           (docs/dashboard-autopilot-v1.md §8): drops past 5% can queue retakes unless the build is the same, a retake
           sitting's verdict a bisect request (logs/dashboard-job/retakes.json,
           bisect-requests.json); compare the page's regression rule and red points. The page commit,
           push and publication require an equal comparison, and the ledger records the result
  switch   push the page, publish — each only when the checkout's switches say true (ops/autopilot/switch.json, everything
           off as committed, with the checkout's own switch.local.json on top: scripts/switches.py) and the page's
           named bench commit is an ancestor of freshly fetched bench origin/main, even with
           push_bench off. On stale or divergent page history, back up the linear chain and reset
           to origin/main if every local-only commit matches the page-build subject and touches only
           dist/. Such commits (including manual builds) are disposable. Rebuild and recheck before
           pushing again. Failed recovery restores the original checkout if it was clean, otherwise
           holds with a note. While a switch is false, the ledger says what it would have done.

Exit codes: 0 committed (or nothing new to commit) and every later step as the switch and the
flags allow; 1 held (nothing committed) or a step after the commit failed (the ledger names it);
2 usage. Ledger: logs/dashboard-job/autopilot-ledger.tsv. One post at a time
(logs/dashboard-job/.post.lock). --dry-run writes nothing (no scrub, no text_screen.json: the
checker's --no-text-screen, no REVIEW.md, no ledger, no commit, no page) and prints the plan.
"""
import argparse
import collections
import csv
import datetime
import fcntl
import getpass
import hashlib
import io
import json
import math
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import traceback

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
from bench_common import DEVICE_DISPLAY  # noqa: E402
from build_summary import cpu_cap_drop_of, platform_of  # noqa: E402
from render_leaderboard import shallow_cap  # noqa: E402
from session_check import load_records, parse_time, read_session, short  # noqa: E402
import switches  # noqa: E402
from running_script import process_cwd, script_words  # noqa: E402

CHECKER = os.path.join(ROOT, "scripts", "session_check.py")
SWITCH_REL = "ops/autopilot/switch.json"
LOG_REL = "logs/dashboard-job"
LEDGER_NAME = "autopilot-ledger.tsv"
LOCK_NAME = ".post.lock"
ENTERING = ".job.lock.entering."    # and its pid: the lock a firing holds while it is at its beginning (dashboard_job.begin_on_main)
MOVE_LOCK = ".move.lock"    # held from the look for sittings to the end of a move; a firing leaves its beginning with it in hand
MOVE_WAIT_S = 660       # git's own time in move(), and a minute
PAGE_LOCK_NAME = "dashboard-post-page.lock"
PAGE_LOCK_TIMEOUT = 1200
PAGE_OUT_DEFAULT = "logs/dashboard-job/autopilot-page"   # cleared for every build
SUMMARY_REL = "results/summary"
# what scripts/build_summary.py writes there, at the end of every `./bench matrix` and in every post: never somebody's change
BUILT = tuple(f"{SUMMARY_REL}/{name}" for name in ("README.md", "coverage.md", "device-runs.csv", "history.csv", "quality.csv"))
SUMMARY_CSV = "results/summary/device-runs.csv"
SWITCH_KEYS = ("push_bench", "push_page", "publish")
PUSH_BRANCH = "main"
LEDGER_COLS = ("started", "ended", "dirs", "check", "bench_commit", "summary_lines", "page",
               "page_commit", "push_bench", "push_page", "publish", "note")
# the page repo's checks run on every build: every tools/check_*.py and tools/render_check.py (page_checks).
# These four, the ones people ran before 2026-12-22 (its README "Build"), must be there and run first, in
# their order; every other check_*.py of the page repo follows by name, render_check last
PAGE_CHECKS = ("tools/check_against_bench_dashboard.py", "tools/check_regression.py",
               "tools/check_aa.py", "tools/render_check.py")
# {"check_x.py": "why the nightly cannot run it"}: a check that needs an input the page does not hold
# (check_e2b_post.py reads a post's text given by --post); never one of PAGE_CHECKS
PAGE_CHECK_SKIP = "tools/nightly-skip.json"
# a second count of the page, by code that shares nothing with the builder. When the page repo has it, it runs with the other
# checks and no skip list can leave it out; until then its absence is said and the page goes on without it. Each value it finds
# wrong is a line that starts with FAIL (a part of it that did not run: ERROR); the first one is named in the note
PAGE_INDEPENDENT = "tools/check_independent.py"
# this machine's own paths and names, untracked. The page host's keys (page_host): "page_host", the ssh name of a Linux
# machine that builds and checks the page; "page_host_dir", a folder there; "page_clone", where the page job keeps its
# own clone of the page repo here; optional "page_host_min_gap_minutes" between two builds (PAGE_HOST_GAP_MIN without it),
# "page_host_limit_minutes" for one build (PAGE_HOST_LIMIT_MIN without it), "page_host_quiet", a file there that keeps a build
# from starting, and "mac_timing_lock", the file that holds a line while a timing run uses this computer
PAGE_HOST_GAP_MIN = 170         # no day has more than 8 builds
PAGE_HOST_LIMIT_MIN = 15
LOCAL_PATHS_REL = "ops/local-paths.json"
PAGE_DATA = ("index.html", "cells.csv", "cells.json", "regression.json", "regression.csv",
             "aa.json", "aa.csv")
# the red segment: the commit's tree's own copy of the page's regression rule
RED_SCRIPT = os.path.join("scripts", "regression_watch.py")
# words a generated message never carries; the message is checked before the commit-msg hook sees it
REFUSED_WORDS = re.compile(r"claude|anthropic", re.I)
# a percentage or a standing word: the public repo's text carries no standings (CLAUDE.md
# "Cross-runtime standings stay LOCAL"; no DDP-to-attached difference in percent), so a generated
# message with one is never committed — a defect of commit_message, not of the dirs (no REVIEW.md)
# a word inside a hyphenated name is not prose: the reference campaign 2026-09-14-catalog-int4-vs-int8-… held the
# 2026-10-02 Pixel 8a anchor on 2026-10-19 (the name copied into the admission clause)
STANDING_WORDS = re.compile(r"%|(?<![\w-])(?:vs\.?|faster|slower|than|beats|leads|outperforms)(?![\w-])", re.I)
# an operation in progress: a commit now would land in the middle of it
GIT_BUSY = ("MERGE_HEAD", "rebase-merge", "rebase-apply", "CHERRY_PICK_HEAD", "REVERT_HEAD")
REVIEW = "REVIEW.md"
REVIEW_MARK = "<!-- written by scripts/dashboard_post.py for a person; removed when the dir is committed -->"
# --allow-subset lets these findings through when the dir they name is a left-out dir of the
# same sitting (the details are session_check.py check_pair's); a payload without its anchor
# phase, or an anchor phase no payload names, still holds
SUBSET_LINKS = (("pair-incomplete", re.compile(r"^payload (\S+) is neither committed nor in this set$"),
                 "a payload of the same anchor phase"),
                ("reference-uncommitted", re.compile(r"^admission reference (\S+) is neither committed nor in this set$"),
                 "the admission reference of {dir}"))
# what a person does about a finding (docs/session-check-v1.md "Rules")
ACTION = {
    "not-admitted": "refused at admission: keep the dir on disk, never commit it (a refused sitting is never partially kept, job doc §5)",
    "session-missing": "the job never closed this sitting: read the job log's tail; the records stay on disk, uncommitted",
    "stopped-sitting": "a stopped sitting's quarantine: kept on disk, never committed",
    "logcat-unscrubbed": "scrub the logcat (android/ddp/scrub.py), keep execution-level logcat.txt out, post again",
    "big-file": "move the weights / trace / engine binary out of the dir (they stay on the measuring machine), post again",
    "secret": "take the credential out of the file and rotate it, post again",
    "pair-broken": "the payload's anchor phase is gone or refused: the payload is not admissible as it is",
    "verdict": "read the job log (timeout, device lost): re-run the missing cells, or commit by hand saying what is missing",
    "partial": "re-run the cells without records (job doc §5 targeted retake), or name them in a hand commit",
    "runner-exit": "read the job log's tail for the runner's exit before calling the sitting clean",
    "failures": "read FAILURES.txt and the cell's log: re-run the cell, or commit by hand with the reason",
    "flagged": "LEVEL: a targeted retake; DEGENERATE: read the sample, never quote the rate (job doc §5)",
    "text-fail": "read the stored text of the failing runs before the numbers enter the record (fairness-rules §12)",
    "unknown-flag": "say in TABLE of scripts/run_flags.py whether the flag ends the run (read the run's log), commit that line, post again",
    "engine-stamp": "the records stamp an engine off the pin registry: a pin bump (a person decides) or a stale registry",
    "pin-drift": "an older LiteRT-LM release than another platform's pin that day: bump this platform's pin (a person decides) and re-measure; never allow-listed",
    "protocol-off": "a LiteRT-LM headline cell off the protocol (context 2048; the protocol cell 1024 / 256): re-measure it at the protocol; never allow-listed",
    "prompt-tokens": "the prompt did not reach the engine whole: read the run's log (Prefill Turn 1) and the bundle's chat template",
    "cell-moved": "the same engine and file gave another number last time: look which processor ran it, whether the prompt came from a cache, "
                  "whether the machine was hot or busy, and measure the cell again; an allow-list line when the new number is the true one",
    "another-device": "records of another phone or Mac are in the dir: set them aside; the row's older number would stand again without a word",
    "another-bundle": "the Core AI folder holds another export than last time under the same id: put the right one back and measure again, "
                      "or give the new export an id of its own; an allow-list line when the row is meant to go on with the new one",
    "sitting-time": "the device's clock was wrong, or records of another day are in the dir: find out which before a number counts",
    "same-pass-twice": "one pass was imported twice: remove the second copy, or it counts as a pass of its own",
    "no-first-pass": "the first pass of a launch is not marked, so it may count: read the runner's log",
    "launches-overlap": "two engines ran at the same time: re-measure both cells",
    "launches-apart": "two launches of one cell gave different speeds: one is a try that failed and was left in the dir: set it aside",
    "too-few-passes": "the cell stopped early: measure it again; until then its row shows an older sitting's number",
    "two-clocks": "the engine's clock and the runner's own disagree: find which of the two starts or stops at the wrong place",
    "memory-size": "more memory than the device has: look for another unit in the runner",
    "context-off": "the engine ran with another context than the cell asks for: re-measure it; the row would show its older number",
    "prompt-newtag": "first sitting on this build, prompt count far from other builds': read the log before the numbers count",
    "reply-empty": "read the replies (session_check.py --markdown lists one per cell)",
    "reply-loop": "read the replies: the number of a loop stands with the reason beside it, in no order (fairness-rules §4)",
    "reply-off-task": "read the replies: the number of an answer to another question stands with the reason beside it, in no order",
    "gen-budget": "the run decoded past its budget: read the log (thought channel?) before the rate counts; a DDP sitting's LiteRT-LM short-chat cells after a LiteRT-LM pin move: litert_lm_main never applies --max_output_tokens and only the DDP route's records name the budget (dad937b1), so once one log reads as a whole reply with the attached phones' count, ops/session-check/allow-list.tsv takes a line for the new tag",
    "invalid-decode": "'Invalid decode' lines void the rate: read the log",
    "gpu-accelerator-static": "a GPU row not on Google's prebuilt GPU accelerator (the record's gpuAccelerator, or its log's registration line): re-measure the cell on a build whose log says 'Dynamically loaded GPU accelerator(libLiteRtGpuAccelerator.so) registered' (the side build v0.19.0-pregpu, android/README.md); an allow-list line only with the commit that says why this build's GPU number counts",
    "prefill-drop": "prefill fell past the line against the cell's previous admitted sitting on the same file: read both sittings' logs (accelerator line, engine build, prompt tokens, thermal) before the number counts; an allow-list line when the fall is the cell's real speed",
    "model-sha-source": "the bytes on the phone were not hashed: re-push (push_verified), or say so in a hand commit",
    "debug-build": "a Debug build's numbers never count: install the Release build and re-run",
    "raw-log-missing": "a number without its stored report is not a measurement: find the log or set the record aside",
    "record-unreadable": "a record the summary cannot parse: repair it or set it aside (a .attempt1 copy)",
    "pair-incomplete": "post the anchor phase and its payloads together (one sitting), or name the left-out dirs with --allow-subset",
    "reference-uncommitted": "the admission reference is on this disk only: commit it first, or with this sitting",
    "user-name": "the account name is in a file the scrub does not rewrite (binary, or a form it does not know): replace it by USER",
    "big-file-size": "a file over 5 MB: keep it out of the repo, or say why in a hand commit",
    "not-job": "not a dashboard job campaign: a person reviews it",
}

_LEDGER_DIR = None


class Usage(Exception):
    """exit 2"""


def log(msg):
    print(f"[{time.strftime('%F %T')}] post: {msg}", flush=True)


def now_text():
    return time.strftime("%F %T")


# ---------------------------------------------------------------- git

def git_env(**extra):
    """The environment for git: none of a caller's GIT_DIR / GIT_WORK_TREE / GIT_INDEX_FILE (a
    hook's environment would point every command at another repo), plus `extra`."""
    env = {k: v for k, v in os.environ.items()
           if k not in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_PREFIX")}
    env.update(extra)
    return env


def git(top, *args, index=None, timeout=300):
    """(rc, output) of `git -C top <args>` (stdout; stdout + stderr when it fails); `index` = a
    temp index file in place of the checkout's own."""
    env = git_env(**({"GIT_INDEX_FILE": index} if index else {}))
    try:
        p = subprocess.run(["git", "-C", top] + list(args), capture_output=True, text=True,
                           timeout=timeout, env=env)
    except (OSError, subprocess.TimeoutExpired) as e:
        return 127, str(e)
    return p.returncode, p.stdout if p.returncode == 0 else (p.stdout + p.stderr)


def rev(top, name):
    rc, out = git(top, "rev-parse", "-q", "--verify", name)
    return out.strip() if rc == 0 else None


def fetch_main(top, timeout=300):
    """`git fetch origin main` -> (rc, output). Another fetch of this checkout in the same second (a second firing, a release job)
    makes git fail on the ref's lock, so a failure is tried once more, three seconds later; one that ran into the time limit is not."""
    for wait in (3, 0):
        rc, out = git(top, "fetch", "-q", "origin", PUSH_BRANCH, timeout=timeout)
        if rc in (0, 127) or not wait:
            return rc, out
        time.sleep(wait)


def git_busy(top):
    """The operation in progress in this checkout (MERGE_HEAD, rebase-merge, …), or None."""
    for name in GIT_BUSY:
        rc, out = git(top, "rev-parse", "--git-path", name)
        p = out.strip()
        if rc == 0 and p and os.path.exists(p if os.path.isabs(p) else os.path.join(top, p)):
            return name
    return None


def branch_of(top):
    rc, out = git(top, "symbolic-ref", "-q", "--short", "HEAD")
    return out.strip() if rc == 0 and out.strip() else None


def run_hooks(top, index, msg_file):
    """The pre-commit and commit-msg hooks against the index being committed, as `git commit`
    runs them (git hook run: core.hooksPath and a missing hook are git's business) -> None, or
    the refusing hook's output. An old git without `git hook run` (exit 129) leaves the guard to
    REFUSED_WORDS above."""
    for hook, extra in (("pre-commit", []), ("commit-msg", ["--", msg_file])):
        rc, out = git(top, "hook", "run", "--ignore-missing", hook, *extra, index=index)
        if rc == 129:
            return None
        if rc != 0:
            return f"{hook} hook refused: {short(out, 300)}"
    return None


def make_index_commit(top, index, head, msg_file):
    """Create a commit of a checked temporary index, without changing any ref."""
    rc, tree = git(top, "write-tree", index=index)
    if rc != 0:
        return None, f"write-tree failed: {short(tree, 200)}"
    refused = run_hooks(top, index, msg_file)
    if refused:
        return None, refused
    rc, new = git(top, "commit-tree", tree.strip(), "-p", head, "-F", msg_file)
    if rc != 0:
        return None, f"commit-tree failed: {short(new, 200)}"
    return new.strip(), None


def reason_lines(out):
    """The lines of what a hook or a refused push said that give the reason: from the first that says it stops on, else the
    last ones, without git's own closing lines."""
    lines = [ln for ln in out.splitlines() if ln.strip() and not ln.startswith(("hint:", "error: failed to push"))]
    at = next((i for i, ln in enumerate(lines) if re.search(r"\bstop", ln, re.I)), max(len(lines) - 4, 0))
    return short("\n".join(lines[at:at + 4]), 400)


def push_stopped(top, head, new):
    """What the pre-push hook says against `new`, or None. It is asked before the branch moves, with the line git gives it at
    the push: a commit it stops lies under every later push from this checkout, the other devices' too. None as well when it
    stops `head` already (an older commit's doing), when it gives no answer in time, and with a git that runs no hook by
    itself (exit 129): the push decides then, as before."""
    base = rev(top, f"refs/remotes/origin/{PUSH_BRANCH}") or "0" * 40
    url = git(top, "remote", "get-url", "--push", "origin")[1].strip()

    def said(sha):
        with tempfile.NamedTemporaryFile("w", suffix=".refs") as refs:
            refs.write(f"{sha} {sha} refs/heads/{PUSH_BRANCH} {base}\n")
            refs.flush()
            rc, out = git(top, "hook", "run", "--ignore-missing", f"--to-stdin={refs.name}", "pre-push", "--", "origin", url,
                          timeout=600)
        return None if rc in (0, 127, 129) else reason_lines(out) or f"exit {rc}"
    why = said(new)
    if not why or said(head):
        return None
    log(f"the pre-push check stops {new[:8]}: {why}")
    return why


def commit_index(top, index, head, branch, msg_file, reset_paths, pushes=False):
    """Commit the tree of `index` on top of `head` and move `branch` there only if it is still at
    `head` (update-ref compare-and-swap) -> (new sha, None) or (None, why). The checkout's own
    index then takes the new HEAD's entries for `reset_paths` (git reset -- <paths>): every
    other staged entry, every untracked file and the working tree are left as they are. `pushes`: the commit is to be
    pushed next, so one that the push would stop is not made (push_stopped)."""
    new, why = make_index_commit(top, index, head, msg_file)
    if not new:
        return None, why
    stopped = push_stopped(top, head, new) if pushes else None
    if stopped:
        return None, f"the pre-push check stops it: {stopped}"
    subject = open(msg_file).read().split("\n", 1)[0]
    rc, out = git(top, "update-ref", "-m", "commit: " + subject[:200], f"refs/heads/{branch}", new, head)
    if rc != 0:
        return None, f"moved: {short(out, 200)}"
    rc, out = git(top, "reset", "-q", "--", *reset_paths)
    if rc != 0:
        log(f"WARN the index was not updated for the committed paths (git status shows them staged "
            f"as removed until `git reset -- <paths>`): {short(out, 200)}")
    return new, None


# ---------------------------------------------------------------- the dirs

def resolve(paths):
    """(checkout top, [results/raw/<campaign>, …]) of the dirs given, or Usage."""
    tops, rels = set(), []
    for p in paths:
        a = os.path.realpath(p)
        if not os.path.isdir(a):
            raise Usage(f"not a directory: {p}")
        rc, out = git(a, "rev-parse", "--show-toplevel")
        if rc != 0 or not out.strip():
            raise Usage(f"not in a git work tree: {p}")
        top = os.path.realpath(out.strip())
        rel = os.path.relpath(a, top).replace(os.sep, "/")
        if rel.count("/") != 2 or not rel.startswith("results/raw/"):
            raise Usage(f"not a campaign dir (results/raw/<campaign>): {p}")
        tops.add(top)
        if rel not in rels:
            rels.append(rel)
    if len(tops) != 1:
        raise Usage("the dirs are in more than one checkout: " + ", ".join(sorted(tops)))
    return tops.pop(), rels


def load_switch(path):
    """ops/autopilot/switch.json with the checkout's own switch.local.json on top (scripts/switches.py): push_bench /
    push_page / publish, page_repo (none = no page step), and not_sent, the ledger's words when the bench push is off."""
    try:
        read = switches.read(path)
    except ValueError as e:
        raise Usage(str(e))
    sw = {k: read.values[k] for k in SWITCH_KEYS}
    repo = read.values["page_repo"]
    sw["page_repo"] = os.path.realpath(os.path.expanduser(repo)) if repo else None
    sw["not_sent"] = switches.not_sent(path)
    return sw


def files_of(top, d):
    """The files a commit of dir d would carry (tracked, or untracked and not ignored)."""
    rc, out = git(top, "ls-files", "-z", "-c", "-o", "--exclude-standard", "--", d)
    return sorted({p for p in out.split("\0") if p}) if rc == 0 else []


def read_lines(d, name):
    """Lines of <d>/<name> and <d>/app-path-android/<name> (where the runners write them)."""
    out = []
    for f in (os.path.join(d, name), os.path.join(d, "app-path-android", name)):
        if os.path.exists(f):
            with open(f, errors="replace") as fh:
                out += [ln.rstrip("\n") for ln in fh if ln.strip()]
    return out


# ---------------------------------------------------------------- scrub

def name_forms(user):
    """(pattern, replacement) for the account name in each form session_check.py's user-name
    rule reads."""
    u = re.escape(user)
    return [(re.compile("/Users/" + u), "/Users/USER"), (re.compile("/home/" + u), "/home/USER"),
            (re.compile("-Users-" + u + "-"), "-Users-USER-"), (re.compile("_bazel_" + u), "_bazel_USER"),
            (re.compile(r"(?<![A-Za-z0-9])" + u + r"(\s+)(staff|wheel|admin)\b"), r"USER\1\2")]


def device_forms():
    """(pattern, replacement) for this host's device ids (scripts/device_ids.py): an adb serial -> <serial>, an
    Apple UDID or CoreDevice id -> <device-id>; a committed record names the phone by its model only."""
    import device_ids
    return [(re.compile(re.escape(v)), r) for v, r in
            sorted(device_ids.placeholders().items(), key=lambda x: -len(x[0]))]


# a system service's log line can end in a short link that opens for nobody outside the vendor; only in a phone's logcat,
# where no record is read from it (a reply or a record may hold the same letters)
LOGCAT_FORMS = [(re.compile(r"(?<![\w/.:-])(?:https?://)?go/[\w./-]*\w"), "<link>")]


def substitute(text, forms):
    n = 0
    for rx, repl in forms:
        text, k = rx.subn(repl, text)
        n += k
    return text, n


def json_values(text):
    """The JSON values of a file: the whole text, else one per non-empty line (.jsonl); None
    when it is not JSON."""
    try:
        return [json.loads(text)]
    except ValueError:
        pass
    try:
        return [json.loads(ln) for ln in text.splitlines() if ln.strip()] or None
    except ValueError:
        return None


def names_only(old, new, forms):
    """True when `new` is `old` with the name forms replaced inside strings and nothing else:
    every number, boolean, null and structure equal."""
    if isinstance(old, str):
        return isinstance(new, str) and substitute(old, forms)[0] == new
    if isinstance(old, dict):
        return (isinstance(new, dict) and len(old) == len(new)
                and all(substitute(k, forms)[0] in new and names_only(v, new[substitute(k, forms)[0]], forms)
                        for k, v in old.items()))
    if isinstance(old, list):
        return isinstance(new, list) and len(old) == len(new) and all(
            names_only(a, b, forms) for a, b in zip(old, new))
    return type(old) is type(new) and old == new


def scrub(top, dirs, user, dry):
    """Replace the account name by USER, this host's device ids by <serial> / <device-id>
    (device_forms) and a logcat's short links by <link> (LOGCAT_FORMS) in the dirs' text files (a binary file — NUL in its
    first 8 KB — or one over 20 MB is left as it is; a symlink is never followed). -> (files
    changed, places, files left as they were because the change was not names-only)."""
    forms = (name_forms(user) if user and user != "USER" else []) + device_forms()
    changed, places, refused = 0, 0, []
    for d in dirs:
        for rel in files_of(top, d):
            p = os.path.join(top, rel)
            if os.path.islink(p) or not os.path.isfile(p) or os.path.getsize(p) > 20_000_000:
                continue
            with open(p, "rb") as fh:
                data = fh.read()
            if b"\0" in data[:8192]:
                continue
            # surrogateescape: bytes that are not UTF-8 come back out unchanged
            text = data.decode("utf-8", "surrogateescape")
            file_forms = forms + (LOGCAT_FORMS if "logcat" in os.path.basename(rel) else [])
            new, n = substitute(text, file_forms)
            if not n:
                continue
            old_vals = json_values(text)
            if old_vals is not None:
                new_vals = json_values(new)
                if new_vals is None or not names_only(old_vals, new_vals, file_forms):
                    refused.append(rel)
                    continue
            changed += 1
            places += n
            if dry:
                continue
            tmp = p + ".scrub-tmp"
            with open(tmp, "wb") as fh:
                fh.write(new.encode("utf-8", "surrogateescape"))
            shutil.copymode(p, tmp)
            os.replace(tmp, p)
    return changed, places, refused


# ---------------------------------------------------------------- check

def check(top, dirs, user, tmp, screen=True):
    """scripts/session_check.py over the dirs -> its JSON (dirs[], summary); Usage on its exit 2.
    screen False (--dry-run): --no-text-screen, the checker writes no text_screen.json and judges
    the dirs as if it had (its output says "would write")."""
    out = os.path.join(tmp, "check.json")
    # --user "" turns the checker's user-name rule off (make_context)
    cmd = [sys.executable, CHECKER] + [os.path.join(top, d) for d in dirs] + ["--json", out, "-q",
                                                                              "--user", user or ""]
    if not screen:
        cmd.append("--no-text-screen")
    p = subprocess.run(cmd, cwd=top, capture_output=True, text=True, timeout=1800)
    for ln in (p.stdout or "").splitlines():
        log("check: " + ln)
    if p.returncode == 2 or not os.path.exists(out):
        raise Usage(f"session_check.py exit {p.returncode}: {short(p.stderr or p.stdout, 300)}")
    with open(out) as fh:
        return json.load(fh)


def sitting_prefix(top, d):
    """<date>-dashboard-v1-<device key> of a dir's sitting (SESSION.json started, device_key)."""
    s = read_session(os.path.join(top, d)) or {}
    t = parse_time(s.get("started"))
    key = s.get("device_key")
    return f"{t:%Y-%m-%d}-dashboard-v1-{key}" if t and key else None


def waive_subset(top, results, given):
    """--allow-subset: let through the findings that name a dir of the same sitting left out of
    this commit (SUBSET_LINKS); mark them and return [(dir, left-out dir, what it is)]."""
    names = {os.path.basename(d) for d in given}
    out = []
    for r in results:
        prefix = sitting_prefix(top, "results/raw/" + r["name"])
        for f in r["findings"]:
            if f.get("allowed_by"):
                continue
            for rule, rx, what in SUBSET_LINKS:
                m = rx.match(f["detail"]) if f["rule"] == rule else None
                if m and m.group(1) not in names and prefix and m.group(1).startswith(prefix + "-"):
                    f["waived"] = f"--allow-subset: {m.group(1)} left out of this commit"
                    out.append((r["name"], m.group(1), what.format(dir=r["name"])))
    return out


def verdict_of(r):
    live = [f for f in r["findings"] if not f.get("allowed_by") and not f.get("waived")]
    if any(f["severity"] == "FAIL" for f in live):
        return "FAIL"
    return "HOLD" if live else "PASS"


def flag_step(results, held, dirs):
    """The ledger's words for a sitting that an unknown run flag holds: it waits, and what posts it. "" for another hold."""
    flags = sorted({flag for r in results if r["name"] in held for f in r["findings"]
                    if f["rule"] == "unknown-flag" and not f.get("allowed_by") and not f.get("waived")
                    for flag in re.findall(r"'([^']+)'", f["detail"].rpartition("does not know")[2])})
    return (f"; this sitting waits for a person: add {', '.join(flags)} to TABLE in scripts/run_flags.py (TELLS = harmless, "
            "the run counts; ENDS = bad, it does not), commit that line, then run: python3 scripts/dashboard_post.py "
            + " ".join(dirs)) if flags else ""


def write_reviews(top, dirs, results, verdicts, why):
    """REVIEW.md in every dir of a sitting that was not committed: its findings with what a
    person does, the other dirs' verdicts, how to post again."""
    by_name = {r["name"]: r for r in results}
    stamp = datetime.datetime.now().astimezone().strftime("%Y-%m-%d %H:%M %Z")
    names = [os.path.basename(d) for d in dirs]
    for d, name in zip(dirs, names):
        r = by_name.get(name, {"findings": []})
        v = verdicts.get(name, "?")
        L = [REVIEW_MARK, f"# REVIEW: {name} — {v}", "",
             f"Held by scripts/dashboard_post.py at {stamp}: nothing of this sitting was committed.",
             "", "Why: " + why, "", "The dirs of this post: " + ", ".join(f"{n} {verdicts.get(n, '?')}" for n in names),
             ""]
        live = [f for f in r["findings"] if not f.get("allowed_by") and not f.get("waived")]
        if live:
            L += ["| severity | rule | detail | what a person does |", "|---|---|---|---|"]
            for f in live:
                detail = f["detail"].replace("|", "\\|")
                L.append(f"| {f['severity']} | `{f['rule']}` | {detail} | {ACTION.get(f['rule'], 'a person reviews it')} |")
            L.append("")
        excused = [f for f in r["findings"] if f.get("allowed_by") or f.get("waived")]
        if excused:
            L.append("Not holding:")
            for f in excused:
                by = (f"allowed by {f['allowed_by']['commit']} ({f['allowed_by']['reason']})"
                      if f.get("allowed_by") else f["waived"])
                L.append(f"- `{f['rule']}`: {f['detail']} — {by}")
            L.append("")
        L += ["Post again once it is fixed (the allow-list takes a line only when a commit message gives the reason):",
              "", "    python3 scripts/dashboard_post.py " + " ".join(dirs), "",
              "A dir that cannot pass is committed by hand with the reason in the message "
              "(docs/dashboard-recurring-job-v1.md §6), or stays uncommitted.", ""]
        with open(os.path.join(top, d, REVIEW), "w") as fh:
            fh.write("\n".join(L))


def remove_reviews(top, dirs):
    """A REVIEW.md this step wrote at an earlier hold goes before the commit (a person's own
    REVIEW.md, without the mark, stays)."""
    for d in dirs:
        p = os.path.join(top, d, REVIEW)
        try:
            with open(p) as fh:
                mine = fh.readline().strip() == REVIEW_MARK
        except OSError:
            continue
        if mine:
            os.remove(p)


# ---------------------------------------------------------------- the commit's tree

def build_tree(top, head, dirs, tmp):
    """HEAD + the dirs in a temp index, exported to <tmp>/tree, results/summary rebuilt there by
    the tree's own build_summary.py and put back into the temp index (CLAUDE.md: the summary
    only as rebuilt from the git index; this index holds nothing else) ->
    (index, tree dir, lines before, lines after)."""
    index, tree = os.path.join(tmp, "index"), os.path.join(tmp, "tree")
    for args in (["read-tree", head], ["add", "--"] + list(dirs)):
        rc, out = git(top, *args, index=index)
        if rc != 0:
            raise RuntimeError(f"git {args[0]} failed: {short(out, 300)}")
    lines_a, lines_b = rebuild_summary(top, index, tree, head)
    return index, tree, lines_a, lines_b


def rebuild_summary(top, index, tree, head):
    """Export exactly the supplied index, run its own summary builder, and stage the rebuild."""
    rc, out = git(top, "checkout-index", "-a", f"--prefix={tree}/", index=index)
    if rc != 0:
        raise RuntimeError(f"git checkout-index failed: {short(out, 300)}")
    builder = os.path.join(tree, "scripts", "build_summary.py")
    p = subprocess.run([sys.executable, builder], cwd=tree, capture_output=True, text=True, timeout=900,
                       env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"))
    if p.returncode != 0:
        raise RuntimeError(f"build_summary.py exit {p.returncode}: {short(p.stderr or p.stdout, 300)}")
    rc, out = git(top, f"--work-tree={tree}", "add", "--", SUMMARY_REL, index=index)
    if rc != 0:
        raise RuntimeError(f"git add {SUMMARY_REL} failed: {short(out, 300)}")
    rc, before = git(top, "show", f"{head}:{SUMMARY_CSV}")
    lines_a = before.count("\n") if rc == 0 else 0
    after = os.path.join(tree, SUMMARY_CSV)
    with open(after, "rb") as fh:
        lines_b = fh.read().count(b"\n")
    return lines_a, lines_b


def copy_summary(tree, top):
    """The rebuilt summary into the checkout too (the CLAUDE.md recipe's cp): the disk then reads
    what was committed, until the next `bench matrix` rebuilds it from the disk."""
    src = os.path.join(tree, SUMMARY_REL)
    for f in sorted(os.listdir(src)):
        if os.path.isfile(os.path.join(src, f)):
            shutil.copyfile(os.path.join(src, f), os.path.join(top, SUMMARY_REL, f))


# ---------------------------------------------------------------- the message

def primary_anchor(s):
    return next((a for a in ((s.get("anchor") or {}).get("anchors") or []) if a.get("primary")), None) or {}


def screen_facts(results):
    """The text screen of the checker's results (session_check.py text_screen): the cells it screened
    and those whose runs failed it, one per arm, model and task across the dirs (an anchor phase and
    its payload can hold the same cell)."""
    cells, fail = 0, collections.OrderedDict()
    for r in results or []:
        ts = r.get("text_screen") or {}
        cells += ts.get("cells") or 0
        for x in ts.get("text_fail") or []:
            k = (x.get("arm"), x.get("model"), x.get("task"))
            have = fail.setdefault(k, [0, 0])
            have[0] += x.get("runs_off") or 0
            have[1] += x.get("runs") or 0
    return {"cells": cells, "fail": [(*k, off, n) for k, (off, n) in fail.items()]}


def sitting_facts(top, dirs, results=None):
    """What the commit message says, read from the dirs: SESSION.json (device, cells, times, the
    admission), the records (hand-run dates and devices, engine stamps, the text check, CPU caps)
    and the checker's results (campaign kind and text screen)."""
    sess = {d: read_session(os.path.join(top, d)) or {} for d in dirs}
    order = sorted(dirs, key=lambda d: sess[d].get("phase") != "anchor")    # anchor phases first
    kinds = {r["name"]: r["kind"] for r in results or []}
    hand_dirs = {d for d in dirs if kinds.get(os.path.basename(d), "hand run") == "hand run"
                 and not os.path.exists(os.path.join(top, d, "SESSION.json"))}
    job_dirs = [d for d in order if d not in hand_dirs]
    first = sess[job_dirs[0]] if job_dirs else {}
    hand_days, hand_devices = set(), set()
    starts = [t for t in (parse_time(sess[d].get("started")) for d in dirs) if t]
    ends = [t for t in (parse_time(sess[d].get("ended")) for d in dirs) if t]
    stamps = collections.defaultdict(collections.Counter)
    runs = text_n = text_pass = capped_in = capped_past = 0
    arms_in, arms_past, units = collections.Counter(), collections.Counter(), set()
    for d in dirs:
        for _, rec in load_records(os.path.join(top, d)):
            if rec is None:
                continue
            runs += 1
            stamps[rec.get("runtime") or "?"][rec.get("engineVersion") or "unstamped"] += 1
            if d in hand_dirs:
                timestamp = parse_time(rec.get("timestamp"))
                if timestamp:
                    hand_days.add(timestamp.astimezone().date())
                ident = (rec.get("device") or {}).get("modelIdentifier")
                if ident:
                    hand_devices.add(ident)
            ddp = (rec.get("device") or {}).get("ddp") or {}
            unit = ddp.get("serialSha256") or ddp.get("serial")  # "serial": a record of an older checkout
            if unit:
                units.add(unit)
            cond = rec.get("conditions") or {}
            tc = cond.get("textCheck")
            if isinstance(tc, dict):
                text_n += 1
                text_pass += tc.get("status") == "PASS"
            if "cpu-capped" in (cond.get("protocolFlags") or []):
                # the renderer's cpu-cap-rule (render_leaderboard.arm_row), as session_check notes it
                if shallow_cap({"runtime": rec.get("runtime"), "platform": platform_of(rec), "task": rec.get("task"),
                                "engine_version": rec.get("engineVersion"),
                                "cpu_capped": "true", "cpu_cap_drop_pct": cpu_cap_drop_of(rec)}):
                    capped_in += 1
                    arms_in[rec.get("runtime") or "?"] += 1
                else:
                    capped_past += 1
                    arms_past[rec.get("runtime") or "?"] += 1
    anchors = [sess[d] for d in order if sess[d].get("phase") == "anchor"]
    payloads = [sess[d] for d in order if sess[d].get("phase") == "payload"]
    flagged = [ln for d in dirs for ln in read_lines(os.path.join(top, d), "FLAGGED.txt")]
    return {
        "hand_dirs": [os.path.basename(d) for d in dirs if d in hand_dirs],
        "hand_days": sorted(hand_days), "hand_devices": sorted(hand_devices), "has_job": bool(job_dirs),
        "display": first.get("device_display") or first.get("device_key") or "?",
        "ident": first.get("device_identifier") or "?",
        "start": min(starts) if starts else None, "end": max(ends) if ends else None,
        "stamps": stamps, "runs": runs, "text_n": text_n, "text_pass": text_pass,
        "capped_in": capped_in, "capped_past": capped_past, "arms_in": arms_in, "arms_past": arms_past,
        # a Developer Device Platform lab unit's sitting (dashboard_job.py ddp_sitting): its Device Run
        # sessions, and the units (serials) its records name
        "ddp": next((s.get("ddp") for s in payloads if isinstance(s.get("ddp"), dict)), None),
        "units": len(units),
        "cells": [(s.get("cells") or "?", s.get("cells_with_records"), s.get("cells_expected")) for s in payloads],
        "anchor": anchors[0] if anchors else None,
        "anchor_phase": os.path.basename((payloads[0] if payloads else {}).get("anchor_phase") or ""),
        "payload_ratios": [primary_anchor(s).get("ratio") for s in payloads],
        "failures": [ln for d in dirs for ln in read_lines(os.path.join(top, d), "FAILURES.txt")],
        "flagged": flagged,
        "deferred": [ln for d in dirs for ln in read_lines(os.path.join(top, d), "GATE_DEFERRED.txt")],
        "skipped": [ln for d in dirs for ln in read_lines(os.path.join(top, d), "SKIPPED.txt")],
        "screen": screen_facts(results),
    }


def when_text(start, end):
    if not start or not end:
        return "(times not recorded)"
    tz = start.tzname() or ""
    if start.date() == end.date():
        return f"{start:%H:%M}–{end:%H:%M} {tz}".strip()
    return f"{start:%H:%M}–{end:%Y-%m-%d %H:%M} {tz}".strip()


def device_text(f):
    """The device as the messages name it, "<display> (<identifier>)"; a lab unit's sitting names the
    platform, the pool, the units' model and how many units its records name."""
    d = f.get("ddp")
    if not d:
        return f"{f['display']} ({f['ident']})"
    strip = lambda x: re.sub(r"\s*\(DDP [^)]*\)$", "", x or "?")
    n = f.get("units") or 0
    return (f"{strip(f['display'])} lab units on the Developer Device Platform (DDP {d.get('id')}, "
            f"{strip(f['ident'])}" + (f", {n} unit{'' if n == 1 else 's'}" if n else "") + ")")


def ddp_text(f):
    """A lab unit's sitting in place of the anchor's admission: its Device Run sessions, jobs and device
    minutes, and why it has no anchor."""
    d = f["ddp"]
    ids = d.get("sessions") or []
    return (f"{len(ids)} Device Run session{'' if len(ids) == 1 else 's'} {', '.join(ids) or '(none)'}, "
            f"{d.get('jobs')} jobs, {d.get('device_minutes')} device-min; no session anchor: a lab unit's "
            f"runs carry their own cap marks and text check")


def anchor_text(f):
    if f.get("ddp"):
        return ddp_text(f)
    a = f["anchor"]
    if a is None:
        return f"anchor phase {f['anchor_phase'] or '?'} committed before"
    p = primary_anchor(a)
    thermal = ", ".join(p.get("thermal") or []) or "?"
    ref = os.path.basename((p.get("reference") or {}).get("campaign") or "")
    if p.get("ratio") and ref:
        text = f"anchor admitted at ratio {p['ratio']:.3f} to reference {ref}, thermal {thermal}"
    else:
        text = f"anchor admitted: {a.get('reason') or '?'}; thermal {thermal}"
    own = [f"{r:.3f}" for r in f["payload_ratios"] if r]
    if own:
        text += f"; the payload's own anchor rows at {' / '.join(own)}"
    return text


def screen_phrase(s):
    """The text screen in the message: 'text screen: none', or 'text screen: N cells text-fail (<arm>
    <model> <task> <k>/<n> runs, …)'; '' when no cell was screened (an Android sitting: its runner
    checks the text)."""
    if not s or not s.get("cells"):
        return ""
    if not s["fail"]:
        return "text screen: none"
    n = len(s["fail"])
    return (f"text screen: {n} configuration{'' if n == 1 else 's'} text-fail ("
            + ", ".join(f"{arm} {model} {task} {off}/{runs} runs" for arm, model, task, off, runs in s["fail"]) + ")")


# Public wording for details copied from records. Preserve literal filenames and
# ordinary uses such as "command line", "two lines", "round trip" and "ARM".
PUBLIC_WORDS = {
    "cell": "configuration", "cells": "configurations", "pin": "fix", "pins": "fixes",
    "pinned": "fixed", "sitting": "run", "sittings": "runs", "round": "pass",
    "rounds": "passes", "gate": "spread check", "gates": "spread checks",
    "line": "limit", "lines": "entries", "lane": "workflow", "lanes": "workflows",
    "ladder": "sequence", "ladders": "sequences", "leg": "stage", "legs": "stages",
    "walk": "review", "walks": "reviews", "walked": "reviewed", "arm": "runtime",
    "arms": "runtimes",
}
# Apply the same phrases to quoted log details as to the surrounding message.
PUBLIC_PHRASES = {
    "(gate retry)": "(spread-check retry)",
    "gate retries kept": "spread-check retries kept",
    "gate re-runs deferred": "spread-check re-runs deferred",
    "past the line": "past the limit of",
    "cells with a number before and none now": "rows with a number before and none now",
}
PUBLIC_TEXT = re.compile(
    r"`[^`\n]*`|(?i:command[- ]lines?|(?:first|last|one|single|each|per|new|next|same|two|three|\d+)[- ]lines?"
    r"|lines?[- ](?:of \w+|numbers?|segments?|breaks?|by line|endings?)|line-(?:oriented|by-line)"
    r"|end of line|round[- ]trips?|round[- ]robin|walk[- ]?through|pin (?:code|number))"
    r"|(?<!\w)(?P<phrase>(?i:" + "|".join(map(re.escape, PUBLIC_PHRASES)) + r"))(?!\w)"
    r"|(?P<file>(?<![\w/.-])(?:[\w./-]+\.cells|cells\.csv|GATE_DEFERRED\.txt|FLAGGED\.txt)\b)"
    r"|\b(?P<word>arm|arms|pin|pins|(?i:"
    + "|".join(w for w in PUBLIC_WORDS if w not in {"arm", "arms", "pin", "pins"}) + r"))\b"
)


def public_text(text):
    def replace(match):
        if match["phrase"]:
            return PUBLIC_PHRASES[match["phrase"].lower()]
        if match["file"]:
            return f"`{match[0]}`"
        if match["word"]:
            return PUBLIC_WORDS[match["word"].lower()]
        return match[0]
    return PUBLIC_TEXT.sub(replace, text)


def quote_matrix(description):
    """A session may append a selection note after its matrix filename. A cells file outside the repository (an
    absolute path, a hand sitting's --cells) is named by its file name only: a commit message never names a folder of the
    machine that ran it."""
    description = re.sub(r"^(?:/|~/)\S*/(\S+?\.cells)\b", r"\1 (a cells file outside the repository)", description)
    return re.sub(r"^(\S+?\.cells)\b", r"`\1`", description)


def message_subject(f, page=False):
    """Return the date/device and the campaign description shared by the two messages."""
    if f.get("hand_dirs"):
        days = f["hand_days"]
        date = str(days[0]) if days else "date not recorded"
        if len(days) > 1:
            date += f"–{days[-1]}"
        devices = [f"{DEVICE_DISPLAY[i]} ({i})" if i in DEVICE_DISPLAY else i for i in f["hand_devices"]]
        hand_subject = f"{date} {', '.join(devices) or 'device not recorded'}"
        hand_runs = "hand runs " + ", ".join(f["hand_dirs"])
        if not f["has_job"]:
            return hand_subject, hand_runs

    start = f["start"]
    subject = (f"{start:%Y-%m-%d} " if start else "") + device_text(f)
    sitting = f"dashboard-job run {when_text(start, f['end'])}"
    if not page:
        cells = ", ".join(f"{have}/{exp} configurations of {quote_matrix(name)}"
                          for name, have, exp in f["cells"])
        sitting = f"{cells or 'the anchor phase only'} in one {sitting} ({anchor_text(f)})"
    if f.get("hand_dirs"):
        sitting += f"; {hand_subject} {hand_runs}"
    return subject, sitting


def commit_message(f, lines_a, lines_b, waived):
    """One line, as the results commits read (1798483f, e3010721): what ran, the admission, the
    text check, the text screen, the CPU caps, the failures, the summary rebuild. No runtime against
    another, no percentage, no standing word (post() refuses a message with one: STANDING_WORDS)."""
    arms = ", ".join(f"{arm}: {' / '.join(sorted(c))}" for arm, c in sorted(f["stamps"].items())) or "no records"
    text = (f"text check {f['text_pass']}/{f['text_n']}" if f["text_n"]
            else "text check 0/0 (no run carries one)")
    screen = screen_phrase(f.get("screen"))
    if screen:
        text += "; " + screen
    caps = f"cpu-capped counted {f['capped_in']}/{f['runs']}, past the limit of {f['capped_past']}"
    if f.get("ddp"):
        per_arm = lambda c: ", ".join(f"{a} {n}" for a, n in sorted(c.items())) or "none"
        caps = (f"cpu-capped counted {f['capped_in']}/{f['runs']} ({per_arm(f['arms_in'])}), past the limit of "
                f"{f['capped_past']} ({per_arm(f['arms_past'])}; a lab unit starts capped: no number)")
    fails = f["failures"]
    fail_text = ("none" if not fails else "; ".join(short(x, 90) for x in fails[:2])
                 + (f" and {len(fails) - 2} more" if len(fails) > 2 else ""))
    subject, sitting = message_subject(f)
    msg = f"results {subject}, {arms}: {sitting}; {text}; {caps}; FAILURES: {fail_text}"
    retries = [ln for ln in f["flagged"] if not re.search(r"\b(LEVEL|DEGENERATE|GATE_ERROR)\b", ln)]
    if retries:
        msg += f"; spread-check retries kept: {len(retries)} (`FLAGGED.txt`)"
    no_tool = [ln for ln in f.get("deferred") or [] if " verdict=NO_TOOL " in ln]
    if len(f.get("deferred") or []) > len(no_tool):
        msg += (f"; spread-check re-runs deferred at release_by: {len(f['deferred']) - len(no_tool)} (`GATE_DEFERRED.txt`; "
                "quarantined, taken at a later run this week)")
    if no_tool:
        msg += f"; not run, the engine was not on the phone: {len(no_tool)} (`GATE_DEFERRED.txt`)"
    if f["skipped"]:
        msg += f"; SKIPPED: {len(f['skipped'])} lines"
    if waived:
        left = collections.OrderedDict()
        for _, name, what in waived:
            if what not in left.setdefault(name, []):
                left[name].append(what)
        msg += "; not in this commit (--allow-subset): " + ", ".join(
            f"{n} ({', and '.join(w)})" for n, w in left.items())
    return public_text(msg) + f"; results/summary rebuilt from the git index ({lines_a} -> {lines_b} lines)\n"


def page_message(bench_sha, f, rows_old, rows_new, checks, numbers=None):
    """The page repo's dist commits read "dist: the page from the bench at <sha> — …"."""
    added = len(rows_new - rows_old)
    removed = len(rows_old - rows_new)
    subject, sitting = message_subject(f, page=True)
    names = ", ".join(c for c, _, _ in checks)
    return public_text(f"dist: the page from the bench at {bench_sha[:8]} — the {subject} {sitting} {'in its tree' if f.get('page_again') else 'committed there'}; "
        f"`cells.csv` {added} rows added, {removed} removed ({len(rows_new)} rows)"
        + (f"; {numbers}" if numbers else "") + f"; checks: {names} PASS\n")


# ---------------------------------------------------------------- the page

def csv_rows(text):
    return set(text.splitlines()[1:]) if text else set()


def page_checks(repo):
    """The page repo's checks for this build -> ([paths relative to the repo, in the order run],
    [(skipped check, why)], None) or ([], [], why the set cannot be made). Every tools/check_*.py and
    tools/render_check.py; PAGE_CHECKS first (required: a page repo without one of them, or a skip
    list naming one or PAGE_INDEPENDENT, fails the page step), then the other checks by name, render_check last."""
    tools = os.path.join(repo, "tools")
    found = sorted(f"tools/{n}" for n in (os.listdir(tools) if os.path.isdir(tools) else [])
                   if n.startswith("check_") and n.endswith(".py") and os.path.isfile(os.path.join(tools, n)))
    missing = [c for c in PAGE_CHECKS if not os.path.isfile(os.path.join(repo, c))]
    if missing:
        return [], [], "the page repo lacks " + ", ".join(missing)
    skip = {}
    path = os.path.join(repo, PAGE_CHECK_SKIP)
    if os.path.lexists(path):
        try:
            with open(path, encoding="utf-8") as fh:
                skip = json.load(fh)
        except (OSError, ValueError) as e:
            return [], [], f"{PAGE_CHECK_SKIP} is unreadable ({e})"
        if (not isinstance(skip, dict)
                or not all(isinstance(k, str) and isinstance(v, str) and v.strip() for k, v in skip.items())):
            return [], [], f"{PAGE_CHECK_SKIP} is not an object of check file names and reasons"
        required = sorted(set(skip) & {os.path.basename(c) for c in (*PAGE_CHECKS, PAGE_INDEPENDENT)})
        if required:
            return [], [], f"{PAGE_CHECK_SKIP} names a required check: {', '.join(required)}"
    head = [c for c in PAGE_CHECKS if c != "tools/render_check.py"]
    rest = [c for c in found if c not in PAGE_CHECKS and os.path.basename(c) not in skip]
    skipped = [(c, skip[os.path.basename(c)]) for c in found if os.path.basename(c) in skip]
    if PAGE_INDEPENDENT not in found:
        skipped.append((PAGE_INDEPENDENT, "the page repo does not have it yet"))
    return head + rest + ["tools/render_check.py"], skipped, None


def page_host(top):
    """The page host of this checkout, from its LOCAL_PATHS_REL -> (its settings, None); (None, None) without its keys: a post
    builds the page here; (None, why) when the file or the keys cannot be used: no page is built, here or there."""
    path = os.path.join(top, LOCAL_PATHS_REL)
    if not os.path.lexists(path):
        return None, None
    try:
        with open(path, encoding="utf-8") as fh:
            doc = json.load(fh)
    except (OSError, ValueError) as e:
        return None, f"{LOCAL_PATHS_REL} is unreadable ({type(e).__name__}), so whether it names a page host is unknown"
    if not isinstance(doc, dict):
        return None, f"{LOCAL_PATHS_REL} is not an object"
    if not any(k.startswith("page_") for k in doc):
        return None, None
    folder = r"(?:~|/[A-Za-z0-9._-]+)(?:/[A-Za-z0-9._-]+)+"
    host = {}
    for name, key, form in (("name", "page_host", r"[A-Za-z0-9][A-Za-z0-9._@-]*"), ("folder", "page_host_dir", folder),
                            ("clone", "page_clone", folder), ("quiet", "page_host_quiet", r"(?:/[A-Za-z0-9._-]+)+"),
                            ("timing", "mac_timing_lock", r"(?s).+")):
        value = doc.get(key)
        if value is None and name in ("quiet", "timing"):
            host[name] = None
        elif not isinstance(value, str) or not re.fullmatch(form, value) or ".." in value:
            return None, f"{key} in {LOCAL_PATHS_REL} " + ("is missing" if value is None else "cannot be used")
        else:
            host[name] = os.path.expanduser(value) if name in ("clone", "timing") else value
    for name, key, default, least, most in (("gap", "page_host_min_gap_minutes", PAGE_HOST_GAP_MIN, 0, 1440),
                                            ("limit", "page_host_limit_minutes", PAGE_HOST_LIMIT_MIN, 1, 120)):
        value = doc.get(key, default)
        if type(value) is not int or not least <= value <= most:
            return None, f"{key} in {LOCAL_PATHS_REL} is not a number of minutes from {least} to {most}"
        host[name] = value * 60     # seconds
    return host, None


def skip_text(skipped):
    return ("; skipped " + ", ".join(f"{os.path.splitext(os.path.basename(c))[0]} ({why})"
                                     for c, why in skipped)) if skipped else ""


def first_wrong(lines):
    """What a check says first: its first FAIL or ERROR line, else its last line."""
    lines = [ln.strip() for ln in lines if ln.strip()]
    return short(next((ln for ln in lines if re.match(r"(FAIL|ERROR)\b", ln)), lines[-1] if lines else "it said nothing"), 300)


def page_step(sw, tree, page_out, row, dry):
    """Build the page from the commit's own tree into page_out and run every check of the page repo
    (page_checks) -> (every check exit 0, [(check, exit, seconds)], the page repo or None)."""
    repo = sw["page_repo"]
    if not repo or not os.path.isfile(os.path.join(repo, "build.py")):
        row["page"] = "skipped: no page repo (switch page_repo)" if not repo else f"skipped: no build.py in {repo}"
        log(row["page"])
        return False, [], None
    checks, skipped, problem = page_checks(repo)
    if problem:
        row["page"] = f"not built — FAIL page checks: {problem}"
        log(row["page"])
        return False, [], repo
    skip_note = skip_text(skipped)
    if dry:
        row["page"] = (f"would build {repo}/build.py into {page_out} and run its {len(checks)} checks: "
                       + ", ".join(os.path.splitext(os.path.basename(c))[0] for c in checks) + skip_note)
        log(row["page"])
        return False, [], repo
    env = dict(os.environ, EDGE_LLM_BENCH=tree, PYTHONDONTWRITEBYTECODE="1")
    results = []
    t0 = time.time()
    try:
        p = subprocess.run([sys.executable, os.path.join(repo, "build.py"), "--out-dir", page_out],
                           cwd=page_out, env=env, capture_output=True, text=True, timeout=900)
        rc, out = p.returncode, ((p.stdout or "") + (p.stderr or "")).strip().splitlines()
    except subprocess.TimeoutExpired as e:
        rc, out = 124, [f"timeout after {e.timeout} s"]
    results.append(("build", rc, round(time.time() - t0, 1)))
    log(f"page build exit {rc} ({results[-1][2]} s): {short(out[-1] if out else '', 160)}")
    if rc != 0:
        for ln in out[-20:]:
            log(f"  build | {ln}")
    if rc == 0:
        os.makedirs(os.path.join(page_out, "checks"), exist_ok=True)
        for c in checks:
            name = os.path.splitext(os.path.basename(c))[0]
            t0 = time.time()
            try:
                p = subprocess.run([sys.executable, os.path.join(repo, c), "--dist", page_out],
                                   cwd=page_out, env=env, capture_output=True, text=True, timeout=1800)
                rc, out = p.returncode, (p.stdout or "") + (p.stderr or "")
            except subprocess.TimeoutExpired as e:
                rc, out = 124, f"timeout after {e.timeout} s"
            secs = round(time.time() - t0, 1)
            with open(os.path.join(page_out, "checks", name + ".out"), "w") as fh:
                fh.write(out)
            last = out.strip().splitlines()[-1] if out.strip() else ""
            results.append((name, rc, secs))
            log(f"page check {name} exit {rc} ({secs} s): {short(last, 120)}")
            if rc != 0:
                for ln in out.strip().splitlines()[-20:]:
                    log(f"  {name} | {ln}")
    passed = all(rc == 0 for _, rc, _ in results) and len(results) == 1 + len(checks)
    failed = [n for n, rc, _ in results if rc != 0]
    row["page"] = "; ".join(f"{n} {rc} {s}s" for n, rc, s in results) + skip_note + (
        "" if passed else " — FAIL " + ", ".join(failed))
    for c, why in skipped:
        log(f"page check {os.path.splitext(os.path.basename(c))[0]} not run: {why}")
    return passed, results, repo


def page_commit(repo, page_out, msg_for, tmp):
    """dist/ of the page repo := the checked build, committed there the same way as the bench ->
    (sha or None, why not)."""
    busy = git_busy(repo)
    if busy:
        return None, f"a {busy} is in progress in the page repo"
    branch, head = branch_of(repo), rev(repo, "HEAD")
    if not branch or not head:
        return None, "the page repo's HEAD is detached or has no commit"
    rc, dirty = git(repo, "status", "--porcelain", "--untracked-files=no")
    if rc != 0 or dirty.strip():
        return None, ("the page repo has uncommitted changes to tracked files (the page was built "
                      f"by its working tree, not its HEAD): {short(dirty, 160)}")
    rc, tracked = git(repo, "ls-files", "-z", "--", "dist")
    if rc != 0:
        return None, f"cannot read the page index ({short(tracked, 160)})"
    tracked = {p.split("/", 1)[1] for p in tracked.split("\0") if p.startswith("dist/") and p.count("/") == 1}
    rc_old, old_cells = git(repo, "show", f"{head}:dist/cells.csv")
    dist = os.path.join(repo, "dist")
    os.makedirs(dist, exist_ok=True)
    # an untracked file of someone else's in dist/ stays as it is, but staging a built path would
    # commit it in place of the build: a page file that differs from the build (above all
    # regression.json, the one the red step compared) holds the page, before anything is written
    for n in PAGE_DATA:
        src, there = os.path.join(page_out, n), os.path.join(dist, n)
        if n in tracked or not os.path.isfile(src) or not os.path.lexists(there):
            continue
        if os.path.islink(there) or not os.path.isfile(there):
            return None, (f"dist/{n} in the page repo is an untracked link or special file: the page "
                          "would carry it, not the build: page held")
        try:
            # read both whole (no filecmp: its cache answers from size and mtime alone)
            with open(src, "rb") as a, open(there, "rb") as b:
                same = a.read() == b.read()
        except OSError as e:
            return None, f"dist/{n} in the page repo is an untracked file that cannot be read ({e}): page held"
        if not same:
            return None, (f"dist/{n} in the page repo is an untracked file that differs from "
                          "this build: the page would carry it, not the build")
    written, build_files = [], []
    for n in sorted(tracked | set(PAGE_DATA)):
        src = os.path.join(page_out, n)
        if os.path.isfile(src):
            build_files.append(f"dist/{n}")
            if n not in tracked and os.path.exists(os.path.join(dist, n)):
                continue    # an untracked file of someone else's in dist/ stays as it is
            shutil.copyfile(src, os.path.join(dist, n))
            written.append(n)

    def undo(why):
        """dist/ back to the page repo's HEAD (its HEAD now: a commit that moved it meanwhile
        is someone's): the build stays in page_out, the repo is as it was."""
        git(repo, "checkout", "-q", "HEAD", "--", "dist")
        for n in written:
            if n not in tracked:
                os.remove(os.path.join(dist, n))
        return None, why

    index = os.path.join(tmp, "page-index")
    for args in (["read-tree", head], ["add", "--", *build_files]):
        rc, out = git(repo, *args, index=index)
        if rc != 0:
            return undo(f"git {args[0]} failed in the page repo: {short(out, 200)}")
    rc, _ = git(repo, "diff", "--cached", "--quiet", head, "--", "dist", index=index)
    if rc == 0:
        return None, "unchanged: dist/ is the page repo's HEAD already"
    with open(os.path.join(page_out, "cells.csv")) as fh:
        new_cells = fh.read()
    msg = msg_for(csv_rows(old_cells if rc_old == 0 else ""), csv_rows(new_cells))
    bad = REFUSED_WORDS.findall(msg)
    if bad:
        return undo(f"the generated page message carries a word the commit-msg hook refuses ({bad[0]})")
    msg_file = os.path.join(tmp, "page-message.txt")
    with open(msg_file, "w") as fh:
        fh.write(msg)
    sha, why = commit_index(repo, index, head, branch, msg_file, ["dist"])
    return (sha, None) if sha else undo(why)


def cell_numbers(text):
    """The page's cells.csv -> {cell: 'number' where the page shows a decode value (status measured),
    else the status's first word (cpu-capped, text-fail, excluded, no-decode, not measured)}; None
    for a file without the status column. A cell is (device, arm, model id, task, file), and its
    context only where the page has that cell at several allocations (a ladder): elsewhere the
    context column is what the cell's pooled runs recorded, which moves with the sitting (the
    Galaxy S26 llama.cpp Gemma 4 E4B short-chat cell: 4096 from its 09-14 sitting, none from its
    10-14 one, whose runs all left the pool under the cpu-cap rule)."""
    rows = list(csv.DictReader(io.StringIO(text or "")))
    if not rows or "status" not in rows[0]:
        return None
    base = [tuple(r.get(k) or "" for k in ("device", "arm", "model_id", "task", "artifact_file")) for r in rows]
    many = {k for k, n in collections.Counter(base).items() if n > 1}
    out = {}
    for k, r in zip(base, rows):
        kind = (r.get("status") or "").split(":", 1)[0]
        out[k + ((r.get("context_tokens") or "",) if k in many else ())] = "number" if kind == "measured" else kind
    return out


def number_changes(old_text, new_text):
    """One phrase: the cells (in both pages) that had a number on the page committed before and have
    none in this build, by their new status, and the reverse — a night that empties cells reads so
    in the morning, whatever the checker said. None when either page has no status column."""
    old, new = cell_numbers(old_text), cell_numbers(new_text)
    if old is None or new is None:
        return None
    both = [k for k in new if k in old]
    lost = collections.Counter(new[k] for k in both if old[k] == "number" and new[k] != "number")
    gained = sum(1 for k in both if new[k] == "number" and old[k] != "number")
    return (f"rows with a number before and none now: {sum(lost.values())}"
            + (f" ({', '.join(f'{k} {v}' for k, v in sorted(lost.items()))})" if lost else "")
            + f", the reverse: {gained}")


def red_step(top, tree, page_out, dirs, dry, tmp):
    """The red segment (docs/dashboard-autopilot-v1.md §8): the commit's own tree's
    scripts/regression_watch.py over its summary with this sitting's dirs -> (ledger note, page_equal).
    The state it writes (retakes, bisect requests, drafts) goes under this checkout's
    logs/dashboard-job/. Only an equal comparison lets the page commit proceed."""
    script = os.path.join(tree, RED_SCRIPT)
    if not os.path.isfile(script):
        return f"red: skipped (no {RED_SCRIPT} in the commit's tree)", False
    out = os.path.join(tmp, "red.json")
    cmd = ([sys.executable, script, "--root", tree, "--respond"] + [os.path.basename(d) for d in dirs]
           + ["--state-dir", os.path.join(top, LOG_REL), "--json", out])
    page_json = os.path.join(page_out, "regression.json") if page_out else None
    if page_json:
        cmd += ["--compare", page_json]
    if dry:
        cmd.append("--dry-run")
    try:
        p = subprocess.run(cmd, cwd=tree, capture_output=True, text=True, timeout=600,
                           env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"))
        rc, text = p.returncode, ((p.stdout or "") + (p.stderr or "")).strip()
    except subprocess.TimeoutExpired:
        return "red: error (regression_watch.py ran past 600 s)", False
    except OSError as e:
        return f"red: error (regression_watch.py did not start: {e})", False
    for ln in text.splitlines():
        log(f"  red | {ln}")
    if rc not in (0, 1) or not os.path.isfile(out):
        return f"red: error (regression_watch.py exit {rc}: {short(text.splitlines()[-1] if text else '', 160)})", False
    parts = []
    equal = False
    try:
        with open(out) as fh:
            doc = json.load(fh)
        cmp, resp = doc.get("compare"), doc.get("respond") or {}
        if cmp is not None:
            if cmp.get("unreadable"):
                parts.append(f"page regression.json unreadable ({short(cmp['unreadable'], 160)})")
            elif cmp.get("older_rule"):
                parts.append("mismatch with the page's regression.json (page uses the older regression rule)")
            elif rc == 0 and cmp.get("equal") is True:
                parts.append(f"page and bench agree ({cmp['red']['page']} red points)")
                equal = True
            else:
                parts.append(f"mismatch with the page's regression.json (red: bench {cmp['red']['bench']}, page "
                             f"{cmp['red']['page']}; " + ", ".join(f"{k} {v['bench']} / {v['page']}"
                                                                  for k, v in cmp["counts"].items()) + ")")
        parts += resp.get("notes") or []
        note = "red: " + "; ".join(parts) + (" (dry-run: nothing written)" if dry else "")
    except (OSError, ValueError, AttributeError, KeyError, TypeError, RecursionError) as e:
        return f"red: error (its output unreadable: {e})", False
    return note, equal


# ---------------------------------------------------------------- the switch

def ledger_commits(top, col):
    """The commits this step made before (a column of the ledger), so a push carries no other."""
    path = os.path.join(top, LOG_REL, LEDGER_NAME)
    if not os.path.exists(path):
        return set()
    with open(path) as fh:
        return {r.get(col) for r in csv.DictReader(fh, delimiter="\t") if r.get(col)}


def push(repo, sha, mine, on, what, before_push=None):
    """Push sha to origin main when the switch is on and every commit it adds to origin/main is
    one this step made (`mine`); off: what it would push. -> the ledger text."""
    if not sha:
        return "no commit to push"
    if on:
        rc, out = fetch_main(repo)
        if rc != 0:
            return f"push refused: fetch failed ({short(out, 120)})"
    old = rev(repo, f"refs/remotes/origin/{PUSH_BRANCH}")
    if not old:
        return f"{'push refused' if on else 'would push'}: no origin/{PUSH_BRANCH} to push onto"
    rc, out = git(repo, "rev-list", f"{old}..{sha}")
    if rc != 0:
        return f"push refused: rev-list failed ({short(out, 120)})"
    adds = out.split()
    others = [c for c in adds if c not in mine]
    rc_ff, _ = git(repo, "merge-base", "--is-ancestor", old, sha)
    span = (f"{old[:8]}..{sha[:8]} ({len(adds)} commit{'' if len(adds) == 1 else 's'}"
            + (f", {len(others)} not made by this step" if others else "") + ")")
    if not on:
        return f"would push {what} {span}" + ("" if rc_ff == 0 else " — not a fast-forward of origin/main")
    if rc_ff != 0:
        return f"push refused: origin/{PUSH_BRANCH} {old[:8]} is not an ancestor of {sha[:8]} (rebase first — a person)"
    if others:
        return f"push refused: {span} — a push would publish commits this step did not make (first {others[-1][:8]})"
    if before_push:
        why = before_push(adds)
        if why:
            return f"page history push held: {why}"
    rc, out = git(repo, "push", "-q", "origin", f"{sha}:refs/heads/{PUSH_BRANCH}", timeout=600)
    return f"pushed {what} {span}" if rc == 0 else f"push failed: {reason_lines(out)}"


# ---------------------------------------------------------------- push recovery

def commit_paths_changed(repo, sha):
    """All paths touched by a commit (both sides of renames, and every merge parent)."""
    rc, out = git(repo, "diff-tree", "--root", "-m", "-r", "--no-commit-id",
                  "--no-renames", "--name-only", "-z", sha)
    if rc != 0:
        raise RuntimeError(f"cannot read paths of {sha[:8]}: {short(out, 160)}")
    return {p for p in out.split("\0") if p}


def checkout_clean(repo):
    rc, out = git(repo, "status", "--porcelain", "--untracked-files=all")
    return rc == 0 and not out


def restore_checkout(repo, branch, old, expected, clean):
    """Restore a failed recovery only when doing so cannot discard pre-existing changes."""
    if not clean:
        return "rollback held: checkout had other changes before recovery; inspect HEAD and index"
    head = rev(repo, "HEAD")
    if branch_of(repo) != branch or not head or head not in expected or git_busy(repo):
        return "rollback held: the checkout moved or has a Git operation in progress"
    rc, out = git(repo, "reset", "--hard", old)
    if rc != 0:
        return f"rollback failed ({short(out, 160)})"
    return f"restored HEAD and index to {old[:8]}"


def replace_checkout(repo, branch, old, new):
    """Move a checkout with Git's two-tree safety checks and a locked branch ref."""
    if git_busy(repo) or branch_of(repo) != branch or rev(repo, "HEAD") != old:
        return "the checkout moved or has a Git operation in progress"
    clean = checkout_clean(repo)
    updating = False
    committed = False
    why = None
    try:
        with subprocess.Popen(["git", "-C", repo, "update-ref", "-m", "dashboard post recovery", "--stdin"],
                              env=git_env(), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, text=True) as proc:
            try:
                proc.stdin.write(f"start\nupdate refs/heads/{branch} {new} {old}\nprepare\n")
                proc.stdin.flush()
                if proc.stdout.readline().strip() != "start: ok" or proc.stdout.readline().strip() != "prepare: ok":
                    return "could not lock the branch at the expected commit"
                if branch_of(repo) != branch or git_busy(repo):
                    return "the checkout changed during recovery"
                updating = True
                rc, out = git(repo, "read-tree", "-m", "-u", old, new)
                if rc != 0:
                    why = f"git refused the checkout update ({short(out, 200)})"
                else:
                    proc.stdin.write("commit\n")
                    proc.stdin.flush()
                    committed = proc.stdout.readline().strip() == "commit: ok"
                    if not committed:
                        why = "the locked branch update failed"
            finally:
                # Release the ref lock before attempting a rollback.
                proc.stdin.close()
    except Exception as e:
        why = f"checkout recovery failed ({e})"
    if committed:
        return None
    if updating:
        why = f"{why}; {restore_checkout(repo, branch, old, {old, new}, clean)}"
    return why or "the locked branch update failed"


BENCH_SUMMARY_SUFFIX = re.compile(
    r"; results/summary (?:rebuilt from the git index \(\d+ -> \d+ lines\)|rebuild deferred to the final replay commit)$")


def results_commit(repo, sha):
    """Recognize a post's results-only commit by its generated subject and paths."""
    rc, subject = git(repo, "show", "-s", "--format=%s", sha)
    subject = subject.strip()
    if (rc != 0 or not subject.startswith("results ") or "; text check " not in subject
            or "; cpu-capped counted " not in subject or "; FAILURES: " not in subject
            or not BENCH_SUMMARY_SUFFIX.search(subject)):
        return None
    paths = commit_paths_changed(repo, sha)
    if not paths and not subject.endswith("rebuild deferred to the final replay commit"):
        return None
    if any(not (p.startswith(SUMMARY_REL + "/") or re.match(r"^results/raw/[^/]+/.+", p)) for p in paths):
        return None
    return subject, paths


def local_results(repo, target, sha):
    """Return a linear, oldest-first chain of local post commits and their common base."""
    rc, base = git(repo, "merge-base", target, sha)
    if rc != 0:
        return None, None, "cannot find a common base with origin/main"
    base = base.strip()
    rc, out = git(repo, "rev-list", "--reverse", f"{target}..{sha}")
    if rc != 0:
        return None, None, "cannot enumerate the local commits"
    commits = []
    parent = base
    for commit in out.split():
        rc, parents = git(repo, "show", "-s", "--format=%P", commit)
        result = results_commit(repo, commit)
        if rc != 0 or parents.split() != [parent] or not result:
            return None, None, f"the branch holds a commit outside the linear results history ({commit[:8]})"
        commits.append((commit, *result))
        parent = commit
    return base, commits, None


def bench_rebase(top, branch, sha, target, work):
    """Replay the local results commits in order, rebuilding only the final index's summary."""
    if branch not in ff_branches() or branch_of(top) != branch or rev(top, "HEAD") != sha:
        return None, "the checkout is not on this post's allowed branch and commit"
    if git_busy(top):
        return None, "a Git operation is in progress"
    if running_drivers(top) != []:
        return None, "a sitting or campaign driver may be running from this checkout"
    base, commits, why = local_results(top, target, sha)
    if why:
        return None, why
    if not commits or target == base:
        return None, "origin/main is not an advance of the old base"
    own = set().union(*(paths for _, _, paths in commits))
    rc, remote = git(top, "rev-list", f"{base}..{target}")
    if rc != 0:
        return None, "cannot enumerate origin/main's new commits"
    for commit in remote.split():
        for p in commit_paths_changed(top, commit):
            for q in own:
                if p.startswith(SUMMARY_REL + "/") and q.startswith(SUMMARY_REL + "/"):
                    continue
                if p == q or p.startswith(q + "/") or q.startswith(p + "/"):
                    return None, f"origin/main commit {commit[:8]} touched {p}, overlapping this post's {q}"

    os.makedirs(work)
    index, tree = os.path.join(work, "index"), os.path.join(work, "tree")
    parent, original_parent = target, base
    replayed = set()
    for commit, subject, _ in commits:
        for args in (["read-tree", "-m", "-i", "--aggressive", original_parent, parent, commit],
                     ["reset", "-q", parent, "--", SUMMARY_REL]):
            rc, out = git(top, *args, index=index)
            if rc != 0:
                return None, f"git {args[0]} failed in the recovery index ({short(out, 160)})"
        rc, out = git(top, "ls-files", "-u", index=index)
        if rc != 0 or out:
            return None, "the recovery index has unresolved paths"
        if commit == sha:
            lines_a, lines_b = rebuild_summary(top, index, tree, target)
            suffix = f"; results/summary rebuilt from the git index ({lines_a} -> {lines_b} lines)"
        else:
            suffix = "; results/summary rebuild deferred to the final replay commit"
        msg = BENCH_SUMMARY_SUFFIX.sub(suffix, subject) + "\n"
        if REFUSED_WORDS.search(msg) or STANDING_WORDS.search(msg):
            return None, "the rebuilt commit message failed its guard"
        msg_file = os.path.join(work, "message.txt")
        with open(msg_file, "w") as fh:
            fh.write(msg)
        new, why = make_index_commit(top, index, parent, msg_file)
        if not new:
            return None, why
        replayed.add(new)
        original_parent, parent = commit, new
    lock, holder = take_move_lock(top)
    if lock is None:
        return None, f"another move of this checkout is under way (pid {holder})"
    with lock:
        if running_drivers(top) != []:
            return None, "a sitting or campaign driver may be running from this checkout"
        # after a held sitting the summary on disk is its own rebuild, and git moves no checkout over it: set aside, and back after
        saved = {}
        try:
            for rel in sorted(paths_of(top, sha, "--", *BUILT) | paths_of(top, "--cached", sha, "--", *BUILT)):
                path = os.path.join(top, rel)
                saved[rel] = None
                if os.path.isfile(path):
                    with open(path, "rb") as fh:
                        saved[rel] = (fh.read(), os.stat(path).st_mode & 0o7777)
            rc, out = git(top, "checkout", "-q", sha, "--", *saved) if saved else (0, "")
            why = f"{SUMMARY_REL} could not be set aside ({short(out, 120)})" if rc != 0 else replace_checkout(top, branch, sha, new)
        except OSError as e:
            why = f"{SUMMARY_REL} could not be set aside ({short(str(e), 120)})"
        finally:
            put_back(top, saved)
    if why:
        return None, why
    return (new, tree, lines_a, lines_b, replayed), None


def push_bench(top, branch, sha, tree, sw, row, notes, tmp):
    """At most three push attempts, replaying the local results chain after an origin advance."""
    mine = ledger_commits(top, "bench_commit")
    earlier = set()     # the results of earlier posts that go with this push
    # Earlier recovery attempts may have rewritten several commits, of which the ledger
    # records only the final SHA. Recognize the complete generated results chain.
    if sw["push_bench"]:
        target = rev(top, f"refs/remotes/origin/{PUSH_BRANCH}")
        if target:
            _, commits, why = local_results(top, target, sha)
            if not why:
                mine.update(commit for commit, _, _ in commits)
                earlier = campaigns_of(commits) - set((row.get("dirs") or "").split())
    for attempt in range(1, 4):
        status = push(top, sha, mine | {sha}, sw["push_bench"], "bench")
        row["push_bench"] = status
        recoverable = status.startswith(("push refused: origin/", "push failed:", "page history push held:"))
        if attempt == 3 and recoverable:
            notes.append("bench recovery stopped after three push attempts")
        if attempt == 3 or not recoverable:
            break
        # A push may race with a remote update after its fetch. Fetch again to establish
        # the new tip; an arbitrary transport/hook failure alone does not justify rewriting.
        rc, _ = fetch_main(top)
        target = rev(top, f"refs/remotes/origin/{PUSH_BRANCH}") if rc == 0 else None
        if not target or git(top, "merge-base", "--is-ancestor", target, sha)[0] != 1:
            break
        recovered, why = bench_rebase(top, branch, sha, target,
                                      os.path.join(tmp, f"bench-recovery-{attempt}"))
        if not recovered:
            notes.append(f"bench recovery refused: {why}")
            row["note"] = "; ".join(notes)
            break
        old = sha
        sha, tree, lines_a, lines_b, replayed = recovered
        mine.update(replayed)
        row.update(bench_commit=sha, summary_lines=f"{lines_a} -> {lines_b}")
        notes.append(f"bench recovery: rebased {old[:8]} onto origin/main {target[:8]} as {sha[:8]}; "
                     "rebuilt results/summary from the git index")
        row["note"] = "; ".join(notes)
        log(notes[-1])
    if earlier and row["push_bench"].startswith("pushed"):
        notes.append(f"sent, of earlier posts: {', '.join(sorted(earlier))}")
    return sha, tree


def campaigns_of(commits):
    """The campaign dirs a chain of results commits (local_results) holds."""
    return {p.split("/")[2] for _, _, paths in commits for p in paths if p.startswith("results/raw/")}


def push_left(top, sw, row):
    """After a post that committed nothing: the results commits of earlier posts whose push did not go through (origin/main had moved
    while a second one ran from this checkout, or three attempts were not enough) are pushed now. This post's own verdict and
    exit code stand, and its push_bench column stays empty: that one speaks of its own sitting. The note names what went out, or
    what stays, why, and what sends it."""
    branch, head = branch_of(top), rev(top, "HEAD")
    if not sw["push_bench"] or branch not in ff_branches() or not head:
        return
    fetch_main(top)
    target = rev(top, f"refs/remotes/origin/{PUSH_BRANCH}")
    _, commits, why = local_results(top, target, head) if target else (None, None, None)
    if not commits and not why:
        return
    names, notes, busy = sorted(campaigns_of(commits or [])), [], git_busy(top)
    # held since its commit, by this post's check or by a person: it stays here, and what waits with it in the same chain
    held = [n for n in names if os.path.exists(os.path.join(top, "results", "raw", n, REVIEW))]
    if why or busy or held:
        status = "not pushed: " + (why or (f"a {busy} is in progress in the checkout" if busy else f"{', '.join(held)}: held ({REVIEW})"))
    else:
        sent = {}
        with tempfile.TemporaryDirectory(prefix="dashboard-post-left-") as tmp:
            push_bench(top, branch, head, None, sw, sent, notes, tmp)
        status = sent["push_bench"]
    again = "python3 scripts/dashboard_post.py " + " ".join(f"results/raw/{n}" for n in names)
    then = ""
    if why:
        then = "a person merges main and origin/main"
    elif held:
        notes.append(f"waiting here, of earlier posts: {', '.join(names)}")
        then = f"a person answers {REVIEW}, then: {again}"
    elif not status.startswith("pushed"):
        notes.append(f"waiting here, of earlier posts: {', '.join(names)}")
        then = f"the next post tries again; by hand: {again}"
    elif sw["page_repo"] and not any(page_host(top)):
        then = f"the next post that commits builds the page with them; by hand: {again} --page-again"
    row["note"] = "; ".join(n for n in (row.get("note"), *notes, status, then) if n)
    log("; ".join([*notes, status]))


def recover_page(repo, sha, require_divergent=False):
    """Back up a linear chain of unpushed build-only page commits, then reset to origin/main.
    Every commit is inspected individually, including ones the ledger already knows."""
    branch = branch_of(repo)
    if not branch or rev(repo, "HEAD") != sha or git_busy(repo):
        return None, "the page checkout moved, is detached, or has a Git operation in progress"
    rc, dirty = git(repo, "status", "--porcelain", "--untracked-files=no")
    if rc != 0 or dirty:
        return None, "the page checkout has uncommitted tracked changes"
    rc, out = fetch_main(repo)
    target = rev(repo, f"refs/remotes/origin/{PUSH_BRANCH}") if rc == 0 else None
    if not target:
        return None, "cannot fetch origin/main for page recovery"
    rc, base = git(repo, "merge-base", target, sha)
    if rc != 0 or (require_divergent and base.strip() == target):
        return None, "origin/main has not advanced away from the page commits"
    rc, out = git(repo, "rev-list", "--reverse", f"{target}..{sha}")
    commits = out.split()
    if rc != 0 or not commits:
        return None, "cannot identify the unpushed page commits"
    parent = base.strip()
    for commit in commits:
        rc, parents = git(repo, "show", "-s", "--format=%P", commit)
        if rc != 0 or parents.split() != [parent]:
            return None, f"page commit {commit[:8]} is outside the linear build history"
        # All matching dist-only build commits are disposable, including manual builds:
        # the archived branch preserves them, and the active page is rebuilt from the bench.
        rc, subject = git(repo, "show", "-s", "--format=%s", commit)
        if rc != 0 or not re.match(r"^dist: the page from the bench at [0-9a-f]{7,64}(?:\s|$)", subject):
            return None, f"page commit {commit[:8]} does not name a bench commit in a build message"
        paths = commit_paths_changed(repo, commit)
        outside = sorted(p for p in paths if not p.startswith("dist/"))
        if outside:
            return None, f"page commit {commit[:8]} touches paths outside dist/ (first {outside[0]})"
        if not paths:
            return None, f"page commit {commit[:8]} has no build changes"
        parent = commit
    backup = f"backup/page-{commits[0]}"
    if rev(repo, f"refs/heads/{backup}"):
        backup += f"-{time.time_ns()}"
    rc, out = git(repo, "branch", backup, sha)
    if rc != 0:
        return None, f"cannot create backup branch {backup} ({short(out, 160)})"
    why = replace_checkout(repo, branch, sha, target)
    if why:
        return None, f"{why}; saved {sha[:8]} on {backup}"
    return (f"page recovery: backed up {len(commits)} stale dist commits on {backup}; "
            f"reset {branch} to origin/main {target[:8]}"), None


# ---------------------------------------------------------------- the fast-forward

# a sitting or a campaign driver: the job, the autopilot, ./bench's platform runners, the DDP and
# profile runners, and ./bench itself with a command that runs one. A fast-forward of the checkout
# one runs from would change its scripts and cells files between two of its steps (the agent
# operating notes: the main tree is not fast-forwarded under a night sitting)
DRIVER_SCRIPTS = ("dashboard_job.py", "autopilot.py", "bench_matrix_mac.sh", "bench_matrix_iphone.sh",
                  "run_campaign.py", "run_cell.py", "why.py", "run_ddp.py",
                  # and what also measures when it is started by hand, with none of these above it
                  "endurance_cell.py", "executorch_matrix_android.sh", "run_mac_matrix.py", "run_ddp_ios_lm.py", "run_ddp_ios_matrix.py",
                  *(f"{what}_{where}.py" for what in ("asr_rtf", "tts_rtf", "vl_response") for where in ("mac", "android")), "asr_rtf_iphone.py", "run_local.sh",
                  *(f"{engine}_mac.py" for engine in ("executorch", "litertlm_cpu", "litertlm_npu", "mlxlm", "ortgenai", "uzu")))
DRIVER_BENCH = ("matrix", "dashboard-job", "autopilot", "profile", "regress")


def driver_script(args, cwd=None):
    """The script of a process that is a sitting or a campaign driver, read from its argv text (ps
    args): the script it runs (running_script.script_words, the job's rule too), when that is one of
    DRIVER_SCRIPTS or `bench` followed by one of DRIVER_BENCH; else None."""
    script, *rest = script_words(args, (*DRIVER_SCRIPTS, "bench"), cwd) or [""]
    # a dry run measures nothing and writes no campaign: it is no sitting to keep main still for (2026-12-21 09:42:
    # a stacker's `dashboard_job.py m4max --dry-run` held the fast-forward, and the post's push was refused)
    if "--dry-run" in rest:
        return None
    base = os.path.basename(script)
    # what a finished firing leaves running (`dashboard_job.py auto ... --leftover PLATFORM`): its code is loaded and it commits
    # through the post's lock, so no post and no firing waits for it
    if base == "dashboard_job.py" and "--leftover" in rest:
        return None
    return script if base in DRIVER_SCRIPTS or (base == "bench" and rest and rest[0] in DRIVER_BENCH) else None


def is_post(args):
    """Whether a process (its argv text) is a post: `python3 …/dashboard_post.py …`."""
    return os.path.basename((script_words(args, ("dashboard_post.py",)) or [""])[0]) == "dashboard_post.py"


def beginning(top):
    """The pids of this checkout's firings that are at their beginning, each with its entry's lock in hand. The entry of one that died
    there is free, and is cleared away: its pid may be another process's by now."""
    folder, pids = os.path.join(top, LOG_REL), []
    for name in os.listdir(folder) if os.path.isdir(folder) else ():
        pid = name.removeprefix(ENTERING)
        if pid == name or not pid.isdigit():
            continue
        try:
            with open(os.path.join(folder, name)) as fh:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                os.remove(fh.name)
        except BlockingIOError:
            pids.append(int(pid))
        except FileNotFoundError:
            pass            # it has just left its beginning
    return pids


def running_drivers(top):
    """[(pid, its script relative to `top` and the arguments after it)] of the sittings and campaign
    drivers running from this checkout: driver_script inside `top` (a relative one joined to the
    process's working directory; one whose directory cannot be read counts, as it reads, unless it has ended), the
    ancestors of every live post aside, this one's too (the sitting that handed its dirs over is done
    measuring, also while its post waits for another one), and the firings at their beginning with theirs
    (`./bench` stays as the parent of the firing it started): they wait for whoever moves the checkout, and
    load its code again after it. None when the process
    table cannot be read. `ps -Ao pid=,ppid=,args=` prints one line per process (a newline inside an
    argument comes out escaped)."""
    try:
        p = subprocess.run(["ps", "-Ao", "pid=,ppid=,args="], capture_output=True, text=True,
                           errors="replace", timeout=60)   # another process's arguments need not be valid UTF-8
    except (OSError, subprocess.TimeoutExpired):
        return None
    if p.returncode != 0:
        return None
    procs = {}
    for ln in p.stdout.splitlines():
        m = re.match(r"\s*(\d+)\s+(\d+)\s+(.*)$", ln)
        if m:
            procs[int(m.group(1))] = (int(m.group(2)), m.group(3))
    mine = set()        # beginning() after ps: one that has left its beginning since is a sitting
    for pid in [os.getpid(), *beginning(top)] + [p for p, (_, args) in procs.items() if is_post(args)]:
        while pid > 1 and pid not in mine:
            mine.add(pid)
            pid = procs.get(pid, (0, ""))[0]
    root = os.path.realpath(top)
    found = []
    for pid, (_, args) in sorted(procs.items()):
        script = None if pid in mine else driver_script(args, lambda pid=pid: process_cwd(pid))
        if not script:
            continue
        rest = args.split(script, 1)[1]
        if not os.path.isabs(script):
            cwd = process_cwd(pid)
            if cwd is None:
                try:
                    os.kill(pid, 0)
                except ProcessLookupError:
                    continue        # it ended since `ps` listed it
                except OSError:
                    pass            # somebody else's, and there
                found.append((pid, f"{script}{rest} (its working directory unread)"))
                continue
            script = os.path.join(cwd, script)
        real = os.path.realpath(script)
        if real == root or real.startswith(root + os.sep):
            found.append((pid, os.path.relpath(real, root) + rest))
    return found


def put_back(top, saved):
    """The results/summary files fast_forward set aside, back on disk byte for byte (one that was
    missing is removed again); the index stays as git left it."""
    for rel, kept in saved.items():
        path = os.path.join(top, rel)
        if kept is None:
            if os.path.lexists(path):
                os.remove(path)
            continue
        data, mode = kept
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".post-tmp"
        with open(tmp, "wb") as fh:
            fh.write(data)
        os.chmod(tmp, mode)
        os.replace(tmp, path)


def ff_branches():
    return {PUSH_BRANCH} | {b.strip() for b in os.environ.get("DASHBOARD_POST_FF_BRANCHES", "").split(",") if b.strip()}


def start_error(tree, args=("auto",), limit=180):
    """Why the weekly job of this tree would not start with ARGS, "exit N): its last line", or None: it is asked to load what a
    firing loads, no phone (scripts/dashboard_job.py --starts)."""
    env = {k: v for k, v in os.environ.items() if k != "BENCH_JOB_ENDED"}
    try:
        p = subprocess.run([sys.executable, "-B", os.path.join(tree, "scripts", "dashboard_job.py"), *args, "--starts"], cwd=tree, env=env,
                           stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace", timeout=limit)
    except subprocess.TimeoutExpired:
        return f"no exit): still loading after {limit} s"
    except OSError as e:
        return f"no exit): {type(e).__name__}"
    if p.returncode == 0:
        return None
    said = p.stdout + p.stderr      # the error last
    log(f"the weekly job of {tree} does not start:\n{said[-3000:].rstrip()}")
    return f"exit {p.returncode}): {next((ln.strip() for ln in reversed(said.splitlines()) if ln.strip()), 'nothing said')[:160]}"


def move_note(top):
    """The file that lies in the git directory while a fast-forward of this checkout writes its files."""
    rc, out = git(top, "rev-parse", "--absolute-git-dir")
    return os.path.join(out.strip() if rc == 0 else os.path.join(top, ".git"), "bench-fast-forward.json")


def paths_of(top, *args):
    """The paths of a `git diff`."""
    rc, out = git(top, "diff", "--name-only", "--no-renames", "-z", *args)
    if rc != 0:
        raise OSError(f"git diff failed ({short(out, 120)})")
    return {p for p in out.split("\0") if p}


def move(top, head, target, lock=None):
    """The checkout from HEAD to TARGET -> git's (rc, output). Git writes the files first and moves HEAD last, so a move that is cut
    leaves new lists under old code, and git then refuses every later one. So it runs in a session of its own, where a signal to
    the firing's group (launchctl bootout, a shutdown) does not reach it; and against a cut that nothing withstands (the power)
    move_note says what is under way, held (flock) by git too until it has ended: mend_move. So is LOCK, the move's: who waits
    for the end of the move waits for git's last file, also when the process that began it was killed."""
    try:
        keep = paths_of(top, head) & paths_of(top, head, target)        # somebody's: git refuses to move over them
        keep |= {p for p in paths_of(top, "--diff-filter=A", head, target) if os.path.lexists(os.path.join(top, p))}
        path = move_note(top)
        # its words go to a file: a slow git writes its progress, and a pipe whose reader is gone would end it (SIGPIPE)
        with open(path, "w", encoding="utf-8") as fh, tempfile.TemporaryFile() as words:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            json.dump(dict(head=head, target=target, keep=sorted(keep)), fh)
            fh.flush()
            os.fsync(fh.fileno())
            try:
                p = subprocess.run(["git", "-C", top, "-c", "gc.auto=0", "-c", "maintenance.auto=false", "merge", "--ff-only",
                                    "--no-overwrite-ignore", "--no-autostash", "-q", target], stdin=subprocess.DEVNULL, stdout=words,
                                   stderr=words, timeout=600, env=git_env(), start_new_session=True,
                                   pass_fds=[f.fileno() for f in (fh, lock) if f])
                words.seek(0)
                rc, out = p.returncode, words.read().decode("utf-8", "replace").replace("\r", "\n")
            except subprocess.TimeoutExpired as e:
                rc, out = 127, str(e)
        if rc == 0:
            os.remove(path)
        else:       # refused before anything was written, or cut
            out += f"\n{mend_move(top, locked=True) or ''}"
        return rc, out
    except OSError as e:
        return 127, str(e)


def git_works_in(top):
    """Whether a git command runs in this checkout now (None: the process table could not be read)."""
    try:
        p = subprocess.run(["ps", "-Ao", "pid=,args="], capture_output=True, text=True, errors="replace", timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return None
    root = os.path.realpath(top)
    for ln in p.stdout.splitlines() if p.returncode == 0 else ():
        pid, _, args = ln.strip().partition(" ")
        if os.path.basename(args.split(" ", 1)[0]) == "git" and (root in args or top in args or os.path.realpath(
                process_cwd(int(pid)) or os.sep).startswith(root)):
            return True
    return False if p.returncode == 0 else None


def left_by(top, note):
    """What differs from HEAD among the paths of the move in NOTE -> ({path: is it new in the target?}, the first path that is
    somebody's or None). The move's own is a file that is the target's version, or a beginning of it (git writes straight into the
    file, so a cut leaves it half written or empty), or that is gone (git takes the old one away first). Every other one is
    somebody's: edited since, on disk or in the index; but not one of BUILT, which any run since has built again."""
    rc, out = git(top, "diff", "--raw", "-z", "--no-renames", "--no-abbrev", note["head"], note["target"])
    index_rc, index = git(top, "ls-files", "-s", "-z")
    if rc != 0 or index_rc != 0:
        raise OSError(f"git could not say what it changes ({short(out if rc else index, 120)})")
    words, staged, found = out.split("\0"), {}, {}
    disk = on_disk(top, words[1::2])
    for line in index.split("\0")[:-1]:
        facts, _, path = line.partition("\t")
        mode, blob, stage = facts.split()
        staged[path] = (mode, blob) if stage == "0" else "a conflict"
    for facts, path in zip(words[::2], words[1::2]):
        if path in note["keep"]:
            continue
        old_mode, new_mode, old, new, _ = facts[1:].split()
        old, new = (None if set(mode) == {"0"} else (mode, blob) for mode, blob in ((old_mode, old), (new_mode, new)))
        here = disk.get(path)
        if here == old and staged.get(path) == old:
            continue
        begun = lambda: new and new[0].startswith("100") and here[0].startswith("100") and begins(top, path, note["target"])     # noqa: E731
        if path not in BUILT and (staged.get(path) not in (old, new) or not (here in (None, old, new) or begun())):
            return found, path
        found[path] = old is None
    return found, None


def on_disk(top, paths):
    """{path: (git's mode, blob)} of the files among PATHS that lie in the checkout."""
    found, files = {}, []
    for path in paths:
        full = os.path.join(top, path)
        try:
            facts = os.lstat(full)
        except (FileNotFoundError, NotADirectoryError):
            continue
        if stat.S_ISLNK(facts.st_mode):
            data = os.fsencode(os.readlink(full))
            found[path] = "120000", hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()
        elif stat.S_ISREG(facts.st_mode) and "\n" not in path:
            files.append((path, "100755" if facts.st_mode & 0o100 else "100644"))
        else:
            found[path] = "no plain file", ""
    p = subprocess.run(["git", "-C", top, "hash-object", "--stdin-paths"], input="".join(f"{path}\n" for path, _ in files), text=True,
                       capture_output=True, env=git_env())
    blobs = p.stdout.split()
    if p.returncode != 0 or len(blobs) != len(files):
        raise OSError(f"git could not read the files ({short(p.stderr, 120)})")
    return found | {path: (mode, blob) for (path, mode), blob in zip(files, blobs)}


def begins(top, path, commit):
    """Whether the bytes of a file are a beginning of its version in COMMIT, as git writes it to disk."""
    p = subprocess.run(["git", "-C", top, "cat-file", "--filters", f"{commit}:{path}"], stdin=subprocess.DEVNULL, capture_output=True,
                       env=git_env())
    with open(os.path.join(top, path), "rb") as fh:
        return p.returncode == 0 and p.stdout.startswith(fh.read())


def mend_move(top, locked=False):
    """What a cut move() left goes back to HEAD, so that the checkout is whole again and can move -> None, or why it cannot be done
    now. One file that is somebody's (left_by), and nothing at all is put back: an edit is never undone.
    LOCKED: the caller has the move's lock."""
    path = move_note(top)
    if not os.path.exists(path):
        return None
    if not locked:
        lock, holder = take_move_lock(top)
        if lock is None:
            return f"another move of this checkout is under way (pid {holder})"
        with lock:
            return mend_move(top, locked=True)
    was = "the last fast-forward was cut, and"
    with open(path, "r+", encoding="utf-8") as fh:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return "another fast-forward of this checkout is under way"
        try:
            note = json.load(fh)
        except ValueError:
            note = None                 # cut before it was whole: git had not started
        if note and rev(top, "HEAD") == note["head"]:
            try:
                left, theirs = left_by(top, note)
                rc, lock = git(top, "rev-parse", "--path-format=absolute", "--git-path", "index.lock")
                lock = lock.strip() if rc == 0 and os.path.exists(lock.strip()) else None
                if left or theirs:
                    if theirs:
                        return f"{was} {theirs} is neither the old nor the new version: somebody's, so nothing was put back"
                    if running_drivers(top) != []:
                        return f"{was} a sitting or a campaign driver may be running on what it left"
                    if lock and git_works_in(top) is not False:
                        return f"{was} a git command may be at work in this checkout"
                    left, theirs = left_by(top, note)       # the two looks took a while
                    if theirs:
                        return f"{was} {theirs} is neither the old nor the new version: somebody's, so nothing was put back"
                if lock and git_works_in(top) is False:
                    os.remove(lock)
                why = put_away(top, path, note["head"], left)
                if why:
                    return f"{was} what it left could not be put back ({why})"
            except OSError as e:
                return f"{was} what it left could not be read ({short(str(e), 160)})"
            if left:
                new = sum(left.values())
                log(f"a fast-forward to {note['target'][:8]} was cut: {len(left) - new} files put back to {note['head'][:8]}, {new} new ones removed")
        os.remove(path)
    return None


def put_away(top, note_path, head, left):
    """The files of LEFT ({path: new in the target?}) as HEAD has them, on disk and in the index -> None, or git's words."""
    listed = note_path + ".paths"
    for args, paths in ((("rm", "-q", "--cached", "--ignore-unmatch"), [p for p, new in left.items() if new]),
                        (("checkout", "-q", head), [p for p, new in left.items() if not new])):
        if paths:
            with open(listed, "w", encoding="utf-8") as out:
                out.write("\0".join(paths))
            rc, said = git(top, "--literal-pathspecs", *args, f"--pathspec-from-file={listed}", "--pathspec-file-nul")
            os.remove(listed)
            if rc != 0:
                return short(said, 120)
    for p, new in left.items():
        if new and os.path.lexists(os.path.join(top, p)):
            os.remove(os.path.join(top, p))
    return None


def fast_forward(top, branch, on, dry, first=None):
    """Before the commit: main up to origin/main (the module docstring's ff step) -> (the ledger
    note's phrase or None, the results/summary files set aside {path: (bytes, mode), or None for a
    missing one} or None). `on`: the switch's push_bench. A dry run fetches nothing and moves
    nothing: it reads origin/main as last fetched and says what it would do. `first`: asked with the commit right before the checkout moves there; words are why it must not."""
    if not on:
        log("fast-forward: not tried (push_bench off: the commit stays local)")
        return None, None
    # a job worktree on its own branch (it cannot check out main beside the main checkout) is moved the
    # same way when the job names that branch: without it, any push to main during a sitting left the
    # post's commit off origin/main and its push refused (2026-12-20, twice)
    if branch not in ff_branches():
        log(f"fast-forward: not tried (the checkout is on {branch}, not {PUSH_BRANCH})")
        return None, None
    if not dry:
        why = mend_move(top)
        if why:
            log(f"fast-forward: not tried ({why})")
            return f"no fast-forward of {PUSH_BRANCH}: {why}", None
        rc, out = fetch_main(top)
        if rc != 0:
            log(f"fast-forward: not tried (fetch failed: {short(out, 120)})")
            return None, None
    head, target = rev(top, "HEAD"), rev(top, f"refs/remotes/origin/{PUSH_BRANCH}")
    if not head or not target:
        log(f"fast-forward: not tried (no {'HEAD' if not head else 'origin/' + PUSH_BRANCH})")
        return None, None
    if head == target:
        log(f"fast-forward: not needed ({PUSH_BRANCH} is at origin/{PUSH_BRANCH} {head[:8]})")
        return None, None
    rc1, out1 = git(top, "rev-list", f"{head}..{target}")
    rc2, out2 = git(top, "rev-list", f"{target}..{head}")
    if rc1 != 0 or rc2 != 0:
        log(f"fast-forward: not tried (rev-list failed: {short(out1 if rc1 else out2, 120)})")
        return None, None
    behind, ahead = out1.split(), out2.split()
    if not behind:
        log(f"fast-forward: not needed ({PUSH_BRANCH} holds {len(ahead)} commit{'' if len(ahead) == 1 else 's'} "
            f"origin/{PUSH_BRANCH} lacks, and origin/{PUSH_BRANCH} none it lacks)")
        return None, None
    span = f"{head[:8]}..{target[:8]} ({len(behind)} commit{'' if len(behind) == 1 else 's'})"

    def no(why):
        note = f"no fast-forward of {PUSH_BRANCH} {span}: {why}"
        log(note)
        return note, None

    if ahead:
        return no(f"{PUSH_BRANCH} holds {len(ahead)} commit{'' if len(ahead) == 1 else 's'} origin/{PUSH_BRANCH} "
                  f"lacks (first {ahead[-1][:8]}): a person merges")
    lock, holder = take_move_lock(top)
    if lock is None:
        return no(f"another move of this checkout is under way (pid {holder})")
    with lock:
        try:
            return look_and_move(top, branch, head, target, span, dry, first, no, lock)
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)     # closing is not enough: what a hook of git left running has it open too


def look_and_move(top, branch, head, target, span, dry, first, no, lock=None):
    """fast_forward() with the move's lock in hand: nobody works from the checkout, and it goes to TARGET. `no` says why it does not."""
    for asked in (False, True):         # `first` takes some seconds: a sitting may have begun meanwhile
        drivers = running_drivers(top)
        if drivers is None:
            return no("the process table could not be read (ps)")
        if drivers:
            pid, what = drivers[0]
            return no(f"a sitting or a campaign driver runs from this checkout (pid {pid}: {short(what, 100)}"
                      + (f"; {len(drivers) - 1} more" if len(drivers) > 1 else "") + ")")
        if asked or dry or not first:
            break
        why = first(target)
        if why:
            return no(why)
    if dry:
        log(f"would fast-forward {PUSH_BRANCH} {span} before the commit (origin/{PUSH_BRANCH} as last "
            f"fetched) [dry-run]")
        return None, None
    # BUILT among the paths the fast-forward changes, other than HEAD has them on disk or in the index: the
    # rebuild a sitting's `./bench matrix` left there (copy_summary replaces it after the commit)
    rc, out = git(top, "diff", "--name-only", "-z", head, target, "--", *BUILT)
    changed = [p for p in out.split("\0") if p] if rc == 0 else []
    saved = {}
    if changed:
        rc_w, worktree = git(top, "diff", "--name-only", "-z", "--", *changed)
        rc_s, staged = git(top, "diff", "--cached", "--name-only", "-z", head, "--", *changed)
        if rc_w != 0 or rc_s != 0:
            return no(f"git diff failed on {SUMMARY_REL} ({short(worktree if rc_w else staged, 120)})")
        for rel in sorted({p for p in (worktree + staged).split("\0") if p}):
            path = os.path.join(top, rel)
            try:
                with open(path, "rb") as fh:
                    saved[rel] = (fh.read(), os.stat(path).st_mode & 0o7777)
            except FileNotFoundError:
                saved[rel] = None
        if saved:
            rc, out = git(top, "checkout", "-q", head, "--", *saved)
            if rc != 0:
                put_back(top, saved)
                return no(f"{SUMMARY_REL} could not be set aside ({short(out, 120)})")
    rc, out = move(top, head, target, lock)
    if rc != 0:
        if saved:
            put_back(top, saved)
        said = " ".join(ln.strip() for ln in out.splitlines()
                        if ln.strip() and not ln.startswith(("Please", "Aborting", "hint:")))
        return no(f"git refused it ({short(said, 200)})")
    note = f"fast-forwarded {branch} {span} before the commit"
    log(note + (f"; {len(saved)} {SUMMARY_REL} file{'' if len(saved) == 1 else 's'} built here set aside for it" if saved else ""))
    return note, saved or None


def publish(repo, committed, on):
    """The page's publish script (tools/publish_gcs.sh) when the switch is on and this step
    committed the page; off: what it would publish."""
    index = os.path.join(repo, "dist", "index.html") if repo else None
    if not committed or not index or not os.path.isfile(index):
        return "nothing to publish (no page committed by this step)"
    with open(index, "rb") as fh:
        sha = hashlib.sha256(fh.read()).hexdigest()
    if not on:
        return f"would publish dist/index.html sha256 {sha}"
    script = os.path.join(repo, "tools", "publish_gcs.sh")
    try:
        p = subprocess.run(["bash", script], cwd=repo, capture_output=True, text=True, timeout=900)
        rc, out = p.returncode, (p.stdout or "") + (p.stderr or "")
    except subprocess.TimeoutExpired:
        rc, out = 124, "timeout"
    for ln in out.strip().splitlines()[-5:]:
        log(f"publish | {ln}")
    return f"published dist/index.html sha256 {sha}" if rc == 0 else f"publish failed (exit {rc}): {short(out, 160)}"


# ---------------------------------------------------------------- ledger, lock

def write_ledger(top, row):
    d = os.path.join(top, LOG_REL)
    os.makedirs(d, exist_ok=True)
    path = os.path.join(d, LEDGER_NAME)
    new = not os.path.exists(path)
    with open(path, "a") as fh:
        if new:
            fh.write("\t".join(LEDGER_COLS) + "\n")
        fh.write("\t".join(re.sub(r"[\t\r\n]+", " ", str(row.get(k) or "")) for k in LEDGER_COLS) + "\n")


def take_file_lock(path, timeout):
    """Wait at most timeout seconds for an exclusive lock on this persistent lock file."""
    fh = open(path, "a+")
    deadline = time.monotonic() + timeout
    while True:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            break
        except BlockingIOError:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                fh.seek(0)
                holder = fh.read().strip() or "?"
                fh.close()
                return None, holder
            time.sleep(min(0.2, remaining))
        except OSError:
            fh.close()
            raise
    fh.seek(0)
    fh.truncate()
    fh.write(str(os.getpid()))
    fh.flush()
    return fh, None


def take_lock(top, timeout):
    d = os.path.join(top, LOG_REL)
    os.makedirs(d, exist_ok=True)
    return take_file_lock(os.path.join(d, LOCK_NAME), timeout)


def take_move_lock(top):
    os.makedirs(os.path.join(top, LOG_REL), exist_ok=True)
    return take_file_lock(os.path.join(top, LOG_REL, MOVE_LOCK), MOVE_WAIT_S)


def take_page_lock(repo, timeout):
    rc, git_dir = git(repo, "rev-parse", "--absolute-git-dir")
    if rc != 0:
        raise RuntimeError(f"cannot locate the page checkout's Git directory: {short(git_dir, 160)}")
    return take_file_lock(os.path.join(git_dir.strip(), PAGE_LOCK_NAME), timeout)


def page_bench_ancestry(top, repo, commits):
    """Fetch the bench and verify the named commit of each page build being sent."""
    rc, out = fetch_main(top)
    if rc != 0:
        return f"cannot fetch bench origin/main ({short(out, 120)})"
    target = rev(top, f"refs/remotes/origin/{PUSH_BRANCH}")
    for commit in commits:
        rc, subject = git(repo, "show", "-s", "--format=%s", commit)
        match = re.match(r"^dist: the page from the bench at ([0-9a-f]{7,64})(?:\s|$)", subject)
        if rc != 0 or not match:
            return f"page commit {commit[:8]} does not name a bench commit"
        named = rev(top, f"{match[1]}^{{commit}}")
        if (not target or not named or not named.startswith(match[1])
                or git(top, "merge-base", "--is-ancestor", named, target)[0] != 0):
            return f"the bench commit {match[1]} the page names is not on origin/main"
    return None


# ---------------------------------------------------------------- one post

def build_page_commit(top, dirs, sw, args, row, tmp, sha, tree, facts, page_out, notes, compare_only=False):
    """Build, check, compare and commit the page from the final bench tree."""
    code = 0
    passed, checks, repo = page_step(sw, tree, page_out, row, False)
    page_sha = None
    numbers = None
    if repo and os.path.isfile(os.path.join(page_out, "cells.csv")):
        rc_old, old_cells = git(repo, "show", "HEAD:dist/cells.csv")
        with open(os.path.join(page_out, "cells.csv")) as fh:
            numbers = number_changes(old_cells, fh.read()) if rc_old == 0 else None
        if numbers:
            notes.append(f"page cells: {numbers}")
            log(notes[-1])
    red_note, page_equal = red_step(top, tree, page_out if repo else None, dirs, compare_only, tmp)
    if compare_only:    # red_step's dry form: only the retake response is not written
        red_note = red_note.replace("(dry-run: nothing written)", "(compared only: no retake queued or judged)")
    notes.append(red_note)
    log(red_note)
    page_hold = "not published (regression comparison did not establish a match)" if passed and not page_equal else ""
    if repo and not passed:
        code = 1
        notes.append("page: not committed (a check failed; the bench commit stands)")
        name = os.path.splitext(os.path.basename(PAGE_INDEPENDENT))[0]
        if any(n == name and rc != 0 for n, rc, _ in checks):
            with open(os.path.join(page_out, "checks", name + ".out"), encoding="utf-8", errors="replace") as fh:
                notes.append(f"{name}: {first_wrong(fh)}")
    elif page_hold:
        notes.append(f"page: {page_hold}")
    elif passed and args.no_page_commit:
        row["page_commit"] = ""
        notes.append(f"page: built and checked in {page_out}, not committed (--no-page-commit)")
    elif passed:
        page_sha, why = page_commit(repo, page_out,
                                    lambda old, new: page_message(sha, facts, old, new, checks[1:], numbers), tmp)
        row["page_commit"] = page_sha or ""
        if page_sha:
            log(f"page committed {page_sha[:8]} in {repo}")
        else:
            notes.append(f"page: not committed ({why})")
            log(f"page not committed: {why}")
            if not why.startswith("unchanged"):
                code = 1
            else:
                # the build is the page repo's HEAD already: when that HEAD is a page commit of an
                # earlier post whose push was held (its bench commit was not pushed then), it is
                # pushed now with this post's bench push
                held = rev(repo, "HEAD") if sw["push_page"] else None
                if held not in ledger_commits(top, "page_commit"):
                    held = None    # a HEAD this step did not make is never pushed by it
                if held:
                    fetch_main(repo)
                    rc_in, _ = git(repo, "merge-base", "--is-ancestor", held, f"refs/remotes/origin/{PUSH_BRANCH}")
                    held = None if rc_in == 0 else held    # already out: nothing held
                if held:
                    page_sha = held
                    notes.append(f"page: retrying the held page commit {held[:8]}")
    return page_sha, repo, page_hold, code


def finish_page(top, dirs, sw, args, row, tmp, sha, tree, facts, notes):
    """Build through publication while the shared page checkout lock is held."""
    page_out = args.page_out or os.path.join(top, PAGE_OUT_DEFAULT)
    if args.page_out and os.path.exists(page_out) and (not os.path.isdir(page_out) or os.listdir(page_out)):
        raise Usage(f"--page-out must be an empty or new directory: {page_out}")
    if not args.page_out and os.path.isdir(page_out):
        shutil.rmtree(page_out)
    os.makedirs(page_out, exist_ok=True)
    page_sha, repo, page_hold, code = build_page_commit(
        top, dirs, sw, args, row, tmp, sha, tree, facts, page_out, notes, compare_only=facts.get("page_again", False))

    def push_page(candidate, mine):
        if not candidate:
            return "no page commit to push"
        if sw["push_page"]:
            why = page_bench_ancestry(top, repo, [candidate])
            if why:
                return f"page push held: {why}"
        return push(repo, candidate, mine, sw["push_page"], "page",
                    before_push=lambda adds: page_bench_ancestry(top, repo, [candidate, *adds]))

    row["push_page"] = push_page(page_sha, ledger_commits(top, "page_commit") | {page_sha})
    status = row["push_page"]
    if page_sha and sw["push_page"] and (
            status.startswith(("push refused: origin/", "push failed:", "page history push held:"))
            or (status.startswith("push refused:") and "not made by this step" in status)):
        if status.startswith("page history push held:"):
            notes.append(status)
        old = page_sha
        branch, clean = branch_of(repo), checkout_clean(repo)
        note, why = recover_page(repo, old, require_divergent=status.startswith("push failed:"))
        if not note:
            notes.append(f"page recovery refused: {why}")
            page_hold = "not published: page recovery refused"
            code = 1
        else:
            notes.append(note)
            log(note)
            recovery_repo = repo
            reset_head = rev(repo, "HEAD")
            page_sha = None
            succeeded = False
            try:
                # Rebuild with the page remote's sources and compare again. The sitting's
                # regression response was already written, so this pass only compares.
                shutil.rmtree(page_out)
                os.makedirs(page_out)
                work = os.path.join(tmp, "page-recovery")
                os.makedirs(work)
                row["page_commit"] = ""
                page_sha, repo, page_hold, code = build_page_commit(
                    top, dirs, sw, args, row, work, sha, tree, facts, page_out, notes, compare_only=True)
                row["push_page"] = push_page(page_sha, {page_sha})
                succeeded = (repo == recovery_repo and not code and not page_hold and
                             (not page_sha or row["push_page"].startswith("pushed")))
            finally:
                if not succeeded:
                    notes.append("page recovery failed: " + restore_checkout(
                        recovery_repo, branch, old, {reset_head, page_sha}, clean))
                    row["page_commit"] = old if rev(recovery_repo, "HEAD") == old else page_sha or ""
                    if not page_sha:
                        row["push_page"] = "page push held: page recovery failed"
                    row["note"] = "; ".join(notes)
                    page_sha = None
                    code = 1
                    page_hold = "not published: page recovery failed"
    if page_sha and sw["publish"]:
        why = page_bench_ancestry(top, repo, [page_sha])
        if why:
            page_hold = f"not published: {why}"
    row["publish"] = page_hold or publish(repo, bool(page_sha), sw["publish"])
    for key in ("push_page", "publish"):
        if row[key].startswith(("page push held:", "page history push held:", "not published: the bench commit",
                                "not published: cannot fetch", "not published: page commit")):
            notes.append(row[key])
            code = 1
    return code


def leave_page(top, row):
    """With a page host the page is scripts/page_job.py's: the post ends with the bench push and the red step."""
    _, why = page_host(top)
    row["page"] = "left to the page job (scripts/page_job.py)" + (f", which cannot start: {why}" if why else "")
    row["push_page"] = row["publish"] = "left to the page job"
    log("page: " + row["page"])


def post(top, dirs, sw, args, row, tmp):
    names = [os.path.basename(d) for d in dirs]
    notes = []
    changed, places, refused = scrub(top, dirs, args.user, args.dry_run)
    log(f"scrub: the account name -> USER, device ids -> <serial> / <device-id>, logcat links -> <link> in {changed} files ({places} places)"
        + (" [dry-run: not written]" if args.dry_run else "")
        + (f"; left as they were (not names-only): {', '.join(refused)}" if refused else ""))
    if changed:
        notes.append(f"scrub {changed} files" + (" (dry-run)" if args.dry_run else ""))
    check_user = args.user
    if args.dry_run and changed and not refused:
        # the scrub would rewrite every file the user-name rule reads (the same forms, the same
        # text files): read the dirs as it would leave them
        check_user = ""
        log("dry-run: the user-name rule is read as the scrub would leave the dirs")

    result = check(top, dirs, check_user, tmp, screen=not args.dry_run)
    results = result["dirs"]
    waived = waive_subset(top, results, dirs) if args.allow_subset else []
    verdicts = {r["name"]: verdict_of(r) for r in results}
    row["check"] = " ".join(f"{n}={verdicts.get(n, '?')}" for n in names)
    for n, left, what in waived:
        log(f"--allow-subset: {n}: {left} ({what}) left out of this commit")
    # a flag no reader knows costs its own runs, and holds the sitting only where it empties a row that had a number
    # (the checker's unknown-flag): either way the ledger note names it and the record
    unknown = [text for r in results for text in r.get("unknown_flags") or []]
    notes += unknown
    for text in unknown:
        log("WARN " + text)
    held = [n for n in names if verdicts.get(n) != "PASS"]
    if held:
        rules = sorted({f["rule"] for r in results if r["name"] in held for f in r["findings"]
                        if not f.get("allowed_by") and not f.get("waived")})
        why = (f"{', '.join(f'{n} {verdicts.get(n)}' for n in held)} (rules: {', '.join(rules)}); "
               "a sitting is committed whole or not at all" + flag_step(results, held, dirs))
        notes.append("held: " + why)
        row["note"] = "; ".join(notes)
        if args.dry_run:
            log("would hold: " + why + " [dry-run: no REVIEW.md]")
        else:
            write_reviews(top, dirs, results, verdicts, why)
            log("held: " + why + f"; REVIEW.md in {len(dirs)} dirs")
        return 1

    def hold_git(why):
        notes.append("held: " + why)
        row["note"] = "; ".join(notes)
        if not args.dry_run:
            write_reviews(top, dirs, results, verdicts, why + " (every dir passed the checker)")
        log("held: " + why)
        return 1

    def hold_message(why):
        """The generated message is at fault, not the dirs: held, the ledger line, no REVIEW.md."""
        notes.append("held: " + why)
        row["note"] = "; ".join(notes)
        log("held: " + why)
        return 1

    busy = git_busy(top)
    if busy:
        return hold_git(f"a {busy} is in progress in the checkout: post again when it is done")
    branch = branch_of(top)
    if not branch:
        return hold_git("HEAD is detached: the post commits onto a branch")
    if not args.dry_run:
        remove_reviews(top, dirs)
    ff_note, set_aside = fast_forward(top, branch, sw["push_bench"], args.dry_run)
    if ff_note:
        notes.append(ff_note)

    retrying = False
    try:
        for attempt in (1, 2, 3):
            head = rev(top, "HEAD")
            work = os.path.join(tmp, f"commit-{attempt}")
            os.makedirs(work)
            index, tree, lines_a, lines_b = build_tree(top, head, dirs, work)
            rc, _ = git(top, "diff", "--cached", "--quiet", head, index=index)
            if rc == 0:
                notes.append("nothing to commit: the dirs and the summary are in HEAD already")
                log(notes[-1])
                target = rev(top, f"refs/remotes/origin/{PUSH_BRANCH}")
                if (not args.dry_run and sw["push_bench"] and target
                        and git(top, "merge-base", "--is-ancestor", head, target)[0] == 1
                        and results_commit(top, head)):
                    sha = head
                    retrying = True
                    facts = dict(sitting_facts(top, dirs, results), page_again=args.page_again)
                    break
                if args.page_again and not args.dry_run:
                    unpushed = not target or git(top, "merge-base", "--is-ancestor", head, target)[0] != 0
                    if head != target and not (unpushed and results_commit(top, head)):
                        return hold_message(f"--page-again builds from a HEAD that is origin/{PUSH_BRANCH} or an unpushed "
                                            f"results commit; {head[:8]} is neither (push or fast-forward it first)")
                    sha = head
                    retrying = True
                    facts = dict(sitting_facts(top, dirs, results), page_again=True)
                    break
                row["note"] = "; ".join(notes + [w for w in [sw.get("not_sent")] if w])
                return 0
            facts = sitting_facts(top, dirs, results)
            msg = commit_message(facts, lines_a, lines_b, waived)
            bad = REFUSED_WORDS.findall(msg)
            if bad:
                return hold_git(f"the generated message carries a word the commit-msg hook refuses ({bad[0]})")
            log("message: " + msg.strip())
            standing = [m.group(0) for m in STANDING_WORDS.finditer(msg)]
            if standing:
                return hold_message(f"the generated message carries a percentage or a standing word "
                                    f"({', '.join(sorted(set(standing)))}): the public repo's text carries no "
                                    f"standings; fix commit_message or the text it copies (the dirs are not at fault)")
            log("message guard: no '%' and no standing word (vs, faster, slower, than, beats, leads, "
                "outperforms): OK")
            if args.dry_run:
                row["summary_lines"] = f"{lines_a} -> {lines_b}"
                if any(page_host(top)):
                    leave_page(top, row)
                else:
                    page_step(sw, tree, args.page_out or os.path.join(top, PAGE_OUT_DEFAULT), row, True)
                red_note, _ = red_step(top, tree, None, dirs, True, work)
                notes.append(red_note)
                log(red_note)
                for key in SWITCH_KEYS:
                    row[key] = f"{'on' if sw[key] else 'off'} (dry-run)"
                row["note"] = "; ".join(notes + ["dry-run: nothing written"])
                return 0
            msg_file = os.path.join(work, "message.txt")
            with open(msg_file, "w") as fh:
                fh.write(msg)
            sha, why = commit_index(top, index, head, branch, msg_file, list(dirs) + [SUMMARY_REL], sw["push_bench"])
            if sha:
                set_aside = None    # copy_summary below writes the committed summary in its place
                break
            if not why.startswith("moved:") or attempt == 3:
                return hold_git(f"not committed: {why}")
            log(f"HEAD moved while the summary was built ({why}); building again on the new HEAD")
    finally:
        if set_aside:
            put_back(top, set_aside)
            log(f"put back the {len(set_aside)} {SUMMARY_REL} file(s) set aside for the fast-forward: nothing committed")
    row["bench_commit"] = sha
    row["summary_lines"] = f"{lines_a} -> {lines_b}"
    if retrying:
        log(f"{'the page again from' if facts.get('page_again') else 'retrying the push of'} existing bench commit {sha[:8]}")
    else:
        copy_summary(tree, top)
        log(f"committed {sha[:8]} on {branch}: {len(dirs)} dirs + {SUMMARY_REL} ({lines_a} -> {lines_b} lines)")
    sha, tree = push_bench(top, branch, sha, tree, sw, row, notes, tmp)
    if sw.get("not_sent"):
        notes.append(sw["not_sent"])

    code = 0
    page_lock = None
    left = any(page_host(top))
    repo = None if left else sw["page_repo"]
    if repo and (os.path.isfile(os.path.join(repo, "build.py"))
                 or os.path.lexists(os.path.join(repo, ".git"))):
        page_lock, holder = take_page_lock(repo, args.page_lock_timeout)
        if page_lock is None:
            note = f"page held: timed out waiting for the page checkout lock (pid {holder})"
            row.update(page=note, push_page=note, publish=note, note="; ".join(notes + [note]))
            log(note)
            return 1
        log("page checkout lock acquired")
    try:
        if left:
            leave_page(top, row)
            red_note, _ = red_step(top, tree, None, dirs, False, tmp)
            notes.append(red_note)
            log(red_note)
        else:
            code = finish_page(top, dirs, sw, args, row, tmp, sha, tree, facts, notes)
    finally:
        if page_lock:
            page_lock.close()
    for key in SWITCH_KEYS:
        log(f"{key}: {row[key]}")
        if sw[key] and re.match(r"(push refused|push failed|publish failed)", row[key]):
            code = 1
    row["note"] = "; ".join(notes)
    return code


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("dirs", nargs="+", help="the sitting's campaign dirs (results/raw/<campaign>)")
    ap.add_argument("--dry-run", action="store_true", help="write nothing; print the plan")
    ap.add_argument("--switch", help=f"the switch file (default: <checkout>/{SWITCH_REL})")
    ap.add_argument("--page-out", help=f"build the page here (an empty or new dir; default: "
                                       f"<checkout>/{PAGE_OUT_DEFAULT}, cleared for every build)")
    ap.add_argument("--no-page-commit", action="store_true",
                    help="build and check the page, commit nothing in the page repo")
    ap.add_argument("--allow-subset", action="store_true",
                    help="the dirs are part of a sitting: its other dirs stay out of this commit and "
                         "the message names them")
    ap.add_argument("--page-again", action="store_true",
                    help="by hand, after a page check failed and was fixed: with nothing to commit, build, check, push and "
                         "publish the page from HEAD (no retake is queued); with a page host: scripts/page_job.py --again")
    ap.add_argument("--user", default=getpass.getuser(),
                    help="the account name the scrub replaces and the checker looks for (default: this account)")
    ap.add_argument("--page-lock-timeout", type=float, default=PAGE_LOCK_TIMEOUT,
                    help="seconds to wait for the shared page checkout (default 1200)")
    ap.add_argument("--lock-timeout", type=float, default=1800,
                    help="seconds to wait for another post to finish (default 1800)")
    args = ap.parse_args(argv)
    if any(not math.isfinite(t) or t < 0 for t in (args.lock_timeout, args.page_lock_timeout)):
        ap.error("lock timeouts must be finite nonnegative seconds")
    started = now_text()
    try:
        top, dirs = resolve(args.dirs)
        sw = load_switch(args.switch or os.path.join(top, SWITCH_REL))
        if args.page_again and any(page_host(top)):
            raise Usage("--page-again builds no page where a page host is named: run python3 scripts/page_job.py --again")
        if args.page_out:
            args.page_out = os.path.realpath(args.page_out)
            if os.path.exists(args.page_out) and (not os.path.isdir(args.page_out) or os.listdir(args.page_out)):
                raise Usage(f"--page-out must be an empty or new directory: {args.page_out}")
    except Usage as e:
        print(f"dashboard_post: {e}", file=sys.stderr)
        return 2
    row = {"started": started, "dirs": " ".join(os.path.basename(d) for d in dirs)}
    log(f"{len(dirs)} dirs in {top}: {row['dirs']}"
        + "; switch " + ", ".join(f"{k} {'on' if sw[k] else 'off'}" for k in SWITCH_KEYS)
        + f", page repo {sw['page_repo'] or 'none'}" + (f" ({sw['not_sent']})" if sw["not_sent"] else "")
        + (" [dry-run]" if args.dry_run else ""))
    lock = None
    if not args.dry_run:
        lock, holder = take_lock(top, args.lock_timeout)
        if lock is None:
            row.update(ended=now_text(), note=f"busy: another post holds {LOG_REL}/{LOCK_NAME} (pid {holder})")
            write_ledger(top, row)
            log(row["note"])
            return 1
    tmp = tempfile.mkdtemp(prefix="dashboard-post-")
    before = rev(top, "HEAD")
    try:
        code = post(top, dirs, sw, args, row, tmp)
    except Usage as e:
        row["note"] = (row.get("note", "") + f"; usage: {e}").strip("; ")
        log(str(e))
        code = 2
    except Exception as e:  # noqa: BLE001 — the ledger line must say what stopped the post
        row["note"] = (row.get("note", "") + f"; error: {type(e).__name__}: {short(str(e), 200)}").strip("; ")
        log("error:\n" + traceback.format_exc())
        code = 1
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    if not args.dry_run and not row.get("bench_commit"):
        try:
            push_left(top, sw, row)
        except Exception as e:  # noqa: BLE001 - what this post found stands, and its line is written
            row["note"] = (row.get("note", "") + f"; the results of earlier posts could not be sent: {type(e).__name__}: {short(str(e), 200)}").strip("; ")
            log("error:\n" + traceback.format_exc())
    # this post moved the checkout to what others pushed: said now when the next firing would not start with it, and nothing is held
    after = rev(top, "HEAD")
    if before and after and before != after and git(top, "diff", "--quiet", before, after, "--", ".", ":(exclude)results")[0] == 1:
        why = start_error(top)
        if why:
            row["note"] = (row.get("note", "") + f"; the checkout is on {after[:8]}, the weekly job does not start with it ({why}; "
                           "repair before tonight").strip("; ")
    row["ended"] = now_text()
    if not args.dry_run:
        write_ledger(top, row)
        lock.close()
    log(f"exit {code}" + (f": {'bench commit' if 'nothing to commit' in row.get('note', '') else 'committed'} "
                               f"{row['bench_commit'][:8]}" if row.get("bench_commit") else "")
        + (f"; {row['note']}" if row.get("note") else ""))
    return code


if __name__ == "__main__":
    sys.exit(main())

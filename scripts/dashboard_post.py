#!/usr/bin/env python3
"""dashboard_post — what follows a dashboard-job sitting: check it, commit it, build the page.

  python3 scripts/dashboard_post.py <campaign dir>... [--dry-run] [--switch SWITCH]
                                    [--page-out DIR] [--no-page-commit] [--allow-subset]
  python3 scripts/dashboard_post.py results/raw/2026-10-14-dashboard-v1-s26{-anchor,-b2}-android --allow-subset
  python3 scripts/dashboard_post.py --answers results/school-maths/DATE/FILE.jsonl ...
  python3 scripts/dashboard_post.py --held | --let-out ID --why REASON | --keep-back ID --why REASON

Design: docs/dashboard-autopilot-v1.md. scripts/dashboard_job.py main() runs it after its ledger
line, outside the device hold, when the sitting exits 0, over the campaign dirs the sitting wrote
SESSION.json in; a person runs it the same way over any sitting's dirs. The dirs' checkout is the
repo it commits to. In this order:

  scrub    the account name -> USER in the dirs' text files, in the forms session_check.py's
           user-name rule reads (/Users/<name>, /home/<name>, -Users-<name>-, _bazel_<name>, ls
           owner columns), as people did before each commit (d25a9985..ceeaa362), and this host's
           device ids -> <serial> / <device-id> (scripts/device_ids.py); the builder's part of
           our own apps' ids -> USER (com.USER.llmbench), as the stored logs have it; in a file
           named logcat a short link -> <link>; nothing else changes, and a JSON file must parse to the same values
           with only those strings changed
  check    scripts/session_check.py over the dirs; it writes text_screen.json in a dir with Mac /
           iPhone text cells (the reply proxies' verdict per run, which the commit carries and the
           summary reads into text_check), on main's allow-list. Every dir PASS, or nothing is
           committed (switch held_rows on: nothing of the rows a finding names, scripts/held_rows.py): a
           REVIEW.md in each dir (rule ids, details, what a person does), one ledger line, exit 1.
           The default takes a sitting whole (the checker's pair rules hold an anchor phase whose
           payload is missing); --allow-subset commits the dirs given while the sitting's other
           dirs stay out, and names them in the message (only those links are let through)
           Judged on the checkout the sitting was measured from; when something is found and the next step
           moved the checkout, once more there, and the check with fewer findings counts
  ff       with push_bench on and the checkout on main: fetch origin main, and when main is behind
           origin/main and holds no commit origin/main lacks, `git merge --ff-only` to it, so the
           commit lands on origin/main's tip and its push goes through (another checkout's push
           moves origin/main under a sitting: 2026-11-07 08:07, the push refused). Not while a
           sitting or a campaign driver runs from the checkout (its scripts and cells files would
           change between two of its steps), and never over a local change: git refuses the
           fast-forward when a path it changes is modified or staged, or an untracked or ignored
           file sits where it writes one. Two exceptions. Results/summary modified on disk
           only (the rebuild every `./bench matrix` leaves, which the commit's summary replaces):
           set aside for the fast-forward, put back when nothing is committed. And untracked files
           that are all, byte for byte, what origin/main brings (a sitting measured here and posted
           from another checkout): they stay where they are and become tracked. Anything else: no
           fast-forward (the ledger note says why), the commit on HEAD as before, the push decides
  commit   one local commit of HEAD + the dirs + results/summary rebuilt from that tree (a temp
           index: never the disk, never another process's staged files), the commit-msg hook run on
           a generated message; the tree committed is the one checked (commit-tree, then
           update-ref compare-and-swap: a HEAD that moved meanwhile is taken again from the top),
           so other staged and untracked files stay as they are; refused while a merge,
           rebase, cherry-pick or revert is in progress; with push_bench on the pre-push hook is asked
           first, after ranks_runtimes(), and a commit they would stop is not made: that sitting is held (REVIEW.md, exit 1) and
           the later ones go out; one that lies on the branch already goes off it again. A held sitting
           is posted again after the next one that goes out, once a day; a generated message with a percentage or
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
2 usage; 4 everything went as with 0, but nobody looked for a drop in speed in what went out (the red
step ended with an error; the last line and the ledger say why, the next post looks into it too). Ledger: logs/dashboard-job/autopilot-ledger.tsv. One post at a time
(logs/dashboard-job/.post.lock). --dry-run writes nothing (no scrub, no text_screen.json: the
checker's --no-text-screen, no REVIEW.md, no ledger, no commit, no page) and prints the plan.
"""
import argparse
import collections
import copy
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
from bench_common import DEVICE_DISPLAY, prompt_of_record  # noqa: E402
from build_summary import cpu_cap_drop_of, platform_of  # noqa: E402
from render_leaderboard import shallow_cap  # noqa: E402
from session_check import (ALLOW_LIST, HOST_PLATFORMS, load_allow_list, load_records, parse_time, read_session, short)  # noqa: E402
from pathlib import Path
from published_devices import trial_folder, unpublished_sitting
import beside_log  # noqa: E402
import held_rows as held  # noqa: E402
import list_copy  # noqa: E402
import night_plan  # noqa: E402
import record_forms  # noqa: E402
import other_repository as other
import renew_lines
import switches  # noqa: E402
from running_script import process_cwd, script_words  # noqa: E402

CHECKER = os.path.join(ROOT, "scripts", "session_check.py")
ALLOW_REL = os.path.relpath(ALLOW_LIST, ROOT)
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
BUILT = tuple(f"{SUMMARY_REL}/{name}" for name in ("README.md", "beside-failures.csv", "device-runs.csv", "history.csv", "own-past.json", "quality.csv"))
FORMER = (f"{SUMMARY_REL}/coverage.md",)     # built until 2026-12-24, now a part of README.md: a checkout from before may hold one
LINES_SUBJECT = "Renew comparison lines from the posted records"
SUMMARY_CSV = "results/summary/device-runs.csv"
SWITCH_KEYS = ("push_bench", "push_page", "publish")
IN_NOW, HELD_NOW = "in now, held before: ", "held back: "    # the ledger note of rows a post let in, and of those it held back
LOOK_MAX_S = 120        # the second look begins with no other sitting after this time: the post's lock is held, and a firing waits 300 s for it
WAITS = {"reference-uncommitted", "pair-incomplete", "unknown-flag", "new-form"}     # a sitting held for these alone waits for another dir or a line
ROWS_KEY = "held_rows"          # off: a sitting with a finding is held whole, and the ledger says what rows would do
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
# own clone of the page repo here; optional "page_records", a checkout of another repository with records,
# "page_last_look", a program to read the new words before the commit,
# "page_host_min_gap_minutes" between two builds (PAGE_HOST_GAP_MIN without it),
# "page_host_limit_minutes" for one build (PAGE_HOST_LIMIT_MIN without it), "page_host_jobs", how many of its steps run at a time
# there (PAGE_HOST_JOBS without it), "page_host_quiet", a file there that keeps a build from starting, and "mac_timing_lock", the file that holds a line while a timing run uses this computer
# with one of these the page is built there and by no post. By name: another key may begin with page_ and say nothing of it
# (page_cells, scripts/gap_fill.py)
PAGE_HOST_KEYS = "page_host", "page_host_dir", "page_clone", "page_records", "page_last_look", "page_host_quiet"
PAGE_HOST_GAP_MIN = 170         # no day has more than 8 builds
PAGE_HOST_LIMIT_MIN = 180       # a whole build with every check and test takes about 5 hours of one core
PAGE_HOST_JOBS = 4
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
# A hyphenated campaign name such as catalog-int4-vs-int8 can stand inside a rule's text.
STANDING_WORDS = re.compile(r"%|(?<![\w-])(?:vs\.?|faster|slower|than|beats|leads|outperforms)(?![\w-])", re.I)
# this repository publishes no ranking between runtimes (README.md): what ranks_runtimes() reads and what it stops. The runs' own output
# (logs, replies, .json) is not read: a reply may say anything
STANDINGS_FILE = re.compile(r"(?:^|/)(?:leaderboards?|dashboards?|standings|rankings?)\.[a-z]+$", re.I)
# but for the page of one row's own profile, which a retake makes (`./bench profile`)
SHOWN_FILE = re.compile(r"^(?!results/raw/[^/]+/profiles/[^/]+/profile\.html$).*\.(?:html?|svg|png|jpe?g|gif|webp|pdf)$", re.I)
OUR_TEXT = re.compile(r"\.(?i:md|markdown|csv|tsv)$|/[A-Z][A-Z0-9_-]*\.txt$")
RUNTIMES = re.compile(r"(?P<litert>litert)|(?P<llama>llama[-_. ]?cpp)|(?P<mlx>mlx)|(?P<coreai>core[ -]?ai)|(?P<executorch>executorch)"
                      r"|(?P<onnx>onnx)|(?P<anemll>anemll)|(?P<ollama>ollama)", re.I)
# words that need one runtime beside them, and words that need two: a runtime may well be slower than in its own last run
ORDER_OF_ALL = re.compile(r"(?<![\w-])(?:fastest|slowest|quickest|winner|runner-up|(?:first|second|third|last) place"
                          r"|(?:faster|slower|quicker) than (?:(?:the|all|any|every) )*(?:others?|rest|next|best))(?![\w-])", re.I)
ORDER_OF_TWO = re.compile(r"(?<![\w-])(?:faster|slower|quicker|beats?|leads?|outperforms?|wins?|loses?|ahead of|behind|vs\.?|versus"
                          r"|\d+(?:\.\d+)? ?%|\d{1,2}(?:\.\d+)? ?[x\u00d7](?! ?\d)|(?:\d+(?:\.\d+)? times|twice) (?:as|faster|slower|the speed))(?![\w-])", re.I)
ORDER_HEADING = re.compile(r"#+ .*\b(?:leaderboard|standings|ranking|ranked|winners?|fastest|slowest)\b", re.I)
ORDER_COLUMN = {"#", "rank", "ranking", "place", "position", "standing", "standings", "winner", "fastest", "slowest"}
# an operation in progress: a commit now would land in the middle of it
GIT_BUSY = ("MERGE_HEAD", "rebase-merge", "rebase-apply", "CHERRY_PICK_HEAD", "REVERT_HEAD")
REVIEW = "REVIEW.md"
REVIEW_CHECK = "<!-- checked with "
REVIEW_MARK = "<!-- written by scripts/dashboard_post.py for a person; removed when the dir is committed -->"
# --allow-subset lets these findings through when the dir they name is a left-out dir of the
# same sitting (the details are session_check.py check_pair's); a payload without its anchor
# phase, or an anchor phase no payload names, still holds
SUBSET_LINKS = (("pair-incomplete", re.compile(r"^payload (\S+) is neither committed nor in this set$"),
                 "a payload of the same anchor phase"),
                ("reference-uncommitted", re.compile(r"^admission reference (\S+) is neither committed nor in this set$"),
                 "the admission reference of {dir}"))
# what a person does about a finding (docs/session-check-v1.md "Rules")
MARKED = "marked, not held: "      # scripts/night_report.py finds the checker's marks by these words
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
    "beside-pair": "a new release's capture without a pair that counts: move it into the campaign's beside/ folder; the "
                   "pinned cells stand as they are",
    "failures": "read FAILURES.txt and the cell's log: re-run the cell, or commit by hand with the reason",
    "left-out": "a release beside the pinned one was left out part way: nothing, its next run is judged by itself",
    "flagged": "LEVEL: a targeted retake; DEGENERATE: a reply of broken characters, never quote the rate (job doc §5)",
    "text-fail": "read the stored text of the failing runs before the numbers enter the record (fairness-rules §12)",
    "new-form": "the first runs of their kind: build ./bench page with them and read its numbers, orders and colours, then "
                "python3 scripts/record_forms.py DIR --allow --new-kind, commit the list, post again",
    "row-unknown": "a column that says which row the run belongs to is empty: repair the program that measured it, and measure again",
    "unknown-flag": "say in TABLE of scripts/run_flags.py whether the flag ends the run (read the run's log), commit that line, post again",
    "engine-stamp": "the records stamp an engine off the pin registry: a pin bump (a person decides) or a stale registry",
    "pin-drift": "an older LiteRT-LM release than another platform's pin that day: bump this platform's pin (a person decides) and re-measure; never allow-listed",
    "protocol-off": "a LiteRT-LM headline cell off the protocol (context 2048; the protocol cell 1024 / 256): re-measure it at the protocol; never allow-listed",
    "prompt-tokens": "the prompt did not reach the engine whole: read the run's log (Prefill Turn 1) and the bundle's chat template",
    "cell-moved": "measure the row again and check the processor, prompt cache, heat and load if the change persists",
    "another-device": "records of another phone or Mac are in the dir: set them aside; the row's older number would stand again without a word",
    "another-bundle": "the Core AI folder holds another export than last time under the same id: put the right one back and measure again, "
                      "or give the new export an id of its own; an allow-list line when the row is meant to go on with the new one",
    "sitting-time": "the device's clock was wrong, or records of another day are in the dir: find out which before a number counts",
    "same-pass-twice": "one pass was imported twice: remove the second copy, or it counts as a pass of its own",
    "first-pass-counts": "fewer than three passes and none marked as the first, so a cold one can be the number: read the runner's log, or measure it again",
    "launches-overlap": "two engines ran at the same time: re-measure both cells",
    "launches-apart": "measure the row again and check the logs for a failed attempt or other work during a launch",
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
    "engine-part": "a llama.cpp run took its CPU part from another build's folder on the phone, or a row beside the pinned build does not say where from (the record's engineParts), and the record carries no flag for it: the number would pass for the build's; run the row again from the build's own folder",
    "gpu-kernels-builtin": "a llama.cpp GPU row without Qualcomm's kernel library, though its build brings it (the record's gpuKernelLibrary): put lib/libadreno-opencl-kernels.so of the release beside libggml-opencl.so on the phone (android/README.md) and re-measure the cell",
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


def run_hooks(top, index, msg_file, timeout=300):
    """The pre-commit and commit-msg hooks against the index being committed, as `git commit`
    runs them (git hook run: core.hooksPath and a missing hook are git's business) -> None, or
    the refusing hook's output. An old git without `git hook run` (exit 129) leaves the guard to
    REFUSED_WORDS above."""
    for hook, extra in (("pre-commit", []), ("commit-msg", ["--", msg_file])):
        rc, out = git(top, "hook", "run", "--ignore-missing", hook, *extra, index=index, timeout=timeout)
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
    if not refused:
        message = Path(msg_file).read_text() if os.path.isfile(msg_file) else ""
        refused = other.guard(top, head, tree.strip(), message)
    if refused:
        return None, refused
    rc, new = git(top, "commit-tree", tree.strip(), "-p", head, "-F", msg_file)
    if rc != 0:
        return None, f"commit-tree failed: {short(new, 200)}"
    return new.strip(), None


HOOK_STOPS = "the pre-push check stops it: "       # a ledger note with these words: a sitting to post again (stopped_sittings)


def reason_lines(out):
    """The lines of what a hook or a refused push said that give the reason: from the first that says it stops on, else the
    last ones, without git's own closing lines. The one with which the remote refuses a push comes first: the post goes by its
    "rejected]", and the address before it can be longer than this short text."""
    lines = [ln for ln in out.splitlines() if ln.strip() and not ln.startswith(("hint:", "error: failed to push"))]
    at = next((i for i, ln in enumerate(lines) if re.search(r"\bstop", ln, re.I)), max(len(lines) - 4, 0))
    return short("\n".join(sorted(lines[at:at + 4], key=lambda ln: "rejected]" not in ln)), 400)


def puts_in_order(text, path=""):
    """Whether TEXT (a paragraph, a table's line, a row) says which runtime is faster."""
    # A program writes these rows. A session's name in one cell can hold a runtime, and another cell a percentage, of the battery for
    # example: each cell is read by itself, however many there are. "place" is the processor here.
    if path in renew_lines.TABLES and path.endswith(".tsv"):
        row = text.split("\t")
        return bool({c.strip(" *`").lower() for c in row} & (ORDER_COLUMN - {"place"})) or any(map(puts_in_order, row))
    names = {m.lastgroup for m in RUNTIMES.finditer(text)}
    cells = [c.strip(" *`").lower() for c in re.split(r"[|,\t]", text)]
    if path == "devices/sittings-differ.json" and text.strip().startswith('"_doc":'):
        cells = []  # prose about the processor ("place"), not column headings
    return bool(ORDER_HEADING.match(text) or len(cells) > 1 and ORDER_COLUMN & set(cells)
                or names and ORDER_OF_ALL.search(text) or len(names) > 1 and ORDER_OF_TWO.search(text))


def paragraphs(lines):
    """Neighbouring lines of one paragraph as one text; a heading, a table's line and a list item each begin a new one."""
    out, more = [], False
    for ln in map(str.strip, lines):
        if more and ln and not re.match(r"[#|>]|[-*+] |\d+\. ", ln):
            out[-1] += " " + ln
        elif ln:
            out.append(ln)
        more = bool(ln) and not re.match(r"[#|]", ln)
    return out


def without_old(row, gone):
    """A row of the summary without the sentences that a row it replaces had already (GONE: the cells of the rows that went). Every
    run that is added reckons numbers of older rows anew, and such a row brings the old words of its record along."""
    cells = next(csv.reader([row]), [])
    return ",".join("" if c in gone and (ORDER_OF_ALL.search(c) or ORDER_OF_TWO.search(c)) else c for c in cells)


def added_texts(repo, sha, paths):
    """[(path, text)] of what the commit adds to PATHS and of its message: paragraphs in Markdown, lines elsewhere, and of a row of the
    summary what it did not say before."""
    def said(*args):
        p = subprocess.run(["git", "-C", repo, "-c", "core.quotePath=false", "--literal-pathspecs", *args], capture_output=True, env=git_env(), timeout=300)
        if p.returncode:
            raise RuntimeError(f"git {args[0]}: {short(p.stderr.decode('utf-8', 'replace'), 120)}")
        return p.stdout.decode("utf-8", "replace")
    out, path, inside, block = [("the message", t) for t in paragraphs(said("show", "-s", "--format=%B", sha).splitlines())], "", False, []
    gone = {}
    diff = said("diff-tree", "--root", "-m", "-p", "-r", "--no-commit-id", "--no-renames", "--no-ext-diff", "--no-color", "--text", "--unified=0", sha,
                "--", *paths) if paths else ""
    for ln in [*diff.split("\n"), "@@"]:
        if inside and ln.startswith("+"):
            block.append(ln[1:])
            continue
        out += [(path, t) for t in (paragraphs(block) if path.lower().endswith((".md", ".markdown")) else block)]
        if inside and ln.startswith("-") and os.path.dirname(path) == SUMMARY_REL and path.endswith(".csv"):
            gone.setdefault(path, set()).update(next(csv.reader([ln[1:]]), []))
        block, inside = [], inside and not ln.startswith("diff --git ") or ln.startswith("@@")
        if not inside and ln.startswith("+++ "):
            path = ln[6:].rstrip("\t")
    return [(path, without_old(t, gone[path]) if path in gone else t) for path, t in out]


def ranks_runtimes(repo, commits):
    """Why these commits of the post are not for this repository, else None. They hold files in the folders of the runs and what
    build_summary.py writes, no standings, page or picture among them, and no added text that puts runtimes in order. A table that
    lists the runs of several runtimes with their numbers is a record: it passes."""
    for sha in commits:
        try:
            why = other.guard(repo, sha + "^", sha)
            if why:
                return why
            paths = sorted(commit_paths_changed(repo, sha))
            alone = results_commit(repo, sha)       # the tables and the counts of right answers each go out in a commit of their own
            if set(paths).intersection(renew_lines.TABLES) and not alone:
                return "only a separate renewal may commit the comparison tables"
            for path in paths:
                if path in renew_lines.TABLES or (alone and path == ANSWERS_LIST):
                    continue
                if alone and count_path(path):
                    if why := count_fault(repo, sha, path):
                        return why
                    continue
                if os.path.dirname(path) != SUMMARY_REL and not re.match(r"results/raw/[^/]+/.", path):
                    return f"a post commits its runs and the summary alone ({path})"
                if STANDINGS_FILE.search(path) or SHOWN_FILE.search(path):
                    return f"a post commits no standings, no page and no picture ({path})"
            for path, text in added_texts(repo, sha, [p for p in paths if OUR_TEXT.search(p) or p in renew_lines.TABLES]):
                if puts_in_order(text, path):
                    text = re.sub(r"[()]", " ", text.replace(";", ","))
                    return f"it puts runtimes in order, and this repository publishes no ranking ({path}: {short(text, 160)})"
        except (OSError, RuntimeError, ValueError, csv.Error, subprocess.SubprocessError) as e:
            return f"whether it puts runtimes in order could not be read ({sha[:8]}: {short(str(e), 160)})"
    return None


def hook_says(top, sha):
    """What ranks_runtimes() says of the commits origin does not have, else all the pre-push hook says when it stops `sha`, asked with
    the line git gives it at the push, else None. None as well when the hook gives no answer in time, and with a git that runs no
    hook by itself (exit 129): the push decides then."""
    base = rev(top, f"refs/remotes/origin/{PUSH_BRANCH}")
    if base:    # from where these commits left main: they are replayed onto its tip before they go out, and a line that main has dropped since is not theirs
        rc, left = git(top, "merge-base", base, sha)
        base = left.strip() if rc == 0 and left.strip() else base
    rc, new = git(top, "rev-list", f"{base}..{sha}") if base else (0, sha)
    why = ranks_runtimes(top, new.split()) if rc == 0 else None
    if why:
        return why
    base = base or "0" * 40
    url = git(top, "remote", "get-url", "--push", "origin")[1].strip()
    with tempfile.NamedTemporaryFile("w", suffix=".refs") as refs:
        refs.write(f"{sha} {sha} refs/heads/{PUSH_BRANCH} {base}\n")
        refs.flush()
        rc, out = git(top, "hook", "run", "--ignore-missing", f"--to-stdin={refs.name}", "pre-push", "--", "origin", url,
                      timeout=600)
    return None if rc in (0, 127, 129) else out.strip() or f"exit {rc}"


def push_stopped(top, head, new):
    """hook_says(new), asked before the branch moves: a commit the hook stops lies under every later push from this checkout,
    the other devices' too. None when it stops `head` already: an older commit's doing."""
    said = hook_says(top, new)
    if not said or hook_says(top, head):
        return None
    log(f"the pre-push check stops {new[:8]}: {reason_lines(said)}")
    return said


def commit_index(top, index, head, branch, msg_file, reset_paths, pushes=False):
    """Commit the tree of `index` on top of `head` and move `branch` there only if it is still at
    `head` (update-ref compare-and-swap) -> (new sha, None, None) or (None, why, all the hook said
    when it is the hook that stops it). The checkout's own index then takes the new HEAD's entries for
    `reset_paths` (git reset -- <paths>): every other staged entry, every untracked file and the working
    tree are left as they are. `pushes`: the commit is to be pushed next, so one that the push would
    stop is not made (push_stopped)."""
    new, why = make_index_commit(top, index, head, msg_file)
    if not new:
        return None, why, None
    stopped = push_stopped(top, head, new) if pushes else None
    if stopped:
        return None, HOOK_STOPS + reason_lines(stopped), stopped
    subject = Path(msg_file).read_text().split("\n", 1)[0]
    rc, out = git(top, "update-ref", "-m", "commit: " + subject[:200], f"refs/heads/{branch}", new, head)
    if rc != 0:
        return None, f"moved: {short(out, 200)}", None
    rc, out = git(top, "reset", "-q", "--", *reset_paths)
    if rc != 0:
        log(f"WARN the index was not updated for the committed paths (git status shows them staged "
            f"as removed until `git reset -- <paths>`): {short(out, 200)}")
    return new, None, None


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


def checkout_here():
    """The checkout this command was typed in (--left names no dir)."""
    rc, out = git(os.getcwd(), "rev-parse", "--show-toplevel")
    if rc != 0:
        raise Usage(f"--left: {os.getcwd()} is in no git checkout")
    return os.path.realpath(out.strip())


def load_switch(path):
    """ops/autopilot/switch.json with the checkout's own switch.local.json on top (scripts/switches.py): push_bench /
    push_page / publish / held_rows, page_repo (none = no page step), and not_sent, the ledger's words when the bench push is off."""
    try:
        read = switches.read(path)
    except ValueError as e:
        raise Usage(str(e))
    sw = {k: read.values[k] for k in (*SWITCH_KEYS, ROWS_KEY)}
    repo = read.values["page_repo"]
    sw["page_repo"] = os.path.realpath(os.path.expanduser(repo)) if repo else None
    sw["not_sent"] = switches.not_sent(path)
    return sw


def files_of(top, d):
    """The files a commit of dir d would carry (tracked, or untracked and not ignored)."""
    route = other.route(top)
    if route and route.owns(d):
        return other.files(top, d)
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


def app_forms():
    """(pattern, replacement) for the ids of our own apps: com.<who built it>.llmbench -> com.USER.llmbench, the form the
    stored logs have. No program reads the id from a log."""
    return [(re.compile(r"\bcom\.(?!(?:USER|example)\.)[A-Za-z0-9_-]+(?=\.(?:llmbench|asrbench|litertbenchmark)\b)"), "com.USER")]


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
    (device_forms), the builder's part of our apps' ids by USER (app_forms) and a logcat's short links by <link> (LOGCAT_FORMS) in the dirs' text files (a binary file — NUL in its
    first 8 KB — or one over 20 MB is left as it is; a symlink is never followed). -> (files
    changed, places, files left as they were because the change was not names-only)."""
    forms = (name_forms(user) if user and user != "USER" else []) + device_forms() + app_forms()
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

def main_allow_list(top, tmp):
    """The allow-list to check with -> a file, or None (the checker's default): the dirs' checkout's own, and when that
    checkout could not be moved to origin/main, main's. A pushed line counts from the push on, not from the checkout's next
    fast-forward. A checkout with lines of its own (ahead of main, or edited) keeps them and takes main's
    too."""
    target = rev(top, f"refs/remotes/origin/{PUSH_BRANCH}")
    path = os.path.join(top, ALLOW_REL)
    try:
        with open(path) as fh:
            own = fh.read()
    except OSError:
        path, own = None, ""
    if not target or target == rev(top, "HEAD"):
        return path
    rc, theirs = git(top, "show", f"{target}:{ALLOW_REL}")
    if rc != 0 or theirs == own:
        return path
    behind = (git(top, "merge-base", "--is-ancestor", "HEAD", target)[0] == 0
              and git(top, "diff", "--quiet", "HEAD", "--", ALLOW_REL)[0] == 0)
    if not behind:
        have = set(own.splitlines())
        theirs = own.rstrip("\n") + "\n" + "".join(ln + "\n" for ln in theirs.splitlines() if ln not in have)
    merged = os.path.join(tmp, "allow-list.tsv")
    with open(merged, "w") as fh:
        fh.write(theirs)
    try:
        load_allow_list(merged)
    except ValueError as e:
        log(f"allow-list: origin/{PUSH_BRANCH}'s does not read, the checkout's is used: {short(e, 160)}")
        return path
    log(f"allow-list: read from origin/{PUSH_BRANCH} {target[:8]} (the checkout is not there)")
    return merged


def check(top, dirs, user, tmp, screen=True, allow=None):
    """scripts/session_check.py over the dirs -> its JSON (dirs[], summary); Usage on its exit 2.
    screen False (--dry-run): --no-text-screen, the checker writes no text_screen.json and judges
    the dirs as if it had (its output says "would write")."""
    out = os.path.join(tmp, "check.json")
    # --user "" turns the checker's user-name rule off (make_context)
    cmd = [sys.executable, CHECKER] + [os.path.join(top, d) for d in dirs] + ["--json", out, "-q",
                                                                              "--user", user or ""]
    if allow:
        cmd += ["--allow-list", allow]
    for d in dirs:      # a row that stayed back is this step's business still: the file's own word for it is for those who read the public data
        cmd += ["--not-here", f"{os.path.basename(d)}=0"]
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


def live_findings(r):
    """The findings that count: neither excused by the allow-list nor waived."""
    return [f for f in r["findings"] if not f.get("allowed_by") and not f.get("waived")]


PIN_RULES = ("engine-stamp", "pin-drift")       # the checker's rules that the version pins decide


def waive_pins(top, results):
    """Let through what the version pins say of a dir that lies here as a post committed it: it passed them before that. Pins that moved
    since count from their commit's date on, which can lie before the first run of a sitting that was measured on the ones before: such
    a sitting, committed and not pushed, would be held when it is posted again. -> [(dir, its rules)]"""
    out = []
    for r in results:
        found, rel = [f for f in r["findings"] if f["rule"] in PIN_RULES and not f.get("allowed_by")], "results/raw/" + r["name"]
        last = git(top, "log", "-1", "--format=%H", "--", rel)[1].strip() if found else ""
        if last and results_commit(top, last) and git(top, "status", "--porcelain", "--", rel, f":(exclude){rel}/{REVIEW}") == (0, ""):
            for f in found:
                f["waived"] = "committed as it is, and judged by the version pins before that"
            out.append((r["name"], sorted({f["rule"] for f in found})))
    return out


def verdict_of(r):
    live = live_findings(r)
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


def persons_review(top, d):
    """Whether a dir has a REVIEW.md that a person wrote: one without the mark of this step's own."""
    return os.path.exists(os.path.join(top, d, REVIEW)) and not own_review(top, d)


def review_check(top):
    """The scripts tree and the contents of the checkout's switch files."""
    path = os.path.join(top, SWITCH_REL)
    digest = hashlib.sha256()
    for name in (path, switches.own_path(path)):
        try:
            data = Path(name).read_bytes()
        except OSError:
            digest.update(b"-")
        else:
            digest.update(str(len(data)).encode() + b":" + data)
    return f"{REVIEW_CHECK}{rev(top, 'HEAD:scripts') or '-'} {digest.hexdigest()} -->"


def reviewed_with(top, d):
    """What review_check() said when this program wrote the dir's REVIEW.md, "" for any other file and for one without that line."""
    try:
        with open(os.path.join(top, d, REVIEW), errors="replace") as fh:
            first, second = fh.readline().strip(), fh.readline().strip()
    except OSError:
        return ""
    return second if first == REVIEW_MARK and second.startswith(REVIEW_CHECK) else ""


def write_reviews(top, dirs, results, verdicts, why, said=None):
    """REVIEW.md in every dir of a sitting that was not committed: its findings with what a
    person does, the other dirs' verdicts, how to post again. A person's own REVIEW.md stays as it is.
    `said`: all the pre-push hook said."""
    by_name = {r["name"]: r for r in results}
    stamp = datetime.datetime.now().astimezone().strftime("%Y-%m-%d %H:%M %Z")
    names = [os.path.basename(d) for d in dirs]
    mark = review_check(top)
    for d, name in zip(dirs, names):
        if persons_review(top, d):
            continue
        r = by_name.get(name, {"findings": []})
        v = verdicts.get(name, "?")
        L = [REVIEW_MARK, mark, f"# REVIEW: {name} — {v}", "",
             f"Held by scripts/dashboard_post.py at {stamp}: nothing of this sitting was committed.",
             "", "Why: " + why, "", "The dirs of this post: " + ", ".join(f"{n} {verdicts.get(n, '?')}" for n in names),
             ""]
        if said:
            L += ["What the pre-push check said:", "", *("    " + ln for ln in said.splitlines()), "",
                  "While this file is here, the post step also tries the sitting again once a day after another one goes out.",
                  "Take the file away, or put a note of your own in its place, and the sitting stays back.", ""]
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
    """A REVIEW.md this step wrote at an earlier hold goes once the commit stands (a person's own
    REVIEW.md, without the mark, stays). Not before: a post that is killed in between leaves the
    sitting held, with its note, and it is posted again (stopped_sittings)."""
    for d in dirs:
        if own_review(top, d):
            os.remove(os.path.join(top, d, REVIEW))


# ---------------------------------------------------------------- the commit's tree

def build_tree(top, head, dirs, tmp, back=(), also=()):
    """HEAD + the dirs in a temp index, exported to <tmp>/tree, results/summary rebuilt there by
    the tree's own build_summary.py and put back into the temp index (CLAUDE.md: the summary
    only as rebuilt from the git index; this index holds nothing else) ->
    (index, tree dir, lines before, lines after). `back`: files of the dirs that stay out (a held
    row's; one HEAD holds already is never taken away); `also`: files outside the dirs that go in."""
    index, tree = os.path.join(tmp, "index"), os.path.join(tmp, "tree")
    notes_here = [f":(exclude){d}/{REVIEW}" for d in dirs if own_review(top, d)]       # of an earlier hold: never in the commit
    rc, have = git(top, "ls-tree", "-r", "-z", "--name-only", head, "--", *dirs, *also) if back or also else (0, "")
    if rc != 0:
        raise RuntimeError(f"git ls-tree failed: {short(have, 300)}")
    have = set(have.split("\0"))
    also = [p for p in also if p in have or os.path.exists(os.path.join(top, p))]
    out_of_it = sorted(set(back) - have)
    for args in ([["read-tree", head], ["add", "--"] + list(dirs) + also + notes_here]
                 + [["update-index", "--force-remove", "--"] + out_of_it[i:i + 200] for i in range(0, len(out_of_it), 200)]):
        rc, out = git(top, *args, index=index)
        if rc != 0:
            raise RuntimeError(f"git {args[0]} failed: {short(out, 300)}")
    lines_a, lines_b = rebuild_summary(top, index, tree, head)
    return index, tree, lines_a, lines_b


def held_in_summary(tree, head_text, stays):
    """The rebuilt summary's rows of the rows that stay out (`stays`: {campaign dir: ({file}, {group})}), or []: the last
    look before the commit, on what the page will read. A row HEAD's summary had already is not this commit's."""
    old, out = {r.get("source") for r in csv.DictReader(io.StringIO(head_text))}, []
    with open(os.path.join(tree, SUMMARY_CSV), encoding="utf-8", newline="") as fh:
        for r in csv.DictReader(fh):
            files, groups = stays.get(os.path.basename(r.get("campaign") or ""), ((), ()))
            if r.get("source") in old and r.get("source"):
                continue
            if r.get("source") in files or held.row_group(r.get("runtime"), r.get("model_id"), r.get("task")) in groups:
                out.append(f"{r.get('runtime')} {r.get('model_id')} {r.get('task')} ({r.get('source')})")
    return out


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
    if other.route(top):
        return other.rebuild(top)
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


def public_dirs(top, pushes=True):
    """The campaign dirs that are public: those of origin/main as this checkout last read it. What is committed here and not pushed
    yet (a hold, no network) is not among them. A checkout that does not push, or knows no origin/main: those of its index that are
    not held. None: git cannot list them."""
    main = f"refs/remotes/origin/{PUSH_BRANCH}"
    main = main if pushes and rev(top, main) else None
    rc, out = git(top, *(("ls-tree", "-z", "--name-only", main, "results/raw/") if main else ("ls-files", "-z", "-c", "--", "results/raw")), timeout=60)
    if rc != 0:
        return None
    names = {p.split("/", 3)[2] for p in out.split("\0") if p}
    return names if main else names - set(held_since(top, names))


def can_be_named(top, name, dirs):
    """Whether a public message may name this campaign dir: it is public, or it goes out with this commit (`dirs`) or with those that
    wait here and nobody holds."""
    if name in map(os.path.basename, dirs) or name in (public_dirs(top) or ()):
        return True
    main = rev(top, f"refs/remotes/origin/{PUSH_BRANCH}")
    commits = main and local_results(top, main, "HEAD")[1] or []
    stay = staying(top, commits)
    return name in campaigns_of(c for c in commits if c not in stay)


def sitting_facts(top, dirs, results=None, back=(), less=None):
    """What the commit message says, read from the dirs: SESSION.json (device, cells, times, the
    admission), the records (hand-run dates and devices, engine stamps, the text check, CPU caps)
    and the checker's results (campaign kind and text screen). `back`: files that stay out, `less`: {campaign dir: how many
    of its measured rows those are}."""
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
        for path, rec in load_records(os.path.join(top, d)):
            if rec is None or os.path.relpath(path, top) in back:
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
    ref = reference_of(anchors[0]) if anchors else ""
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
        # a list with its own anchor rows (session_check.NO_ANCHOR_PHASE): what they read at its end
        "own_anchor": next((s["own_anchor"] for s in payloads if s.get("own_anchor")), None),
        "in_no_table": [(s.get("cells") or "?", s["reason"]) for s in payloads if s.get("spread_only")],
        "units": len(units),
        # a machine of its own (session_check.HOST_PLATFORMS): the runs its job made again, the rows it left out
        "host": any(s.get("platform") in HOST_PLATFORMS for s in payloads),
        "repeated": sum(s.get("repeated_runs") or 0 for s in payloads),
        "left_out": sum(len(s.get("gate_deferred") or []) for s in payloads if s.get("platform") in HOST_PLATFORMS),
        "cells": [(s.get("cells") or "?", s["cells_with_records"] - (less or {}).get(os.path.basename(s.get("campaign") or ""), 0)
                   if isinstance(s.get("cells_with_records"), int) else None, s.get("cells_expected")) for s in payloads],
        "anchor": anchors[0] if anchors else None,
        "reference_public": bool(ref) and can_be_named(top, ref, dirs),
        "anchor_phase": os.path.basename((payloads[0] if payloads else {}).get("anchor_phase") or ""),
        "payload_ratios": [primary_anchor(s).get("ratio") for s in payloads],
        "failures": [ln for d in dirs for ln in read_lines(os.path.join(top, d), "FAILURES.txt")],
        "flagged": flagged,
        "deferred": [ln for d in dirs for ln in read_lines(os.path.join(top, d), "GATE_DEFERRED.txt")],
        "skipped": [ln for d in dirs for ln in read_lines(os.path.join(top, d), "SKIPPED.txt")],
        "screen": screen_facts(results),
        "fell": sum(len(r.get("fell") or []) for r in results or []),   # session_check.py check_fell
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


def reference_of(session):
    """The campaign dir that a session's primary anchor was judged against, or ""."""
    return os.path.basename((primary_anchor(session).get("reference") or {}).get("campaign") or "")


def anchor_text(f):
    if f.get("ddp"):
        return ddp_text(f)
    if f.get("own_anchor"):
        return f["own_anchor"]
    if f.get("host"):
        return ("no session anchor: a run something else disturbed is made again, "
                f"{f['repeated']} here")
    a = f["anchor"]
    if a is None:
        return f"anchor phase {f['anchor_phase'] or '?'} committed before"
    p = primary_anchor(a)
    thermal = ", ".join(p.get("thermal") or []) or "?"
    ref = reference_of(a)
    if p.get("ratio") and ref:
        text = (f"anchor admitted at ratio {p['ratio']:.3f} to "
                f"{f'reference {ref}' if f['reference_public'] else 'an earlier run'}, thermal {thermal}")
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
    caps = "" if f.get("host") else f"; {caps}"     # the cap mark is Android's
    fails = f["failures"]
    fail_text = ("none" if not fails else "; ".join(short(x, 90) for x in fails[:2])
                 + (f" and {len(fails) - 2} more" if len(fails) > 2 else ""))
    subject, sitting = message_subject(f)
    msg = f"results {subject}, {arms}: {sitting}; {text}{caps}; FAILURES: {fail_text}"
    if f.get("fell"):
        msg += f"; reply fell in {f['fell']} of {f['runs']} runs (`reply_fell.json`; they count, marked, and give no order)"
    retries = [ln for ln in f["flagged"] if not ln.startswith("BUSY ") and not re.search(r"\b(LEVEL|DEGENERATE|GATE_ERROR)\b", ln.partition(" retry=")[2] or ln)]       # first= was taken out
    if retries:
        msg += f"; spread-check retries kept: {len(retries)} (`FLAGGED.txt`)"
    no_tool = [ln for ln in f.get("deferred") or [] if " verdict=NO_TOOL " in ln]
    if len(f.get("deferred") or []) > len(no_tool):
        msg += (f"; spread-check re-runs deferred at release_by: {len(f['deferred']) - len(no_tool)} (`GATE_DEFERRED.txt`; "
                "quarantined, taken at a later run this week)")
    if no_tool:
        msg += f"; not run, the engine was not on the phone: {len(no_tool)} (`GATE_DEFERRED.txt`)"
    if f.get("left_out"):
        msg += f"; rows left out for a later run this week: {f['left_out']} (`SESSION.json` gate_deferred)"
    if f["skipped"]:
        msg += f"; SKIPPED: {len(f['skipped'])} lines"
    if f.get("in_no_table"):
        msg += "; in no table: " + ", ".join(f"{quote_matrix(name)} ({why})" for name, why in f["in_no_table"])
    if f.get("rows_back"):
        msg += "; held back: " + ", ".join(f"{row} ({why})" for row, why in f["rows_back"])
    if f.get("rows_in"):
        msg += "; held back before and in now: " + ", ".join(f"{row} of {name}" for row, name in f["rows_in"])
    if waived:
        left = collections.OrderedDict()
        for _, name, what in waived:
            if what not in left.setdefault(name, []):
                left[name].append(what)
        msg += "; not in this commit (--allow-subset): " + ", ".join(
            f"{n} ({', and '.join(w)})" for n, w in left.items())
    if lines_a is None:
        return public_text(msg) + "\n"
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
    """The page host of this checkout, from its LOCAL_PATHS_REL -> (its settings, None); (None, None) without PAGE_HOST_KEYS: a post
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
    if not any(k in doc for k in PAGE_HOST_KEYS):
        return None, None
    folder = r"(?:~|/[A-Za-z0-9._-]+)(?:/[A-Za-z0-9._-]+)+"
    host = {}
    for name, key, form in (("name", "page_host", r"[A-Za-z0-9][A-Za-z0-9._@-]*"), ("folder", "page_host_dir", folder),
                            ("clone", "page_clone", folder), ("records", "page_records", folder),
                            ("quiet", "page_host_quiet", r"(?:/[A-Za-z0-9._-]+)+"),
                            ("timing", "mac_timing_lock", r"(?s).+")):
        value = doc.get(key)
        if name == "records" and value is False:
            host[name] = False
        elif name == "records" and value == "":
            host[name] = None
        elif value is None and name in ("quiet", "timing", "records"):
            host[name] = None
        elif not isinstance(value, str) or not re.fullmatch(form, value) or ".." in value:
            return None, f"{key} in {LOCAL_PATHS_REL} " + ("is missing" if value is None else "cannot be used")
        else:
            host[name] = os.path.expanduser(value) if name in ("clone", "timing", "records") else value
    if "page_last_look" in doc:
        program = doc["page_last_look"]
        if not isinstance(program, str) or not re.fullmatch(folder, program) or ".." in program:
            return None, f"page_last_look in {LOCAL_PATHS_REL} cannot be used"
        program = os.path.expanduser(program)
        if not os.path.isfile(program) or not os.access(program, os.X_OK):
            return None, f"page_last_look in {LOCAL_PATHS_REL} cannot be used"
        host["last_look"] = program
    for name, key, default, least, most in (("gap", "page_host_min_gap_minutes", PAGE_HOST_GAP_MIN, 0, 1440),
                                            ("limit", "page_host_limit_minutes", PAGE_HOST_LIMIT_MIN, 1, 360),
                                            ("jobs", "page_host_jobs", PAGE_HOST_JOBS, 1, 12)):
        value = doc.get(key, default)
        if type(value) is not int or not least <= value <= most:
            return None, f"{key} in {LOCAL_PATHS_REL} is not a number " + "of minutes " * (name != "jobs") + f"from {least} to {most}"
        host[name] = value if name == "jobs" else value * 60       # the others in seconds
    if host["records"]:                                             # the job empties <page_clone>.work at every start
        records, own = os.path.realpath(host["records"]), [os.path.realpath(host["clone"] + end) for end in ("", ".work")]
        if any(os.path.commonpath((records, p)) in (records, p) for p in own):
            return None, f"page_records in {LOCAL_PATHS_REL} lies in the job's own folder"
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
    sha, why, _ = commit_index(repo, index, head, branch, msg_file, ["dist"])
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
    base = [tuple(r.get(k) or "" for k in ("device", "arm", "model_id", "task", "artifact_file"))
            + prompt_of_record(r) for r in rows]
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


RED_LIMIT_S = 600
RED_BROKE = re.compile(r"(?:^|; )(?:earlier posts, )?red: error(?: \((.*))?")
RED_WORKED = re.compile(r"(?:^|; )red: (?!skipped)")
UNSEEN = 4          # the exit code of a post whose results are out and in which nobody looked for a drop
NO_DROPS = "no drop in speed was looked for in these results"
RED_DAYS = 7        # as old as a second run may get before the week has measured the cell again (regression_watch.RETAKE_MAX_AGE_DAYS)


def not_looked(row):
    """Why nobody looked for a drop in what the post of this ledger line sent out: the words of the check's error, or what ended
    the post between its commit and the check. "" when somebody did, or when nothing went out."""
    note = row.get("note") or ""
    m = RED_BROKE.search(note)
    if m:
        words = (m.group(1) or "it ended with an error").split("); ")[0]
        return words[:-1] if words == m.group(1) and words.endswith(")") else words
    if not row.get("bench_commit") or re.search(r"(?:^|; )red: ", note):
        return ""
    m = re.search(r"(?:^|; )(error: [^;]*|page held: [^;]*)", note)
    return m.group(1) if m else "the post ended before it"


def unlooked(rows):
    """[(ledger line, why)], the oldest first: the posts nobody looked for a drop in (not_looked), since the last one whose check
    worked. That one looked into those before it as well (answer_earlier). The morning check and the weekly job ask this too."""
    out = []
    for r in reversed(rows):
        why = not_looked(r)
        if why:
            out.insert(0, (r, why))
        elif RED_WORKED.search(r.get("note") or ""):
            break
    return out


def ledger_rows(top, since=""):
    """The post's ledger lines that began at `since` (YYYY-MM-DD HH:MM:SS) or later, the oldest first."""
    path = os.path.join(top, LOG_REL, LEDGER_NAME)
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8", errors="replace", newline="") as fh:
        return [r for r in csv.DictReader(fh, delimiter="\t", quoting=csv.QUOTE_NONE) if (r.get("started") or "") >= since]


def unanswered(top, now=None):
    """The sittings nobody looked for a drop in since the last post whose check worked (unlooked), as
    red_step takes them: the weekly ones together, each second run by itself (its presence keeps the check from queueing any).
    A check looks at the sittings it is given alone, so a drop of such a night would never get its second run."""
    weekly, seconds = [], []
    since = ((now or datetime.datetime.now()) - datetime.timedelta(days=RED_DAYS)).strftime("%Y-%m-%d %H:%M:%S")
    for r, _ in unlooked(ledger_rows(top, since)):
        dirs = (r.get("dirs") or "").split()
        if any(re.search(r"-retake(-|$)", d) for d in dirs):
            seconds.append(dirs)
        else:
            weekly += dirs
    return [weekly] * bool(weekly) + seconds


def answer_earlier(top, tree, notes, tmp):
    """After a check that worked, by its note: the same for the sittings of the posts before it that had none."""
    if any(map(RED_BROKE.search, notes)) or not any(map(RED_WORKED.match, notes)):
        return
    for dirs in unanswered(top):
        note, _ = red_step(top, tree, None, dirs, False, tempfile.mkdtemp(dir=tmp))
        notes.append(f"earlier posts, {note}")
        log(notes[-1])


def red_step(top, tree, page_out, dirs, dry, tmp):
    """The red segment (docs/dashboard-autopilot-v1.md §8): the commit's own tree's
    scripts/regression_watch.py over its summary with this sitting's dirs -> (ledger note, page_equal).
    The state it writes (retakes, bisect requests, drafts) goes under this checkout's
    logs/dashboard-job/. Only an equal comparison lets the page commit proceed."""
    if not page_out:
        tree = other.red_tree(top, tree, dirs, tmp)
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
        # the builds are looked for in this checkout: the commit's tree has none
        p = subprocess.run(cmd, cwd=tree, capture_output=True, text=True, errors="replace", timeout=RED_LIMIT_S,
                           env={"BENCH_ANDROID_BIN_DIR": os.path.join(top, "android", "bin"), **os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
        rc, text = p.returncode, ((p.stdout or "") + (p.stderr or "")).strip()
    except subprocess.TimeoutExpired:
        return f"red: error (regression_watch.py ran past {RED_LIMIT_S} s)", False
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
                worse, files = sum(bool((x.get("said") or {}).get("worse")) and not x.get("file_changed") for x in doc.get("red") or ()), cmp["red"].get("other_file")
                parts.append(f"page and bench agree ({cmp['red']['page']} red points, {worse} of them worse by ./bench digest"
                             + (f", {files} more with another model file, not called red)" if files else ")"))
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


def held_retakes(top, names, rules):
    """Tells the watch that the sitting of these folders is held: its retakes, done for the job, are measured again -> the notes."""
    import regression_watch as watch
    try:
        return watch.held_retakes(os.path.join(top, LOG_REL), names, f"its sitting is held ({', '.join(rules)})")
    except (watch.Config, OSError, ValueError, KeyError, TypeError, AttributeError) as e:
        return [f"its retakes stay as they are: {short(str(e), 160)}"]


# ---------------------------------------------------------------- what the pre-push hook stops

STEPS_NAME = "held-rows-steps.json"      # what the commits that origin does not have yet changed in the rows' state
AGAIN_S = 1200      # start no more posts of held sittings once the retries took this long


def off_main(top, branch, own=()):
    """Results commits that nobody has and that the pre-push hook stops go off `branch` again, the newest first, until it lets
    the rest through: they would lie under every later push of this checkout and keep it from following origin/main. The
    files stay where they are, untracked, each sitting gets its REVIEW.md and a ledger line. -> (the note's words when the
    sitting `own` is the one it stops, else None; the names of the sittings that only lay above it, to be posted again now).
    Origin is asked first who has them: a commit it has under files that are untracked here would stop every later fast-forward."""
    off, said = [], None
    if not git(top, "rev-list", "-1", f"refs/remotes/origin/{PUSH_BRANCH}..HEAD")[1].strip() or fetch_main(top)[0] != 0:
        return None, []     # nothing waits here, or origin does not answer: everything stays
    while branch in ff_branches() and branch_of(top) == branch and not git_busy(top):
        head, target = rev(top, "HEAD"), rev(top, f"refs/remotes/origin/{PUSH_BRANCH}")
        commits = local_results(top, target, head)[1] if head and target else None
        # Only the replay, without any stranded renewal, can say whether these results pass.
        words = hook_says(top, head) if commits and all(title != LINES_SUBJECT for _, title, _ in commits) else None
        if not words:
            break
        dirs = sorted({"/".join(p.split("/")[:3]) for p in commits[-1][2] if p.startswith("results/raw/")})
        if not dirs:
            break
        rc, out = git(top, "update-ref", "-m", f"the pre-push check stops {head[:8]}", f"refs/heads/{branch}", f"{head}^", head)
        if rc != 0:
            log(f"{head[:8]} stays on {branch}: {short(out, 160)}")
            break
        rc, out = git(top, "reset", "-q", "--", *dirs, SUMMARY_REL)
        if rc != 0:
            log(f"WARN the index still holds {' '.join(dirs)}: git reset -- <paths> ({short(out, 160)})")
        said = words
        # a dir that HEAD still holds is no sitting of this commit: it only let out rows of it, and they wait again
        new = [d for d in dirs if not rev(top, f"HEAD:{d}")]
        rows_wait_again(top, head, new, [d for d in dirs if d not in new])
        off.append((head, new or dirs, bool(new)))
    mine, now = None, []
    for n, (sha, dirs, new) in enumerate(off, 1):
        names, last = [os.path.basename(d) for d in dirs], n == len(off)
        why = f"held: {sha[:8]} is off {branch} again: {HOOK_STOPS}" + (reason_lines(said) if last else "an older commit under it")
        trial = new and all(trial_folder(Path(top) / d) for d in dirs)
        if trial:       # nobody has to look at it, and it is not tried again
            why = f"{sha[:8]} is off {branch} again: a trial, which is not published here"
        log(f"{' '.join(names)}: {why}")
        if new and not trial:
            write_reviews(top, dirs, [], dict.fromkeys(names, "PASS"), why, said if last else None)
            if not last:
                now.append(" ".join(names))
        if set(dirs) <= set(own):
            mine = why
        else:
            write_ledger(top, {"started": now_text(), "ended": now_text(), "dirs": " ".join(names),
                               "check": " ".join(f"{n}=PASS" for n in names), "note": why})
    return mine, now


def steps_of(top):
    """{results commit: what it changed in the rows' state} (remember_step); a file that does not read says nothing."""
    try:
        with open(os.path.join(top, LOG_REL, STEPS_NAME), encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def remember_step(top, sha, before, after):
    """What the results commit `sha` changed in the rows' state, kept until origin has the commit: rows_wait_again needs it."""
    rc, out = git(top, "rev-list", f"refs/remotes/origin/{PUSH_BRANCH}..HEAD")
    save_steps(top, dict({k: v for k, v in steps_of(top).items() if rc != 0 or k in out.split()}, **{sha: held.step(before, after)}))


def save_steps(top, steps):
    path = os.path.join(top, LOG_REL, STEPS_NAME)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".new", "w", encoding="utf-8") as fh:
        json.dump(steps, fh, ensure_ascii=False)
    os.replace(path + ".new", path)


def carry_steps(top, made):
    """`made`: {a results commit: the same one, made again on a newer main}: what the old one changed is what the new one did. Called
    before the branch moves; the old names go when the next commit is remembered."""
    steps = steps_of(top)
    if set(steps) & set(made):
        save_steps(top, dict(steps, **{new: steps[old] for old, new in made.items() if old in steps}))


def rows_wait_again(top, sha, new, there):
    """The rows once the results commit `sha` is off the branch: the state as it was before it. What it let out of an older
    sitting (`there`: its dirs, which HEAD holds) waits again, and what it held back of its own (`new`) is the sitting's again."""
    step = steps_of(top).get(sha)
    if step:
        held.save(top, held.without_step(held.load(top), step))
    write_withheld(top, {os.path.basename(d): None for d in new})
    write_not_here(top, {os.path.basename(d): 0 for d in new})
    for f in (f"{d}/{name}" for d in there for name in (held.WITHHELD, "SESSION.json")):
        if rev(top, f"HEAD:{f}"):
            git(top, "checkout", "-q", "HEAD", "--", f)


def own_review(top, d):
    """REVIEW.md of dir d is one this step wrote, not a person's."""
    try:
        with open(os.path.join(top, d, REVIEW), errors="replace") as fh:
            return fh.readline().strip() == REVIEW_MARK
    except OSError:
        return False


def stopped_sittings(top):
    """Held sittings with their own review and no commit, oldest last post first. One of the last OPEN_DAYS days whose review
    names other checks or switches can be tried at once; an older one, and one whose review names none, waits for a person.
    The hook can also change outside the checkout, so its stops still get a daily try."""
    last = {}
    for r in ledger_rows(top):
        if (r.get("note") or "").startswith("busy: "):
            continue        # that post had no turn: its line says nothing of the sitting
        last.pop(r["dirs"], None)
        last[r["dirs"]] = r
    mark, oldest = review_check(top), (datetime.date.today() - datetime.timedelta(days=held.OPEN_DAYS)).isoformat()
    kept = {frozenset(e["dirs"]) for e in held.load(top) if e["kind"] == "sitting" and e["status"] == "back"}
    for names, r in last.items():
        note = r.get("note") or ""
        hook = HOOK_STOPS in note
        if not names or not (hook or "held: " in note and not r.get("bench_commit")) or frozenset(names.split()) in kept:
            continue
        dirs = [f"results/raw/{n}" for n in names.split()]
        if not all(own_review(top, d) for d in dirs):
            continue
        marks = {reviewed_with(top, d) for d in dirs}
        changed = "" not in marks and marks != {mark} and r["started"][:10] >= oldest
        if (changed or hook) and not any(rev(other.destination(top, d), f"HEAD:{d}") for d in dirs):
            yield names, r["started"][:10], changed, hook


def post_again(top, args, today, after_push):
    """Post the sittings that can be tried again. One that is stopped again holds no other."""
    t0 = time.monotonic()
    for names, day, changed, hook in stopped_sittings(top):
        now = names in args.now
        if now or time.monotonic() - t0 < AGAIN_S and (changed or hook and after_push and day != today):
            log(f"{'the checks or switches changed for' if changed else 'the pre-push check stopped'} {names}: posted again")
            subprocess.run([sys.executable, os.path.abspath(__file__), *(os.path.join(top, "results", "raw", n) for n in names.split()),
                            "--alone", "--user", args.user, *(["--allow-subset"] if hook else []),
                            *(["--review-again"] if changed and not now else []),
                            *(["--switch", args.switch] if args.switch else [])], cwd=top)


# ---------------------------------------------------------------- the switch

def ledger_commits(top, col):
    """The commits this step made before (a column of the ledger), so a push carries no other."""
    return {r.get(col) for r in ledger_rows(top) if r.get(col)}


def push(repo, sha, mine, on, what, before_push=None, reads=None):
    """Push sha to origin main when the switch is on and every commit it adds to origin/main is
    one this step made (`mine`); off: what it would push. -> the ledger text. `reads` reads those commits
    first and says why they stay here, or None."""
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
    why = reads(repo, adds) if reads else None
    if why:
        return f"push refused: {why}"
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


COUNT_SUBJECT = "Record counts of right answers"
ANSWERS_LIST = "next/lists/answers.jsonl"


def count_path(path):
    if not path.startswith("results/school-maths/"):
        return None
    import school_maths
    return school_maths.COUNT_PATH.fullmatch(path.split("/", 2)[2])


def count_fault(repo, sha, path):
    """Why the count at `path` may not go out with the commit `sha`, else None: it is a new plain file, school_maths.py accepts what it holds, and the
    message is the title alone."""
    import school_maths
    if git(repo, "show", "-s", "--format=%B", sha)[1].strip() != COUNT_SUBJECT:
        return f"a post of counts says no more than its title ({path})"
    rc, entry = git(repo, "--literal-pathspecs", "diff-tree", "--root", "-m", "-r", "--no-commit-id", "--no-renames", "--raw", sha, "--", path)
    if rc != 0 or not re.fullmatch(r":000000 100644 0+ [0-9a-f]+ A\t[^\n]+\n?", entry):
        return f"a post of counts adds plain files and changes none ({path})"
    rc, data = git(repo, "show", f"{sha}:{path}")
    try:
        count = school_maths.checked(data.encode(), school_maths.known_files(repo))
    except (ValueError, TypeError, KeyError) as e:
        return f"school_maths.py does not accept this count ({path}: {short(str(e), 120)})"
    if rc != 0 or count["date"] != path.split("/")[2]:
        return f"the count does not belong to this day ({path})"
    if not school_maths.named_for(count, os.path.basename(path)):
        return f"the file is not named as its count ({path})"
    if count["ref"] not in school_maths.known_names(repo):
        return f"no table here says where the counted file can be fetched ({path})"
    if any(puts_in_order(count[key]) for key in school_maths.WORDS):
        return f"it puts runtimes in order, and this repository publishes no ranking ({path})"
    return None


def commit_counts(top, index, head, message, branch=None, paths=(), push=False):
    """Keep the original counts index ready if making or committing the list fails, also on replay."""
    def commit(candidate, files):
        if branch:
            return commit_index(top, candidate, head, branch, message, files, push)[:2]
        return make_index_commit(top, candidate, head, message)

    try:
        tree = tempfile.mkdtemp(dir=os.path.dirname(index))
        work, source = f"--work-tree={tree}", Path(tree) / ANSWERS_LIST
        both = shutil.copyfile(index, index + ".list")
        code, out = git(top, work, "restore", "--worktree", "--", ".", ":(exclude)results/raw", index=both)
        if code:
            raise RuntimeError(short(out, 160))
        result = subprocess.run([sys.executable, "-B", "next/answers_list.py"], cwd=tree, capture_output=True, text=True, timeout=300)
        if result.returncode or not source.is_file() or source.is_symlink():
            raise RuntimeError(short(result.stderr or result.stdout or "no answers list", 200))
        code, out = git(top, work, "add", "--", ANSWERS_LIST, index=both)
        if code:
            raise RuntimeError(short(out, 160))
        if branch and git(top, "status", "--porcelain", "--", ANSWERS_LIST) != (0, ""):
            raise RuntimeError("the answers list has local changes")
        sha, why = commit(both, [*paths, ANSWERS_LIST])
        if not sha:
            raise RuntimeError(why)
        if not branch:
            os.replace(both, index)
            return sha, None
    except Exception as e:
        log(f"Posting counts without the answers list. {e}")
        return commit(index, paths)
    try:
        if paths_of(top, head, "--", ANSWERS_LIST):
            raise RuntimeError("the answers list changed during the commit")
        renew_lines.install([(Path(top) / ANSWERS_LIST, source)])
    except Exception as e:
        log(f"The answers list was committed but could not be copied into the checkout. {e}")
    return sha, None


def post_counts(top, paths, sw, args, row, tmp):
    """A count changes no speed or summary. Check the exact blobs in a fresh index under the usual post lock."""
    import school_maths as maths
    head, branch = rev(top, "HEAD"), branch_of(top)
    if not branch or not head or git_busy(top):
        row["note"] = "held: the checkout needs a branch with no Git operation in progress"
        return 1
    index = os.path.join(tmp, "counts")
    known, names = maths.known_files(top), maths.known_names(top)
    # A copy from a Windows disk can be marked as a program. It goes out as a plain file, and the copy here stays as it is.
    for words in (["read-tree", head], ["-c", "core.fileMode=false", "add", "--", *paths]):
        code, out = git(top, *words, index=index)
        if code:
            raise RuntimeError(short(out, 200))
    for rel in paths:
        path = Path(top) / rel
        if not path.is_file() or path.resolve() != path:
            raise Usage(f"expected a regular file at {rel}")
        code, data = git(top, "show", ":" + rel, index=index)
        count = maths.checked(data.encode(), known)
        if code or count["date"] != path.parent.name or not maths.named_for(count, path.name) or count["ref"] not in names:
            raise Usage(f"invalid count at {rel}")
        if rev(top, f"{head}:{rel}") and git(top, "diff", "--cached", "--quiet", head, "--", rel, index=index)[0]:
            raise Usage(f"will not replace {rel}")
    if not git(top, "diff", "--cached", "--quiet", head, index=index)[0]:
        row["note"] = "these counts are already committed"
        return 0
    if args.dry_run:
        row["note"] = f"would commit {len(paths)} counts"
        return 0
    message = Path(tmp) / "message.txt"
    message.write_text(COUNT_SUBJECT + "\n")
    sha, why = commit_counts(top, index, head, str(message), branch, paths, sw["push_bench"])
    if not sha:
        row["note"] = f"held: {why}"
        return 1
    row["bench_commit"] = sha
    notes = ["red: skipped (counts alone)"]
    push_bench(top, branch, sha, None, sw, row, notes, tmp)
    row["note"] = "; ".join(notes + [sw["not_sent"]] if sw.get("not_sent") else notes)
    return 0


def results_commit(repo, sha):
    """Recognize a post's results-only commit by its generated subject and paths. The count of the runs over the CPU cap is no part of
    it: a computer's message has none (commit_message)."""
    rc, subject = git(repo, "show", "-s", "--format=%s", sha)
    subject = subject.strip()
    if rc == 0 and subject == COUNT_SUBJECT:
        paths = commit_paths_changed(repo, sha)
        counts = paths - {ANSWERS_LIST}
        return (subject, paths) if counts and all(map(count_path, counts)) else None
    if rc == 0 and subject == LINES_SUBJECT:
        paths = commit_paths_changed(repo, sha)
        return (subject, paths) if paths and paths <= set(renew_lines.TABLES) else None
    if (rc != 0 or not subject.startswith("results ") or "; text check " not in subject
            or "; FAILURES: " not in subject or not BENCH_SUMMARY_SUFFIX.search(subject)):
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


def written(repo, sha):
    """{(path, blob)}: the files a commit wrote outside results/summary, each with what is in it after (a deletion: zeros)."""
    rc, out = git(repo, "diff-tree", "--root", "-m", "-r", "--no-commit-id", "--no-renames", "--raw", "--no-abbrev", "-z", sha)
    if rc != 0:
        raise RuntimeError(f"cannot read the files of {sha[:8]}: {short(out, 160)}")
    words = out.split("\0")
    return {(path, what.split()[3]) for what, path in zip(words[::2], words[1::2])
            if path != ANSWERS_LIST and not path.startswith(SUMMARY_REL + "/")}


def not_sent_yet(repo, base, target, commits, renewal=None):
    """(those of a local results chain that origin/main lacks, what each of main's commits since BASE wrote). A post pushes its
    commit replayed onto main and leaves the checkout on the one it made, so main can hold every file of a local commit under
    another hash: that one is sent."""
    rc, out = git(repo, "rev-list", f"{base}..{target}")
    if rc != 0:
        raise RuntimeError("cannot enumerate origin/main's new commits")
    news = {commit: written(repo, commit) for commit in out.split()}
    there = set().union(*news.values())
    # Keep old renewals in the chain as diff parents, never among the commits to send.
    return [c for c in commits if (c[1] != LINES_SUBJECT or c[0] == renewal) and not written(repo, c[0]) <= there], news


def held_since(top, names):
    """Those of the campaign dirs `names` that are with a person (REVIEW.md, by a post's check or by hand)."""
    return sorted(n for n in names if held.review_holds(top, n))


def staying(top, commits, notes=None):
    """Keep back commits that are held or that the guard refuses, and payloads whose anchors stay here."""
    stay = []
    for c in commits:       # oldest first: an anchor phase is committed before its payloads, or with them
        names = campaigns_of([c])
        anchors = {os.path.basename((read_session(os.path.join(top, "results", "raw", n)) or {}).get("anchor_phase") or "") for n in names}
        if held_since(top, names) or anchors & campaigns_of(stay):
            stay.append(c)
        elif why := other.guard(top, c[0] + "^", c[0]):
            stay.append(c)
            if notes is not None:
                notes.append(why)
    return stay


def bench_rebase(top, branch, sha, target, work, renewal=None):
    """The local results commits that main lacks and nobody holds (staying), replayed onto TARGET in order, the summary rebuilt for the last one alone. The
    checkout stays where it is, so this is done under a running sitting too: what it measured is public the same night, and the
    lists and the code the next one starts with are those it began with (settle moves the checkout when nobody works from it)."""
    if branch not in ff_branches() or branch_of(top) != branch or rev(top, "HEAD") != sha:
        return None, "the checkout is not on this post's allowed branch and commit"
    if git_busy(top):
        return None, "a Git operation is in progress"
    base, commits, why = local_results(top, target, sha)
    if why:
        return None, why
    news, remote = not_sent_yet(top, base, target, commits, renewal)
    stay = staying(top, news)
    if not commits or target == base and not stay and len(news) == len(commits):
        return None, "origin/main is not an advance of the old base"
    if stay and len(stay) == len(news):
        return None, "nothing else waits"
    news = [c for c in news if c not in stay]
    own = set().union(*(paths for _, _, paths in news))
    ours = set().union(*(written(top, commit) for commit, _, _ in commits))
    above = lambda p: {p[:i] for i, c in enumerate(p) if c == "/"}      # noqa: E731
    folders = set().union(*map(above, own))
    for commit, files in remote.items():
        for p, _ in sorted(files - ours):
            q = p if p in own else next(iter(above(p) & own), None) or next((q for q in own if p in folders and q.startswith(p + "/")), None)
            if q:
                return None, f"origin/main commit {commit[:8]} touched {p}, overlapping this post's {q}"
    return replay(top, base, commits, news, target, work)


def replay(top, base, commits, take, target, work):
    """Those of a local results chain on BASE that are in TAKE, made again on TARGET in order, the summary rebuilt for the last one alone
    -> ((the last one, its tree dir, lines before, lines after, {the new commits}), None) or (None, why). No ref and no file moves."""
    os.makedirs(work)
    index, tree = os.path.join(work, "index"), os.path.join(work, "tree")
    parent, original_parent = target, base
    made, no_speeds = {}, (COUNT_SUBJECT, LINES_SUBJECT)       # neither changes the summary
    last_speed = next((c for c, title, _ in reversed(take) if title not in no_speeds), None)
    for commit, subject, _ in commits:
        if all(commit != c for c, _, _ in take):
            original_parent = commit
            continue
        for args in (["read-tree", "-m", "-i", "--aggressive", original_parent, parent, commit],
                     ["reset", "-q", parent, "--", SUMMARY_REL, ANSWERS_LIST]):
            rc, out = git(top, *args, index=index)
            if rc != 0:
                return None, f"git {args[0]} failed in the recovery index ({short(out, 160)})"
        rc, out = git(top, "ls-files", "-u", index=index)
        if rc != 0 or out:
            return None, "the recovery index has unresolved paths"
        if subject in no_speeds:
            suffix = ""
        elif commit == last_speed:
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
        make = commit_counts if subject == COUNT_SUBJECT else make_index_commit
        new, why = make(top, index, parent, msg_file)
        if not new:
            return None, why
        made[commit] = new
        original_parent, parent = commit, new
    return replay_tree(top, index, tree, parent, made, take, last_speed, (lines_a, lines_b) if last_speed else None)


def replay_tree(top, index, tree, target, made, take, last_speed, lines):
    if take and take[-1][0] != last_speed:
        if not last_speed:
            lines = (git(top, "show", f"{target}:{SUMMARY_CSV}")[1].count("\n"),) * 2
        if git(top, "checkout-index", "-f", "-a", f"--prefix={tree}/", index=index)[0]:
            return None, "cannot export the counts or the renewed tables"
    if not take:        # all of it is there: the page can be built from main as it is
        rc, out = git(top, "read-tree", target, index=index)
        if rc != 0:
            return None, f"git read-tree failed in the recovery index ({short(out, 160)})"
        lines = rebuild_summary(top, index, tree, target)
    try:
        carry_steps(top, made)
    except OSError as e:
        return None, f"what the local commits changed in the rows' state could not be kept ({short(str(e), 120)})"
    return (target, tree, *lines, set(made.values())), None


def push_bench(top, branch, sha, tree, sw, row, notes, tmp, renewal=None):
    """At most three push attempts, replaying the local results chain after an origin advance -> (the commit that is on main, its
    tree), or the local ones when none of them went through. What is held since its commit is not sent: the others are replayed
    without it, also when origin/main did not move. The push_bench column speaks of the post's own dirs: when they stay, the note
    says what went out."""
    local = sha, tree
    stale = False
    mine = ledger_commits(top, "bench_commit")
    earlier, stay = set(), []       # the results of earlier posts that go with this push; those that are held
    # Earlier recovery attempts may have rewritten several commits, of which the ledger
    # records only the final SHA. Recognize the complete generated results chain.
    if sw["push_bench"]:
        target = rev(top, f"refs/remotes/origin/{PUSH_BRANCH}")
        if target:
            base, commits, why = local_results(top, target, sha)
            if not why:
                mine.update(commit for commit, _, _ in commits)
                stale = any(title == LINES_SUBJECT and c != renewal for c, title, _ in commits)
                lacks = not_sent_yet(top, base, target, commits, renewal)[0]
                stay = staying(top, lacks, notes)
                earlier = campaigns_of(c for c in lacks if c not in stay) - set((row.get("dirs") or "").split())
    if stay:
        kept = sorted(campaigns_of(stay))
        said = f"held since {'their' if len(kept) > 1 else 'its'} commit ({REVIEW} in {', '.join(held_since(top, kept))}): {', '.join(kept)}"
        again = f"a person answers {REVIEW}, then: python3 scripts/dashboard_post.py " + " ".join(f"results/raw/{n}" for n in kept)
        if not held_since(top, kept):
            said = "not for this repository: " + other.unpublished(top).sub("[redacted]", ", ".join(kept))
            again = "check the publication settings"
        route = other.route(top)
        if route:
            for commit in stay:
                dirs = ["results/raw/" + n for n in sorted(campaigns_of([commit]))]
                pending = [d for d in dirs if route.owns(d) and other.owed(top, d, True)]
                if pending:
                    other.remember(top, pending, True)
    if stay or stale:
        recovered, why = bench_rebase(top, branch, sha, target, os.path.join(tmp, "bench-without-the-held"), renewal)
        if not recovered:
            row["push_bench"] = (f"push refused: {why}" if not stay else
                                 f"push refused: {said}, and the others could not be sent without {'them' if len(kept) > 1 else 'it'} ({why})" if len(stay) < len(lacks) else
                                 f"not pushed: {said}")
            if stay:
                notes.append(again)
            log(row["push_bench"])
            return local
        sha, tree, lines_a, lines_b, replayed = recovered
        mine.update(replayed)
        row.update(bench_commit=sha, summary_lines=f"{lines_a} -> {lines_b}")
        if stay:
            notes.append(f"{said}: stays on this host; {again}")
            log(notes[-1])
    for attempt in range(1, 4):
        status = push(top, sha, mine | {sha}, sw["push_bench"], "bench", reads=ranks_runtimes)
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
        recovered, why = bench_rebase(top, branch, local[0], target,
                                      os.path.join(tmp, f"bench-recovery-{attempt}"), renewal)
        if not recovered:
            notes.append(f"bench recovery refused: {why}")
            row["note"] = "; ".join(notes)
            break
        sha, tree, lines_a, lines_b, replayed = recovered
        mine.update(replayed)
        row.update(bench_commit=sha, summary_lines=f"{lines_a} -> {lines_b}")
        notes.append(f"bench recovery: rebased {local[0][:8]} onto origin/main {target[:8]} as {sha[:8]}; "
                     "rebuilt results/summary from the git index")
        row["note"] = "; ".join(notes)
        log(notes[-1])
    if not row["push_bench"].startswith("pushed"):
        row["bench_commit"] = local[0]
        return local
    if earlier:
        notes.append(f"sent, of earlier posts: {', '.join(sorted(earlier))}")
    if campaigns_of(stay) & set((row.get("dirs") or "").split()):
        notes.append(row["push_bench"])
        row.update(push_bench=f"not pushed: {said}", bench_commit=local[0])
        return local
    return sha, tree


def settle(top, on):
    """After a push of replayed commits: the checkout, still on the ones it made, goes to origin/main by the fast-forward's rules,
    or stays as it is and says why. What was built here and is in no commit (a held sitting's summary) stays on the disk."""
    branch, head = branch_of(top), rev(top, "HEAD")
    target = rev(top, f"refs/remotes/origin/{PUSH_BRANCH}")
    if not on or branch not in ff_branches() or not target or git(top, "merge-base", "--is-ancestor", head, target)[0] == 0 or not results_commit(top, head):
        return
    note, saved = fast_forward(top, branch, on, False, first=lambda commit: does_not_start(top, commit))
    if other.route(top) and rev(top, "HEAD") != head:
        other.rebuild(top)
    else:
        put_back(top, saved or {})
    if note and note.startswith("no fast-forward"):
        return note


def campaigns_of(commits):
    """The campaign dirs a chain of results commits (local_results) holds."""
    return {p.split("/")[2] for _, _, paths in commits for p in paths if p.startswith("results/raw/")}


def post_lines(top, sw, tmp, counted=None):
    """Under the post lock, count only posted records: HEAD's, or those of origin/main where it holds commits that the checkout lacks, as
    while a sitting runs from here. Then main's own code counts too, and the commit goes onto main alone: no ref and no file moves here, the
    next fast-forward brings it. A held or unfinished sitting never contributes. The addresses of new model files go in a push of their
    own: a file can stop being open at any time, and a refusal must not hold the other tables. `counted`: (commit, folder), the tables as
    another computer counted them from main at that commit (scripts/send_tables.py). They go onto main past this checkout, and only while
    main still has the tables that they were counted from."""
    head, branch = rev(top, "HEAD"), branch_of(top)
    if not branch or not head or git_busy(top):
        raise RuntimeError("the checkout is busy or has no branch")
    start = head
    if sw["push_bench"] or counted:
        rc, out = fetch_main(top)         # one that fails: the push says so
        main = rev(top, f"refs/remotes/origin/{PUSH_BRANCH}")
        if counted and (rc or not main):
            raise RuntimeError(f"main could not be read. {short(out, 160)}")
        if main and (counted or git(top, "merge-base", "--is-ancestor", main, head)[0] == 1):
            start = main
    index, tree, message = (os.path.join(tmp, name) for name in ("index", "tree", "message"))

    def checked(*args):
        rc, out = git(top, *args, index=index)
        if rc:
            raise RuntimeError(f"git {args[1] if args[0].startswith('--') else args[0]} failed. {short(out, 180)}")
        return out

    checked("read-tree", start)
    if counted:
        commit, tree = counted
        if git(top, "merge-base", "--is-ancestor", commit, start)[0] or paths_of(top, commit, start, "--", *renew_lines.TABLES):
            raise RuntimeError("main got other tables since this count")
        if missing := [f for f in renew_lines.TABLES if os.path.islink(p := os.path.join(tree, f)) or not os.path.isfile(p)]:
            raise RuntimeError(f"no {', '.join(missing)} among the counted tables")
        said = ""
    else:
        checked("checkout-index", "-a", f"--prefix={tree}/")
        p = subprocess.run([sys.executable, "-B", "scripts/renew_lines.py", "--morning"], cwd=tree,
                           capture_output=True, text=True, timeout=1800)
        if p.returncode:
            raise RuntimeError((p.stderr or p.stdout or f"exit {p.returncode}").strip().splitlines()[-1])
        said = p.stdout.strip()
    checked(f"--work-tree={tree}", "add", "--", *renew_lines.TABLES)
    paths = set(checked("diff", "--cached", "--name-only", "-z", start).split("\0")) - {""}
    if not paths:
        return ""
    if not paths <= set(renew_lines.TABLES):
        raise RuntimeError("the count changed other files")
    if start == head and not counted and (git(top, "status", "--porcelain", "--", *paths) != (0, "") or branch_of(top) != branch):
        raise RuntimeError("the checkout or a comparison table changed locally")
    if not sw["push_bench"]:
        return "Comparison tables counted. Nothing sent (push_bench off)."
    Path(message).write_text(LINES_SUBJECT + "\n")

    def send(paths, head, work):
        checked("read-tree", head)
        checked(f"--work-tree={tree}", "add", "--", *paths)
        sha, why, _ = commit_index(top, index, head, branch, message, sorted(paths), sw["push_bench"])
        if not sha:
            raise RuntimeError(why)
        try:
            if paths_of(top, head, "--", *paths):
                raise RuntimeError("a comparison table changed during the commit")
            renew_lines.install([(Path(top, f), Path(tree, f)) for f in paths])
            row, notes = {}, []
            push_bench(top, branch, sha, tree, sw, row, notes, work, sha)
            if not row["push_bench"].startswith("pushed"):
                raise RuntimeError("; ".join((row["push_bench"], *notes)))
        except BaseException:
            if branch_of(top) != branch or git(top, "update-ref", f"refs/heads/{branch}", head, sha)[0]:
                raise
            # An unstaged edit stays on disk, a staged one in both places.
            ours = paths - paths_of(top, "--cached", sha, "--", *paths)
            edited = ours & paths_of(top, sha, "--", *paths)
            for action, files in (("checkout", ours - edited), ("reset", edited)):
                if files:
                    rc, out = git(top, action, "-q", head, "--", *files)
                    if rc:
                        raise RuntimeError(f"could not restore the comparison tables: {short(out, 160)}")
            raise
        return sha

    def send_alone(paths, start, work):
        for _ in range(3):
            checked("read-tree", start)
            checked(f"--work-tree={tree}", "add", "--", *paths)
            sha, why = make_index_commit(top, index, start, message)
            if sha and (stopped := push_stopped(top, start, sha)):
                why = HOOK_STOPS + reason_lines(stopped)
            why = why or push(top, sha, {sha}, True, "bench", reads=ranks_runtimes)
            if why.startswith("pushed"):
                return sha
            if why.startswith("push failed:") and fetch_main(top)[0]:
                break
            was, start = start, rev(top, f"refs/remotes/origin/{PUSH_BRANCH}")
            # what came onto main during the count stays under this commit, unless it wrote one of these tables
            if start == was or git(top, "merge-base", "--is-ancestor", was, start)[0] or paths_of(top, was, start, "--", *renew_lines.TABLES):
                break
        raise RuntimeError(why)

    sends = send if start == head and not counted else send_alone
    addresses = paths & {renew_lines.ADDRESSES}
    if paths - addresses:
        start = sends(paths - addresses, start, tmp)
        said = f"On main: {start[:9]}." if counted else said
    if addresses:
        try:
            start = sends(addresses, start, tempfile.mkdtemp(dir=tmp))
            said = f"On main: {start[:9]}." if counted else said
        except Exception as exc:    # the other tables are public by now
            said = (said.rstrip(".") + ". " if said else "") + f"The addresses of new model files were not sent. {short(str(exc), 160)}"
            if counted:
                raise RuntimeError(said) from exc
    return said


def push_left(top, sw, row):
    """After a post that committed nothing, and by --left: the results commits of earlier posts whose push did not go through (no
    network, or three attempts were not enough) are pushed now. This post's own verdict and exit code stand, and its push_bench
    column stays empty: that one speaks of its own sitting. The note names what went out, or what stays, why, and what sends it.
    -> None when nothing waited, else whether it went out."""
    branch, head = branch_of(top), rev(top, "HEAD")
    if not sw["push_bench"] or branch not in ff_branches() or not head:
        return None
    fetch_main(top)
    target = rev(top, f"refs/remotes/origin/{PUSH_BRANCH}")
    base, commits, why = local_results(top, target, head) if target else (None, None, None)
    commits = not_sent_yet(top, base, target, commits)[0] if commits else commits
    if not commits and not why:
        return None
    names, notes, busy = sorted(campaigns_of(commits or [])), [], git_busy(top)
    # held since its commit, by this post's check or by a person: it stays here; push_bench sends the others without it
    stay = staying(top, commits or [])
    stays = held_since(top, names) if len(stay) == len(commits or []) else []
    if why or busy or stays:
        status = "not pushed: " + (why or (f"a {busy} is in progress in the checkout" if busy else f"{', '.join(stays)}: held ({REVIEW})"))
    else:
        sent = {}
        with tempfile.TemporaryDirectory(prefix="dashboard-post-left-") as tmp:
            push_bench(top, branch, head, None, sw, sent, notes, tmp)
        status, names = sent["push_bench"], sorted(set(names) - campaigns_of(stay))
    again = "python3 scripts/dashboard_post.py --left"
    by_name = "python3 scripts/dashboard_post.py " + " ".join(f"results/raw/{n}" for n in names)
    then = ""
    if why:
        then = "a person merges main and origin/main"
    elif stays:
        notes.append(f"waiting here, of earlier posts: {', '.join(names)}")
        then = f"a person answers {REVIEW}, then: {by_name}"
    elif not status.startswith("pushed"):
        notes.append(f"waiting here, of earlier posts: {', '.join(names)}")
        then = f"the next post tries again; by hand: {again}"
    elif sw["page_repo"] and not any(page_host(top)):
        then = f"the next post that commits builds the page with them; by hand: {by_name} --page-again"
    row["note"] = "; ".join(n for n in (row.get("note"), *notes, status, then) if n)
    log("; ".join([*notes, status]))
    return status.startswith("pushed")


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


def goes_on(args):
    """Whether this post's own firing goes on with more sittings after it (--goes-on)."""
    return "--goes-on" in args.split()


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


def has_ended(pid):
    """Whether a process is at its end: gone, or its exit alone is left for its parent to read (such a one still has a number
    and no working directory any more). One that cannot be asked about is there."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except OSError:
        return False
    try:
        p = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True, errors="replace", timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return p.stdout.strip().startswith("Z")


def running_drivers(top):
    """[(pid, its script relative to `top` and the arguments after it)] of the sittings and campaign
    drivers running from this checkout: driver_script inside `top` (a relative one joined to the
    process's working directory; one whose directory cannot be read counts, as it reads, unless it has ended), the
    ancestors of every live post aside, this one's too (the sitting that handed its dirs over is done
    measuring, also while its post waits for another one; a firing that has more sittings to make is not: goes_on), and the
    firings at their beginning with theirs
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
        if goes_on(procs.get(pid, (0, ""))[1]):
            continue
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
                if has_ended(pid):
                    continue        # since `ps` listed it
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


def does_not_start(top, commit, args=("auto",)):
    """Try the job in a copy of the proposed checkout before a firing or a post moves there; not when only results differ from the code that runs here."""
    name, limit = commit[:8], 180
    if git(top, "diff", "--quiet", "HEAD", commit, "--", ".", ":(exclude)results")[0] == 0:
        return None
    with tempfile.TemporaryDirectory(prefix="bench-begin-") as folder:
        tree, tar = os.path.join(folder, "tree"), os.path.join(folder, "tree.tar")
        os.mkdir(tree)
        rc, out = git(top, "archive", "--format=tar", "-o", tar, commit, "--", ".", ":(exclude)results", timeout=limit)
        if rc != 0:
            return f"{name} could not be tried: {short(out, 120)}"
        try:
            subprocess.run(["tar", "-xf", tar, "-C", tree], check=True, timeout=limit, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError) as e:
            return f"{name} could not be tried: {type(e).__name__}"
        why = start_error(tree, args, limit)
    return f"{name} does not start here ({why}" if why else None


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


def added_by(top, *of):
    """{path: (git's mode, blob)} of the files that a `git diff` OF two states adds."""
    rc, out = git(top, "diff", "--raw", "-z", "--no-renames", "--no-abbrev", "--diff-filter=A", *of)
    if rc != 0:
        raise OSError(f"git diff failed ({short(out, 120)})")
    words = out.split("\0")
    return {path: (facts.split()[1], facts.split()[3]) for facts, path in zip(words[::2], words[1::2])}


def brought(top, added):
    """The files among ADDED (added_by) that lie here and are in no index: git refuses to write over them, also when it would write
    the same bytes -> (those files, the first of them that is not what ADDED has, or None)."""
    lie = [p for p in added if os.path.lexists(os.path.join(top, p))]
    rc, out = git(top, "ls-files", "-z") if lie else (0, "")
    if rc != 0:
        raise OSError(f"git ls-files failed ({short(out, 120)})")
    known = set(out.split("\0"))
    lie = sorted(p for p in lie if p not in known)
    disk = on_disk(top, lie) if lie else {}
    return lie, next((p for p in lie if disk.get(p) != added[p]), None)


def index_only(top, how, paths):
    """`git update-index` HOW (--add, --force-remove) over PATHS -> None, or git's words. Whole or not at all, and it writes the index
    alone: no file on disk is written or taken away."""
    p = subprocess.run(["git", "-C", top, "update-index", how, "-z", "--stdin"], input="".join(f"{path}\0" for path in paths), text=True,
                       capture_output=True, env=git_env())
    return None if p.returncode == 0 else short(p.stderr or f"exit {p.returncode}", 120)


def take_out(top, note):
    """The index entries that the move in NOTE made for files that lay here are taken out where HEAD has not got the file: it is
    untracked again, as before -> None, or git's words. An entry that is not what the move made is somebody's and stays."""
    if not note.get("entered"):
        return None
    made, staged = added_by(top, note["head"], note["target"]), added_by(top, "--cached", "HEAD")
    ours = [p for p in note["entered"] if p in staged and staged[p] == made.get(p)]
    return index_only(top, "--force-remove", ours) if ours else None


def move(top, head, target, lock=None, branch=None):
    """The checkout from HEAD to TARGET -> git's (rc, output). Git writes the files first and moves HEAD last, so a move that is cut
    leaves new lists under old code, and git then refuses every later one. So it runs in a session of its own, where a signal to
    the firing's group (launchctl bootout, a shutdown) does not reach it; and against a cut that nothing withstands (the power)
    move_note says what is under way, held (flock) by git too until it has ended: mend_move. So is LOCK, the move's: who waits
    for the end of the move waits for git's last file, also when the process that began it was killed.
    Untracked files that lie here and are all what TARGET brings are entered in the index first: git then keeps them as they are and
    tracks them. They never leave the disk, so nobody who reads the folders meanwhile misses one; when the move does not come about,
    the entries alone are taken out (take_out). One that is not the same, and none is entered: git refuses, as over any other work.
    None is entered in a sparse checkout either.
    BRANCH: HEAD is not below TARGET, which has its results under other hashes; this branch is set to it (replace_checkout)."""
    try:
        keep = paths_of(top, head) & paths_of(top, head, target)        # somebody's: git refuses to move over them
        added = added_by(top, head, target)
        lie, other = brought(top, added)
        keep |= {*lie, *(p for p in added if os.path.lexists(os.path.join(top, p)))}       # after the look: whatever is entered is in it
        # a checkout that leaves folders out (sparse): git would take the files of such a folder off the disk once it tracks them
        entered = [] if other or git(top, "config", "--bool", "core.sparseCheckout")[1].strip() == "true" else lie
        path = move_note(top)
        # its words go to a file: a slow git writes its progress, and a pipe whose reader is gone would end it (SIGPIPE)
        with open(path, "w", encoding="utf-8") as fh, tempfile.TemporaryFile() as words:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            json.dump(dict(head=head, target=target, keep=sorted(keep), entered=entered), fh)
            fh.flush()
            os.fsync(fh.fileno())
            unread = index_only(top, "--add", entered) if entered else None       # then git refuses below, and says why
            if entered and not unread:
                now = added_by(top, "--cached", head)
                other = next((p for p in entered if now.get(p) != added[p]), None)     # written since the look: all are untracked again
                unread = index_only(top, "--force-remove", entered) if other else None
            if branch:
                out = replace_checkout(top, branch, head, target) or ""
                rc = 1 if out else 0
            else:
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
            if other:
                out = f"{other} lies here in no commit and is not what {target[:8]} brings;\n{out}"
            elif unread:
                out = f"{unread};\n{out}"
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
    somebody's: edited since, on disk or in the index; but not one of BUILT or FORMER, which any run since has built again."""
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
        if path not in BUILT + FORMER and (staged.get(path) not in (old, new) or not (here in (None, old, new) or begun())):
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
        if note:
            try:
                why = take_out(top, note)       # wherever HEAD is now: a commit may have been made since the cut
            except OSError as e:
                why = short(str(e), 160)
            if why:
                return f"{was} its index entries for files that lay here could not be taken out ({why})"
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
    # A stranded renewal alone can put the checkout ahead even after all the results went out.
    if not behind and git(top, "show", "-s", "--format=%s", head)[1].strip() != LINES_SUBJECT:
        log(f"fast-forward: not needed ({PUSH_BRANCH} holds {len(ahead)} commit{'' if len(ahead) == 1 else 's'} "
            f"origin/{PUSH_BRANCH} lacks, and origin/{PUSH_BRANCH} none it lacks)")
        return None, None
    span = f"{head[:8]}..{target[:8]} ({len(behind)} commit{'' if len(behind) == 1 else 's'})"

    def no(why):
        note = f"no fast-forward of {PUSH_BRANCH} {span}: {why}"
        log(note)
        return note, None

    if ahead:
        base, commits, why = local_results(top, target, head)
        unsent = not_sent_yet(top, base, target, commits)[0] if commits else []
        stay = staying(top, unsent)         # they go with the checkout, on top of origin/main
        lacks = [c[0] for c in reversed(unsent) if c not in stay] if commits else ahead
        if lacks:
            return no(f"{PUSH_BRANCH} holds {len(lacks)} commit{'' if len(lacks) == 1 else 's'} origin/{PUSH_BRANCH} lacks "
                      f"(first {lacks[-1][:8]}): " + ("a person merges" if why else "results, which the next push takes along"))
    lock, holder = take_move_lock(top)
    if lock is None:
        return no(f"another move of this checkout is under way (pid {holder})")
    with lock:
        try:
            return look_and_move(top, branch, head, target, span, dry, first, no, lock, (base, commits, stay) if ahead else None)
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)     # closing is not enough: what a hook of git left running has it open too


def look_and_move(top, branch, head, target, span, dry, first, no, lock=None, replayed=None):
    """fast_forward() with the move's lock in hand: nobody works from the checkout, and it goes to TARGET. `no` says why it does not.
    REPLAYED: main has the results committed here under other hashes, so HEAD is not below it: (their base, the commits, those of them
    that are held and main lacks, which are made again on TARGET)."""
    for asked in (False, True):         # `first` takes some seconds: a sitting may have begun meanwhile
        drivers = running_drivers(top)
        if drivers is None:
            return no("the process table could not be read (ps)")
        if drivers:
            pid, what = drivers[0]
            return no(f"a sitting or a campaign driver runs from this checkout (pid {pid}: {short(what, 100)}"
                      + (f"; {len(drivers) - 1} more" if len(drivers) > 1 else "") + ")")
        still = night_plan.due(os.path.join(top, LOG_REL))
        if still:
            return no("the evening step made the phones ready for this commit, and "
                      + ", ".join(f"{who} at {at:%H:%M}" for at, who in still) + (" is" if len(still) == 1 else " are") + " still to come")
        # running_drivers leaves out a firing at its beginning: after an evening step it runs on this very commit
        if night_plan.notes(os.path.join(top, LOG_REL)) and set(beginning(top)) - {os.getpid()}:
            return no("a firing is at its beginning, and it runs on the commit that the evening step made the phones ready for")
        if asked or dry or not first:
            break
        why = first(target)
        if why:
            return no(why)
    if dry:
        log(f"would fast-forward {PUSH_BRANCH} {span} before the commit (origin/{PUSH_BRANCH} as last "
            f"fetched) [dry-run]")
        return None, None
    # BUILT and FORMER among the paths the fast-forward changes, other than HEAD has them on disk or in the index: the
    # rebuild a sitting's `./bench matrix` left there (copy_summary replaces it after the commit)
    rc, out = git(top, "diff", "--name-only", "-z", head, target, "--", *BUILT, *FORMER)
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
    onto, why, held = target, None, sorted(campaigns_of(replayed[2])) if replayed else []
    if held:
        with tempfile.TemporaryDirectory(prefix="dashboard-post-held-") as tmp:
            made, why = replay(top, *replayed, target, os.path.join(tmp, "work"))
            onto = made[0] if made else None
    rc, out = (1, why) if why else move(top, head, onto, lock, branch if replayed else None)
    if rc != 0:
        if saved:
            put_back(top, saved)
        said = " ".join(ln.strip() for ln in out.splitlines()
                        if ln.strip() and not ln.startswith(("Please", "Aborting", "hint:")))
        return no(f"git refused it ({short(said, 200)})")
    night_plan.over(os.path.join(top, LOG_REL))
    note = f"fast-forwarded {branch} {span} before the commit" + (f", with what is held on top of it: {', '.join(held)}" if held else "")
    log(note + (f"; {len(saved)} {SUMMARY_REL} file{'' if len(saved) == 1 else 's'} built here set aside for it" if saved else ""))
    return note, saved or None


def publish(repo, committed, on, *, clean=str):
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
    out = clean(out)
    for ln in out.strip().splitlines()[-5:]:
        log(f"publish | {ln}")
    return f"published dist/index.html sha256 {sha}" if rc == 0 else f"publish failed (exit {rc}): {short(out, 160)}"


# ---------------------------------------------------------------- ledger, lock

def write_ledger(top, row):
    d = os.path.join(top, LOG_REL)
    os.makedirs(d, exist_ok=True)
    path = os.path.join(d, LEDGER_NAME)
    with open(path, "a+", encoding="utf-8") as fh:
        size = os.fstat(fh.fileno()).st_size
        if not size:
            fh.write("\t".join(LEDGER_COLS) + "\n")
        elif os.pread(fh.fileno(), 1, size - 1) != b"\n":
            fh.write("\n")      # a full disk cut the last line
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


def committed(top, entries):
    """HEAD's files of the dirs that open entries name."""
    dirs = {d for e in entries if e.get("status") in held.OPEN for d in e.get("dirs") or [n for x in e["sittings"] for n in x.get("of") or [x["dir"]]]}
    if dirs and other.route(top):
        return {p for d in dirs for p in git(other.destination(top, f"results/raw/{d}"), "ls-tree", "-r", "-z", "--name-only",
                                             "HEAD", "--", f"results/raw/{d}")[1].split("\0") if p}
    return set(git(top, "ls-tree", "-r", "-z", "--name-only", "HEAD", "--", *(f"results/raw/{d}" for d in sorted(dirs)))[1].split("\0")) if dirs else set()


class Rows:
    """What a post does with rows (scripts/held_rows.py): which files stay out of its commit, which held ones go in, and
    the state before and after the commit."""

    def __init__(self, entries):
        self.entries = entries          # as they stand
        self.first = entries            # saved before the commit: with the rows this sitting holds back
        self.last = entries             # saved after it: with the rows it settled
        self.back = set()               # files that stay out
        self.stays = {}                 # campaign dir -> (its files that stay out, its groups)
        self.also = []                  # files outside the dirs that go in, or changed
        self.ends = False               # does an entry end with this post?
        self.notes = {}                 # campaign dir -> its WITHHELD.txt, or None
        self.said_back, self.said_in, self.log = [], [], []
        self.releases = []              # (tag, lines, why) of the releases beside the pinned one with rows that stay out
        self.less = {}                  # campaign dir -> how many of the rows it has records of stay out
        self.not_here = {}              # campaign dir -> how many rows stay out, those without a record among them


def gone_files(top, entry):
    """The records of a held row that are not on the disk any more."""
    return [f for x in entry["sittings"] for f in x["files"] if f.removesuffix(".attempt1").endswith((".json", ".jsonl")) and not os.path.exists(os.path.join(top, f))]


def rows_would(the_plan, dirs_of):
    """The ledger's phrase while the switch is off: what held_rows would have done with this sitting."""
    if the_plan.whole:
        return "held_rows (off): the whole sitting would stay: " + "; ".join(the_plan.whole)
    n = len(set().union(*(d.groups for d in dirs_of.values())))
    back = [r for r in the_plan.rows if r.files]
    return (f"held_rows (off): {n - len(back)} of {n} rows would have gone out, back: "
            + ", ".join(r.text() for r in the_plan.rows))


def rows_step(top, dirs, entries, results, the_plan, dirs_of, on, release, why):
    """The rows of this post -> Rows. `the_plan`: held_rows.plan, `on`: the switch, or held_rows.BESIDE when it is off and
    only rows of releases beside the pinned one are held, `release`: the ids a person lets out
    (`why`: their reason). A row of these dirs that an earlier post kept back stays back, whatever the switch says,
    until its cause is gone, it is settled or a person lets it out."""
    names = [os.path.basename(d) for d in dirs]
    out = Rows(entries)
    first, now = copy.deepcopy(entries), datetime.datetime.now()
    plan_rows = {r.group: r for r in the_plan.rows}
    stay = {r.group: {f for fs in r.files.values() for f in fs} for r in the_plan.rows}     # what has to be in out.back at the end
    by_id = {e["id"]: e for e in first}
    device = next((d.session.get("device_key") for d in dirs_of.values() if d.session.get("device_key")), None)
    after = []                                          # what is applied once the commit is there

    def goes_in(e, reason):
        if gone_files(top, e):      # not in HEAD (close_committed) and not here: it stays named as not in the data
            after.append((e["id"], "back", f"{reason}; its files are not on this disk any more"))
            out.log.append(f"{held.group_text(e['group'])}: its files are not on this disk any more, it stays out")
            return
        after.append((e["id"], "out", reason))
        out.said_in += [(held.group_text(e["group"]), x["dir"]) for x in e["sittings"] if x["files"]]

    # what was said of these dirs before stands: every row entry that names one of them, whether it has a reading or not
    old = [e for e in first if e["kind"] == "row" and any(set(x.get("of") or [x["dir"]]) & set(names) for x in e["sittings"])]
    for e in old:
        group = tuple(e["group"])
        if e["id"] in release:
            goes_in(e, why)
            plan_rows.pop(group, None)
            stay.pop(group, None)
        elif e["status"] in held.OPEN and group not in plan_rows:
            rest = [x for x in e["sittings"] if not set(x.get("of") or [x["dir"]]) & set(names)]
            if rest:            # another run of the row waits too, and nothing was said about that one
                mine = dict(copy.deepcopy(e), sittings=[x for x in e["sittings"] if x not in rest])
                e.update(id=held.entry_id(rest[0]["dir"], group), sittings=rest)
                mine["id"] = held.entry_id(mine["sittings"][0]["dir"], group)
                by_id.update({e["id"]: e, mine["id"]: mine})
                first.append(mine)
                e = mine
            goes_in(e, "its cause is gone: the check passes")
        elif e["status"] != "out":      # one that went in is not held anew while HEAD has it (below)
            row = plan_rows.pop(group, None)            # held already: the entry stands
            if row and e["status"] in held.OPEN:
                e.update(rules=row.rules, why=e["why"] if e["status"] == "person" else row.why())
    # a row whose readings HEAD has already (committed by hand, or these dirs went out before) is not held again
    there = set(git(other.destination(top, dirs[0]), "ls-tree", "-r", "-z", "--name-only", "HEAD", "--", *dirs)[1].split("\0"))
    for group, r in list(plan_rows.items()):
        if stay[group] and stay[group] <= there:        # no file found is no proof: such a row stays held
            plan_rows.pop(group)
            stay.pop(group)
    if on:
        alone = on == held.BESIDE
        for v in held.settle([e for e in first if not alone or len(e.get("group") or ()) > 3], device,
                             held.Plan([], list(plan_rows.values())), dirs_of, now=now):
            text = held.group_text(v.entry["group"])
            if v.what == "both":
                goes_in(v.entry, v.why)
                plan_rows.pop(v.row.group)
                stay.pop(v.row.group)
            elif v.what in ("new", "seen"):
                after.append((v.entry["id"], "back" if v.what == "new" else "out", v.why))
            else:
                if v.row:
                    v.entry["sittings"].append(held.sitting_part(v.row, dirs_of))
                    plan_rows.pop(v.row.group)
                v.entry.update(status="person", why=v.why, settled=held.now_text(now))
            out.log.append(f"{text}, held since {v.entry['since'][:10]}: " + {
                "both": "both readings go in", "new": "the new reading stands, the held one is set aside",
                "seen": "seen in two sittings", "person": "a person decides"}[v.what] + f" ({v.why})")
        for r in plan_rows.values():        # without the switch nothing is measured again out of turn
            held.put(first, dict(held.row_entry(r, dirs_of, now=now), **({"rerun": False} if alone else {})))
        for e in [] if alone else held.release_entries(results, dirs_of, now=now):
            if not any(x["kind"] == "release" and x["group"] == e["group"] and x["device"] == e["device"] for x in first):
                held.put(first, e)
    out.ends = bool(after)
    last = copy.deepcopy(first)
    for e in last:
        for eid, status, reason in after:
            if e["id"] == eid and (e["status"] in held.OPEN or eid in release):
                held.close(e, status, reason, now)
        if e["kind"] == "sitting" and e["status"] in held.OPEN and set(e["dirs"]) <= set(names):
            held.close(e, "out", "committed", now)
    out.first, out.last = first, last
    # the files and the names, both from the state as it will stand
    touched = set(names) | {x["dir"] for eid, _, _ in after for x in by_id[eid]["sittings"]} if after else set(names)
    beside = []
    for e in (e for e in last if e["kind"] == "row"):
        for x in e["sittings"]:
            here = {f.split("/")[2] for f in x["files"]} or {x["dir"]}
            if e["status"] == "out":
                if any(e["id"] == eid for eid, _, _ in after):
                    touched |= here
                    out.also += [f for f in x["files"] if f.split("/")[2] not in names]
                continue
            groups = [tuple(e["group"])] + [tuple(g) for g in x.get("partners") or []]
            for n in here:
                files, have = out.stays.setdefault(n, (set(), {}))
                files |= {f for f in x["files"] if f.split("/")[2] == n}
                have.update({g: e["why_public"] if g == groups[0] else held.PARTNER for g in groups})
            if x["dir"] in names:
                out.back |= set(x["files"])
                if len(e["group"]) > 3:
                    beside.append(e)
                else:
                    out.said_back.append((held.group_text(e["group"]), e["why_public"]))
    lost = sorted(set().union(*stay.values()) - out.back) if on else []
    if lost:        # the last look (held_in_summary) asks the same state: this one asks the plan
        raise RuntimeError(f"{len(lost)} files of a row that has to stay back are not in the state ({lost[0]})")
    out.releases = held.release_words(beside)
    for n in sorted(touched):
        gone, d = set(out.stays.get(n, ((), {}))[1]), dirs_of.get(n) or held.read_dir(top, n, [])
        counted = {c["name"]: c["have"] for c in d.cells if c["group"] in gone}     # as the session counts them (dashboard_job.cells_with_records)
        out.less[n] = sum(map(bool, counted.values())) if counted else len(gone & d.groups)
        out.not_here[n] = len(counted) or len(gone)
        out.notes[n] = held.withheld_text(out.stays.get(n, ((), {}))[1])
        if n not in names:
            out.also += [f"results/raw/{n}/{f}" for f in (held.WITHHELD, "SESSION.json")]
    return out


def lines_of(n):
    return f"{n} line{'s' * (n != 1)}"


def write_row_reviews(top, dirs, results, rows):
    """REVIEW.md in a committed dir some of whose rows stayed out: the findings that name them. A dir where nothing stays
    out any more loses the one this step wrote."""
    remove_reviews(top, [f"results/raw/{n}" for n, text in rows.notes.items() if text is None])
    stamp = datetime.datetime.now().astimezone().strftime("%Y-%m-%d %H:%M %Z")
    for d in dirs:
        name = os.path.basename(d)
        found = held.live(next((r["findings"] for r in results if r["name"] == name), []))
        path = os.path.join(top, d, REVIEW)
        if not found or not rows.notes.get(name) or os.path.exists(path):
            continue
        L = [REVIEW_MARK, held.rows_title(name), "",
             f"Committed by scripts/dashboard_post.py at {stamp} without the rows of {held.WITHHELD}: their files are here, on disk only.",
             "", *[f"- beside {tag}: {lines_of(n)} held, {why}" for tag, n, why in rows.releases],
             *[f"- {text}: {why}" for text, why in rows.said_back], "", "| rule | detail |", "|---|---|"]
        L += [f"| `{f['rule']}` | " + f["detail"].replace("|", "\\|") + " |" for f in found]
        L += ["", "What each waits for: python3 scripts/dashboard_post.py --held", ""]
        with open(path, "w") as fh:
            fh.write("\n".join(L))


def write_withheld(top, notes):
    """WITHHELD.txt in each dir of `notes`, or none where nothing stays out (only a file of this step is removed) -> what
    was there before, in the same form."""
    before = {}
    for name, text in notes.items():
        p = os.path.join(top, "results", "raw", name, held.WITHHELD)
        try:
            with open(p) as fh:
                old = fh.read()
        except OSError:
            old = None
        before[name] = old
        if text and text != old:
            with open(p, "w") as fh:
                fh.write(text)
        elif not text and old is not None and old.startswith(held.WITHHELD_HEAD):
            os.remove(p)
    return before


def write_not_here(top, counts):
    """SESSION.json in each dir of `counts` {campaign dir: rows of the run that are not in the commit} -> {the dir: its text before}."""
    before = {}
    for name, n in counts.items():
        try:
            with open(os.path.join(top, "results", "raw", name, "SESSION.json"), encoding="utf-8") as fh:
                old = fh.read()
            new = held.with_not_here(old, n)
        except (OSError, ValueError):       # a run by hand has none
            continue
        before[name] = old
        write_sessions(top, {name: new} if new != old else {})
    return before


def write_sessions(top, texts):
    for name, text in texts.items():
        with open(os.path.join(top, "results", "raw", name, "SESSION.json"), "w", encoding="utf-8") as fh:
            fh.write(text)


def needs_of(results):
    """The campaign dirs a held sitting waits for: its findings that name one not yet committed."""
    return [m.group(1) for r in results for f in held.live(r["findings"])
            for m in [re.search(r"(?:admission reference|anchor phase|payload) (\S+) is neither committed", f["detail"])] if m]


def looked_mark(top, entry):
    """What can end a whole sitting's hold, as HEAD has it: the allow-list, the rules, the registries, and whether the
    dirs it waits for are there. The same mark = nothing changed since the last look."""
    paths = [ALLOW_REL, "scripts/session_check.py", "scripts/held_rows.py", "scripts/dashboard_post.py", "scripts/run_flags.py", "scripts/record_forms.py", record_forms.LIST_REL, "environment.lock.json",
             "android/engine-pins.json", "ops/beside-pins.json"] + [f"results/raw/{os.path.basename(n)}" for n in entry.get("needs") or []]
    if entry.get("details") or any(rule in held.RECORD_DETAILS for rule in entry.get("rules", ())):
        paths += ["scripts/record_truth.py", "models/file-bits.json", "models/tracked-models.json", "models/ortgenai-recipes.json"]
    return " ".join((rev(other.destination(top, p) if p.startswith("results/") else top, f"HEAD:{p}") or "-")[:12] for p in paths)


def measured_since(top, entry):
    """A later admitted sitting of the same device over the same cells file that HEAD holds, or None. A whole held sitting
    is then not needed any more, and stays out: a line written to let another run pass must not let this one out
    weeks later (its pattern can match both)."""
    repo = other.destination(top, "results/raw/" + entry["dirs"][0])
    rc, out = git(repo, "ls-tree", "-z", "--name-only", "HEAD", "results/raw/")
    day = min(entry["dirs"])[:10]
    for p in (sorted(x for x in out.split("\0") if x) if rc == 0 else []):
        n = os.path.basename(p)
        if n in entry["dirs"] or n[:10] < day or f"-dashboard-v1-{entry.get('device')}" not in n:
            continue
        x = read_session(os.path.join(top, p)) or {}
        if (x.get("phase") == "payload" and (x.get("admitted") or x.get("spread_only")) and x.get("device_key") == entry.get("device")
                and list_copy.same(x.get("cells"), entry.get("cells_file"), top) and str(x.get("started") or "") > str(entry.get("started") or "")):
            return n
    return None


def look_again(top, sw, args, started):
    """After a post: every sitting still held whole, and every one with a row that waits, is looked at again (held_rows.
    OPEN_DAYS at most) when something that can end the hold changed: an allow-list line, a registry, a rule, a dir it
    waits for. What passes goes out by itself. A whole one measured again since is set aside. Each that ends has its
    ledger line; one that stays has none (it had it when it was held). Without the switch a sitting goes out when all of it
    passes, and of the rows only those of releases beside the pinned one are looked at. After LOOK_MAX_S the rest is the
    next post's."""
    begun, entries = time.monotonic(), held.load(top)
    if held.close_committed(entries, committed(top, entries)):
        held.save(top, entries)
    jobs = collections.OrderedDict()            # the sitting's dirs -> the ids of what waits in it
    for e in entries:
        if e["status"] in held.OPEN and (e["kind"] == "sitting" or e["kind"] == "row" and (sw[ROWS_KEY] or len(e["group"]) > 3)):
            for names in ([e["dirs"]] if e["kind"] == "sitting" else [x.get("of") or [x["dir"]] for x in e["sittings"]]):
                jobs.setdefault(tuple(names), []).append(e["id"])
    for names, ids in jobs.items():
        entries = held.load(top)
        mine = [e for e in entries if e["id"] in ids and e["status"] in held.OPEN]
        dirs = ["results/raw/" + d for d in names]
        if not mine or not all(os.path.isdir(os.path.join(top, d)) for d in dirs) or any(persons_review(top, d) for d in dirs):
            continue
        since = min(e["since"] for e in mine)
        at = held.parse_now(since)
        if at is None or (datetime.datetime.now() - at).days >= held.OPEN_DAYS:
            continue
        row = {"started": now_text(), "dirs": " ".join(names)}
        whole = next((e for e in mine if e["kind"] == "sitting"), None)
        newer = measured_since(top, whole) if whole and not whole.get("sound") else None
        if newer:
            held.close(whole, "back", f"measured again in {newer}")
            held.save(top, entries)
            row.update(ended=now_text(), note=f"held since {since[:10]}, set aside: measured again in {newer}")
            write_ledger(top, row)
            log(f"{whole['id']}: {row['note']}")
            continue
        # one mark per sitting of an entry: a row held in two sittings is looked at in each
        marks = {e["id"]: looked_mark(top, e) for e in mine}
        look = [e for e in mine if e.get("always") or (e.get("looked") or {}).get(
            names[-1], None if e["since"] < started else marks[e["id"]]) != marks[e["id"]]]
        if look and time.monotonic() - begun > LOOK_MAX_S:
            log(f"{len(jobs) - list(jobs).index(names)} sittings held before are left to the next post")
            break
        if look and not (whole and whole.get("always") and whole["since"] >= started):
            log(f"--- {', '.join(e['id'] for e in look)}, held since {since} ({look[0]['why']}): looked at again")
            tmp = tempfile.mkdtemp(prefix="dashboard-post-")
            try:
                post(top, dirs, sw, argparse.Namespace(**dict(vars(args), again=True, release=set(), allow_subset=False,
                                                              page_again=False)), row, tmp)
            except Exception:  # noqa: BLE001 — it stays held, and is not tried again until something changes
                log("not looked at to the end:\n" + traceback.format_exc())
            finally:
                shutil.rmtree(tmp, ignore_errors=True)
            entries = held.load(top)
            if IN_NOW in (row.get("note") or "") or row.get("bench_commit") or whole and not any(
                    e["id"] == whole["id"] and e["status"] in held.OPEN for e in entries):
                row.update(ended=now_text(), note=f"held since {since[:10]}, goes out now; {row.get('note') or ''}".rstrip("; "))
                write_ledger(top, row)
                args.wrote.append(row)
        for e in entries:
            if e["id"] in marks and e["status"] in held.OPEN:
                e["looked"] = {**(e.get("looked") or {}), names[-1]: marks[e["id"]]}
        held.save(top, entries)


def held_rows(now=None, top=None):
    """What is held now, for the morning check: [{"id", "device", "what", "why", "since", "next", "person", "step"}]
    (scripts/held_rows.py listing)."""
    return held.listing(top or ROOT, now)


def decide(top, eid, let_out, why, sw, args, row, tmp):
    """--let-out and --keep-back on a held entry -> the exit code. Keep back: it stays out for good. Let out: a row's readings go in
    (the rest of the check still has to pass), one the job had set aside too; a whole sitting is never let out this
    way: its cause goes first (an allow-list line, the registry), then its dirs are posted."""
    entries = held.load(top)
    e = next((x for x in entries if x["id"] == eid and x["kind"] != "release" and (
        x["status"] in held.OPEN or let_out and x["kind"] == "row" and x["status"] == "back")), None)
    if e is None:
        raise Usage(f"nothing held under {eid!r}: python3 scripts/dashboard_post.py --held")
    if not let_out:
        held.close(e, "back", why)
        held.save(top, entries)
        row["note"] = f"kept back by hand: {eid} ({why})"
        log(row["note"])
        return 0
    if e["kind"] == "sitting":
        raise Usage("a whole sitting goes out once its cause is gone (an allow-list line with its reason, the registry): then "
                    "python3 scripts/dashboard_post.py " + " ".join("results/raw/" + d for d in e["dirs"]))
    if not any(x["files"] for x in e["sittings"]):
        raise Usage(f"{eid} has no reading to let out: --keep-back closes it")
    if gone_files(top, e):
        raise Usage(f"{len(gone_files(top, e))} records of {eid} are not on this disk any more: --keep-back closes it")
    dirs = ["results/raw/" + d for d in dict.fromkeys(d for x in e["sittings"] for d in x.get("of") or [x["dir"]])]
    row["dirs"] = " ".join(os.path.basename(d) for d in dirs)
    code = post(top, dirs, sw, argparse.Namespace(**dict(vars(args), release={eid})), row, tmp)
    went = any(x["id"] == eid and x["status"] == "out" for x in held.load(top))
    row["note"] = f"{'let out by hand' if went else 'not let out'}: {eid} ({why}); {row.get('note') or ''}".rstrip("; ")
    return code


def post(top, dirs, sw, args, row, tmp):
    route = other.route(top)
    if route and route.error:
        row["note"] = "held: " + route.error
        if not args.dry_run:
            other.remember(top, dirs, args.allow_subset)
        return 1
    away = [d for d in dirs if route and route.owns(d)]
    if away == dirs and away and route.broken:
        row["note"] = "held: " + route.broken
        if not args.dry_run:
            other.remember(top, dirs, args.allow_subset)
        return 1
    if away and away != dirs:
        part = {"started": now_text(), "dirs": " ".join(map(os.path.basename, away))}
        try:
            code = post(top, away, sw, args, part, tempfile.mkdtemp(dir=tmp))
        except Exception as e:
            code, part["note"] = 1, f"other repository: {e}"
        if not args.dry_run:
            write_ledger(top, dict(part, ended=now_text()))
        dirs = [d for d in dirs if d not in away]
        row["dirs"] = " ".join(map(os.path.basename, dirs))
        return post(top, dirs, sw, args, row, tmp) or code
    trials = [] if away else [d for d in dirs if trial_folder(Path(top) / d)]
    if trials:
        row["note"] = f"a trial, which is not published here: {', '.join(map(os.path.basename, trials))}"
        log(row["note"])
        if trials == dirs:
            return 0
        raise Usage(f"{row['note']}; post the others without it")
    for directory in dirs:
        if not away and unpublished_sitting(Path(top) / directory, other.unpublished(top)):
            raise Usage(f"{directory}: Results from Pixel phones are not published here.")
    notes = [other.NOTE] if away else []
    if away:
        row["note"] = other.NOTE
        log(other.NOTE)
    if not args.dry_run:
        notes += beside_log.fill(top, [d for d in dirs if not rev(top, f"HEAD:{d}/{beside_log.NAME}")])      # one that HEAD holds is not written anew
    changed, places, refused = scrub(top, dirs, args.user, args.dry_run)
    log(f"scrub: the account name -> USER, device ids -> <serial> / <device-id>, app ids -> com.USER, logcat links -> <link> in {changed} files ({places} places)"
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

    # a commit was made; or HEAD held all of it already; what fast_forward set aside; the commit went off the branch again
    did = {"commit": False, "there": False, "aside": None, "off": False, "away": bool(away)}
    try:
        if away:
            notes.append(other.prepare(top, sw["push_bench"], args.dry_run))
        return post_checked(top, dirs, sw, args, row, tmp, notes, check_user, git_busy(top), branch_of(top), did)
    except Exception:
        if away and not args.dry_run:
            other.remember(top, dirs, args.allow_subset)
        raise
    finally:
        if did["aside"] and not did["commit"]:     # after a commit copy_summary wrote the committed summary in its place
            if other.route(top):
                other.rebuild(top)
            else:
                put_back(top, did["aside"])
            log(f"put back the {len(did['aside'])} {SUMMARY_REL} file(s) set aside for the fast-forward: nothing committed")


def post_checked(top, dirs, sw, args, row, tmp, notes, check_user, busy, branch, did):
    """The post from the check on -> its exit code."""
    names = [os.path.basename(d) for d in dirs]
    release, again = getattr(args, "release", None) or set(), getattr(args, "again", False)
    if sw["push_bench"] and not args.dry_run and not again and not busy and branch:
        args.now += off_main(top, branch)[1]    # what the hook stops by now would hold back this sitting and the fast-forward
    entries = held.load(top)

    def looked():
        """The check, and what it says of the rows, on the checkout as it stands: by the pins, the lists and the checker of its commit."""
        results = check(top, dirs, check_user, tmp, screen=not args.dry_run, allow=main_allow_list(top, tmp))["dirs"]
        waived = waive_subset(top, results, dirs) if args.allow_subset else []
        for n, rules in waive_pins(top, results):
            log(f"{n}: committed as it is, and judged by the version pins before that ({', '.join(rules)} let through)")
        dirs_of = the_plan = None
        if (release or any(verdict_of(r) != "PASS" or r.get("release_slower") for r in results) or any(e["status"] in held.OPEN for e in entries)):
            try:
                screens = {}
                dirs_of = {n: held.read_dir(top, n, files_of(top, d), screens) for n, d in zip(names, dirs)}
                the_plan = held.plan(results, dirs_of)
            except Exception as e:  # noqa: BLE001 — rows are an addition: without them the sitting is judged whole, as before
                dirs_of = the_plan = None
                notes.append(f"rows not read ({type(e).__name__}: {short(str(e), 120)}): the sitting is taken whole")
                log("rows not read:\n" + traceback.format_exc())
        return results, waived, dirs_of, the_plan

    # A sitting is judged on the checkout it was measured from, and that moves to main after the check. Main's allow-list counts
    # from its push on, so main is fetched before. Once a post: main() looks at what the move brought before it writes the ledger
    # line, and the second look at older sittings (look_again) comes after that
    moves = not busy and branch and not again
    if moves and sw["push_bench"] and not args.dry_run:
        fetch_main(top)
    seen = looked()
    if moves:
        was = rev(top, "HEAD")
        ff_note, did["aside"] = fast_forward(top, branch, sw["push_bench"], args.dry_run,
                                               first=lambda commit: does_not_start(top, commit))
        if ff_note:
            notes.append(ff_note)
        n = sum(len(live_findings(r)) for r in seen[0])
        if n and rev(top, "HEAD") != was:
            # main may have what this checkout lacked: the pin of an engine that is newer here, a run flag. A wrong engine is found
            # on both commits, one whose pin moved since the run on one of them only: the check that finds less counts
            said = len(notes)
            try:
                then = looked()
                m = sum(len(live_findings(r)) for r in then[0])
            except Exception as e:  # noqa: BLE001 — the first check stands
                then, m = seen, n
                log(f"check: not once more on {rev(top, 'HEAD')[:8]}: {type(e).__name__}: {short(str(e), 160)}")
            log(f"check: once more on {rev(top, 'HEAD')[:8]}: {m} findings there, {n} on {was[:8]}: the {'second' if m < n else 'first'} counts")
            if m < n:
                seen = then
            else:
                del notes[said:]
    results, waived, dirs_of, the_plan = seen
    verdicts = {r["name"]: verdict_of(r) for r in results}
    row["check"] = " ".join(f"{n}={verdicts.get(n, '?')}" for n in names)
    # no launch of a phone named its CPU part: the ledger note says it once, and scripts/night_report.py calls for it
    for text in dict.fromkeys(text for r in results for text in r.get("cpu_part_unread") or []):
        notes.append(text)
        log("WARN " + text)
    for n, left, what in waived:
        log(f"--allow-subset: {n}: {left} ({what}) left out of this commit")
    # a flag no reader knows costs its own runs, and holds the sitting only where it empties a row that had a number
    # (the checker's unknown-flag): either way the ledger note names it and the record
    unknown = [text for r in results for text in r.get("unknown_flags") or []]
    notes += unknown
    for text in unknown:
        log("WARN " + text)
    # what the checker says of a sitting and does not hold it for: the morning sheet reads it in the note
    marks = [f"{r['name']}: {m['rule']}: {m['detail'].replace(';', ',')}" for r in results for m in r.get("marks") or []]
    notes += [MARKED + text for text in marks]
    for text in marks:
        log(MARKED + text)
    held_dirs = [n for n in names if verdicts.get(n) != "PASS"]
    held.close_committed(entries, committed(top, entries))
    remembered = []

    def hold_whole(reasons, needs=(), always=False, sound=False):
        """A whole sitting that stays: remembered, so that a later post looks at it again (`always`: at every one, git's own
        state held it; `sound`: nothing is wrong with its data, so a later sitting does not replace it). The rows this post
        was about to hold back are not: they are the sitting's again."""
        if args.dry_run:
            return
        if not sw[ROWS_KEY]:
            if did["away"]:
                other.remember(top, dirs, args.allow_subset)
            return
        if all(rev(other.destination(top, d), f"HEAD:{d}/SESSION.json") for d in dirs):
            return      # what HEAD holds is not held: a row of it may still wait, which has an entry of its own
        seen = dirs_of or {n: held.Dir(n, read_session(os.path.join(top, d)), []) for n, d in zip(names, dirs)}
        state = copy.deepcopy(entries)
        entry = dict(held.sitting_entry(seen, reasons, needs), always=always, sound=always or sound)
        details = [f["detail"] for r in results for f in held.live(r["findings"]) if f["rule"] in held.RECORD_DETAILS]
        if details:
            entry["details"] = details
        held.put(state, entry)
        held.save(top, state)
        remembered.append(True)

    # a release beside the pinned one needs no switch: nothing about it can change a pinned number
    rows_on = sw[ROWS_KEY] or bool(release) or (the_plan is not None and held.beside_only(the_plan) and held.BESIDE)
    if held_dirs and (the_plan is None or the_plan.whole or not rows_on):
        rules = sorted({f["rule"] for r in results if r["name"] in held_dirs for f in r["findings"]
                        if not f.get("allowed_by") and not f.get("waived")})
        why = (f"{', '.join(f'{n} {verdicts.get(n)}' for n in held_dirs)} (rules: {', '.join(rules)}); "
               + ("a sitting is committed whole or not at all" if not sw[ROWS_KEY] or the_plan is None else
                  "the whole sitting stays: " + "; ".join(the_plan.whole)))
        step = flag_step(results, held_dirs, dirs)      # the ledger line ends with it
        told = [] if args.dry_run or again or set(rules) <= WAITS else held_retakes(top, names, rules)
        would = rows_would(the_plan, dirs_of) if the_plan is not None and not sw[ROWS_KEY] else ""
        notes.append("held: " + "; ".join([why, *filter(None, [would]), *told]) + step)
        why += step
        if would:
            log(would)
        row["note"] = "; ".join(notes)
        if args.dry_run:
            log("would hold: " + why + " [dry-run: no REVIEW.md]")
        elif again:
            mark = review_check(top)
            if all(own_review(top, d) for d in dirs) and any(reviewed_with(top, d) != mark for d in dirs):
                write_reviews(top, dirs, results, verdicts, why)
            log("still held: " + why)
        else:
            write_reviews(top, dirs, results, verdicts, why)
            log("held: " + why + f"; REVIEW.md in {len(dirs)} dirs")
        hold_whole(the_plan.whole if the_plan else rules, needs_of(results), sound=set(rules) <= WAITS)
        return 1

    if held_dirs:       # it goes on: the rows that a finding names stay back below
        notes += the_plan.anchor
        for text in the_plan.anchor:
            log("rows: " + text)

    def hold_git(why, said=None):
        notes.append("held: " + why)
        row["note"] = "; ".join(notes)
        row["retry_held"] = why.startswith("not committed:")
        if not args.dry_run:
            mark = review_check(top)
            if not again or said or any(reviewed_with(top, d) != mark for d in dirs):
                write_reviews(top, dirs, results, verdicts, why + " (every dir passed the checker)" * (not held_dirs), said)
        log("held: " + why)
        if not said or again:       # what the pre-push hook stops is tried again by post_again, once a day
            hold_whole([why], always=True)
        return 1

    def hold_message(why):
        """The generated message is at fault, not the dirs: held, the ledger line, no REVIEW.md."""
        if not args.dry_run:
            remove_reviews(top, dirs)
        notes.append("held: " + why)
        row["note"] = "; ".join(notes)
        log("held: " + why)
        hold_whole([why], sound=True)
        return 1

    if busy:
        return hold_git(f"a {busy} is in progress in the checkout: post again when it is done")
    if not branch:
        return hold_git("HEAD is detached: the post commits onto a branch")
    own = [n for d, n in zip(dirs, names) if persons_review(top, d)]
    if own and not args.dry_run:        # no commit holds its words
        return hold_message(f"{', '.join(own)}: a person's {REVIEW} is there; take it away, then post again")
    kept = held.kept_files(entries, names)
    rows = None
    if the_plan is not None and (rows_on or kept):
        rows = rows_step(top, dirs, entries, results, the_plan, dirs_of, rows_on, release, getattr(args, "why", None) or "")
    elif kept:      # the rows could not be read: what was held back stays back
        rows = Rows(entries)
        rows.back = set(kept)
        rows.stays = {n: ({f for f in kept if f.split("/")[2] == n}, {}) for n in names}
    if rows:
        for line in rows.log:
            log("rows: " + line)
        for text, why in rows.said_back:
            log(f"rows: held back: {text} ({why})")
        for tag, n, why in rows.releases:
            log(f"rows: beside {tag}: {lines_of(n)} held, {why}")
        if again and not rows.ends and not args.dry_run and all(rev(other.destination(top, d), f"HEAD:{d}/SESSION.json") for d in dirs):
            log("nothing ends and HEAD has these dirs: no summary is built")
            held.save(top, rows.last)
            return 0
    before, sessions = {}, {}
    if rows and not args.dry_run:       # first the rows that stay back: a stop from here on leaves them named, never lost
        before, sessions = write_withheld(top, rows.notes), write_not_here(top, rows.not_here)
        held.save(top, rows.first)
    try:
        return post_commit(top, dirs, sw, args, row, tmp, notes, results, waived, branch, rows, hold_git, hold_message, did)
    finally:
        if rows and not args.dry_run and not (did["commit"] or did["there"]):
            write_withheld(top, before)
            write_sessions(top, sessions)
            if not remembered:
                held.save(top, entries)
        elif rows and not args.dry_run and not did["off"]:
            write_row_reviews(top, dirs, results, rows)


def post_commit(top, dirs, sw, args, row, tmp, notes, results, waived, branch, rows, hold_git, hold_message, did):
    """The commit of the dirs, less the rows that stay back, and every step after it -> the exit code."""
    names = [os.path.basename(d) for d in dirs]
    back, also = (rows.back, rows.also) if rows else (set(), [])

    def facts_of():
        f = sitting_facts(top, dirs, results, back, rows.less if rows else None)
        back_ = [(f"beside {tag}", f"{lines_of(n)}, {why}") for tag, n, why in rows.releases] + rows.said_back if rows else []
        return dict(f, rows_back=back_, rows_in=rows.said_in) if rows else f

    def settled(sha=None):
        """The state once HEAD holds what this post let out."""
        if not rows or args.dry_run:
            return
        for e in rows.last:
            if sha and e["kind"] == "row" and {x["dir"] for x in e["sittings"]} & set(names):
                e["commit"] = sha
        if sha:
            remember_step(top, sha, rows.entries, rows.last)
        held.save(top, rows.last)
        notes.extend(f"beside {tag}: {lines_of(n)} held, {why}" for tag, n, why in rows.releases)
        for text, what in ((HELD_NOW, [f"{t} ({w})" for t, w in rows.said_back]),
                           (IN_NOW, [f"{t} of {n}" for t, n in rows.said_in])):
            if what:
                notes.append(text + ", ".join(what))

    if did["away"]:
        msg = commit_message(facts_of(), None, None, waived)
        if REFUSED_WORDS.search(msg):
            return hold_git("the generated message carries a word the commit-msg hook refuses")
        if STANDING_WORDS.search(msg):
            return hold_message("the generated message carries a percentage or a standing word")
        log("message: " + msg.strip())
        if args.dry_run:
            row["note"] = "; ".join(notes + ["dry-run: nothing written"])
            return 0
        target = other.Post(sys.modules[__name__], top, dirs, tmp, back, also, sw["push_bench"])
        if rows and rows.stays and held_in_summary(target.tree, target.before, rows.stays):
            return hold_git("a row that stays back is in the other repository's summary")
        sha = target.commit(msg)
        row["bench_commit"] = sha
        did["commit"] = True
        remove_reviews(top, dirs)
        settled(sha)
        other.rebuild(top)
        row["note"] = "; ".join(notes)
        row["push_bench"] = target.send(sha)
        notes.append(red_step(top, target.tree, None, dirs, False, tmp)[0])
        answer_earlier(top, target.tree, notes, tmp)
        row["note"] = "; ".join(notes)
        return 0

    if not args.dry_run:
        beside_log.leave_out(top, back)
    retrying = False
    for attempt in (1, 2, 3):
        head = rev(top, "HEAD")
        work = os.path.join(tmp, f"commit-{attempt}")
        os.makedirs(work)
        index, tree, lines_a, lines_b = build_tree(top, head, dirs, work, back, also)
        if rows and rows.stays:
            left = held_in_summary(tree, git(top, "show", f"{head}:{SUMMARY_CSV}")[1], rows.stays)
            if left:
                return hold_git(f"a row that stays back is in the rebuilt summary: {short('; '.join(left), 200)}")
        rc, _ = git(top, "diff", "--cached", "--quiet", head, index=index)
        if rc == 0:
            if not args.dry_run:
                remove_reviews(top, dirs)
            notes.append("nothing to commit: the dirs and the summary are in HEAD already")
            log(notes[-1])
            did["there"] = True
            settled()
            target = rev(top, f"refs/remotes/origin/{PUSH_BRANCH}")
            if (not args.dry_run and sw["push_bench"] and target
                    and git(top, "merge-base", "--is-ancestor", head, target)[0] == 1
                    and results_commit(top, head)):
                sha = head
                retrying = True
                facts = dict(facts_of(), page_again=args.page_again)
                break
            if args.page_again and not args.dry_run:
                unpushed = not target or git(top, "merge-base", "--is-ancestor", head, target)[0] != 0
                if head != target and not (unpushed and results_commit(top, head)):
                    return hold_message(f"--page-again builds from a HEAD that is origin/{PUSH_BRANCH} or an unpushed "
                                        f"results commit; {head[:8]} is neither (push or fast-forward it first)")
                sha = head
                retrying = True
                facts = dict(facts_of(), page_again=True)
                break
            row["note"] = "; ".join(notes + [w for w in [sw.get("not_sent")] if w])
            return 0
        facts = facts_of()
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
        sha, why, said = commit_index(top, index, head, branch, msg_file, list(dirs) + [SUMMARY_REL] + also, sw["push_bench"])
        if sha:
            did["commit"] = True
            remove_reviews(top, dirs)
            break
        if not why.startswith("moved:") or attempt == 3:
            return hold_git(f"not committed: {why}", said)
        log(f"HEAD moved while the summary was built ({why}); building again on the new HEAD")
    row["bench_commit"] = sha
    row["summary_lines"] = f"{lines_a} -> {lines_b}"
    if retrying:
        log(f"{'the page again from' if facts.get('page_again') else 'retrying the push of'} existing bench commit {sha[:8]}")
    else:
        settled(sha)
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
            log(note)
            notes.append(note)
            row.update(page=note, push_page=note, publish=note, note="; ".join(notes))
            notes.append(red_step(top, tree, None, dirs, False, tmp)[0])       # it needs no page
            log(notes[-1])
            answer_earlier(top, tree, notes, tmp)
            row["note"] = "; ".join(notes)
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
    except Exception:       # behind a check that worked: its word stays, and the posts before this one are answered as ever
        answer_earlier(top, tree, notes, tmp)
        row["note"] = "; ".join(notes)
        raise
    finally:
        if page_lock:
            page_lock.close()
    answer_earlier(top, tree, notes, tmp)
    for key in SWITCH_KEYS:
        log(f"{key}: {row[key]}")
        if sw[key] and re.match(r"(push refused|push failed|publish failed)", row[key]):
            code = 1
    if sw["push_bench"] and row["push_bench"].startswith("push failed") and "rejected]" not in row["push_bench"]:     # not by the remote
        why, now = off_main(top, branch, dirs)
        args.now += now
        if why:
            did["off"] = True
            notes[:] = [n for n in notes if not n.startswith((IN_NOW, HELD_NOW))] + [why]     # its rows are the sitting's again
    row["note"] = "; ".join(notes)
    return code


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("dirs", nargs="*", help="the sitting's campaign dirs (results/raw/<campaign>)")
    ap.add_argument("--answers", action="store_true", help="post only the named school maths counts")
    ap.add_argument("--held", action="store_true", help="print what is held now, what comes next and a person's command")
    ap.add_argument("--let-out", metavar="ID", help="by hand: the held row's readings go in (with --why)")
    ap.add_argument("--keep-back", metavar="ID", help="by hand: the held row or sitting stays out for good (with --why)")
    ap.add_argument("--why", help="the reason, for the ledger and the state (never in the commit)")
    ap.add_argument("--left", action="store_true",
                    help="no dirs: push the results that earlier posts committed here and could not push")
    ap.add_argument("--goes-on", action="store_true",
                    help="the firing that starts this post has more to do: the checkout stays where it is")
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
    ap.add_argument("--alone", action="store_true",
                    help="after this post, try none of the sittings held earlier")
    ap.add_argument("--review-again", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--user", default=getpass.getuser(),
                    help="the account name the scrub replaces and the checker looks for (default: this account)")
    ap.add_argument("--page-lock-timeout", type=float, default=PAGE_LOCK_TIMEOUT,
                    help="seconds to wait for the shared page checkout (default 1200)")
    ap.add_argument("--lock-timeout", type=float, default=1800,
                    help="seconds to wait for another post to finish (default 1800)")
    args = ap.parse_args(argv)
    if any(not math.isfinite(t) or t < 0 for t in (args.lock_timeout, args.page_lock_timeout)):
        ap.error("lock timeouts must be finite nonnegative seconds")
    word = args.let_out or args.keep_back
    if args.answers and (not args.dirs or not all(map(count_path, args.dirs))):
        ap.error("--answers needs results/school-maths/DATE/FILE.jsonl paths")
    if bool(args.dirs) + args.left + bool(args.held) + bool(args.let_out) + bool(args.keep_back) != 1:
        ap.error("give the campaign dirs, or one of --left, --held, --let-out ID, --keep-back ID")
    if word and not (args.why or "").strip():
        ap.error("--let-out and --keep-back need --why: the reason is the record of the decision")
    if args.held:
        for x in held_rows():
            print(f"{x['since']}  {x['device']}  {x['what']}: {x['why']}\n    {x['next']}" + "".join(f"\n    {step}" for step in x["step"].split("   or   ") if step))
        return 0
    started, args.now = now_text(), []
    try:
        if args.answers:
            top, dirs = checkout_here(), args.dirs
        else:
            top, dirs = resolve(args.dirs) if args.dirs else (checkout_here() if args.left else os.path.realpath(ROOT), [])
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
    log((f"{len(dirs)} dirs in {top}: {row['dirs']}" if dirs else f"what earlier posts left in {top}")
        + "; switch " + ", ".join(f"{k} {'on' if sw[k] else 'off'}" for k in SWITCH_KEYS)
        + f", page repo {sw['page_repo'] or 'none'}" + (f" ({sw['not_sent']})" if sw["not_sent"] else "")
        + (" [dry-run]" if args.dry_run else ""))
    lock = None
    if not args.dry_run:
        lock, holder = take_lock(top, args.lock_timeout)
        if lock is None:
            if dirs and not args.answers and other.route(top):
                other.remember(top, dirs, args.allow_subset)
            row.update(ended=now_text(), note=f"busy: another post holds {LOG_REL}/{LOCK_NAME} (pid {holder})")
            write_ledger(top, row)
            log(row["note"])
            return 1
    tmp = tempfile.mkdtemp(prefix="dashboard-post-")
    before = rev(top, "HEAD")
    try:
        # Another post may have tried this sitting while the retry was waiting for the lock.
        if args.review_again and not any(names == row["dirs"] and changed for names, _, changed, _ in stopped_sittings(top)):
            if lock:
                lock.close()
            return 0
        if args.left and sw["push_bench"] and other.route(top):
            dirs = other.waiting(top, ledger_rows(top))
            row["dirs"] = " ".join(map(os.path.basename, dirs))
        code = (decide(top, word, bool(args.let_out), args.why.strip(), sw, args, row, tmp) if word else
                post_counts(top, dirs, sw, args, row, tmp) if args.answers else
                post(top, dirs, sw, args, row, tmp) if dirs else 0)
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
    if not args.dry_run and (args.left or not row.get("bench_commit")):
        try:
            went = push_left(top, sw, row)
            code = code if dirs or went is not False else 1
        except Exception as e:  # noqa: BLE001 - what this post found stands, and its line is written
            code = code if dirs else 1
            row["note"] = (row.get("note", "") + f"; the results of earlier posts could not be sent: {type(e).__name__}: {short(str(e), 200)}").strip("; ")
            log("error:\n" + traceback.format_exc())
    if not args.dry_run and not args.goes_on:
        try:
            note = settle(top, sw["push_bench"])
            if note and note not in row.get("note", ""):
                row["note"] = "; ".join(filter(None, (row.get("note"), note)))
        except Exception:  # noqa: BLE001 - everything is committed and pushed: the next firing's beginning moves the checkout
            log("error:\n" + traceback.format_exc())
    # this post moved the checkout to what others pushed: said now when the next firing would not start with it, and nothing is held
    after = rev(top, "HEAD")
    if before and after and before != after and git(top, "diff", "--quiet", before, after, "--", ".", ":(exclude)results")[0] == 1:
        why = start_error(top)
        if why:
            row["note"] = (row.get("note", "") + f"; the checkout is on {after[:8]}, the weekly job does not start with it ({why}; "
                           "repair before tonight").strip("; ")
    row["ended"] = now_text()
    args.wrote = [row]      # this post's ledger lines: its own, and one for each earlier sitting that goes out with it
    if not args.dry_run:
        if dirs or word or row.get("note"):
            write_ledger(top, row)
        if code != 2 and not (args.left or args.answers or args.alone):
            try:
                look_again(top, sw, args, started)
            except Exception:  # noqa: BLE001 — an old sitting's trouble is not this one's
                log("the sittings held before were not looked at:\n" + traceback.format_exc())
        lock.close()
    fell = unlooked(args.wrote)
    code = code or (UNSEEN if fell and not args.dry_run else 0)
    log(f"exit {code}" + (f": {'bench commit' if 'nothing to commit' in row.get('note', '') else 'committed'} "
                               f"{row['bench_commit'][:8]}" if row.get("bench_commit") else "")
        + (f"; {NO_DROPS}: {fell[-1][1]}" if fell else "") + (f"; {row['note']}" if row.get("note") else ""))
    after_push = (row.get("push_bench") or "").startswith("pushed")
    if not (args.dry_run or args.alone) and (args.now or after_push or row.get("bench_commit") and not code or row.get("retry_held")):
        post_again(top, args, started[:10], after_push or bool(args.now))
    return code


if __name__ == "__main__":
    sys.exit(main())

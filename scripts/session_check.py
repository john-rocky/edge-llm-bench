#!/usr/bin/env python3
"""session_check — the review a person did before committing a dashboard job's campaign dirs,
as code: PASS / HOLD / FAIL per dir.

  python3 scripts/session_check.py <campaign dir>... [--json <out>] [--markdown <out>]
                                   [--no-text-screen]
  python3 scripts/session_check.py results/raw/2026-12-04-dashboard-v1-s26-b1-android

Rules, their sources (commit hashes, doc sections) and the allow-list format:
docs/session-check-v1.md. Verdicts:

  PASS  commit as is: every rule passed, or a finding is excused by an allow-list line
        (ops/session-check/allow-list.tsv: rule, dir glob, detail substring, commit, reason).
        A mark holds nothing: a number is missing or less sure, none is wrong
  HOLD  a person decides: a timeout, a partial sitting, a FAILURES / LEVEL / DEGENERATE line,
        a text-check FAIL, an engine stamp off the registry, a prompt that did not reach the
        engine whole, a cell's prefill more than PREFILL_DROP_PCT below its previous admitted
        sitting on the same file (prefill-drop; a note where the older release, in turns beside a newer
        one, shows that the newer one is slower), a Mac or iPhone sitting whose records are of another device, another
        time or another context than it was asked for, or hold one pass twice (scripts/sitting_facts.py), an Android reply
        that is empty or broken, or whose prompt never arrived (one that repeats itself or is off the question is a note;
        a Mac / iPhone reply is screened into text_screen.json instead, a note), a dir that is not
        a job campaign
        (a DDP dir is a job campaign when the job's SESSION.json names it: a lab unit's sitting,
        kind "job payload (ddp)", read by the job-session rules without the anchor-pair ones)
  FAIL  do not commit: refused at admission, a stopped sitting's quarantine, no SESSION.json
        in a dir the job made, an unscrubbed or execution-level DDP logcat, model weights, a
        trace or an engine binary, a credential, a payload whose anchor phase is gone, a LiteRT-LM
        cell of an older release than the newest one a platform's pin names on the sitting's day
        (pin-drift), a LiteRT-LM headline cell off the protocol (protocol-off: context 2048,
        or N for a declared context ladder, a model id ending in _ctx<N>; the protocol cell also
        prefill 1024 and decode 256). These two take no allow-list line. An Android LiteRT-LM GPU
        cell whose runs did not all load Google's prebuilt GPU accelerator at run time
        (gpu-accelerator-static: conditions.gpuAccelerator, or the raw log's registration line),
        and so for llama.cpp: a cell on an Adreno GPU that ran without Qualcomm's kernel library though
        its build brings it (gpu-kernels-builtin: conditions.gpuKernelLibrary)
      - an Android llama.cpp run on its own build's parts (engine-part: conditions.engineParts, or the raw log's lines)

Exit 0 = every dir PASS, 1 = a HOLD or a FAIL, 2 = usage. Reads: the dirs, the git index and
HEAD of the repo that holds them (tracked files, the committed results/summary as the history of
prompt token counts), the pin registries as they stood when the sitting ran, and the job's logs
and ledger under logs/dashboard-job/. Needs no device and no network. Writes, besides --json /
--markdown, one file: text_screen.json in a job dir with Mac / iPhone text cells the runner did
not check (the text screen: the reply proxies' verdict per run, which results/summary reads into
text_check), only when its content changed; and reply_fell.json in an Android dir with launches whose
reply fell (check_fell; results/summary reads it into run_flags: they count, marked, without an order); --no-text-screen writes nothing and judges the dirs
as if it were written.

What stays a person's: reading one reply per cell. The markdown output lists one sample per
cell with text; no verdict reads it (docs/session-check-v1.md, "A person reads").
"""
import argparse
import collections
import csv
import datetime
import fnmatch
import getpass
import glob
import io
import json
import os
import re
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.path.insert(0, os.path.join(ROOT, "android", "bench"))
sys.path.insert(0, os.path.join(ROOT, "android", "ddp"))
from build_summary import (REPLY_FELL, TEXT_SCREEN, TEXT_SCREEN_SCHEMA, as_csv_row, cell_key_of, context_tokens_of,  # noqa: E402
                           cpu_cap_drop_of, device_row, campaign_records, keyed_jsonl_text, two_forms_of, mark_first_ever_launches, platform_of, prompt_version_of, record_arm)
from bench_common import JAPANESE_TASK, TEXT_KINDS, prompt_of_record, text_prompt, drafter_of, logical_model, METAL_ARM, without_metal, plain_arm, release_of_stamp  # noqa: E402
from version_pins import (RELEASE_TAG_RE, block_applies, llama_before, registry_files, registry_pin as pin_for_arm,  # noqa: E402
                          release_of)
from cell_gate import fell  # noqa: E402
from parsers import llama_cpu_part_unsaid, llama_launch_parts, llama_looks, llama_part_elsewhere  # noqa: E402
from dashboard_job import anchor_cells, beside_cell_of, counted_stats, is_beside_capture, load_cells, session_stats  # noqa: E402
from parsers import GPU_ACCELERATOR_PREBUILT, builds_weight_cache, litert_gpu_accelerator, text_integrity  # noqa: E402
from render_leaderboard import (CPU_CAP_EXEMPT_ARMS, CPU_CAP_MAX_DROP_PCT, FIRST_TOKEN_APART, START_DROP, arm_row, cell_row,  # noqa: E402
                                drafter_key, is_full_and_counted, on_lab_phone, place, program, prompts_unlike, shallow_cap, text_fail_flags)
import changed  # noqa: E402
import count_moves  # noqa: E402
import held_rows  # noqa: E402
import lab_pairs  # noqa: E402
import list_copy  # noqa: E402
import measured_files  # noqa: E402
import not_run  # noqa: E402
import prompt_clock  # noqa: E402
import record_truth  # noqa: E402
import record_conditions  # noqa: E402
import record_forms  # noqa: E402
from validate_cells import MAC_BESIDE_PROGRAMS  # noqa: E402
import run_flags  # noqa: E402
import same_way  # noqa: E402
from scrub import scrub_text  # noqa: E402
from regression_watch import DEFINITIONS, headline, load_definitions, point_of  # noqa: E402
from render_dashboard import ctx_key, same_file  # noqa: E402
import sitting_facts  # noqa: E402
import stored_reply  # noqa: E402
from stored_reply import read_text  # noqa: E402
from validate_cells import METAL_BUILD, is_release, sampler_of  # noqa: E402

ALLOW_LIST = os.path.join(ROOT, "ops", "session-check", "allow-list.tsv")
SESSION_SCHEMA = "dashboard-job-session.v1"
JOB = "dashboard-v1"            # the "job" value scripts/dashboard_job.py write_session stamps
# a Developer Device Platform lab unit's sitting the job ran (dashboard_job.py ddp_sitting): no anchor
# phase, its runs carry their own cap marks and text check (docs/dashboard-autopilot-v1.md §9)
JOB_DDP = "job payload (ddp)"
# a machine of its own, measured by its own weekly firing (dashboard_job.HOST_RUNNERS): no anchor phase either
JOB_HOST = "job payload (own machine)"
HOST_PLATFORMS = ("windows", "linux")
DASHBOARD_CAMPAIGN = "-dashboard-v1-"
ANCHOR_CAMPAIGN_RE = re.compile(r"-dashboard-v1-.*-anchor-")
STOPPED_RE = re.compile(r"-stopped(-|$)")
PLATFORM_OF_TOKEN = {"mac": "mac", "ios": "iphone", "android": "android", "linux": "linux"}   # dir suffix -> bench platform
MIN_ANCHOR_RUNS = 2             # schedule.json admission.min_anchor_runs (design §4)
# the largest file ever committed under results/raw is 4,961,673 bytes (git ls-tree, 2026-10-18)
BIG_FILE_BYTES = 5_000_000
# model weights and raw traces (.gitignore "Models and weights — never commit"; 7362040, f3db1b2),
# and engine binaries (.gitignore android/bin/: build output; no executable or library has ever
# been committed under results/raw)
WEIGHT_TRACE_EXT = (".litertlm", ".gguf", ".pte", ".onnx", ".onnx.data", ".safetensors", ".bin",
                    ".tflite", ".task", ".mlpackage", ".mlmodelc", ".mlmodel", ".aimodel",
                    ".perfetto-trace", ".trace", ".perf.data", ".xnnpack_cache",
                    ".so", ".dylib", ".a", ".apk", ".aar", ".ipa")
BINARY_MAGIC = (b"\x7fELF", b"\xcf\xfa\xed\xfe", b"\xce\xfa\xed\xfe", b"\xca\xfe\xba\xbe")
# credentials (memory: xctrace bundles, ps eww and crash dumps carry ANTHROPIC_API_KEY; c32f470)
SECRET_RES = [
    ("anthropic key", re.compile(r"sk-ant-[A-Za-z0-9_-]{20,}")),
    ("anthropic key variable", re.compile(r"ANTHROPIC_API_KEY\s*[=:]\s*[\"']?[A-Za-z0-9_-]{8,}")),
    ("hugging face token", re.compile(r"\bhf_[A-Za-z0-9]{30,}")),
    ("github token", re.compile(r"\b(gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{40,})")),
    ("aws key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("private key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("google oauth token", re.compile(r"\bya29\.[0-9A-Za-z_-]{20,}")),
    ("google api key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("slack token", re.compile(r"\bxox[baprs]-[0-9A-Za-z-]{10,}")),
]
# the reply proxies' text screen is the Android runner's own (fairness-rules §12): the task
# prompts' subject is on-device AI, so a reply without its terms is off the prompt
TEXT_TASKS = stored_reply.TASKS
REPLY_RULES = ("reply-empty", "reply-loop", "reply-off-task")
JAPANESE_REPLY_RULES = (*REPLY_RULES, stored_reply.WRONG_LANGUAGE)
# the text screen (2026-10-19): the Mac and iPhone runners check no decoded text, so their text cells'
# proxy verdicts go per run into <dir>/text_screen.json, which build_summary reads into text_check
# and the page shows as text-fail (a broken run marked, not its number dropped from the page); an
# Android cell the runner did not check keeps its reply-empty finding (the runner's check is the rule)
SCREEN_PLATFORMS = ("mac", "ios")
# what a changed screen is: every key but written_at / written_by
SCREEN_CONTENT = ("schema", "about", "rules", "cells")
SCREEN_ABOUT = ("scripts/session_check.py's text screen of this dir's Mac / iPhone text cells without a "
                "runner text check: the reply proxies per run (run_rules, by record id; [] = passed), "
                "read by scripts/build_summary.py into results/summary text_check (docs/session-check-v1.md)")
PROTOCOL_TASK_PREFIX = "native-benchmark-"
# the protocol (methodology/protocol-gemma4.md "The spec"): LiteRT-LM's benchmark() at
# exactly 1024 prefill and 256 decode tokens with the context forced to 2048, and the page's overview
# workload, the cross-arm 1K task, at the same forced context (protocol-off)
PROTOCOL_CELL = "native-benchmark-1024x256"
HEADLINE_TEXT_TASK = "long-context-1024-gen256"
PROTOCOL_CONTEXT, PROTOCOL_PREFILL, PROTOCOL_DECODE = 2048, 1024, 256
# a declared context ladder of the protocol: one model id per allocation, ..._ctx<N> (protocol-off reads N)
DECLARED_LADDER_RE = re.compile(r"_ctx(\d+)$")
# LiteRT-LM's arms on the release build (registry_pin leaves litert-lm-npu out: a side build)
LITERT_RUNTIMES = ("litert-lm", "litert-lm-cpu", "litert-lm-cpu-ynnpack", "litert-lm-cpu-xnnpack", "litert-lm-gpu", METAL_ARM)
# the platform blocks of environment.lock.json arms.litert-lm, each a pin from its since day (before
# the ios block's since the iPhones read default_tag)
LITERT_PIN_BLOCKS = ("mac", "android", "ios")
# gpu-accelerator-static (2026-11-03): the arms whose records name the GPU accelerator they ran
# (Android LiteRT-LM GPU: run_cell.py and android/ddp/record.py write conditions.gpuAccelerator from the
# engine's registration line, parsers.litert_gpu_accelerator; a record from before reads its raw log).
# Only Google's prebuilt accelerator, loaded at run time, measures the engine the page names: the one
# bazel compiled from the open-source tree read 0.3-0.6x its GPU prefill on the same phone and file
# (the Galaxy S26 A/B of 2026-11-03, one LiteRT-LM commit and file: 1,506.9 against 2,617.9 tok/s)
GPU_ACCELERATOR_ARMS = ("litert-lm-gpu",)
# gpu-kernels-builtin: the same for llama.cpp's part from the GPU's maker, Qualcomm's OpenCL kernels, which llama.cpp's file for
# Snapdragon phones brings from b13400 on. Without the library the engine runs on, and reads the prompt with its built-in kernels.
# Its log does not say so at our settings (common/fit.cpp takes that line out), so only the record's field counts. The library has
# kernels for these GPUs of our phones (llama.cpp's docs/backend/OPENCL.md); on any other the built-in ones run either way.
GPU_KERNELS_ARMS = ("llama.cpp-gpu",)
GPU_KERNELS_FILE = "libadreno-opencl-kernels.so"
GPU_KERNELS_ADRENO = ("840", "850")
# prefill-drop: the % a cell's prefill (render_leaderboard.arm_row) may fall below the same cell's
# in its previous admitted sitting (same device, arm, model id, model sha256, task, context and prompt
# version) before the sitting is held for a person; the one place the line is set
PREFILL_DROP_PCT = 25.0
# a newer release that is slower (2026-12-23): a prefill-drop against an older release's number is that release's own speed, a
# note and no finding, where the older release ran in turns beside it on the same phone and shows that the phone was well
# (check_release_prefill, slower_in_turns). Every number of the rule:
# Largest allowed drop of the older release against its own previous sitting.
SLOWER_OLD_DROP_PCT = 10.0
# At this smaller drop, ask for a repeat even if the release comparison passes.
SLOWER_OLD_LOW_PCT = 5.0
# in every round the newer one reads at least this far below the older one's launch right beside it: half of PREFILL_DROP_PCT,
# so that one round in which both read alike keeps the finding
SLOWER_ROUND_PCT = PREFILL_DROP_PCT / 2
# the rounds it takes, and the counted ones among them: a round in which a launch built the engine's cache is in no number and no
# count, so in a release's first sitting a runs=3 cell has two counted rounds; the first one only has to agree
SLOWER_MIN_ROUNDS, SLOWER_MIN_COUNTED = lab_pairs.MIN_PAIRS, 2
# two launches stand beside each other when the phone ran no other launch between them and they start at most this far apart
# (a pair whose clocks at the start are unlike is left out: unlike_start)
SLOWER_GAP_MINUTES = 30
# a release that reads less than half of the older one beside it, in one cell of the night, stays a finding whatever its rounds
# say, and with it every fall of that release and arm in the night.
SLOWER_MAX_PCT = 50.0
# the arms prefill-drop reads: LiteRT-LM's (litert-lm, -cpu, -cpu-ynnpack, -cpu-xnnpack, -gpu, -npu: the page's subject,
# ops/autopilot/regression-watch.json subject_arms).
PREFILL_DROP_ARM_PREFIX = "litert-lm"
# the rules whose finding means "do not commit"; every other rule's finding is a HOLD
FAIL_RULES = {"session-missing", "not-admitted", "stopped-sitting", "logcat-unscrubbed",
              "big-file", "secret", "pair-broken", "pin-drift", "protocol-off",
              "gpu-accelerator-static", "engine-part", "gpu-kernels-builtin"}
# these rules take no allow-list line: the fix is the pin bump and a re-measurement
NO_ALLOW_RULES = ("pin-drift", "protocol-off")
# platform blocks of environment.lock.json registered after the fact: the newest registry's block,
# with the date it became true (`since`), covers a sitting on or after that date that the registry
# of its day did not know (arms.litert-lm.mac: the Mac yardstick stamps v0.18.0 from the
# 2026-10-12 sitting on, registered 2026-10-18; arms.llama.cpp.mac: the b11721 yardstick from 2026-10-19,
# whose sittings can begin before the block's commit reaches the tree that checks them)
REGISTERED_LATER = (("litert-lm", "mac"), ("llama.cpp", "mac"))


# ---------------------------------------------------------------- small helpers

def run(cmd, cwd=None):
    """(rc, stdout) of a read-only command; never raises."""
    try:
        p = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=120)
        return p.returncode, p.stdout
    except (OSError, subprocess.TimeoutExpired):
        return 1, ""


def parse_time(text):
    """A record or SESSION.json time -> aware datetime (naive = the host's local time), or None."""
    if not text:
        return None
    try:
        t = datetime.datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.astimezone()


def model_file_of(r):
    """The artifact file a record loaded, as the summary's model_file column reads it."""
    m = r.get("model") or {}
    return os.path.basename(str(m.get("file") or m.get("primaryFile") or ""))


def prefill_key(row):
    """prefill-drop's cell of a summary row (build_summary.device_row): platform, device, arm, model id,
    task, context, prompt version and file name ('' where the row names none); the model sha256 is
    matched beside it."""
    return (row.get("platform"), row.get("device"), row.get("runtime"), row.get("model_id"), row.get("task"),
            str(row.get("context_tokens") or ""), row.get("prompt_version") or "", row.get("model_file") or "") + prompt_of_record(row)


def page_slot(row):
    """The page's row of a summary row, but for its file and context: platform, device, arm, model id, task, and the
    release of a beside capture, which is a row of its own."""
    cell = tuple(row.get(k) or "" for k in ("platform", "device", "runtime", "model_id", "task"))
    beside = is_beside_capture(cell[0], *cell[2:], row.get("source"))
    return (*cell, (row.get("engine_version") or "") if beside else "") + prompt_of_record(row)


def unknown_of(row):
    """The flags of a summary row scripts/run_flags.py does not know."""
    return [flag for flag in run_flags.row_flags(row) if run_flags.lookup(flag)[0] == run_flags.UNKNOWN]


def page_number(rows):
    """The number the page shows for these rows of one cell, None for none."""
    return headline(rows[0]["platform"], rows[0]["task"], arm_row(rows))[1] if rows else None


def cell_of(r):
    """A cell as findings name it: arm, model, task and the engine build its records stamp; the key
    of text_screen.json's cells too (build_summary.cell_key_of, which reads them back)."""
    return cell_key_of(r)


def reply_rules(text, whole=True, *, check_topic=True, japanese=False):
    """The reply proxies one run's reply fails, in REPLY_RULES order (fairness-rules §12: scripts/stored_reply.py and
    parsers.text_integrity's screens of few words and of repeated lines). `whole`: False when the record keeps only the
    beginning, which can still name the subject later."""
    fl = text_integrity(text, japanese=japanese)["flags"]
    loop = "text-repetition-loop" in fl or stored_reply.repeats(text)
    return [rule for rule, hit in (("reply-empty", not text.strip() or ("text-empty-or-degenerate" in fl and not loop)),
                                   ("reply-loop", loop and not stored_reply.broken(text)),
                                   ("reply-off-task", check_topic and not japanese and bool(text.strip()) and stored_reply.off_task(text, whole)),
                                   (stored_reply.WRONG_LANGUAGE, japanese and whole and stored_reply.WRONG_LANGUAGE in fl))
            if hit]


def read_screen(path):
    """A dir's text_screen.json when it parses and names TEXT_SCREEN_SCHEMA, else None."""
    try:
        with open(path, encoding="utf-8") as fh:
            s = json.load(fh)
    except (OSError, ValueError):
        return None
    return s if isinstance(s, dict) and s.get("schema") == TEXT_SCREEN_SCHEMA else None


def checker_version():
    """The commit of this file (its last), + local edits when the checkout's copy differs."""
    rc, out = run(["git", "-C", ROOT, "log", "-1", "--format=%h", "--", "scripts/session_check.py"])
    sha = out.strip() if rc == 0 and out.strip() else "uncommitted"
    rc, _ = run(["git", "-C", ROOT, "diff", "--quiet", "HEAD", "--", "scripts/session_check.py"])
    return sha + (" + local edits" if rc == 1 else "")


def short(text, n=100):
    text = " ".join((text or "").split())
    return text if len(text) <= n else text[:n - 1] + "…"


# ---------------------------------------------------------------- repo state (cached)

PINS_HOLD = datetime.timedelta(hours=26)     # from one evening step to the first record of a sitting before the next


class Repo:
    """The git work tree that holds a set of campaign dirs: which files are tracked, which
    would be committed, the committed summary, the pin registries over time, the job logs."""

    def __init__(self, top, away=False):
        self.top = top
        self.away = away
        self._status = None
        self._history = None
        self._shas = {}
        self._registry = {}
        self._registry_commits = None
        self._job_campaigns = None
        self._ledger = None

    def status(self):
        """relpath -> 'tracked' | 'untracked' | 'ignored' under results/raw."""
        if self._status is None:
            st = {}
            if self.top:
                for mode, flags in (("tracked", ["-c"]), ("untracked", ["-o", "--exclude-standard"]),
                                    ("ignored", ["-o", "-i", "--exclude-standard"])):
                    rc, out = run(["git", "-C", self.top, "ls-files", "-z"] + flags + ["--", "results/raw"])
                    for p in out.split("\0"):
                        if p:
                            st.setdefault(p, mode)
            self._status = st
        return self._status

    def tracked_dirs(self):
        import other_repository
        return (other_repository.folders(self.top) if self.away else set()) | {p.split("/")[2] for p, m in self.status().items()
                if m == "tracked" and p.count("/") >= 3}

    def history(self, override=None):
        """Rows of the committed results/summary/device-runs.csv (git HEAD), or of --history."""
        if self._history is None:
            text = ""
            if override:
                text = open(override).read()
            elif self.top:
                rc, text = run(["git", "-C", self.top, "show", "HEAD:results/summary/device-runs.csv"])
            self._history = list(csv.DictReader(io.StringIO(text))) if text else []
            if self.away and not override:
                import other_repository
                self._history = other_repository.history(self.top, self._history)
        return self._history

    def record_sha(self, source, raw, key=""):
        """Read the model hash for a record. Older rows without a key need one hash common to the file."""
        def hashes(text):
            return {k: measured_files.model_sha256((r.get("model") or {}).get("sha256") or None)
                    for k, r in keyed_jsonl_text(text).items()}

        if source not in self._shas:
            found = {}
            tail = source[len("results/raw/"):] if source.startswith("results/raw/") else None
            for path in ([os.path.join(raw, tail)] if tail else []) + ([os.path.join(self.top, source)] if self.top else []):
                try:
                    with open(path, encoding="utf-8") as fh:
                        found = hashes(fh.read())
                    if found:
                        break
                except (OSError, ValueError, AttributeError, TypeError):
                    continue
            if not found and self.top:
                rc, out = run(["git", "-C", self.top, "show", f"HEAD:{source}"])
                if rc == 0:
                    try:
                        found = hashes(out)
                    except (ValueError, AttributeError, TypeError):
                        pass
            self._shas[source] = found
        found = self._shas[source]
        if key:
            return found.get(key)
        return next(iter(found.values())) if len(set(found.values())) == 1 else None

    def summary_sha(self, row, raw):
        """Use the summary's model hash first. Older summaries need the record itself."""
        sha = row.get("model_sha256")
        if sha:
            return measured_files.model_sha256(sha) if measured_files.is_sha256(sha) else None
        return self.record_sha(row.get("source") or "", raw, row.get("source_record") or "")

    def taken(self, session, when):
        """The commit of the version pins a sitting began with, as its SESSION.json says ("pins": the pins of origin/main at its
        evening step, or at its firing's own beginning), or None: pins that this branch never had, or that the sitting took
        more than a day before its first record, count for nothing."""
        pins = (session or {}).get("pins")
        at = parse_time(pins.get("on_main_at")) if isinstance(pins, dict) else None
        if not at or not when or not datetime.timedelta(0) <= when - at <= PINS_HOLD:
            return None
        return pins.get("commit") if pins.get("commit") in {sha for _, sha in self.registry_commits()} else None

    def registry_at(self, when, day=None, commit=None):
        """(android pins, environment.lock.json, where) as committed at the newest change at or
        before `when` (the sitting's first record), read from git history; the files on disk
        when the history is not there (a shallow CI clone, a dir outside git). A platform block
        registered after the fact (REGISTERED_LATER: it names the date it became true, `since`)
        is taken from the newest registry into one of a day that did not have it, for a sitting
        on or after that date (`day`, sitting_day); the block names the commit it came from
        (`registered_at`), which registry_pin says when it reads the block. `commit`: the one whose registry it is, whatever
        came after it before `when` (taken)."""
        commit = commit or next((sha for t, sha in self.registry_commits() if when and t <= when), None)
        pins, lock, where = self.registry_of(commit)
        newest = self._registry_commits[0][1] if self._registry_commits else None
        if newest == commit:
            return pins, lock, where
        _, last, last_where = self.registry_of(newest)
        for arm, plat in REGISTERED_LATER:
            block = (((last.get("arms") or {}).get(arm) or {}).get(plat)) or {}
            have = (((lock.get("arms") or {}).get(arm) or {}).get(plat))
            if have or not block_applies(block, day):
                continue
            lock = dict(lock, arms=dict(lock.get("arms") or {}))
            lock["arms"][arm] = dict(lock["arms"].get(arm) or {}, **{plat: dict(block, registered_at=last_where)})
        return pins, lock, where

    def registry_commits(self):
        """[(time, commit)] of every change of the version pins on this branch, the newest first."""
        base = self.top or ROOT
        if self._registry_commits is None:
            self._registry_commits = []
            # --first-parent: the mainline's state at that time. A commit authored on a branch and merged
            # later carries the branch's registry, not the mainline's (2026-10-19: a commit authored on a branch at
            # 06:1x outranked the mainline's 06:10 switch for a sitting that started 06:10:51)
            rc, out = run(["git", "-C", base, "log", "--first-parent", "--format=%H %cI", "--",
                           "android/engine-pins.json", "windows/engine-pins.json", "environment.lock.json"])
            for ln in out.splitlines():
                sha, _, when_c = ln.partition(" ")
                t = parse_time(when_c)
                if t:
                    self._registry_commits.append((t, sha))
            self._registry_commits.sort(reverse=True)
        return self._registry_commits

    def registry_of(self, commit):
        """(android pins with windows_pins, environment.lock.json, where) at a commit, or on disk (commit None)."""
        base = self.top or ROOT
        key = commit or "disk"
        if key not in self._registry:
            def load(rel):
                if commit:
                    rc, out = run(["git", "-C", base, "show", f"{commit}:{rel}"])
                    try:
                        return json.loads(out) if rc == 0 else {}
                    except ValueError:
                        return {}
                try:
                    with open(os.path.join(base, rel)) as stream:
                        return json.load(stream)
                except (OSError, ValueError):
                    return {}
            self._registry[key] = (*registry_files(load), commit[:8] if commit else "disk")
        return self._registry[key]

    def job_campaigns(self, log_dir=None):
        """Campaign names the job's sitting logs name (`--campaign <name>` in a bench matrix
        line), or None when there are no job logs to read."""
        if self._job_campaigns is None:
            d = log_dir or (os.path.join(self.top, "logs", "dashboard-job") if self.top else None)
            names = set()
            files = sorted(glob.glob(os.path.join(d, "*.log"))) if d and os.path.isdir(d) else []
            for f in files:
                text = read_text(f) or ""
                names.update(re.findall(r"--campaign (\S+)", text))
            self._job_campaigns = names if files else None
        return self._job_campaigns

    def ledger(self, path=None):
        if self._ledger is None:
            p = path or (os.path.join(self.top, "logs", "dashboard-job", "ledger.tsv") if self.top else None)
            rows = []
            if p and os.path.exists(p):
                with open(p, encoding="utf-8", errors="replace") as fh:
                    rows = [r for r in csv.DictReader(fh, delimiter="\t", quoting=csv.QUOTE_NONE) if None not in r.values()]
            self._ledger = rows
        return self._ledger


def repo_of(path, cache):
    rc, out = run(["git", "-C", path, "rev-parse", "--show-toplevel"])
    top = out.strip() if rc == 0 and out.strip() else None
    import other_repository
    route = other_repository.route(top)
    away = bool(route and route.owns(path))
    if (top, away) not in cache:
        cache[top, away] = Repo(top, away)
    repo = cache[top, away]
    if away:
        for file in other_repository.files(top, os.path.relpath(path, top)):
            if repo.status().get(file) != "tracked":
                repo.status()[file] = "untracked"
    return repo


# ---------------------------------------------------------------- one campaign dir

def load_records(d):
    """Final attempts for protocol checks. Keep parse failures and verify native console imports."""
    out = []

    def unreadable(f, error):
        text = (read_text(f) or "").strip() if f.endswith(".jsonl") else ""
        lines = [ln for ln in text.splitlines() if ln.strip()]
        n_ok = sum(ln.startswith("YARDSTICK_NATIVE_OK") for ln in lines)
        if n_ok and all(ln.startswith("YARDSTICK_") for ln in lines):
            # console lines only: a native-benchmark cell's capture (a Core AI stock one opens with
            # YARDSTICK_BEGIN), read through the records the import wrote beside it, one per
            # YARDSTICK_NATIVE_OK line: app-path-native/native_<stem>_<i>.json for i = 1..N; one that is
            # missing or does not parse with metrics = a row missing
            stem = os.path.splitext(os.path.basename(f))[0].replace("console_", "")
            for i in range(1, n_ok + 1):
                try:
                    rec = json.load(open(os.path.join(os.path.dirname(f), "app-path-native",
                                                      f"native_{stem}_{i}.json")))
                except (OSError, ValueError):
                    rec = None
                if not (isinstance(rec, dict) and isinstance(rec.get("metrics"), dict) and rec["metrics"]):
                    out.append((f, None))
                    break
            else:
                # a record numbered past the lines is left from an earlier capture of the cell
                if os.path.exists(os.path.join(os.path.dirname(f), "app-path-native",
                                               f"native_{stem}_{n_ok + 1}.json")):
                    out.append((f, None))
            return
        out.append((f, None))

    for path, rec, _ in campaign_records(d, on_error=unreadable):
        if rec.get("metrics"):
            out.append((path, rec))
    return out


def measurement_rows(path, campaign, screens, *, on_duplicate=None):
    """Use the same whole-row marks as the published table."""
    import build_summary
    return [(source, record, as_csv_row(row)) for source, record, row in
            build_summary.measurement_rows(path, campaign=campaign, screens=screens, on_duplicate=on_duplicate)]


def read_session(d):
    """The dir's SESSION.json when it is a dashboard-job-session.v1 record, else None."""
    p = os.path.join(d, "SESSION.json")
    try:
        s = json.load(open(p))
    except (OSError, ValueError):
        return None
    return s if isinstance(s, dict) and s.get("schema") == SESSION_SCHEMA else None


def kind_of(name, d, session, records, job_campaigns):
    """job payload / job anchor / job payload (ddp) / job payload (own machine) / job (stopped) / hand run / DDP / dev."""
    if name.endswith("-dev"):
        return "dev"
    if (os.path.isdir(os.path.join(d, "ddp")) or os.path.isdir(os.path.join(d, "ddp-session"))
            or "-ddp-" in name
            or any(isinstance((r.get("device") or {}).get("ddp"), dict) for _, r in records if r)):
        # the job's lab-unit sitting closes with its SESSION.json; a DDP dir without one ran by hand
        return JOB_DDP if session is not None and session.get("job") == JOB else "DDP"
    if STOPPED_RE.search(name):
        return "job (stopped)"
    if session is not None and session.get("job") == JOB:
        if session.get("platform") in HOST_PLATFORMS or session.get("platform") == "mac" and session.get("cloud_week"):
            return JOB_HOST      # the second: a week on another Mac (mac_week_import.py)
        return "job anchor" if session.get("phase") == "anchor" else "job payload"
    if session is None and DASHBOARD_CAMPAIGN in name:
        base = re.sub(r"-(mac|ios|android|linux)$", "", name)
        if job_campaigns is None or base in job_campaigns:
            return "job anchor" if ANCHOR_CAMPAIGN_RE.search(name) else "job payload"
    return "hand run"


def reply_text(path, rec, cache):
    """(source, text, whether that is the whole reply) of a record's run, (None, None, False) without one:
    scripts/stored_reply.py."""
    return stored_reply.stored(path, rec, lambda p: cache_text(p, cache))


def cache_text(path, cache):
    if path not in cache:
        cache[path] = read_text(path) if os.path.isfile(path) else None
    return cache[path]


def resolve_raw_log(path, rec, d, top):
    """Where a record's provenance.rawLog is: beside the record, in the campaign dir, or at the
    repo path the log names (an import names the console by its results/raw/ path)."""
    log = (rec.get("provenance") or {}).get("rawLog")
    if not log:
        return None, None
    cands = [os.path.join(os.path.dirname(path), log), os.path.join(d, os.path.basename(log))]
    if "results/raw/" in log:
        tail = log[log.index("results/raw/"):]
        cands.append(os.path.join(top or os.path.dirname(os.path.dirname(os.path.dirname(d))), tail))
        cands.append(os.path.join(os.path.dirname(d), tail[len("results/raw/"):]))
    return log, next((c for c in cands if os.path.isfile(c)), None)


def log_is_lost(path, rec, d, top):
    """Does the record name a log that should be here and is not? A week on another Mac leaves its logs there (mac_week_import.py)."""
    log, found = resolve_raw_log(path, rec, d, top)
    return bool(log) and not found and not own_mac(os.path.basename(os.path.abspath(d)))


def own_mac(campaign):
    """The chip in the name of a week on another Mac (mac_week_import.py), "" for every other campaign."""
    m = re.fullmatch(r"\d{4}-\d\d-\d\d-cloud-[a-z0-9-]+-([am]\d+(?:-(?:pro|max|ultra))?)(?:-r\d+)?-mac", campaign or "")
    return m[1] if m else ""


def sitting_day(name, when):
    """The local date a sitting ran: the YYYY-MM-DD its campaign name starts with (the job names a
    sitting by its local day), else its first record's date on this host; None without either."""
    m = re.match(r"(\d{4}-\d{2}-\d{2})-", name or "")
    if m:
        try:
            return datetime.date.fromisoformat(m.group(1))
        except ValueError:
            pass
    return when.astimezone().date() if when else None


def registry_pin(platform, runtime, pins, lock, day=None):
    return pin_for_arm(platform, without_metal(plain_arm(runtime)), pins, lock, day)


def is_pair_capture(path, record):
    """The new release's records of a pair on the Mac or iPhone."""
    arm = record.get("runtime") or ""
    if platform_of(record) == "ios":
        return is_beside_capture("ios", arm, "", "", path)
    return (platform_of(record) == "mac" and plain_arm(arm).removesuffix("-cpu") in MAC_BESIDE_PROGRAMS
            and is_beside_capture("mac", arm, (record.get("model") or {}).get("id") or "", record.get("task") or "", path))


def stamp_matches(stamp, pin):
    """The pin appears in the stamp as a whole version token (v-prefix optional)."""
    p = re.escape(pin.lstrip("v"))
    return re.search(r"(?<![0-9A-Za-z.])v?" + p + r"(?![0-9A-Za-z])", stamp or "") is not None


def named_builds(asked, pins, lock, day):
    """{(platform, arm, model id, task): {build: the stamp of its records}} of the rows whose engine-build= names the build they run,
    from that build's entry in android/engine-pins.json (its engine_version, else its label, as run_cell.py writes it). "" stands for
    a row that names none, or one the registry does not have: such a row runs the pin. Left out: a beside= row, which answers for its
    release, and an arm without a pin (llama.cpp-gpu, llama.cpp-npu, litert-lm-npu)."""
    out = collections.defaultdict(dict)
    for c in asked:
        if c["platform"] == "android" and not c.get("base_arm") and registry_pin("android", c["arm"], pins, lock, day)[0]:
            build = c["opts"].get("engine-build", "")
            entry = (pins.get(c["runtime"]) or {}).get(build)
            known = {build: entry.get("engine_version", build)} if isinstance(entry, dict) else {"": None}
            out["android", c["arm"], c["model_id"], c["task"]].update(known)
    return dict(out)


def build_of_run(named, record):
    """Which of the builds that the rows of its cell name (named_builds) a run was launched on. Two rows of one arm, model and task
    differ in the file or the context, and may differ in the build: there the run's own conditions.engineBuild tells them apart."""
    ran = (record.get("conditions") or {}).get("engineBuild")
    return ran if ran in named else min(named, default="")


def newest_litert(pins, lock, day):
    """(release, tag, [where]) of the newest LiteRT-LM release a platform's pin names on a sitting's
    day, and notes; (None, None, [], notes) when the registry names none. The pins: the lock's
    arms.litert-lm.default_tag, each of its platform blocks (mac, ios, android) that applies on the
    day (block_applies: its since day), and android/engine-pins.json android_pins.litert-lm, which the
    lock's android block mirrors (the pins file's _doc): it counts from that block's since day, and
    when the two name different tags the higher is the Android pin, and a note says so."""
    litert = ((lock or {}).get("arms") or {}).get("litert-lm") or {}
    pinned = ((pins or {}).get("android_pins") or {}).get("litert-lm")
    cands, notes = [], []
    if release_of(litert.get("default_tag")):
        cands.append((litert["default_tag"], "environment.lock.json arms.litert-lm.default_tag"))
    for plat in LITERT_PIN_BLOCKS:
        block = litert.get(plat)
        if not isinstance(block, dict):
            continue
        # before d33ffa53 the android block named its build tag_built, not tag (registry_pin)
        tag = block.get("tag") or (block.get("tag_built") if plat == "android" else None)
        where = f"environment.lock.json arms.litert-lm.{plat}.tag"
        if plat == "android" and pinned and pinned != tag:
            hi = max((t for t in (tag, pinned) if release_of(t)), key=release_of, default=None)
            notes.append(f"the Android LiteRT-LM pin: android/engine-pins.json android_pins.litert-lm "
                         f"{pinned} and {where} {tag} differ; the higher, {hi}, counts")
            if hi == pinned:
                tag, where = pinned, "android/engine-pins.json android_pins.litert-lm"
        if release_of(tag) and block_applies(dict(block, tag=tag), day):
            since = f" since {block['since']}" if block.get("since") else ""
            at = f", registered at {block['registered_at']}" if block.get("registered_at") else ""
            cands.append((tag, where + since + at))
    if release_of(pinned) and not isinstance(litert.get("android"), dict):
        cands.append((pinned, "android/engine-pins.json android_pins.litert-lm"))
    if not cands:
        return None, None, [], notes
    best = max(release_of(t) for t, _ in cands)
    tag = next(t for t, _ in cands if release_of(t) == best)
    return best, tag, [w for t, w in cands if release_of(t) == best], notes


# the runtimes check_pin_drift compares beside LiteRT-LM, each with an arm its pins are read by. An MLX or Core AI
# revision is no number that can be compared; engine-stamp holds it to its own pin.
DRIFT_ENGINES = {"llama.cpp": "llama.cpp", "onnxruntime-genai": "onnxruntime-genai-cpu", "executorch": "executorch-xnnpack",
                 "mlx-lm": "mlx-lm"}


def release_number(stamp):
    """The release a stamp or a pin names, as numbers: b13368 and b13368-snapdragon -> (13368,), v1.5.0 and
    "onnxruntime-genai 0.17.0 (release ios xcframework)" -> (1, 5, 0) and (0, 17, 0); None when it names none."""
    m = re.match(r"b(\d+)(?![0-9a-f])", str(stamp or ""))
    if m:
        return (int(m.group(1)),)
    m = re.search(r"(?<![0-9A-Za-z.])v?(\d+(?:\.\d+)+)(?![0-9A-Za-z])", str(stamp or ""))
    return tuple(int(n) for n in m.group(1).split(".")) if m else None


def newest_pin(engine, pins, lock, day):
    """(release, tag, registry key) of the newest release a platform's pin names for this engine on the day, or None."""
    found = []
    for plat in ("mac", "ios", "android"):
        tag, where = registry_pin(plat, DRIFT_ENGINES[engine], pins, lock, day)
        if release_number(tag):
            found.append((release_number(tag), tag, where))
    return max(found, key=lambda f: f[0]) if found else None


def as_count(v):
    """A token count from a record field (an int, or digits in a string), else None."""
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return int(v) if float(v).is_integer() else v
    if isinstance(v, str) and v.strip().isdigit():
        return int(v)
    return None


# ---------------------------------------------------------------- allow-list

def load_allow_list(path):
    """[{rule, dir, match, commit, reason, line}] from the TSV; raises ValueError on a malformed
    line (exit 2): every line names its rule, its dir glob, its detail substring (or *), the
    commit whose message gives the reason, and the reason. A line for pin-drift or protocol-off
    is malformed too: those two are never excused here."""
    entries = []
    if not path or not os.path.exists(path):
        return entries
    with open(path) as fh:
        for n, raw in enumerate(fh, 1):
            line = raw.rstrip("\n")
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            parts = line.split("\t")
            if len(parts) != 5 or not all(p.strip() for p in parts):
                raise ValueError(f"{path}:{n}: want 5 tab-separated fields (rule, dir, match, commit, reason)")
            rule, dirglob, match, commit, reason = (p.strip() for p in parts)
            if rule in NO_ALLOW_RULES:
                raise ValueError(f"{path}:{n}: rule {rule}: pin-drift and protocol-off are never "
                                 f"allow-listed; the fix is the pin bump and a re-measurement")
            if not re.fullmatch(r"[0-9a-f]{7,40}", commit):
                raise ValueError(f"{path}:{n}: commit {commit!r} is not a hash")
            if match.startswith("re:"):
                try:
                    re.compile(match[3:])
                except re.error as e:
                    raise ValueError(f"{path}:{n}: match {match!r}: {e}")
            entries.append({"rule": rule, "dir": dirglob, "match": match, "commit": commit,
                            "reason": reason, "line": n})
    return entries


def allowed(finding, name, entries):
    """The first allow-list line that excuses a finding: same rule, the dir name matches its glob,
    and its match is * , a substring of the detail, or re:<regex> found in the detail."""
    for e in entries:
        m = e["match"]
        hit = (m == "*" or (re.search(m[3:], finding["detail"]) is not None if m.startswith("re:")
                            else m in finding["detail"]))
        if e["rule"] == finding["rule"] and fnmatch.fnmatch(name, e["dir"]) and hit:
            return e
    return None


# ---------------------------------------------------------------- the check

def launch_prefill(rows):
    """One launch's prefill as arm_row reads it, also of the launch that built the engine cache (firstEver); None for a launch
    that is in no number for another reason, or without rows."""
    return arm_row([dict(row, first_ever="False") for row in rows])["prefill"] if rows else None


def unlike_start(row, older, newer):
    """Why the clocks that two launches side by side began under make them no pair, "" when they are one (older, newer: the raw
    records). Read on a phone's CPU only: on a lab phone, which holds its clocks down, by lab_pairs; an attached phone starts
    with free ones, every group of cores within START_DROP of its maximum. An iPhone names no clock: it starts "nominal"."""
    if row["platform"] not in ("android", "ios") or place(row["platform"], row["runtime"]) != "CPU":
        return ""
    if on_lab_phone(row):
        # Two things are read otherwise here than lab_pairs reads them. The launch that built the engine's file cache counts
        # (built=False): every row of a release's first sitting has one, and two of its three launches are left without it. And a
        # launch with no neighbour is not left out, it keeps the finding (slower_in_turns): a row runs again because of what it
        # read, so the launches of a re-run do not stand for the release.
        pair = lab_pairs.verdict([dict(lab_pairs.launch(r, side, 1.0), round=0, built=False)
                                  for side, r in enumerate((older, newer))])
        return "" if pair.counted else pair.left_out.get(0) or pair.why
    if row["platform"] == "ios":
        heat = [(r.get("metrics") or {}).get("initialThermalState") for r in (older, newer)]
        return "" if heat == ["nominal"] * 2 else "a launch did not start at the heat state nominal"
    a, b = lab_pairs.starts(older), lab_pairs.starts(newer)
    if not a or a.keys() != b.keys():
        return "the clocks at the start were not recorded"
    low = 100 - min(*a.values(), *b.values())
    return f"a clock at the start was {low:.1f} % below its maximum" if low > START_DROP else ""


def began(session):
    """When a session began, by its SESSION.json; None where that names no time (a bare day, a word, a number)."""
    try:
        return changed.moment(session.get("started"))
    except (AttributeError, TypeError, ValueError):
        return None


def older_ones(lines, tag):
    """The releases among `lines` (tags of LiteRT-LM) that are older than `tag`; a build of a branch is neither older nor newer."""
    return [t for t in lines if release_of(t) and release_of(tag) and release_of(t) < release_of(tag)]


def slower_in_turns(rounds, old_drop):
    """Why a newer release's fall is not shown to be its own speed, in words; None when it is. `rounds`: a dict per launch of
    the newer release: new, old (the prefill of the launch and of the older release's launch right beside it, None when
    there is none), first (it ran before that one), counted (it is in the cell's number, and neither of the two built the engine's
    cache), out (unlike_start of the two; such a pair is left out). `old_drop`: how far (%) the older release's cell stands
    below its own earlier number on the same file."""
    alone = sum(1 for r in rounds if not r["old"])
    if old_drop > SLOWER_OLD_DROP_PCT:
        return f"the older release beside it is down too, {old_drop:.1f} % below its own earlier number: the phone"
    if alone:
        return (f"{alone} of its {len(rounds)} launches had no counted launch of the older release right beside them (a re-run "
                f"in one block, a lost launch): nothing says how the phone was then")
    read = [r for r in rounds if not r["out"]]
    counted = sum(1 for r in read if r["counted"])
    if len(read) < SLOWER_MIN_ROUNDS or counted < SLOWER_MIN_COUNTED:
        return (f"{len(read)} rounds beside the older release, {counted} of them counted: too few to tell (it takes "
                f"{SLOWER_MIN_ROUNDS} and {SLOWER_MIN_COUNTED})" + left_out(rounds))
    down = sum(1 for r in read if (1 - r["new"] / r["old"]) * 100 >= SLOWER_ROUND_PCT)
    if down < len(read):
        return f"below the older release beside it in {down} of {len(read)} rounds only: single runs, not the release"
    if not any(r["first"] for r in read):
        return "it ran after the older release in every round, on the warmer phone"
    return None


def left_out(rounds):
    """The words for the pairs whose clocks at the start say that they are none, "" without one."""
    out = [r["out"] for r in rounds if r["out"]]
    return f"; {len(out)} left out: {', '.join(dict.fromkeys(out))}" if out else ""


def list_ran(top, rel, recs):
    """The text of the cells file that a run with these (path, record) pairs went through: as the mainline had it at the
    first record. A list changes with the releases: the lines beside the pin leave it when the pin moves, and a run that is
    looked at again later still ran its own. A copy beside the records (list_copy.ran) is what ran. The file on disk where git has none from then (never committed, a dir outside
    git, a shallow clone), or where it alone has the lines of the captures beside the pin (committed after the run began).
    Raises OSError without either."""
    rel, when, texts = os.path.expanduser(rel), first_record(recs), []
    if when and not os.path.isabs(rel):
        rc, sha = run(["git", "-C", top, "log", "-1", "--first-parent", "--format=%H", f"--before={when.isoformat()}", "--", rel])
        rc, text = run(["git", "-C", top, "show", f"{sha.strip()}:{rel}"]) if rc == 0 and sha.strip() else (1, "")
        texts += [text] if rc == 0 else []
    try:
        with open(os.path.join(top, rel), encoding="utf-8") as fh:
            texts.append(fh.read())
    except OSError:
        if not texts:
            raise

    def unlisted(text):
        tags = {x for ln in text.splitlines() for x in re.findall(r"\bbeside=(\S+)", ln.split("#", 1)[0])}
        return sum("_beside" in os.path.basename(p) and not any(of_release(p, x) for x in tags) for p, _ in recs)
    return min(texts, key=unlisted)         # the first of equals


def cells_of(text, name):
    """render_dashboard.load_cells over the text of a cells file called `name`."""
    with tempfile.TemporaryDirectory(prefix="cells-") as tmp:
        path = os.path.join(tmp, os.path.basename(name))
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        return load_cells(path)


def first_record(recs):
    """The time of the first of (path, record) pairs, or None."""
    return min((t for t in (parse_time(r.get("timestamp")) for _, r in recs if r) if t), default=None)


def of_release(source, tag):
    """Is this capture one of the release `tag` measured beside the pinned one (run_cell.capture_stem, mac_capture_name)?"""
    return bool(re.search(r"_beside(?:%s|%s)(?:_|\.jsonl$)" % (re.escape(tag), re.escape(tag.replace(".", "_"))), os.path.basename(source)))


class Check:
    def __init__(self, path, ctx):
        self.path = os.path.abspath(path.rstrip("/"))
        self.name = os.path.basename(self.path)
        self.raw = os.path.dirname(self.path)
        self.ctx = ctx
        self.repo = repo_of(self.path, ctx["repos"])
        self.findings = []
        self.marks = []
        self.notes = []
        self.samples = []
        self.texts = {}
        self.screen = {}            # cell -> its screened runs (check_cell_text), for text_screen.json
        self.cpu_part_unread = []   # one sentence per phone whose launches never named their CPU part
        self.screen_result = None   # what screen_out did with the file
        self.falls = []             # what check_cell_prefill found past the line, for check_release_prefill
        self.release_slower = []    # the falls that are a newer release's own speed
        self._launches = None
        self.fell = []              # the launches whose reply fell (check_fell)
        self.incomplete = set()     # the records of a week on lab phones that count nowhere (run_flags.incomplete_records)

    def add(self, rule, detail, items=None):
        """`items`: the (path, record) pairs of the cell the finding is about; the finding then names their paths in
        the dir ("records": held_rows.py keeps those rows back and lets the sitting's others out)."""
        self.findings.append({"rule": rule, "severity": "FAIL" if rule in FAIL_RULES else "HOLD",
                              "detail": detail,
                              **({"records": sorted({os.path.relpath(p, self.path) for p, _ in items})} if items else {})})

    def mark(self, rule, detail):
        self.marks.append({"rule": rule, "detail": detail})

    def note(self, text):
        self.notes.append(text)

    # -- files the commit would carry
    def files(self):
        """(path in the dir, path, tracked | untracked | ignored) of every file; outside a git work
        tree every file counts as untracked (the commit would carry it)."""
        out = []
        st = self.repo.status()
        rel_base = os.path.relpath(self.path, self.repo.top) if self.repo.top else None
        for a, dirs, fs in os.walk(self.path):
            for f in fs:
                p = os.path.join(a, f)
                rel = os.path.relpath(p, self.path)
                mode = "untracked" if rel_base is None else st.get(os.path.join(rel_base, rel), "ignored")
                out.append((rel, p, mode))
        return out

    def run(self):
        self.session = read_session(self.path)
        self.records = load_records(self.path)
        # Keep the file and privacy checks on the whole folder. Only checked measurements
        # enter the tests of logs, replies, engine output and changes in speed.
        self.incomplete = run_flags.incomplete_records(self.session)
        recs = [(p, r) for p, r in self.records if r is not None and os.path.relpath(p, self.path) not in self.incomplete]
        self.kind = kind_of(self.name, self.path, self.session, recs,
                            self.repo.job_campaigns(self.ctx["job_logs"]))
        files = self.files()
        self.counts = collections.Counter(m for _, _, m in files)
        if self.counts["tracked"] and self.counts["untracked"]:
            left = sorted(rel for rel, _, m in files if m == "untracked")
            self.note(f"committed dir ({self.counts['tracked']} tracked files); untracked beside them: "
                      + ", ".join(left[:3]) + (f" and {len(left) - 3} more" if len(left) > 3 else ""))
        # a flag no reader knows keeps its own run out of every number (run_flags.lookup); it holds the sitting only
        # where it empties a published row (check_lost_numbers)
        self.unknown_flags = run_flags.unknown((os.path.join(self.name, os.path.relpath(p, self.path)),
                                                run_flags.flags_of(r)) for p, r, _ in self.measurements(self.name)
                                               if os.path.relpath(p, self.path) not in self.incomplete)
        self.notes += self.unknown_flags
        self.check_lost_numbers()
        self.check_forms()
        # the new release's half of a two-program pair is judged by itself (check_pairs): it is no pinned record,
        # and nothing it does holds the pinned ones
        pairs = [x for x in recs if is_pair_capture(*x)]
        recs = [x for x in recs if not is_pair_capture(*x)]
        self.check_files(files)
        self.check_busy(files)
        self.check_stopped()
        for p, r in self.records:
            if r is None:
                self.add("record-unreadable", f"{os.path.relpath(p, self.path)} does not parse")
        if self.kind in ("job anchor", "job payload", JOB_DDP, JOB_HOST):
            self.check_job(recs, pairs)
        elif self.kind != "job (stopped)":
            self.add("not-job", f"{self.kind}: not a dashboard job campaign; a person reviews it "
                                f"(the job-session rules do not cover it)")
            if self.session is not None and self.session.get("admitted") is False:
                self.add("not-admitted", f"admitted false ({self.session.get('verdict')}): "
                                         f"{short(self.session.get('reason'), 120)}")
            # the text screen reads a hand run's Mac / iPhone text cells too (2026-10-19: a file
            # comparison run by hand enters the summary as a stored report, and without the sidecar
            # its text-fail runs would pool into a number on the page)
            self.check_text_only(recs)
            # the Windows sets are run by hand, and their runner writes the conditions itself: the same rule as in a job
            cells = collections.defaultdict(list)
            for p, r in recs:
                if record_conditions.is_windows(r):
                    cells[f"{r.get('runtime')} {(r.get('model') or {}).get('id')} {r.get('task')}"].append((p, r))
            for cell, items in cells.items():
                self.check_cell_conditions(cell, items)
            self.check_pairs(pairs)
            self.screen_out()
        if self.kind != "job (stopped)":
            self.check_drafter_counts()
        self.ledger_row = self.find_ledger()
        self.apply_allow_list()
        return self

    # ------------------------------------------------------------ rules: every kind
    def check_busy(self, files):
        """A launch on a Mac beside which other programs used many cores or shared the GPU keeps its number, and is named (fairness-rules 16.2). Read from the
        records, so also in a folder whose runner did not look."""
        from mac_host_busy import disturbed
        names = {rel for rel, _, _ in files}
        log = read_text(os.path.join(self.path, "session_provenance.txt")) or ""
        if count := sum(name + ".busy" in names for name in re.findall(r"^BUSY_RETRY (\S+)", log, re.M)):
            self.note(f"{count} launch{'es' if count != 1 else ''} set aside in .jsonl.busy for other work on the Mac")
        launches, previous = collections.defaultdict(list), None
        for path, r, _ in [*self.measurements(self.name), *campaign_records(os.path.join(self.path, "beside"))]:
            if platform_of(r) == "mac":
                row = re.sub(r"\.(old|new)\d+\.jsonl$", ".jsonl", os.path.basename(path).removesuffix(".attempt1"))
                if path != previous or (r.get("metrics") or {}).get("coldRun"):
                    launches[row].append([])
                launches[row][-1].append(r)
                previous = path
        for row, starts in launches.items():
            if n := sum(map(disturbed, starts)):
                self.mark("busy-launch", f"{row}: other programs used at least six cores or 10% of GPU time during {n} launch{'es' if n != 1 else ''}")

    def check_files(self, files):
        user = self.ctx["user"]
        user_res = [re.compile(re.escape(form)) for form in
                    (f"/Users/{user}", f"/home/{user}", f"-Users-{user}-", f"_bazel_{user}")] if user else []
        if user:
            user_res.append(re.compile(r"(?<![A-Za-z0-9])" + re.escape(user) + r"\s+(staff|wheel|admin)\b"))
        ddp = self.kind in ("DDP", JOB_DDP)
        named = []
        for rel, p, mode in files:
            if mode == "ignored":
                continue
            try:
                size = os.path.getsize(p)
            except OSError:
                continue
            low = rel.lower()
            try:
                with open(p, "rb") as fh:
                    magic = fh.read(4)
            except OSError:
                magic = b""
            if any(part.endswith(ext) for part in low.split("/") for ext in WEIGHT_TRACE_EXT) \
                    or os.path.basename(low) == "perf.data" or magic in BINARY_MAGIC:
                self.add("big-file", f"{rel} ({size / 1e6:.1f} MB, {mode}): model weights, a raw trace "
                                     f"or an engine binary")
                continue
            elif size > BIG_FILE_BYTES:
                self.add("big-file-size", f"{rel} ({size / 1e6:.1f} MB, {mode}): larger than any file "
                                          f"committed under results/raw so far (4.96 MB)")
            is_logcat = "logcat" in os.path.basename(low) and low.endswith(".txt")
            in_ddp_tree = ddp or "/ddp/" in "/" + low or low.startswith("ddp-session/")
            if is_logcat and in_ddp_tree and re.search(r"(^|/)execution-[^/]+/logcat\.txt$", rel):
                self.add("logcat-unscrubbed", f"{rel} ({mode}): the execution-level logcat.txt stays out "
                                              f"of every commit")
                continue
            text = read_text(p)
            if text is None:
                continue
            if is_logcat and in_ddp_tree:
                _, counts = scrub_text(text)
                left = {k: v for k, v in counts.items() if v}
                if left:
                    self.add("logcat-unscrubbed", f"{rel} ({mode}): network identifiers scrub.py replaces "
                                                  f"remain ({', '.join(f'{k} {v}' for k, v in sorted(left.items()))})")
            for label, rx in SECRET_RES:
                if rx.search(text):
                    self.add("secret", f"{rel} ({mode}): {label}")
            if any(rx.search(text) for rx in user_res):
                named.append(f"{rel} ({mode})")
        if named:
            self.add("user-name", f"the account name in a path in {len(named)} files (replace it by "
                                  f"USER): " + ", ".join(named[:3]) + (" …" if len(named) > 3 else ""))

    def check_lost_numbers(self):
        """unknown-flag: a published row that has a number, would have none once the dirs of this check are committed,
        and would keep one if the flags scripts/run_flags.py does not know only told something. The number is the page's
        reading (page_number) of the page's rows (page_rows) of the cell, on the same file: the committed summary's, and
        those of every dir of the check, since a sitting is posted whole and another of its dirs may carry the number.
        The context splits a row only where the committed rows have several (a ladder): elsewhere it is what the runs
        recorded, which moves with the sitting (dashboard_post.cell_numbers)."""
        if not self.unknown_flags:
            return
        cells = collections.defaultdict(list)
        for name in sorted(self.ctx["names"] | {self.name}):
            for row in self.page_rows(self.dir_rows(name)):
                cells[page_slot(row), row["model_file"], ctx_key(row["context_tokens"])].append(row)
        cells = {k: rows for k, rows in cells.items()
                 if any(os.path.basename(row["campaign"]) == self.name and unknown_of(row) for row in rows)}
        slots, shown = {slot for slot, _, _ in cells}, collections.defaultdict(list)
        for h in self.page_rows(self.repo.history(self.ctx["history"])):
            if page_slot(h) in slots and os.path.basename(h["campaign"]) not in self.ctx["names"] | {self.name}:
                shown[page_slot(h)].append(h)
        for (slot, file, context), new in cells.items():
            platform, device, arm, model, task, *_ = slot
            name = file.removeprefix(model.replace("/", "_") + "_")
            before = [h for h in shown[slot] if same_file(platform, model, name, h.get("model_file"))]
            if len({ctx_key(h.get("context_tokens")) for h in before} - {""}) > 1:
                before = [h for h in before if ctx_key(h.get("context_tokens")) in ("", context)]
            number = page_number(before)
            if (number and not page_number(before + new)
                    and page_number(before + [run_flags.if_harmless(row) for row in new])):
                flags = sorted({flag for row in new for flag in unknown_of(row)})
                self.add("unknown-flag", f"{arm} {model} {task} on {device}{', ' + name if name else ''}: the row has "
                                         f"{number:.2f} tok/s and would have no number, only because "
                                         f"scripts/run_flags.py does not know {', '.join(map(repr, flags))}")

    def measurements(self, name):
        """The records and rows of a dir, read once a check."""
        key = self.raw, name
        if key not in self.ctx["dir_rows"]:
            self.ctx["dir_rows"][key] = measurement_rows(os.path.join(self.raw, name), f"results/raw/{name}", self.ctx["screens"])
        return self.ctx["dir_rows"][key]

    def dir_rows(self, name):
        return [row for _, _, row in self.measurements(name)]

    def page_rows(self, rows):
        """The summary rows the page reads, as it reads them (ops/autopilot/regression-watch.json): admitted ones, of the
        weekly sittings and the Windows laptop. A lab unit that stands in for a phone gives the phone's rows its
        accelerator runs, and its other runs to none."""
        page, admitted = load_definitions(DEFINITIONS), self.ctx["admission"](self.raw)
        for row in rows:
            name, phone = os.path.basename(row.get("campaign") or ""), page["stand_in"].get(row.get("device"))
            if (admitted.get(name, True) and (page["page_campaigns_contain"] in name or row.get("platform") == "windows")
                    and (not phone or plain_arm(row["runtime"]) in CPU_CAP_EXEMPT_ARMS)):
                yield dict(row, device=phone) if phone else row

    def check_forms(self):
        """new-form: a run is written down in a way that no run before it was, so nothing that reads the summary was ever
        tried with one. row-unknown: a run does not say which row it belongs to (both: scripts/record_forms.py). Without a list
        in the checkout nothing is asked."""
        try:
            known = record_forms.listed(self.repo.top) if self.repo.top else None
        except ValueError as error:     # no fault of the dir
            return self.mark("new-form", str(error))
        if known is None:
            return

        def say(detail, runs=(), stops=True, rule="new-form"):
            if stops and record_forms.HOLDS:
                self.add(rule, detail, [(r["source"], r) for r in runs])
            else:
                self.mark(rule, detail)
        try:
            new = record_forms.unlisted(record_forms.folder_rows([self.path])[self.path], known)
        except Exception as error:      # noqa: BLE001: said here, and the other rules still read the dir
            say(f"the summary's reader cannot take its runs ({type(error).__name__}: {short(str(error), 120)})")
            return
        for way, runs in new.items():
            say(f"{record_forms.sentence(way, known, runs)} ({len(runs)} run{'s' * (len(runs) != 1)})", runs, record_forms.stops(way, known),
                "row-unknown" if record_forms.never(way, known) else "new-form")

    def check_stopped(self):
        if STOPPED_RE.search(self.name):
            self.add("stopped-sitting", "the quarantine of a stopped sitting (-stopped- in the name): "
                                        "kept on disk, never committed")

    # ------------------------------------------------------------ rules: job campaigns
    def check_job(self, recs, pairs=()):
        s = self.session
        if s is None:
            self.add("session-missing", "no SESSION.json: the job never closed this sitting "
                                        "(killed, or still running)")
        else:
            self.check_session(s, recs)
        self.check_records(recs)
        if self.iphone_pair():
            self.check_pairs([*recs, *pairs], *self.asked_rows([*recs, *pairs]))
        else:
            self.check_pairs(pairs, *self.beside_rows([*recs, *pairs]))
        self.screen_out()

    def check_drafter_counts(self):
        """Two measurements of the same reply must count the same number of tokens."""
        cells = collections.defaultdict(lambda: collections.defaultdict(list))
        records = {}
        for path, rec, row in self.measurements(self.name):
            arm = row["runtime"]
            if not (half := drafter_of(arm)) or os.path.relpath(path, self.path) in self.incomplete:
                continue
            key = (row["platform"], row["device"], plain_arm(arm), row["model_id"], os.path.basename(row["model_file"] or ""),
                   row["task"], drafter_key(row))
            cells[key][half].append(row)
            records[row["source"], row["source_record"]] = path, rec
        for (_, _, arm, model, _, task, _), halves in cells.items():
            if "off" not in halves:
                continue
            read = {half: cell_row(rows)["helper_passes"] for half, rows in halves.items()}
            for mode in ("on", "adaptive"):
                if not read.get(mode) or not read["off"]:
                    continue
                items = [[records[source, key] for source, key, _ in read[half]] for half in ("off", mode)]
                counts = [{n for _, rec in side if (n := rec["metrics"].get("generatedTokenCount")) is not None} for side in items]
                if not all(counts) or len(counts[0] | counts[1]) == 1:
                    continue
                texts = [[stored_reply.whole_reply(path, rec, lambda p: cache_text(p, self.texts)) for path, rec in side]
                         for side in items]
                if stored_reply.same_text(*texts) == "yes":
                    without, with_helper = (", ".join(map(str, sorted(side))) for side in counts)
                    self.add("drafter-token-count", f"{arm} {model} {task}: same reply counted {without} tokens without the helper "
                             f"and {with_helper} with it ({mode})", items[0] + items[1])

    def check_text_only(self, recs):
        """The reply proxies alone (check_cell_text) for the Mac / iPhone text cells of a dir the
        job-session rules do not cover, so it gets text_screen.json like a job dir."""
        by_cell = collections.defaultdict(list)
        for p, r in recs:
            if platform_of(r) in SCREEN_PLATFORMS:
                by_cell[cell_of(r)].append((p, r))
        for cell, items in by_cell.items():
            r0 = items[0][1]
            self.check_cell_text(cell, items, r0.get("task") or "", platform_of(r0))

    def check_session(self, s, recs):
        phase = s.get("phase")
        verdict = s.get("verdict")
        reason = s.get("reason") or ""
        unjudged = (phase == "payload" and verdict == "TIMEOUT" and s.get("admitted") is False
                    and reason == "anchor-short" and self.own_anchor_runs(recs) >= MIN_ANCHOR_RUNS)
        if s.get("spread_only"):
            self.note(f"in no table: {short(reason, 160)}")
        elif s.get("admitted") is False and not unjudged:
            self.add("not-admitted", f"admitted false ({verdict}): {short(reason, 120)}")
        if verdict in ("TIMEOUT", "DEVICE"):
            extra = ""
            if unjudged:
                extra = (f"; SESSION.json says admitted false (anchor-short), but the job re-judged "
                         f"the payload's own anchor on a summary bench matrix never rebuilt (killed at "
                         f"the timeout) while the dir holds {self.own_anchor_runs(recs)} usable "
                         f"primary-anchor runs: the admission is unjudged, a person re-judges it")
            self.add("verdict", f"verdict {verdict}{extra}")
        rc = s.get("runner_exit")
        if rc not in (0, None, 124):
            self.add("runner-exit", f"runner_exit {rc}")
        # a weekly run on lab phones (cloud_week_import.py) is posted with a job that failed: a row has its runs or its reason
        explained = [r for r in (s.get("cloud_week") or {}).get("rows_without_number") or [] if isinstance(r, dict)] if s.get("cloud_week") else None
        left = self.left_out(recs)
        if phase == "payload":
            exp, have = s.get("cells_expected"), s.get("cells_with_records")
            # the rows without a record that the job knows a reason for, each once (SESSION.json not_run, scripts/not_run.py)
            known = not_run.excused(s)
            # a session from before that list has the lines of a release that was left out in SKIPPED.txt alone
            left = max(0, left - sum(d.get("why") == not_run.LEFT_OUT for d in known))
            # a machine of its own: the rows that its job left for a later start this week (SESSION.json gate_deferred)
            deferred = [d for d in s.get("gate_deferred") or [] if isinstance(d, dict)] if self.kind == JOB_HOST else []
            if isinstance(exp, int) and isinstance(have, int) and have < exp:
                away = self.not_here(s, exp, have)
                if away:
                    self.note(f"{have} of {exp} cells with records: {away} of the others are not in this commit (SESSION.json {held_rows.NOT_HERE})")
                    have += away
            if isinstance(exp, int) and isinstance(have, int) and have < exp:
                if deferred and have + len(deferred) >= exp and self.kind == JOB_HOST:
                    self.note(f"{have} of {exp} cells with records: {len(deferred)} left out by the job, left for a later "
                              "sitting this week: " + "; ".join(f"{short(d.get('cell'), 90)} ({short(d.get('verdict'), 90)})"
                                                                for d in deferred))
                elif explained is not None and have + len(explained) >= exp:
                    self.note(f"{have} of {exp} configurations with a number; SESSION.json gives a reason for each other: "
                              + "; ".join(sorted({short(r.get("reason"), 90) for r in explained})))
                elif left and have + len(known) + left == exp:
                    self.note(f"{have} of {exp} cells with records: " + (not_run.text(known, lambda t: short(t, 90)) + "; " if known else "")
                              + f"{left} lines of a release beside the pinned one that was left out (SKIPPED.txt)")
                elif known and have + len(known) >= exp:
                    self.note(f"{have} of {exp} cells with records: {not_run.text(known, lambda t: short(t, 90))}")
                else:
                    self.add("partial", f"{have} of {exp} cells with records (SESSION.json)")
        for line in self.lines("FAILURES.txt"):
            if explained is not None:
                self.note(f"FAILURES: {short(line, 160)}")
                continue
            self.add("failures", f"{line} (cell records in the dir: {self.cell_records(line, recs)})")
        for line in (s for s in self.lines("FLAGGED.txt") if not s.startswith("BUSY ")):
            # first= is the capture that was taken out; what stands is the one after retry=
            verdicts = set(re.findall(r"\b(SHORT|DEAD|DEGENERATE|HOT|SPREAD|COLLAPSE|LEVEL|GATE_ERROR)\b", line.partition(" retry=")[2] or line))
            if not line.startswith("GATE_FAIL") or not verdicts:
                self.add("flagged", f"unrecognized FLAGGED line: {short(line, 160)}")
            elif verdicts & {"LEVEL", "GATE_ERROR"} or ("DEGENERATE" in verdicts and not self.number_stands(line, recs)):
                self.add("flagged", short(line, 200))
            elif "DEGENERATE" in verdicts:
                self.note(f"FLAGGED (the reply repeats itself; the number stands with that beside it, in no order): {short(line, 160)}")
            else:
                self.note(f"FLAGGED (retry kept, renders ⚠): {short(line, 160)}")
        for line in self.lines("session_provenance.txt"):
            if line.startswith("no gate retry "):       # measured in turns: the number stands, and the gate's word with it
                self.note(f"gate: {short(line.partition('retry ')[2], 200)}")
        for line in self.lines("NATIVE_IMPORT_PENDING.txt"):
            # a native cell's console lines with no records in app-path-native: its row would be missing
            self.add("native-import", short(line, 200))
        for line in self.lines("SKIPPED.txt"):
            self.note(f"SKIPPED: {short(line, 160)}")
        for line in self.lines("GATE_DEFERRED.txt"):
            self.note(f"GATE_DEFERRED: {short(line, 160)}")
        if "non-nominal start" in reason:
            self.note(f"admission: {short(reason, 160)}")
        if self.kind == JOB_DDP:
            # a lab unit's sitting has no anchor phase and no admission reference: the pair rules are n/a
            self.note("pair rules n/a: a DDP lab unit's sitting has no anchor phase (SESSION.json anchor "
                      "null); its runs carry their own cap marks and text check")
        elif self.kind == JOB_HOST and s.get("own_anchor"):
            # its list runs its own anchor rows at its start and its end (scripts/linux_week.py)
            self.note(f"pair rules n/a: no anchor phase; {short(s['own_anchor'], 200)}")
        elif self.kind == JOB_HOST:
            self.note("pair rules n/a: a machine of its own has no anchor phase (SESSION.json anchor null); its job keeps "
                      "undisturbed runs only")
        elif not self.iphone_pair():
            self.check_pair(s)

    def not_here(self, s, exp, have):
        """How many of the rows without a record are not in this commit, by SESSION.json's own word (held_rows.NOT_HERE). Its number also has
        the rows whose records were left out: as many as the folder holds fewer than the session counted. A list that does not add up to
        the session's count excuses nothing."""
        n = self.ctx["not_here"].get(self.name, s.get(held_rows.NOT_HERE))
        if not isinstance(n, int) or n < 1 or not self.repo.top:
            return 0
        rows = {c["name"]: c["have"] for c in held_rows.read_dir(self.repo.top, self.name, []).cells}
        return max(0, n - max(0, have - sum(map(bool, rows.values())))) if len(rows) == exp else 0

    def left_out(self, recs):
        """The CELL_LEFT_OUT lines of SKIPPED.txt (run_campaign.py: a release beside the pinned one that crashed or hung is
        left out for the rest of the sitting, or was never on the device), one per row of the cells file -> how many of
        them have no record here. A release with records keeps all of them back: it did not get to its end. A line that
        names no release is a finding about the sitting."""
        tags, none = collections.OrderedDict(), 0
        for line in self.lines("SKIPPED.txt"):
            if not line.startswith("CELL_LEFT_OUT"):
                continue
            parts = line.split()
            opts = dict(p.split("=", 1) for p in parts[4:] if "=" in p)
            tag = opts.get("beside")
            if not tag or "/" not in parts[2]:
                self.add("left-out", f"a line that was left out names no release beside the pinned one: {short(line, 160)}")
                continue
            tags.setdefault(tag, []).append(opts)
            none += not any(r and of_release(p, tag) and is_beside_capture(platform_of(r), *parts[1:4], p) for p, r in recs)
        for tag, lines in tags.items():
            items = [(p, r) for p, r in recs if r and of_release(p, tag)]
            why = lines[0].get("cause") or "no cause given"
            code = next((o["exit"] for o in lines if o.get("exit") not in (None, "", "0")), None)
            text = (f"beside={tag} was left out for the rest of the sitting, {len(lines)} line{'s' * (len(lines) > 1)}: {why}"
                    + (f", exit {code}" if code else ""))
            if items:
                self.add("left-out", f"{text}; its {len(items)} records stay here", items)
            else:
                self.note(text)
        return none

    def number_stands(self, line, recs):
        """Whether the tables keep the number of each run of the row that a FLAGGED.txt line names and say beside it that the
        reply repeats itself (stored_reply.why). Broken characters have no number. False too for a row without a record here, and
        for a task whose replies the tables do not ask for a loop, such as an image's."""
        said = [stored_reply.why(stored_reply.flags(p, r, lambda q: cache_text(q, self.texts))) for p, r in self.row_records(line, recs)]
        return any(stored_reply.REPEATS in one for one in said) and all(run_flags.counts(flag) for one in said for flag in one)

    @classmethod
    def cell_records(cls, line, recs):
        """How many records the row that a FAILURES.txt line names has here."""
        return len(cls.row_records(line, recs))

    @staticmethod
    def row_records(line, recs):
        """The (path, record) pairs of the arm, model and task that a line of FAILURES.txt or FLAGGED.txt names."""
        parts = line.partition(" reason=")[0].split()
        if parts[:1] in (["FAIL"], ["GATE_FAIL"]):
            parts = parts[1:]
        if len(parts) < 3:
            return []
        rt, model, task = parts[:3]
        build = any(METAL_BUILD.fullmatch(word.removeprefix("engine-build=")) for word in parts[3:])
        # a line of the flat Android build names the bare runtime, its records the backend arm; a side build's line
        # names its own arm, so the arms only a side build has are never counted for another name
        side_only = ("litert-lm-python", "litert-lm-npu", "litert-lm-cpu-ynnpack", "litert-lm-cpu-xnnpack")
        tag = next((w[7:] for w in parts[3:] if w.startswith("beside=")), None)
        pick = next((w[8:] for w in parts[3:] if w.startswith("sampler=")), None)
        capture = next((w[8:] for w in parts[3:] if w.startswith("capture=")), None)

        half = drafter_of(rt) or next((w[8:] for w in parts[3:] if w.startswith("drafter=")), None)
        text = "native-prompt=text" in parts or rt.endswith("-prompt-text")
        rt = plain_arm(rt)
        build = build or rt != without_metal(rt)

        def named(arm):
            if drafter_of(arm) != half:
                return False
            arm = plain_arm(arm)
            of_build = arm != without_metal(arm)    # LiteRT-LM's Metal build: its line names it, and no other line means it
            return of_build == build and (build or arm == rt or arm.startswith(rt + "-") and arm not in side_only)
        near = [(p, r, record_arm(r) or "") for p, r in recs
                if (not pick or sampler_of(r) == pick)
                and (not capture or os.path.basename(p) == capture)
                and text_prompt(r) == text
                and (r.get("model") or {}).get("id") == model and r.get("task") == task
                and (of_release(p, tag) if tag else not is_beside_capture(platform_of(r), r["runtime"], model, task, p))]
        on_mac = held_rows.mac_failed_arms(line, {held_rows.RUNTIME_VARIANT.sub("", arm) for _, r, arm in near if platform_of(r) == "mac"})
        return [(p, r) for p, r, arm in near
                if (held_rows.RUNTIME_VARIANT.sub("", arm) in on_mac if on_mac and platform_of(r) == "mac" else named(arm))]

    def lines(self, name):
        out = []
        for f in (os.path.join(self.path, name), os.path.join(self.path, "app-path-android", name)):
            out += [ln.rstrip("\n") for ln in open(f) if ln.strip()] if os.path.exists(f) else []
        return out

    def own_anchor_runs(self, recs):
        """Usable runs of the platform's primary anchor in this dir (dashboard_job.session_stats,
        the basis admit() judges: warm on Apple, cold on Android, cache-build runs out). Where a launch
        does its task twice, the pass that counts is asked for too: the smaller of the two numbers."""
        token = self.name.rsplit("-", 1)[-1]
        plat = PLATFORM_OF_TOKEN.get(token)
        if not plat:
            return 0
        try:
            cells = anchor_cells({"anchors": "matrices/anchors.cells"}, plat)
        except (OSError, KeyError, ValueError):
            return 0
        if not cells:
            return 0
        c = cells[0]
        rows = [{"first_ever": str(bool((r.get("metrics") or {}).get("firstEver"))),
                 "cold_run": str(bool((r.get("metrics") or {}).get("coldRun"))),
                 "decode_tps": str((r.get("metrics") or {}).get("decodeTokensPerSecond") or 0),
                 "run_flags": ",".join(stored_reply.run_flags_of(p, r)),
                 "counted_pass": (r.get("conditions") or {}).get("countedPass"),
                 "launch_pass": (r.get("conditions") or {}).get("iterationIndex"),
                 "thermal_initial": (r.get("metrics") or {}).get("initialThermalState") or ""}
                for p, r in recs
                if record_arm(r) == c["arm"] and (r.get("model") or {}).get("id") == c["model_id"]
                and r.get("task") == c["task"]]
        regime = "cold" if plat == "android" else "warm"
        return min(stats[1] for stats in (session_stats(rows, regime), counted_stats(rows)) if stats)

    def iphone_pair(self):
        s = self.session or {}
        return s.get("platform") == "iphone" and s.get("beside") and "-beside-" in self.name

    def check_pair(self, s):
        """A payload and its anchor phase are one sitting: both go into the record together, and
        the admission reference must be in the record too (0684f01)."""
        sessions = self.ctx["sessions"](self.raw)
        tracked = self.repo.tracked_dirs()
        in_set = self.ctx["names"]
        if s.get("phase") == "payload":
            a = os.path.basename(s.get("anchor_phase") or "")
            asess = sessions.get(a)
            if not a or not os.path.isdir(os.path.join(self.raw, a)):
                self.add("pair-broken", f"anchor phase {a or '(none named)'} is not on disk")
            elif asess is None or asess.get("admitted") is False:
                self.add("pair-broken", f"anchor phase {a} has no admitted SESSION.json")
            elif a not in tracked and a not in in_set:
                self.add("pair-incomplete", f"anchor phase {a} is neither committed nor in this set")
        elif s.get("phase") == "anchor":
            payloads = sorted(n for n, ss in sessions.items()
                              if os.path.basename(ss.get("anchor_phase") or "") == self.name)
            if not payloads and s.get("admitted") is not False:
                self.add("pair-incomplete", "no payload dir names this anchor phase (the sitting "
                                            "stopped after admission?)")
            for p in payloads:
                if p not in tracked and p not in in_set:
                    self.add("pair-incomplete", f"payload {p} is neither committed nor in this set")
        prim = next((a for a in ((s.get("anchor") or {}).get("anchors") or []) if a.get("primary")), None)
        ref = os.path.basename(((prim or {}).get("reference") or {}).get("campaign") or "")
        own = os.path.basename(s.get("anchor_phase") or "")
        if ref and ref not in (self.name, own) and ref not in tracked and ref not in in_set:
            self.add("reference-uncommitted", f"admission reference {ref} is neither committed nor in "
                                              f"this set")

    def asked_rows(self, recs):
        """(the rows the session's cells file asked for, as these records' run went through it, None), or ([], why they cannot be read)."""
        cells_path = (self.session or {}).get("cells")
        key = (self.session or {}).get("device_key")
        if not isinstance(cells_path, str) or not cells_path:
            return [], "cells file was missing (none named in SESSION.json)"
        try:
            return [c for c in cells_of(list_ran(self.repo.top or ROOT, list_copy.ran(cells_path, self.path, self.repo.top or ROOT), recs), cells_path)
                    if not c["exclude"] and key not in c["exclude_on"]], None
        except FileNotFoundError:
            return [], f"cells file was missing ({cells_path})"
        except (OSError, ValueError) as e:
            return [], f"cannot read cells file {cells_path}: {e}"

    def beside_rows(self, recs):
        """The beside rows of asked_rows, and why there are none to read."""
        asked, error = self.asked_rows(recs)
        return [c for c in asked if c.get("base_arm")], error

    # ------------------------------------------------------------ rules: two programs in one session
    def check_pairs(self, items, cells=None, cells_error=None):
        """beside-pair: a new release's capture beside the pinned one (scripts/mac_beside.py) is there only as the half
        of a pair that counts: beside_pairs.json names the file with these very records, they stamp the release in the
        file's name and, in a job's session (`cells`), a beside row of its cells file asked for it. What the capture's
        replies are like is a note and goes into the text screen, which keeps a failed run out of every number."""
        if self.iphone_pair():
            import iphone_beside
            try:
                with open(os.path.join(self.path, "beside_pairs.json")) as fh:
                    iphone_beside.checked_pairs(json.load(fh)["pairs"], items, cells, self.session["beside"])
            except (OSError, ValueError, KeyError, TypeError, iphone_beside.Refused) as exc:
                self.add("beside-pair", cells_error or f"cannot confirm the four launches: {exc}")
            else:
                self.note("two pinned launches agree on every row")
                self.check_text_only([x for x in items if is_pair_capture(*x)])
            return
        listed = {}
        try:
            with open(os.path.join(self.path, "beside_pairs.json")) as fh:
                listed = {e["capture"]: e for e in json.load(fh)["pairs"] if e.get("counts")}
        except (OSError, ValueError, KeyError, TypeError):
            pass    # a capture without its pair, below
        by_file = collections.defaultdict(list)
        for p, r in items:
            by_file[p].append((p, r))
        for p, rows in sorted(by_file.items()):
            name, r0 = os.path.basename(p), rows[0][1]
            entry, cell = listed.get(name), cell_of(r0)
            tags = sorted({r.get("engineVersion") or "(none)" for _, r in rows})
            ids = [i for launch in (entry or {}).get("launches", []) if launch.get("side") == "new"
                   for i in launch.get("ids", [])]
            row = beside_cell_of(cells or [], "mac", r0.get("runtime") or "", (r0.get("model") or {}).get("id") or "",
                                 r0.get("task") or "", p)
            why = ("beside_pairs.json has no pair that counts for it" if entry is None else
                   f"its records stamp {', '.join(tags)}, the pair {entry['tag']}" if tags != [entry["tag"]] else
                   "its records are not the ones the pair was judged on" if ids != [r.get("id") for _, r in rows] else
                   cells_error or "no beside row of the cells file claims it" if cells is not None and row is None else None)
            if why:
                self.add("beside-pair", f"{name}: {why}")
                continue
            self.note(f"beside the pinned release: {cell}: {entry['pinned']} -> {entry['tag']}, decode "
                      f"{entry['changePct']['decode']:+.1f} %")
            n = len(self.findings)
            self.check_cell_text(cell, rows, r0.get("task") or "", "mac")    # cell_of names the release: its own cell
            found, self.findings[n:] = self.findings[n:], []
            for f in found:
                self.note(f"beside the pinned release: {f['rule']}: {f['detail']}")

    # ------------------------------------------------------------ rules: records
    def check_records(self, recs):
        """Check the session's records. SESSION_CHECK_BESIDE_PINS may name a fixture registry;
        by default beside releases are read from the checkout's ops/beside-pins.json."""
        if not recs:
            return
        when = first_record(recs)
        day = sitting_day(self.name, when)
        pins, lock, where = self.repo.registry_at(when, day, self.repo.taken(self.session, when))
        hist = self.history_index()
        by_cell = collections.defaultdict(list)
        for p, r in recs:
            by_cell[cell_of(r)].append((p, r))
        measured = collections.defaultdict(list)
        # Keep both attempts under the same admission rules as the protocol checks.
        attempts = [(p, r, row) for p, r, row in self.measurements(self.name)
                    if os.path.relpath(p, self.path) not in self.incomplete and not is_pair_capture(p, r)]
        for p, r, row in attempts:
            measured[cell_of(r)].append((p, r, row))
        base = self.repo.top or ROOT
        asked, cells_error = self.asked_rows(recs)
        cells = [c for c in asked if c.get("base_arm")]
        if cells_error and self.kind == JOB_HOST:
            self.note(f"the list is not here: {cells_error}")

        def apart(detail, runs):
            ids = {id(r) for r in runs}
            self.add("launches-apart", detail, [(p, r) for p, r in recs if id(r) in ids])

        for rule, detail in sitting_facts.facts(self.session, [r for _, r in recs], asked, on_apart=apart):
            (self.mark if rule in sitting_facts.MARKS else self.add)(rule, detail)
        for rule, detail in sitting_facts.bundle_facts(self.bundles_of(self.name), self.bundles_before()):
            self.add(rule, detail)
        stamps = collections.defaultdict(collections.Counter)
        self.note_llama_builds(asked, pins)
        named, named_stamp, named_items = named_builds(asked, pins, lock, day), {}, collections.defaultdict(list)
        beside_runtimes = {}
        beside_items = collections.defaultdict(list)
        unresolved_beside = set()
        drift_stamps = collections.defaultdict(collections.Counter)
        sha_fix = self.ctx["sha_fix"]
        raw_missing, debug = [], []
        parts_seen = {}
        for cell, items in by_cell.items():
            p0, r0 = items[0]
            rt, task = record_arm(r0) or "", r0.get("task") or ""
            plat = platform_of(r0)
            for p, r in items:
                model = (r.get("model") or {}).get("id") or ""
                c = beside_cell_of(cells, plat, rt, model, task, p)
                tag = c["opts"]["beside"] if c else ""
                unclaimed = not c and is_beside_capture(plat, rt, model, task, p)
                rows = {} if c or unclaimed else named.get((plat, rt, model, task), {})
                build = build_of_run(rows, r)
                slot = (plat, rt, tag, build)
                if build:
                    named_stamp[slot] = rows[build]
                    named_items[slot].append((p, r))
                if c:
                    beside_runtimes[slot] = c["runtime"]
                    beside_items[slot].append((p, r))
                elif unclaimed:
                    # a beside capture no declared beside row claims (no cells file, or a row of the other
                    # regime only): never checked as a pinned record
                    unresolved_beside.add(slot)
                stamp = r.get("engineVersion") or "(none)"
                stamps[slot][stamp] += 1
                if not (tag and stamp == tag):      # a release its row names beside the pin is no number of the pinned row
                    drift_stamps[(plat, rt)][stamp] += 1
                dev = r.get("device") or {}
                if "debug" in str(dev.get("buildConfiguration") or "").lower():
                    debug.append(os.path.basename(p))
                if log_is_lost(p, r, self.path, self.repo.top):
                    raw_missing.append(os.path.relpath(p, self.path))
            self.check_cell_text(cell, items, task, plat)
            self.check_cell_counts(cell, items, plat, rt, task, hist)
            self.check_cell_protocol(cell, items, rt, task)
            self.check_cell_gpu_accelerator(cell, items, plat, rt)
            self.check_cell_engine_parts(cell, items, plat, rt, task, parts_seen)
            self.check_cell_gpu_kernels(cell, items, plat, rt)
            self.check_cell_conditions(cell, items)
            if plat == "android" and sha_fix:
                late = [r for _, r in items if (parse_time(r.get("timestamp")) or sha_fix) >= sha_fix
                        and (r.get("provenance") or {}).get("modelShaSource") != "device"]
                if late:
                    self.add("model-sha-source", f"{cell}: {len(late)} of {len(items)} records without "
                                                 f"provenance.modelShaSource device (the bytes on the "
                                                 f"phone were not hashed)", items)
        for cell, items in measured.items():
            self.check_cell_prefill(cell, items, when)
            if items[0][2]["platform"] in ("mac", "ios"):
                self.check_cell_moved(cell, items, when)
            elif items[0][2]["platform"] == "android":
                self.check_phone_moved(cell, items, when)
        self.check_truth(measured, hist, when)
        self.check_release_prefill()
        self.engine_parts_of_phones(parts_seen)
        self.check_fell(attempts, when)
        if debug:
            self.add("debug-build", f"{len(debug)} records from a Debug build (first: {debug[0]})")
        if raw_missing:
            self.add("raw-log-missing", f"{len(raw_missing)} records name a rawLog that is not on disk "
                                        f"(first: {raw_missing[0]})")
        beside_pins = {}
        if beside_runtimes:
            try:
                registry = (os.environ.get("SESSION_CHECK_BESIDE_PINS")
                            or os.path.join(base, "ops", "beside-pins.json"))
                with open(registry) as fh:
                    beside_pins = json.load(fh)
                if not isinstance(beside_pins, dict):
                    beside_pins = {}
                    raise ValueError("expected a JSON object")
            except FileNotFoundError:
                pass
            except (OSError, ValueError) as e:
                self.add("engine-stamp", f"cannot read ops/beside-pins.json: {e}")
        for slot, c in sorted(stamps.items()):
            plat, rt, tag, build = slot
            have = ", ".join(f"{v} x{n}" for v, n in c.most_common())
            if build:
                # the row says which build it runs: that one, not the pin, and exactly that one (b13368-snapdragon is not b13368)
                want = named_stamp[slot]
                if set(c) != {want}:
                    self.add("engine-stamp", f"{plat} {rt} engine-build={build}: stamps {have}; that build's records stamp {want} "
                                             f"(android/engine-pins.json at {where})",
                             [(p, r) for p, r in named_items[slot] if r.get("engineVersion") != want])
                continue
            if tag:
                label = f"{plat} {rt} beside={tag}"
                runtime = beside_runtimes[slot]
                if len(c) > 1:
                    self.add("engine-stamp", f"{label}: one session, {len(c)} engine stamps ({have})",
                             beside_items[slot])
                elif not all(is_release(release_of_stamp(plat, stamp), tag) for stamp in c):
                    self.add("engine-stamp", f"{label}: stamps {have}; cells release {tag}", beside_items[slot])
                # a Mac beside release runs a build ops/beside-pins.json registers (the runner checks its
                # sha256 there), so it needs its release there, as does any runtime the file names; an
                # Android release the file does not name (llama.cpp) keeps the tag-only check above
                entries = beside_pins.get(runtime)
                entry = entries.get(tag) if isinstance(entries, dict) else None
                if (plat == "mac" or runtime in beside_pins) and (
                        not isinstance(entry, dict) or entry.get("engine_version", tag) != tag):
                    self.add("engine-stamp", f"{label}: release {tag} is not registered with that stamp "
                                             f"in ops/beside-pins.json {runtime}", beside_items[slot])
                continue
            pin, src = registry_pin(plat, rt, pins, lock, day)
            missing = f"; {cells_error}" if cells_error else ""
            if len(c) > 1:
                self.add("engine-stamp", f"{plat} {rt}: one session, {len(c)} engine stamps ({have}){missing}")
            elif slot in unresolved_beside:
                self.add("engine-stamp", f"{plat} {rt}: beside capture stamps {have}; "
                                         f"{cells_error or 'no beside row of the cells file claims it'}")
            elif pin is None:
                self.note(f"engine {plat} {rt}: {have}; registry: {src}")
            elif not all(stamp_matches(v, pin) for v in c):
                self.add("engine-stamp", f"{plat} {rt}: stamps {have}; registry {pin} ({src} at {where}){missing}")
        self.check_pin_drift(drift_stamps, pins, lock, where, day)
        self.note_caps(recs)
        self.note_replies([(p, r) for items in measured.values() for p, r, _ in items])
        if self.kind == JOB_DDP:
            self.note("cpu-cap: a lab unit holds its CPU clock ceilings below the line from the start "
                      "(android/ddp/devices.json): its CPU runs on a short input pool into no number, its CPU "
                      "runs on a long input and its GPU runs count marked; the renderer's cpu-cap-rule "
                      "decides, never a verdict here")

    def check_truth(self, by_cell, hist, when):
        """file-*, engine-*, speed-*, memory-size, two-clocks, prompt-cut, reply-count, reply-cut, changed-midway: can the record be true? Its fields against the
        engine's own log, the lists of the engines' builds and of the model files, and the launch's clock
        (scripts/record_truth.py). A run that is in no number is not asked. A question that could not be asked of a runtime
        is a note: not known, never fine."""
        fewest = {}
        for (*_, model, task, _, version), rows in hist.items():
            key = logical_model(model or ""), task, version
            fewest[key] = min([n for n, *_ in rows] + [fewest.get(key, float("inf"))])
        ran = collections.defaultdict(set)
        for r in self.repo.history(self.ctx["history"]):
            t = parse_time(r.get("timestamp"))
            if r.get("model_sha256") and t and when and t < when \
                    and self.ctx["sitting_of"](self.raw, os.path.basename(r.get("campaign") or "")) != self.ctx["sitting_of"](self.raw, self.name):
                ran[r.get("model_id"), r.get("model_file") or ""].add(r["model_sha256"])
        cells, lists = {}, {}
        for cell, items in by_cell.items():
            cells[cell] = runs = []
            for p, r, row in items:
                # An empty answer can be a zero-speed record even on a successful retry's first attempt.
                # The summary also screens stored replies that have no runner text check.
                if row["first_ever"] == "True" or (text_fail_flags(row) and run_flags.ONE_WORD not in run_flags.row_flags(row)) \
                        or run_flags.BEGAN_HOT in run_flags.row_flags(row) \
                        or not all(run_flags.counts(f) for f in run_flags.flags_of(r)):
                    continue
                _, found = resolve_raw_log(p, r, self.path, self.repo.top)
                task = r.get("task") or ""
                runs.append(record_truth.Run(p, r, cache_text(found, self.texts) if found else None,
                                             reply_text(p, r, self.texts)[1] if task.startswith(TEXT_TASKS) else None,
                                             fewest.get((logical_model((r.get("model") or {}).get("id") or ""), task, prompt_version_of(r) or "")),
                                             ran[(r.get("model") or {}).get("id"), model_file_of(r) or ""],
                                             beside=two_forms_of(p, r, lists, raw_dirs=[self.raw])))
        found, unasked = record_truth.doubts(cells)
        for rule, words, runs in found:     # with its records: a doubt about a release beside the pinned one holds that release alone
            self.add(rule, words, [(run.path, run.record) for run in runs])
        for words in record_truth.forms_in_turns([r for runs in cells.values() for r in runs]):
            self.note(words)
        blind = collections.defaultdict(list)
        for (rule, plat, rt), n in sorted(unasked.items()):
            blind[plat, rt].append(f"{rule} x{n}")
        for (plat, rt), rules in blind.items():
            self.note(f"not known, because the record or its log does not say it: {plat} {rt}: {', '.join(rules)}")

    def check_cell_text(self, cell, items, task, plat):
        """text-fail, the reply proxies, gen-budget, invalid-decode: one finding per cell. The reply
        proxies of a Mac / iPhone cell the runner did not check go to the text screen (screen_out)."""
        # A crashed Android launch writes an empty placeholder for a pass that never answered.
        # FAILURES.txt already names it. Keep the log checks below even for such a launch.
        answered = self.without_crashed(items) if plat == "android" else items
        checked = [r for _, r in answered if isinstance((r.get("conditions") or {}).get("textCheck"), dict)]
        fails = [r for r in checked if r["conditions"]["textCheck"].get("status") == "FAIL"]
        if fails:
            flags = sorted({f for r in fails for f in (r["conditions"]["textCheck"].get("flags") or [])})
            detail = f"{cell}: {len(fails)} of {len(checked)} runs FAIL ({', '.join(flags)})"
            if plat == "linux":
                # as for a Mac cell the text screen marks: the summary drops these runs, the cell shows text-fail, and one
                # model's broken replies do not hold the other models' rows
                self.note(f"screened text-fail: {detail}")
            else:
                self.add("text-fail", detail, items)
        over = []
        invalid = 0
        logs_read = set()      # a two-iteration launch writes two records over one log
        replies = []
        for p, r in items:
            m, c = r.get("metrics") or {}, r.get("conditions") or {}
            budget = (r.get("parameters") or {}).get("maxTokens") or c.get("outputTokenBudget")
            gen = m.get("generatedTokenCount")
            if isinstance(gen, (int, float)) and isinstance(budget, (int, float)) and budget and gen > budget:
                over.append(f"{gen}>{budget}")
            invalid += int(c.get("invalidDecodeCount") or 0) + int(m.get("vlInvalidDecodeLines") or 0)
            log, found = resolve_raw_log(p, r, self.path, self.repo.top)
            if found and "invalidDecodeCount" not in c and found not in logs_read:
                logs_read.add(found)
                invalid += len(re.findall(r"Invalid decode", cache_text(found, self.texts) or "", re.I))
        for p, r in answered:
            if task.startswith(PROTOCOL_TASK_PREFIX) or not task.startswith(TEXT_TASKS):
                continue
            src, text, whole = reply_text(p, r, self.texts)
            if src is not None:
                replies.append((src, text, whole, r))
        if over:
            # Only the historical plain-main command qualifies for the DDP exception.
            legacy = all(re.match(r"^(?:LD_LIBRARY_PATH=\S+ )?(?:\S*/)?litert_lm_main ",
                                  (r.get("conditions") or {}).get("engineCommand") or "") for _, r in items)
            tool = "litert_lm_main " if legacy else ""
            self.add("gen-budget", f"{cell}: {tool}{len(over)} of {len(items)} runs generated past the budget "
                                   f"({', '.join(sorted(set(over)))})", items)
        if invalid:
            self.add("invalid-decode", f"{cell}: {invalid} 'Invalid decode' lines", items)
        if not replies:
            if not task.startswith(PROTOCOL_TASK_PREFIX):
                self.samples.append({"cell": cell, "source": "-", "text": "(no reply text stored)"})
            return
        src, text = next(((s, t) for s, t, *_ in replies if t and t.strip()), replies[0][:2])
        self.samples.append({"cell": cell, "source": src, "text": short(text, 160)})
        if checked:
            # the runner's own text check judged these runs (text-fail above). It compares whole lines and counts no
            # prompt tokens, so a run it passed is asked the tables' rule too, whatever the engine. Only a reply that takes the
            # number away holds the sitting; one that keeps it, with the reason beside it, is a note (note_replies)
            failed = set(map(id, fails))
            missed = collections.Counter(
                flag for p, r in answered if id(r) not in failed
                for flag in stored_reply.why(stored_reply.flags(p, r, lambda q: cache_text(q, self.texts)))
                if not run_flags.counts(flag))
            if missed and plat not in SCREEN_PLATFORMS:
                self.add("text-fail", f"{cell}: the runner's check says PASS, the stored replies do not: "
                                      + ", ".join(f"{flag} in {n} of {len(items)} runs" for flag, n in sorted(missed.items())), items)
            return
        runs = [(r, reply_rules(t or "", whole, check_topic=task not in TEXT_KINDS, japanese=task == JAPANESE_TASK))
                for _, t, whole, r in replies]
        n = len(runs)
        one_word = any(run_flags.ONE_WORD in stored_reply.flags(p, r, lambda q: cache_text(q, self.texts)) for p, r in answered)
        hits = collections.Counter(rule for _, hit in runs for rule in hit)
        words = {"reply-empty": "empty or near-empty", "reply-loop": "a repetition loop",
                 "reply-off-task": f"name none of the prompt's subject terms (sample: {short(text, 60)!r})",
                 stored_reply.WRONG_LANGUAGE: "use another language than Japanese"}
        rules = JAPANESE_REPLY_RULES if task == JAPANESE_TASK else REPLY_RULES
        found = [(rule, f"{hits[rule]} of {n} replies {words[rule]}") for rule in rules if hits[rule]]
        if plat in SCREEN_PLATFORMS:
            r0 = items[0][1]
            self.screen[cell] = {"runs": runs, "found": found, "one_word": one_word, "sample": short(text, 160), "items": items,
                                 "arm": r0.get("runtime"), "model": (r0.get("model") or {}).get("id"), "task": task}
            return
        for rule, detail in found:
            if run_flags.counts(rule):
                if not one_word:  # note_replies explains when the table can count it
                    self.note(f"{cell}: {detail}; the number stands with the reason beside it, in no order")
            else:
                self.add(rule, f"{cell}: {detail}", items)

    def screen_out(self):
        """The text screen: <dir>/text_screen.json holds the reply proxies' verdict of every run of the
        dir's Mac / iPhone text cells the runner did not check (check_cell_text), per cell (cell_of)
        and record id (run_rules; [] = passed); build_summary reads it into text_check, so a run with an
        empty reply pools into no number, a cell whose runs all had one shows text-fail on the page, and
        a reply that repeats itself or is off the question stands beside the number as words. The
        file is written only when its content (SCREEN_CONTENT) changed, never under --no-text-screen,
        and removed when no cell is left to screen. A failing cell is then a note, not a HOLD; it
        keeps its reply-* findings when the file does not carry it (not written, or a failed run
        without a record id)."""
        path = os.path.join(self.path, TEXT_SCREEN)
        old = read_screen(path)
        write = self.ctx["write_screen"]
        cells = {}
        for cell in sorted(self.screen):
            e = self.screen[cell]
            off = [hit for _, hit in e["runs"] if hit]
            n = len(e["runs"])
            rules = JAPANESE_REPLY_RULES if e["task"] == JAPANESE_TASK else REPLY_RULES
            cells[cell] = {"verdict": "FAIL" if off else "PASS",
                           "rules": [rule for rule in rules if any(rule in hit for hit in off)],
                           "runs": n, "runs_off": len(off),
                           "detail": "; ".join(d for _, d in e["found"]) or f"{n} of {n} replies pass the screen",
                           "sample": e["sample"],
                           "run_rules": {str(r["id"]): hit for r, hit in sorted(e["runs"], key=lambda x: str(x[0].get("id")))
                                         if r.get("id")}}
        if not cells:
            state = None if old is None else ("removed" if write else "would remove")
            if state == "removed":
                try:
                    os.remove(path)
                except OSError as e:
                    state = f"not removed ({e})"
        else:
            rules = JAPANESE_REPLY_RULES if any(e["task"] == JAPANESE_TASK for e in self.screen.values()) else REPLY_RULES
            doc = {"schema": TEXT_SCREEN_SCHEMA,
                   "written_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
                   "written_by": f"scripts/session_check.py {self.ctx['version']}",
                   "about": SCREEN_ABOUT, "rules": list(rules), "cells": cells}
            if old is not None and all(old.get(k) == doc[k] for k in SCREEN_CONTENT):
                state = "unchanged"
            elif not write:
                state = "would write" if old is None else "would rewrite"
            else:
                try:
                    with open(path + ".tmp", "w", encoding="utf-8") as fh:
                        fh.write(json.dumps(doc, indent=1, ensure_ascii=False) + "\n")
                    os.replace(path + ".tmp", path)
                    state = "written" if old is None else "rewritten"
                except OSError as e:
                    state = f"not written ({e})"
        as_if = (state or "").startswith("would")
        carried = state in ("unchanged", "written", "rewritten", "would write", "would rewrite")
        fails = [c for c in cells if cells[c]["verdict"] == "FAIL"]
        for cell in fails:
            c, e = cells[cell], self.screen[cell]
            if not carried or any(hit and not r.get("id") for r, hit in e["runs"]):
                for rule, detail in e["found"]:
                    self.add(rule, f"{cell}: {detail}", e["items"])
                continue
            # the runs arm_row would pool: cache-build (firstEver) runs never do
            pooled = [hit for r, hit in e["runs"] if not (r.get("metrics") or {}).get("firstEver")
                      and not (r.get("conditions") or {}).get("launchFirstEver")]
            ends = [any(not run_flags.counts(rule) for rule in hit) for hit in pooled]
            effect = ("its runs are cache-build runs, which pool into no number either way" if not pooled else
                      "the table checks for the same repetition across engines" if e["one_word"] else
                      "the page shows the cell as text-fail" if all(ends) else
                      f"{sum(ends)} of {len(ends)} runs, which the page leaves out of the cell's number" if any(ends) else
                      f"{sum(map(bool, pooled))} of {len(pooled)} runs; the number stands with the reason beside it, in no order")
            self.note(f"screened text-fail: {cell} ({', '.join(c['rules'])}): {effect}"
                      + (" (text_screen.json not written: --no-text-screen)" if as_if else ""))
        if state is not None:
            self.screen_result = {"file": TEXT_SCREEN, "state": state, "cells": len(cells),
                                  "text_fail": [{"cell": k, "arm": self.screen[k]["arm"], "model": self.screen[k]["model"],
                                                 "task": self.screen[k]["task"], "rules": cells[k]["rules"],
                                                 "runs": cells[k]["runs"], "runs_off": cells[k]["runs_off"]}
                                                for k in fails]}

    def check_cell_counts(self, cell, items, plat, rt, task, hist):
        """The prompt reached the engine whole: its token count is the committed history's for the
        same platform, build, arm, model, task, file and prompt version: the mode of the admitted
        sessions' rows, or a count of the newest admitted dashboard sitting's (this sitting left out);
        with no history on this build, it is within 10 % of every other build's. The newest sitting's
        counts because the mode stays the old one for weeks after a change the allow-list let in.
        A Mac that runs a week of its own has the published program, the weekly job's Mac a build of its own: the
        library that renders a template can differ by a token, so each is held to its own count."""
        counts = collections.Counter(int((r.get("metrics") or {}).get("promptTokenCount"))
                                     for _, r in items
                                     if isinstance((r.get("metrics") or {}).get("promptTokenCount"), (int, float)))
        if not counts:
            return
        engine = items[0][1].get("engineVersion") or ""
        model = (items[0][1].get("model") or {}).get("id")
        sitting = self.ctx["sitting_of"](self.raw, self.name)
        same = collections.Counter()
        other = collections.defaultdict(collections.Counter)
        newest = {}         # dashboard campaign on this build -> (its newest record's time, its counts)
        # one model id can ship several files (litert-community/Qwen3-0.6B: mixed_int4 reads 9 tokens on
        # v0.18.0, dynamic_wi4b32 reads 19): the history of another file is not this cell's. The summary
        # carries model_file since 2026-10-19 (32c28915 rebuilt every row); a record that names no file
        # matches the rows that name none
        mfile = model_file_of(items[0][1])
        # a task's text can change under its id (prompts/text/versions.tsv: the 1K task on 2026-10-19):
        # the history of another text is not this cell's either, so the first sitting with a new version
        # reads "no history" (a note); a record that names no version matches the rows that name none
        pver = prompt_version_of(items[0][1]) or ""
        for (hplat, heng, hrt, hmodel, htask, hfile, hver), rows in hist.items():
            if (hplat, hrt, hmodel, htask, hfile or "", hver or "") != (plat, rt, model, task, mfile or "", pver):
                continue
            for pt, camp, when in rows:
                if self.ctx["sitting_of"](self.raw, camp) == sitting:
                    continue
                if heng == engine and own_mac(camp) != own_mac(self.name):
                    other[f"{heng} on another Mac"][pt] += 1
                    continue
                (same if heng == engine else other[heng])[pt] += 1
                if heng == engine and when and DASHBOARD_CAMPAIGN in camp and not STOPPED_RE.search(camp):
                    t, have = newest.get(camp, (when, set()))
                    newest[camp] = (max(t, when), have | {pt})
        mine = ", ".join(f"{v} x{n}" if n > 1 else str(v) for v, n in sorted(counts.items()))
        if same:
            mode, n = same.most_common(1)[0]
            camp, (_, last) = max(newest.items(), key=lambda x: x[1][0], default=("", (None, set())))
            off = sorted(v for v in counts if v != mode)
            if off and set(off) <= last:
                self.note(f"prompt history: {cell}: prompt {mine} tokens is the newest admitted sitting's count "
                          f"({camp}); most rows on this build read {mode} ({n} rows)")
            elif off:
                self.add("prompt-tokens", f"{cell}: prompt {mine} tokens; committed history on this "
                                          f"build reads {mode} ({n} rows)", items)
            return
        if not other:
            self.note(f"prompt history: none for {cell}{f' at prompt version {pver}' if pver else ''}; "
                      f"prompt {mine} tokens")
            return
        modes = {eng: c.most_common(1)[0][0] for eng, c in other.items()}
        far = [v for v in counts if all(abs(v - m) > 0.10 * m for m in modes.values())]
        if far:
            self.add("prompt-newtag", f"{cell}: prompt {mine} tokens, no history on this build; "
                                      f"other builds read "
                                      + ", ".join(f"{e} {m}" for e, m in sorted(modes.items())), items)
        else:
            self.note(f"prompt history: none on this build for {cell}; prompt {mine} tokens matches "
                      + ", ".join(f"{e} {m}" for e, m in sorted(modes.items())))

    @staticmethod
    def without_crashed(items):
        """A cell's runs less those whose engine crashed or was stopped at its time limit before it counted a token. Such a run
        is in no number, and what it lacks says nothing about how the others ran. A run with counts is always read."""
        return [(p, r) for p, r in items if not (
            all((r.get("metrics") or {}).get(k) is None for k in ("promptTokenCount", "generatedTokenCount"))
            and any(re.fullmatch(r"engine-exit-(?!0$).+|engine-timeout", flag) for flag in run_flags.flags_of(r)))]

    def check_cell_gpu_accelerator(self, cell, items, plat, rt):
        """gpu-accelerator-static: an Android LiteRT-LM GPU cell whose runs did not all use Google's
        prebuilt GPU accelerator, loaded at run time (conditions.gpuAccelerator prebuilt-dynamic). A
        record without the field (written before 2026-11-03) is read from its raw log with the same
        parser (parsers.litert_gpu_accelerator); no log reads unknown. One finding per cell: the runs
        off, their values and the first line read for the first value off (none: no line in the log)."""
        if plat != "android" or plain_arm(rt) not in GPU_ACCELERATOR_ARMS:
            return
        items = self.without_crashed(items)
        values, lines, from_log = collections.Counter(), {}, 0
        for p, r in items:
            c = r.get("conditions") or {}
            value, line = c.get("gpuAccelerator"), c.get("gpuAcceleratorLine")
            if value is None:
                _, found = resolve_raw_log(p, r, self.path, self.repo.top)
                text = cache_text(found, self.texts) if found else None
                value, line = litert_gpu_accelerator(text) if text else ("unknown", None)
                from_log += 1
            values[value] += 1
            lines.setdefault(value, line)
        off = [v for v in values if v != GPU_ACCELERATOR_PREBUILT]
        if not off:
            return
        n_off = sum(values[v] for v in off)
        self.add("gpu-accelerator-static",
                 f"{cell}: {n_off} of {len(items)} GPU runs on "
                 + ", ".join(f"{v} x{values[v]}" for v in sorted(off))
                 + f" (line: {lines[sorted(off)[0]] or 'none in the log'}"
                 + (f"; {from_log} records read from their raw log" if from_log else "")
                 + f"); only {GPU_ACCELERATOR_PREBUILT} counts", items)

    def check_cell_engine_parts(self, cell, items, plat, rt, task, seen):
        """engine-part: an Android llama.cpp run one of whose launches took a part from another build's folder, or a run of a
        beside row with a launch that does not say which CPU part it had, whose record does not say so. Read from the raw log, launch
        by launch (conditions.engineParts where the log is missing). A run a flag keeps out of every number is not looked at.
        Notes: such runs whose record carries the flag (scripts/run_flags.py: the number stands with that reason beside it, in no
        order), a launch of more than 2 s that does not say it (in a record from before the field: only a side build's), and the
        Snapdragon file's runs from before the look, which started in the pinned build's folder, loaded its CPU part there and
        computed with their own, which they start with; and a lab phone's beside row that does not say it
        (engine-part-unread, scripts/run_flags.py). seen: what engine_parts_of_phones says about each phone."""
        if plat != "android" or not rt.startswith("llama.cpp"):
            return
        old, unsaid, marked = (collections.Counter() for _ in range(3))
        off, beside = collections.defaultdict(list), []
        for p, r in items:
            c = r.get("conditions") or {}
            build, new = c.get("engineBuild"), c.get("engineParts") is not None
            linked = str(build).endswith("-snapdragon")
            _, found = resolve_raw_log(p, r, self.path, self.repo.top)
            text = cache_text(found, self.texts) if found else None
            launches = llama_launch_parts(text) if text else [c.get("engineParts") or []]
            took = [launch.get("elapsedSeconds") for launch in c.get("launches") or []]
            took = took if len(took) == len(launches) else [c.get("elapsedSeconds")] * len(launches)
            short = [isinstance(seconds, (int, float)) and seconds <= 2 for seconds in took]
            phone = seen.setdefault((r.get("device") or {}).get("modelIdentifier") or "?",
                                    {"looks": [], "kinds": {}, "silent": [], "lab": False})
            lab, words = "engine-part-unread" in run_flags.flags_of(r), run_flags.parts_words([run_flags.flags_of(r)])
            phone["lab"] |= lab
            ended = [flag for flag in run_flags.flags_of(r) if not run_flags.counts(flag)]
            looks = llama_looks(text) if text else [new] * len(launches)
            whys = [llama_part_elsewhere(parts, build) for parts in launches]
            # the Snapdragon file in a log from before the look, its record written anew or not (parsers.llama_part_flags)
            earlier = [bool(why) and linked and not looked for why, looked in zip(whys, looks)]
            if new and text:    # a launch that ended badly may have had no time for a look
                phone["looks"] += [looked for looked, brief, before in zip(looks, short, earlier)
                                   if looked or not brief and not before and not ended]
            if ended:
                continue
            if words:
                marked["; ".join(words)] += 1
                continue
            why = next((why for why, before in zip(whys, earlier) if why and not before), None)
            if why:
                off[why].append((p, r))
                continue
            if any(earlier):
                old[next(filter(None, whys))] += 1
                continue
            for part in (part for parts in launches for part in parts if part.startswith("CPU ")):
                kind = re.fullmatch(r"libggml-cpu-(.+)\.so", part.rpartition("/")[2])
                if kind:
                    phone["kinds"].setdefault(kind[1], set()).add(str(r.get("engineVersion")))
            silent = [parts for parts, brief in zip(launches, short) if llama_cpu_part_unsaid(parts) and not brief]
            row_beside = new and not lab and is_beside_capture(plat, rt, (r.get("model") or {}).get("id") or "", task, p)
            if silent and (new or (build and not linked)) or row_beside and any(map(llama_cpu_part_unsaid, launches)):
                unsaid[id(phone)] += 1
                beside += [(p, r)] if row_beside else []
        for why, runs in off.items():
            self.add("engine-part", f"{cell}: {len(runs)} of {len(items)} runs, and their records do not say so: {why}", runs)
        for words, n in marked.items():
            self.note(f"engine parts: {cell}: {n} of {len(items)} runs keep their number, in no order: {words}")
        for why, n in old.items():
            self.note(f"engine parts: {cell}: {n} of {len(items)} runs: {why.partition(':')[0]}; it was loaded and not "
                      "used, the Snapdragon file computes with the part it starts with")
        if beside:
            self.add("engine-part", f"{cell}: {sum(unsaid.values())} of {len(items)} runs do not say which CPU part a launch had, and "
                                    "their records carry no flag for it: nothing shows that they ran the release they are named for", beside)
        else:
            for phone in seen.values():
                if unsaid[id(phone)]:
                    phone["silent"].append(f"{cell}: {unsaid[id(phone)]} of {len(items)} runs do not say which CPU part a launch had")

    def engine_parts_of_phones(self, seen):
        """What the runs of a phone say together. No launch named its CPU part: the look into the running program does not
        work there, one sentence in place of a note per cell, and the post hands it on (the result's cpu_part_unread). And two builds that computed with different kinds of CPU part are not compared like for
        like: a note."""
        for name, phone in sorted(seen.items()):
            if phone["looks"] and not any(phone["looks"]):
                self.cpu_part_unread.append(f"no llama.cpp launch on {name} named its CPU part: the look into the running program does "
                                            "not work there, and " + ("nothing shows that a llama.cpp row beside the pinned build computed "
                                            "with its own" if phone["lab"] else "the number of a llama.cpp row beside the pinned build is in no order until it does"))
                self.note(self.cpu_part_unread[-1])
            else:
                for text in phone["silent"]:
                    self.note(f"engine parts: {text}")
            if len(phone["kinds"]) > 1:
                self.note(f"engine parts: {name}: llama.cpp ran with different kinds of CPU part: "
                          + ", ".join(f"{kind} ({', '.join(sorted(builds))})" for kind, builds in sorted(phone["kinds"].items())))

    def check_cell_gpu_kernels(self, cell, items, plat, rt):
        """gpu-kernels-builtin: an Android llama.cpp GPU cell whose runs did not load Qualcomm's kernel library though their build
        brings it (conditions.gpuKernelLibrary "not loaded"). One finding per cell, for the runs that count: one that a flag of its
        own leaves out (run_flags) is in no number. That, a record without the field (not known) and a build that is registered
        without the library (measured as it is) are a note."""
        if plat != "android" or rt not in GPU_KERNELS_ARMS:
            return
        items = self.without_crashed(items)
        with open(os.path.join(ROOT, "android", "engine-pins.json"), encoding="utf-8") as fh:
            pins = json.load(fh).get("llama.cpp", {})
        off, silent, gone, without = 0, 0, 0, collections.Counter()
        for _, r in items:
            c = r.get("conditions") or {}
            gpu = re.search(r"Adreno\(TM\) (\d+)", json.dumps(c.get("backendRegistered")))
            if c.get("gpuKernelLibrary") == "loaded" or gpu and gpu.group(1) not in GPU_KERNELS_ADRENO:
                continue
            build = c.get("engineBuild") or r.get("engineVersion")
            if c.get("gpuKernelLibrary") != "not loaded":
                silent += 1
            elif build in pins and GPU_KERNELS_FILE not in (pins[build].get("so_files") or {}):
                without[build] += 1
            elif not all(map(run_flags.counts, run_flags.flags_of(r))):
                gone += 1
            else:
                off += 1
        if off:
            self.add("gpu-kernels-builtin", f"{cell}: {off} of {len(items)} GPU runs on built-in x{off} (gpuKernelLibrary: not loaded); "
                     "only Qualcomm's library counts")
        said = ([f"not known for {silent} of {len(items)} runs, the record does not say"] if silent else []) + (
            [f"{gone} of {len(items)} runs without Qualcomm's library, which count in no number"] if gone else []) + [
            f"{build} comes without Qualcomm's library ({n} runs; llama.cpp has it from b13400 on)" for build, n in sorted(without.items())]
        if said:
            self.note(f"GPU kernels: {cell}: {'; '.join(said)}")

    def prefill_index(self):
        """(platform, device, arm, model id, task, context, prompt version, model file) -> [(campaign,
        newest timestamp, rows)], newest first, over the committed summary's rows of admitted dashboard
        sittings (campaign names holding -dashboard-v1-, SESSION.json not refusing it)."""
        key = ("prefill", id(self.repo))
        if key not in self.ctx["hist_cache"]:
            admitted = self.ctx["admission"](self.raw)
            camps = collections.defaultdict(lambda: collections.defaultdict(list))
            for r in self.repo.history(self.ctx["history"]):
                camp = os.path.basename(r.get("campaign") or "")
                if DASHBOARD_CAMPAIGN not in camp or STOPPED_RE.search(camp) or not admitted.get(camp, True):
                    continue
                camps[prefill_key(r)][camp].append(r)
            idx = {}
            for k, by_camp in camps.items():
                idx[k] = sorted(((c, max((parse_time(r.get("timestamp")) for r in rows if parse_time(r.get("timestamp"))),
                                         default=None), rows) for c, rows in by_camp.items()),
                                key=lambda x: x[1] or datetime.datetime.min.replace(tzinfo=datetime.timezone.utc),
                                reverse=True)
            self.ctx["hist_cache"][key] = idx
        return self.ctx["hist_cache"][key]

    def earlier_prefill(self, k, sha, release, when, only=False, counted="", mine=()):
        """(campaign, prefill, release) of the newest earlier admitted sitting that measured this cell on this file: on the
        same release where one did, else (not with `only`) on another. One sitting can hold two releases of a row (beside=):
        a number is held against its own release's, and a release without one against the pinned row, never against the line
        of a third release. A second pass is never held against a first one (same-state-rule): `counted` is the pass that
        this sitting's rows count. mine: this sitting's rows, for a number of theirs is held only against one that was measured in the same
        way (same_way.py): what the bench itself changed since then is no fall of the engine. How much longer a prompt may be is judged where
        the two releases are laid side by side (TOKENS_APART). None: no such sitting."""
        now = point_of(mine) if mine else None
        alike = lambda rows: bool(rows) and not (now and same_way.changes(point_of(rows), now, "prefill_tps", but=(*same_way.NOTED, "prompt")))  # noqa: E731
        sitting = self.ctx["sitting_of"](self.raw, self.name)
        other = None
        for camp, t, hrows in self.prefill_index().get(k, []):
            if t is None or (when and t >= when) or self.ctx["sitting_of"](self.raw, camp) == sitting:
                continue
            same = lambda rows: [h for h in rows if self.repo.summary_sha(h, self.raw) == sha  # noqa: E731
                                 and (h.get("counted_pass") or "") == counted]
            own = same(h for h in hrows if (h.get("engine_version") or "") == release)
            value = arm_row(own)["prefill"] if alike(own) else None
            if value:
                return camp, value, release
            if only or other:
                continue
            rows = same(hrows)
            rows = [h for h in rows if not is_beside_capture(k[0], k[2], k[3], k[4], h.get("source"))] or rows
            line = arm_row(rows) if alike(rows) else None
            if line and line["prefill"]:
                other = (camp, line["prefill"], line["engine"])
        return other

    def check_cell_prefill(self, cell, items, when):
        """prefill-drop: a cell whose prefill (render_leaderboard.arm_row of this sitting's runs, read as
        the summary reads them: build_summary.device_row, as_csv_row) is more than PREFILL_DROP_PCT below the same
        cell's in an earlier admitted sitting of the committed summary (earlier_prefill): same device, arm, model
        id, model sha256, task, context, prompt version and counted pass,
        another set of runs. LiteRT-LM arms only (PREFILL_DROP_ARM_PREFIX), excluding the Mac and iPhone app runners.
        A record without model.sha256 and a cell without such a sitting (a new file, a first sitting, a new
        prompt version) are not compared. One fall per cell; check_release_prefill says which are findings."""
        groups = collections.defaultdict(list)
        for p, r, row in items:
            if not (r.get("runtime") or "").startswith(PREFILL_DROP_ARM_PREFIX):
                continue
            # The separate Mac NPU runner already supplied hashes before the app changed.
            platform = platform_of(r)
            if platform == "ios" or (platform == "mac" and r["runtime"] != "litert-lm-npu"):
                continue
            if row is not None:
                groups[(prefill_key(row), measured_files.model_sha256((r.get("model") or {}).get("sha256")))].append((p, r, row))
        for (k, sha), runs in groups.items():
            mine = arm_row([row for _, _, row in runs])["prefill"]
            if mine is None or not sha:
                continue
            release = runs[0][2]["engine_version"]
            prev = self.earlier_prefill(k, sha, release, when, counted=runs[0][2]["counted_pass"], mine=[row for _, _, row in runs])
            passes = (runs[0][1].get("conditions") or {}).get("launchPasses")
            last = passes[-1] if isinstance(passes, list) and passes else None
            if prev is None and k[0] == "windows" and isinstance(last, dict) and last.get("pass"):
                # The summary expands native launches. Match that pass on this release only.
                prev = self.earlier_prefill(k, sha, release, when, only=True, counted=str(last["pass"]),
                                            mine=[row for _, _, row in runs])
            self.ctx["prefill_seen"].append({"dir": self.name, "cell": cell, "device": k[1], "context": k[5],
                                             "sha": sha, "prefill": mine, "previous": prev})
            if prev is None:
                self.note(f"prefill: {cell} on {k[1]}, file {sha[:12]}: no earlier admitted sitting on this "
                          f"file, not compared")
                continue
            camp, value, before = prev
            builds = f"{release or 'a version not recorded'} now, {before or 'a version not recorded'} then"
            drop = (value - mine) / value * 100
            self.note(f"prefill: {cell} on {k[1]}, file {sha[:12]}: {mine:.1f} against {value:.1f} in {camp} "
                      f"({-drop:+.1f} %); {builds}")
            if drop > PREFILL_DROP_PCT:
                self.falls.append({
                    "cell": cell, "key": k, "sha": sha, "release": release, "before": before, "drop": drop, "when": when,
                    "newer": bool(release_of(release) and release_of(before) and release_of(release) > release_of(before)),
                    "items": [(p, r) for p, r, _ in runs], "records": sorted({os.path.relpath(p, self.path) for p, _, _ in runs}),
                    "what": f"{cell} on {k[1]}, context {k[5] or 'none'}, file {sha[:12]}: prefill {mine:.1f} tok/s, "
                            f"{drop:.1f} % below {value:.1f} in {camp}", "builds": builds})

    def check_release_prefill(self):
        """prefill-drop's findings: the sitting's falls less those that are a newer release's own (beside_older). Those are a
        note and stand in the result's release_slower, with what fell (measure: the prompt speed, or the time to the first
        token of a prompt too short for a speed), how far the older release stood below its own earlier number (older_drop) and
        whether that asks for another night (repeat). A release that reads less than half of the older one beside it
        (SLOWER_MAX_PCT) keeps every fall of that release and arm in the night a finding."""
        half = None
        for f in self.falls:
            why, seen = self.beside_older(f) if f["newer"] else ("", None)
            if seen:
                half = self.halved_in_the_night() if half is None else half
                where = half.get((f["key"][2], f["release"]))
                if where:
                    why = (f"a cell of this release and arm reads less than half of the older one ({where}): the build or the "
                           f"prompt comes before the release")
            if why is None:
                detail = f"{seen['head']}, seen in one run: {f['what']}; {seen['text']}"
                self.note(detail)
                self.release_slower.append({"cell": f["cell"], "records": f["records"], "detail": detail, "measure": seen["measure"],
                                            "older_drop": round(seen["low"], 1), "repeat": seen["low"] >= SLOWER_OLD_LOW_PCT})
                continue
            self.add("prefill-drop", f"{f['what']} (the cell's previous admitted sitting; line {PREFILL_DROP_PCT:g} %): {f['builds']}"
                                     + (f"; {f['release']} against {f['before']}: {why}" if why else ""), f["items"])

    def halved_in_the_night(self):
        """{(arm, release): the campaign} of the newer releases that read less than half of an older one beside them, in this dir
        or in another one of the same device that began less than changed.NEW_NIGHT hours before or after it, by day or by night;
        or that fell by more than half where no older one ran beside them."""
        out = {}
        sessions = self.ctx["sessions"](self.raw)
        mine = sessions.get(self.name) or {}
        at, near = began(mine), datetime.timedelta(hours=changed.NEW_NIGHT)
        others = [n for n, s in sorted(sessions.items()) if at and n != self.name and s.get("device_key") == mine.get("device_key")
                  and began(s) and abs(began(s) - at) < near]
        for name in [self.name, *others]:
            check = self
            if name != self.name:
                check = Check(os.path.join(self.raw, name), self.ctx)
                check.records = load_records(check.path)
                check.incomplete = run_flags.incomplete_records(sessions[name])
            for at, lines in check.releases().items():
                for tag, older in ((t, older_ones(lines, t)) for t in lines):
                    new = arm_row(lines[tag])["prefill"]
                    old = [v for v in (arm_row(lines[t])["prefill"] for t in older) if v]
                    if new and old and (1 - new / max(old)) * 100 > SLOWER_MAX_PCT:
                        out.setdefault((at[0][2], tag), name)
        for f in self.falls:
            if f["newer"] and f["drop"] > SLOWER_MAX_PCT and not older_ones(self.releases()[f["key"], f["sha"]], f["release"]):
                out.setdefault((f["key"][2], f["release"]), self.name)
        return out

    def beside_older(self, f):
        """(why, None) for a newer release's fall that nothing in the sitting shows to be its own; (None, what was seen: head, text,
        measure, low) for one that is (slower_in_turns). low: how far (%) the older release is below its own earlier number."""
        at, mine, runs = (f["key"], f["sha"]), f["release"], self.launches()
        lines = self.releases()[at]
        older = older_ones(lines, mine)
        if not older:
            return f"{f['before']} did not run beside it: nothing says whether the phone was well", None
        old = f["before"] if f["before"] in older else max(older, key=release_of)
        its, back = arm_row(lines[old])["prefill"], self.earlier_prefill(
            *at, old, f["when"], only=True, counted=lines[old][0]["counted_pass"], mine=lines[old])
        if not its or not back:
            return f"{old} beside it has no {'earlier number' if its else 'counted run'} that says how the phone was", None
        tokens = {tag: sorted({int(float(row["prompt_tokens"] or 0)) for row in lines[tag]}) for tag in (old, mine)}
        few, many = min(tokens[old] + tokens[mine]), max(tokens[old] + tokens[mine])
        if not few:
            return "a launch does not say how long its prompt was: nothing shows that the two read the same one", None
        if prompts_unlike(few, many):
            return (f"the prompt has {', '.join(map(str, tokens[mine]))} tokens in {mine} and {', '.join(map(str, tokens[old]))} in "
                    f"{old}: the prompt comes before the release"), None
        of = lambda run, tag: [row for row in run["rows"].get(at, ()) if row["engine_version"] == tag]  # noqa: E731
        if f["key"][2] in GPU_ACCELERATOR_ARMS:     # a build with another accelerator is no other release of the same thing
            ran = {tag: sorted({(run["record"].get("conditions") or {}).get("gpuAccelerator") or "not recorded"
                                for run in runs if of(run, tag)}) for tag in (old, mine)}
            if ran[old] != ran[mine] or len(ran[old]) > 1 or "not recorded" in ran[old]:
                return (f"the GPU accelerator is {', '.join(ran[mine])} in {mine} and {', '.join(ran[old])} in {old}: the build "
                        f"comes before the release"), None
        rounds, taken = [], set()
        for i, run in enumerate(runs):
            value = launch_prefill(of(run, mine))
            if not value:
                continue        # not this cell, or a launch that is in no number for another reason than firstEver
            j = next((j for j in (i - 1, i + 1) if 0 <= j < len(runs) and j not in taken and of(runs[j], old)
                      and runs[j]["phone"] == run["phone"]
                      and abs(runs[j]["at"] - run["at"]) <= datetime.timedelta(minutes=SLOWER_GAP_MINUTES)), None)
            taken.add(j)
            pair = [run] if j is None else [run, runs[j]]
            first = [row["ttft_ms"] for r, tag in zip(pair, (mine, old)) for row in of(r, tag)[:1]]
            rounds.append({"new": value, "old": None if j is None else launch_prefill(of(runs[j], old)), "first": j == i + 1,
                           "counted": arm_row(of(run, mine))["prefill"] is not None and not any(map(self.built_cache, pair)),
                           "out": "" if j is None else unlike_start(of(run, mine)[0], runs[j]["record"], run["record"]),
                           "later": float(first[0]) - float(first[1]) if len(first) == 2 and all(first) else None})
        change = (its / back[1] - 1) * 100
        low = -change
        why = slower_in_turns(rounds, low)
        if why:
            return why, None
        read = [r for r in rounds if not r["out"]]
        counted = [r for r in read if r["counted"]]
        span = lambda values: " to ".join(dict.fromkeys(f"{v:.0f}" for v in (min(values), max(values))))  # noqa: E731
        cache = len(read) - len(counted)
        each = (f"in each of {len(counted)} counted rounds" + left_out(rounds) if not cache else
                f"in each of {len(counted)} counted rounds, and in the {'one' if cache == 1 else cache} that built the engine's cache"
                + left_out(rounds))
        if many < prompt_clock.FEWEST_TOKENS:
            later = [r["later"] for r in counted]
            if None in later or min(later) <= FIRST_TOKEN_APART:
                return (f"{prompt_clock.TOO_FEW} ({many}), and its first token does not come more than {FIRST_TOKEN_APART} ms "
                        f"later in each round"), None
            seen = {"head": "new release, first token later", "measure": "first token",
                    "text": f"{prompt_clock.TOO_FEW} ({many}); its first token comes later in {mine} than in {old} beside it {each}, "
                            f"by {span(later)} ms"}
        else:
            below = span([(1 - r["new"] / r["old"]) * 100 for r in read])
            seen = {"head": "new release slower", "measure": "prompt speed",
                    "text": f"{mine} is slower than {old} beside it {each}, by {below} %"}
        seen["text"] += (f"; {old} itself reads {its:.1f}, {change:+.1f} % against its own {back[1]:.1f} in {back[0]}"
                         + (f". Against it: the phone was slower too, by that {low:.1f} %, so both numbers are low"
                            if low >= SLOWER_OLD_LOW_PCT else "") + ". One night so far, to be measured again")
        return None, dict(seen, low=low)

    def built_cache(self, run):
        """Did a launch build the engine's cache? By its record (firstEver, engineCache) or, where the record does not say it, by the
        engine's own log."""
        path, r = run["path"], run["record"]
        if lab_pairs.built_cache(r):
            return True
        _, log = resolve_raw_log(path, r, self.path, self.repo.top)
        return bool(log) and builds_weight_cache(r.get("runtime") or "", cache_text(log, self.texts) or "")

    def releases(self):
        """{(prefill_key, model sha256): {release: the cell's rows}} of the dir's launches."""
        out = collections.defaultdict(lambda: collections.defaultdict(list))
        for run in self.launches():
            for at, rows in run["rows"].items():
                for row in rows:
                    out[at][row["engine_version"]].append(row)
        return out

    def launches(self):
        """The dir's launches as each phone ran them: phone, at (its start), path and record (the raw one), rows
        ((prefill_key, model sha256) -> its rows as the summary reads them). A launch = the records of one start time and one
        cell; a phone = a DDP unit's execution (one unit's stay in the session), else the serial's hash."""
        if self._launches is None:
            runs = {}
            for p, r, row in self.measurements(self.name):
                if os.path.relpath(p, self.path) in self.incomplete:
                    continue
                at = parse_time(r.get("timestamp")) if r is not None else None
                if at is None:
                    continue
                phone = (((r.get("conditions") or {}).get("ddp") or {}).get("executionId")
                         or (r.get("device") or {}).get("serialSha256") or "")
                run = runs.setdefault((phone, at, cell_of(r)), {
                    "phone": phone, "at": at, "path": p, "record": r, "rows": collections.defaultdict(list)})
                run["rows"][(prefill_key(row), (r.get("model") or {}).get("sha256"))].append(row)
            self._launches = [runs[key] for key in sorted(runs)]
        return self._launches

    def bundles_of(self, name):
        """{Core AI model id: hashes} of a dir's session_provenance.txt; {} without the file or without such a line."""
        key = ("bundles", self.raw, name)
        if key not in self.ctx["hist_cache"]:
            try:
                with open(os.path.join(self.raw, name, "session_provenance.txt"), encoding="utf-8", errors="replace") as fh:
                    self.ctx["hist_cache"][key] = sitting_facts.bundles(fh.read())
            except OSError:
                self.ctx["hist_cache"][key] = {}
        return self.ctx["hist_cache"][key]

    def bundles_before(self):
        """[(dir, its bundles)] of the admitted sittings of this device that started before this one, newest first; the other dir of
        this sitting is not one of them. An export is compiled for one chip: a phone's folder never holds a Mac's. Nothing is read for a
        sitting without a Core AI bundle."""
        if not self.bundles_of(self.name):
            return []
        sessions, admitted, sitting = self.ctx["sessions"](self.raw), self.ctx["admission"](self.raw), self.ctx["sitting_of"]
        begun, device = ((self.session or {}).get(k) or "" for k in ("started", "device_key"))
        before = sorted(((s.get("started") or "", n) for n, s in sessions.items() if admitted[n] and (s.get("started") or "") < begun
                         and (s.get("device_key") or "") == device and sitting(self.raw, n) != sitting(self.raw, self.name)), reverse=True)
        return [(n, found) for _, n in before if (found := self.bundles_of(n))]

    def check_cell_moved(self, cell, items, when):
        """cell-moved: a Mac or iPhone cell whose reply speed, prompt speed or time to the first token is more than
        sitting_facts.MOVED times off its last admitted sitting on the same build, up or down, while both were measured in the same way
        (sitting_facts.moved_alike). Every arm.
        A mark where the iPhone was hot the last time, is cool now, and the number is the faster one (by_heat).
        Its records name no sha256 of a LiteRT-LM, llama.cpp, MLX or Core AI file, so the file is the one of that name."""
        groups = collections.defaultdict(list)
        for p, r, row in items:
            groups[prefill_key(row), row["engine_version"]].append((p, r, row))
        sitting = self.ctx["sitting_of"](self.raw, self.name)
        for (key, engine), runs in groups.items():
            mine = [row for _, _, row in runs]
            earlier = [same for camp, t, hrows in self.prefill_index().get(key, [])
                       if t is not None and not (when and t >= when) and self.ctx["sitting_of"](self.raw, camp) != sitting
                       and (same := [h for h in hrows if h["engine_version"] == engine])]
            before = next(filter(is_full_and_counted, earlier), earlier[0] if earlier else None)
            if before is None:
                self.note(f"cell-moved: {cell}: no earlier admitted sitting on this build, not compared")
                continue
            for what, value, old, update in sitting_facts.moved_alike(key[0], key[4], mine, before):
                heat = key[0] == "ios" and sitting_facts.by_heat(what, value, old, mine, before)
                detail = (f"{cell} on {key[1]}: {what} {value:.1f}, {value / old:.2f} times the {old:.1f} of "
                          f"{os.path.basename(before[0]['campaign'])}, the cell's last sitting on this build"
                          + (", where the phone was hot" if heat else "") + (update and f"; {update}"))
                if heat:
                    self.mark("cell-moved", detail)
                else:
                    self.add("cell-moved", detail, [(p, r) for p, r, _ in runs])

    def check_phone_moved(self, cell, items, when):
        """cell-moved on an Android phone, every arm: a mark, never a finding. How far a number moves there from one night to the
        next by itself depends on the phone, the processor, the runtime and the prompt, so the line is the place's own
        (changed.place_limit; at least MOVED times and at most the loss of a third, sitting_facts.phone_moved), and both sides are read as it was
        counted (count_moves.py): the same build of the engine and of the runner, the same file by its content, every recorded
        setting, changed.MIN_RUNS counted runs or more a side, and no run of one among those of the other. Held against the newest
        earlier admitted sitting measured so; a cell without one is not compared, and a note says so. Up counts as down does. The
        short chat's prompt speed is left out, as in sitting_facts.moved."""
        records = self.ctx["hist_cache"].setdefault(("records", self.raw), count_moves.Records(os.path.dirname(os.path.dirname(self.raw))))
        groups = collections.defaultdict(list)
        for p, r, row in items:
            records.files[row["source"]] = r
            groups[count_moves.cell(row)].append(row)
        for key, mine in groups.items():
            mark_first_ever_launches(mine)
            try:
                now, before, camp = count_moves.side(mine), None, None
                for camp, same in self.alike_before(key, mine, when, records):
                    before = count_moves.side(same)
                    if changed.tells(before["decode"], before["decode"]):
                        break
                    before = None
            except Exception as e:      # whatever a stored record holds: a mark never stops a post
                self.note(f"cell-moved: {cell}: not compared ({type(e).__name__}: {e})")
                continue
            if before is None:
                self.note(f"cell-moved: {cell}: no earlier admitted sitting measured the same way on this build, not compared")
                continue
            plat, device, arm, *_ = key
            for speed, what in (("decode", "reply speed"), ("prefill", "prompt speed")):
                old, new = before[speed], now[speed]
                if speed == "prefill" and mine[0]["task"] == "short-chat" or not changed.apart(old, new):
                    continue
                where = device, changed.processor(plat, arm), changed.runtime(arm), mine[0]["task"], speed
                pct = changed.percent(old, new)
                limit = changed.place_limit(*where)
                if abs(pct) > changed.least(sitting_facts.phone_moved(limit), pct):
                    own = changed.least(limit, pct)
                    self.mark("cell-moved", f"{cell} on {device}: {what} {new['median']:.1f}, {new['median'] / old['median']:.2f} times the "
                                            f"{old['median']:.1f} of {camp}, the cell's last sitting on this build; "
                              + (f"by itself it moves by up to {own:.0f} % there" if changed.known(*where) else
                                 f"how far it moves by itself there is not counted yet, up to {own:.0f} % on other devices")
                              + (", but a third less, or half as much again, is named in any case" if limit > sitting_facts.PHONE_MOVED else ""))

    def alike_before(self, key, mine, when, records):
        """(campaign, rows) of the earlier admitted sittings that measured the configuration `key` (count_moves.cell) with the file and
        the settings of the rows `mine`, newest first. One whose records are not in this checkout is passed over."""
        sitting, asked = self.ctx["sitting_of"](self.raw, self.name), count_moves.alike(mine, records)
        for camp, t, rows in self.prefill_index().get(prefill_key(mine[0]), []):
            if t is None or when and t >= when or self.ctx["sitting_of"](self.raw, camp) == sitting:
                continue
            same = [h for h in rows if count_moves.cell(h) == key and (h.get("counted_pass") or "") == (mine[0].get("counted_pass") or "")]
            try:
                if same and count_moves.alike(same, records) == asked:
                    yield camp, same
            except Exception:       # a record that is not here, or is none
                continue

    def check_fell(self, recs, when):
        """reply-fell: an Android launch whose reply ran at a small share of what the same file does on
        the same phone (cell_gate.fell: its two bars and what it compares), against this dir's other
        launches and every earlier one of the committed summary; no --history to remember, and nothing
        the runner's gate has to do (GATE_RETRY=0). Only like is compared: the same engine version, since
        a slower release is a drop for the regression watch and no fall, the same program
        (render_leaderboard.program) and the same content of the file.
        Only llama.cpp on the CPU is also held against the file's other tasks: it is where a whole row fell
        with nothing but the short chat to show it, while another engine may be slow after a long input by
        itself, in every launch and with free clocks. A mark, never a removal: the run stays in its number,
        reply_fell.json names it, so the summary flags it (reply-fell-<percent>, run_flags.TABLE) and no
        order is read from the row; a note says so and asks for another launch. No finding: it holds no
        sitting. A row that fell whole with nothing earlier and no other task is not seen."""
        def usable(row):
            return (row.get("platform") == "android" and float(row.get("decode_tps") or 0) > 0
                    and not run_flags.left_out(row) and not (row.get("text_check") or "").startswith("FAIL")
                    and str(row.get("first_ever")).lower() != "true")

        def file_of(row):
            return (*(row.get(k) or "" for k in ("device", "runtime", "model_id", "model_file", "engine_version")), program(row))

        def content_of(row):
            """The sha256 of the row's model file; from its record where the summary is older than the column."""
            return self.repo.summary_sha(row, self.raw) or ""

        def task_of(row):
            return row.get("task"), str(row.get("context_tokens") or ""), str(row.get("cold_run")).lower()
        own = [(r, row) for _, r, row in recs if usable(row)]
        files, begin = {file_of(row) for _, row in own}, when or datetime.datetime.max.replace(tzinfo=datetime.timezone.utc)
        admitted = self.ctx["admission"](self.raw) if own else {}
        past = [h for h in (self.repo.history(self.ctx["history"]) if own else []) if file_of(h) in files and usable(h)
                and os.path.basename(h.get("campaign") or "") != self.name
                and admitted.get(os.path.basename(h.get("campaign") or ""), True)
                and (parse_time(h.get("timestamp")) or begin) < begin]
        runs, content = {}, {id(o): content_of(o) for o in [o for _, o in own] + past}
        for r, row in own:
            speeds = collections.defaultdict(list)
            for o in [o for _, o in own if o is not row] + past:
                if (file_of(o) == file_of(row) and content[id(o)] == content[id(row)]
                        and task_of(o)[2] == task_of(row)[2]):
                    speeds[task_of(o)].append(float(o["decode_tps"]))
            same = speeds.pop(task_of(row), [])
            reply = float(row["decode_tps"])
            share = fell(reply, same, speeds.values() if row["runtime"] == "llama.cpp" else ())
            if share is not None:
                runs[str(r.get("id"))] = round(share * 100)
                self.fell.append({"cell": cell_of(r), "device": row["device"], "id": r.get("id"),
                                  "timestamp": r.get("timestamp"), "reply_tps": reply, "percent": round(share * 100),
                                  "against": "the same task" if share == fell(reply, same) else "another task",
                                  "again": "on a cool phone, the next night"})
        for x in self.fell:
            self.note(f"reply fell: {x['cell']} on {x['device']}, {x['timestamp']}: {x['reply_tps']:g} tok/s, {x['percent']} % "
                      f"of what this file and engine do on this phone in {x['against']}; the run counts, marked, and no order "
                      f"is read from the row; measure it again {x['again']}")
        self.write_fell(runs)

    def write_fell(self, runs):
        """reply_fell.json, when its runs changed; the file goes when none fell; never under --no-text-screen."""
        path = os.path.join(self.path, REPLY_FELL)
        try:
            with open(path, encoding="utf-8") as fh:
                old = json.load(fh).get("runs")
        except (OSError, ValueError, AttributeError):
            old = None
        if not self.ctx["write_screen"] or (old or {}) == runs:
            return
        if not runs:
            os.remove(path)
            return
        with open(path + ".tmp", "w", encoding="utf-8") as fh:
            fh.write(json.dumps({"schema": "reply-fell.v1", "written_by": f"scripts/session_check.py {self.ctx['version']}",
                                 "about": "record id -> the reply's percentage of what the same file does on the same phone "
                                          "(cell_gate.fell); the runs count, marked", "runs": runs}, indent=1) + "\n")
        os.replace(path + ".tmp", path)

    def note_llama_builds(self, asked, pins):
        """One note for each older llama.cpp build the phone's list names outside its beside rows."""
        pin = (pins.get("android_pins") or {}).get("llama.cpp") or ""
        pinned = re.fullmatch(r"b([0-9]+)", pin)
        if not pinned:
            return
        builds = [c["opts"].get("engine-build", "") for c in asked
                  if c["platform"] == "android" and c["runtime"] == "llama.cpp" and not c.get("base_arm")]
        for build in sorted(set(builds)):
            number = re.match(r"b([0-9]+)(?:-|$)", build)
            if number and int(number[1]) < int(pinned[1]):
                self.note(f"llama.cpp build: names {build}, the pin is {pin}")

    def check_pin_drift(self, stamps, pins, lock, where, day):
        """pin-drift: a LiteRT-LM arm's records stamp an older release than the newest one a
        platform's pin names on the sitting's day (newest_litert): on the page that cell would read
        as the device's speed (environment.lock.json arms.litert-lm.android.note: the Galaxy S26
        protocol cell read 25.9 tok/s decode on v0.16.0 and 44-47 on 0.18-era builds, same phone and
        file). One finding per platform and arm; a stamp that is no release tag is a note. An older
        release a cells row names (beside=) is a row of its own, on the page under its release only."""
        for (plat, rt), c in sorted(stamps.items()):
            engine = next((e for e in DRIFT_ENGINES if rt == e or rt.startswith(e + "-")), None)
            newest = newest_pin(engine, pins, lock, day) if engine else None
            old = {v: n for v, n in c.items() if newest and (release_number(v) or newest[0]) < newest[0]}
            if old:
                self.note(f"pin-drift: {plat} {rt} stamps {', '.join(f'{v} x{n}' for v, n in sorted(old.items()))}: older "
                          f"than {newest[1]}, the newest {engine} release a platform's pin names on {day or 'the day of the runs'} "
                          f"({newest[2]}). A note only: this platform may have no newer release to run")
        arms = [(plat, rt, c) for (plat, rt), c in sorted(stamps.items()) if plain_arm(rt) in LITERT_RUNTIMES
                and not registry_pin(plat, rt, pins, lock, day)[1].startswith("side build")]
        if not arms:
            return
        best, tag, sources, notes = newest_litert(pins, lock, day)
        for text in notes:
            self.note(text)
        if best is None:
            self.note(f"pin-drift: the registry ({where}) names no LiteRT-LM release; not compared")
            return
        for plat, rt, c in arms:
            loose = sorted(v for v in c if release_of(v) is None)
            if loose:
                self.note(f"pin-drift: {plat} {rt} stamps {', '.join(loose)}: not a release tag, not "
                          f"compared")
            if any(release_of(v) is not None and release_of(v) < best for v in c):
                have = ", ".join(f"{v} x{n}" for v, n in c.most_common())
                self.add("pin-drift", f"{plat} {rt}: stamps {have}; the newest LiteRT-LM release a "
                                      f"platform's pin names on {day or 'the sitting day'}: {tag} "
                                      f"({'; '.join(sources)}; registry at {where}): an older "
                                      f"release's cell is no number of the page")

    def check_cell_conditions(self, cell, items):
        """Note missing conditions for a later comparison. They do not invalidate the measurement."""
        for new in (True, False):
            lacks = [words for _, r in items if record_conditions.new_form(r) == new and (words := record_conditions.missing(r))]
            if not lacks:
                continue
            words = "; ".join(dict.fromkeys(word for words in lacks for word in words))
            said = f"{cell}: {len(lacks)} of {len(items)} records do not say {words}"
            suffix = "" if new else ": an older form of the runner wrote them"
            self.note(f"conditions: {said}{suffix}")
        if bare := sum(map(record_conditions.no_hash, (r for _, r in items))):
            self.note(f"conditions: {cell}: {bare} of {len(items)} records name no model file: {record_conditions.NO_HASH}")

    def check_cell_protocol(self, cell, items, rt, task):
        """protocol-off: a LiteRT-LM headline cell off the protocol (methodology/
        protocol-gemma4.md "The spec"): every run's context 2048 (the summary's context_tokens:
        build_summary.context_tokens_of), and the protocol cell's runs 1024 prompt and 256 generated
        tokens. One finding per cell; a run without a context is off. Other arms (MLX sizes its KV
        as it goes, llama-bench sets its own), short-chat and the context ladder are not read. A
        declared context ladder of the protocol (a model id ending in _ctx<N>, 2026-10-23: one id per
        allocation, matrices/ctx-ladder-*.cells) reads its context axis as N, its prompt and decode
        axes as any protocol cell's."""
        if rt not in LITERT_RUNTIMES or task not in (PROTOCOL_CELL, HEADLINE_TEXT_TASK):
            return
        items = self.without_crashed(items)
        want = {"context": PROTOCOL_CONTEXT}
        ladder = DECLARED_LADDER_RE.search(((items[0][1] if items else {}).get("model") or {}).get("id") or "")
        if ladder:
            want["context"] = int(ladder.group(1))
            self.note(f"protocol-off: {cell}: declared context ladder (model id _ctx{ladder.group(1)}): the "
                      f"context axis read as {ladder.group(1)}")
        if task == PROTOCOL_CELL:
            want.update(prompt=PROTOCOL_PREFILL, generated=PROTOCOL_DECODE)
        off = collections.defaultdict(collections.Counter)
        runs_off = 0
        for _, r in items:
            m, c = r.get("metrics") or {}, r.get("conditions") or {}
            raw_ctx = m.get("contextTokensConfigured")
            raw_ctx = c.get("contextTokens") if raw_ctx in (None, "") else raw_ctx
            got = {"context": (as_count(context_tokens_of(r, m)), raw_ctx),
                   "prompt": (as_count(m.get("promptTokenCount")), m.get("promptTokenCount")),
                   "generated": (as_count(m.get("generatedTokenCount")), m.get("generatedTokenCount"))}
            miss = False
            for axis, value in want.items():
                n, raw = got[axis]
                if n != value:
                    off[axis][str(n if n is not None else (raw if raw not in (None, "") else "none"))] += 1
                    miss = True
            runs_off += miss
        if runs_off:
            spec = ", ".join(f"{axis} {value}" for axis, value in want.items())
            found = "; ".join(f"{axis} " + ", ".join(f"{v} x{n}" for v, n in sorted(off[axis].items()))
                              for axis in want if axis in off)
            self.add("protocol-off", f"{cell}: {runs_off} of {len(items)} runs off the protocol "
                                     f"({spec}): {found}", items)

    def history_index(self):
        """(platform, engine, runtime, model, task, model_file, prompt_version) -> [(prompt tokens, campaign
        dir name)] over the committed summary's admitted rows whose text check did not fail and whose flags do
        not end the run (model_file and prompt_version '' where the record names none)."""
        key = id(self.repo)
        if key not in self.ctx["hist_cache"]:
            admitted = self.ctx["admission"](self.raw)
            idx = collections.defaultdict(list)
            for r in self.repo.history(self.ctx["history"]):
                camp = os.path.basename(r.get("campaign") or "")
                if not r.get("prompt_tokens") or not admitted.get(camp, True):
                    continue
                if (r.get("text_check") or "").startswith("FAIL") or run_flags.left_out(r):
                    continue
                try:
                    pt = int(float(r["prompt_tokens"]))
                except ValueError:
                    continue
                idx[(r.get("platform"), r.get("engine_version") or "", r.get("runtime"),
                     r.get("model_id"), r.get("task"), r.get("model_file") or "",
                     r.get("prompt_version") or "")].append((pt, camp, parse_time(r.get("timestamp"))))
            self.ctx["hist_cache"][key] = idx
        return self.ctx["hist_cache"][key]

    def note_replies(self, recs):
        """What the stored replies say of the runs (stored_reply.flags), one note a flag. The tables follow it by themselves
        (no speed, or the words beside it), so it is listed, never a verdict."""
        cells, runs = collections.defaultdict(collections.Counter), collections.Counter()
        for p, r in recs:
            runs[cell_of(r)] += 1
            for flag in stored_reply.flags(p, r, lambda q: cache_text(q, self.texts)):
                cells[flag][cell_of(r)] += 1
        for flag, found in sorted(cells.items()):
            left = ("counted only if every engine repeats a word on this prompt (at least two engines)" if flag == run_flags.ONE_WORD else
                    "kept out of every number" if not run_flags.counts(flag) else
                    "counted" if flag == stored_reply.NOT_WHOLE or flag in run_flags.LANGUAGE else "counted, in no order")
            self.note(f"replies: {flag}, {left}: " + "; ".join(f"{cell} {n} of {runs[cell]} runs" for cell, n in sorted(found.items())))

    def note_caps(self, recs):
        """cpu-cap-rule and run-ended-rule are the renderer's (arm_row pools or drops each run); listed, never a
        verdict."""
        ended = collections.Counter(flag for _, r in recs for flag in run_flags.flags_of(r)
                                    if run_flags.lookup(flag)[0] == run_flags.ENDS
                                    and run_flags.lookup(flag)[1] != run_flags.TEXT)
        if ended:
            self.note("runs that ended badly, kept out of every number by arm_row: "
                      + ", ".join(f"{flag} x{n}" for flag, n in sorted(ended.items())))
        past, within = 0, 0
        for _, r in recs:
            flags = (r.get("conditions") or {}).get("protocolFlags") or []
            if "cpu-capped" not in flags:
                continue
            if shallow_cap({"runtime": r.get("runtime"), "platform": platform_of(r), "task": r.get("task"),
                            "engine_version": r.get("engineVersion"),
                            "cpu_capped": "true", "cpu_cap_drop_pct": cpu_cap_drop_of(r)}):
                within += 1
            else:
                past += 1
        if past or within:
            self.note(f"cpu-capped runs: {past} past the {CPU_CAP_MAX_DROP_PCT} % line (pool into no "
                      f"number), {within} counted (◇)")
        first = sum(1 for _, r in recs if (r.get("metrics") or {}).get("firstEver"))
        if first:
            self.note(f"firstEver (cache-build) runs: {first}, kept out of every number by arm_row")

    # ------------------------------------------------------------ ledger, allow-list, verdict
    def find_ledger(self):
        rows = self.repo.ledger(self.ctx["ledger"])
        camp = f"results/raw/{self.name}"
        for r in rows:
            if r.get("campaign") == camp:
                return r
        s = self.session or {}
        start = parse_time(s.get("started"))
        for r in rows:
            if r.get("device") == "linux-cpu" and (r.get("verdict") == "NOTHING" or r.get("reason", "").startswith("nothing due:")):
                continue
            a, b = parse_time(r.get("started")), parse_time(r.get("ended"))
            if start and a and b and r.get("device") == s.get("device_key") \
                    and a - datetime.timedelta(minutes=1) <= start <= b:
                return r
        return None

    def apply_allow_list(self):
        for f in self.findings:
            e = allowed(f, self.name, self.ctx["allow"])
            f["allowed_by"] = {"commit": e["commit"], "reason": e["reason"], "line": e["line"]} if e else None

    def verdict(self):
        live = [f for f in self.findings if not f["allowed_by"]]
        if any(f["severity"] == "FAIL" for f in live):
            return "FAIL"
        return "HOLD" if live else "PASS"

    def result(self):
        led = self.ledger_row
        return {
            "dir": self.path, "name": self.name, "kind": self.kind, "verdict": self.verdict(),
            "findings": self.findings, "marks": self.marks, "notes": self.notes, "samples": self.samples,
            "unknown_flags": self.unknown_flags, "cpu_part_unread": self.cpu_part_unread,
            "files": {"tracked": self.counts.get("tracked", 0), "untracked": self.counts.get("untracked", 0),
                      "ignored": self.counts.get("ignored", 0)},
            "records": len([1 for _, r in self.records if r is not None]),
            "ledger": ({k: led.get(k) for k in ("started", "device", "campaign", "verdict", "reason",
                                                 "exit", "minutes", "attempt")} if led else None),
            # text_screen.json: what this run did with it (written / rewritten / unchanged / would
            # write / would rewrite / removed / would remove / not written (why)), its cells, its
            # text-fail cells; None for a dir with no cell to screen and no file
            "text_screen": self.screen_result,
            # a newer release that is slower than the one beside it (check_release_prefill): notes, never a finding
            "release_slower": self.release_slower,
            "fell": self.fell,          # the launches whose reply fell, each asking for another (check_fell)
        }


# ---------------------------------------------------------------- context shared by the dirs

def make_context(args, names):
    sessions_cache, admission_cache, sitting_cache = {}, {}, {}

    def sessions(raw):
        """name -> SESSION.json (dashboard-job-session.v1) of every campaign dir beside these."""
        if raw not in sessions_cache:
            out = {}
            for f in glob.glob(os.path.join(raw, "*", "SESSION.json")):
                s = read_session(os.path.dirname(f))
                if s is not None:
                    out[os.path.basename(os.path.dirname(f))] = s
            sessions_cache[raw] = out
        return sessions_cache[raw]

    def admission(raw):
        if raw not in admission_cache:
            admission_cache[raw] = {n: bool(s.get("admitted", True)) for n, s in sessions(raw).items()}
        return admission_cache[raw]

    def sitting_of(raw, name):
        """A sitting = an anchor phase and the payloads that name it (one id for both)."""
        if raw not in sitting_cache:
            m = {}
            for n, s in sessions(raw).items():
                a = os.path.basename(s.get("anchor_phase") or "")
                if a:
                    m[n] = a
            sitting_cache[raw] = m
        return sitting_cache[raw].get(name, name)

    # the commit that made run_cell.py hash the phone's copy (f41b3661, 2026-10-15 03:08 JST); a
    # shallow clone without it skips the model-sha-source rule
    rc, out = run(["git", "-C", ROOT, "log", "--format=%cI", "-S", "modelShaSource", "--",
                   "android/bench/run_cell.py"])
    sha_fix = parse_time(out.split()[-1]) if out.split() else None
    user = args.user if args.user is not None else getpass.getuser()
    return {"repos": {}, "not_here": {x.split("=")[0]: int(x.split("=")[1]) for x in getattr(args, "not_here", ())}, "allow": load_allow_list(args.allow_list), "history": args.history,
            "ledger": args.ledger, "job_logs": args.job_logs, "names": names,
            "sessions": sessions, "admission": admission, "sitting_of": sitting_of,
            "hist_cache": {}, "dir_rows": {}, "screens": {}, "prefill_seen": [], "sha_fix": sha_fix, "user": user if user not in ("", "USER") else None,
            "write_screen": args.text_screen, "version": checker_version()}


# ---------------------------------------------------------------- output

def ledger_text(led):
    if not led:
        return "—"
    return f"{led['started']} {led['device']} {led['verdict']} ({short(led['reason'], 40)}) exit {led['exit']}"


def screen_text(ts):
    """One line: what a run did with a dir's text_screen.json, its cells and text-fail cells."""
    fails = ", ".join(f"{x['cell']} {x['runs_off']}/{x['runs']}" for x in ts["text_fail"])
    return (f"text screen: {ts['state']} {ts['file']} ({ts['cells']} cells, {len(ts['text_fail'])} text-fail"
            + (f": {fails}" if fails else "") + ")")


def render_markdown(results):
    L = ["| dir | kind | verdict | reasons (rule ids) | tracked / untracked | ledger | to read |",
         "|---|---|---|---|---|---|---|"]
    for r in results:
        live = sorted({f["rule"] for f in r["findings"] if not f["allowed_by"]})
        allowed_rules = sorted({f["rule"] for f in r["findings"] if f["allowed_by"]})
        reasons = ", ".join(live) or "—"
        if allowed_rules:
            reasons += f" (allowed: {', '.join(allowed_rules)})"
        n_read = sum(1 for s in r["samples"] if s["source"] != "-")
        L.append(f"| `{r['name']}` | {r['kind']} | **{r['verdict']}** | {reasons} | "
                 f"{r['files']['tracked']} / {r['files']['untracked']} | {ledger_text(r['ledger'])} | "
                 f"{n_read} |")
    total = collections.Counter(r["verdict"] for r in results)
    L += ["", f"PASS {total['PASS']}, HOLD {total['HOLD']}, FAIL {total['FAIL']} of {len(results)} dirs.", ""]
    L += ["## Findings", ""]
    for r in results:
        if not r["findings"] and not r["marks"]:
            continue
        L.append(f"- `{r['name']}` — {r['verdict']}")
        L += [f"  - mark `{m['rule']}`: {m['detail']}" for m in r["marks"]]
        for f in r["findings"]:
            tail = f" — allowed by {f['allowed_by']['commit']} ({f['allowed_by']['reason']})" if f["allowed_by"] else ""
            L.append(f"  - {f['severity']} `{f['rule']}`: {f['detail']}{tail}")
    slower = [(r["name"], x["detail"]) for r in results for x in r.get("release_slower") or ()]
    if slower:
        L += ["", "## A new release that is slower", "", "No verdict reads these; seen in one run so far.", ""]
        L += [f"- `{name}` — {detail}" for name, detail in slower]
    screened = [r for r in results if r.get("text_screen")]
    if screened:
        L += ["", "## Text screen", "",
              f"`{TEXT_SCREEN}` per dir: the reply proxies' verdict per run of its Mac / iPhone text cells "
              "(results/summary reads it into text_check; a cell whose runs all fail shows text-fail on the page).", ""]
        for r in screened:
            ts = r["text_screen"]
            L.append(f"- `{r['name']}` — {ts['state']}: {ts['cells']} cells, {len(ts['text_fail'])} text-fail")
            for x in ts["text_fail"]:
                L.append(f"  - text-fail {x['cell']}: {', '.join(x['rules'])} ({x['runs_off']} of {x['runs']} runs)")
    L += ["", "## A person reads one reply per cell", "",
          "No verdict reads these: the proxies above screen them, a person reads them.", ""]
    for r in results:
        rows = [s for s in r["samples"] if s["source"] != "-"]
        if not rows:
            continue
        L.append(f"- `{r['name']}`")
        for s in rows:
            L.append(f"  - {s['cell']} ({s['source']}): {s['text']}")
    return "\n".join(L) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("dirs", nargs="+", help="campaign dirs (results/raw/<campaign>)")
    ap.add_argument("--json", help="write every finding, note and sample here")
    ap.add_argument("--markdown", help="write the table, the findings and the samples here")
    ap.add_argument("--allow-list", default=ALLOW_LIST)
    ap.add_argument("--history", help="a device-runs.csv to read prompt-token history from "
                                      "(default: the committed results/summary of the dirs' repo)")
    ap.add_argument("--ledger", help="the job ledger (default: <repo>/logs/dashboard-job/ledger.tsv)")
    ap.add_argument("--job-logs", help="the job's log dir (default: <repo>/logs/dashboard-job)")
    ap.add_argument("--user", help="the account name to look for in paths (default: this account)")
    ap.add_argument("--text-screen", action=argparse.BooleanOptionalAction, default=True,
                    help="write text_screen.json in each job dir with Mac / iPhone text cells the runner did "
                         "not check (default); --no-text-screen writes nothing and judges the dirs as if it "
                         "were written (a dry run, a check of dirs that are not this checkout's to change)")
    ap.add_argument("--not-here", action="append", default=[], metavar="DIR=N",
                    help=f"N in the place of that dir's {held_rows.NOT_HERE} in SESSION.json (the post step, which still has the rows)")
    ap.add_argument("-q", "--quiet", action="store_true", help="one line per dir, no findings")
    args = ap.parse_args(argv)
    if not all(re.fullmatch(r"[^=]+=\d+", x) for x in args.not_here):
        ap.error("--not-here takes DIR=N")
    missing = [d for d in args.dirs if not os.path.isdir(d)]
    if missing:
        ap.error("not a directory: " + ", ".join(missing))
    try:
        ctx = make_context(args, {os.path.basename(os.path.abspath(d.rstrip("/"))) for d in args.dirs})
    except ValueError as e:
        ap.error(str(e))
    results = [Check(d, ctx).run().result() for d in args.dirs]
    for r in results:
        live = [f for f in r["findings"] if not f["allowed_by"]]
        print(f"{r['verdict']:4}  {r['name']}  ({r['kind']})"
              + (f"  {', '.join(sorted({f['rule'] for f in live}))}" if live else ""))
        if not args.quiet:
            for f in r["findings"]:
                tail = f"  [allowed: {f['allowed_by']['commit']}]" if f["allowed_by"] else ""
                print(f"        {f['severity']} {f['rule']}: {f['detail']}{tail}")
            for m in r["marks"]:
                print(f"        mark {m['rule']}: {m['detail']}")
        for x in r["release_slower"]:
            print("        " + x["detail"])
        if r["text_screen"]:
            print("        " + screen_text(r["text_screen"]))
        for note in r["notes"]:
            if note.startswith("reply fell: "):
                print("        " + note)
    total = collections.Counter(r["verdict"] for r in results)
    print(f"PASS {total['PASS']}  HOLD {total['HOLD']}  FAIL {total['FAIL']}  of {len(results)}")
    if args.json:
        with open(args.json, "w") as fh:
            json.dump({"checked_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
                       "allow_list": args.allow_list, "dirs": results,
                       "summary": dict(total)}, fh, indent=1, default=str)
    if args.markdown:
        with open(args.markdown, "w") as fh:
            fh.write(render_markdown(results))
    return 0 if total["PASS"] == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())

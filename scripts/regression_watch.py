#!/usr/bin/env python3
"""regression_watch — lower numbers on the dashboard, what ./bench digest says of them, and what is measured again.

  python3 scripts/regression_watch.py [--root DIR] [--summary CSV] [--definitions JSON]
                                      [--compare regression.json] [--json OUT] [--markdown OUT]
                                      [--device KEY]
  python3 scripts/regression_watch.py --compare <page folder>/dist/regression.json
  python3 scripts/regression_watch.py --root <tree> --respond <campaign dir>... --state-dir logs/dashboard-job

Design: docs/dashboard-autopilot-v1.md section 8 (stage 3a of the autopilot). The dashboard's
series definitions are recorded in ops/autopilot/regression-watch.json. Per LiteRT-LM cell
of the page's devices x models x workloads (the cells files'
definitions; a cell excluded on its device has no series), one point per sitting (campaign) of
the admitted weekly rows (SESSION.json, campaign names holding 'dashboard', a lab unit's stand-in
rows out): render_leaderboard.arm_row of that campaign's rows alone, read by
render_dashboard.headline_regime. One point a day (render_leaderboard.latest_session over the
day's rows). Per metric, a shown point with a value against the nearest earlier shown point with
a value that was measured in the same way (same_way.changes: the text, the harness stamp, the counted pass, the settings, the
release's file; what changed stands in way_changed),
using diff_pct. The prompt version (the summary's prompt_version: the 1K
task's tail changed under its id on 2026-10-19) cuts a series as the regime does: the first point of
a new version is compared with none (prompt_changed, "prompt <old> -> <new>: not compared"), so a
changed task text never reads as a regression or queues a retake. A drop between two model files
(the sha256 in the records of both) is listed as "file" and does neither as well. The harness stamp (the summary's
harness_stamp; on the Apple LiteRT-LM rows since 2026-11-10 its suffix says where a run stops at its
output budget and that the channel KV filter is off) cuts a series the same way (harness_changed,
"harness <old> -> <new>: not compared"): a changed measurement contract is not the engine's change.
A point is compared only with an earlier one that ran the same model file, by its sha256 where both have one, else by its name (the
summary's model_sha256 and model_file; a file published anew under its name is named as another one): the
table of followed models runs another file of the same repo and task between two weekly sittings, and a fall read
against that slower file looked like a rise and queued nothing. A point that names no file is compared as before.
Nor is a point compared with an earlier one of a newer release: after a pin went back, the old release meets its own last point.

Two rules, for two purposes. regression_rule (below) finds the drops: it says which points the page marks red and
which numbers are measured again. What a person reads about a drop is said by ./bench digest over the same records
(scripts/history_page/drops.py): "slower", "lower" or "more memory" only where the digest says it, else "not decided
yet", "no change", "not compared" or "no verdict", with the reason.

regression_rule classifies each drop past 5%. Red requires a different engine label or known
artifact set and a drop greater than ordinary spread. Spread uses absolute percentages from
finite same-build comparisons that touch neither sitting, first from the cell, then from the
same device, backend and task. With four to nine samples, use the second largest so a single
outlier cannot set the spread. From ten samples on, use nearest-rank P90. The checked-in
records had 100 red drops under the old rule. They now have 26 regressions, 36 within spread,
35 same build and 3 unjudged. A drop with fewer than three counted runs in one of the sittings
is red only where changed.thin sees it too; else it is unjudged, and its retake is queued all
the same.

--compare reads the page's regression.json and compares the red sets (device, arm, model id,
task, context, file, campaign, metric), percentages and point counts. Exit 0 requires matching
meta.regression_rule and matching results. Exit 1 reports a difference, an older rule or an
unreadable page. The bench response runs independently of the comparison. A page whose points name
their model file (model_file) compares a point only with an earlier one of the same file: the
comparison follows those breaks (with_page_files) and works out everything else itself. A page whose
points name no file still compares across files; it is followed there too, so the two are equal while
--respond keeps to one file.

--respond <campaign dir>... is the post step's red segment (scripts/dashboard_post.py runs it on
the commit's own tree after the page build). --device scopes the red list and the response.
State files under --state-dir:
  retakes.json          a drop past 5% at its cell's newest sitting whose build changed or is unknown
                        -> one pending retake, regardless of the display verdict: the
                        device key, the cells row byte for byte (the line of the cells file the
                        original sitting ran), the queued metrics with their percentage, spread,
                        previous campaign and engine. A drop on the same build queues one only
                        where the number had fallen before, that fall had queued a retake, and it
                        had come back since (fell_again). A drop between two model files says nothing
                        of the versions: its retake runs both on the new file, side by side ("pair"),
                        and ./bench digest judges them, for a row with beside= is in no series here.
                        It waits while the older build is not on this computer. Where no pair can
                        run, the note names the command to start by hand.
                        scripts/dashboard_job.py runs pending retakes as one
                        sitting before its weekly set (retake_cells_text) and marks them done.
                        One whose sitting the post step held, or that brought no number to decide
                        by, is pending again and runs once more, then no more (measure_again).
  bisect-requests.json  a retake sitting's point still below the original comparison's previous
                        point by more than 5% and any saved spread, on another engine label than that
                        point's and on the same model file (the two points' records' model.sha256;
                        a red that stays across a file change gets a note, "file changed (<sha> ->
                        <sha>, ...)", and no request and no draft, whatever the engines) -> one
                        pending request: good / bad engine labels, the row, the
                        verdict for scripts/engine_bisect.py, its route (the lab unit of the
                        phone's model on the Developer Device Platform; none for the iPhone and
                        the Mac) and the command when that tool is in the tree. Nothing starts it.
  regression-<date>-<slug>.md  the issue draft's skeleton beside each request, EN and JA: the two
                        points, their sittings and engines, the row, the command that re-measures
                        it. Never posted by the job.
Entries with no saved spread use 5%. A retake sitting goes to a request or ends.
--dry-run writes no state. Exit codes: 0 done; 1 --compare could not establish a match; 2 usage or a
definition the data cannot meet. Reads the tree (--root), never the page repo but the file
--compare names.
"""
import argparse
import collections
import contextlib
import copy
import csv
import datetime
import fcntl
import glob
import json
import math
import os
import re
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import same_way  # noqa: E402
from bench_common import other_pass, in_cells, prompt_key, prompt_of_record, text_prompt  # noqa: E402
import gone_runs  # noqa: E402
import list_copy  # noqa: E402
from regression_rule import (RULE_VERSION, SPREAD_FLAG, UNCONFIRMED, VERDICTS, apply_verdicts, confirmed,  # noqa: E402
                             beyond_spread, build_changed)
from render_dashboard import (ctx_key, device_keys, exclusion, headline_regime,  # noqa: E402
                              is_beside_capture, load_cells, load_schedule, model_row)
import measured_files  # noqa: E402
import build_summary  # noqa: E402
import record_conditions  # noqa: E402
import run_flags  # noqa: E402
import side_by_side  # noqa: E402
from render_leaderboard import (CPU_CAP_MAX_DROP_PCT, arm_row, cache_words, history_row, latest_session, newer_release, program_rows, run_ended_reason,  # noqa: E402
                                run_values, would_pool)
from validate_cells import parse_line, twin_of  # noqa: E402

DEFINITIONS = os.path.join(ROOT, "ops", "autopilot", "regression-watch.json")
STATE_DIR = os.path.join(ROOT, "logs", "dashboard-job")
RETAKES = "retakes.json"
REQUESTS = "bisect-requests.json"
STATE_LOCK = ".regression.lock"
# build.py NO_NUMBER (l.533): the statuses a rule left with no headline number
NO_NUMBER = ("text-fail:", "cpu-capped:", "run-ended:")
# an autopilot retake sitting's campaign: <date>-dashboard-v1-<key>-retake-<slug>[-anchor]-<plat>
# (dashboard_job.py --suffix retake-<slug>); a by-hand "-retake" suffix matches as well
RETAKE_DIR_RE = re.compile(r"-dashboard-v1-.*-retake(-|$)")
# a pending retake older than this is expired: the weekly set re-measures the cell by then
RETAKE_MAX_AGE_DAYS = 7
# sittings a retake may take that do not admit before it is abandoned (a person reads the ledger)
RETAKE_MAX_ATTEMPTS = 2
# dashboard_job.EXIT_BUSY: the device or the Mac measurement window was not free and nothing ran. Logged as an attempt,
# never counted toward RETAKE_MAX_ATTEMPTS (2026-10-20: the Mac retake was abandoned after two busy windows without a
# measurement); RETAKE_MAX_AGE_DAYS still ends a retake that never finds its device free
RETAKE_BUSY_EXIT = 3

# the Developer Device Platform lab unit of each phone's model (android/ddp/devices.json, the
# scheduleKey of each id); the iPhone and the Mac have no route, nor the Pixel 11 Pro (pixel11pro:
# android/ddp/devices.json lists no lab unit of it, 2026-10-27)
BISECT_ROUTE = {"s26": "ddp:m1q-36", "pixel8a": "ddp:akita-35"}
BISECT_TOOL = os.path.join("scripts", "engine_bisect.py")
# engine_bisect.py's speed verdicts (its SPEED_SPEC): decode and prefill; memory has none
VERDICT_WORD = {"decode_tps": "decode", "prefill_tps": "prefill", "mem_peak_mb": "mem"}
WORSE = ("slower", "lower", "more memory")       # ./bench digest's words for a number that a version made worse; it alone gives them
OTHER_FILE = measured_files.OTHER_FILE
VERDICT_LABEL = {"regression": "to measure again", "unconfirmed": "not confirmed", "other-build": "on another kind of build", "within-spread": "within spread",
                 "same-build": "same build", "unjudged": "unjudged"}
BISECT_VERDICTS = ("decode_tps", "prefill_tps")
# the options on a row that keep its slower speed from being bisected. engine-build= is not one of them: the walk
# brings its own builds, and reads from it only which kind of build the alert was about
PROBE_REFUSED_OPTS = ("anchor", "exclude", "manual", "exclude-on")
# words that stop a draft: it is about one runtime's builds, and it holds no ranking word and no home path
DRAFT_REFUSED = re.compile(r"claude|anthropic|generated with|co-authored|llama\.cpp|\bmlx\b|onnx|executorch|"
                           r"core ai|faster|slower|\bleads?\b|/Users/|/home/", re.I)
# a task's short name in ids and campaign names (build.py TASK_KEY, l.91)
TASK_SLUG = {"long-context-1024-gen256": "1024", "short-chat": "short-chat",
             "native-benchmark-1024x256": "protocol-1024"}
# a metric in a draft: its words, unit and digits (two for a rate, so a -5.05 % reads off its numbers)
METRIC_WORDS = {"decode_tps": ("decode", "tok/s", 2), "prefill_tps": ("prefill", "tok/s", 2),
                "mem_peak_mb": ("peak memory", "MB", 0)}
# a task as the page names it (build.py TASK_LABEL, l.93)
TASK_LABEL = {"long-context-1024-gen256": "text task 1K/256", "native-benchmark-1024x256": "protocol 1024/256 (forced prefill)",
              "short-chat": "short chat 20/128"}
METRIC_WORDS_JA = {"decode_tps": "decode", "prefill_tps": "prefill", "mem_peak_mb": "ピークメモリ"}


class Config(Exception):
    """A definition the data cannot meet, or a bad invocation (exit 2)."""


# ---------------------------------------------------------------- inputs

def load_definitions(path):
    try:
        with open(path, encoding="utf-8") as fh:
            d = json.load(fh)
    except (OSError, ValueError) as e:
        raise Config(f"definitions unreadable: {path}: {e}")
    need = ("subject_arms", "devices", "models", "tasks", "metrics", "cell_files", "optional_cell_files",
            "backend", "stand_in", "page_campaigns_contain")
    missing = [k for k in need if k not in d]
    if missing:
        raise Config(f"{path}: missing {', '.join(missing)}")
    d["better"] = {m: b for m, b in d["metrics"]}
    d["metric_keys"] = [m for m, _ in d["metrics"]]
    return d


def load_admission(root):
    """render_dashboard.load_admission at `root`: campaign (results/raw/<name>) -> admitted? from
    the job's SESSION.json; no file = admitted."""
    out = {}
    for f in glob.glob(os.path.join(root, "results", "raw", "*", "SESSION.json")):
        try:
            with open(f) as fh:
                d = json.load(fh)
        except (OSError, ValueError):
            continue
        if isinstance(d, dict):
            out[os.path.relpath(os.path.dirname(f), root)] = bool(d.get("admitted", True))
    return out


def read_session(root, name):
    try:
        with open(os.path.join(root, "results", "raw", name, "SESSION.json")) as fh:
            d = json.load(fh)
    except (OSError, ValueError):
        return {}
    return d if isinstance(d, dict) else {}


def page_rows(rows, admitted, cfg):
    """build.py load_rows + stand_in_rows (l.366-397) for the subject's arms -> (rows, stand-in rows
    left out): admitted (SESSION.json), a campaign dir name holding 'dashboard'; a lab unit's rows
    out, as build_regression drops every row stand_in_rows marked (l.1254)."""
    arms, stand, word = set(cfg["subject_arms"]), cfg["stand_in"], cfg["page_campaigns_contain"]
    out, stood = [], 0
    for r in rows:
        if not admitted.get(r["campaign"], True) or word not in os.path.basename(r["campaign"]):
            continue
        if r["runtime"] not in arms:
            continue
        if r["device"] in stand:
            stood += 1
            continue
        out.append(r)
    return out, stood


def prompt_fields(row):
    return {"native_prompt": "text"} if text_prompt(row) else {}


def cell_defs(root, cfg, rows=None):
    """build.py load_cell_defs (l.400) for the subject's arms -> (definitions, optional files not in
    the tree): per (file, task, only), the file's cells of that task in file order, the first
    definition of a (platform, arm, model id, task, context, file) key winning. Each keeps its file
    and line (the row a retake runs again). rows = the summary's (render_dashboard.context_of)."""
    arms = set(cfg["subject_arms"])
    out, seen, skipped = [], set(), []
    for name, task, only in cfg["cell_files"]:
        path = os.path.join(root, "matrices", name)
        if not os.path.exists(path):
            if name in cfg["optional_cell_files"]:
                skipped.append(name)
                continue
            raise Config(f"cells file missing: matrices/{name}")
        for c in load_cells(path, rows):
            if c["arm"] not in arms or c["task"] != task:
                continue
            ctx, fname = c["context_tokens"], c["opts"].get("file", "")
            key = (c["platform"], c["arm"], c["model_id"], c["task"], ctx, fname) + prompt_key(c["opts"])
            if key in seen:
                continue
            seen.add(key)
            out.append({"platform": c["platform"], "arm": c["arm"], "model_id": c["model_id"], "file": fname,
                        **prompt_fields(c["opts"]), "task": c["task"], "ctx": ctx, "ctx_on": c["context_on"], "exclude": c["exclude"] or "",
                        "only": set(only) if only else None, "exclude_on": c.get("exclude_on") or {},
                        "source": f"matrices/{name}", "line": c["line"]})
    return out, sorted(set(skipped))


def regression_devices(root, cfg):
    """The page's regression devices in its order, each with its platform (build.py PANELS) and its
    schedule.json keys (exclude-on= names devices by key)."""
    keys_of = device_keys(load_schedule(os.path.join(root, "ops", "dashboard-v1", "schedule.json")))
    return [{"device": ident, "platform": plat, "keys": sorted(keys_of.get(ident, ()))}
            for ident, plat in cfg["devices"]]


# ---------------------------------------------------------------- the page's rule

def headline(plat, task, a):
    """build.py headline (l.517): (regime, decode, spread, n) of arm_row result `a`."""
    regime = headline_regime(plat, task, a)
    if regime == "warm":
        return regime, a["warm"], a["spread"], a["warm_n"]
    return regime, a["cold_median"], a["cold_spread"], a["cold_n"]


def headline_status(a, dec):
    """build.py headline_status (l.536): measured, no-decode, or the rule that emptied the pool, in
    the page's words (regression_value reads `measured` only)."""
    would = would_pool(a)
    if not dec and a["text_fail_n"]:
        return (f"text-fail:not counted: {a['text_fail_flags']} "
                f"({a['text_fail_n']} of {would} runs)")
    if not dec and a.get("cpu_capped_n"):
        return f"cpu-capped:cpu-capped >{CPU_CAP_MAX_DROP_PCT:g} % ({a['cpu_capped_n']} of {would} runs)"
    if not dec and run_ended_reason(a):
        return f"run-ended:{run_ended_reason(a)}"
    return "measured" if dec else "no-decode"


def regression_value(p, key):
    """A finite value from a measured point."""
    value = p[key] if p and p["status"] == "measured" else None
    return value if value is not None and math.isfinite(value) else None


def compares(p, key):
    """May this number of a point be held against another point's? Not a memory that has a reason in
    render_leaderboard.MEM_APART (a new engine in each run, a weight cache built in the launch): the version did not make it. Nor any
    number of a point whose launches all built the engine's caches (render_leaderboard.history_row): it only stands there, with cache_words."""
    return regression_value(p, key) is not None and not p.get("cache_words") and not (key == "mem_peak_mb" and p.get("mem_apart"))


def prompt_of(crows):
    """A point's prompt version: the summary's prompt_version of its campaign's rows of the cell ('' =
    the task's first text); the versions joined by '+' when a sitting holds two, which equals no single
    version, so such a point is compared with nothing on either side."""
    return "+".join(sorted({r.get("prompt_version") or "" for r in crows}))


def harness_of(crows):
    """A point's harness stamp: the summary's harness_stamp of its campaign's rows of the cell, joined by '+'
    when a sitting holds two (then equal to no single stamp: compared with nothing on either side). A stamp
    changes when what a recorded field means changes (BenchmarkRunner.harnessStamp; on the Apple LiteRT-LM
    rows since 2026-11-10 its suffix says where a run stops at its output budget): it cuts a series as the
    prompt version does. A llama-bench row whose rates are not the repetitions that count (other_pass of the
    summary's bench_pass) is no measurement of what the others show, so it carries that in the stamp and is cut
    the same way; so is a run whose reply repeats itself or is off the question, which is held against its like only. One that
    may show another build of the engine than its version (run_flags.parts_words) is held against nothing: its stamp names it."""
    def told(r):
        own = f"{r.get('campaign') or ''} {r.get('engine_version') or ''}".strip() if run_flags.parts_words([run_flags.row_flags(r)]) else ""
        return other_pass(r.get("bench_pass")), run_flags.told_words([r]) + (own and f": {own}")
    return "+".join(sorted({(r.get("harness_stamp") or "") + "".join(f" ({words})" for words in told(r) if words) for r in crows}))


def files_of(crows, model_id):
    """The names of the model files a point ran, without the repository the phone runner puts in front of them; [] = not named."""
    return sorted({r["model_file"].removeprefix(model_id.replace("/", "_") + "_") for r in crows if r.get("model_file")})


def began(rows):
    """When the first run of these rows started, "" where no record says it: changed.nights makes the nights of it."""
    return min((r["timestamp"] for r in rows if r.get("timestamp")), default="")


def point_of(rows):
    """What same_way compares of the summary rows of one number: its way, text, stamp and regime, and its model file."""
    rows = program_rows(rows)
    a = arm_row(rows)
    return {"files": files_of(rows, rows[0].get("model_id") or ""), "sha256": sorted({r.get("model_sha256") or measured_files.of_source(r.get("source") or "")[0] for r in rows} - {""}),
            "way": same_way.way(rows, a), "prompt": prompt_of(rows), "harness": harness_of(rows), "captured": a["date"], "began": began(rows),
            "engine": a["engine"], "engine_artifact": sorted({r.get("engine_artifact") or "" for r in rows}),
            "regime": headline_regime(rows[0]["platform"], rows[0].get("task") or "", a) if rows[0].get("platform") else ""}


def prompt_word(v):
    """A prompt version as the marks write it: 'none' for the task's first text."""
    return v or "none"


def diff_pct(subject, other, higher):
    """build.py diff_pct (l.812): + = better; a lower-is-better metric as a rate."""
    if higher:
        return (subject - other) / other * 100.0
    return (other - subject) / subject * 100.0


def same_file(p, earlier):
    """link_previous's `eligible` for the weekly series: another file of the repo is another speed, not a change of the engine. Where both
    points have a sha256 it says whether they ran one file, whatever its name; else the name does. Without any point of the same file
    the last one of the same name is taken, and mark_files says that its content is another one."""
    named = [q for q in earlier if not q["files"] or not p["files"] or q["files"] == p["files"]]
    return [q for q in earlier if (q["sha256"] == p["sha256"] if q["sha256"] and p["sha256"] else q in named)] or named


def comparable(p, earlier):
    """link_previous's `eligible` for the weekly series: same_file, and no newer release than the point's own. Where a pin went back, the
    old release is measured again after the new one, and the distance between the two is no change of the old one."""
    return [q for q in same_file(p, earlier) if not newer_release(q["engine"], p["engine"])]


def link_previous(shown, metrics, better, eligible=None):
    """Compare each shown point of one series (in time order) with the point before it: per metric, vs_prev against
    the nearest earlier point with a value that was measured in the same way (same_way). way_changed: what differs from the
    nearest earlier point with a value, in plain words. eligible(point, its earlier points) -> the earlier points it may be compared with, in time order
    (version_before, for a series that holds several versions a day)."""
    for i, p in enumerate(same_way.fill_in(shown)):
        for key in metrics:
            v = regression_value(p, key)
            if not compares(p, key):
                continue
            earlier = [q for q in shown[:i] if compares(q, key)]
            if eligible:
                earlier = eligible(p, earlier)
            changed = False
            # prompt-version cut: a figure compares within its task text only (the nearest
            # earlier point with a value on another version = the series' break, marked)
            before = earlier[-1]["prompt"] if earlier else None
            prompt_changed = before is not None and before != p["prompt"]
            # harness cut, the same way: a figure compares within its harness stamp only
            h_before = earlier[-1]["harness"] if earlier else None
            harness_changed = h_before is not None and h_before != p["harness"] and same_way.apart(earlier[-1], p, key)
            way_changed = same_way.changes(earlier[-1], p, key) if earlier else []
            if key == "decode_tps":
                # cold-warm-split: a decode figure compares within its regime only
                within = [q for q in earlier if q["prompt"] == p["prompt"] and q["harness"] == p["harness"]]
                changed = bool(within) and within[-1]["regime"] != p["regime"]
            # where nothing earlier is alike, a step that only our build or the GPU's cache sets apart is shown, and never called (regression_rule)
            prev = (next((q for q in reversed(earlier) if not same_way.apart(q, p, key)), None)
                    or next((q for q in reversed(earlier) if same_way.only_noted(q, p, key)), None))
            pct = diff_pct(v, regression_value(prev, key), better[key] == "higher") if prev else None
            p["vs_prev"][key] = {
                "pct": pct, "prev_campaign": prev["campaign"] if prev else None,
                "regression": False, "regime_changed": changed,
                "engine_changed": prev["engine"] != p["engine"] if prev else None,
                "prompt_changed": prompt_changed, "prev_prompt": before if prompt_changed else None,
                "harness_changed": harness_changed, "prev_harness": h_before if harness_changed else None,
                "way_changed": way_changed,
                "value": v, "prev_value": regression_value(prev, key) if prev else None,
                "prev_engine": prev["engine"] if prev else None, "prev_captured": prev.get("captured") if prev else None}


def version_before(p, earlier, older, other_version=False):
    """link_previous's `eligible` for a series in which versions are measured side by side, and an old one again after a
    newer one. A point is compared with the last point of its own version (a repeat); without one, or with
    other_version, with an older version: older(q, p) says which are, and one of the same sitting comes before all
    others. Another model file is another measurement, and so is one that nobody can name (measured_files.compared)."""
    earlier = [q for q in earlier if measured_files.compared(q, p)[0]]
    own = [q for q in earlier if q["engine"] == p["engine"]]
    if own and not other_version:
        return own
    before = [q for q in earlier if older(q, p)]
    return [q for q in before if q["sitting"] == p["sitting"]] or before or own


def measured_beside(points, old, new, metric="decode_tps"):
    """The sittings that measured the versions `old` and `new` of one series side by side: [(old point, new point)] in
    time order, what changed.verdict counts. Both ran on one unit of the device where the records name it, with one model
    file, and both were measured in the same way (same_way: beside a version may stand another file of its release). Which answer
    after the start each was timed on is the caller's to judge."""
    sittings = {}
    for p in points:
        if p["engine"] in (old, new) and p["status"] == "measured":
            sittings.setdefault(p["sitting"], {})[p["engine"]] = p
    pairs = [(s[old], s[new]) for s in sittings.values() if len(s) == 2]
    return [(a, b) for a, b in pairs
            if a["regime"] == b["regime"] and not same_way.apart(a, b, metric, but=("state",)) and measured_files.compared(a, b)[0]
            and not (a["units"] and b["units"] and set(a["units"]) != set(b["units"]))]


def build_series(defs, devices, rows, cfg):
    """build.py build_regression (l.1239-1359), the parts the red points read -> (series, excluded)."""
    by_key = {}
    for r in rows:
        by_key.setdefault((r["platform"], r["device"], r["runtime"], r["model_id"], r["task"]), []).append(r)
    metrics, series, excluded = cfg["metric_keys"], [], []
    for dev in devices:
        ident, plat = dev["device"], dev["platform"]
        for d in defs:
            model = model_row(d["model_id"])
            if (d["platform"] != plat or (d["only"] and ident not in d["only"])
                    or model not in cfg["models"] or d["task"] not in cfg["tasks"]):
                continue
            backend = cfg["backend"].get(f"{plat} {d['arm']}")
            if backend is None:
                raise Config(f"no backend entry for {plat} {d['arm']} (build.py BACKEND)")
            why = exclusion(d, dev["keys"])
            if why:
                excluded.append({"device": ident, "model": model, "backend": backend, "task": d["task"],
                                 "reason": why})
                continue
            ctx = d["ctx_on"].get(ident, d["ctx"])      # a row whose context changes does so on each device by itself
            # a newer release measured beside the cell (beside=<tag>) is no point of its series, after the pin
            # has moved to it either: its session has the pinned release's runs for that
            sel = [r for r in by_key.get((plat, ident, d["arm"], d["model_id"], d["task"]), [])
                   if text_prompt(d) == text_prompt(r) and (not ctx or ctx_key(r["context_tokens"]) == ctx)
                   and not is_beside_capture(plat, d["arm"], d["model_id"], d["task"], r.get("source"))]
            sittings = {}
            for r in sel:
                sittings.setdefault(os.path.basename(r["campaign"]), []).append(r)
            if len(sittings) != len({r["campaign"] for r in sel}):
                raise Config(f"two campaigns share a name in the series {ident} {d['arm']} {d['model_id']} {d['task']}")
            points = []
            for crows in sittings.values():
                crows = program_rows(crows)
                a = history_row(crows)
                regime, dec, spread, n = headline(plat, d["task"], a)
                status = headline_status(a, dec)
                points.append({
                    "campaign": os.path.basename(a["campaign"]), "captured": a["date"], "began": began(crows), "shown": True,
                    "sittings_that_day": 1, "regime": regime, "engine": a["engine"], "prompt": prompt_of(crows),
                    "engine_artifact": sorted({r.get("engine_artifact") or "" for r in crows}),
                    "harness": harness_of(crows), "way": same_way.way(crows, a),
                    "status": status,
                    "decode_tps": dec, "n": n, "spread_pct": None if status.startswith(NO_NUMBER) else spread,
                    "prefill_tps": a["prefill"], "mem_peak_mb": a["mem_peak"],
                    "run_values": run_values(crows, regime),      # what regression_rule reads where a sitting has few runs
                    "mem_apart": a["mem_apart"],
                    "cache_words": cache_words(plat, d["arm"]) if a.get("cache_launches") else "",
                    # the point's records (the summary's source column): a retake's verdict reads their
                    # model.sha256 (point_files), which the summary does not carry
                    "sources": sorted({r["source"] for r in crows if r.get("source")}),
                    "files": files_of(crows, d["model_id"]), "sha256": sorted({r["model_sha256"] for r in crows if r.get("model_sha256")}),
                    "vs_prev": dict.fromkeys(metrics)})
            points.sort(key=lambda p: (p["captured"], p["campaign"]))
            days = {}
            for p in points:
                days.setdefault(p["captured"], []).append(p)
            for same in days.values():
                if len(same) > 1:
                    # one point a day: the sitting latest_session picks from the day's rows
                    sess, _ = latest_session([r for p in same for r in sittings[p["campaign"]]])
                    newest = os.path.basename(sess[0]["campaign"])
                    for p in same:
                        p["shown"], p["sittings_that_day"] = p["campaign"] == newest, len(same)
            shown = [p for p in points if p["shown"]]
            link_previous(shown, metrics, cfg["better"], comparable)
            # the sitting the page's cell shows now (cells.json: arm_row over every row of the cell)
            current = os.path.basename(latest_session(sel)[0][0]["campaign"]) if sel else None
            series.append({**prompt_fields(d), "device": ident, "platform": plat, "model": model, "model_id": d["model_id"],
                           "arm": d["arm"], "backend": backend, "task": d["task"], "ctx": ctx,
                           "artifact_file": d["file"], "source": d["source"], "line": d["line"],
                           "current": current, "points": points})
    apply_verdicts(series, metrics)
    return series, excluded


def compute(root, summary, cfg):
    """-> the document --json writes: meta, series, red points."""
    try:
        with open(summary, newline="") as fh:
            all_rows = in_cells(csv.DictReader(fh))
    except OSError as e:
        raise Config(f"summary unreadable: {summary}: {e}")
    admitted = load_admission(root)
    rows, stood = page_rows(all_rows, admitted, cfg)
    defs, skipped = cell_defs(root, cfg, all_rows)
    series, excluded = build_series(defs, regression_devices(root, cfg), rows, cfg)
    pts = [p for s in series for p in s["points"]]
    mark_files(series, root)
    red = red_points(series)
    drops = list(drop_points(series))
    counts = collections.Counter((x["metric"], x["verdict"]) for x in drops if not x["file_changed"])
    by_metric = {m: {v: counts[m, v] for v in VERDICTS} for m in cfg["metric_keys"]}
    return {"meta": {"threshold_pct": SPREAD_FLAG, "regression_rule": RULE_VERSION, "source": cfg.get("source"),
                     "summary_rows": len(all_rows), "rows_read": len(rows), "stand_in_rows": stood,
                     "cells_files_skipped": skipped, "series": len(series), "points": len(pts),
                     "shown": sum(p["shown"] for p in pts), "red": sum(c["regression"] for c in by_metric.values()),
                     "other_file": sum(1 for x in drops if x["file_changed"]),
                     "red_by_metric": {m: c["regression"] for m, c in by_metric.items()},
                     "verdicts": {v: sum(c[v] for c in by_metric.values()) for v in VERDICTS},
                     "verdicts_by_metric": by_metric,
                     "regime_changes": sum(1 for p in pts if p["vs_prev"].get("decode_tps")
                                           and p["vs_prev"]["decode_tps"]["regime_changed"]),
                     "prompt_changes": sum(1 for p in pts if p["vs_prev"].get("decode_tps")
                                           and p["vs_prev"]["decode_tps"]["prompt_changed"]),
                     "harness_changes": sum(1 for p in pts if p["vs_prev"].get("decode_tps")
                                            and p["vs_prev"]["decode_tps"]["harness_changed"]),
                     "way_changes": len(way_breaks(series))},
            "series": series, "excluded": excluded, "red": red, "prompt_breaks": prompt_breaks(series),
            "harness_breaks": harness_breaks(series), "way_breaks": way_breaks(series)}


def series_key(s):
    return (s["device"], s["arm"], s["model_id"], s["task"], s.get("ctx") or "", s.get("artifact_file") or "") + prompt_of_record(s)


# what apply_verdicts writes into a comparison
VERDICT_KEYS = ("build_changed", "spread", "spread_from", "spread_n", "enough_runs", "verdict", "confirmed", "note")


def red_points(series):
    return list(drop_points(series, ("regression",)))


def mark_files(series, root):
    """A drop between two points that ran different model files (file_change of their records) gets "file_changed". It says nothing
    of the engine, and no later run can decide it: so it is not called red, and it queues no retake."""
    cache = {}
    for s in series:
        points = {p["campaign"]: p for p in s["points"]}
        for p in s["points"]:
            for vp in p["vs_prev"].values():
                if vp and vp.get("verdict") in VERDICTS:
                    vp["file_changed"] = file_change(point_files(root, points.get(vp["prev_campaign"]), cache), point_files(root, p, cache))


def say(doc, root, sitting=()):
    """What ./bench digest says of each drop, into its comparison as "said" -> the function that says it (drops.reader). The retakes do not
    depend on it: where the digest cannot be asked, the drops have no verdict, and meta says why."""
    def failed(e):
        doc["meta"].setdefault("digest_error", f"{type(e).__name__}: {e}"[:200])

    def ask(*about):
        try:
            return reader(*about)
        except Exception as e:  # noqa: BLE001 - whatever it is, what fell is still measured again
            return failed(e)
    campaigns = [os.path.basename(os.path.normpath(d)) for d in sitting]
    try:
        sys.path.insert(0, os.path.join(ROOT, "scripts", "history_page"))
        import drops        # here, because its modules import this one
        reader = drops.reader(os.path.join(root, "results"), campaigns)
    except Exception as e:  # noqa: BLE001 - as above
        failed(e)
        ask = lambda *about: None  # noqa: E731
    for s in doc["series"]:
        for p in s["points"]:
            for metric, vp in p["vs_prev"].items():
                if vp and vp.get("verdict") in VERDICTS:
                    vp["said"] = ask(s, p["campaign"], p["engine"], metric, vp["value"], vp["prev_engine"])
    # The summary describes all points. With --respond count worse numbers for the requested sitting
    # only, even when it also confirms a drop on an earlier night.
    drops_seen = [x for x in drop_points(doc["series"]) if not x["file_changed"]]
    doc["red"] = red_points(doc["series"])
    doc["meta"].update(said=dict(collections.Counter(said_of(x)["word"] for x in drops_seen)),
                       worse=sum(said_of(x)["worse"] for x in drops_seen if not campaigns or x["campaign"] in campaigns))
    return ask


def said_of(x):
    """The digest's words on a drop, those of no verdict where it was not asked."""
    return x.get("said") or {"word": "no verdict", "words": "no verdict", "worse": False}


def drop_points(series, verdicts=VERDICTS):
    for s in series:
        for p in s["points"]:
            for metric, vp in p["vs_prev"].items():
                if vp and vp.get("verdict") in verdicts:
                    yield {**prompt_fields(s), "device": s["device"], "model": s["model"], "task": s["task"], "backend": s["backend"],
                           "arm": s["arm"], "model_id": s["model_id"], "ctx": s["ctx"],
                           "artifact_file": s["artifact_file"], "campaign": p["campaign"],
                           "captured": p["captured"], "metric": metric, "pct": vp["pct"], "value": vp["value"],
                           "prev_campaign": vp["prev_campaign"], "prev_value": vp["prev_value"],
                           "engine": p["engine"], "prev_engine": vp["prev_engine"],
                           "engine_changed": vp["engine_changed"], "regime": p["regime"],
                           "current": p["campaign"] == s["current"],
                           "file_changed": vp.get("file_changed"), "said": vp.get("said"),
                           **{k: vp[k] for k in VERDICT_KEYS}}


def prompt_breaks(series):
    """The points where a series' task text changed (prompt_changed on decode): never compared, listed."""
    out = []
    for s in series:
        for p in s["points"]:
            vp = p["vs_prev"].get("decode_tps")
            if vp and vp["prompt_changed"]:
                out.append({"device": s["device"], "model": s["model"], "task": s["task"], "backend": s["backend"],
                            "campaign": p["campaign"], "captured": p["captured"], "prompt": p["prompt"],
                            "prev_prompt": vp["prev_prompt"]})
    return out


def harness_breaks(series):
    """The points where a series' harness stamp changed (harness_changed on decode): never compared, listed."""
    out = []
    for s in series:
        for p in s["points"]:
            vp = p["vs_prev"].get("decode_tps")
            if vp and vp["harness_changed"]:
                out.append({"device": s["device"], "model": s["model"], "task": s["task"], "backend": s["backend"],
                            "campaign": p["campaign"], "captured": p["captured"], "harness": p["harness"],
                            "prev_harness": vp["prev_harness"]})
    return out


def way_breaks(series):
    """The points from which on a series is measured in a new way (same_way), on any metric: what a reader is told there, and the
    metrics that are not compared across it."""
    out = []
    for s in series:
        for p in s["points"]:
            found = {}
            for metric, vp in p["vs_prev"].items():
                if vp and vp.get("way_changed") and vp["prev_value"] is None:     # else it stands beside an older one of the same way
                    found.setdefault(same_way.sentence(p["captured"], vp["way_changed"]), []).append(metric)
            out += [{"device": s["device"], "model": s["model"], "task": s["task"], "backend": s["backend"], "campaign": p["campaign"],
                     "captured": p["captured"], "metrics": metrics, "said": said} for said, metrics in found.items()]
    return out


def red_key(x):
    return series_key(x) + (x["campaign"], x["metric"])


# ---------------------------------------------------------------- --compare

def page_shape_error(page):
    """Check the types used to read, key and format the page's points."""
    if not isinstance(page, dict):
        return "document must be an object"
    if not isinstance(page.get("meta", {}), dict):
        return "meta must be an object"
    if not isinstance(page.get("series"), list):
        return "series must be an array"
    for s in page["series"]:
        if not isinstance(s, dict) or not isinstance(s.get("points"), list):
            return "each series must be an object with a points array"
        if any(not isinstance(s.get(k), str) for k in ("device", "arm", "model_id", "task")):
            return "invalid series identity"
        if any(s.get(k) is not None and not isinstance(s[k], str) for k in ("ctx", "artifact_file")):
            return "invalid series context or file"
        for p in s["points"]:
            if not isinstance(p, dict) or not isinstance(p.get("campaign"), str):
                return "each point must be an object with a campaign name"
            vs_prev = p.get("vs_prev")
            if vs_prev is None:
                continue
            if not isinstance(vs_prev, dict):
                return "vs_prev must be an object"
            for v in vs_prev.values():
                if v is None:
                    continue
                if not isinstance(v, dict):
                    return "each metric comparison must be an object or null"
                pct = v.get("pct")
                if pct is not None and (type(pct) not in (int, float)
                                        or not -sys.float_info.max <= pct <= sys.float_info.max):
                    return "invalid comparison percentage"
    return None


def page_red(doc, older_rule=False):
    """The red points of the page's regression.json (build.py regression_doc)."""
    out = []
    for s in doc.get("series", []):
        for p in s.get("points", []):
            for metric, vp in (p.get("vs_prev") or {}).items():
                if vp and (vp.get("regression") if older_rule else vp.get("verdict") == "regression"):
                    out.append({**prompt_fields(s), "device": s.get("device"), "model": s.get("model"), "task": s.get("task"),
                                "backend": s.get("backend"), "arm": s.get("arm"), "model_id": s.get("model_id"),
                                "ctx": s.get("ctx") or "", "artifact_file": s.get("artifact_file") or "",
                                "campaign": p.get("campaign"), "metric": metric, "pct": vp.get("pct"),
                                "engine_changed": vp.get("engine_changed")})
    return out


def with_page_files(doc, page_doc, cfg):
    """The bench's document with the page's model-file breaks -> (the document to compare with the page's, how many
    comparisons changed). The page compares a point only with an earlier one that ran the same model file, and it knows
    more of a file published again under its name than the records say. So the earlier sitting is read from the page
    (vs_prev prev_campaign), and taken only where every nearer sitting this rule would have used is one that the page's own
    points give another file, or a file without a sha256. The values, percentages, spread and verdicts are worked out here
    again, so a red point the page gets wrong still differs. A page whose points name no file compares across files, and is
    followed there as well."""
    pages = {series_key(s): {p["campaign"]: p for p in s["points"]} for s in page_doc["series"]}

    def file_words(a, b):
        """What the page knows of two points: "same" file, "other" file, or "unknown" (a content without a sha256)."""
        files = [(p or {}).get("model_file") for p in (a, b)]
        if not all(isinstance(f, dict) for f in files):
            return "same"
        return "unknown" if not all(f.get("sha256") for f in files) else "same" if files[0]["sha256"] == files[1]["sha256"] else "other"

    series, moved = copy.deepcopy(doc["series"]), 0
    for s in series:
        theirs, shown = pages.get(series_key(s), {}), [p for p in s["points"] if p["shown"]]
        for i, p in enumerate(shown):
            page_point = theirs.get(p["campaign"])
            for key, vp in p["vs_prev"].items():
                page_vp = ((page_point or {}).get("vs_prev") or {}).get(key)
                if not vp or not page_vp or page_vp.get("prev_campaign") == vp["prev_campaign"]:
                    continue
                prev, found = None, page_vp.get("prev_campaign") is None
                for q in reversed(shown[:i]):
                    if not compares(q, key) or same_way.apart(q, p, key):
                        continue
                    words = file_words(theirs.get(q["campaign"]), page_point)
                    if q["campaign"] == page_vp.get("prev_campaign"):
                        prev, found = q, words != "other"
                        break
                    if words == "same":
                        found = False
                        break
                if not found:
                    continue        # not a break of the model file: stays as it is, and the comparison names it
                value = regression_value(prev, key)
                p["vs_prev"][key] = {k: v for k, v in vp.items() if k not in VERDICT_KEYS}
                p["vs_prev"][key].update(
                    pct=diff_pct(vp["value"], value, cfg["better"][key] == "higher") if prev else None, regression=False,
                    prev_campaign=prev["campaign"] if prev else None, prev_value=value,
                    prev_engine=prev["engine"] if prev else None, file_changed=None,       # the page has the two for one file
                    engine_changed=prev["engine"] != p["engine"] if prev else None)
                moved += 1
    if moved:
        apply_verdicts(series, cfg["metric_keys"])
    return dict(doc, series=series, red=red_points(series)), moved


def compare(doc, page_doc, device=None):
    """Compare red sets, percentages (2 decimals), and series, point and shown counts."""
    if error := page_shape_error(page_doc):
        return {"equal": False, "older_rule": False, "unreadable": error}
    page_series = page_doc["series"]
    page_points = [p for s in page_series for p in s.get("points", [])]
    page_comparisons = [vp for p in page_points for vp in (p.get("vs_prev") or {}).values()
                        if vp and vp.get("pct") is not None]
    page_rule = (page_doc.get("meta") or {}).get("regression_rule")
    older_rule = (not page_rule or page_rule != doc["meta"]["regression_rule"]
                  or any("verdict" not in vp for vp in page_comparisons))
    mine = {red_key(x): x for x in doc["red"] if device in (None, x["device"])}
    theirs = {red_key(x): x for x in page_red(page_doc, older_rule) if device in (None, x["device"])}
    pct = [(k, mine[k]["pct"], theirs[k]["pct"]) for k in sorted(set(mine) & set(theirs))
           if round(mine[k]["pct"], 2) != round(theirs[k]["pct"] or 0.0, 2)]
    ss = [s for s in page_series if device in (None, s.get("device"))]
    ps = [p for s in ss for p in s.get("points", [])]
    bench_ss = [s for s in doc["series"] if device in (None, s["device"])]
    bench_ps = [p for s in bench_ss for p in s["points"]]
    counts = {"series": (len(bench_ss), len(ss)), "points": (len(bench_ps), len(ps)),
              "shown": (sum(p["shown"] for p in bench_ps), sum(1 for p in ps if p.get("shown")))}
    other = {k for k, x in mine.items() if x.get("file_changed")}       # compared like the rest, and called red by neither
    only_b = [mine[k] for k in sorted(set(mine) - set(theirs))]
    only_p = [theirs[k] for k in sorted(set(theirs) - set(mine))]
    equal = not older_rule and not only_b and not only_p and not pct and all(a == b for a, b in counts.values())
    return {"equal": equal, "older_rule": older_rule, "only_bench": only_b, "only_page": only_p,
            "pct_differs": [{"key": list(k), "bench": a, "page": b} for k, a, b in pct],
            "counts": {k: {"bench": a, "page": b} for k, (a, b) in counts.items()},
            "red": {"bench": len(set(mine) - other), "page": len(set(theirs) - other), **({"other_file": len(other)} if other else {})}}


# ---------------------------------------------------------------- outputs

def fmt_pct(v):
    return "" if v is None else f"{v:+.2f}"


def on_page(x):
    """Does the page mark this drop red?"""
    return x["verdict"] == "regression" and not x["file_changed"]


def summary_line(doc):
    """How many drops there are, what ./bench digest says of them, and how many of them the page marks red."""
    m = doc["meta"]
    r = m["red_by_metric"]
    verdicts = ", ".join(f"{m['verdicts'][v]} {VERDICT_LABEL[v]}" for v in VERDICTS)
    said = ", ".join(f"{n} {word}" for word, n in sorted(m.get("said", {}).items(), key=lambda x: (-x[1], x[0])))
    return (f"regression: {m['series']} series, {m['points']} sittings ({m['shown']} shown), {sum(m['verdicts'].values())} drops past {SPREAD_FLAG:g} %"
            + (f" (by ./bench digest: {said})" if said else "") + f", red on the page decode "
            f"{r.get('decode_tps', 0)} / prefill {r.get('prefill_tps', 0)} / memory {r.get('mem_peak_mb', 0)}, "
            f"{verdicts}, " + (f"{m['other_file']} with another model file (not compared), " if m.get("other_file") else "") +
            f"regime changes {m['regime_changes']}, prompt changes {m['prompt_changes']}, "
            f"harness changes {m.get('harness_changes', 0)}")


def compare_line(cmp):
    if cmp.get("unreadable"):
        return f"unreadable ({cmp['unreadable']})"
    if cmp["older_rule"]:
        return "DIFFERENT (page uses the older regression rule)"
    return (f"{'equal' if cmp['equal'] else 'DIFFERENT'} (red bench {cmp['red']['bench']}, page {cmp['red']['page']}; "
            + (f"{other} more with another model file, not called red; " if (other := cmp["red"].get("other_file")) else "")
            + ", ".join(f"{k} {v['bench']} / {v['page']}" for k, v in cmp["counts"].items()) + ")")


def drop_words(x):
    """What a person reads of a red point. It is one session against an earlier one, so it picks what is measured again and
    says no more: that a version is slower is said by scripts/changed.py alone, which knows how far one version moves there."""
    size = abs(x["value"] / x["prev_value"] - 1) * 100      # pct reads memory as a rate: 100 to 125 MB is -20 there
    return f"{size:.1f} % {'more memory' if x['metric'] == 'mem_peak_mb' else 'lower'} in this session (not decided here)"


def markdown(doc, cmp=None, respond=None, device=None):
    lines = [summary_line(doc).removeprefix("regression: "), "",
             "These drops pick what is measured again. Whether a version is slower is decided by scripts/changed.py.", "",
             "| device | model | task | backend | campaign | metric | pct | prev campaign | engine | build changed | spread (%) | red on the page | verdict of ./bench digest | this session | current |",
             "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for x in drop_points(doc["series"]):
        if device is not None and x["device"] != device:
            continue
        spread = "unknown" if x["spread"] is None else f"{x['spread']:.2f} ({x['spread_from']}, n={x['spread_n']})"
        lines.append(f"| {x['device']} | {x['model']} | {x['task']} | {x['backend']} | {x['campaign']} | "
                     f"{VERDICT_WORD[x['metric']]} | {fmt_pct(x['pct'])} | {x['prev_campaign']} | "
                     f"{x['prev_engine']} -> {x['engine']} | {x['build_changed']} | {spread} | {'yes' if on_page(x) else 'no'} | "
                     f"{other_file(x['file_changed']) if x['file_changed'] else said_of(x)['words']} | "
                     f"{drop_words(x) if on_page(x) else 'not compared' if x['file_changed'] else x['verdict']} | "
                     f"{x['current']} |")
    if doc.get("prompt_breaks"):
        lines += ["", "prompt version changes (the series' task text changed: not compared):"]
        lines += [f"- {b['device']} {b['model']} {b['task']} {b['backend']} {b['campaign']}: prompt "
                  f"{prompt_word(b['prev_prompt'])} -> {prompt_word(b['prompt'])}" for b in doc["prompt_breaks"]]
    if doc.get("harness_breaks"):
        lines += ["", "harness changes (what a recorded field means changed: not compared):"]
        lines += [f"- {b['device']} {b['model']} {b['task']} {b['backend']} {b['campaign']}: harness "
                  f"{b['prev_harness']} -> {b['harness']}" for b in doc["harness_breaks"]]
    if doc.get("way_breaks"):
        lines += ["", "measured in a new way (what the bench changed: not compared):"]
        lines += [f"- {b['device']} {b['model']} {b['task']} {b['backend']} {b['campaign']}, "
                  f"{', '.join(VERDICT_WORD.get(m, m) for m in b['metrics'])}: {b['said']}" for b in doc["way_breaks"]]
    if cmp is not None:
        lines += ["", f"compare: {compare_line(cmp)}"]
    if cmp is not None and not (cmp["older_rule"] or cmp.get("unreadable")):
        for side, rows in (("only in the bench", cmp["only_bench"]), ("only in the page", cmp["only_page"])):
            for x in rows:
                lines.append(f"- {side}: {x['device']} {x['model']} {x['task']} {x['backend']} {x['campaign']} "
                             f"{VERDICT_WORD.get(x['metric'], x['metric'])} {fmt_pct(x['pct'])}")
        for d in cmp["pct_differs"]:
            lines.append(f"- pct differs: {' '.join(str(k) for k in d['key'] if k)}: bench {fmt_pct(d['bench'])}, "
                         f"page {fmt_pct(d['page'])}")
    if respond is not None:
        lines += ["", "respond:"] + [f"- {n}" for n in respond["notes"]]
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- state files

@contextlib.contextmanager
def state_lock(state_dir):
    """One writer of the state files at a time (the job's sittings run side by side per device)."""
    os.makedirs(state_dir, exist_ok=True)
    fh = open(os.path.join(state_dir, STATE_LOCK), "a+")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(fh, fcntl.LOCK_UN)
        fh.close()


def load_state(state_dir, name):
    key = "retakes" if name == RETAKES else "requests"
    try:
        with open(os.path.join(state_dir, name)) as fh:
            d = json.load(fh)
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as e:
        raise Config(f"state file unreadable: {os.path.join(state_dir, name)}: {e}")
    return list(d.get(key) or []) if isinstance(d, dict) else []


def save_state(state_dir, name, entries):
    key = "retakes" if name == RETAKES else "requests"
    os.makedirs(state_dir, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=state_dir, prefix=f".{name}.")
    with os.fdopen(fd, "w") as fh:
        json.dump({"schema": f"autopilot-{key}.v1", key: entries}, fh, indent=1, ensure_ascii=False)
        fh.write("\n")
    os.replace(tmp, os.path.join(state_dir, name))


def now_text(now=None):
    return (now or datetime.datetime.now()).strftime("%Y-%m-%d %H:%M:%S")


def parse_now(text):
    try:
        return datetime.datetime.strptime(text, "%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------- the job's side (dashboard_job.py)

def row_gone(root, e):
    """Why a pending retake's row is no longer its cell's row, or None: the cells file it was queued
    from does not hold the row any more (the page's cell moved to another file, context or option
    after the retake was queued). 2026-10-20: the S26 Qwen3 0.6B protocol row moved from
    qwen3_0_6b_mixed_int4.litertlm to the dynamic file an hour after its retake was queued; the retake
    re-ran the old row and its point fell in no series the watch reads ("left no point"). A cells
    file that is not there (renamed, or a test's own tree) supersedes nothing: there is no row to compare."""
    rel = e.get("cells_file") or ""
    path = os.path.join(root, rel)
    if not rel or not os.path.isfile(path):
        return None
    with open(path) as fh:
        rows = {ln.split("#", 1)[0].strip() for ln in fh}
    return None if (e.get("row") or "").split("#", 1)[0].strip() in rows else f"its row is no longer in {rel}"


def waits(e, due=None):
    """Is `due` (now, without it) too early for this retake? The second night of a pair is another one than the first (second_night)."""
    due = due or datetime.datetime.now()
    return (parse_now(e.get("not_before")) or due) > due


def pending_retakes(state_dir, key, now=None, write=True, root=None, gone=None, due=None):
    """The device's pending retakes, oldest first. A pending one older than RETAKE_MAX_AGE_DAYS is
    marked expired (when `write`): the weekly set has re-measured the cell by then. With `root`, one
    whose row has left its cells file is marked superseded (row_gone; `gone` collects (id, why)): a
    retake of the old row would measure a cell the page no longer shows. `due`: when the session begins that
    could take them, for who plans it earlier; one that has to wait longer than that stays out and pending (waits)."""
    now = now or datetime.datetime.now()
    # save_state replaces the file whole, so a reader needs no turn: a plan that stands still beside a timing run would keep it
    with state_lock(state_dir) if write else contextlib.nullcontext():
        entries = load_state(state_dir, RETAKES)
        out, changed = [], False
        for e in entries:
            if e.get("device") != key or e.get("status") != "pending" or waits(e, due or now):
                continue
            made = parse_now(e.get("not_before") or e.get("created"))
            if made and (now - made).days >= RETAKE_MAX_AGE_DAYS:
                e.update(status="expired", ended=now_text(now))
                changed = True
                continue
            why = row_gone(root, e) if root else None
            if why:
                e.update(status="superseded", superseded=why, ended=now_text(now))
                changed = True
                if gone is not None:
                    gone.append((e.get("id"), why))
                continue
            out.append(e)
        if changed and write:
            save_state(state_dir, RETAKES, entries)
    return sorted(out, key=lambda e: e.get("created") or "")


def retakes_wait(state_dir, key, why, now=None):
    """The device's pending retakes stay out of the sitting that is queued now, because of `why`: noted on each of them, with
    the moment of the first time. The morning report says so (night_report.py); a retake that is done keeps the note."""
    with state_lock(state_dir):
        entries = load_state(state_dir, RETAKES)
        for e in entries:
            if e.get("device") == key and e.get("status") == "pending":
                e["waits"] = {"since": (e.get("waits") or {}).get("since") or now_text(now), "why": why}
        save_state(state_dir, RETAKES, entries)


def pending_counts(state_dir, root=None):
    """device key -> pending retakes (auto's choice reads it); with `root`, none that the device's retake sitting would not
    run: its row has left its cells file (superseded), or the older build of its pair is not on this computer."""
    try:
        entries = load_state(state_dir, RETAKES)
    except Config:
        return {}
    return dict(collections.Counter(e.get("device") for e in entries if e.get("status") == "pending" and not waits(e)
                                    and not (root and (row_gone(root, e) or missing_build(root, e)))))


def cell_key_of(line):
    """validate_cells' duplicate-cell key of a cells row (validate_file): one file holds a key once."""
    plat, rt, mid, task, opts = parse_line(line.split("#", 1)[0].strip())
    return (plat, rt, mid, task, opts.get("backend", ""), opts.get("context-tokens", ""), opts.get("file", ""),
            opts.get("recipe", ""), opts.get("thinking", "model-default") if rt == "uzu" else "") + prompt_key(opts)


def pair_row(root, row, older):
    """(the row again on the release `older`, measured beside it in one session (beside=), "") or (None, why there is no such row)."""
    plat, rt, _, _, opts = parse_line(row.split("#", 1)[0].strip())
    if plat != "android" or rt != "litert-lm" or opts.get("backend") == "npu":
        return None, "only an Android phone's CPU and GPU rows run two versions side by side"
    # the same kind of build as the row runs: on the GPU that can be the -pregpu one
    label = older + ("-pregpu" if (opts.get("engine-build") or "").endswith("-pregpu") else "")
    try:
        with open(os.path.join(root, "android", "engine-pins.json")) as fh:
            known = json.load(fh).get("litert-lm") or {}
    except (OSError, ValueError):
        known = {}
    if label not in known or not re.fullmatch(r"v\d+(\.\d+)+", older):
        return None, f"android/engine-pins.json has no build {label}"
    words = [w for w in row.split("#", 1)[0].split() if w.partition("=")[0] not in ("engine-build", "beside", "anchor")]
    return twin_of(" ".join(words), {"engine-build": label, "beside": older}), ""


def builds_folder(root):
    return os.environ.get("BENCH_ANDROID_BIN_DIR") or os.path.join(root, "android", "bin")


def missing_build(root, e):
    """The older build of a pair where this computer does not have it, else "". Its row cannot run then, and would leave its whole session
    one record short, so the pair waits; the evening step takes it along and gets the build (dashboard_job.night_runs)."""
    label = parse_line(e["pair"]["row"])[4]["engine-build"] if e.get("pair") else ""
    return label if label and not os.path.isdir(os.path.join(builds_folder(root), label)) else ""


def get_build(root, label):
    """The command with which a person gets a build that is not here, or where it says how to make one that is not published."""
    from side_build_fetch import how_to_get
    return how_to_get("litert-lm", label, builds_folder(root)) or "android/README.md says how to build it"


def retake_slug(entries):
    return entries[0]["slug"] if len(entries) == 1 else f"{len(entries)}cells"


def beside_it(root, platform_token, e):
    """([the rows a retake measures together], in words): its own with what it is compared with in the cells file it was queued
    from, in that file's order; ([its row], "") when nothing is, or on a machine that is no phone (its sittings have a fixed room)."""
    texts, _, words = side_by_side.whole_sets(
        [e["row"]], lambda row: [os.path.join(root, e["cells_file"])] if e.get("cells_file") and platform_token in ("android", "ios") else [],
        e.get("device"), lambda text: print(f"regression_watch: {text}", file=sys.stderr))[0]
    return [e["row"] if side_by_side.plain(r) == side_by_side.plain(e["row"]) else r for r in texts], words


def retake_cells_text(root, anchors_rel, platform_token, entries, date=None):
    """The retake sitting's cells file -> (text, [rows as written]): the platform's rows of the
    anchors file byte for byte (the payload re-judges its own anchor rows), then each retake's row
    byte for byte. A retake row that is the same cell as an anchor row (validate_cells refuses a
    cell twice in one file) takes that anchor row's place; an identical row is written once. A retake with a "pair" has a second row, the older version beside it.
    On a phone a row takes along what it
    is compared with in its home list, launch by launch in turn as there (scripts/side_by_side.py): the engine beside it would keep
    the number of another night. One in an anchor row's place runs before the others, so it stays alone. On the night of `date` the
    rows may wait for room for all when that is the first night since the retake was queued. A Mac retake runs alone.
    Its turns= label needs the other rows of its group, so it applies only in the home list."""
    if platform_token == "mac":
        entries = [dict(e, row=re.sub(r"\s+turns=\S+", "", e["row"])) for e in entries]
    with open(os.path.join(root, anchors_rel)) as fh:
        raw = [ln.rstrip("\n") for ln in fh]
    anchors = [ln for ln in raw if ln.split("#", 1)[0].strip()
               and ln.split("#", 1)[0].split()[0] == platform_token]
    keys = [cell_key_of(ln) for ln in anchors]
    take, notes, taken, mine = [], [], set(), {side_by_side.plain(e["row"]): e["row"] for e in entries}
    before = f"{datetime.date.fromisoformat(date) - datetime.timedelta(days=1)}" if date else None
    for e in entries:
        k = cell_key_of(e["row"])
        if e["row"] in anchors or e["row"] in take:
            notes.append(f"# {e['id']}: the row is written once (an identical row is above or below)")
        elif k in taken:
            notes.append(f"# {e['id']}: the same cell as another retake row: that row is written")
        elif k in keys:
            i = keys.index(k)
            notes.append(f"# {e['id']}: takes the place of the anchor row of the same cell: {anchors[i]}")
            anchors[i] = e["row"]
        else:
            also, words = beside_it(root, platform_token, e)
            # nothing twice: neither an anchor row's cell nor one that another retake brought
            # A companion can itself be due. Keep its exact spelling so its own entry finds it.
            also = [mine.get(side_by_side.plain(r), r) for r in also]
            new = [r for r in also if r == e["row"] or r not in take and (parse_line(side_by_side.plain(r))[4].get("beside") or cell_key_of(r) not in keys)]
            take += new
            if len(new) > 1:
                notes += side_by_side.notes(new, [r for r in new if side_by_side.plain(r) in mine], words,
                                            before is not None and str(e.get("created") or "")[:10] >= before)
        taken.add(k)
        if e.get("pair") and e["pair"]["row"] not in take:
            at = take.index(e["row"]) + 1 if e["row"] in take else len(take)
            take.insert(at, e["pair"]["row"])
    head = ["# generated by scripts/dashboard_job.py: a retake sitting of the autopilot "
            "(docs/dashboard-autopilot-v1.md section 8); not a committed matrix",
            f"# the {platform_token} rows of {anchors_rel}, then each retake's row byte for byte from the cells "
            "file its original sitting ran"]
    for e in entries:
        m = ", ".join(f"{VERDICT_WORD[x['metric']]} {fmt_pct(x['pct'])} % vs {x['prev_campaign']}" for x in e["metrics"])
        head.append(f"# {e['id']}: {e['model']} {e['backend']} {e['task']} on {e['identifier']}, drop {m} "
                    f"in {e['red_campaign']} ({e['cells_file']} line {e['line']})")
    body = head + notes + anchors + take
    return "\n".join(body) + "\n", anchors + take


def write_retake_cells(root, state_dir, anchors_rel, platform_token, key, entries, date):
    """retake-<date>-<key>.cells under the state dir -> (path, slug, rows)."""
    text, rows = retake_cells_text(root, anchors_rel, platform_token, entries, date)
    os.makedirs(state_dir, exist_ok=True)
    path = os.path.join(state_dir, f"retake-{date}-{key}.cells")
    with open(path, "w") as fh:
        fh.write(text)
    return path, retake_slug(entries), rows


def finish_retakes(state_dir, ids, code, reason, campaign, cells_file=None, suffix=None, now=None):
    """After the retake sitting: admitted (exit 0) -> done with its payload campaign; otherwise the
    attempt is logged and the retake stays pending, abandoned after RETAKE_MAX_ATTEMPTS sittings that ran
    and did not admit (a busy exit, RETAKE_BUSY_EXIT, is logged and not counted)."""
    now = now or datetime.datetime.now()
    with state_lock(state_dir):
        entries = load_state(state_dir, RETAKES)
        for e in entries:
            if e.get("id") not in ids:
                continue
            e.setdefault("attempts", []).append({"at": now_text(now), "exit": code, "reason": reason,
                                                 "campaign": campaign})
            e.update(retake_cells=cells_file or e.get("retake_cells"), retake_suffix=suffix or e.get("retake_suffix"))
            if code == 0:
                e.update(status="done", retake_campaign=campaign, ended=now_text(now))
            elif (code != RETAKE_BUSY_EXIT and sum(a.get("exit") != RETAKE_BUSY_EXIT for a in e["attempts"])
                  >= RETAKE_MAX_ATTEMPTS):
                e.update(status="abandoned", ended=now_text(now))
        save_state(state_dir, RETAKES, entries)


def measure_again(e, payload, why, now=None):
    """A retake whose session (`payload`, its folder's name) ended well and gave nothing to decide by, because of `why`: pending again, or
    abandoned once RETAKE_MAX_ATTEMPTS sessions have run. The same entry goes on, so the drop is not queued a second time. -> the words for
    the note, "" where another session of it has the word now (a post can look at one sitting twice)."""
    if e.get("status") != "done" or os.path.basename(e.get("retake_campaign") or "") != payload:
        return ""
    tries = [a for a in e.get("attempts") or [] if a.get("exit") != RETAKE_BUSY_EXIT]
    if tries:       # none where the job ended before it could note its session
        tries[-1]["reason"] = why       # the morning report tells the last one of a retake that was given up
    if len(tries) >= RETAKE_MAX_ATTEMPTS:
        e.update(status="abandoned", ended=now_text(now))
        return f"given up after {len(tries)} sessions"
    e["status"] = "pending"
    return AGAIN_NEXT


def judged_since(e):
    """Were the numbers of a retake's last session read already? Its next session (finish_retakes) has to be read again."""
    return bool(e.get("judged_at")) and e["judged_at"] >= (e.get("ended") or "")


def held_retakes(state_dir, names, why, now=None):
    """The post step holds the sitting of these folders, so nobody reads its numbers: its retakes are measured again -> the notes. A retake
    that was judged since its session ended stays as it is."""
    out = []
    with state_lock(state_dir):
        entries = load_state(state_dir, RETAKES)
        for e in entries:
            payload = os.path.basename(e.get("retake_campaign") or "")
            words = measure_again(e, payload, why, now) if payload in names and not judged_since(e) else ""
            if words:
                out.append(f"retake {e['id']}: {why}, {words}")
        if out:
            save_state(state_dir, RETAKES, entries)
    return out


def profile_plan(platform, entries):
    """(profile?, why) for a retake sitting on a job platform (android / iphone / mac): the per-op
    pair of `./bench profile` where a retake row is an android LiteRT-LM CPU or GPU native-benchmark
    row (litert_lm_advanced_main --benchmark is where --enable_profiling lives), else none and why
    (docs/profiling-subcommand-design.md, Coverage)."""
    if platform == "iphone":
        return False, "none on the iPhone: no CLI on the phone, the app's C API path has no profiling call"
    if platform == "mac":
        return False, ("none on the Mac: the harness's Mac runner goes through the C API, which has no "
                       "profiling call (the pair runs by hand with the built CLI)")
    rows = [e["id"] for e in entries if e["task"].startswith("native-benchmark-")
            and e["arm"] in ("litert-lm-cpu", "litert-lm-gpu")]
    if rows:
        return True, (f"./bench profile over the same file: a control run and a profile of "
                      f"{', '.join(rows)} into the payload campaign's profiles/")
    if any(e["task"].startswith("native-benchmark-") for e in entries):
        return False, "none for the NPU side build's row (no profiling route covers it)"
    return False, ("none: the per-op profile comes from the native-benchmark rows' binary "
                   "(litert_lm_advanced_main --enable_profiling); these retakes are text-task rows")


def retake_sitting_dirs(root=ROOT):
    """results/raw/<name> of the autopilot's retake sittings (their SESSION.json names the retakes) and of the Linux machine's
    second release mornings (it names release_again; they bear the week's cells file and measure a few rows of it):
    not a weekly session, so the device's week is still the weekly set's."""
    out = set()
    for f in (f for kind in ("*-retake*", "*-linux") for f in glob.glob(os.path.join(root, "results", "raw", kind, "SESSION.json"))):
        try:
            with open(f) as fh:
                d = json.load(fh)
        except (OSError, ValueError):
            continue
        if isinstance(d, dict) and (d.get("retake") or d.get("release_again")):
            out.add(os.path.relpath(os.path.dirname(f), root))
    return out | {camp for camp, d in gone_runs.of_commit(root).items() if d.get("retake") or d.get("release_again")}


# ---------------------------------------------------------------- --respond (the post step's red segment)

def slug_of(s):
    model = re.sub(r"[^a-z0-9]+", "", s["model"].lower())
    task = TASK_SLUG.get(s["task"]) or re.sub(r"[^a-z0-9]+", "-", s["task"].lower()).strip("-")
    return f"{model}-{s['backend'].lower()}-{task}"


def row_for(root, s, red_session):
    """(cells file, line, row byte for byte) of the cell in the cells file its red sitting ran
    (SESSION.json cells; the copy of its rows beside the records first), else in the file the page's definition comes from."""
    want = (s["platform"], s["arm"], s["model_id"], s["task"], s["ctx"], s["artifact_file"]) + prompt_of_record(s)
    ran, folder = red_session.get("cells"), red_session.get("campaign")
    for rel in (os.path.join(folder, list_copy.COPY) if ran and folder else None, ran, s["source"]):
        path = os.path.join(root, rel) if rel else None
        if not path or not os.path.isfile(path):
            continue
        for c in load_cells(path):
            if (c["platform"], c["arm"], c["model_id"], c["task"], c["context_tokens"],
                    c["opts"].get("file", "")) + prompt_key(c["opts"]) == want:
                with open(path) as fh:
                    return rel, c["line"], fh.read().split("\n")[c["line"] - 1].rstrip("\r")
    return None, None, None


def fmt_value(metric, v):
    return "?" if v is None else f"{v:.{METRIC_WORDS[metric][2]}f}"


def bisect_ref(label):
    """The LiteRT-LM ref of an engine label: a version tag as is, main@<sha> / main-<sha> as the sha;
    anything else (an artifact name, two builds in one session, no stamp) has none."""
    label = label or ""
    if re.fullmatch(r"v\d+(\.\d+)+", label):
        return label
    m = re.fullmatch(r"main[-@]([0-9a-f]{7,40})(\s.*)?", label)
    return m.group(1) if m else None


def bisect_command(root, entry, metric, good, bad, route, rid):
    """(command or None, why not, notes) for scripts/engine_bisect.py."""
    notes = []
    if not os.path.isfile(os.path.join(root, BISECT_TOOL)):
        return None, f"tooling not on this branch ({BISECT_TOOL})", notes
    if route == "none":
        return None, "no route: the bisect runs on a Developer Device Platform lab phone (Android only)", notes
    if metric not in BISECT_VERDICTS:
        return None, f"engine_bisect.py has no {VERDICT_WORD[metric]} verdict (decode or prefill only)", notes
    g, b = bisect_ref(good), bisect_ref(bad)
    if not g or not b:
        return None, f"no LiteRT-LM ref for the engine label {good if not g else bad!r}", notes
    if g == b:
        return None, f"both engine labels resolve to the same LiteRT-LM ref {g}", notes
    _, rt, _, _, opts = parse_line(entry["row"].split("#", 1)[0].strip())
    refused = [k for k in PROBE_REFUSED_OPTS if opts.get(k)]
    if entry["platform"] != "android" or rt != "litert-lm" or refused or opts.get("backend") == "npu":
        return None, ("the row is not one engine_bisect.py probes (an android litert-lm row without "
                      f"{', '.join(PROBE_REFUSED_OPTS)} and not backend=npu)"), notes
    if route == "ddp:m1q-36" and opts.get("backend") == "cpu":
        notes.append("the m1q-36 lab units started every 2026-10-15 run with policy6 at 3398 of 4742 MHz "
                     "(android/ddp/devices.json): the bisect measures all its builds under that ceiling, which "
                     "the alert's phone may not have had; a person picks the route")
    # by its id: the request holds the row's text, and a line number names another row once the list is written again
    return f"python3 {BISECT_TOOL} {rid} --route {route}", None, notes


def point_files(root, p, cache=None):
    """{model.sha256: {model.file, ...}} of a point's records (its sources, read under `root`), or {} when none of
    their files can be identified."""
    out = {}
    cache = {} if cache is None else cache
    for src in (p or {}).get("sources") or ():
        if src not in cache:
            path = os.path.join(root, src)
            cache[src] = []
            try:
                if record_conditions.mac_session_files(os.path.dirname(path)):
                    records = build_summary.file_records(path).values()
                else:
                    with open(path, encoding="utf-8") as fh:
                        records = [json.load(fh)]
                for d in records:
                    m = d.get("model") if isinstance(d, dict) else None
                    if isinstance(m, dict) and (sha := record_conditions.of_record(d, path)[0]):
                        name = os.path.basename(str(m.get("file") or ""))
                        cache[src].append((measured_files.model_sha256(sha), name))
            except (OSError, ValueError):
                pass
        for sha, name in cache[src]:
            out.setdefault(sha, set()).add(name)
    return out


def file_change(prev_files, files):
    """The model file between two points (point_files of each) -> None when it did not change or either side names
    no sha256, else {"from", "to"} (the sha256s, '+'-joined when a point ran two) and "same_name" (both points ran
    one file name: the bytes behind that name were replaced, as a Hub file replaced under its name is) and "names"."""
    if not prev_files or not files or set(prev_files) == set(files):
        return None
    names = sorted({n for v in prev_files.values() for n in v}), sorted({n for v in files.values() for n in v})
    return {"from": "+".join(sorted(prev_files)), "to": "+".join(sorted(files)),
            "same_name": len(names[0]) == 1 and names[0] == names[1], "names": [names[0], names[1]]}


def both_shas(fc):
    """The first twelve characters of both files' sha256."""
    return " -> ".join("+".join(x[:12] for x in side.split("+")) for side in (fc["from"], fc["to"]))


def other_file(fc):
    """OTHER_FILE, and which."""
    return f"{OTHER_FILE}: {both_shas(fc)}"


def file_change_text(fc):
    """file changed (<sha 12> -> <sha 12>, ...): the words a note and a withdrawn request carry."""
    how = (f"the same file name {fc['names'][0][0]} with other bytes: replaced under its name, as on the Hub"
           if fc["same_name"] else f"{'+'.join(fc['names'][0]) or '?'} -> {'+'.join(fc['names'][1]) or '?'}")
    return f"file changed ({both_shas(fc)}, {how})"


def judge(entry, s, retake_name, cfg, root=None):
    """Compare each queued metric with the original previous point and spread.

    With no saved spread, use the 5% threshold, including for older entries.
    With `root`, each compared metric also says whether the model file moved between the two points
    (file_change of their records' model.sha256, None when it did not or a side names none): a red
    that stays across a file change is not an engine build's alone (respond writes no request)."""
    pts = {p["campaign"]: p for p in s["points"]} if s else {}
    cache = {}
    p = pts.get(retake_name)
    out = []
    for m in entry["metrics"]:
        key, row = m["metric"], {"metric": m["metric"], "prev_campaign": m["prev_campaign"]}
        prev = pts.get(m["prev_campaign"])
        v, pv = regression_value(p, key), regression_value(prev, key)
        if s is None:
            row["why"] = "the cells files define this cell no more (its row changed after the retake was queued)"
        elif p is None:
            row.update(why="the retake sitting left no point of this cell", empty=True)
        elif v is None:
            row.update(why=f"the retake has no {VERDICT_WORD[key]} value ({p['status'].split(':', 1)[0]})", empty=True)
        elif pv is None:
            row["why"] = f"the previous point {m['prev_campaign']} has no value"
        elif said := next((f"in the {which} {q['cache_words']}" for which, q in (("retake", p), ("previous point", prev)) if q.get("cache_words")), ""):
            row["why"] = said
        elif p["prompt"] != prev["prompt"]:
            row["why"] = (f"the retake's prompt version is {prompt_word(p['prompt'])}, the previous point's "
                          f"{prompt_word(prev['prompt'])}")
        elif same_way.stamp_words(prev.get("harness"), p.get("harness")):
            row["why"] = f"the retake's harness is {p.get('harness')}, the previous point's {prev.get('harness')}"
        elif key == "decode_tps" and p["regime"] != prev["regime"]:
            row["why"] = f"the retake's regime is {p['regime']}, the previous point's {prev['regime']}"
        elif (note := same_way.step_note(prev, p, key)) and note["kind"] == "short prompt":
            row["why"] = note["said"]
        elif found := same_way.changes(prev, p, key):
            row["why"] = f"the retake was measured in another way than the previous point: {'. '.join(found)}"
        else:
            pct = diff_pct(v, pv, cfg["better"][key] == "higher")
            spread = m.get("spread")
            low = beyond_spread(pct, spread)
            # A later attempt still on hold cannot confirm or clear this late post.
            last = os.path.basename(entry.get("retake_campaign") or "")
            points = [q for q in s["points"] if q["campaign"] != last or last == retake_name]
            sure = low and confirmed(points, prev, p, key, pct, max(SPREAD_FLAG, spread or 0.0))
            row.update(pct=pct, value=v, prev_value=pv, spread=spread, red=sure, unconfirmed=low and not sure, engine=p["engine"],
                       prev_engine=prev["engine"], engine_changed=p["engine"] != prev["engine"],
                       build_changed=build_changed(p, prev),
                       captured=p["captured"])
            if root is not None:
                row["file_changed"] = file_change(point_files(root, prev, cache), point_files(root, p, cache))
        out.append(row)
    if any(r.get("red") for r in out):
        return "red-stays", out
    if any(r.get("unconfirmed") for r in out):      # low again, but not below every one of the newest sittings of the version before
        return "not-confirmed", out
    return ("cleared" if out and all("pct" in r for r in out) else "unjudged"), out


def draft_text(entry, req, judged, retake_name, profile):
    """The issue draft's skeleton, EN and JA: numbers, sittings, engines, the row, the commands."""
    m = next(r for r in judged if r["metric"] == req["metric"])
    red = next(x for x in entry["metrics"] if x["metric"] == req["metric"])
    words, unit, _ = METRIC_WORDS[req["metric"]]
    ja = METRIC_WORDS_JA[req["metric"]]
    g, b = req["good"], req["bad"]
    task = f"{TASK_LABEL.get(entry['task'], entry['task'])}, task {entry['task']}"
    where = (f"{entry['display']} ({entry['identifier']})" if entry.get("display") not in (None, entry["identifier"])
             else entry["identifier"])
    reproduce = f"./bench dashboard-job {entry['device']} --cells {req['retake_cells']} --suffix {req['retake_suffix']}"
    bis = f"`{req['command']}` (not started)" if req["command"] else f"none yet: {req['why_no_command']}"
    bis_ja = f"`{req['command']}`(未起動)" if req["command"] else f"まだなし: {req['why_no_command']}"
    prof = profile or "none for this cell (docs/dashboard-autopilot-v1.md section 8, profile)"
    prof_ja = profile or "この cell にはなし(docs/dashboard-autopilot-v1.md 8 節、profile)"
    en = [
        f"# Draft: LiteRT-LM {words} on {where}, {entry['model']} ({entry['backend']}, {task})",
        "",
        "<!-- written by scripts/regression_watch.py beside a bisect request; a person edits and posts it -->",
        "",
        "## EN",
        "",
        f"On {where}, LiteRT-LM {b} runs {entry['model']} on the {entry['backend']} backend ({task}) at "
        f"{fmt_value(req['metric'], red['value'])} {unit} {words}; LiteRT-LM {g} ran the same cells row at "
        f"{fmt_value(req['metric'], red['prev_value'])} {unit} ({fmt_pct(red['pct'])} %). A re-measurement in a sitting "
        f"of its own read {fmt_value(req['metric'], m['value'])} {unit} ({fmt_pct(m['pct'])} % against the {g} point).",
        "",
        f"- {g}: sitting {red['prev_campaign']}",
        f"- {b}: sitting {entry['red_campaign']} ({entry['captured']}), re-measured in {retake_name} ({m.get('captured', '?')})",
        f"- cells row: `{entry['row']}` ({entry['cells_file']} line {entry['line']})",
        f"- re-measure: `{reproduce}` (the anchor rows of matrices/anchors.cells, then the row above)",
        f"- commit range: {bis}",
        f"- per-op profile: {prof}",
        "",
        "## JA",
        "",
        f"{where} で、LiteRT-LM {b} の {entry['model']}({entry['backend']} backend、{task})の {ja} は "
        f"{fmt_value(req['metric'], red['value'])} {unit}、同じ cells 行の LiteRT-LM {g} は "
        f"{fmt_value(req['metric'], red['prev_value'])} {unit}({fmt_pct(red['pct'])} %)。別の sitting で測り直すと "
        f"{fmt_value(req['metric'], m['value'])} {unit}({g} の点に対して {fmt_pct(m['pct'])} %)。",
        "",
        f"- {g}: sitting {red['prev_campaign']}",
        f"- {b}: sitting {entry['red_campaign']}({entry['captured']})、測り直し {retake_name}({m.get('captured', '?')})",
        f"- cells 行: `{entry['row']}`({entry['cells_file']} {entry['line']} 行目)",
        f"- 測り直す command: `{reproduce}`(matrices/anchors.cells の anchor 行、続けて上の行)",
        f"- commit の範囲: {bis_ja}",
        f"- op 単位の profile: {prof_ja}",
    ]
    return "\n".join(en) + "\n"


AGAIN_NEXT = "measured again in the device's next session"
RESULT_WORDS = {"not-confirmed": UNCONFIRMED, "red-stays": "the drop is there again", "cleared": "the drop did not come back", "unjudged": "it decides nothing"}


def fell_again(x, s, retakes, better):
    """(the day on which it was back, what the number was before its first fall, with the usual spread then) of a drop on the same build whose
    number had fallen before and had come back since, else None. That fall was past the usual spread and queued a retake; back = one shown session
    of the same version within 5% of the number before the FIRST fall, so half way up is no recovery. That number is also what the drop is
    held against, with the usual spread from before the first fall (the falls and recoveries themselves would widen it): one that had only
    come back higher than it ever was has not fallen again. Any other drop on the same build is told to nobody."""
    earlier = [e for e in retakes if tuple(e.get("series") or ()) == series_key(s) and e.get("engine") == x["engine"] and not e.get("pair")]
    if not earlier:
        return None
    shown = [p for p in s["points"] if p["shown"]]
    at = {p["campaign"]: n for n, p in enumerate(shown)}
    now, metric = at.get(x["campaign"], 0), x["metric"]
    higher, told = better[metric] == "higher", []
    for e in earlier:
        fall = at.get(e.get("red_campaign"), now)
        for m in e.get("metrics", []) if fall < now else ():
            first = m.get("first") or {"value": m["prev_value"], "spread": m.get("spread")}
            # one with a "first" was told as a fall, however little it lost since the night before
            if (m["metric"] == metric and (m.get("first") or beyond_spread(m["pct"], first["spread"]))
                    and beyond_spread(diff_pct(x["value"], first["value"], higher), first["spread"])):
                told.append((fall, first))
    if not told:
        return None
    (fall, first), p = max(told, key=lambda one: one[0]), shown[now]
    alike = ("engine", "prompt", "harness", *(["regime"] if metric == "decode_tps" else []))
    for q in same_file(p, shown[fall + 1:now]):
        value = regression_value(q, metric)
        if value is not None and all(q[k] == p[k] for k in alike) and diff_pct(value, first["value"], higher) >= -SPREAD_FLAG:
            return q["captured"], first
    return None


BY_HAND = "started by hand: "


def by_hand(entry, older, newer, metrics):
    """The command with which a person has two versions measured in turns on the file of a row, or ""."""
    metric = next((m for m in metrics if m in BISECT_VERDICTS), None)
    opts = parse_line(entry["row"].split("#", 1)[0].strip())[4]
    if (entry["platform"] != "android" or not metric or not (bisect_ref(older) and bisect_ref(newer)) or opts.get("backend") == "npu"
            or any(opts.get(k) for k in PROBE_REFUSED_OPTS)):
        return ""
    return (f"{BY_HAND}./bench bisect {entry['cells_file']}:{entry['line']} --good {older} --bad {newer} "
            f"--metric {VERDICT_WORD[metric]} --route adb:{entry['device']}")


WHERE_PAIR = "the answer stands in ./bench digest and on the history page, as measured side by side, and in no series of the dashboard page"


def judge_pair(e, s, payload, ask, now=None):
    """What ./bench digest says of the two versions of a pair, in e["judged"] -> its note. Without a number of one of them it is measured again."""
    older, newer = e["pair"]["older"], e["engine"]
    point = next((p for p in s["points"] if p["campaign"] == payload), None) if s else None
    if point and point["engine"] != newer:      # the pin moved since the drop was seen: this session says nothing of `newer`
        hand = by_hand(e, older, newer, [m["metric"] for m in e["metrics"]])
        e.update(judged=[], status="superseded", superseded=f"{point['engine']} ran beside {older}, not {newer}")
        return f"retake {e['id']}: {e['superseded']}: no answer for {newer}" + (f", {hand}" if hand else "")
    found = []
    for m in e["metrics"]:
        value = regression_value(point, m["metric"])
        said = ask(s, payload, point["engine"], m["metric"], value, older) if ask and value is not None else None
        if said and said.get("beside"):
            found.append({"metric": m["metric"], "said": said})
    e["judged"] = found
    hand = by_hand(e, older, newer, [m["metric"] for m in e["metrics"]])
    if not found:
        left = newer if all(regression_value(point, m["metric"]) is None for m in e["metrics"]) else older
        why = f"{left} left no number in its session" if ask else "./bench digest gave no answer"
        again = measure_again(e, payload, why, now) if ask else ""
        return (f"retake {e['id']}: no pair of {older} and {newer} on one file came of it: {why}" + (f", {again}" if again else "")
                + (f", {hand}" if hand else ""))
    more = f", {hand}" if hand and any(f["said"]["worse"] or f["said"]["word"] == "not decided yet" for f in found) else ""
    return (f"retake {e['id']}: {newer} beside {older} on one file: " + ", ".join(f"{VERDICT_WORD[f['metric']]} {f['said']['words']}" for f in found)
            + f" (./bench digest, measured side by side){more}")


PLAIN = {"decode_tps": "reply speed", "prefill_tps": "prompt speed", "mem_peak_mb": "memory"}


PAIR_CLEARED = datetime.timedelta(days=2)       # how long a pair without a change is told: whoever heard of the fall hears its end, and has nothing to do
PAIR_NIGHTS = 2         # nights of a pair at most: what one night leaves open a second one can decide, and then the answer stands
NIGHT_APART = datetime.timedelta(hours=12)      # two sessions nearer than this are one night (changed.nights)


def second_night(e, payload, now=None):
    """A judged pair that ./bench digest leaves open runs once more, on another night -> the words for the note, "" where its answer stands.
    A session that gave an answer is no failed attempt: it moves with its attempts into e["pair"]["nights"], so the next night has all of
    its tries. The same session looked at twice counts once."""
    if not any(f["said"]["word"] == "not decided yet" for f in e["judged"]):
        return ""
    now, nights = now or datetime.datetime.now(), e["pair"].setdefault("nights", [])
    if payload not in [n["session"] for n in nights]:
        nights.append({"session": payload, "at": now_text(now), "judged": e["judged"], "attempts": e.pop("attempts", [])})
        e["not_before"] = now_text((parse_now(e.get("ended")) or now) + NIGHT_APART)      # its end: a sitting can be judged by hand hours later
    if len(nights) >= PAIR_NIGHTS or os.path.basename(e.get("retake_campaign") or payload) != payload:      # the second one has run already
        return ""
    e["status"] = "pending"
    return "measured once more on another night"


def pair_words(found):
    """The answer of a pair in plain words: 'reply speed slower than with v1.4.0, needs more memory than with v1.4.0'."""
    return ", ".join(("needs" if f["said"]["words"].startswith(("more memory", "less memory")) else PLAIN[f["metric"]]) + f" {f['said']['words']}" for f in found)


def moved_words(metrics):
    """'the 29 % fall in prompt speed and the 8 % rise in memory': what stood between the two model files before the pair ran."""
    return " and ".join(f"the {abs(m['value'] / m['prev_value'] - 1) * 100:.0f} % {'fall' if m['value'] < m['prev_value'] else 'rise'} in {PLAIN[m['metric']]}" for m in metrics)


def open_pairs(entries, root, now=None):
    """The pairs of versions among `entries` (retakes.json) that wait for their session, those that found the newer version worse, or nothing
    yet, in the last RETAKE_MAX_AGE_DAYS, and for PAIR_CLEARED those that did not find it worse -> [{"id", "words", "command", "then"}], for who reads ./bench digest or the morning report. "command"
    is for a person, those that have one come first; without one nobody has to do anything: the next session runs the pair."""
    now, out = now or datetime.datetime.now(), []
    for e in entries:
        if not e.get("pair"):
            continue
        older, newer, command, then = e["pair"]["older"], e["engine"], "", ""
        where = f"{e['model']} on the {e['display']}, {e['backend']} ({TASK_LABEL.get(e['task'], e['task'])}): LiteRT-LM"
        found, since_judged = e.get("judged") or [], now - (parse_now(e.get("judged_at")) or now)
        said = pair_words(found)
        if e.get("status") == "pending":
            label, since = missing_build(root, e), parse_now(e.get("created")) or now
            fell = " and ".join(f"{PLAIN[m['metric']]} {'fell' if m['value'] < m['prev_value'] else 'rose'} by {abs(m['value'] / m['prev_value'] - 1) * 100:.0f} %"
                                for m in e["metrics"])
            when = "once more, on another night" if e["pair"].get("nights") else "in its next session"
            words = (f"{where} {older} and {newer} run side by side on one model file {when}" + (f", so far: {said}" if said else
                     f"; {fell} between them, and the model file was another one"))
            if label:
                words += f". The build {label} is not on this computer; the evening step fetches it"
                if now - since >= datetime.timedelta(days=1):       # an evening went by
                    words, command, then = f"{words}, and did not", get_build(root, label), "the pair runs in the next session of that phone"
        elif e.get("status") == "done" and any(f["said"]["worse"] or f["said"]["word"] == "not decided yet" for f in found) \
                and since_judged < datetime.timedelta(days=RETAKE_MAX_AGE_DAYS):
            words = f"{where} {newer} beside {older} on one model file: {said}"
            command = by_hand(e, older, newer, [m["metric"] for m in e["metrics"]]).removeprefix(BY_HAND)
            then = "it looks for the change behind it: first it says its plan and the minutes, then it takes the phone; with --dry-run it says them only"
        elif e.get("status") == "done" and found and since_judged < PAIR_CLEARED and not any(f["said"]["worse"] or f["said"]["word"] == "not decided yet" for f in found):
            before = [m for m in e["metrics"] if m["metric"] in [f["metric"] for f in found]]
            words = (f"{where} {newer} beside {older} on one model file: {said}; {moved_words(before)} between the two model files "
                     f"{'does' if len(before) == 1 else 'do'} not come from the version")
        else:
            continue
        out.append({"id": e["id"], "words": words, "command": command, "then": then})
    return sorted(out, key=lambda x: not x["command"])


def day_words(captured):
    d = datetime.date.fromisoformat(captured)
    return f"{d.day} {d:%b}"


def drop_note(x):
    """One drop in a note: how far, against which session, and what ./bench digest says of it. A note has no semicolon: they stand between notes."""
    said = other_file(x["file_changed"]) if x.get("file_changed") else said_of(x)["words"]
    if x.get("recovered"):
        said = (said if said_of(x)["worse"] else "not decided yet") + f", it had recovered on {day_words(x['recovered'])}"
    return f"{VERDICT_WORD[x['metric']]} {fmt_pct(x['pct'])} % vs {x['prev_campaign']} ({said})"


def respond(doc, sitting, root, state_dir, cfg, now=None, dry=False, device=None, ask=None):
    """Queue drops past 5% unless the build is the same (but see fell_again). Judge retakes for bisect requests.

    With a device identifier, queue and judge only that device's entries. ask: what say() gave, for the words about a retake.
    """
    now = now or datetime.datetime.now()
    date = now.strftime("%Y-%m-%d")
    names = [os.path.basename(os.path.normpath(d)) for d in sitting]
    sessions = {n: read_session(root, n) for n in names}
    key = next((s.get("device_key") for s in sessions.values() if s.get("device_key")), None)
    retake_ids = [i for s in sessions.values() for i in ((s.get("retake") or {}).get("ids") or [])]
    is_retake = bool(retake_ids) or any(RETAKE_DIR_RE.search(n) for n in names)
    by_key = {series_key(s): s for s in doc["series"]}
    out = {"queued": [], "judged": [], "requests": [], "notes": []}
    mine = [x for x in drop_points(doc["series"]) if x["campaign"] in names and device in (None, x["device"])]
    with state_lock(state_dir):
        retakes, requests = load_state(state_dir, RETAKES), load_state(state_dir, REQUESTS)
        if is_retake:
            payload = next((n for n in names if sessions[n].get("phase") == "payload"
                            and (sessions[n].get("retake") or not retake_ids)), None)
            entries = [e for e in retakes if e.get("id") in retake_ids]
            targets = [e for e in entries if device is None or e["series"][0] == device]
            for i in retake_ids:
                if i not in [e.get("id") for e in entries]:
                    out["notes"].append(f"retake {i}: not in {RETAKES}, not judged")
            target_keys = {tuple(e["series"]) for e in targets}
            reds = [x for x in mine if x["verdict"] == "regression" and not x["file_changed"]]
            for x in reds:
                if series_key(x) not in target_keys:
                    out["notes"].append(f"a drop in this retake sitting on a cell it did not target: {x['device']} "
                                        f"{x['model']} {x['backend']} {x['task']} {drop_note(x)}, logged: a retake sitting queues no retake")
            if not retake_ids and reds:
                out["notes"].append(f"{len(reds)} drops in a retake sitting without a queued retake (by hand): logged")
            for e in targets:
                last = os.path.basename(e.get("retake_campaign") or "")
                if last not in ("", payload) and judged_since(e):       # this sitting was held, and is posted after its second one
                    out["notes"].append(f"retake {e['id']}: its later session {last} is judged already, this one changes nothing")
                    continue
                s = by_key.get(tuple(e["series"]))
                if e.get("pair"):
                    out["notes"].append(judge_pair(e, s, payload, ask, now))
                    e.update(result="pair", judged_at=now_text(now), **({"status": "done"} if e["judged"] else {}))
                    if again := second_night(e, payload, now):
                        out["notes"][-1] += f", {again}"
                    out["judged"].append({"id": e["id"], "result": "pair", "metrics": e["judged"]})
                    continue
                result, judged = judge(e, s, payload, cfg, root=root)
                e.update(result=result, judged=judged, judged_at=now_text(now), retake_campaign=e.get("retake_campaign")
                         or (f"results/raw/{payload}" if payload else None))
                staying = [r for r in judged if r.get("red")]
                for r in judged:
                    if "pct" in r and ask:
                        r["said"] = ask(s, payload, r["engine"], r["metric"], r["value"], r["prev_engine"])
                text = ", ".join(drop_note(r) + (f": {UNCONFIRMED}" if r["unconfirmed"] else "") if "pct" in r else f"{VERDICT_WORD[r['metric']]}: {r['why']}" for r in judged)
                empty = [f"{VERDICT_WORD[r['metric']]}: {r['why']}" for r in judged if r.get("empty")] if result == "unjudged" else []
                again = measure_again(e, payload, ", ".join(empty), now) if empty else ""
                if not empty:       # judged now, also where its sitting was held before
                    e["status"] = "done"
                out["judged"].append({"id": e["id"], "result": result, "metrics": judged})
                out["notes"].append(f"retake {e['id']}: {RESULT_WORDS[result]}: {text}" + (f", {again}" if again else ""))
                if result != "red-stays":
                    continue
                # the model file first: a red that stays across a change of the file's bytes (the records'
                # hashes) cannot be attributed to a change of engine alone.
                moved = next((r["file_changed"] for r in staying if r.get("file_changed")), None)
                if moved:
                    e["file_changed"] = moved
                    out["notes"].append(f"retake {e['id']}: {RESULT_WORDS[result]}, {file_change_text(moved)}: not an engine "
                                        "build change alone, no bisect request")
                    continue
                changed = [r for r in staying if r["engine_changed"]]
                if not changed:
                    why = (f"{RESULT_WORDS[result]} after an artifact change at the same engine label ({staying[0]['engine']})"
                           if any(r["build_changed"] is True for r in staying)
                           else f"{RESULT_WORDS[result]} on the same engine label ({staying[0]['engine']})")
                    out["notes"].append(f"retake {e['id']}: {why}, no bisect request")
                    continue
                pick = next((r for r in changed if r["metric"] in BISECT_VERDICTS), changed[0])
                route = BISECT_ROUTE.get(e["device"], "none") if e["platform"] == "android" else "none"
                rid = f"{date}-{e['device']}-{e['slug']}"
                cmd, why, cmd_notes = bisect_command(root, e, pick["metric"], pick["prev_engine"], pick["engine"], route, rid)
                # the id holds the day: the same second run looked into again on a later one asks nothing new
                there = next((r.get("id") for r in requests if r.get("id") == rid or payload and r.get("retake_campaign") == f"results/raw/{payload}"
                              and list(r.get("series") or ()) == list(e["series"])), None)
                if there:
                    out["notes"].append(f"bisect request {there}: already written")
                    continue
                prof_dir = os.path.join(root, "results", "raw", payload or "", "profiles", "PROFILE.md")
                profile = f"results/raw/{payload}/profiles/PROFILE.md" if payload and os.path.isfile(prof_dir) else None
                req = {"id": rid, "device": e["device"], "identifier": e["identifier"], "platform": e["platform"],
                       "model": e["model"], "backend": e["backend"], "arm": e["arm"], "task": e["task"],
                       "series": e["series"], "cells_file": e["cells_file"], "line": e["line"], "row": e["row"],
                       "metric": pick["metric"], "metrics_red": [r["metric"] for r in staying],
                       "good": pick["prev_engine"], "bad": pick["engine"],
                       "good_campaign": pick["prev_campaign"], "red_campaign": e["red_campaign"],
                       "retake_campaign": f"results/raw/{payload}" if payload else None,
                       "pct": pick["pct"], "red_pct": next(x["pct"] for x in e["metrics"] if x["metric"] == pick["metric"]),
                       "verdict": f"speed:{VERDICT_WORD[pick['metric']]}<=-{SPREAD_FLAG:g}%", "route": route,
                       "tooling": "present" if os.path.isfile(os.path.join(root, BISECT_TOOL)) else "not on this branch",
                       "command": cmd, "why_no_command": why, "notes": cmd_notes,
                       "retake_cells": e.get("retake_cells") or f"logs/dashboard-job/retake-<date>-{e['device']}.cells",
                       "retake_suffix": e.get("retake_suffix") or f"retake-{e['slug']}",
                       "draft": f"logs/dashboard-job/regression-{date}-{e['slug']}.md",
                       "created": now_text(now), "status": "pending"}
                requests.append(req)
                out["requests"].append(req)
                tool = "" if cmd else f" ({why})"
                out["notes"].append(f"bisect request {rid}: {req['good']} -> {req['bad']}, {req['verdict']}, route "
                                    f"{route}{tool}")
                if not dry:
                    with open(os.path.join(state_dir, f"regression-{date}-{e['slug']}.md"), "w") as fh:
                        fh.write(draft_text(e, req, judged, payload, profile))
        else:
            for x in mine:
                if x["build_changed"] is False and (back := fell_again(x, by_key[series_key(x)], retakes, cfg["better"])):
                    x["recovered"], x["first"] = back
            mine = [x for x in mine if x["build_changed"] is not False or x.get("recovered")]
            for x in mine:
                if x["note"] and x["note"]["kind"] != "programs":
                    if said_of(x).get("never"):
                        out["notes"].append(f"{x['device']} {x['model']} {x['backend']} {x['task']} {drop_note(x)}: no retake ({said_of(x)['words']})")
                        continue
                    out["notes"].append(f"{x['device']} {x['model']} {x['backend']} {x['task']} {VERDICT_WORD[x['metric']]} {fmt_pct(x['pct'])} % "
                                        f"in {x['campaign']}: {x['note']['said']}, no retake"
                                        + (f": it would run {x['engine']} again. Start {x['prev_engine']} on this system to know" if x["note"]["kind"] in same_way.WAITS else ""))
            mine = [x for x in mine if not x["note"] or x["note"]["kind"] == "programs"]
            for x in mine:
                if x["note"] and x["note"]["kind"] != "programs":
                    out["notes"].append(f"{x['device']} {x['model']} {x['backend']} {x['task']} {VERDICT_WORD[x['metric']]} {fmt_pct(x['pct'])} % "
                                        f"in {x['campaign']}: {x['note']['said']}, no retake"
                                        + (f": it would run {x['engine']} again. Start {x['prev_engine']} on this system to know" if x["note"]["kind"] in same_way.WAITS else ""))
            mine = [x for x in mine if not x["note"] or x["note"]["kind"] == "programs"]
            for x in mine:
                if not x["current"]:
                    out["notes"].append(f"{x['device']} {x['model']} {x['backend']} {x['task']} {drop_note(x)} in {x['campaign']}: "
                                        "not its cell's newest sitting, no retake")
            grouped = collections.OrderedDict()
            for x in mine:
                if x["current"]:
                    grouped.setdefault((series_key(x), x["campaign"], bool(x["file_changed"])), []).append(x)
            for (skey, camp, other_file), drops in grouped.items():
                s = by_key[skey]
                desc = f"{s['device']} {s['model']} {s['backend']} {s['task']} " + ", ".join(map(drop_note, drops))
                older, newer = drops[0]["prev_engine"], drops[0]["engine"]
                if other_file and all(said_of(x).get("never") for x in drops):
                    out["notes"].append(f"{desc}: no retake ({said_of(drops[0])['words']})")
                    continue
                if other_file and older == newer:       # a retake runs the new file again and can decide nothing
                    out["notes"].append(f"{desc}: no retake")
                    continue
                prevs = {x["prev_campaign"] for x in drops}
                dup = next((e for e in retakes if tuple(e.get("series") or ()) == skey
                            and e.get("status") in ("pending", "done")
                            and prevs & {m["prev_campaign"] for m in e.get("metrics", [])}), None)
                if dup:
                    out["notes"].append(f"{desc}: retake {dup['id']} ({dup['status']}) covers it")
                    continue
                camp_key = (sessions.get(camp) or {}).get("device_key") or key
                if not camp_key:
                    out["notes"].append(f"{desc}: no device key in the sitting's SESSION.json, no retake")
                    continue
                cells_file, line, row = row_for(root, s, sessions.get(camp) or {})
                if row is None:
                    out["notes"].append(f"{desc}: no cells row found for the cell, no retake")
                    continue
                rid, n = f"{date}-{camp_key}-{slug_of(s)}", 2
                while any(e.get("id") == rid for e in retakes):
                    rid, n = f"{date}-{camp_key}-{slug_of(s)}-{n}", n + 1
                e = {"id": rid, "slug": slug_of(s), "device": camp_key, "identifier": s["device"],
                     "display": (sessions.get(camp) or {}).get("device_display") or s["device"], "platform": s["platform"],
                     "model": s["model"], "backend": s["backend"], "arm": s["arm"], "model_id": s["model_id"],
                     "task": s["task"], "ctx": s["ctx"], "artifact_file": s["artifact_file"], "series": list(skey),
                     "cells_file": cells_file, "line": line, "row": row, "red_campaign": camp,
                     "captured": drops[0]["captured"], "engine": drops[0]["engine"],
                     "metrics": [{k: x[k] for k in ("metric", "pct", "value", "prev_campaign", "prev_value",
                                                    "prev_engine", "engine_changed", "build_changed", "regime",
                                                    "spread", "spread_from", "spread_n", "verdict")}
                                 | {k: x[k] for k in ("said", "recovered", "first") if x.get(k)} for x in drops],
                     "created": now_text(now), "status": "pending"}
                again = f"{AGAIN_NEXT} (retake {rid} queued)"
                if other_file:      # the two numbers say nothing of the versions: only both on one file do
                    second, why = pair_row(root, row, older)
                    if not second:
                        hand = by_hand(e, older, newer, [x["metric"] for x in drops])
                        out["notes"].append(f"{desc}: no retake ({why}), no pair with the same file exists yet" + (f", {hand}" if hand else ""))
                        continue
                    e["pair"] = {"row": second, "older": older}
                    label = missing_build(root, e)
                    once = f" once the build {label} is on this computer (the evening step fetches it, by hand: {get_build(root, label)})" if label else ""
                    again = f"{older} runs beside {newer} on this file in the device's next session (retake {rid} queued){once}, {WHERE_PAIR}"
                _, words = beside_it(root, s["platform"], e)
                if words:       # for whoever opens this file: the retake makes its list anew
                    e["together"] = words
                retakes.append(e)
                out["queued"].append(e)
                out["notes"].append(f"{desc}: {again}")
        if not dry:
            save_state(state_dir, RETAKES, retakes)
            save_state(state_dir, REQUESTS, requests)
    if not out["notes"]:
        out["notes"].append(f"no drop eligible for a retake in these runs ({sum(1 for x in doc['red'] if not x['file_changed'])} red on the page)")
    return out


# ---------------------------------------------------------------- main

def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", default=ROOT, help="the bench tree whose SESSION.json files, matrices and "
                                                 "schedule are read (default: this checkout)")
    ap.add_argument("--summary", help="device-runs.csv (default: <root>/results/summary/device-runs.csv)")
    ap.add_argument("--definitions", default=DEFINITIONS, help="the page's constants (default: %(default)s)")
    ap.add_argument("--compare", metavar="REGRESSION_JSON", help="the page's regression.json: exit 1 unless it matches")
    ap.add_argument("--json", metavar="OUT", help="write the series, the red points, the comparison, the response")
    ap.add_argument("--markdown", metavar="OUT", help="write all drops past the threshold as a table")
    ap.add_argument("--device", metavar="KEY", help="one device: its schedule.json key")
    ap.add_argument("--respond", nargs="+", metavar="DIR", help="the post step: this sitting's campaign dirs")
    ap.add_argument("--state-dir", default=STATE_DIR, help="retakes.json, bisect-requests.json and the drafts "
                                                           "(default: %(default)s)")
    ap.add_argument("--dry-run", action="store_true", help="with --respond: write no state")
    args = ap.parse_args(argv)
    try:
        root = os.path.abspath(args.root)
        cfg = load_definitions(args.definitions)
        doc = compute(root, args.summary or os.path.join(root, "results", "summary", "device-runs.csv"), cfg)
        ask = say(doc, root, args.respond or ())
        ident = None
        if args.device:
            keys = load_schedule(os.path.join(root, "ops", "dashboard-v1", "schedule.json")).get("devices", {})
            if args.device not in keys:
                raise Config(f"unknown device key {args.device!r}; known: {sorted(keys)}")
            ident = keys[args.device]["identifier"]
            doc["red"] = [x for x in doc["red"] if x["device"] == ident]
        resp = (respond(doc, args.respond, root, os.path.abspath(args.state_dir), cfg, dry=args.dry_run, device=ident, ask=ask)
                if args.respond else None)
    except Config as e:
        print(f"regression_watch: {e}", file=sys.stderr)
        return 2
    cmp = None
    if args.compare:
        try:
            with open(args.compare, encoding="utf-8") as fh:
                page_doc = json.load(fh)
        except (OSError, ValueError, RecursionError) as e:
            cmp = {"equal": False, "older_rule": False, "unreadable": str(e)}
        else:
            followed, moved = (doc, 0) if page_shape_error(page_doc) else with_page_files(doc, page_doc, cfg)
            cmp = dict(compare(followed, page_doc, ident), file_breaks=moved)
    print(summary_line(doc))
    if doc["meta"].get("digest_error"):
        print(f"  no verdict of ./bench digest: {doc['meta']['digest_error']}")
    for x in drop_points(doc["series"]):
        if ident is not None and x["device"] != ident:
            continue
        label, words = ("file", other_file(x["file_changed"]) + " (not compared)") if x["file_changed"] else (said_of(x)["word"], said_of(x)["words"])
        if not x["file_changed"] and x["verdict"] == "unconfirmed" and label == "no verdict" and not doc["meta"].get("digest_error"):
            label = "unconfirmed"
        print(f"  {label}  {x['device']} | {x['model']} | {x['task']} | {x['backend']} | {x['campaign']} | "
              f"{VERDICT_WORD[x['metric']]} {fmt_pct(x['pct'])} % vs {x['prev_campaign']} | "
              f"engine {x['prev_engine']} -> {x['engine']}{' (build changed)' if x['build_changed'] else ''}"
              f"{'' if x['current'] else ' | not the cell newest'} | {words}{' | red on the page' if on_page(x) else ''}")
    for b in doc.get("prompt_breaks", []):
        print(f"  prompt  {b['device']} | {b['model']} | {b['task']} | {b['backend']} | {b['campaign']} | "
              f"prompt {prompt_word(b['prev_prompt'])} -> {prompt_word(b['prompt'])} (not compared)")
    for b in doc.get("harness_breaks", []):
        print(f"  harness  {b['device']} | {b['model']} | {b['task']} | {b['backend']} | {b['campaign']} | "
              f"harness {b['prev_harness']} -> {b['harness']} (not compared)")
    if cmp is not None:
        print(f"compare with {args.compare}: {compare_line(cmp)}")
        if cmp.get("file_breaks"):
            print(f"  the page takes another earlier sitting where the model file changed: {cmp['file_breaks']} comparisons follow it")
    if cmp is not None and not (cmp["older_rule"] or cmp.get("unreadable")):
        for side, rows in (("only in the bench", cmp["only_bench"]), ("only in the page", cmp["only_page"])):
            for x in rows:
                print(f"  {side}: {x['device']} {x['model']} {x['task']} {x['backend']} {x['campaign']} "
                      f"{VERDICT_WORD.get(x['metric'], x['metric'])} {fmt_pct(x['pct'])}")
        for d in cmp["pct_differs"]:
            print(f"  pct differs: {' '.join(str(k) for k in d['key'] if k)}: bench {fmt_pct(d['bench'])}, "
                  f"page {fmt_pct(d['page'])}")
    if resp is not None:
        for n in resp["notes"]:
            print(f"  respond: {n}" + (" [dry-run: not written]" if args.dry_run else ""))
    if args.json:
        with open(args.json, "w") as fh:
            json.dump(dict(doc, compare=cmp, respond=resp), fh, indent=1, ensure_ascii=False, default=str)
            fh.write("\n")
    if args.markdown:
        with open(args.markdown, "w") as fh:
            fh.write(markdown(doc, cmp, resp, ident))
    return 1 if cmp is not None and not cmp["equal"] else 0


if __name__ == "__main__":
    sys.exit(main())

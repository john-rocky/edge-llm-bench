#!/usr/bin/env python3
"""Device- and network-free selftest of scripts/regression_watch.py and the job's retake sitting (CI).

A temp bench tree (cells files, schedule.json, SESSION.json files, a synthetic
results/summary/device-runs.csv) and its own definitions file stand in for the page's constants.
Pins:

  (a) drop verdicts: the strict threshold, build identity, ordinary spread, decode compared
      within its regime only (a protocol cell's cold sitting is never the warm one's previous
      point), one point a day (the day's newest sitting shown, the other hidden and never red),
      engine_changed, a lower-is-better metric as a rate, a lab unit's stand-in rows, a sitting
      SESSION.json refused and a campaign that is not a weekly sitting all left out; --compare
      exit 0 on the same red set and 1 with the difference named; the prompt version cuts a series
      as the regime does (a -20 % first point on a new task text is not compared, prompt_changed,
      listed "prompt none -> <version>"; the next point compares within the version and gets its drop verdict;
      a retake on another version than its previous point is not judged); the harness stamp cuts a
      series the same way (harness_changed, "harness <old> -> <new>", a retake across it not judged)
  (a4) a drop on the same build queues a retake only where the number had fallen before, on a changed build, and one
      night since then stood within 5 % of what it was before that first fall: told with the day of the recovery
  (b) a regression or unjudged drop at its cell's newest sitting -> one pending retake whose row is the cells
      file's line byte for byte; the same sitting again adds none; a red point a newer sitting has
      replaced adds none; the job's close marks it done (exit 0) or counts the attempt (abandoned
      after two); a pending retake past seven days expires
  (c) the job: auto takes a device whose weekly set is done when a retake of it is pending, and
      it goes before a device whose weekly set is pending; a retake sitting is not the week's
      session; a dry-run sitting prints the retake's bench matrix line (campaign …-retake-<slug>)
      before the weekly set's, over a generated cells file (the platform's anchor rows, then the
      retake row byte for byte), the profile pair for an android native-benchmark row; no pending
      retake, no retake line (fake adb, as dashboard_job_selftest.py)
  (d) a retake still red against the red point's own previous point on another engine -> one
      bisect request (route ddp:m1q-36 for the Galaxy S26, none for the Mac; the command only when
      scripts/engine_bisect.py is in the tree); on a later UTC day than the red point too; the same
      engine, or a retake back within the line, -> no request
  (e) the draft beside a request: EN and JA, the numbers and the row, no refused word
  (f) a retake still red against a previous point whose records name another model.sha256 (the file replaced under
      its name, the engine changed too) -> no request and no draft, the note "file changed (<sha> -> <sha>, ...)";
      the same sha256 on both points, or a point whose records name none -> the engine rule as before

  python3 scripts/regression_watch_selftest.py     # exit 0 = pass
"""
import argparse
import contextlib
import csv
import datetime
import io
import json
import os
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import changed as changed_rule  # noqa: E402
import regression_watch as rw  # noqa: E402
from regression_rule import apply_verdicts, build_changed, change_verdict  # noqa: E402

_fails = []

COLUMNS = ["source", "campaign", "platform", "timestamp", "runtime", "schema_version", "engine_version",
           "engine_artifact", "model_id", "model_file", "model_sha256", "quantization", "task", "prompt_version", "harness_stamp", "decode_tps",
           "decode_tps_wall",
           "prefill_tps", "prompt_tokens", "gen_tokens", "ttft_ms", "mem_footprint_median_mb",
           "mem_resident_median_mb", "energy_j_per_tok", "thermal_initial", "thermal_final", "battery_state",
           "cold_run", "first_ever", "context_tokens", "device", "os_version", "mem_footprint_peak_mb",
           "mem_resident_peak_mb", "text_check", "cpu_capped", "cpu_max_freq", "backend_registered",
           "cpu_cap_drop_pct", "security_patch"]
SYSTEMS = {"android": ("16", "2026-08-05"), "ios": ("27.2 (24C100)", ""), "mac": ("Version 27.0 (Build 26A428)", "")}
GEMMA, QWEN = "litert-community/gemma-4-E2B-it-litert-lm", "litert-community/Qwen3-0.6B"
# the text file's rows; the CPU row with doubled spaces and a comment, to pin "byte for byte"
CPU_ROW = ("android litert-lm  litert-community/gemma-4-E2B-it-litert-lm short-chat backend=cpu  cooldown=300 "
           "file=gemma-4-E2B-it.litertlm   # the E2B CPU row")
TEXT_CELLS = "\n".join([
    "# selftest text rows",
    "android llama.cpp unsloth/Qwen3-0.6B-GGUF short-chat anchor=1 runs=3 file=Qwen3-0.6B-Q4_K_M.gguf",
    CPU_ROW,
    "android litert-lm litert-community/gemma-4-E2B-it-litert-lm short-chat backend=gpu cooldown=300 "
    "file=gemma-4-E2B-it.litertlm",
    "mac litert-lm litert-community/Qwen3-0.6B short-chat",
]) + "\n"
PROTO_ROW = ("android litert-lm litert-community/Qwen3-0.6B native-benchmark-1024x256 backend=gpu "
             "file=qwen3_0_6b_mixed_int4.litertlm context-tokens=2048")
PROTO_CELLS = PROTO_ROW + "\n"
ANCHORS = "\n".join([
    "# selftest anchors",
    "mac mlx-swift mlx-community/Qwen3-0.6B-4bit short-chat anchor=1 runs=3",
    "mac litert-lm litert-community/Qwen3-0.6B short-chat anchor=1 runs=3",
    "android litert-lm litert-community/Qwen3-0.6B short-chat anchor=1 runs=3 backend=gpu engine-build=v0.21.0-pregpu file=Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm",
    "android llama.cpp unsloth/Qwen3-0.6B-GGUF short-chat anchor=1 runs=3 file=Qwen3-0.6B-Q4_K_M.gguf",
]) + "\n"


def ok(cond, msg):
    print(("  ok  " if cond else "  FAIL ") + msg)
    if not cond:
        _fails.append(msg)


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as fh:
        fh.write(text)


def runs(camp, device, plat, arm, mid, task, day, hour, engine, decode, prefill, mem, n=3, warm=0, ctx="", month=9):
    """n cold runs (Android) or one cold run then `warm` warm runs, two minutes apart in 2026 UTC."""
    out = []
    kinds = ["True"] * n if not warm else ["True"] + ["False"] * warm
    for i, cold in enumerate(kinds):
        ts = datetime.datetime(2026, month, day, hour, 2 * i, tzinfo=datetime.timezone.utc)
        r = dict.fromkeys(COLUMNS, "")
        r.update(campaign=f"results/raw/{camp}", platform=plat, timestamp=ts.strftime("%Y-%m-%dT%H:%M:%SZ"),
                 runtime=arm, engine_version=engine, model_id=mid, task=task, decode_tps=str(decode),
                 prefill_tps=str(prefill), mem_resident_peak_mb=str(mem), mem_footprint_peak_mb="",
                 mem_resident_median_mb=str(mem - 50), cold_run=cold, first_ever="False", thermal_initial="nominal",
                 device=device, context_tokens=ctx, quantization="int4", **dict(zip(("os_version", "security_patch"), SYSTEMS[plat])))
        out.append(r)
    return out


def session(root, camp, key, phase="payload", cells="matrices/st-text.cells", admitted=True, **extra):
    s = {"schema": "dashboard-job-session.v1", "job": "dashboard-v1", "campaign": f"results/raw/{camp}",
         "device_key": key, "device_display": {"s26": "Galaxy S26", "m4max": "Mac Studio (M4 Max)"}[key], "phase": phase, "cells": cells if phase == "payload" else "matrices/anchors.cells",
         "admitted": admitted, "verdict": "COMPLETED" if admitted else "ABORTED"}
    s.update(extra)
    write(os.path.join(root, "results", "raw", camp, "SESSION.json"), json.dumps(s, indent=1))


def write_summary(path, rows):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=COLUMNS)
        w.writeheader()
        w.writerows(rows)


def series_of(doc, device, arm, task):
    return next((s for s in doc["series"] if (s["device"], s["arm"], s["task"]) == (device, arm, task)), None)


def point(s, camp):
    return next((p for p in s["points"] if p["campaign"] == camp), None) if s else None


def rule_cases():
    print("--- ordinary spread and the four drop verdicts")
    metric = "decode_tps"

    def cell(samples, device="phone", backend="GPU", task="short-chat", platform="android"):
        points = {}
        for before, after, pct, old, new in samples:
            for name, (label, artifact) in ((before, old), (after, new)):      # one sitting measured both versions: what it shows is theirs
                points.setdefault(name, {"campaign": name, "sitting": before, "shown": True, "engine": label,
                                         metric: 100.0 if name == before else points[before][metric] * (1 + pct / 100),
                                         "engine_artifact": artifact, "vs_prev": {}})
            points[after]["sitting"] = points[before]["sitting"]
            for turn, p in enumerate(points.values()):      # three starts of each, in turn
                p["runs"] = [{"time": f"{start}{turn:03d}", metric: p[metric]} for start in range(3)]
            points[after]["vs_prev"][metric] = {"pct": pct, "prev_campaign": before}
        return {"device": device, "platform": platform, "backend": backend, "task": task, "points": list(points.values())}

    def independent(values, build):
        return [(f"sample {i} before", f"sample {i} after", v, build, build) for i, v in enumerate(values)]

    a, b, missing = ("v1", ["old"]), ("v1", ["new"]), ("v1", [""])
    for n, spread, verdict in ((3, None, "unjudged"), (4, 3, "regression"),
                               (9, 8, "regression"), (10, 9, "regression"), (11, 10, "regression")):
        s = cell(independent([*range(1, n), 90], a) + [("before", "after", -20, a, b)])
        apply_verdicts([s], [metric])
        v = point(s, "after")["vs_prev"][metric]
        ok((v["spread_n"], v["spread"], v["verdict"]) == (n, spread, verdict),
           f"{n} spread samples with one outlier: spread {spread}, verdict {verdict}")
    ordinary = independent([1, -2, 3, -4, 5, -6, 7, -8, 20, -90], a)
    for pct, old, new, changed, verdict in (
        (-21, a, b, True, "regression"),
        (-20, a, b, True, "within-spread"),
        (-20, a, missing, None, "within-spread"),
        (-21, a, missing, None, "unjudged"),
        (-21, a, a, False, "same-build"),
        (-20, a, a, False, "within-spread"),
        (-5, a, b, True, None),
        (30, a, b, True, None),
    ):
        s = cell(ordinary + [("before", "after", pct, old, new)])
        apply_verdicts([s], [metric])
        v = point(s, "after")["vs_prev"][metric]
        ok(v["verdict"] == verdict and v["build_changed"] is changed and v["spread"] == 20
           and v["spread_from"] == "cell" and v["spread_n"] == 10 and v["regression"] is (verdict == "regression"),
           f"{pct:+g} % with build_changed={changed}: {verdict}, nearest-rank spread 20 %")

    focal = cell([("lead", "before", -60, a, a), ("before", "after", -20, a, b),
                  ("after", "next", -70, b, b)])
    peers = [cell([("before", "after", -90, a, a), ("lead", "before", 80, a, a),
                   ("after", "another model", 70, a, a), *independent([1, 2, -3, 4], a)]),
             cell(independent([90], a), device="another phone"),
             cell(independent([90], a), backend="CPU"),
             cell(independent([90], a), task="another task")]
    apply_verdicts([focal, *peers], [metric])
    v = point(focal, "after")["vs_prev"][metric]
    ok(v["build_changed"] is True and v["verdict"] == "regression" and v["spread"] == 3
       and v["spread_from"] == "device" and v["spread_n"] == 4,
       "fallback excludes the target pair and both endpoints in every series of the same device/backend/task")
    peers[0] = cell(independent([10, -20], a))
    apply_verdicts([focal, *peers], [metric])
    v = point(focal, "after")["vs_prev"][metric]
    ok(v["verdict"] == "unjudged" and v["spread"] is None and v["spread_from"] is None and v["spread_n"] == 2,
       "two samples are insufficient, even after the device fallback")
    s = cell(independent([1, -2, 3, 4, float("nan"), float("inf"), -float("inf")], a)
             + [("before", "after", -20, a, b)])
    apply_verdicts([s], [metric])
    v = point(s, "after")["vs_prev"][metric]
    invalid = [point(s, f"sample {i} after")["vs_prev"][metric] for i in (4, 5, 6)]
    ok((v["spread_n"], v["spread"], v["verdict"]) == (4, 3, "regression")
       and all("verdict" not in comparison for comparison in invalid),
       "NaN and infinities leave no verdict and cannot enter spread")
    # few counted runs in a sitting: changed.thin has to see the drop too. The limits are made up: those of version_moves.json move with the records, and two machines can have the same one
    changed_rule._thin.clear()
    changed_rule._thin.update({("phone", "GPU", "decode"): 30, ("Mac", "GPU", "decode"): 40})
    limit, mac = (changed_rule.thin_limit(platform, "GPU", "decode") for platform in ("android", "mac"))
    far = 100 / (1 + (limit + 20) / 100)        # a loss past the limit; `near`: one that is not
    near = 100 / (1 + (limit - 5) / 100)
    middle = 100 / (1 + (limit + mac) / 200)    # past a phone's limit, not past the Mac's
    ok((limit, mac) == (30, 40), "each kind of machine has a limit of its own")
    for what, old, new, verdict in (
            ("three runs on both sides", [100, 101, 102], [79, 80, 81], "regression"),
            ("two runs, past the limit", [100, 101, 102], [far, far - 1], "regression"),
            ("two runs on both sides, past the limit", [100, 101], [far, far - 1], "regression"),
            ("two runs, not past the limit", [100, 101, 102], [near, near - 1], "unjudged"),
            ("two runs that overlap", [100, 101, 20], [far, far - 1], "unjudged"),
            ("one run", [100, 101, 102], [far], "unjudged"),
            ("two runs on a phone, past its limit and not past the Mac's", [100, 100], [middle, middle], "regression"),
            ("the same on a Mac", [100, 100], [middle, middle], "unjudged"),
            ("runs that a point does not carry", None, None, "regression")):
        s = cell(ordinary + [("before", "after", -30, a, b)], platform="mac" if "on a Mac" in what else "android")
        for name, values in (("before", old), ("after", new)):
            if values:
                point(s, name).update({metric: statistics.median(values), "run_values": {metric: values}})
        apply_verdicts([s], [metric])
        v = point(s, "after")["vs_prev"][metric]
        ok(v["verdict"] == verdict and v["enough_runs"] is (verdict == "regression"), f"-30 % on a changed build, {what}: {verdict}")
    changed_rule._thin.clear()      # read from the file again
    s = cell([("before", "after", -40, a, ("v2", [""]))])
    apply_verdicts([s], [metric])
    v = point(s, "after")["vs_prev"][metric]
    ok(v["build_changed"] is True and v["verdict"] == "unjudged" and v["spread_n"] == 0,
       "a changed label establishes a build change with a missing artifact. No spread leaves the drop unjudged")
    before = {"prev_campaign": "before", "prev_value": 100.0, "value": 60.0, "pct": -40.0, "prev_engine": "v1", "engine_changed": True}
    ok({k for k in v if k not in before} <= {*rw.VERDICT_KEYS, "regression", "nights"},
       f"what the rule adds to a comparison is known to those who write it down or take it off again ({sorted(set(v) - set(before) - set(rw.VERDICT_KEYS))}; the two others are written anew each time)")
    sure = dict(before, build_changed=True, spread=1.0, confirmed=True, note=None)
    ok([change_verdict(dict(sure, enough_runs=shows)) for shows in (True, False)] == ["slower", "open"], "a step with too few runs is not called slower, whatever else speaks for it")


def false_stamp_cases():
    print("--- a false version stamp is no other build")
    mac = "CLiteRTLM_mac.xcframework.zip@{} sha256:{}"

    def pt(sitting, engine, stamp, sha, **extra):
        return {"campaign": sitting, "shown": True, "engine": engine, "engine_artifact": [mac.format(stamp, sha)], "vs_prev": {}, **extra}
    before = pt("2026-10-08-dashboard-coreai-v1-m4max-mac", "v0.16.0", "v0.16.0", "3ae6")
    false = pt("2026-10-12-dashboard-v1-m4max-mac", "v0.16.0", "v0.18.0", "5f6e")     # the engine as corrected_engine reads it
    after = pt("2026-10-19-dashboard-v1-m4max-0180-rebuilt-mac", "v0.18.0", "v0.18.0", "5f6e")
    ok((build_changed(false, before), build_changed(after, false)) == (False, True),
       "v0.16.0 stamped as v0.18.0: the same build as v0.16.0, another one than v0.18.0")
    named = dict(false, campaign="2026-10-12-dashboard-v1-m4max-mac|v0.16.0", sitting="2026-10-12-dashboard-v1-m4max-mac")
    ok(build_changed(named, before) is False, "the history page's points name the sitting apart")
    ok(build_changed(dict(false, campaign="2026-10-13-another-mac"), before) is True, "any other sitting: its artifacts decide")
    ok(build_changed(dict(false, engine_artifact=["mlx-swift-lm@3.33.0"]), dict(before, engine_artifact=["mlx-swift-lm@3.32.0"])) is True,
       "another runtime of that sitting: its artifacts decide")
    metric, points = "decode_tps", []
    for i, pct in enumerate((1, -1, 1, -1)):
        old, new = (pt(f"sample {i} {side}", "v0.16.0", "v0.16.0", "3ae6") for side in ("before", "after"))
        new["vs_prev"][metric] = {"pct": pct, "prev_campaign": old["campaign"]}
        points += [old, new]
    false["vs_prev"][metric] = {"pct": -9.78, "prev_campaign": before["campaign"]}
    apply_verdicts([{"device": "Mac16,9", "platform": "mac", "backend": "GPU", "task": "long-context-1024-gen256", "points": [*points, before, false]}], [metric])
    ok(false["vs_prev"][metric]["verdict"] == "same-build" and not false["vs_prev"][metric]["regression"],
       "a drop of 9.78 % on that sitting: the same build, no regression")


def two_version_cases():
    print("--- a series that holds two versions: what a point meets, and gains beside drops")
    metric, better = "decode_tps", {"decode_tps": "higher"}

    def pt(engine, sitting, value=100.0, **extra):
        return {"campaign": f"{sitting}|{engine}", "sitting": sitting, "engine": engine, "engine_artifact": [engine], "prompt": "v3",
                "harness": "cli", "regime": "warm", "sha256": "", "commit": "o/m@1", "units": [], "status": "measured", "shown": True, metric: value,
                "vs_prev": {metric: None}, **extra}

    def older(q, p):
        return q["engine"] < p["engine"]

    def met(points, other_version=False):
        """The campaign the last point is compared with."""
        rw.link_previous(points, (metric,), better, lambda p, earlier: rw.version_before(p, earlier, older, other_version))
        return (points[-1]["vs_prev"][metric] or {}).get("prev_campaign")

    one, two = pt("v1", "a"), pt("v2", "a")
    ok(met([one, two, pt("v1", "b"), pt("v2", "b")]) == "a|v2", "a version measured again meets its own last point, not the older version")
    ok(met([one, two, pt("v1", "b"), pt("v2", "b")], other_version=True) == "b|v1", "asked for another version: the older one of the same sitting")
    ok(met([pt("v1", "a"), pt("v2", "b")]) == "a|v1", "a new version measured alone meets the last point of the older one")
    ok(met([pt("v2", "a"), pt("v1", "b")]) is None, "an old version after a newer one is not compared with it")
    ok(met([pt("v1", "a", sha256="x"), pt("v2", "b", sha256="y")]) is None, "a model file with other content is another measurement")
    ok(met([pt("v1", "a", commit=""), pt("v2", "b", commit="")]) is None, "two model files that nobody can name are not compared")
    ok(met([pt("v1", "a", harness="other"), pt("v2", "b")]) is None, "another harness is no comparison (harness_changed)")

    def weekly(*engines):
        """The engine that the last point of a weekly series is compared with, one point a week."""
        points = [pt(engine, str(week), files=[]) for week, engine in enumerate(engines)]
        rw.link_previous(points, (metric,), better, rw.comparable)
        return (points[-1]["vs_prev"][metric] or {}).get("prev_campaign")
    ok(weekly("v0.21.0", "v0.22.0") == "0|v0.21.0", "the weekly series: a new release meets the one before it")
    ok(weekly("v0.21.0", "v0.22.0", "v0.21.0") == "0|v0.21.0", "a pin that went back: the old release meets its own last point")
    ok(weekly("v0.22.0", "v0.21.0") is None, "and without one it is compared with none")
    ok(weekly("v0.21.0", "v0.22.0", "v0.21.0", "v0.23.0") == "2|v0.21.0", "the next release meets the one measured last")
    ok(weekly("main@1dadd00c", "v0.21.0") == "0|main@1dadd00c", "a build without a release name is met as before")

    pairs = rw.measured_beside([one, two, pt("v2", "b"), pt("v1", "c"), pt("v2", "c")], "v1", "v2")
    ok([(a["campaign"], b["campaign"]) for a, b in pairs] == [("a|v1", "a|v2"), ("c|v1", "c|v2")], "side by side: the sittings that hold both versions")
    for what, extra in (("another phone of the same kind", {"units": ["u2"]}), ("another model file", {"sha256": "y"}),
                        ("another prompt text", {"prompt": "v4"}), ("first runs against later ones", {"regime": "cold"}),
                        ("a sitting without a number", {"status": "cpu-capped"})):
        ok(rw.measured_beside([pt("v1", "a", units=["u1"], sha256="x"), pt("v2", "a", **{"units": ["u1"], "sha256": "x", **extra})],
                              "v1", "v2") == [], f"side by side: not with {what}")

    def verdict(pct, spread=4, changed=True, build=True, sure=True, note=None):
        return change_verdict({"pct": pct, "spread": spread, "engine_changed": changed, "build_changed": build, "confirmed": sure, "note": note})
    ok([verdict(-30, sure=False), verdict(30, sure=False), verdict(-60, note={"kind": "both"}), verdict(-3, sure=False)] == ["open", "open", "open", "small"],
       "nothing is slower or faster before a second session of each version says so, nor where our build is of another kind")
    ok([verdict(-8), verdict(8), verdict(-4.9), verdict(4.9), verdict(8, spread=9), verdict(-8, spread=None), verdict(-30, changed=False)]
       == ["slower", "faster", "small", "small", "small", "open", "same"], "a gain passes the same limits as a drop; one version alone is no change")
    ok(change_verdict({"pct": None}) is None and change_verdict({"pct": -9, "engine_changed": True, "spread": 3}) is None,
       "no verdict without a comparison or before apply_verdicts")


def file_cases(tmp, root, cfg):
    """Two files of one repo in one series: the weekly one, and the followed one between two of its sittings."""
    print("--- a point is compared with an earlier one of the same model file")
    here = os.path.join(tmp, "bench-files")
    for rel in ("matrices/st-text.cells", "matrices/st-protocol.cells", "matrices/anchors.cells", "ops/dashboard-v1/schedule.json"):
        with open(os.path.join(root, rel)) as fh:
            write(os.path.join(here, rel), fh.read())
    summary, S, gpu = os.path.join(here, "results", "summary", "device-runs.csv"), "SM-S942Q", "litert-lm-gpu"
    F1, F2, F3 = (f"2026-09-{d}-dashboard-v1-s26-{part}-android" for d, part in (("01", "a"), ("08", "tracked"), ("15", "a")))
    weekly, followed = "gemma-4-E2B-it.litertlm", "gemma-4-E2B-it_int8.litertlm"
    pushed = GEMMA.replace("/", "_") + "_"
    for camp in (F1, F2, F3):
        session(here, camp, "s26")

    def read(files, contents=("", "", ""), engines=("v0.16.0", "v0.16.0", "v0.18.0")):
        rows = []
        for camp, day, engine, decode, name, sha in zip((F1, F2, F3), (1, 8, 15), engines, (20.0, 10.0, 17.0), files, contents):
            rows += [dict(r, model_file=name, model_sha256=sha) for r in runs(camp, S, "android", gpu, GEMMA, "short-chat", day, 18, engine, decode, 200.0, 2100)]
        write_summary(summary, rows)
        doc = rw.compute(here, summary, cfg)
        return doc, [point(series_of(doc, S, gpu, "short-chat"), c)["vs_prev"]["decode_tps"] for c in (F1, F2, F3)]

    doc, (_, second, third) = read((pushed + weekly, pushed + followed, pushed + weekly))
    ok(third["prev_campaign"] == F1 and round(third["pct"], 1) == -15.0, f"the fall on the weekly file is read against its own last sitting ({third['pct']})")
    ok(second["pct"] is None and second["prev_campaign"] is None, f"the other file's sitting is compared with none ({second['pct']})")
    for camp, want in ((F2, 0), (F3, 1)):
        state = os.path.join(tmp, f"state-files-{want}")
        got = rw.respond(doc, [camp], here, state, cfg)
        ok(len(got["queued"]) == want == len(rw.load_state(state, rw.RETAKES)), f"{camp}: {len(got['queued'])} retake queued, {want} wanted")
    old, (_, second, third) = read(("", "", ""))
    ok(third["prev_campaign"] == F2 and second["prev_campaign"] == F1, "rows that name no file are compared as before")
    named, (_, _, third) = read((weekly, "", pushed + weekly))
    ok(third["prev_campaign"] == F2, "a sitting that names no file is not taken for another file")
    named, (_, _, third) = read((weekly, pushed + followed, pushed + weekly))
    ok(third["prev_campaign"] == F1, "a name with and without the repository in front is one file")
    for what, files, contents, want in (
            ("one content under a new name is one file", (weekly, weekly, followed), ("", "a", "a"), F2),
            ("another content under the same name is another file, and the last one of the same content is taken", (weekly,) * 3, ("a", "b", "a"), F1),
            ("without one of the same content the last one of that name is taken", (weekly,) * 3, ("a", "a", "b"), F2),
            ("a point without a sha256 is known by its name", (weekly, weekly, weekly), ("a", "", "a"), F2)):
        _, (_, _, third) = read(files, contents)
        ok(third["prev_campaign"] == want, f"{what} ({third['prev_campaign']})")
    _, (_, second, third) = read((weekly,) * 3, engines=("v0.16.0", "v0.18.0", "v0.16.0"))
    ok(second["prev_campaign"] == F1 and third["prev_campaign"] == F1, "a pin that moved and went back: the old release is read against its own last sitting")
    # the watch took the followed file's sitting, and says so; the page compared the weekly file with itself
    doc_two = json.loads(json.dumps(old))
    point(series_of(doc_two, S, gpu, "short-chat"), F3)["vs_prev"]["decode_tps"]["file_changed"] = {"from": "a" * 64, "to": "b" * 64}
    named = json.loads(json.dumps(doc))      # a page that names the content of each file
    for camp, content in ((F1, "w"), (F2, "f"), (F3, "w")):
        point(series_of(named, S, gpu, "short-chat"), camp)["model_file"] = {"sha256": [content]}
    followed_doc, moved = rw.with_page_files(doc_two, named, cfg)
    third = point(series_of(followed_doc, S, gpu, "short-chat"), F3)["vs_prev"]["decode_tps"]
    ok(moved and third["prev_campaign"] == F1 and not third["file_changed"], f"a comparison that follows the page does not keep the other sitting's file ({moved}, {third['file_changed']})")
    # the sitting between the two ran the same file on other cores: no comparison of this rule could have used it, so the page's earlier one is followed
    for camp, cores in ((F1, "all"), (F2, "2 to 6"), (F3, "all")):
        point(series_of(doc_two, S, gpu, "short-chat"), camp)["way"] = {"cores": cores}
        point(series_of(named, S, gpu, "short-chat"), camp)["model_file"] = {"sha256": ["w"]}
    followed_doc, moved = rw.with_page_files(doc_two, named, cfg)
    third = point(series_of(followed_doc, S, gpu, "short-chat"), F3)["vs_prev"]["decode_tps"]
    ok(moved and third["prev_campaign"] == F1, f"a sitting measured in another way does not stand between two that are compared ({moved}, {third['prev_campaign']})")
    mac = os.path.join("results", "raw", "2026-12-25-cloud-week-this-mac-mac")
    source = os.path.join(mac, "speed.jsonl")
    record = {"runtime": "mlx-swift", "model": {"id": "org/checkpoint"}}
    line = dict(runtime="mlx-swift", model_id="org/checkpoint", sha256="a" * 64, file="")
    write(os.path.join(here, source), "\n".join(json.dumps(dict(record, id=str(n))) for n in range(2)) + "\n")
    ok(not rw.point_files(here, {"sources": [source]}), "an older Mac session leaves the watch's file blank")
    write(os.path.join(here, mac, "SESSION.json"),
          json.dumps(dict(schema="cloud-week-session.v1", device="this-mac", jobs=[{"model_files": [line]}])))
    ok(rw.point_files(here, {"sources": [source]}) == {line["sha256"]: {""}},
       "a Mac session gives the watch the verified content of its folder")

    for what, page in (("the same rule", doc), ("a rule that knows no files", old)):
        followed_doc, _ = rw.with_page_files(doc, page, cfg)
        cmp = rw.compare(followed_doc, page)
        ok(cmp["equal"], f"--compare with a page of {what}: {rw.compare_line(cmp)}")


def fell_again_cases(tmp, root, cfg):
    """One night after another, each answered as the post step does it: which nights queue a retake, and in what words."""
    print("--- a number that falls again on the same build after it had come back is told again")
    night, arm = "2026-09-{:02d}-dashboard-v1-s26-courses-android".format, "litert-lm-cpu"
    steady, wobbly, uneven = [10.0] * 7, [10.0, 8.5, 10.0, 8.5, 10.0, 8.5, 10.0], [10.0, 9.2, 10.0, 9.2, 10.0, 9.2, 10.0]
    for name, before, course, told in (
        ("down, up, down", steady, (8, 10, 8), {8: None, 10: 9}),
        ("down, down, down", steady, (8, 8, 8), {8: None}),
        ("down, half up, down", steady, (6, 8, 6), {8: None}),
        ("up, down", steady, (10, 8), {}),
        ("down, nearly up, down", steady, (8, 9.6, 8), {8: None, 10: 9}),
        ("down, up, up, down", steady, (8, 10, 10, 8), {8: None, 11: 9}),
        ("down, up, down, up, down", steady, (8, 10, 8, 10, 8), {8: None, 10: 9, 12: 11}),
        ("down, up, down, half up, down", steady, (6, 10, 6, 8, 6), {8: None, 10: 9}),
        ("down, up past the old number, back to it", steady, (8, 11, 10), {8: None}),
        ("a fall as small as this row's usual moves, up, down", wobbly, (8.6, 10, 8.6), {8: None}),
        ("down, up, a little down, a little further down", uneven, (6, 9.7, 9.05, 8.45), {8: None, 10: 9}),
        ("down, up, a little down, up, a little down", uneven, (6, 9.7, 9.05, 9.8, 9.05), {8: None, 10: 9, 12: 11}),
    ):
        for retake_ran in (False, True):
            state = os.path.join(tmp, f"state-course-{name}-{retake_ran}")
            rows = [r for d, value in enumerate(before, 1) for r in runs(night(d), "SM-S942Q", "android", arm, GEMMA, "short-chat", d, 17, "v1.4.0", value, 50.0, 2000)]
            heard = {}
            for d, value in enumerate(course, 8):
                rows += runs(night(d), "SM-S942Q", "android", arm, GEMMA, "short-chat", d, 17, "v1.5.0", value, 50.0, 2000)
                session(root, night(d), "s26")
                summary = os.path.join(tmp, "course.csv")
                write_summary(summary, rows)
                got = rw.respond(rw.compute(root, summary, cfg), [night(d)], root, state, cfg, now=datetime.datetime(2026, 9, d + 1, 3, 0))
                if got["queued"]:
                    heard[d] = " ".join(got["notes"])
                    if retake_ran:
                        rw.finish_retakes(state, [e["id"] for e in got["queued"]], 0, "ok", "results/raw/of-the-retake")
            ok(list(heard) == list(told) and all(("it had recovered on" in heard[d]) == bool(back) and (not back or f"not decided yet, it had recovered on {back} Sep)" in heard[d])
                                                 for d, back in told.items() if d in heard),
               f"{name}{', the retake ran' if retake_ran else ''}: told on nights {list(heard)}")
            falls = [m for e in rw.load_state(state, rw.RETAKES) for m in e["metrics"]]
            ok(all(m["prev_campaign"] == night(d - 1) and m["first"]["value"] == 10.0 for m, d in zip(falls[1:], list(told)[1:])),
               "a later fall is measured against the night before it, and its level is the one before the first fall")
    # the fall of one version and the recovery of the next one say nothing of a fall within that next one
    state, rows = os.path.join(tmp, "state-course-versions"), []
    for d, (value, version) in enumerate([(10.0, "v1.4.0")] * 7 + [(8, "v1.5.0"), (10, "v1.6.0"), (8, "v1.6.0")], 1):
        rows += runs(night(d), "SM-S942Q", "android", arm, GEMMA, "short-chat", d, 17, version, value, 50.0, 2000)
        session(root, night(d), "s26")
        write_summary(os.path.join(tmp, "course.csv"), rows)
        got = rw.respond(rw.compute(root, os.path.join(tmp, "course.csv"), cfg), [night(d)], root, state, cfg, now=datetime.datetime(2026, 9, d + 1, 3, 0))
        ok(len(got["queued"]) == (d == 8), f"night {d}, {version}: {len(got['queued'])} retake queued")


def pair_cases(tmp, root, cfg, doc, sitting, now):
    """A drop between two model files, where the older version is registered: its retake runs the older version beside the newer one, on the new file."""
    os.environ.pop("BENCH_ANDROID_BIN_DIR", None)       # the builds of this made-up tree, not those of whoever runs the test
    pins, state, bins = os.path.join(root, "android", "engine-pins.json"), os.path.join(tmp, "state-pair"), os.path.join(root, "android", "bin")
    write(pins, json.dumps({"litert-lm": {"v0.16.0": {}, "v0.19.0": {}}}))
    got = rw.respond(doc, sitting, root, state, cfg, now=now)
    e = (got["queued"] or [{}])[0]
    want = ("android litert-lm litert-community/gemma-4-E2B-it-litert-lm short-chat backend=cpu cooldown=300 file=gemma-4-E2B-it.litertlm "
            "engine-build=v0.16.0 beside=v0.16.0")
    ok(len(got["queued"]) == 1 and e["row"] == CPU_ROW and e["pair"] == {"row": want, "older": "v0.16.0"} and len(e["metrics"]) == 3,
       f"one retake for the three numbers, the row as it is and the older version beside it ({e.get('pair')})")
    note = got["notes"][0]
    ok("v0.16.0 runs beside v0.19.0 on this file in the device's next session" in note and "the answer stands in ./bench digest" in note and "; " not in note,
       f"the note says what runs and where the answer will stand ({note[-230:]})")
    ok("once the build v0.16.0 is on this computer (the evening step fetches it, by hand: " in note and rw.missing_build(root, e) == "v0.16.0"
       and rw.pending_counts(state) == {"s26": 1} and rw.pending_counts(state, root=root) == {},
       f"the older build is not here: the note says so and how to get it, and no session is made for it ({note[-420:-230]})")
    ok("https://" in rw.get_build(root, "v0.21.0") and "android/README.md" in rw.get_build(root, "v0.0.1"), "a published build: the finished command; another one: where it says how to build it")
    again = rw.respond(doc, sitting, root, state, cfg, now=now)
    ok(not again["queued"] and "covers it" in again["notes"][0], "the same sitting again: no second pair")
    for kind, what in (("system", "an update of the device's system"), ("both", "builds of two kinds")):
        other = json.loads(json.dumps(doc))
        for vp in point(next(x for x in other["series"] if rw.series_key(x) == tuple(e["series"])), os.path.basename(sitting[-1]))["vs_prev"].values():
            vp["note"] = {"kind": kind, "said": "why; and what before"}
        got = rw.respond(other, sitting, root, os.path.join(tmp, f"state-pair-{kind}"), cfg, now=now)
        ok(not got["queued"] and got["notes"] and all(": why; and what before, no retake" in n
           and ("on this system to know" in n) == (kind == "system") for n in got["notes"]),
           f"another file and {what}: no retake, only a system change asks for the older build ({got['notes'][0][:140]})")
    os.makedirs(os.path.join(bins, "v0.16.0"))
    note = rw.respond(doc, sitting, root, os.path.join(tmp, "state-pair-here"), cfg, now=now)["notes"][0]
    ok("once the build" not in note and not rw.missing_build(root, e) and rw.pending_counts(state, root=root) == {"s26": 1}, "with the older build here it runs in the next session")
    text, rows = rw.retake_cells_text(root, "matrices/anchors.cells", "android", [e])
    ok(rows[-2:] == [CPU_ROW, want], "the session's list: the row, and right after it the older version")
    path = os.path.join(tmp, "pair.cells")
    write(path, "\n".join(rows[-2:]) + "\n")
    p = subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "validate_cells.py"), path], capture_output=True, text=True)
    ok(p.returncode == 0, f"validate_cells.py takes the two rows ({(p.stdout + p.stderr)[-200:]})")
    for row, older, why in ((PROTO_ROW.replace("backend=gpu", "backend=gpu engine-build=v0.18.0-pregpu"), "v0.16.0", "has no build v0.16.0-pregpu"),
                            (CPU_ROW, "main@0123456", "has no build main@0123456"),
                            ("mac litert-lm litert-community/Qwen3-0.6B short-chat", "v0.16.0", "only an Android phone's"),
                            (PROTO_ROW.replace("backend=gpu", "backend=npu"), "v0.16.0", "only an Android phone's")):
        ok(rw.pair_row(root, row, older)[0] is None and why in rw.pair_row(root, row, older)[1], f"no pair: {rw.pair_row(root, row, older)[1]}")
    # the session of the pair: what is said of it is asked of the digest, and the drop between the files decides nothing
    s, payload = next(x for x in doc["series"] if rw.series_key(x) == tuple(e["series"])), os.path.basename(sitting[-1])
    for word, worse, beside, expected in (("slower", True, True, "decode slower than with v0.16.0"), ("not decided yet", False, True, "decode not decided yet"),
                                          ("no change", False, True, "decode no change"), ("not compared", False, False, "no pair of v0.16.0 and v0.19.0 on one file came of it")):
        said = {"word": word, "words": word + (" than with v0.16.0" if worse else ""), "worse": worse, "beside": beside}
        note = rw.judge_pair(json.loads(json.dumps(e)), s, payload, lambda *about: said)
        ok(expected in note and ("./bench bisect matrices/st-text.cells:3 --good v0.16.0 --bad v0.19.0" in note) == (word != "no change"), f"the pair's note: {note[:150]}")
    # one version left no number: the pair runs once more, then no more; without an answer of the digest nobody can say that a number is missing
    half = dict(json.loads(json.dumps(e)), status="done", retake_campaign=f"results/raw/{payload}", attempts=[{"exit": 0, "reason": "ok"}])
    for ask, attempted, words, status in ((None, payload, "./bench digest gave no answer, started by hand", "done"),
                                      (lambda *about: None, payload, "v0.16.0 left no number in its session, measured again in the device's next session, started by hand", "pending"),
                                      (lambda *about: None, "no-such-session", "v0.19.0 left no number in its session, measured again", "pending")):
        one = dict(json.loads(json.dumps(half)), retake_campaign=f"results/raw/{attempted}")
        note = rw.judge_pair(one, s, attempted, ask, now)
        ok(f"came of it: {words}" in note and one["status"] == status, f"no pair came of it, now {status}: {note[:190]}")
    # the first session was held and is posted after the second one was judged
    late, st_late = "2026-09-16-dashboard-v1-s26-retake-pair-android", os.path.join(tmp, "state-pair-late")
    session(root, late, "s26", retake={"ids": [e["id"]], "cells_file": "x", "rows": rows[-2:]})
    told = [{"metric": "decode_tps", "said": {"word": "no change", "words": "no change", "worse": False, "beside": True}}]
    rw.save_state(st_late, rw.RETAKES, [dict(half, retake_campaign="results/raw/the-second", ended="2026-09-17 20:00:00", judged_at="2026-09-17 21:00:00", judged=told)])
    note = rw.respond(doc, [late], root, st_late, cfg, now=now, ask=lambda *about: None)["notes"][-1]
    ok("its later session the-second is judged already" in note and rw.load_state(st_late, rw.RETAKES)[0]["judged"] == told, f"a pair's first session, posted after the second was judged, changes nothing ({note[-90:]})")
    second_night_cases(tmp, root, cfg, doc, sitting, e)
    os.remove(pins)


def second_night_cases(tmp, root, cfg, doc, sitting, first):
    """What one night leaves open runs on a second one, on another night, and then the answer stands. first: the pair as it was queued."""
    state, hours = os.path.join(tmp, "state-nights"), lambda n: datetime.datetime(2026, 12, 7, 2) + datetime.timedelta(hours=n)
    payload, read = os.path.basename(sitting[-1]), rw.read_session
    rw.save_state(state, rw.RETAKES, [dict(json.loads(json.dumps(first)), created=rw.now_text(hours(-20)))])
    entry = lambda: rw.load_state(state, rw.RETAKES)[0]  # noqa: E731

    def night(at, judged_at, word, code=0):
        """One session of the pair that ended `at`, judged later: every number of it gets the digest's `word`."""
        rw.finish_retakes(state, [first["id"]], code, "ok" if code == 0 else "ended early", f"results/raw/{payload}", now=hours(at))
        said = {"word": word, "words": word, "worse": word == "slower", "beside": True}
        return "" if code else look(judged_at, said)

    def look(at, said):
        notes = rw.respond(doc, sitting, root, state, cfg, now=hours(at), ask=lambda *about: dict(said))["notes"]
        return next(n for n in notes if first["id"] in n)

    def due(at):
        return len(rw.pending_retakes(state, first["device"], now=hours(at), write=False))
    rw.read_session = lambda root, name: {"device_key": first["device"], "phase": "payload" if name == os.path.basename(sitting[-1]) else "anchor",
                                          "retake": {"ids": [first["id"]]}}
    try:
        note = night(3, 13, "not decided yet")      # it ended at 05:00 and was judged by hand at 15:00
        ok(entry()["status"] == "pending" and "measured once more on another night" in note and entry()["not_before"] == rw.now_text(hours(15)),
           f"one night left it open: once more, twelve hours after its session ended ({note[-90:]})")
        ok((due(14), due(15), due(24)) == (0, 1, 1) and rw.pending_retakes(state, first["device"], now=hours(14), due=hours(24), write=False)
           and entry()["pair"]["nights"][0]["attempts"][0]["exit"] == 0 and "attempts" not in entry(), "not in the same night, in the next one yes, also when the evening before plans it")
        words = rw.open_pairs([entry()], root, now=hours(14))[0]["words"]
        ok("once more, on another night, so far: " in words and "not decided yet" in words, f"who reads the digest sees both ({words[-120:]})")
        opened = {"word": "not decided yet", "words": "not decided yet", "worse": False, "beside": True}
        look(14, opened)
        ok(entry()["status"] == "pending" and len(entry()["pair"]["nights"]) == 1 and entry()["not_before"] == rw.now_text(hours(15)), "the same session looked at twice is one night")
        first_payload, payload = payload, os.path.basename(sitting[0]) if len(sitting) > 1 else payload + "-second"
        night(24, 24, "", code=1)
        ok(entry()["status"] == "pending" and len(entry()["attempts"]) == 1, "a session of the second night that ended early: one more try is left")
        rw.finish_retakes(state, [first["id"]], 0, "ok", f"results/raw/{payload}", now=hours(48))
        held = rw.held_retakes(state, [payload], "its sitting is held (toy)", now=hours(49))
        ok(entry()["status"] == "abandoned" and "given up after 2 sessions" in held[0], f"the second night held as well: given up ({held[0][-60:]})")
        rw.save_state(state, rw.RETAKES, [dict(entry(), status="done", attempts=[{"exit": 0, "reason": "ok"}])])
        e = entry()
        e["judged"] = [{"metric": "decode_tps", "said": {"word": "not decided yet", "words": "not decided yet", "worse": False}}]
        ok(rw.second_night(e, payload, hours(50)) == "" and e["status"] == "done" and [n["session"] for n in e["pair"]["nights"]] == [first_payload, payload],
           "after the second night the answer stands, whatever it is")
        rw.save_state(state, rw.RETAKES, [dict(e, judged=[{"metric": "decode_tps", "said": {"word": "slower", "words": "slower", "worse": True}}],
                                               retake_campaign=f"results/raw/{payload}", judged_at=rw.now_text(hours(50)))])
        note = look(60, opened)
        ok(entry()["judged"][0]["said"]["word"] == "slower" and entry()["status"] == "done" and "changes nothing" in note, f"a late look at the first night leaves the answer of the second ({note[-60:]})")
        soon = rw.now_text(datetime.datetime.now() + datetime.timedelta(hours=1))
        rw.save_state(state, rw.RETAKES, [dict(entry(), status="pending", not_before=soon)])
        ok(rw.pending_counts(state) == {}, "no session is chosen for a pair that has to wait")
        e = dict(entry(), status="done", retake_campaign="results/raw/the-second", judged=[{"metric": "decode_tps", "said": opened}],
                 pair=dict(first["pair"], nights=[{"session": first_payload}]))
        ok(rw.second_night(e, first_payload, hours(50)) == "" and e["status"] == "done", "a look at the first night while the second waits for its judgement orders no third one")
        e = dict(entry(), pair=dict(first["pair"]), judged=[{"metric": "decode_tps", "said": {"word": "no change", "words": "no change", "worse": False}}])
        ok(rw.second_night(e, payload, hours(50)) == "" and "nights" not in e["pair"], "an answer in the first night needs no second one")
        e, name = json.loads(json.dumps(first)), os.path.basename(sitting[-1])
        s = next(x for x in doc["series"] if rw.series_key(x) == tuple(first["series"]))
        moved = {"points": [dict(p, engine="v9.9.9") if p["campaign"] == name else p for p in s["points"]]}
        note = rw.judge_pair(e, moved, name, lambda *about: {"word": "slower", "words": "slower", "worse": True, "beside": True})
        ok(e["status"] == "superseded" and not e["judged"] and f"v9.9.9 ran beside {e['pair']['older']}, not {e['engine']}: no answer" in note and rw.open_pairs([e], root) == [],
           f"the pin moved before the pair ran: nothing is said of the version that did not run ({note[:120]})")
    finally:
        rw.read_session = read


def main():
    rule_cases()
    false_stamp_cases()
    two_version_cases()
    tmp = tempfile.mkdtemp(prefix="regression-watch-selftest-")
    root = os.path.join(tmp, "bench")
    state = os.path.join(tmp, "state")
    write(os.path.join(root, "matrices", "st-text.cells"), TEXT_CELLS)
    write(os.path.join(root, "matrices", "st-protocol.cells"), PROTO_CELLS)
    write(os.path.join(root, "matrices", "anchors.cells"), ANCHORS)
    write(os.path.join(root, "ops", "dashboard-v1", "schedule.json"), json.dumps({"devices": {
        "s26": {"platform": "android", "identifier": "SM-S942Q"},
        "m4max": {"platform": "mac", "identifier": "Mac16,9"}}}))
    with open(rw.DEFINITIONS) as fh:
        cfg_doc = json.load(fh)
    cfg_doc.update(devices=[["SM-S942Q", "android"], ["Mac16,9", "mac"]],
                   cell_files=[["st-text.cells", "short-chat", None],
                               ["st-protocol.cells", "native-benchmark-1024x256", None],
                               ["st-optional.cells", "short-chat", None]],
                   optional_cell_files=["st-optional.cells"])
    defs_path = os.path.join(tmp, "defs.json")
    write(defs_path, json.dumps(cfg_doc))
    cfg = rw.load_definitions(defs_path)
    S = "SM-S942Q"
    W = [f"2026-09-0{d}-dashboard-v1-s26-android" if d < 10 else f"2026-09-{d}-dashboard-v1-s26-android"
         for d in (1, 8, 15)]
    W1, W2, W3 = W
    G2a, G2b = "2026-09-08-dashboard-v1-s26-gpu-a-android", "2026-09-08-dashboard-v1-s26-gpu-b-android"
    P1, P2 = "2026-09-01-dashboard-v1-s26-p1-android", "2026-09-08-dashboard-v1-s26-p2-android"
    M1, M2 = "2026-09-01-dashboard-v1-m4max-mac", "2026-09-08-dashboard-v1-m4max-mac"
    REFUSED, DDP = "2026-09-12-dashboard-v1-s26-refused-android", "2026-09-12-dashboard-v1-s26-ddp-android"
    CATALOG = "2026-09-12-catalog-x9-s26-android"
    rows = []
    cpu, gpu = "litert-lm-cpu", "litert-lm-gpu"
    # the CPU series: 10.0 -> 9.51 (-4.9 %, not red) -> 9.03 on another engine (-5.05 %, red: v0.18.0 read as low once before)
    rows += runs("2026-08-26-dashboard-v1-s26-android", S, "android", cpu, GEMMA, "short-chat", 26, 17, "v0.18.0", 9.0, 40.0, 2500, month=8)
    for day in (27, 28, 29, 30):
        rows += runs(f"2026-08-{day}-dashboard-v1-s26-android", S, "android", cpu, GEMMA, "short-chat",
                     day, 17, "v0.16.0", 10.0, 50.0, 2000, month=8)
    rows += runs(W1, S, "android", cpu, GEMMA, "short-chat", 1, 17, "v0.16.0", 10.0, 50.0, 2000)
    rows += runs(W2, S, "android", cpu, GEMMA, "short-chat", 8, 17, "v0.16.0", 9.51, 50.0, 2000)
    rows += runs(W3, S, "android", cpu, GEMMA, "short-chat", 15, 17, "v0.18.0", 9.03, 50.0, 2000)
    # left out: a refused sitting, a lab unit standing in, a campaign that is not a weekly sitting
    rows += runs(REFUSED, S, "android", cpu, GEMMA, "short-chat", 12, 17, "v0.16.0", 3.0, 20.0, 2000)
    rows += runs(CATALOG, S, "android", cpu, GEMMA, "short-chat", 12, 18, "v0.16.0", 3.0, 20.0, 2000)
    rows += runs(DDP, "SM-S942U1 (DDP m1q-36)", "android", gpu, GEMMA, "short-chat", 12, 19, "v0.18.0", 5.0, 20.0, 2000)
    # the GPU series: one point a day — the morning sitting's -15 % hidden behind the evening's
    rows += runs(W1, S, "android", gpu, GEMMA, "short-chat", 1, 18, "v0.16.0", 20.0, 200.0, 2100)
    rows += runs(G2a, S, "android", gpu, GEMMA, "short-chat", 8, 9, "v0.16.0", 17.0, 200.0, 2100)
    rows += runs(G2b, S, "android", gpu, GEMMA, "short-chat", 8, 21, "v0.16.0", 19.9, 200.0, 2100)
    # the protocol cell: a cold-only sitting, then one with warm calls (another regime)
    rows += runs(P1, S, "android", gpu, QWEN, "native-benchmark-1024x256", 1, 19, "v0.16.0", 30.0, 900.0, 900,
                 ctx="2048")
    rows += runs(P2, S, "android", gpu, QWEN, "native-benchmark-1024x256", 8, 19, "v0.16.0", 20.0, 900.0, 900,
                 warm=3, ctx="2048")
    # the Mac: peak memory 1000 -> 1060 MB, a lower-is-better metric as a rate (-5.66 %)
    rows += runs(M1, "Mac16,9", "mac", "litert-lm", QWEN, "short-chat", 1, 20, "v0.16.0", 100.0, 1000.0, 1000, warm=3)
    rows += runs(M2, "Mac16,9", "mac", "litert-lm", QWEN, "short-chat", 8, 20, "v0.16.0", 100.0, 1000.0, 1060, warm=3)
    for r in rows:
        if r["campaign"] == f"results/raw/{M1}":
            r["engine_artifact"] = "old"
        elif r["campaign"] == f"results/raw/{M2}":
            r["engine_artifact"] = "new-b" if r["cold_run"] == "True" else "new-a"
    summary = os.path.join(root, "results", "summary", "device-runs.csv")
    write_summary(summary, rows)
    for camp in (W1, W2, W3, G2a, G2b, P1, P2, DDP):
        session(root, camp, "s26")
    for camp in (M1, M2):
        session(root, camp, "m4max")
    session(root, REFUSED, "s26", admitted=False)
    session(root, W3.replace("-android", "-anchor-android"), "s26", phase="anchor")

    # a newer release measured beside the pinned rows, in the same session: half as fast, and in no series
    for arm, build in ((cpu, "v0.19.0"), (gpu, "v0.19.0-pregpu")):
        beside = runs(W3, S, "android", arm, GEMMA, "short-chat", 15, 18, "v0.19.0", 4.5, 25.0, 4000)
        for r in beside:
            r["source"] = f"{arm}_{GEMMA.replace('/', '_')}_short-chat__besidev0.19.0_{r['timestamp']}.json"
        rows += beside
    write_summary(summary, rows)

    fell_again_cases(tmp, root, cfg)

    print("--- (a) the red points, the page's rule")
    doc = rw.compute(root, summary, cfg)
    cpu_s, gpu_s = series_of(doc, S, cpu, "short-chat"), series_of(doc, S, gpu, "short-chat")
    proto, mac = series_of(doc, S, gpu, "native-benchmark-1024x256"), series_of(doc, "Mac16,9", "litert-lm", "short-chat")
    ok(len(doc["series"]) == 4 and doc["meta"]["cells_files_skipped"] == ["st-optional.cells"],
       f"four series (CPU, GPU, protocol, Mac); a missing optional cells file is skipped ({len(doc['series'])} series)")
    p2, p3 = point(cpu_s, W2), point(cpu_s, W3)
    ok(p2["vs_prev"]["decode_tps"]["regression"] is False and round(p2["vs_prev"]["decode_tps"]["pct"], 2) == -4.9,
       f"threshold: -4.90 % is not red ({p2['vs_prev']['decode_tps']['pct']:.2f})")
    ok(p3["vs_prev"]["decode_tps"]["regression"] is True and round(p3["vs_prev"]["decode_tps"]["pct"], 2) == -5.05
       and p3["vs_prev"]["decode_tps"]["prev_campaign"] == W2,
       f"threshold: -5.05 % vs the nearest earlier shown point is red ({p3['vs_prev']['decode_tps']['pct']:.2f})")
    ok(p3["vs_prev"]["decode_tps"]["engine_changed"] is True and p2["vs_prev"]["decode_tps"]["engine_changed"] is False,
       "engine_changed: v0.16.0 -> v0.18.0 true, v0.16.0 -> v0.16.0 false")
    camps = {p["campaign"] for s in doc["series"] for p in s["points"]}
    ok(not camps & {REFUSED, CATALOG, DDP} and doc["meta"]["stand_in_rows"] == 3,
       f"left out: the refused sitting, the catalog campaign, the lab unit's 3 stand-in rows ({doc['meta']['stand_in_rows']})")
    a, b = point(gpu_s, G2a), point(gpu_s, G2b)
    ok(a["shown"] is False and b["shown"] is True and a["sittings_that_day"] == 2
       and all(v is None for v in a["vs_prev"].values()) and not b["vs_prev"]["decode_tps"]["regression"],
       "one point a day: the morning sitting (-15 %) hidden and never red, the evening one shown (-0.5 %)")
    q = point(proto, P2)
    ok(point(proto, P1)["regime"] == "cold" and q["regime"] == "warm" and q["vs_prev"]["decode_tps"]["pct"] is None
       and q["vs_prev"]["decode_tps"]["regime_changed"] is True and not q["vs_prev"]["decode_tps"]["regression"],
       "regime: the protocol cell's warm sitting is never compared with its cold one (20 vs 30 tok/s, no pct)")
    m = point(mac, M2)["vs_prev"]["mem_peak_mb"]
    ok(m["verdict"] == "other-build" and m["build_changed"] is True and m["engine_changed"] is False
       and point(mac, M2)["engine_artifact"] == ["new-a", "new-b"] and round(m["pct"], 2) == -5.66,
       f"peak memory 1000 -> 1060 MB: {m['pct']:.2f} %, our own build after an artifact change at the same label")
    ok(sorted((x["campaign"], x["metric"]) for x in doc["red"]) == [(W3, "decode_tps")],
       f"the red set: {[(x['campaign'], x['metric']) for x in doc['red']]}")
    ok(doc["meta"]["verdicts_by_metric"]["mem_peak_mb"]["other-build"] == 1
       and "2 drops past 5 %, red on the page decode 1 / prefill 0 / memory 0," in rw.summary_line(doc)
       and [ln.count("| yes | no verdict |") for ln in rw.markdown(doc).splitlines() if "| no verdict |" in ln] == [1, 0],
       "the counts and Markdown include the drops that the page does not mark, and no drop has a verdict before the digest is asked")
    ok(doc["meta"]["verdicts_by_metric"]["mem_peak_mb"]["other-build"] == 1
       and "1 to measure again, 0 not confirmed, 1 on another kind of build, 0 within spread, 0 same build, 0 unjudged" in rw.summary_line(doc)
       and "| other-build |" in rw.markdown(doc), "the counts and Markdown include non-red drops")
    told = rw.markdown(doc)
    ok(all(f"| {abs(x['pct']):.1f} % lower in this session (not decided here) |" in told for x in doc["red"]) and doc["red"]
       and "regression" not in told and "slower than" not in told, "the Markdown gives a red point's size and calls no version slower")
    ok(rw.drop_words({"metric": "mem_peak_mb", "value": 125.0, "prev_value": 100.0, "pct": -20.0})
       == "25.0 % more memory in this session (not decided here)", "a red point of the memory in words: 100 to 125 MB")
    page = {"meta": {"regression_rule": doc["meta"]["regression_rule"]},
            "series": [{"device": s["device"], "model": s["model"], "task": s["task"], "backend": s["backend"],
                        "arm": s["arm"], "model_id": s["model_id"], "ctx": s["ctx"], "artifact_file": s["artifact_file"],
                        "points": [{"campaign": p["campaign"], "shown": p["shown"],
                                    "vs_prev": {k: ({"pct": v["pct"], "regression": v["regression"],
                                                     "verdict": v.get("verdict")} if v else None)
                                                for k, v in p["vs_prev"].items()}} for p in s["points"]]}
                       for s in doc["series"]]}
    page_path = os.path.join(tmp, "regression.json")
    write(page_path, json.dumps(page))
    cli = [sys.executable, os.path.join(ROOT, "scripts", "regression_watch.py"), "--root", root, "--definitions",
           defs_path, "--compare", page_path]
    p = subprocess.run(cli, capture_output=True, text=True)
    ok(p.returncode == 0 and "equal (red bench 1, page 1;" in p.stdout, f"--compare, the same red set: exit {p.returncode}")
    for meta in ({}, {"regression_rule": "another-rule"}):
        write(page_path, json.dumps(dict(page, meta=meta)))
        p = subprocess.run(cli, capture_output=True, text=True)
        ok(p.returncode == 1 and "page uses the older regression rule" in p.stdout,
           f"--compare, identical verdicts with page meta {meta}: older rule, exit {p.returncode}")
    page_v = point(series_of(page, S, cpu, "short-chat"), W3)["vs_prev"]["decode_tps"]
    page_v["verdict"] = "within-spread"
    sample_series = page["series"][0]
    sample_point = sample_series["points"][0]
    malformed = [
        ("non-object meta", dict(page, meta=[])),
        ("list document", []),
        ("non-array series", dict(page, series={})),
        ("non-object series", dict(page, series=[[]])),
        ("non-object point", dict(page, series=[dict(sample_series, points=[[]])])),
        ("non-object vs_prev", dict(page, series=[dict(sample_series, points=[dict(sample_point, vs_prev=[])])])),
        ("non-object metric", dict(page, series=[
            dict(sample_series, points=[dict(sample_point, vs_prev={"decode_tps": ["bad"]})])])),
    ]
    cases = [("one red point missing", json.dumps(page), "DIFFERENT")]
    cases += [(name, json.dumps(body), "unreadable") for name, body in malformed]
    cases += [("invalid JSON", "{", "unreadable"), ("missing file", None, "unreadable")]
    for i, (name, body, expected) in enumerate(cases):
        case = os.path.join(tmp, f"compare-{i}")
        os.makedirs(case)
        compare_path = os.path.join(case, "regression.json")
        if body is not None:
            write(compare_path, body)
        state_path = os.path.join(case, "state")
        json_path = os.path.join(case, "watch.json")
        md_path = os.path.join(case, "watch.md")
        p = subprocess.run(cli[:-2] + ["--compare", compare_path, "--respond", W3, "--state-dir", state_path,
                                        "--json", json_path, "--markdown", md_path], capture_output=True, text=True)
        report = {}
        if os.path.isfile(json_path):
            with open(json_path) as fh:
                report = json.load(fh)
        cmp = report.get("compare") or {}
        retakes = rw.load_state(state_path, rw.RETAKES)
        ok(p.returncode == 1 and cmp.get("equal") is False
           and f"compare with {compare_path}: {expected}" in p.stdout and not p.stderr
           and os.path.isfile(md_path) and f"compare: {expected}" in open(md_path).read()
           and len(retakes) == 1 and retakes[0]["status"] == "pending" and retakes[0]["red_campaign"] == W3
           and len(report["respond"]["queued"]) == 1,
           f"--compare with --respond, {name}: {expected}, exit {p.returncode}, one pending retake saved")
        if expected == "DIFFERENT":
            ok(cmp.get("red") == {"bench": 1, "page": 0}
               and "only in the bench: SM-S942Q Gemma 4 E2B short-chat CPU " + W3 in p.stdout,
               "one red point fewer on the page: the difference is named")
        else:
            ok(bool(cmp.get("unreadable")), f"{name}: unreadable in the JSON report")
    file_cases(tmp, root, cfg)
    print("--- the page starts a new comparison where the model file changed")
    named = json.loads(json.dumps(page))
    files = {"old": {"names": ["m.litertlm"], "quant": ["int4"], "sha256": ["aa"]},
             "new": {"names": ["m.litertlm"], "quant": ["int4"], "sha256": ["bb"]},
             "none": {"names": ["m.litertlm"], "quant": ["int4"], "sha256": []}}

    def page_with(before, after, prev=None, pct=None, verdict=None):
        """The page's document with W3 on file `after`, every earlier point of the CPU series on `before`."""
        d = json.loads(json.dumps(named))
        for q in series_of(d, S, cpu, "short-chat")["points"]:
            q["model_file"] = files[after if q["campaign"] == W3 else before]
            for v in q["vs_prev"].values():
                if v:
                    v["prev_campaign"] = None
        mine = series_of(doc, S, cpu, "short-chat")
        for q in series_of(d, S, cpu, "short-chat")["points"]:
            for key, v in q["vs_prev"].items():
                if v and q["campaign"] == W3:
                    v.update(prev_campaign=prev, pct=None, verdict=None, regression=False)
                    if key == "decode_tps":
                        v.update(pct=pct, verdict=verdict, regression=verdict == "regression")
                elif v:
                    v["prev_campaign"] = point(mine, q["campaign"])["vs_prev"][key]["prev_campaign"]
        for other in d["series"]:
            for q in other["points"]:
                for key, v in q["vs_prev"].items():
                    if v and "prev_campaign" not in v:
                        v["prev_campaign"] = point(next(x for x in doc["series"] if rw.series_key(x) == rw.series_key(other)),
                                                   q["campaign"])["vs_prev"][key]["prev_campaign"]
        return d
    for i, (name, d, code, said) in enumerate((
            ("another file, no red point on the page", page_with("old", "new"), 0, "equal (red bench 0, page 0;"),
            ("a file whose content the page does not know", page_with("none", "none"), 0, "equal (red bench 0, page 0;"),
            ("the same file, the red point missing", page_with("old", "old"), 1, "DIFFERENT (red bench 1, page 0;"),
            ("another file, but still red on the page", page_with("old", "new", None, -5.05, "regression"), 1,
             "DIFFERENT (red bench 0, page 1;"),
            ("another file, compared with an earlier point of the other one",
             page_with("old", "new", W1, -9.7, "regression"), 1, "DIFFERENT (red bench 1, page 1;"),
    )):
        path = os.path.join(tmp, f"files-{i}.json")
        write(path, json.dumps(d))
        p = subprocess.run(cli[:-1] + [path], capture_output=True, text=True)
        ok(p.returncode == code and said in p.stdout and not p.stderr, f"{name}: exit {p.returncode}, {said} {p.stderr[-200:]}")
    for s in page["series"]:
        for p in s["points"]:
            for v in p["vs_prev"].values():
                if v:
                    v.pop("verdict")
    page.pop("meta")
    write(page_path, json.dumps(page))
    p = subprocess.run(cli, capture_output=True, text=True)
    ok(p.returncode == 1 and "page uses the older regression rule" in p.stdout and not p.stderr
       and not any(ln.startswith("  only in") for ln in p.stdout.splitlines()),
       f"--compare, old page with the same red set: one compatibility message and exit {p.returncode}")

    finite_path = os.path.join(tmp, "nonfinite.csv")
    bad_camp = "2026-09-14-dashboard-v1-s26-android"
    bad_rows = runs(bad_camp, S, "android", cpu, GEMMA, "short-chat", 14, 17, "v0.16.0",
                    float("nan"), float("inf"), -float("inf"))
    session(root, bad_camp, "s26")
    mixed_rows = [dict(r) for r in rows]
    one_bad = next(r for r in mixed_rows if r["campaign"] == f"results/raw/{W2}" and r["runtime"] == cpu)
    one_bad.update(decode_tps="nan", prefill_tps="inf", mem_resident_peak_mb="-inf")
    write_summary(finite_path, mixed_rows + bad_rows)
    finite_cpu = series_of(rw.compute(root, finite_path, cfg), S, cpu, "short-chat")
    bad_point = point(finite_cpu, bad_camp)
    ok(all(v is None for v in bad_point["vs_prev"].values())
       and all(bad_point[m] is None for m in cfg["metric_keys"])
       and all(v["prev_campaign"] == W2 for v in point(finite_cpu, W3)["vs_prev"].values()),
       "non-finite values are dropped before pooling, and a sitting with no finite values is skipped")

    watch_cli = cli[:-2]
    response_path = os.path.join(tmp, "device-response.json")
    p = subprocess.run(watch_cli + ["--device", "s26", "--respond", M2, "--dry-run",
                                   "--state-dir", os.path.join(tmp, "device-state"), "--json", response_path],
                       capture_output=True, text=True, check=True)
    with open(response_path) as fh:
        device_doc = json.load(fh)
    ok(all(x["device"] == S for x in device_doc["red"]) and not device_doc["respond"]["queued"],
       "--respond honors --device s26 when the sitting is on the Mac")

    print("--- (a') the prompt version cuts a series as the regime does (2026-10-19: the 1K task's tail)")
    root_p = os.path.join(tmp, "bench-prompt")
    for rel in ("matrices/st-text.cells", "matrices/st-protocol.cells", "matrices/anchors.cells",
                "ops/dashboard-v1/schedule.json"):
        with open(os.path.join(root, rel)) as fh:
            write(os.path.join(root_p, rel), fh.read())
    M3, M4 = "2026-09-15-dashboard-v1-m4max-mac", "2026-09-22-dashboard-v1-m4max-mac"

    def mac_runs(camp, day, decode, version):
        out = runs(camp, "Mac16,9", "mac", "litert-lm", QWEN, "short-chat", day, 20, "v0.16.0", decode, 1000.0, 1000,
                   warm=3)
        for r in out:
            r["prompt_version"] = version
        return out
    # M1 100 / M2 100 on the first text, M3 80 (-20 %) on a new text, M4 75.6 (-5.5 % within the new text)
    rows_p = [r for r in rows if r["campaign"] in (f"results/raw/{M1}", f"results/raw/{M2}")]
    rows_p += mac_runs(M3, 15, 80.0, "noref-2026-10-19") + mac_runs(M4, 22, 75.6, "noref-2026-10-19")
    summary_p = os.path.join(root_p, "results", "summary", "device-runs.csv")
    write_summary(summary_p, rows_p)
    for camp in (M1, M2, M3, M4):
        session(root_p, camp, "m4max")
    doc_p = rw.compute(root_p, summary_p, cfg)
    mac_p = series_of(doc_p, "Mac16,9", "litert-lm", "short-chat")
    v3, v4 = point(mac_p, M3)["vs_prev"], point(mac_p, M4)["vs_prev"]
    ok(point(mac_p, M2)["prompt"] == "" and point(mac_p, M3)["prompt"] == "noref-2026-10-19"
       and all(v3[k]["pct"] is None and v3[k]["prompt_changed"] is True and v3[k]["prev_prompt"] == ""
               and v3[k]["regression"] is False and v3[k]["regime_changed"] is False for k in v3),
       "the first point on a new prompt version is compared with none on every metric: prompt_changed, the old "
       "version kept, never red (80 vs 100 tok/s, no pct)")
    ok(v4["decode_tps"]["prev_campaign"] == M3 and v4["decode_tps"]["prompt_changed"] is False
       and v4["decode_tps"]["verdict"] == "same-build" and round(v4["decode_tps"]["pct"], 2) == -5.5,
       f"the next point compares within the version: -5.50 % vs {M3}, same build ({v4['decode_tps']['pct']:.2f})")
    ok(doc_p["meta"]["prompt_changes"] == 1 and [(b["campaign"], b["prev_prompt"], b["prompt"]) for b in doc_p["prompt_breaks"]]
       == [(M3, "", "noref-2026-10-19")] and "prompt changes 1" in rw.summary_line(doc_p)
       and f"- Mac16,9 Qwen 3 0.6B short-chat GPU {M3}: prompt none -> noref-2026-10-19" in rw.markdown(doc_p),
       f"the break counted and listed ({doc_p['prompt_breaks']})")
    result, judged = rw.judge({"metrics": [{"metric": "decode_tps", "prev_campaign": M2}]}, mac_p, M3, cfg)
    ok(result == "unjudged" and "prompt version is noref-2026-10-19, the previous point's none" in judged[0].get("why", ""),
       f"a retake on another prompt version than its previous point is not judged ({result}: {judged[0].get('why')})")
    p = subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "regression_watch.py"), "--root", root_p,
                        "--definitions", defs_path], capture_output=True, text=True)
    ok(p.returncode == 0 and f"| {M3} | prompt none -> noref-2026-10-19 (not compared)" in p.stdout,
       f"the console lists the break: exit {p.returncode}")

    print("--- (a'') the harness stamp cuts a series as the prompt version does (2026-11-10: the Apple LiteRT-LM "
          "output cap and channel KV filter, PR #8)")
    root_h = os.path.join(tmp, "bench-harness")
    for rel in ("matrices/st-text.cells", "matrices/st-protocol.cells", "matrices/anchors.cells",
                "ops/dashboard-v1/schedule.json"):
        with open(os.path.join(root, rel)) as fh:
            write(os.path.join(root_h, rel), fh.read())
    H_OLD, H_NEW = "2026-07-30-protocol-r4", "2026-07-30-protocol-r4+litert-cap-engine-kvfilter-off"
    M5, M6 = "2026-09-15-dashboard-v1-m4max-mac", "2026-09-22-dashboard-v1-m4max-mac"

    def mac_runs_h(camp, day, decode, stamp):
        out = runs(camp, "Mac16,9", "mac", "litert-lm", QWEN, "short-chat", day, 20, "v0.16.0", decode, 1000.0, 1000,
                   warm=3)
        for r in out:
            r["harness_stamp"] = stamp
        return out
    # M1 100 / M2 100 on the old stamp, M5 80 (-20 %) on the new stamp, M6 75.6 (-5.5 % within the new stamp)
    rows_h = []
    for r in rows:
        if r["campaign"] in (f"results/raw/{M1}", f"results/raw/{M2}"):
            r = dict(r, harness_stamp=H_OLD)
            rows_h.append(r)
    rows_h += mac_runs_h(M5, 15, 80.0, H_NEW) + mac_runs_h(M6, 22, 75.6, H_NEW)
    summary_h = os.path.join(root_h, "results", "summary", "device-runs.csv")
    write_summary(summary_h, rows_h)
    for camp in (M1, M2, M5, M6):
        session(root_h, camp, "m4max")
    doc_h = rw.compute(root_h, summary_h, cfg)
    mac_h = series_of(doc_h, "Mac16,9", "litert-lm", "short-chat")
    v5, v6 = point(mac_h, M5)["vs_prev"], point(mac_h, M6)["vs_prev"]
    ok(point(mac_h, M2)["harness"] == H_OLD and point(mac_h, M5)["harness"] == H_NEW
       and all(v5[k]["pct"] is None and v5[k]["harness_changed"] is True and v5[k]["prev_harness"] == H_OLD
               and v5[k]["prompt_changed"] is False and v5[k]["regression"] is False for k in v5),
       "the first point on a new harness stamp is compared with none on every metric: harness_changed, the old "
       "stamp kept, never red (80 vs 100 tok/s, no pct)")
    ok(v6["decode_tps"]["prev_campaign"] == M5 and v6["decode_tps"]["harness_changed"] is False
       and v6["decode_tps"]["verdict"] == "same-build" and round(v6["decode_tps"]["pct"], 2) == -5.5,
       f"the next point compares within the stamp: -5.50 % vs {M5}, same build ({v6['decode_tps']['pct']:.2f})")
    ok(doc_h["meta"]["harness_changes"] == 1 and doc_h["meta"]["prompt_changes"] == 0
       and [(b["campaign"], b["prev_harness"], b["harness"]) for b in doc_h["harness_breaks"]] == [(M5, H_OLD, H_NEW)]
       and "harness changes 1" in rw.summary_line(doc_h)
       and f"- Mac16,9 Qwen 3 0.6B short-chat GPU {M5}: harness {H_OLD} -> {H_NEW}" in rw.markdown(doc_h),
       f"the break counted and listed ({doc_h['harness_breaks']})")
    way = {"device": "Mac16,9", "model": "Qwen 3 0.6B", "task": "short-chat", "backend": "GPU", "campaign": M6, "captured": "2026-09-22", "metrics": ["decode_tps"],
           "said": "4 threads; before, 9 threads."}
    ok(doc_h["way_breaks"] == rw.way_breaks(doc_h["series"]) and doc_h["meta"]["way_changes"] == len(doc_h["way_breaks"])
       and any(M6 in line and way["said"] in line for line in rw.markdown(dict(doc_h, way_breaks=[way])).splitlines()),
       "where the bench measures in a new way stands in the document, is counted, and is listed with what is new")
    asked, real = [], rw.cell_defs
    rw.cell_defs = lambda root_, cfg_, rows=None: (asked.append(rows), real(root_, cfg_, rows))[1]
    try:
        rw.compute(root_h, summary_h, cfg)
    finally:
        rw.cell_defs = real
    ok([len(rows or ()) for rows in asked] == [len(rows_h)], "which allocation a row stands for is read from the summary the watch was given, not from the repository's own")
    looped = [dict(harness_stamp=H_NEW, run_flags=flags) for flags in ("reply-repeats-itself", "")]
    ok([rw.harness_of([r]) for r in looped] == [f"{H_NEW} (the reply repeats itself)", H_NEW],
       "a point whose reply repeats itself carries that in its stamp: it is held against its like only")
    other = [dict(harness_stamp=H_NEW, campaign=c, engine_version=v, run_flags="engine-part-of-another-build-b7")
             for c, v in (("one", "b8"), ("two", "b8"), ("two", "b9"), ("two", "b9"))]
    ok([rw.harness_of([r]) for r in other[:1]] == [f"{H_NEW} (llama.cpp loaded a CPU library from another build (b7) in this run, so this number "
                                                   "does not show this version: one b8)"]
       and len({rw.harness_of([r]) for r in other}) == 3,
       "a point that shows another build's library is held against nothing, its like in another campaign or of another version included")
    result, judged = rw.judge({"metrics": [{"metric": "decode_tps", "prev_campaign": M2}]}, mac_h, M5, cfg)
    ok(result == "unjudged" and f"the retake's harness is {H_NEW}, the previous point's {H_OLD}" in judged[0].get("why", ""),
       f"a retake on another harness stamp than its previous point is not judged ({result}: {judged[0].get('why')})")
    p = subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "regression_watch.py"), "--root", root_h,
                        "--definitions", defs_path], capture_output=True, text=True)
    ok(p.returncode == 0 and f"| {M5} | harness {H_OLD} -> {H_NEW} (not compared)" in p.stdout,
       f"the console lists the break: exit {p.returncode}")
    ok(doc["meta"]["harness_changes"] == 0 and doc_p["meta"]["harness_changes"] == 0 and not doc["harness_breaks"],
       "the series of (a) and (a') carry one stamp each: no harness break, their red points unchanged")

    print("--- (b) a red point that is its cell's newest sitting -> one pending retake, the row byte for byte")
    now = datetime.datetime(2026, 9, 16, 3, 0)
    sitting = [f"results/raw/{W3.replace('-android', '-anchor-android')}", f"results/raw/{W3}"]
    resp = rw.respond(doc, sitting, root, state, cfg, now=now)
    ret = rw.load_state(state, rw.RETAKES)
    e = ret[0] if ret else {}
    ok(len(ret) == 1 and e.get("status") == "pending" and e.get("device") == "s26"
       and e.get("id") == "2026-09-16-s26-gemma4e2b-cpu-short-chat", f"one pending retake: {e.get('id')}")
    ok(e.get("row") == CPU_ROW and e.get("cells_file") == "matrices/st-text.cells" and e.get("line") == 3,
       "its row is line 3 of the cells file the red sitting ran, byte for byte (spaces and comment kept)")
    mm = (e.get("metrics") or [{}])[0]
    ok(mm.get("metric") == "decode_tps" and mm.get("prev_campaign") == W2 and mm.get("engine_changed") is True
       and mm.get("prev_engine") == "v0.16.0" and round(mm.get("pct"), 2) == -5.05 and mm["spread"] == 0,
       "the retake stores the percentage, previous campaign, engines and original spread")
    rw.respond(doc, sitting, root, state, cfg, now=now)
    ok(len(rw.load_state(state, rw.RETAKES)) == 1, "the same sitting again: no second retake (the first covers it)")
    later = rows + runs("2026-09-22-dashboard-v1-s26-android", S, "android", cpu, GEMMA, "short-chat", 22, 17,
                        "v0.18.0", 9.0, 50.0, 2000)
    write_summary(os.path.join(tmp, "later.csv"), later)
    resp2 = rw.respond(rw.compute(root, os.path.join(tmp, "later.csv"), cfg), sitting, root,
                       os.path.join(tmp, "state-later"), cfg, now=now)
    ok(not resp2["queued"] and any("not its cell's newest sitting" in n for n in resp2["notes"]),
       "a red point a newer sitting has replaced: no retake")
    # the same drop, with the model file each side names in its records
    for new_sha, other in (("b" * 64, True), ("a" * 64, False), (None, False)):
        rows_ = [dict(r) for r in rows]
        for n, r in enumerate(rows_):
            camp = os.path.basename(r["campaign"])
            if camp == "2026-08-26-dashboard-v1-s26-android":
                r["engine_version"] = "v0.19.0"         # W3's version here: it was as slow once before
            if r["runtime"] == cpu and camp in (W2, W3):
                sha = "a" * 64 if camp == W2 else new_sha
                r["source"] = f"results/raw/{camp}/app-path-android/other-{other}-{n}-{(sha or 'none')[0]}.json"
                write(os.path.join(root, r["source"]), json.dumps({"model": {"id": GEMMA, "file": "m.litertlm", **({"sha256": sha} if sha else {})}}))
        path = os.path.join(tmp, f"two-files-{other}.csv")
        write_summary(path, rows_)
        found = rw.compute(root, path, cfg)
        lines = [ln for ln in rw.markdown(found).splitlines() if f"| {W3} | " in ln]
        with contextlib.redirect_stdout(io.StringIO()) as out:
            rw.main(["--root", root, "--summary", path, "--definitions", defs_path])
        printed = [ln for ln in out.getvalue().splitlines() if f"| {W3} | " in ln]
        resp3 = rw.respond(found, sitting, root, os.path.join(tmp, f"state-two-files-{new_sha}"), cfg, now=now)
        words = "the model file is another one"
        which = f"{words}: {'a' * 12} -> {'b' * 12}"
        cmp = rw.compare(found, dict(found, series=json.loads(json.dumps(found["series"]))))       # a page that knows no files
        reds = sum(x["campaign"] == W3 for x in found["red"])
        ok(cmp["equal"] and cmp["red"] == ({"bench": 0, "page": 0, "other_file": reds} if other else {"bench": reds, "page": reds})
           and (f"(red bench 0, page 0; {reds} more with another model file, not called red; series" in rw.compare_line(cmp)) == other,
           f"the comparison with the page {'counts them apart' if other else 'counts them as red'} ({rw.compare_line(cmp)})")
        # decode, prompt speed and memory; on one file the prompt speed of a short chat is told and not called (same_way.OF_THE_PROMPT)
        short = [ln for ln in lines if not other and ln.endswith("| unconfirmed | True |")]
        lines, printed = [ln for ln in lines if ln not in short], [ln for ln in printed if not ln.startswith("  unconfirmed ")]
        n = len(lines)
        ok(n == len(printed) == 3 - len(short) and [ln.split(" | ")[5] for ln in short] == ["prefill"] * (not other)
           and all((words in ln) == (which in ln) == other for ln in lines + printed)
           and all(ln.startswith("  file " if other else "  no verdict ") and ("red on the page" in ln) != other for ln in printed)
           and all(("| yes |" in ln) != other for ln in lines)
           and all(("in this session (not decided here) |" in ln) != other for ln in lines)
           and (found["meta"]["red"], found["meta"]["other_file"]) == ((0, n) if other else (n, 0))
           and (f"{n} with another model file (not compared)" in rw.summary_line(found)) == other,
           f"a drop {'between two model files is no red one, in the lines, the table and the counts' if other else 'on one file, or without a sha256, stays red'}")
        by_hand = ("no retake (android/engine-pins.json has no build v0.16.0), no pair with the same file exists yet, started by hand: "
                   "./bench bisect matrices/st-text.cells:3 --good v0.16.0 --bad v0.19.0 --metric decode --route adb:s26")
        ok(bool(resp3["queued"]) != other and any(f"vs {W2} ({which}): {by_hand}" in n for n in resp3["notes"]) == other,
           f"{'no retake for it where the older build is not known, and the note says why and what a person can start' if other else 'its retake as before'}")
        if other:
            # The short prompt stays out of the pair even when the file changed. Also exercise all three
            # metrics with a recorded length large enough for a prompt speed (the task name is a fallback).
            ok(any("too short to judge" in line and "no retake" in line for line in resp3["notes"]),
               "the short prompt is not retaken across a file change")
            write_summary(path, [dict(r, prompt_tokens="256") if r["runtime"] == cpu else r for r in rows_])
            pair_cases(tmp, root, cfg, rw.compute(root, path, cfg), sitting, now)
    noted = rw.respond(doc, [f"results/raw/{M2}"], root, os.path.join(tmp, "state-own-build"), cfg, now=now)
    ok(not noted["queued"] and any("another build or file of v0.16.0" in n and "no retake" in n for n in noted["notes"]), "a step of our own build queues no retake, and the note says why")
    path = os.path.join(tmp, "new-version.csv")
    write_summary(path, [dict(r, engine_version="v0.17.0") if r["campaign"] == f"results/raw/{M2}" else r for r in rows])
    rw.respond(rw.compute(root, path, cfg), [f"results/raw/{M2}"], root, state, cfg, now=now)
    mac_e = next((x for x in rw.load_state(state, rw.RETAKES) if x["device"] == "m4max"), {})
    ok(mac_e.get("row") == "mac litert-lm litert-community/Qwen3-0.6B short-chat"
       and mac_e["metrics"][0]["metric"] == "mem_peak_mb"
       and mac_e["metrics"][0]["verdict"] == "unjudged", "the Mac's unjudged memory drop queues a retake")
    resp = rw.respond(doc_p, [M4], root_p, os.path.join(tmp, "state-same-build"), cfg, now=now)
    ok(not resp["queued"], "a newest same-build drop queues no retake")
    for i, pct in enumerate((5, 10, 20, 30)):
        prev = f"peer {i} before"
        mac_h["points"].extend([
            {"campaign": prev, "engine": "v0.16.0", "vs_prev": {}},
            {"campaign": f"peer {i} after", "engine": "v0.16.0",
             "vs_prev": {"decode_tps": {"pct": pct, "prev_campaign": prev}}},
        ])
    for artifact, changed in (([], False), (["new"], None), (["new"], True)):
        point(mac_h, M5)["engine_artifact"] = ["old"] if changed is True else []
        point(mac_h, M6)["engine_artifact"] = artifact
        apply_verdicts([mac_h], ["decode_tps"])
        vp = point(mac_h, M6)["vs_prev"]["decode_tps"]
        resp = rw.respond(doc_h, [M6], root_h, os.path.join(tmp, f"state-within-{changed}"), cfg, now=now)
        ok(vp["verdict"] == "within-spread" and vp["build_changed"] is changed
           and [x["metrics"][0]["verdict"] for x in resp["queued"]] == ([] if changed is False else ["within-spread"]),
           f"within-spread stays a page verdict, retake eligibility follows build_changed={changed}")
    st2 = os.path.join(tmp, "state-attempts")
    rw.save_state(st2, rw.RETAKES, [dict(e, id="x1"), dict(e, id="x2")])
    rw.finish_retakes(st2, ["x1"], 0, "ok", "results/raw/2026-09-16-dashboard-v1-s26-retake-x-android")
    rw.finish_retakes(st2, ["x2"], 4, "anchor-collapse", "")
    mid = {x["id"]: x["status"] for x in rw.load_state(st2, rw.RETAKES)}
    rw.finish_retakes(st2, ["x2"], 4, "anchor-collapse", "")
    end = {x["id"]: x for x in rw.load_state(st2, rw.RETAKES)}
    ok(end["x1"]["status"] == "done" and end["x1"]["retake_campaign"].endswith("-retake-x-android")
       and mid["x2"] == "pending" and end["x2"]["status"] == "abandoned" and len(end["x2"]["attempts"]) == 2,
       "exit 0 -> done with its campaign; a sitting that does not admit -> pending, abandoned after two")
    st3 = os.path.join(tmp, "state-busy")
    rw.save_state(st3, rw.RETAKES, [dict(e, id="b1")])
    for _ in range(3):
        rw.finish_retakes(st3, ["b1"], rw.RETAKE_BUSY_EXIT, "the Mac measurement window is held by another process", "")
    busy_mid = rw.load_state(st3, rw.RETAKES)[0]
    rw.finish_retakes(st3, ["b1"], 4, "anchor-collapse", "")
    after_one = rw.load_state(st3, rw.RETAKES)[0]["status"]
    rw.finish_retakes(st3, ["b1"], 4, "anchor-collapse", "")
    busy_end = rw.load_state(st3, rw.RETAKES)[0]
    ok(busy_mid["status"] == "pending" and len(busy_mid["attempts"]) == 3 and after_one == "pending"
       and busy_end["status"] == "abandoned" and len(busy_end["attempts"]) == 5,
       "busy exits (nothing ran) are logged and not counted: pending after three, abandoned after two sittings that ran")
    sup_root = os.path.join(tmp, "root-supersede")
    sup_cells = os.path.join(sup_root, e["cells_file"])
    write(sup_cells, f"# the cells file the red sitting ran\n{e['row']}\n")
    st4 = os.path.join(tmp, "state-supersede")
    rw.save_state(st4, rw.RETAKES, [dict(e, id="s1", status="pending", created=rw.now_text(now))])
    kept = rw.pending_retakes(st4, e["device"], now=now, root=sup_root)
    counted = rw.pending_counts(st4, root=sup_root).get(e["device"])
    write(sup_cells, f"# the cells file the red sitting ran\n{e['row'].split('#', 1)[0].rstrip()} context-tokens=4096\n")
    moved = rw.pending_counts(st4, root=sup_root).get(e["device"])
    gone = []
    left = rw.pending_retakes(st4, e["device"], now=now, root=sup_root, gone=gone)
    s1 = rw.load_state(st4, rw.RETAKES)[0]
    ok([x["id"] for x in kept] == ["s1"] and counted == 1 and moved is None and left == []
       and s1["status"] == "superseded" and gone == [("s1", f"its row is no longer in {e['cells_file']}")],
       "a retake whose row left its cells file is not counted for the choice and is marked superseded, not run")
    st5 = os.path.join(tmp, "state-no-cells-file")
    rw.save_state(st5, rw.RETAKES, [dict(e, id="s2", status="pending", created=rw.now_text(now))])
    ok([x["id"] for x in rw.pending_retakes(st5, e["device"], now=now, root=os.path.join(tmp, "no-such-root"))] == ["s2"],
       "a cells file that is not there supersedes nothing (no row to compare): the retake stays pending")
    result, judged = rw.judge(e, None, "x", cfg)
    ok(result == "unjudged" and all("define this cell no more" in j["why"] for j in judged),
       f"no series of the retake's cell any more: unjudged, the row changed ({judged[0].get('why')})")
    old = rw.pending_retakes(state, "s26", now=now + datetime.timedelta(days=8), write=False)
    ok(old == [] and rw.pending_retakes(state, "s26", now=now)[0]["id"] == e["id"],
       "a pending retake past seven days is expired; within them it is the device's pending one")

    print("--- (c) the job: a pending retake before the weekly set; a retake sitting is not the week's")
    import dashboard_job as dj
    import dashboard_job_selftest as djs
    dj.gone_runs.nowhere = lambda top, campaigns: set()     # runs made up without a folder are runs by hand here (the real one: scripts/test_gone_runs.py)
    dj.LOG_DIR = os.path.join(tmp, "joblogs")
    dj.ANDROID_LOCK_DIR = tmp
    bin_dir, fstate = os.path.join(tmp, "bin"), os.path.join(tmp, "adbstate")
    os.makedirs(bin_dir)
    os.makedirs(fstate)
    fake_adb = os.path.join(bin_dir, "fake-adb.py")
    write(fake_adb, djs.FAKE_ADB.replace("__STATE__", repr(fstate)))
    real_sh = dj.sh
    dj.sh = lambda cmd, **kw: real_sh([sys.executable, fake_adb, *cmd[1:]] if cmd[0] == "adb" else cmd, **kw)
    write(os.path.join(fstate, "devices.txt"), "FAKE-A\nFAKE-B\nFAKE-S\n")
    # the fake phone holds every side build the real anchors file launches: a retake sitting's file starts with
    # those anchor rows, and the job skips a file whose build the phone lacks (android_side_builds_missing)
    write(os.path.join(fstate, "engines.txt"), "\n".join(dj.side_build_tools("matrices/anchors.cells")) + "\n")
    real_pgrep = dj.pgrep
    dj.pgrep = lambda pattern: []     # host drivers of other jobs are not this test's business
    jnow = datetime.datetime.now().astimezone().replace(hour=2, minute=0, second=0, microsecond=0)

    def jrow(camp, dev, **delta):
        t = (jnow - datetime.timedelta(**delta)).astimezone(datetime.timezone.utc)
        return {"campaign": f"results/raw/{camp}", "platform": "android", "timestamp": t.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "device": dev}
    sched = {"devices": {"alpha": {"platform": "android", "display": "Fake A", "identifier": "FakeA", "serial": "FAKE-A",
                                   "hold": os.path.join(tmp, "hold_a")},
                         "beta": {"platform": "android", "display": "Fake B", "identifier": "FakeB", "serial": "FAKE-B",
                                  "hold": os.path.join(tmp, "hold_b")}}}
    week = [jrow("now-dashboard-v1-alpha-android", "FakeA", minutes=30), jrow("d14-dashboard-v1-beta-android", "FakeB", days=14)]

    def choose(rows_, retakes, skip=frozenset()):
        k, _, rep = dj.resolve_device(sched, "auto", now=jnow, rows=rows_, admitted={}, retakes=retakes, skip=skip)
        return k, {x["key"]: x for x in rep}
    k, rep = choose(week, {})
    ok(k == "beta" and rep["alpha"]["state"] == "done", f"no retake: alpha done this week, beta pending -> {k}")
    k, rep = choose(week, {"alpha": 1})
    ok(k == "alpha" and rep["alpha"].get("weekly_done") is True and "1 retake pending" in rep["alpha"]["detail"],
       f"alpha done this week with a pending retake: chosen before beta's weekly set -> {k} ({rep['alpha']['detail']})")
    rt = "now-dashboard-v1-beta-retake-gemma4e2b-cpu-short-chat-android"
    k, rep = choose(week + [jrow(rt, "FakeB", minutes=10)], {}, skip={f"results/raw/{rt}"})
    ok(k == "beta" and rep["beta"]["state"] == "candidate",
       f"beta's retake sitting this week (SESSION.json names retakes) is not its weekly session -> {k}")
    k, rep = choose(week + [jrow(rt, "FakeB", minutes=10)], {})
    ok(k is None, "the same campaign without that SESSION.json mark (a by-hand -retake) counts as before -> no device")

    half = os.path.join(tmp, "set-android-h1.cells")
    write(half, "android llama.cpp unsloth/Qwen3-0.6B-GGUF short-chat anchor=1 runs=3 file=Qwen3-0.6B-Q4_K_M.gguf\n")
    s26 = {"platform": "android", "display": "Fake S", "identifier": "FakeS", "serial": "FAKE-S", "cpu_mask": "",
           "hold": os.path.join(tmp, "hold_s"), "storage_gb_full": 100, "timeout_hours": 3,
           "split": [{"cells": half, "min_free_gb": 1}]}
    sched_path = os.path.join(tmp, "schedule-job.json")
    write(sched_path, json.dumps({"anchors": "matrices/anchors.cells", "cells": half, "devices": {"s26": s26}}))
    cpu_entry = dict(e, created=rw.now_text(), status="pending", device="s26",
                     row="android litert-lm litert-community/gemma-4-E2B-it-litert-lm short-chat backend=cpu "
                         "cooldown=300 file=gemma-4-E2B-it.litertlm")

    def job(*argv):
        buf, saved = io.StringIO(), sys.argv
        sys.argv = ["dashboard_job.py", *argv, "--schedule", sched_path]
        try:
            with contextlib.redirect_stdout(buf):
                code = dj.main()
        finally:
            sys.argv = saved
        return code, buf.getvalue().splitlines()

    def index(lines, needle):
        return next((i for i, ln in enumerate(lines) if needle in ln), None)

    def free(stem):
        """The name that the job gives: the first -r<n> whose anchor phase is not on disk. A real run of this day has its records in results/raw."""
        n = 1
        while os.path.isdir(os.path.join(dj.ROOT, dj.campaign_rel(stem + (f"-r{n}" if n > 1 else "") + "-anchor", "android"))):
            n += 1
        return stem + (f"-r{n}" if n > 1 else "")

    def campaign(lines, suffix=""):
        match = re.search(rf" campaign base (\d{{4}}-\d\d-\d\d)-dashboard-v1-s26{suffix}(?:-r\d+)? ",
                          "\n".join(lines))
        return free(f"{match[1]}-dashboard-v1-s26{suffix}") if match else ""

    def retake_list(lines):
        match = re.search(r"one sitting over (.+/retake-\d{4}-\d\d-\d\d-s26\.cells) before", "\n".join(lines))
        return match[1] if match else ""

    chat_suffix, proto_suffix = "-retake-gemma4e2b-cpu-short-chat", "-retake-qwen306b-gpu-protocol-1024"
    rw.save_state(dj.LOG_DIR, rw.RETAKES, [cpu_entry])
    code, lines = job("s26", "--dry-run", "--once")
    gen = retake_list(lines)
    chat, wbase = campaign(lines, chat_suffix), campaign(lines)
    r_m = index(lines, f"bench matrix {gen} --platform android --campaign {chat} ")
    r_a = index(lines, f"--campaign {chat}-anchor ")
    w_a = index(lines, f"--campaign {wbase}-anchor ")
    ok(code == 0 and None not in (r_m, r_a, w_a) and r_a < r_m < w_a,
       f"dry run: the retake sitting's anchor and its bench matrix line (…-retake-<slug>) before the weekly set's (exit {code})")
    posts = [i for i, ln in enumerate(lines) if "post: $ " in ln]
    ok(len(posts) == 2 and posts[0] < w_a and f"results/raw/{chat}-android" in lines[posts[0]],
       "the retake sitting closes with its own post line, before the weekly set starts")
    with open(os.path.join(ROOT, "matrices", "anchors.cells")) as fh:
        real_anchors = [ln.rstrip("\n") for ln in fh if ln.split("#", 1)[0].strip().startswith("android ")]
    with open(os.path.join(dj.ROOT, gen)) as fh:
        body = [ln.rstrip("\n") for ln in fh if ln.split("#", 1)[0].strip()]
    ok(body == real_anchors + [cpu_entry["row"]], "the generated cells file: the android anchor rows byte for byte, then the retake row")
    ok(any("retake profile: none" in ln for ln in lines) and index(lines, "bench profile ") is None,
       "a text-task retake: no profile pair, the reason logged")
    ok(rw.load_state(dj.LOG_DIR, rw.RETAKES)[0]["status"] == "pending", "a dry run leaves the retake pending")
    start = datetime.datetime(2027, 1, 5, 23, 59, 59)
    at = start
    rw.save_state(dj.LOG_DIR, rw.RETAKES, [dict(cpu_entry, created=rw.now_text(start.astimezone()))])
    real_retake_file = dj.retake_file

    class Clock(datetime.datetime):
        @classmethod
        def now(cls, tz=None):
            return at.astimezone(tz) if tz else at

    class Day(datetime.date):
        @classmethod
        def today(cls):
            return at.date()

    def retake_file(*args):
        nonlocal at
        result = real_retake_file(*args)
        at += datetime.timedelta(seconds=2)
        return result

    with mock.patch.multiple(dj.datetime, datetime=Clock, date=Day), mock.patch.object(dj, "retake_file", retake_file):
        code, lines = job("s26", "--dry-run", "--once")
    day = start.date().isoformat()
    ok(code == 0 and f"retake-{day}-s26.cells" in retake_list(lines) and campaign(lines, chat_suffix).startswith(day),
       "a retake across midnight uses its starting day for the list and the campaign")
    proto_entry = dict(cpu_entry, id="p1", slug="qwen306b-gpu-protocol-1024", row=PROTO_ROW,
                       task="native-benchmark-1024x256", arm="litert-lm-gpu")
    rw.save_state(dj.LOG_DIR, rw.RETAKES, [proto_entry])
    code, lines = job("s26", "--dry-run", "--once")
    gen, proto, wbase = retake_list(lines), campaign(lines, proto_suffix), campaign(lines)
    pm = index(lines, f"bench matrix {gen} --platform android --campaign {proto} ")
    pp = index(lines, f"bench profile {gen} --campaign {proto}")
    ok(code == 0 and None not in (pm, pp) and pm < pp < index(lines, f"--campaign {wbase}-anchor "),
       "an android native-benchmark retake: ./bench profile over the same file into the payload campaign, after its matrix line")
    rw.save_state(dj.LOG_DIR, rw.RETAKES, [])
    code, lines = job("s26", "--dry-run", "--once")
    wbase = campaign(lines)
    ok(code == 0 and index(lines, "-retake-") is None and index(lines, f"--campaign {wbase}-anchor ") is not None,
       "no pending retake: no retake line, the weekly set as before")
    rw.save_state(dj.LOG_DIR, rw.RETAKES, [cpu_entry])
    code, lines = job("s26", "--dry-run", "--once", "--no-retake")
    ok(index(lines, "-retake-") is None, "--no-retake: the weekly set only")
    litert_anchor = next(ln for ln in real_anchors if ln.split()[1] == "litert-lm")
    rw.save_state(dj.LOG_DIR, rw.RETAKES, [dict(cpu_entry, row=litert_anchor)])
    text, rows_written = rw.retake_cells_text(ROOT, "matrices/anchors.cells", "android", rw.load_state(dj.LOG_DIR, rw.RETAKES))
    ok(rows_written == real_anchors, "a retake row identical to an anchor row is written once")
    twice = [cpu_entry, dict(cpu_entry, id="again", row=cpu_entry["row"].replace("cooldown=300", "cooldown=60"))]
    text, rows_written = rw.retake_cells_text(ROOT, "matrices/anchors.cells", "android", twice)
    ok(rows_written == real_anchors + [cpu_entry["row"]] and "# again: the same cell as another retake row" in text,
       "two retakes of one cell: one row (validate_cells refuses a cell twice in a file)")
    in_turns = dict(cpu_entry, id="mac", row="mac llama.cpp unsloth/Qwen3-4B-GGUF/Q4_K_M short-chat turns=k1 runs=4 context-tokens=2048")
    text, rows_written = rw.retake_cells_text(ROOT, "matrices/anchors.cells", "mac", [in_turns])
    alone = os.path.join(dj.LOG_DIR, "mac-retake.cells")
    with open(alone, "w") as fh:
        fh.write(text)
    checked = subprocess.run([sys.executable, os.path.join(ROOT, "scripts/validate_cells.py"), alone], capture_output=True, text=True)
    ok(checked.returncode == 0 and rows_written[-1] == in_turns["row"].replace(" turns=k1", ""),
       f"a Mac row that ran in turns is taken again alone, without turns= {checked.stdout[-200:]}")
    real_rows, real_adm = dj.load_rows, dj.load_admission
    # the job's auto path reads the real clock: a row 40 min old is "done this week" except in the first 40 min
    # after Monday 00:00 local, so the row is stamped no earlier than one minute into this week (found 2026-10-19 00:02)
    real_now = datetime.datetime.now().astimezone()
    t = max(real_now - datetime.timedelta(minutes=40),
            dj.week_start(real_now) + datetime.timedelta(minutes=1)).astimezone(datetime.timezone.utc)
    done_rows = [{"campaign": f"results/raw/{wbase}-android", "platform": "android", "device": "FakeS",
                  "timestamp": t.strftime("%Y-%m-%dT%H:%M:%SZ")}]
    dj.load_rows, dj.load_admission = (lambda path=None: done_rows), (lambda: {})
    rw.save_state(dj.LOG_DIR, rw.RETAKES, [cpu_entry])
    code, lines = job("auto", "--dry-run")
    chat = campaign(lines, chat_suffix)
    ok(code == 0 and index(lines, "auto chose s26") is not None
       and index(lines, f"--campaign {chat} ") is not None
       and not campaign(lines)
       and index(lines, "=== done: OK (the retake sitting only: the weekly set is done this week)") is not None,
       "auto, the weekly set done this week and a retake pending: the firing runs the retake sitting only")
    rw.save_state(dj.LOG_DIR, rw.RETAKES, [])
    code, lines = job("auto", "--dry-run")
    ok(code == 0 and index(lines, "nothing pending this week") is not None and index(lines, "bench matrix") is None,
       "auto, the weekly set done and no retake: nothing pending, nothing planned")
    rw.save_state(dj.LOG_DIR, rw.RETAKES, [cpu_entry])
    code, lines = job("auto", "--dry-run", "--no-retake")
    ok(code == 0 and index(lines, "nothing pending this week") is not None,
       "auto --no-retake: a pending retake does not make a done device a candidate")
    dj.load_rows, dj.load_admission = real_rows, real_adm
    write(os.path.join(dj.LOG_DIR, rw.RETAKES), "{not json")
    code, lines = job("s26", "--dry-run", "--once")
    wbase = campaign(lines)
    ok(code == 0 and index(lines, "WARN retake state unusable") is not None and index(lines, "-retake-") is None
       and index(lines, f"--campaign {wbase}-anchor ") is not None,
       "an unreadable retakes.json: one WARN line, no retake, the weekly set as before")
    dj.pgrep, dj.sh = real_pgrep, real_sh

    print("--- (d) a retake still red on another engine -> one bisect request; the same engine or back within the line -> none")
    RT = "2026-09-16-dashboard-v1-s26-retake-gemma4e2b-cpu-short-chat-android"
    RTA = RT.replace("-android", "-anchor-android")
    gen_rel = "logs/dashboard-job/retake-2026-09-16-s26.cells"
    rw.finish_retakes(state, [e["id"]], 0, "ok", f"results/raw/{RT}", cells_file=gen_rel,
                      suffix="retake-gemma4e2b-cpu-short-chat")

    def retake_world(decode, day, engine="v0.18.0", name=RT):
        rows_ = rows + runs(name, S, "android", cpu, GEMMA, "short-chat", day, 18, engine, decode, 50.0, 2000)
        path = os.path.join(tmp, f"retake-{decode}-{day}-{engine}.csv")
        write_summary(path, rows_)
        session(root, name, "s26", cells=gen_rel, retake={"ids": [e["id"]], "cells_file": gen_rel, "rows": [CPU_ROW]})
        session(root, name.replace("-android", "-anchor-android"), "s26", phase="anchor")
        return rw.compute(root, path, cfg)
    # a session that left no number of the cell, and one that the post step held: once more, then no more, and the drop is never queued a second time
    nothing = os.path.join(tmp, "retake-nothing.csv")
    write_summary(nothing, rows)
    session(root, RT, "s26", cells=gen_rel, retake={"ids": [e["id"]], "cells_file": gen_rel, "rows": [CPU_ROW]})
    session(root, RTA, "s26", phase="anchor")
    for how in ("empty", "held"):
        st_again, words = os.path.join(tmp, f"state-again-{how}"), []
        rw.save_state(st_again, rw.RETAKES, [{k: v for k, v in e.items() if k not in ("attempts", "retake_campaign", "ended")} | {"status": "pending"}])
        for n, status in ((1, "pending"), (2, "abandoned")):
            rw.finish_retakes(st_again, [e["id"]], 0, "ok", f"results/raw/{RT}", now=now)
            for look in range(2):       # a post can look at one sitting twice
                words.append(rw.respond(rw.compute(root, nothing, cfg), [RTA, RT], root, st_again, cfg, now=now)["notes"][0] if how == "empty"
                             else " ".join(rw.held_retakes(st_again, [RTA, RT], "its sitting is held (reply-cut)", now)))
            left = rw.load_state(st_again, rw.RETAKES)
            ok(len(left) == 1 and left[0]["status"] == status and len(left[0]["attempts"]) == n
               and ("left no point" if how == "empty" else "reply-cut") in left[0]["attempts"][-1]["reason"], f"{how}, session {n}: {status} ({left[0]['attempts'][-1]['reason'][:90]})")
            if n == 1:
                same = rw.respond(doc, sitting, root, st_again, cfg, now=now)
                ok(not [x for x in same["queued"] if x["series"] == e["series"]] and any(f"retake {e['id']} (pending) covers it" in x for x in same["notes"]), f"{how}: the drop is not queued a second time")
        ok(["measured again in the device's next session" in w for w in words] == [True, False, False, False] and "given up after 2 sessions" in words[2]
           and "given up" not in words[3], f"{how}: said once for each session ({[w[-70:] for w in words]})")
    rw.save_state(st_again, rw.RETAKES, [dict(e, status="done", retake_campaign=f"results/raw/{RT}", ended="2026-09-16 10:00:00", judged_at="2026-09-16 10:05:00")])
    ok(rw.held_retakes(st_again, [RT], "x", now) == [] == rw.held_retakes(st_again, ["another-folder"], "x", now), "one that is judged already, or of another set of runs, stays as it is")
    # the first session is held, the second one is judged, and then the first is posted after all: the second one has the word
    second, st_late, at = RT.replace("2026-09-16", "2026-09-17"), os.path.join(tmp, "state-late"), lambda day, hour: datetime.datetime(2026, 9, day, hour)
    both = os.path.join(tmp, "retake-late.csv")
    write_summary(both, rows + [r for name, day, speed in ((RT, 16, 9.0), (second, 17, 9.5)) for r in runs(name, S, "android", cpu, GEMMA, "short-chat", day, 18, "v0.18.0", speed, 50.0, 2000)])
    session(root, second, "s26", cells=gen_rel, retake={"ids": [e["id"]], "cells_file": gen_rel, "rows": [CPU_ROW]})
    both = rw.compute(root, both, cfg)
    fresh = {k: v for k, v in e.items() if k not in ("attempts", "retake_campaign", "ended")} | {"status": "pending"}
    for read, result, asked in ((True, "cleared", 0), (False, "red-stays", 1)):
        rw.save_state(st_late, rw.RETAKES, [dict(fresh)])
        rw.finish_retakes(st_late, [e["id"]], 0, "ok", f"results/raw/{RT}", now=at(16, 20))
        rw.held_retakes(st_late, [RT], "its sitting is held (reply-cut)", at(16, 21))
        rw.finish_retakes(st_late, [e["id"]], 0, "ok", f"results/raw/{second}", now=at(17, 20))
        if read:
            rw.respond(both, [second], root, st_late, cfg, now=at(17, 21))
        else:       # the second one is held too, and nobody has read it
            rw.held_retakes(st_late, [second], "its sitting is held (reply-cut)", at(17, 21))
        rw.respond(both, [RT], root, st_late, cfg, now=at(18, 12))
        left, n = rw.load_state(st_late, rw.RETAKES)[0], len(rw.load_state(st_late, rw.REQUESTS))
        ok((left["result"], left["status"], n) == (result, "done", asked), f"the held first session posted late, the second {'judged' if read else 'held too'}: {left['result']}, {n} bisect requests")
    rw.save_state(st_late, rw.RETAKES, [dict(fresh, status="done", retake_campaign=f"results/raw/{RT}", attempts=[{"at": "x", "exit": rw.RETAKE_BUSY_EXIT, "reason": "busy", "campaign": ""}])])
    left = (rw.held_retakes(st_late, [RT], "x", now), rw.load_state(st_late, rw.RETAKES)[0])
    ok(len(left[0]) == 1 and left[1]["status"] == "pending" and [a["reason"] for a in left[1]["attempts"]] == ["busy"], "only busy tries on record: pending again, and the record of the tries stays as it is")
    later_day = retake_world(9.0, 16)    # 2026-09-16 UTC: a later day than the red point's (09-15)
    rp = point(series_of(later_day, S, cpu, "short-chat"), RT)
    ok(rp["shown"] and rp["vs_prev"]["decode_tps"]["prev_campaign"] == W3 and not rp["vs_prev"]["decode_tps"]["regression"],
       "on a later UTC day the page compares the retake with the red point itself (-0.3 %, not red)")
    resp = rw.respond(later_day, [f"results/raw/{RTA}", f"results/raw/{RT}"], root, state, cfg, now=now)
    j = (resp["judged"] or [{}])[0]
    reqs = rw.load_state(state, rw.REQUESTS)
    req = reqs[0] if reqs else {}
    ok(j.get("result") == "red-stays" and round(j["metrics"][0]["pct"], 2) == -5.36,
       f"the retake judged against the red point's previous point {W2}: red stays ({j.get('result')})")
    ok(any(n.startswith(f"retake {e['id']}: the drop is there again: decode -5.36 % vs {W2} (no verdict") for n in resp["notes"]),
       "the note about it says that the drop is there again, and has no verdict of its own")
    ok(len(reqs) == 1 and req.get("good") == "v0.16.0" and req.get("bad") == "v0.18.0" and req.get("route") == "ddp:m1q-36"
       and req.get("verdict") == "speed:decode<=-5%" and req.get("row") == CPU_ROW and req.get("status") == "pending",
       f"one bisect request: good v0.16.0, bad v0.18.0, verdict speed:decode<=-5%, route ddp:m1q-36 ({req.get('id')})")
    next_day = os.path.join(tmp, "state-next-day")
    shutil.copytree(state, next_day)
    again = rw.respond(later_day, [f"results/raw/{RTA}", f"results/raw/{RT}"], root, next_day, cfg, now=now + datetime.timedelta(days=1))
    ok(len(rw.load_state(next_day, rw.REQUESTS)) == 1 and not again["requests"] and f"bisect request {req.get('id')}: already written" in again["notes"]
       and sorted(os.listdir(next_day)) == sorted(os.listdir(state)), f"the same second run looked into again a day later: no second request and no second draft ({again['notes']})")
    bad_page_state = os.path.join(tmp, "state-unreadable-page")
    rw.save_state(bad_page_state, rw.RETAKES, rw.load_state(state, rw.RETAKES)[:1])
    write(page_path, "[]")
    p = subprocess.run(cli + ["--summary", os.path.join(tmp, "retake-9.0-16-v0.18.0.csv"),
                              "--respond", RTA, RT, "--state-dir", bad_page_state], capture_output=True, text=True)
    bad_page_requests = rw.load_state(bad_page_state, rw.REQUESTS)
    ok(p.returncode == 1 and "unreadable" in p.stdout and len(bad_page_requests) == 1
       and bad_page_requests[0]["status"] == "pending" and bad_page_requests[0]["good_campaign"] == W2,
       "a retake still writes its pending bisect request when the page document is unreadable")
    known_state = os.path.join(tmp, "state-known-spread")
    rw.save_state(known_state, rw.RETAKES, [dict(e, metrics=[dict(mm, spread=20)])])
    known_doc = retake_world(8.94, 16)
    resp_known = rw.respond(known_doc, [RT], root, known_state, cfg, now=now)
    judged = resp_known["judged"][0]
    ok(judged["result"] == "cleared" and round(judged["metrics"][0]["pct"], 1) == -6.0
       and judged["metrics"][0]["spread"] == 20 and not resp_known["requests"]
       and not rw.load_state(known_state, rw.REQUESTS),
       "a retake 6 % low against a known 20 % spread clears without a bisect request")
    legacy_state = os.path.join(tmp, "state-legacy")
    legacy_metric = {k: mm[k] for k in ("metric", "pct", "value", "prev_campaign", "prev_value",
                                       "prev_engine", "engine_changed", "regime")}
    legacy_retake = dict(e, metrics=[legacy_metric])
    write(os.path.join(legacy_state, rw.RETAKES),
          json.dumps({"schema": "autopilot-retakes.v1", "retakes": [legacy_retake]}))
    write(os.path.join(legacy_state, rw.REQUESTS),
          json.dumps({"schema": "autopilot-requests.v1", "requests": [req]}))
    legacy_pending = rw.pending_retakes(legacy_state, "s26", now=now)
    legacy_resp = rw.respond(later_day, [RT], root, legacy_state, cfg, now=now)
    ok(legacy_pending == [legacy_retake] and rw.load_state(legacy_state, rw.REQUESTS) == [req]
       and not legacy_resp["requests"], "old retakes and bisect requests load and keep their ids")
    s_legacy = series_of(known_doc, S, cpu, "short-chat")
    point(s_legacy, W3)["vs_prev"]["decode_tps"]["spread"] = 24.71
    result, legacy_judged = rw.judge(legacy_retake, s_legacy, RT, cfg)
    ok(result == "red-stays" and legacy_judged[0]["spread"] is None,
       "an old retake uses 5% even when its original comparison has a 24.71% spread")
    result, legacy_judged = rw.judge(dict(legacy_retake, red_campaign="unknown"), s_legacy, RT, cfg)
    ok(result == "red-stays" and legacy_judged[0]["spread"] is None,
       "an old retake with no original comparison also uses 5%")
    ok(req.get("tooling") == "not on this branch" and req.get("command") is None
       and "tooling not on this branch" in (req.get("why_no_command") or "")
       and any("tooling not on this branch" in n for n in resp["notes"]),
       "scripts/engine_bisect.py not in the tree: 'tooling not on this branch' logged, the request kept, no command")
    ok(not rw.load_state(state, rw.RETAKES)[0].get("result") is None
       and rw.load_state(state, rw.RETAKES)[0]["result"] == "red-stays",
       "the retake carries its verdict")
    ok(not any(x["id"] != e["id"] and x["device"] == "s26" for x in rw.load_state(state, rw.RETAKES)),
       "a retake sitting's red point queues no retake")
    write(os.path.join(root, "scripts", "engine_bisect.py"), "# stub\n")
    cmd, why, notes = rw.bisect_command(root, dict(e, row=CPU_ROW), "decode_tps", "v0.16.0", "main@1dadd00c", "ddp:m1q-36", "2026-01-01-x")
    ok(cmd == "python3 scripts/engine_bisect.py 2026-01-01-x --route ddp:m1q-36" and why is None and notes,
       f"with scripts/engine_bisect.py in the tree: the command names the request, which holds the row, and no line number: {cmd}")
    cmd, why, _ = rw.bisect_command(root, e, "decode_tps", "v0.18.0", "v0.18.0", "ddp:m1q-36", "x")
    ok(cmd is None and "same LiteRT-LM ref" in why, "an artifact-only change supplies no two distinct bisect refs")
    cmd, why, _ = rw.bisect_command(root, dict(mac_e), "mem_peak_mb", "v0.16.0", "v0.18.0", "none", "x")
    ok(cmd is None and why.startswith("no route"), f"the Mac: route none, no command ({why})")
    cmd, why, _ = rw.bisect_command(root, dict(e, row=CPU_ROW), "mem_peak_mb", "v0.16.0", "v0.18.0", "ddp:m1q-36", "x")
    ok(cmd is None and "no mem verdict" in why, f"a memory verdict: no command ({why})")
    os.remove(os.path.join(root, "scripts", "engine_bisect.py"))
    for decode, engine, what in ((9.0, "v0.16.0", "low again on the same engine"), (9.5, "v0.18.0", "back within the line")):
        st = os.path.join(tmp, f"state-{decode}")
        rw.save_state(st, rw.RETAKES, [dict(rw.load_state(state, rw.RETAKES)[0], result=None, status="done")])
        resp = rw.respond(retake_world(decode, 15, engine), [f"results/raw/{RTA}", f"results/raw/{RT}"], root, st, cfg, now=now)
        ok(not rw.load_state(st, rw.REQUESTS) and resp["judged"][0]["result"] == ("not-confirmed" if decode == 9.0 else "cleared"),
           f"{what}: no request ({resp['judged'][0]['result']}; {resp['notes'][-1][:90]})")

    print("--- (f) a red that stays across a model file change (the records' model.sha256) -> no request, no draft, "
          "whatever the engines; the same file -> the request")
    FNAME = "litert-community_gemma-4-E2B-it-litert-lm_gemma-4-E2B-it.litertlm"

    def file_world(prev_sha, retake_sha, tag):
        """The (d) world on another engine (v0.16.0 -> v0.18.0), each row of the previous point W2 and of the retake
        RT pointing at a record of its own (the summary's source column) that names the sha256 given (None: no
        sha256 field)."""
        rows_ = [dict(r) for r in rows] + runs(RT, S, "android", cpu, GEMMA, "short-chat", 16, 18, "v0.18.0", 9.0, 50.0,
                                               2000)
        n = 0
        for r in rows_:
            camp = os.path.basename(r["campaign"])
            if r["runtime"] != cpu or camp not in (W2, RT):
                continue
            sha = prev_sha if camp == W2 else retake_sha
            rel = f"results/raw/{camp}/app-path-android/{tag}-{n}.json"
            model = {"id": GEMMA, "file": FNAME, **({"sha256": sha} if sha else {})}
            write(os.path.join(root, rel), json.dumps({"model": model}))
            r["source"], n = rel, n + 1
        path = os.path.join(tmp, f"file-{tag}.csv")
        write_summary(path, rows_)
        session(root, RT, "s26", cells=gen_rel, retake={"ids": [e["id"]], "cells_file": gen_rel, "rows": [CPU_ROW]})
        session(root, RTA, "s26", phase="anchor")
        st = os.path.join(tmp, f"state-file-{tag}")
        rw.save_state(st, rw.RETAKES, [dict(rw.load_state(state, rw.RETAKES)[0], result=None, status="done")])
        return st, rw.respond(rw.compute(root, path, cfg), [f"results/raw/{RTA}", f"results/raw/{RT}"], root, st, cfg,
                              now=now)
    OLD_SHA, NEW_SHA = "03e7da1eb110" + "0" * 52, "bf1aba9ce8d9" + "1" * 52
    st, resp = file_world(OLD_SHA, NEW_SHA, "moved")
    j = (resp["judged"] or [{}])[0]
    fc = ((j.get("metrics") or [{}])[0]).get("file_changed") or {}
    drafts = [f for f in os.listdir(st) if f.startswith("regression-")]
    note = next((n for n in resp["notes"] if "file changed" in n), "")
    ok(j.get("result") == "red-stays" and j["metrics"][0].get("engine_changed") is True
       and fc.get("from") == OLD_SHA and fc.get("to") == NEW_SHA and fc.get("same_name") is True,
       f"the verdict names the move: red stays, engine v0.16.0 -> v0.18.0 and file {OLD_SHA[:12]} -> {NEW_SHA[:12]} "
       f"under one name ({j.get('result')}, {fc})")
    ok(not rw.load_state(st, rw.REQUESTS) and not drafts and not resp["requests"]
       and f"file changed (03e7da1eb110 -> bf1aba9ce8d9, the same file name {FNAME} with other bytes" in note
       and "no bisect request" in note
       and (rw.load_state(st, rw.RETAKES)[0].get("file_changed") or {}).get("to") == NEW_SHA,
       f"the file change wins over the engine change: no request, no draft, the note says so ({note[:150]})")
    st, resp = file_world(OLD_SHA, OLD_SHA, "same")
    reqs = rw.load_state(st, rw.REQUESTS)
    ok(len(reqs) == 1 and reqs[0].get("good") == "v0.16.0" and reqs[0].get("bad") == "v0.18.0"
       and os.path.exists(os.path.join(st, "regression-2026-09-16-gemma4e2b-cpu-short-chat.md"))
       and not any("file changed" in n for n in resp["notes"]),
       "the same sha256 on both points: the engine rule as before, one request and its draft")
    st, resp = file_world(None, NEW_SHA, "half")
    ok(len(rw.load_state(st, rw.REQUESTS)) == 1 and not any("file changed" in n for n in resp["notes"]),
       "a point whose records name no sha256 (written before the field): no file verdict, the engine rule as before")

    print("--- (e) the draft beside the request")
    draft = os.path.join(state, "regression-2026-09-16-gemma4e2b-cpu-short-chat.md")
    text = open(draft).read() if os.path.exists(draft) else ""
    ok(text and "## EN" in text and "## JA" in text and CPU_ROW in text and "9.03 tok/s" in text and "9.51 tok/s" in text
       and "9.00 tok/s" in text and "On Galaxy S26 (SM-S942Q), LiteRT-LM v0.18.0 runs Gemma 4 E2B" in text
       and f"./bench dashboard-job s26 --cells {gen_rel} --suffix retake-gemma4e2b-cpu-short-chat" in text,
       "EN and JA, the two points and the retake's number, the row, the command that re-measures it")
    bad = rw.DRAFT_REFUSED.findall(text)
    ok(not bad, f"no refused word in the draft ({bad or 'none'})")

    if _fails:
        print(f"\n{len(_fails)} failure(s); temp dir kept: {tmp}")
        return 1
    shutil.rmtree(tmp)
    print("\nselftest OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""Selftest of scripts/gap_fill.py and of its places in the dashboard job and the Android runner: no phone, no network, no
page. The nights and weeks are the job's own code on the benches of dashboard_job_selftest.py.

  python3 scripts/gap_fill_selftest.py [case ...]     all cases, or the named ones
"""
import argparse
import contextlib
import copy
import datetime
import fcntl
import functools
import glob
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import dashboard_job as dj  # noqa: E402
import dashboard_job_selftest as jobtest  # noqa: E402
import gap_fill as gf  # noqa: E402

ok = jobtest.ok
ORT, ET = "matrices/dashboard-ortgenai-v1.cells", "matrices/dashboard-executorch-v1-android.cells"
NPU, LONG = "matrices/dashboard-npu-v1-android-s26.cells", "matrices/dashboard-longctx-v1-android-s26.cells"


def page_cell(schedule, key, row, status=gf.OPEN, **changes):
    """A row of matrices/ as the page's cells.json has its cell."""
    c = row.cells
    return dict({"platform": c["platform"], "device": schedule["devices"][key]["identifier"], "arm": c["arm"],
                 "model_id": c["model_id"], "task": c["task"], "context_tokens": c["context_tokens"], "model": c["model_id"],
                 "artifact_file": gf.page_file(c["opts"].get("file", "")), "status": status}, **changes)


def write_page(path, cells, files=(ORT, ET, NPU, LONG)):
    with open(path, "w") as fh:
        json.dump({"meta": {"cells_files": [os.path.basename(f) for f in files]}, "cells": cells}, fh)
    return path


def real_schedule():
    with open(os.path.join(ROOT, "ops", "dashboard-v1", "schedule.json"), encoding="utf-8") as fh:
        schedule = json.load(fh)
    dj.register_devices(schedule)
    return schedule


NO_LIST = ("excluded:The bench has a forced-prefill entry for this runtime on this device; its weekly measurements do not run this model "
           "file yet.")


def small_week(tmp, key="pixel11pro"):
    """The real schedule with a week of the phone that no change of the lists touches: its text lists and one list of the 1,024 / 256
    task, with their rows of it; no list of another runtime."""
    schedule, path = real_schedule(), os.path.join(tmp, "native-week.cells")
    with open(path, "w") as fh:
        fh.write("".join(r.text.replace(gf.TEXT_TASK, gf.PROTOCOL_TASK) + "\n" for r in gf.rows_of(
            "matrices/dashboard-text-v1-android-a.cells").values() if r.cells["task"] == gf.TEXT_TASK))
    schedule["devices"][key].update(extra_cells=[{"cells": path, "tag": "native"}], split=[
        {"cells": f"matrices/dashboard-text-v1-android-{part}.cells", "min_free_gb": gb} for part, gb in (("t", 6.6), ("a", 18), ("b1", 10))])
    schedule["devices"][key].pop("in_parts", None)
    schedule.pop("for_now", None)
    return schedule


@contextlib.contextmanager
def machine(tmp, cells, holds=None, line=None, files=(ORT, ET, NPU, LONG), rows=(), here=True, first=None,
            tasks=None):
    """This machine as a look needs it: a page, its hold list and size line, a results tree in `tmp` with the summary
    rows, every model file on it (`here`: or the ones it says), no phone."""
    os.makedirs(os.path.join(tmp, "results", "raw"), exist_ok=True)
    os.makedirs(os.path.join(tmp, "logs"), exist_ok=True)
    env = {"BENCH_PAGE_CELLS": write_page(os.path.join(tmp, "cells.json"), cells, files), "BENCH_GAP_HOLD": ""}
    if holds is not None:
        env["BENCH_GAP_HOLD"] = os.path.join(tmp, "hold.tsv")
        with open(env["BENCH_GAP_HOLD"], "w") as fh:
            fh.write(holds)
    env["BENCH_PHONE_SIZE_LINE"] = os.path.join(tmp, "line.tsv")
    with open(env["BENCH_PHONE_SIZE_LINE"], "w") as fh:
        fh.write("".join(f"{k}\t{v}\n" for k, v in (line or {"s26": 10**11, "pixel8a": 10**11, "pixel11pro": 10**11}).items()))
    blob = os.path.join(tmp, "blob")
    with open(blob, "wb") as fh:
        fh.truncate(10**9)
    rc = dj.phone_runner()

    def copies(model_id, runtime, file, revision=None, repo=None):
        name = rc.device_name(model_id, runtime, file)
        there = here if isinstance(here, bool) else here(model_id)
        return [rc.Copy(f"{rc.DEV_DIR}/models/{name}", name, blob if there else None, "0" * 64)]
    with mock.patch.dict(os.environ, env), mock.patch.object(dj, "LOG_DIR", os.path.join(tmp, "logs")), \
            mock.patch.object(dj, "load_rows", lambda path=None: [dict(r) for r in rows]), \
            mock.patch.object(dj, "load_admission", lambda: {}), mock.patch.object(dj, "load_session_cells", lambda: {}), \
            mock.patch.object(dj, "load_session_gate", lambda: {}), mock.patch.object(rc, "cell_copies", copies), \
            mock.patch.object(gf, "read_first", lambda root: first or []), \
            mock.patch.object(gf, "read_tasks", lambda root: tasks or {}), \
            mock.patch.object(dj, "local_path", lambda key: ""):
        yield


def look(schedule, tmp, key=None):
    """{cell index: Class} with the records under `tmp`."""
    with mock.patch.object(dj, "LOG_DIR", os.path.join(tmp, "logs")):
        book = gf.Book(dj, schedule, data=tmp, phone=False, only=key)
        return book, {c.cell.index: c for c in book.classes()}


def summary_row(schedule, key, cell, campaign, **changes):
    return dict({"campaign": f"results/raw/{campaign}", "platform": "android",
                 "device": schedule["devices"][key]["identifier"], "timestamp": campaign[:10] + "T03:00:00Z",
                 "runtime": cell["arm"], "model_id": cell["model_id"], "task": cell["task"], "model_file": "", "text_check": "PASS"},
                **changes)


def session(tmp, campaign, key, flagged=(), failures=(), deferred=(), skipped=(), rows=None, **fields):
    d = os.path.join(tmp, "results", "raw", campaign)
    os.makedirs(os.path.join(d, "app-path-android"))
    if rows is not None:
        fields["gap"] = {"cells": [], "rows": rows}
    with open(os.path.join(d, "SESSION.json"), "w") as fh:
        json.dump({"device_key": key, "campaign": f"results/raw/{campaign}", **fields}, fh)
    for name, lines in (("FLAGGED.txt", flagged), ("FAILURES.txt", failures), ("GATE_DEFERRED.txt", deferred),
                        ("SKIPPED.txt", skipped)):
        if lines:
            with open(os.path.join(d, "app-path-android", name), "w") as fh:
                fh.write("\n".join(lines) + "\n")


def case_derive(tmp):
    """The rule a missing 1,024 / 256 row is written by holds for every row of matrices/ that exists for both tasks."""
    print("--- a row written for a cell no file has one for")
    texts, protocol = {}, {}
    for path in sorted(glob.glob(os.path.join(ROOT, "matrices", "*.cells"))):
        for k, row in gf.rows_of(os.path.relpath(path, ROOT)).items():
            if k[0] == "android" and k[1].startswith(("onnxruntime-genai", "executorch")):
                (texts if k[3] == gf.TEXT_TASK else protocol if k[3] == gf.PROTOCOL_TASK else {}).setdefault(k, row)
    seen = 0
    for k, want in protocol.items():
        cell = gf.Cell(0, "s26", *k[:4], "", k[5], "m", "excluded:x")
        got, why = gf.derive(cell, {**texts, **protocol})
        same = got is not None and set(got.text.split()) == set(gf.without(want.text, "runs").split())
        ok(same, f"derive: {k[1]} {k[2]}: the committed 1,024 / 256 row is the 1K text row with its task changed ({why})")
        seen += same
    ok(seen >= 2, f"derive: both runtimes have such a pair ({seen})")
    k, row = next((k, r) for k, r in protocol.items() if k[1].startswith("onnx"))
    forms = {(*k[:2], name, *k[3:]): row._replace(cells=dict(row.cells, opts=dict(row.cells["opts"], regime=name))) for name in ("warm", "cold")}
    got, why = gf.derive(gf.Cell(0, "s26", *k[:4], "", k[5], "m", "excluded:x"), {**texts, **forms})
    ok(got is None and "more than one regime" in why, f"derive: rows of two regimes, none is chosen ({why})")
    text = next(r for k, r in texts.items() if k[1].startswith("executorch") and "gemma" in k[2])
    c = text.cells
    cell = gf.Cell(0, "s26", "android", c["arm"], c["model_id"], gf.PROTOCOL_TASK, "", gf.page_file(c["opts"]["file"]), "m", "x")
    got, why = gf.derive(cell, texts)
    ok(got is None and "Qwen 3 exports only" in why, f"derive: a row the validator refuses is named, not written ({why})")
    got, why = gf.derive(cell._replace(file="other.pte"), texts)
    ok(got is None and "no 1K text rows" in why, f"derive: no text row of the model file, no row ({why})")
    k = next(k for k in texts if k[1].startswith("onnx"))
    twice = {k: texts[k], k[:4] + ("4096",) + k[5:]: texts[k]}
    got, why = gf.derive(gf.Cell(0, "s26", *k[:3], gf.PROTOCOL_TASK, "", k[5], "m", "x"), twice)
    ok(got is None and "2 1K text rows" in why, f"derive: two rows it could come from, none is chosen ({why})")
    got, why = gf.derive(cell._replace(task="short-chat"), texts)
    ok(got is None, f"derive: the 1,024 / 256 task only ({why})")
    # the page names the files of its cells, not every file with a row of this task: the form is found all the same
    schedule, d = small_week(tmp), os.path.join(tmp, "derive")
    row = next(r for k, r in texts.items() if k[1].startswith("onnx") and "1.7B" in k[2])
    form = {r.cells["opts"].get("regime") for k, r in protocol.items() if k[1].startswith("onnx")}
    with machine(d, [page_cell(schedule, "pixel11pro", row, task=gf.PROTOCOL_TASK)]):
        made = look(schedule, d)[1][0]
    ok(made.row is not None and "written from" in made.why and {made.row.cells["opts"].get("regime")} == form,
       f"derive: a row for the page has the form of the task's rows, also of a file the page does not name ({made.row and made.row.text})")


def case_classes(tmp):
    print("--- the four classes")
    schedule = real_schedule()
    ort, et, npu, long = (gf.rows_of(f) for f in (ORT, ET, NPU, LONG))

    def pick(rows, *words, task=gf.TEXT_TASK):
        return next(r for k, r in rows.items() if k[0] == "android" and k[3] == task and all(w in " ".join(k) for w in words))
    q17, q4 = pick(ort, "Qwen3-1.7B"), pick(ort, "Qwen3-4B")
    # a row that the Galaxy S26 runs: two rows of the list are one model, and each phone leaves one of them out
    weekly = {k: r for k, r in gf.rows_of("matrices/dashboard-text-v1-android-qwen17.cells").items() if "s26" not in (r.cells["exclude_on"] or {})}
    week = pick(weekly, "llama.cpp", "Qwen3-1.7B")
    e4b = pick(npu, "llama.cpp-gpu", "E4B")
    text2k = next(r for k, r in long.items() if k[1] == "litert-lm-gpu" and "Qwen3-1.7B" in k[2] and k[4] == "2304")
    protocol = {"task": gf.PROTOCOL_TASK, "context_tokens": "", "status": NO_LIST}
    cells = [page_cell(schedule, "pixel11pro", q17), page_cell(schedule, "pixel11pro", q4), page_cell(schedule, "s26", week),
             page_cell(schedule, "s26", e4b), page_cell(schedule, "s26", text2k, status="excluded:garbage"),
             page_cell(schedule, "pixel11pro", q17, **protocol), page_cell(schedule, "pixel8a", q4),
             page_cell(schedule, "s26", week, status="cpu-capped:cpu-capped >15 % (3 of 3 runs)"),
             page_cell(schedule, "s26", week, status="measured"), page_cell(schedule, "iphone17pro", week, platform="ios"),
             dict(page_cell(schedule, "s26", week), platform="mac")]
    first = [(f"s26 litert-lm-gpu {text2k.cells['model_id']} long-context-2048-gen256", "the file is new"),
             (f"s26 llama.cpp-gpu {e4b.cells['model_id']} {gf.TEXT_TASK}", "x")]
    kw = dict(rows=[], here=lambda m: "4B-ONNX" not in m)
    d = os.path.join(tmp, "classes")
    with machine(d, cells, first=first, **kw):
        book, got = look(schedule, d)
        ok(set(got) == {0, 1, 2, 3, 4, 5, 6, 7, 9}, f"classes: every phone cell with no number, no other device's ({sorted(got)})")
        ok(got[0].word == gf.GAP and got[0].row.text == q17.text, f"gap: a row of no weekly list, word for word ({got[0].why})")
        ok(got[1].word == gf.NEEDS and "model file on this computer" in got[1].why, f"needs: the file is not here ({got[1].why})")
        ok(got[2].word == gf.WEEKLY and got[2].row.list == "matrices/dashboard-text-v1-android-qwen17.cells",
           f"weekly: the list that brings it is named ({got[2].why})")
        ok(got[3].word == gf.GAP and got[3].kind == "hot-text", f"gap: a long input on the Snapdragon build is a hot row ({got[3].kind})")
        ok(got[4].word == gf.CANNOT and "excluded in " in got[4].why, f"cannot: an excluded cell, also when gap-first.tsv names it ({got[4].why})")
        ok(got[5].word == gf.GAP and got[5].row.text.split()[3] == gf.PROTOCOL_TASK and "written from" in got[5].why,
           f"gap: a row is written for a cell no file has one for ({got[5].why})")
        ok(got[6].word == gf.LEFT and "pixel8a-model-over-size-limit" in got[6].why and got[6].seconds and "exclude" not in got[6].row.text,
           f"left out: an exclusion on one phone alone, with what the row would cost ({got[6].word}: {got[6].why})")
        lines = gf.plan_lines(book, {})
        ok([ln.split("\t")[0::5] for ln in lines[1:]] == [["6", "excluded on this phone alone"]] and lines[1].split("\t")[2] == "",
           f"plan: it stands there as a group of its own and has no night ({lines[1:]})")
        ok(6 not in {c.cell.index for c in gf.open_runs(book, datetime.date.today())}, "left out: no gap run ever takes it")
        ok(got[7].word == gf.NEEDS and "counting fix" in got[7].why, f"needs: a long input whose runs only count later ({got[7].why})")
        ok(got[9].word == gf.CANNOT and "auto: false" in got[9].why, f"cannot: a phone no night measures ({got[9].why})")
        order = [c.cell.index for c in sorted(gf.open_runs(book, datetime.date.today()), key=lambda c: c.order)]
        ok(order[0] == 3 and got[3].seconds == max(got[i].seconds for i in order),
           f"order: a cell of gap-first.tsv goes before the shortest ({order})")
        with mock.patch.object(gf, "exclusion", lambda c, keys: ""):
            free = book.classify(gf.Cell(*next(c for c in book.cells if c.index == 4)[:9], gf.OPEN), [])
        ok(free.word == gf.GAP and free.kind == "2k" and "engine-build=v0.21.0-pregpu" in free.row.text.split(),
           f"gap: the same one without its exclusion, on the build the week runs ({free.row.text}; {free.why})")
        week = os.path.join(tmp, "builds.cells")
        with open(week, "w") as fh:
            for model, more in (("0.6B", "exclude-on=s26:no-room"), ("0.6B", "engine-build=v0.21.0-pregpu"), ("1.7B", "exclude=never")):
                fh.write(f"android litert-lm litert-community/Qwen3-{model} short-chat backend=gpu file=Qwen3-{model}.litertlm {more}\n")
        builds = [book.week_builds(key, {"split": [{"cells": week}]}, "litert-lm-gpu") for key in ("s26", "pixel11pro")]
        ok(builds == [["v0.21.0-pregpu"], ["", "v0.21.0-pregpu"]], f"builds: a row that a phone never runs names no build of its week ({builds})")
    with machine(d, cells, first=first, tasks={gf.PROTOCOL_TASK: (datetime.date.today(), "the others change their form")}, **kw):
        book, got = look(schedule, d)
        waits = [i for i, c in got.items() if c.why.startswith("another day: ") and c.why.endswith("the others change their form")]
        ok([c.cell.index for c in gf.open_runs(book, datetime.date.today())] == [5] and waits == [0, 1, 3] and got[2].word == gf.WEEKLY,
           f"tasks: with a task named only its cells run, those of gap-first.tsv wait too, the week's stay the week's ({waits})")
    day = datetime.date.today() + datetime.timedelta(days=3)
    with machine(d, cells, tasks={gf.PROTOCOL_TASK: (day, "x")}, **kw):
        book, got = look(schedule, d)
        ok(got[5].word == gf.GAP and [[c.cell.index for c in gf.open_runs(book, day + datetime.timedelta(days=n))] for n in (-1, 0)]
           == [[], [5]], "tasks: no gap run of a task before its first night, then one")
    # what the page says of a cell decides whether a gap run may take it, word for word
    new = NO_LIST.replace("its weekly measurements do not run this model file yet", "no weekly measurement runs this model file on this workload")
    kept = "The test exists for this model file; no weekly list has it yet."
    none = "excluded:The bench has a fixed-length test for this runtime on this device; this entry has no number from it."
    listed, hand = "In this device's weekly list; that list has no number of it yet.", "Run only by hand, because it heats the phone; no result yet."
    for status, said, want in (
            (none, kept, gf.GAP), (none, listed, gf.GAP), (none, "mlx-swift-lm 3.33.0, the version used here, cannot load this model.", gf.CANNOT),
            (gf.OPEN, "It ran on Nov 4, but that result is not on this page.", gf.CANNOT),
            (gf.OPEN, "", gf.GAP), (NO_LIST, "", gf.GAP), (NO_LIST.replace("file yet", "file on this workload yet"), "", gf.GAP), (new, "", gf.GAP),
            (new, kept, gf.GAP), (gf.OPEN, kept, gf.GAP), (gf.OPEN, "No run is on record; the reason is not known yet.", gf.GAP),
            (gf.OPEN, "Its next run is planned for the night of Dec 30.", gf.GAP),
            ("excluded:pixel8a-model-over-size-limit", "", gf.CANNOT), ("excluded:no-model-file-published", "", gf.CANNOT),
            ("excluded:The bench has no forced-prefill entry for that runtime, model and device.", "", gf.CANNOT),
            (NO_LIST + " It heats the phone.", "", gf.CANNOT), ("excluded:The bench has a forced-prefill entry.", "", gf.CANNOT),
            ("text-fail:3 of 3 runs", "", gf.CANNOT), (gf.OPEN, "Run only by hand, because it heats the phone; no result yet.", gf.CANNOT),
            (new, "Left out on purpose. Its next run is planned for the night of Dec 30.", gf.CANNOT)):
        with machine(d, [page_cell(schedule, "pixel11pro", q17, **dict(protocol, status=status, **({"empty_reason": said} if said else {})))], **kw):
            c = look(schedule, d)[1][0]
            words = said or status.split(":", 1)[-1]
            ok(c.word == want and (want == gf.GAP or c.why.endswith(words)), f"page: {want}: {status[:110]!r} {said!r} ({c.why[:160]})")
    # a cell that waits for a run by the page's own word for it, in a sentence nobody wrote here: a person is told, once a firing
    for kind, status, said, want in (
            ("no-date", none, kept, gf.GAP), ("scheduled", gf.OPEN, listed, gf.GAP), ("no-date", gf.OPEN, hand, gf.CANNOT),
            ("no-date", gf.OPEN, "It ran on Nov 4, but that result is not on this page.", gf.CANNOT),
            ("left-out", gf.OPEN, "Nobody has tried it so far.", gf.CANNOT), ("", gf.OPEN, "Nobody has tried it so far.", gf.CANNOT),
            ("no-date", gf.OPEN, "Nobody has tried it so far.", gf.NEEDS), ("scheduled", gf.OPEN, "It is on a list.", gf.NEEDS),
            ("no-date", "excluded:There is a test; there is no number.", kept, gf.NEEDS)):
        with machine(d, [page_cell(schedule, "pixel11pro", q17, **dict(protocol, status=status, empty_reason=said, empty_kind=kind))], **kw):
            (book, got), lines = look(schedule, d, "pixel11pro"), []
            with mock.patch.object(dj, "ledger", lines.append):
                gf.tell_anew(book, "pixel11pro", "2099-01-05 02:00:00")
            c = got[0]
            ok(c.word == want and [ln["verdict"] for ln in lines] == ["CONFIG"] * (want == gf.NEEDS) and all(
                ln["reason"].startswith("gap: 1 open cell not run: ") and said in ln["reason"] and ln["reason"].endswith(
                    "; next: python3 scripts/gap_fill.py cells --device pixel11pro") for ln in lines),
               f"page: {want}: {kind or 'no kind'}, {status[:60]!r} {said!r} ({c.why[:120]}; {lines})")
    said, folder = [], os.path.join(d, "builds")
    os.makedirs(folder)
    for why, local in (("", folder), ("", folder + "-gone"), ("another file is there", folder)):
        with machine(d, cells, **kw), mock.patch.object(dj, "android_state", lambda serial: "device"), \
                mock.patch.object(dj.phone_runner(), "side_build", lambda tool: argparse.Namespace(local=local)), \
                mock.patch.object(dj, "android_side_builds_missing", lambda serial, files, mine=False, dev=None: {files[0]: {"tool": why}}):
            said += [c.word for c in gf.Book(dj, schedule, data=d, only="s26").classes() if c.cell.index == 3]
    ok(said == [gf.GAP, gf.NEEDS, gf.NEEDS], f"needs: a side build only when the evening has none to send or another is in its place ({said})")
    with machine(d, cells, line={"pixel11pro": 10}, **kw):
        ok("size line" in look(schedule, d)[1][3].why and "no record of this phone names it" in look(schedule, d)[1][0].why,
           "needs: a file larger than any the phone ran, or a phone with no size line, waits")
    for at, key, row, name in ((0, "pixel11pro", q17, os.path.basename(q17.cells["opts"]["file"])), (3, "s26", e4b, dj.phone_runner(
            ).device_name(e4b.cells["model_id"], e4b.cells["runtime"], e4b.cells["opts"]["file"]))):
        other = summary_row(schedule, key, dict(cells[at], task="short-chat"), f"2099-01-02-dashboard-v1-{key}-x-android",
                            model_file=name)
        anchor = dict(other, model_file="unsloth_Qwen3-0.6B-GGUF_Qwen3-0.6B-Q4_K_M.gguf")
        with machine(d, cells, line={key: 10}, rows=[other, anchor], here=kw["here"]):
            c = look(schedule, d)[1][at]
            ok(c.word == gf.GAP, f"gap: a file above the line that a record of the phone names ({name}) is no question ({c.why})")
        # the size limit of the phone (models/tracked-models.json) holds for every file, a record or not; a file here has 10**9 bytes
        for limit, word in ((10**9, gf.GAP), (10**9 - 1, gf.LEFT)):
            with machine(d, cells, rows=[other, anchor], here=kw["here"]), \
                    mock.patch.object(gf.validate_cells, "phone_limits", lambda path=None: {"s26": limit, "pixel8a": limit, "pixel11pro": limit}):
                book, got = look(schedule, d)
                c = got[at]
                ok(c.word == word and (word == gf.GAP or f"above the size limit this bench sets for {key}" in c.why),
                   f"limit: {key}, a file of 10**9 bytes that ran there before, limit {limit}: {word} ({c.why})")
                ok(word == gf.GAP or not gf.open_runs(book, datetime.date.today()), f"limit: {key}, no gap run takes a file above the limit")
        name = dj.phone_runner().device_name(cells[at]["model_id"], {"s26": e4b, "pixel11pro": q17}[key].cells["runtime"], {"s26": e4b, "pixel11pro": q17}[
            key].cells["opts"]["file"])
        for size, word in ((100, gf.NEEDS), (101, gf.LEFT)):
            with machine(d, cells, here=lambda model_id: model_id != cells[at]["model_id"]), mock.patch.object(gf.validate_cells, "phone_sizes", lambda: {name: size}), \
                    mock.patch.object(gf.validate_cells, "phone_limits", lambda path=None: {k: 100 if k == key else 10**11 for k in ("s26", "pixel8a", "pixel11pro")}):
                c = look(schedule, d)[1][at]
                ok(c.word == word, f"limit: {key}, a file that is not here and has {size} bytes on record, limit 100: {word} ({c.why})")
    row = next(r for r in gf.rows_of("matrices/dashboard-native-v1-android-a.cells").values() if not r.cells["anchor"])
    for limits, words in (({"s26": 10**9}, ""), ({"s26": 10**9 - 1}, "above the size limit this bench sets for s26"), ({}, "no limit for s26")):
        with machine(d, cells, **kw), mock.patch.object(gf.validate_cells, "phone_limits", lambda path=None: limits):
            why = look(schedule, d)[0].too_large("s26", schedule["devices"]["s26"], row.text)
            ok(words in why and bool(words) == bool(why), f"limit: one row, limits {limits}: {why!r}")
    for campaign, word in (("2099-01-02-dashboard-v1-pixel11pro-gap-android", gf.NEEDS), ("2099-01-02-native-by-hand-android", gf.GAP)):
        with machine(d, cells, rows=[summary_row(schedule, "pixel11pro", cells[5], campaign)], here=kw["here"]):
            c = look(schedule, d)[1][5]
            ok(c.word == word and c.why.startswith("the page:") == (word == gf.NEEDS),
               f"needs: a cell with a run that the page reads is not run again, one with a run in another folder is ({campaign}: {c.why})")
    with machine(d, cells, holds="set\tkind\treason\twho\tdate\npixel11pro onnxruntime-genai-cpu\tstart\twait\tme\t2099-01-01\n", **kw):
        _, got = look(schedule, d)
        ok(got[0].word == gf.NEEDS and "held since 2099-01-01: wait" in got[0].why and got[3].word == gf.GAP,
           f"hold: a line's first words keep its cells out, no other ({got[0].why})")
    for text in ("set\tkind\treason\nx\ty\tz\n", "", "set\tkind\treason\twho\tdate\npixel11pro\tstart\n"):
        with machine(d, cells, holds=text, **kw):
            try:
                look(schedule, d)
                said = ""
            except gf.Broken as e:
                said = str(e)
            ok("hold list" in said, f"hold: a list that cannot be read stops every gap run ({said})")
    with machine(d, cells, **kw), mock.patch.dict(os.environ, {"BENCH_PAGE_CELLS": ""}):
        try:
            look(schedule, d)
            said = ""
        except gf.Off as e:
            said = str(e)
        ok("page_cells" in said, f"off: a machine that names no page makes no gap run ({said})")
    # the page the post builds is the one the cells are read from; one word switches it off
    switch, local = os.path.join(tmp, "switch.json"), os.path.join(tmp, "local-paths.json")
    env = {k: v for k, v in os.environ.items() if k != "BENCH_PAGE_CELLS"}
    # the page's own job keeps the newest page in its clone, once it has made one
    for own, paths, want in (({"page_repo": "/x/page"}, {"page_clone": tmp}, tmp), ({}, {"page_clone": tmp}, None),
                             ({"page_repo": "/x/page"}, {"page_clone": "/not/made/yet"}, "/x/page/dist/cells.json"),
                             ({"page_repo": "/x/page"}, {"page_clone": tmp, "page_cells": "/y/cells.json"}, "/y/cells.json"),
                             ({"page_repo": "/x/page"}, {"page_clone": tmp, "page_cells": "off"}, None),
                             ({"page_repo": "/x/page"}, {}, "/x/page/dist/cells.json"), ({}, {}, None),
                             ({"page_repo": "/x/page"}, {"page_cells": "/y/cells.json"}, "/y/cells.json"),
                             ({"page_repo": "/x/page"}, {"page_cells": "off"}, None), ({"page_repo": 3}, {}, None)):
        for path, text in ((switch, "{}"), (switch.replace(".json", ".local.json"), json.dumps(own)), (local, json.dumps(paths))):
            with open(path, "w") as fh:
                fh.write(text)
        with mock.patch.object(dj, "SWITCH", switch), mock.patch.object(dj, "LOCAL_PATHS", local), mock.patch.dict(os.environ, env, clear=True):
            try:
                got = gf.page_path(dj)
            except gf.Off:
                got = None
        ok(got == want, f"off: the page of switch {own} and paths {paths}: {got}")


def litertlm(tokens):
    """The first bytes of a .litertlm file: LITERTLM, the flatbuffer that lists one section, its LlmMetadata."""
    u32, u64 = (lambda v: v.to_bytes(4, "little")), (lambda v: v.to_bytes(8, "little"))
    u16 = lambda *v: b"".join(x.to_bytes(2, "little") for x in v)
    tag = b"" if tokens is None else bytes([5 << 3, tokens & 127 | 128, tokens >> 7])
    meta = bytes([2 << 3 | 2, 3]) + b"abc" + tag + bytes([7 << 3 | 2, 1]) + b"x"
    # root -> meta table (field 1) -> section table (field 0) -> vector -> one section (begin 1, end 2, type 3)
    root = bytearray(96)
    root[0:4] = u32(12)
    root[4:12] = u16(8, 8, 0, 4)                                    # vtable of the root: field 1 at +4
    root[12:16] = u32(8)
    root[16:20] = u32(12)                                           # -> 28
    root[22:28] = u16(6, 8, 4)                                      # vtable of the list: field 0 at +4
    root[28:32] = u32(6)
    root[32:36] = u32(4)                                            # -> 36, the vector
    root[36:40] = u32(1)
    root[40:44] = u32(16)                                           # -> 56, the section
    root[44:56] = u16(12, 24, 0, 8, 16, 4)
    root[56:60] = u32(12)
    root[60] = 5
    root[64:72], root[72:80] = u64(32 + 96), u64(32 + 96 + len(meta))
    return b"LITERTLM" + b"\0" * 24 + bytes(root) + meta


def case_file_tokens(tmp):
    """An exclusion that says how long a file is, against the file."""
    print("--- how many tokens a file holds")
    schedule = real_schedule()
    d = os.path.join(tmp, "tokens")
    os.makedirs(d)
    for name, body, want in (("short", litertlm(2048), 2048), ("long", litertlm(4096), 4096), ("silent", litertlm(None), None),
                             ("cut", litertlm(4096)[:60], None), ("other", b"GGUF" + b"\0" * 200, None), ("empty", b"", None)):
        path = os.path.join(d, name)
        with open(path, "wb") as fh:
            fh.write(body)
        ok(gf.file_tokens(path) == want, f"tokens: {name}: {gf.file_tokens(path)}")
    ok(gf.file_tokens(os.path.join(d, "nothing")) is None, "tokens: no file, no number")
    rows = {k: r for k, r in gf.rows_of(LONG).items() if gf.LENGTH_RE.match(r.cells.get("exclude") or "") and "Qwen3-4B" in k[2]}
    ok(len(rows) == 6, f"tokens: the rows of the list the case reads ({len(rows)})")
    cells = [page_cell(schedule, "s26", r, status="excluded:" + r.cells["exclude"]) for r in rows.values()]
    for tokens in (4096, 2048, None):
        with machine(d, cells):
            with open(os.path.join(d, "blob"), "r+b") as fh:
                fh.write(litertlm(tokens))
            book, got = look(schedule, d)
            runs = sorted((got[i].word, c["context_tokens"]) for i, c in enumerate(cells))
            want = [(gf.CANNOT, "2304"), (gf.CANNOT, "4096"), (gf.CANNOT, "8192")]
            ok(runs == sorted(want * 2) and all(("the file here holds 4096" in c.why) is (tokens == 4096) for c in got.values()),
               f"tokens: a file that holds {tokens}: no row runs before its exclusion is out ({runs})")
            found, diff = gf.proposals(book)
            added = [ln for ln in diff.splitlines() if ln.startswith("+") and not ln.startswith("+++")]
            if tokens == 4096:
                ok(len(added) == 6 and sum("exclude=" not in ln for ln in added) == 4 and all("holds-4096" in ln for ln in added
                   if "exclude=" in ln), f"proposals: the old length goes out of its rows, the new one stays where it is too short ({added})")
            else:
                ok(not found and not diff, "proposals: nothing where the file does not contradict the list")


def case_no_test(tmp):
    print("--- a test the harness does not have")
    schedule = real_schedule()
    text = next(r for k, r in gf.rows_of(ET).items() if k[0] == "android" and k[3] == gf.TEXT_TASK and "gemma-4-E2B" in k[2])
    d = os.path.join(tmp, "notest")
    with machine(d, [page_cell(schedule, "s26", text, status="excluded:x", task=gf.PROTOCOL_TASK, context_tokens="")]):
        book, got = look(schedule, d)
        ok(got[0].word == gf.NO_TEST and "Qwen 3 exports only" in got[0].why, f"no test: the validator's words ({got[0].word}: {got[0].why})")
        ok(gf.plan_lines(book, {})[1].split("\t")[5] == "no test here" and not gf.open_runs(book, datetime.date.today()), "no test: a group of its own, no run")


def case_jobs(tmp):
    """One model at one bit width is one job: a gap run takes the rows its cell is compared with along."""
    print("--- the rows a number is compared with")
    lengths = gf.Lengths(tmp, [])
    lengths.of = {"phone": {"llama.cpp o/A short-chat file=one/a.gguf|1": 320, "llama.cpp o/A other|1": 920}}
    c = dict(runtime="llama.cpp", model_id="o/A", task="short-chat", opts={"file": "one/a.gguf"})
    ok(lengths.row("phone", c) == (960, "log", {}), "the gap uses the file's own launches")
    c["opts"]["file"] = "two/a.gguf"
    ok(lengths.row("phone", c)[2] == {"llama.cpp o/A short-chat file=two/a.gguf|1": 320},
       "the estimate uses the same task and names the new file")
    for said, bits in (("wNa8o8 (int2/int4/int8 + int8 activations, QAT)", 4), ("8da4w: int8 dynamic activations x int4", 4),
                       ("INT8 (dynamic_wi8_afp32: int8 weights, FP32 act)", 8), ("INT4 (dynamic, block-32 weights, FP32 act)", 4),
                       ("mixed int4 + int8, Hadamard 1024 (qwen3_5_mixed48_h1024)", 4), ("Q4_K_M", 4), ("Q8_0", 8), ("BF16", 16),
                       ("Qwen3-1.7B_dynamic_wi4b32_afp32.litertlm", 4), ("Qwen3_1.7B.litertlm", 0), ("", 0),
                       ("onnxruntime/cpu_and_mobile/cpu-int4-kld-block-128", 4), ("LFM3-1.7B_int8_ekv2048.litertlm", 8)):
        ok(gf.bits_of(said) == bits, f"bits: {said or 'nothing'}: {gf.bits_of(said)}")
    names = ("Qwen 3.5 0.8B", "Qwen3.5 0.8B", "bartowski/Qwen_Qwen3.5-0.8B-GGUF", "litert-community/Qwen3.5-0.8B")
    ok({gf.plain(n) for n in names} == {"qwen3.50.8b"} and gf.plain("litert-community/gemma-4-E2B-it-litert-lm") == gf.plain(
        "unsloth/gemma-4-E2B-it-GGUF") == "gemma4e2b" and gf.plain("own-export/Qwen3-4B-ET1.5.1-xnnpack") == gf.plain("Qwen 3 4B")
       and gf.plain("Qwen3-1.7B") != gf.plain("Qwen3-1.7B-Base"), "jobs: one name for a model, whatever its repository is called")
    d = os.path.join(tmp, "jobs")
    os.makedirs(d)
    schedule = small_week(d)
    et = next(r for r in gf.rows_of(ET).values() if "Qwen3-0.6B-ET" in r.text and r.cells["task"] == gf.TEXT_TASK)
    week = {(r.cells["arm"], r.cells["model_id"]): r for f in gf.weekly_lists(schedule["devices"]["pixel11pro"])
            for r in gf.rows_of(f).values() if r.cells["task"] == gf.PROTOCOL_TASK and "0.6B" in r.text and not r.cells["anchor"]}
    cells = [page_cell(schedule, "pixel11pro", et, task=gf.PROTOCOL_TASK, model="Q", quant="8da4w")] + [
        page_cell(schedule, "pixel11pro", r, "measured", model="Q", quant="INT4") for r in week.values()]
    with machine(d, cells):
        book, got = look(schedule, d)
        run = gf.open_runs(book, datetime.date.today())
        rows = [r.cells for r in book.rows(run)]
        ok(len(run) == 1 and rows[0]["arm"] == "executorch-xnnpack" and {r["arm"] for r in rows[1:]} == {a for a, _ in week if gf.place("android", a) == "CPU"}
           and {a for a, _ in week} >= {"litert-lm-gpu", "litert-lm-cpu", "llama.cpp"}
           and len(rows) > 1 and {r["task"] for r in rows} == {gf.PROTOCOL_TASK},
           f"jobs: the cell first, then every runtime's row of the same model, task and place ({[r['arm'] for r in rows]})")
        job, = gf.jobs_of(book, "pixel11pro", schedule["devices"]["pixel11pro"], book.rows(run), date="2099-01-05", reason="gap")
        alone, = gf.jobs_of(book, "pixel11pro", schedule["devices"]["pixel11pro"], [run[0].row], date="2099-01-05", reason="gap")
        ok((job["model"], job["bits"], job["reason"], len(job["rows"])) == ("Q", 4, "gap", len(rows))
           and job["minutes"] > alone["minutes"] and set(job) == {"device", "date", "reason", "model", "bits", "rows", "minutes", "gb"},
           f"jobs: with its rows, minutes, files and reason ({({k: v for k, v in job.items() if k != 'rows'})})")
        gargs = gf.gap_args(argparse.Namespace(), "x", run, book, "pixel11pro")
        env = lambda *of, kind="": gf.gap_args(argparse.Namespace(), "x", [argparse.Namespace(cell=run[0].cell, row=run[0].row, kind=kind)],  # noqa: E731
                                               argparse.Namespace(rows=lambda items: of, lengths=book.lengths), "pixel11pro").gap["env"]
        (cpu, gpu), other = ([r for r in week.values() if r.cells["arm"] == f"litert-lm-{p}"][0] for p in ("cpu", "gpu")), run[0].row
        text = other._replace(cells=dict(other.cells, task=gf.TEXT_TASK))
        ok(gargs.gap["env"] == {"GATE_RETRY": "0"} == env(other, cpu), f"jobs: a list with two engines runs no row again after its last round ({gargs.gap['env']})")
        ok(env(other) == env(cpu, gpu) == env(other, gpu) == env(text, cpu) == {},
           "jobs: a list with one engine stays as it is, and so does one whose engines have no task and processor in common")
        vulkan = other._replace(cells=dict(other.cells, arm="executorch-vulkan", backend="vulkan"))
        ok(env(vulkan, cpu) == {} and env(vulkan, gpu) == {"GATE_RETRY": "0"}, "jobs: Vulkan computes on the GPU: compared with GPU rows, not with CPU rows")
        ok(env(other, kind="2k") == {"ROUNDS": "3"} and env(other, cpu, kind="2k") == {"ROUNDS": "3", "GATE_RETRY": "0"} and gf.KINDS["2k"] == {"ROUNDS": "3"},
           "jobs: with what its kind of row asks for")
        ok(gargs.gap["rows"] == [run[0].row.text], "jobs: only the open cell is on record as its cell: a partner that fails is no failed night")
    # rows of the 1,024 / 256 task that a phone's week does not run (here a week without the lists that have them): their files in
    # matrices/ give them
    real, lists = real_schedule(), gf.task_lists()
    cpu = {k for f in lists for k, r in gf.rows_of(f).items() if "Qwen3-0.6B" in r.text and gf.place(*k[:2]) == "CPU" and not r.cells["anchor"]}
    warm = next(gf.rows_of(f)[k] for f in lists for k in cpu if k in gf.rows_of(f) and k[1] == "litert-lm-cpu")
    for key in ("pixel11pro", "pixel8a"):
        dev = real["devices"][key]
        dev["extra_cells"] = [e for e in dev["extra_cells"] if not any(k in gf.rows_of(e["cells"]) for k in cpu)]
        ok(not any(k in gf.rows_of(f) for f in gf.weekly_lists(real["devices"][key]) for k in cpu), f"jobs: {key}: no weekly list has them")
        page = [dict(c, device=real["devices"][key]["identifier"]) for c in cells]
        with machine(d, page):
            book, _ = look(real, d, key)
            run = gf.open_runs(book, datetime.date.today())
            got = {gf.cell_key(r.cells) for r in book.rows(run)[1:]}
            ok(len(run) == 1 and got and got <= cpu and {k[1] for k in got} == {"litert-lm-cpu", "llama.cpp"},
               f"jobs: {key}: the rows of these files run beside the cell ({sorted(k[1:3] for k in got)})")
        with machine(d, page), mock.patch.object(gf.validate_cells, "over_limit", lambda name, *a: "too large" if name.endswith(".gguf") else ""):
            book, _ = look(real, d, key)
            run = gf.open_runs(book, datetime.date.today())
            got = {r.cells["arm"] for r in book.rows(run)[1:]}
            ok(len(run) == 1 and got == {"litert-lm-cpu"}, f"jobs: {key}: a row whose file is above the phone's limit does not run beside it ({got})")
        with machine(d, [page_cell(real, key, warm)], files=(ET, "matrices/dashboard-protocol1024-v1-android.cells")):
            c = look(real, d, key)[1][0]
            ok(c.word == gf.GAP and "regime=warm" in c.row.text, f"jobs: {key}: an open cell of theirs is measured in their form ({c.row.text})")
    path = os.path.join(d, "out.cells")
    with open(path, "w") as fh:     # a weekly list of the phone leaves the row out: its word stands
        fh.write(gf.without(warm.text, "exclude-on") + " exclude=too-hot\n")

    def of(arms, **changes):
        return gf.Book.listed_rows(argparse.Namespace(dj=dj, listed={}, arms={"pixel11pro": arms}), dict(real["devices"]["pixel11pro"], **changes))
    mine = [of(["litert-lm-cpu"], split=split) for split in ([], [{"cells": path}])]
    ok(gf.cell_key(warm.cells) in mine[0] and gf.cell_key(warm.cells) not in mine[1] and len(mine[0]) == len(mine[1]) + 1,
       f"jobs: a row a weekly list of the phone leaves out does not come back from these files ({[len(m) for m in mine]})")
    arms = {k[1] for k in of(["litert-lm-gpu", "llama.cpp"])}
    ok(arms == {"litert-lm-gpu", "llama.cpp"}, f"jobs: a phone takes the rows of the arms its page has ({arms})")
    bits = gf.read_bits(ROOT)
    ok({bits.get(k) for k in ("litert-community/Qwen3-0.6B/Qwen3-0.6B.litertlm", "bartowski/MiniCPM5-15B-A2.5B-GGUF/MiniCPM5-15B-A2.5B-Q8_0.gguf")}
       == {8} and bits.get("bartowski/Qwen_Qwen3-4B-GGUF/Qwen_Qwen3-4B-Q4_0.gguf") == 4 and gf.read_bits(d) == {}
       and "litert-community/LFM3-1.7B-LiteRT/LFM3-1.7B_mixed_int4_ekv2048.litertlm" not in bits,
       "bits: read from the file where models/file-bits.json has it")
    for c in cells[1:]:
        c["quant"] = "INT8"
    with mock.patch.object(gf, "read_bits", lambda root: {}), machine(d, cells):
        book, _ = look(schedule, d)
        ok(len(book.rows(gf.open_runs(book, datetime.date.today()))) == 1, "jobs: another bit width is another job")


def case_tasks(tmp):
    """The file that keeps the gap runs to some tasks: one edit lifts it."""
    print("--- the tasks a gap run measures")
    path = os.path.join(tmp, gf.TASKS_FILE)
    ok(gf.read_tasks(tmp) == {}, "tasks: no file, no limit")
    os.makedirs(os.path.dirname(path))
    day = datetime.date(2099, 1, 4)
    for text, want in (("# x\ntask\tfrom\treason\nt1\t2099-01-04\twhy\n", {"t1": (day, "why")}), ("# x\ntask\tfrom\treason\n", {}),
                       ("task\tfrom\treason\nt1\t-\twhy\n", {"t1": (datetime.date.min, "why")}),
                       ("t1\t2099-01-04\twhy\n", None), ("task\tfrom\treason\nt1\twhy\n", None),
                       ("task\tfrom\treason\nt1\tJanuary\twhy\n", None), ("task\tfrom\treason\nt1\t2099-01-04\t\n", None), ("", None)):
        with open(path, "w") as fh:
            fh.write(text)
        try:
            got = gf.read_tasks(tmp)
        except gf.Broken:
            got = None
        ok(got == want, f"tasks: {text!r}: {got if got is not None else 'stops every gap run'}")
    ok(gf.read_tasks(ROOT) is not None, "tasks: the file of this checkout can be read")


def case_records(tmp):
    """What the sittings on record do to a cell: refused, waiting, failed once, given up."""
    print("--- what the records say of a cell")
    schedule = real_schedule()
    row = next(r for k, r in gf.rows_of(ORT).items() if k[0] == "android" and k[3] == gf.TEXT_TASK and "Qwen3-1.7B" in k[2])
    npu = next(r for k, r in gf.rows_of(NPU).items() if k[1] == "llama.cpp-gpu" and k[3] == gf.TEXT_TASK and "E4B" in k[2])
    cells = [page_cell(schedule, "pixel11pro", row), page_cell(schedule, "s26", npu)]
    fail = f"onnxruntime-genai-cpu {row.cells['model_id']} {gf.TEXT_TASK} context-tokens=2048 file={row.cells['opts']['file']} rc=1"

    def after(name, *sittings, rows=()):
        d = os.path.join(tmp, "records-" + name)
        with machine(d, cells, rows=rows):
            for campaign, key, kw in sittings:
                session(d, campaign, key, **kw)
            return look(schedule, d)
    g1, g2 = "2099-01-05-dashboard-v1-pixel11pro-gap-android", "2099-01-06-dashboard-v1-pixel11pro-gap-android"
    _, got = after("one", (g1, "pixel11pro", dict(rows=[row.text], failures=[fail], verdict="COMPLETED")))
    ok(got[0].word == gf.GAP and got[0].tried and not got[1].tried and list(got[0].failed) == ["2099-01-05"], f"records: one bad night, it runs again ({got[0].failed})")
    ok([c.first_day for c in got.values()] == [datetime.date(2099, 1, 6), datetime.date.min],
       f"records: a later firing of that night does not take it again, its first day is the next one ({[c.first_day for c in got.values()]})")
    _, got = after("one-weekly", ("2099-01-05-dashboard-v1-pixel11pro-a-android", "pixel11pro", dict(failures=[fail], verdict="COMPLETED")))
    ok(got[0].word == gf.GAP and got[0].first_day == datetime.date(2099, 1, 6),
       f"records: the same when a run of the week failed on it that night ({got[0].word}, {got[0].first_day})")
    book, got = after("two", (g1, "pixel11pro", dict(rows=[row.text], failures=[fail], verdict="COMPLETED")),
                      (g2, "pixel11pro", dict(rows=[row.text], verdict="TIMEOUT", reason="late")))
    ok(got[0].word == gf.CANNOT and "failed on 2 nights" in got[0].why and got[0].evidence.endswith(g2),
       f"records: two bad nights, it is not tried again, the record is named ({got[0].why})")
    ok(got[1].word == gf.GAP and not got[1].failed, "records: another cell and another phone have no part in it")
    found, diff = gf.proposals(book)
    added = [ln for ln in diff.splitlines() if ln.startswith("+") and not ln.startswith("+++")]
    ok(len(found) == 1 and added and all("exclude-on=pixel11pro:" in ln for ln in added) and "a/" + ORT in diff,
       f"proposals: the row gets an exclusion on that phone alone, with the record's reason ({added})")
    ok(all(re.search(r"exclude-on=pixel11pro:[a-z0-9.-]+(\s|$)", ln) for ln in added), "proposals: the reason is one token")
    _, got = after("lost", *((g, "pixel11pro", dict(rows=[row.text], verdict="LOST")) for g in (g1, g2)))
    ok(got[0].word == gf.GAP and got[0].tried and not got[0].failed, "records: a phone that was taken away is no failure of the cell")
    ok(got[0].first_day == datetime.date(2099, 1, 12), f"records: but two gap runs of a week without a number are that week's last ({got[0].first_day})")
    _, got = after("lost-once", (g1, "pixel11pro", dict(rows=[row.text], verdict="LOST")), (
        "2099-01-04-dashboard-v1-pixel11pro-gap-android", "pixel11pro", dict(rows=[row.text], verdict="LOST")))
    ok(got[0].first_day == datetime.date.min, f"records: one in each of two weeks is not ({got[0].first_day})")
    _, got = after("twice-a-night", *((g, "pixel11pro", dict(rows=[row.text], failures=[fail], verdict="COMPLETED"))
                                      for g in (g1, g1.replace("-gap-", "-gap2-"))))
    ok(got[0].word == gf.GAP and got[0].first_day == datetime.date(2099, 1, 12),
       f"records: two in one night are one bad night and that week's last too ({got[0].word}, {got[0].first_day})")
    _, got = after("set-aside", *((g, "pixel11pro", dict(rows=[row.text], verdict="COMPLETED", deferred=[
        "GATE_DEFERRED " + fail.replace(" rc=1", "") + " verdict=SPREAD 20.1: row=" + row.text])) for g in (g1, g2)))
    ok(got[0].word == gf.CANNOT and "SPREAD" in got[0].why, f"records: a capture set aside on two nights is given up too ({got[0].why})")
    _, got = after("weekly", ("2099-01-05-dashboard-v1-pixel11pro-a-android", "pixel11pro", dict(verdict="COMPLETED")),
                   ("2099-01-06-dashboard-v1-pixel11pro-a-android", "pixel11pro", dict(verdict="COMPLETED")))
    ok(not got[0].failed, "records: a run of the week that never had the row says nothing of it")
    _, got = after("refused", ("2099-01-05-dashboard-npu-v1-s26-android", "s26", dict(
        flagged=[f"GATE_FAIL llama.cpp {npu.cells['model_id']} {gf.TEXT_TASK} backend=gpu verdict='GARBLED'"], verdict="COMPLETED")))
    ok(got[1].word == gf.CANNOT and "GARBLED" in got[1].why, f"records: an output kept out as no measurement is not run again ({got[1].why})")
    _, got = after("other-arm", ("2099-01-05-dashboard-npu-v1-s26-android", "s26", dict(
        flagged=[f"GATE_FAIL llama.cpp {npu.cells['model_id']} {gf.TEXT_TASK} backend=npu verdict='GARBLED'"], verdict="COMPLETED")))
    ok(got[1].word == gf.GAP, "records: the same words on another backend are not this cell's")
    have = summary_row(schedule, "pixel11pro", cells[0], g1)
    _, got = after("waits", (g1, "pixel11pro", dict(rows=[row.text], verdict="COMPLETED")), rows=[have])
    ok(got[0].word == gf.NEEDS and "not on the page yet" in got[0].why, f"records: measured and not on the page yet: not run again ({got[0].why})")
    one = gf.Cell(0, "iphone18pro", "ios", "core-ai-ane", "core-ai/m", "short-chat", "2048", "", "m", gf.OPEN)
    ok(gf.names_cell("GATE_FAIL core-ai core-ai/m short-chat verdict='x'", one, ["core-ai-ane", "mlx-swift"])
       and not gf.names_cell("GATE_FAIL core-ai core-ai/m short-chat verdict='x'", one, ["core-ai-ane", "core-ai-gpu"]),
       "records: a line with the bare runtime is the cell's when the runtime has one arm on the phone, and no cell's otherwise")


def fixed_week(case):
    """The page and the phone read the same lists. Only the page needs the two extra matrices."""
    @functools.wraps(case)
    def play(tmp, *args, **kwargs):
        tree = jobtest.night_tree(tmp)
        shutil.copytree(jobtest.NIGHTS.parent / "gaps", os.path.join(tree, "matrices"), dirs_exist_ok=True)
        models = jobtest.NIGHTS / "models"
        limits = gf.validate_cells.phone_limits(models / "tracked-models.json")
        # Reuse the immutable rows, never a list generated during a run.
        read = gf.rows_of
        fixed = functools.lru_cache(None)(read)

        def rows(path):
            return fixed(path) if path.startswith("matrices/") else read(path)

        with mock.patch.object(gf, "ROOT", tree), mock.patch.object(gf, "rows_of", rows), \
                mock.patch.object(gf, "protocol_rows", functools.lru_cache(None)(gf.protocol_rows.__wrapped__)), \
                mock.patch.multiple(gf.validate_cells, phone_limits=limits.copy, EXCEPTIONS_PATH=models / "phone-size-exceptions.json"), \
                mock.patch.dict(os.environ, BENCH_ORTGENAI_RECIPES=str(models / "ortgenai-recipes.json")), \
                mock.patch.multiple(dj, SCHEDULE=str(jobtest.NIGHTS / "week.json"), SWITCH=os.path.join(tree, "switch.json")):
            return case(tmp, *args, **kwargs)
    return play


class GapWeek(jobtest.WeekBench):
    """WeekBench with a page and gap runs: the morning after a run the page shows what it measured, a row of `bad` never
    leaves a record, a model named in `not_here` is not on this computer, runs whose tag begins as `light` says are not in the week."""

    def __init__(self, tmp, key, name, free, there, files, bad=(), not_here=(), taken=1.0, light=()):
        self.bad, self.not_here, self.taken, self.gap_rows, self.gap_runs, self.ended = bad, not_here, taken, [], [], []
        self.env, self.nights = {"BENCH_PAGE_CELLS": ""}, {}
        self.sides = []     # each gap run's rows: (arm, the page's model, task)
        super().__init__(tmp, dj, key, name, free, there)
        self.priority_faults, self.timeouts = [], []
        for f in [f for f, tag in self.tags.items() if tag.startswith(tuple(light))]:
            del self.tags[f], self.need[f]
        if light:
            dev = self.dev
            dev["extra_cells"] = [e for e in dev["extra_cells"] if not e.get("tag", "").startswith(tuple(light))]
            dev["split"] = [e for e in dev.get("split") or [] if not dj.run_tag(e["cells"], {}).startswith(tuple(light))]
        self.cells = [page_cell(self.schedule, key, r) for f in files for k, r in gf.rows_of(f).items() if k[0] == "android"]
        # the page names a model the same on every runtime, and holds the weekly rows' numbers too
        weekly = {k: r for f in gf.weekly_lists(self.dev) for k, r in gf.rows_of(f).items()
                  if not r.cells["anchor"]}
        have = {gf.cell_key(r.cells) for f in files for r in gf.rows_of(f).values()}
        self.cells += [page_cell(self.schedule, key, r, "measured") for k, r in weekly.items() if k not in have]
        for c in self.cells:
            m = re.search(r"qwen3(?:\.5)?-[\d.]+b|gemma-4-e\db|lfm3-1\.7b", c["model_id"].split("/")[-1].lower())
            c["model"] = m[0] if m else c["model_id"]
        self.lines = []         # every ledger line of its nights
        self.strays = set()     # what a morning finds in the phone's models folder that no list names
        self.faults, self.had = [], {i for i, c in enumerate(self.cells) if c["status"] == "measured"}
        self.words = {}     # why a cell got no file on its last evening
        self.page = os.path.join(self.base, "cells.json")
        write_page(self.page, self.cells, files)
        with open(os.path.join(self.base, "line.tsv"), "w") as fh:
            fh.write(f"{key}\t{10**11}\n")
        self.env = {"BENCH_PAGE_CELLS": self.page, "BENCH_GAP_HOLD": "", "BENCH_PHONE_SIZE_LINE": os.path.join(self.base, "line.tsv")}

    def copies(self, *a, **k):
        if any(m in a[0] for m in self.not_here):
            return [self.rc.Copy(c.path, c.prefix, None, None) for c in self.real_copies(*a, **k)]
        return super().copies(*a, **k)

    def week_on(self, now, **patches):
        def rows(path=None):    # read when asked, as the job reads the table a sitting's end has written
            return [{"campaign": c, "platform": "android", "device": self.dev["identifier"], "runtime": "", "model_id": "", "task": "",
                     "timestamp": at.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
                    for c, (_, at) in self.done.items()] + [dict(r) for r in self.gap_rows]
        stack = super().week_on(now, **{"load_rows": rows, **patches})
        clock, real = self.clock, datetime.date

        class Day(real):    # the job names a campaign by datetime.date.today(): the day of the week's own clock
            @classmethod
            def today(cls):
                return clock.at.date()
        stack.enter_context(mock.patch.object(dj.datetime, "date", Day))
        stack.enter_context(mock.patch.dict(os.environ, self.env))
        # A fresh decision for each run, including the second in one firing.
        self.waits = None
        check = gf.week_waits

        def week_waits(*a):
            self.waits = check(*a)
            return self.waits

        stack.enter_context(mock.patch.object(gf, "week_waits", week_waits))
        real_evening = gf.evening

        def evening(*a):
            def log(words):
                if words.startswith("gap: none tonight"):
                    self.faults.append(f"{now:%a}: {words}")
                if ": not tonight: " in words:
                    cell, why = words[len("gap: "):].split(": not tonight: ")
                    self.words.setdefault(cell, []).append(f"{now:%a %d}: {why}")
                return a[-1](words)
            return real_evening(*a[:-1], log)
        stack.enter_context(mock.patch.object(gf, "evening", evening))
        ledger = dj.ledger
        stack.enter_context(mock.patch.object(dj, "ledger", lambda row: (self.lines.append(row), ledger(row))[1]))
        stack.enter_context(mock.patch.object(gf, "read_first", lambda root: []))
        stack.enter_context(mock.patch.object(gf, "read_tasks", lambda root: self.tasks))
        return stack

    def run(self, cells, platform, camp, env, timeout_s, dry, ddp=None, watch=None, hold=None):
        begin = self.clock.now()
        if not gf.is_list(cells):
            code = super().run(cells, platform, camp, env, timeout_s, dry, ddp, watch, hold)
            self.ended.append((cells, begin, self.clock.now()))
            for c in self.cells:
                if cells in self.tags and any(k == gf.cell_key(r.cells) for r in gf.rows_of(cells).values()
                                              if not gf.exclusion(r.cells, {self.key})
                                              for k in [(c["platform"], c["arm"], c["model_id"], c["task"], c["context_tokens"],
                                                         c["artifact_file"])]) and not any(b in c["model_id"] for b in self.bad):
                    c["status"] = "measured"
            return code
        if self.waits != "":
            self.priority_faults.append((begin, self.waits or "no check of the week"))
        self.waits = None
        rel = dj.campaign_rel(camp, platform)
        lacks = [c.path for c in dj.part_copies(cells, self.dev) if c.path not in self.phone.files]
        rows = [c for c in dj.load_cells(os.path.join(dj.ROOT, cells)) if not c["anchor"]]
        lengths = gf.Lengths(dj.LOG_DIR, [self.key])
        wait = gf.HOT_WAIT_S if "BENCH_BATTERY_STOP_C" in env else 0      # the battery cools before every launch
        # a launch lasts until the next one starts: its cooldown is in it (hold_eta), as the weekly runs here last what they need
        need = self.taken * sum(lengths.row(self.key, c)[0] + wait * int(c["opts"].get("runs", "3")) for c in rows)
        self.pass_time(min(need, timeout_s))
        if need > timeout_s:
            self.timeouts.append((self.clock.now(), bool(wait)))
        self.held(cells)
        self.low = min(self.low, self.phone.gb - self.used())
        os.makedirs(os.path.join(self.base, rel, "app-path-android"), exist_ok=True)
        self.sides.append([(c["arm"], next(p["model"] for p in self.cells if p["model_id"] == c["model_id"]), c["task"]) for c in rows])
        self.gap_runs.append((begin, self.clock.now(), cells, [c["model_id"] + " " + c["task"] for c in rows], lacks, dict(env)))
        self.ended.append((cells, begin, self.clock.now()))
        for c in rows:
            if need > timeout_s or any(b in c["model_id"] for b in self.bad):
                with open(os.path.join(self.base, rel, "app-path-android", "FAILURES.txt"), "a") as fh:
                    fh.write(f"{c['arm']} {c['model_id']} {c['task']} rc=1\n")
                continue
            self.gap_rows.append({"campaign": rel, "platform": "android", "device": self.dev["identifier"],
                                  "timestamp": self.clock.now().astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                                  "runtime": c["arm"], "model_id": c["model_id"], "task": c["task"], "model_file": "",
                                  "text_check": "PASS"})
        return 124 if need > timeout_s else 0

    def a_night(self, at):
        """WeekBench's, but the records of gap runs stay, the phone is searched for files that no list names, and the page is built in
        the morning."""
        kept = os.path.join(self.base, "kept")
        os.makedirs(kept, exist_ok=True)
        real = shutil.rmtree

        def rmtree(path, *a, **k):
            if path == os.path.join(self.base, "results", "raw"):
                for d in os.listdir(path):
                    if "-gap" in d and "-anchor-" not in d:
                        shutil.move(os.path.join(path, d), os.path.join(kept, d))
            return real(path, *a, **k)
        for d in os.listdir(kept):
            shutil.copytree(os.path.join(kept, d), os.path.join(self.base, "results", "raw", d), dirs_exist_ok=True)
        before = set(os.listdir(kept))
        with mock.patch.object(shutil, "rmtree", rmtree):
            for d in before:
                real(os.path.join(kept, d))
            super().a_night(at)
        with self.week_on(self.clock.at):
            named = dj.models_of([self.schedule["anchors"], *self.tags, *gf.leftovers(dj, self.key, self.dev)], self.dev)
            self.strays |= {f"{at:%m-%d}: {n}" for n in dj.PhoneNow(self.dev).sizes if not dj.of_models(n, named)}
        for r in self.gap_rows:
            for c in self.cells:
                if (c["arm"], c["model_id"], c["task"]) == (r["runtime"], r["model_id"], r["task"]):
                    c["status"] = "measured"
        for i, c in enumerate(self.cells):
            if c["status"] == "measured" and i not in self.had:
                self.nights.setdefault(i, at.date())
        write_page(self.page, self.cells, self.files)

    def plan(self, at):
        """(what the plan prints at `at`, {cell index: the night it names}) with the phone read."""
        said = []
        with self.week_on(at):
            book = gf.Book(dj, self.schedule, only=self.key)
            nights = gf.print_plan(book, argparse.Namespace(only=None, release_by=None), at, say=said.append)
            lines = [ln.split("\t") for ln in gf.plan_lines(book, nights)[1:]]
        return "\n".join(said), {int(ln[0]): datetime.date.fromisoformat(ln[2]) for ln in lines if ln[2]}

    files, tasks = (ORT, ET), {}

    def coming(self, at, planned=False):
        """The page's file of the coming nights, the phone not read: its room is the one the look before kept."""
        with self.week_on(at):
            book = gf.Book(dj, self.schedule, only=self.key, phone=False)
            args = argparse.Namespace(only=None, release_by=None)
            nights = gf.print_plan(book, args, at, say=lambda *_: None, least=gf.PLAN_DAYS) if planned else None
            return gf.night_plan(book, args, at, nights=nights)

    def open_cells(self):
        return [c for c in self.cells if c["status"] != "measured"]

    def reasons(self, at):
        """{cell name: (class, why)} of the cells still open."""
        for d in os.listdir(os.path.join(self.base, "kept")):
            shutil.copytree(os.path.join(self.base, "kept", d), os.path.join(self.base, "results", "raw", d), dirs_exist_ok=True)
        with self.week_on(at):
            return {gf.name_of(c.cell): (c.word, c.why) for c in gf.Book(dj, self.schedule, only=self.key).classes()}


@fixed_week
def weeks_of(tmp, key, free, weeks, light=(), tight=False, near=False):
    """Each gap starts only when no weekly run or pending retake can still start that night. Copies
    left on the phone can change the order on later nights. Compare weekly coverage on these plans.
    `light`: beginnings of tags taken out of its week. `tight`: hardly any room, so cells may wait
    longer, and which run of the week finds room on which night is not known days before. `near`: little room, where the
    evening leaves one run for the next night that the plan has room for: two of a week may come one night beside its word."""
    name, sunday = key + ("-light" if light else f"-{free:g}"), datetime.datetime(2099, 1, 4)
    files = GapWeek.files = (ORT, ET) + ((NPU,) if key == "s26" else ())
    noon, ran, unnamed = sunday + datetime.timedelta(hours=12), {}, {}
    for how in ("alone", "beside"):
        w = GapWeek(tmp, key, f"gapweek-{name}-{how}", free, ("t",), files, not_here=("Qwen3-4B-ONNX",), light=light)
        if how == "alone":
            w.env = {"BENCH_PAGE_CELLS": ""}      # a machine that names no page
        else:
            opened, (text, planned), coming = len(w.open_cells()), w.plan(noon), w.coming(noon)
            if key == "pixel11pro":
                def gaps():
                    with w.week_on(sunday):
                        return {c.cell.index for c in gf.Book(dj, w.schedule, only=key).classes() if c.word == gf.GAP}
                day = min(planned[i] for i in gaps() if i in planned) + datetime.timedelta(days=2)     # two nights after the first one
                w.tasks = {task: (day, "x") for task in ("short-chat", gf.TEXT_TASK, gf.PROTOCOL_TASK)}
                waits = gaps()
                later = {i: str(d) for i, d in w.plan(noon)[1].items() if i in waits}
                ok(later and min(later.values()) >= str(day) > min(str(planned[i]) for i in later if i in planned),
                   f"plan: no gap run before its first night ({later})")
                w.tasks = {}
        for n in range(weeks):
            w.week(sunday + datetime.timedelta(days=7 * n))
        ran[how] = {tag: [begin.date() for f, begin, _ in w.ended if f == cells] for cells, tag in w.tags.items()}
        unnamed[how] = {n.split(": ", 1)[1] for n in w.strays}
    moved = {tag: [[f"{d:%m-%d}" for d in days] for days in (alone, ran["beside"][tag])] for tag, alone in ran["alone"].items()
             if ran["beside"][tag] != alone}
    ok(not w.priority_faults, f"weeks: {name}: no gap starts while a weekly run or retake can still start tonight ({w.priority_faults})")
    monday = lambda d: d - datetime.timedelta(days=d.weekday())
    late_runs = {tag: moved[tag] for tag, alone in ran["alone"].items() if len(ran["beside"][tag]) < len(alone)
                 or any(monday(there) > monday(night) for night, there in zip(alone, ran["beside"][tag]))}
    ok(not late_runs and sum(map(len, ran["alone"].values())) >= 7 * weeks,
       f"weeks: {name}: all weekly runs still fit by the same week (later: {late_runs}; other nights: {moved})")
    left = w.reasons(noon + datetime.timedelta(days=7 * weeks))
    for begin, end, cells, rows, lacks, env in w.gap_runs:
        print(f"  {name}: gap run {begin:%a %m-%d %H:%M}-{end:%H:%M}: {'; '.join(rows)}")
    still = [n for n, (word, _) in left.items() if word in (gf.GAP, gf.WEEKLY)]
    for cell in still:
        print(f"  {name}: still open: {cell}: {w.words.get(cell, [])[-9:]}")
    print(f"  {name}: {opened} open cells, {len(w.gap_runs)} gap runs, {len(left)} left: "
          + "; ".join(sorted({f'{word}: {why[:90]}' for word, why in left.values()})))
    ok(not w.faults, f"weeks: {name}: no evening ends in a fault of the gap runs ({w.faults[:2]})")
    sides = [{(gf.place("android", a), m, t): a for a, m, t in run} for run in w.sides]
    ok(all(len({a for a, m, t in run if (gf.place("android", a), m, t) == ("CPU", *k[1:])}) > 1 for run, side in zip(w.sides, sides)
           for k in side if k[0] == "CPU"), f"weeks: {name}: no CPU row of a gap run stands alone ({w.sides[:1]})")
    # the S26's own week fills its nights: a gap run gets an end the week cannot use, if there is one, and a cell says why it waits
    full = key == "s26" and not light or tight
    ok(all(len(w.words.get(cell, [])) >= 5 for cell in still) if full else w.gap_runs and not still,
       f"weeks: {name}: no open cell is left without a reason ({still})")
    ok(all(end.hour * 60 + end.minute <= 8 * 60 for _, begin, end in w.ended if begin.hour < 12),
       f"weeks: {name}: the phone is back by 08:00 after every run ({max(e.strftime('%H:%M') for _, b, e in w.ended if b.hour < 12)})")
    ok(not any(lacks for *_, lacks, _ in w.gap_runs), f"weeks: {name}: every gap run finds its files on the phone")
    print(f"  {name}: on the phone and in no list, without gap runs too: {sorted(unnamed['alone'])}")
    ok(not unnamed["beside"] - unnamed["alone"], f"weeks: {name}: every model file a gap run leaves on the phone is in a list of the week or of a "
       f"gap run, so it can go when room is needed ({sorted(unnamed['beside'] - unnamed['alone'])[:4]})")
    ok(w.low >= dj.free_floor_gb(w.dev), f"weeks: {name}: the phone never falls under its floor ({w.low:.1f} GB)")
    late = {i: (str(planned.get(i)), str(w.nights.get(i))) for i in set(planned) | set(w.nights)
            if i not in planned or i not in w.nights or planned[i] != w.nights[i]}
    print(f"  {name}: planned on Sunday noon {len(planned)} cells, {len(late)} came on another night: {late}")
    # the evening counts the room file by file, the plan run by run: a cell may miss its night by up to a week's turn, on
    # the S26, which has 2 to 6 GB above its floor, more often than on the others
    first = {(f, begin.date().isoformat()) for f, begin, _ in w.ended
             if f in w.tags and noon < begin < noon + datetime.timedelta(days=7)}
    said = {(job["list"], job["date"]) for job in coming["jobs"] if job["reason"] == "weekly"}
    gaps = {" ".join(r.split()[2:4]) for job in coming["jobs"] if job["reason"] == "gap" for r in job["rows"]}
    with_rows = {f for f, _ in first if any(not r.cells["anchor"] and not gf.exclusion(r.cells, {key})
                                            for r in gf.rows_of(f).values())}
    with open(gf.PLAN_FORM, encoding="utf-8") as fh:
        form = json.load(fh)
    print(f"  {name}: the coming nights: said, not so: {sorted(said - first)}; so, not said: {sorted(first - said)}")
    beside = {(f, str(datetime.date.fromisoformat(d) + datetime.timedelta(days=n))) for f, d in first for n in (-1, 1)}
    # On the frozen Pixel 11 Pro the phone beats the offline estimate for three jobs.
    # A closer estimate is fine. Keep checking both the job and the direction.
    early = {"native-a-cpu": 2, "tracked2": 1, "tracked5": 1} if key == "pixel11pro" else {}
    ahead = {(f, str(datetime.date.fromisoformat(d) + datetime.timedelta(days=n))) for f, d in first
             for n in range(1, early.get(w.tags[f], 0) + 1)}
    # the S26 passes a small run over when a night begins with no room for what it writes: 5 of its 18 move by a night, one out of the week
    unsaid = set() if tight else with_rows - {f for f, _ in said}
    ok(len(said - first - ahead) <= (6 if tight else 5 if key == "s26" else 2 if near else 0) and (not near or said - first <= beside)
       and len(unsaid) <= (1 if key == "s26" else 0)
       and (full or with_rows == {f for f, _ in said} and gaps <= {x for *_, rows, _, _ in w.gap_runs for x in rows})
       and all(job["device"] == key and job["rows"] and job["minutes"] for job in coming["jobs"]) and gf.off_form(coming, form) == [],
       f"night plan: {name}: the jobs of the week's lists with their nights, those of the gap runs, in the page's form (said, "
       f"not so: {sorted(said - first)}; not said at all: {sorted(unsaid)}; {len(coming['jobs'])} jobs)")
    off = {i: abs((planned[i] - w.nights[i]).days) for i in late if i in planned and i in w.nights}
    # The forecast says "if every run goes well". On the shorter S26 week, cooling
    # before every launch (including partners) can cost a run. Require the
    # stop at hand-back and allow one more night to recover its rows.
    ok(not w.timeouts or (light and len(w.timeouts) == 1 and all(hot and end.strftime("%H:%M") == "08:00" for end, hot in w.timeouts)),
       f"weeks: {name}: only a run on a hot phone in the shorter week reaches the deadline ({w.timeouts})")
    recovery = datetime.timedelta(days=1 if w.timeouts else 0)
    # A full week may close one extra cell. Otherwise check how many cells moved and the last day promised.
    ok(len(set(w.nights) - set(planned)) <= (1 if full else 0) and (full or set(planned) == set(w.nights))
       and max(off.values(), default=0) < 7 and (full or len(late) <= len(planned) / (3 if key == "s26" or near else 4))
       and (full or max(w.nights.values()) <= max(planned.values()) + recovery),
       f"plan: {name}: it names the cells that get a number and a last day that holds ({late}; {text.splitlines()[-1]})")
    return w


def case_weeks_pixel8a(tmp):
    print("--- whole weeks with gap runs: Pixel 8a")
    weeks_of(tmp, "pixel8a", 41.9, 3)


def case_weeks_pixel8a_24(tmp):
    print("--- whole weeks with gap runs: Pixel 8a with less room")
    weeks_of(tmp, "pixel8a", 24.8, 2, near=True)


def case_weeks_pixel8a_21(tmp):
    print("--- whole weeks with gap runs: Pixel 8a with hardly any room")
    # This synthetic budget leaves little space above the free-space floor.
    weeks_of(tmp, "pixel8a", 22.5, 2, tight=True)


def case_weeks_pixel11pro(tmp):
    print("--- whole weeks with gap runs: Pixel 11 Pro")
    weeks_of(tmp, "pixel11pro", 232.6, 3)


def case_weeks_s26(tmp):
    print("--- whole weeks with gap runs: Galaxy S26, whose week fills its nights")
    weeks_of(tmp, "s26", 86.2, 2)


def case_weeks_s26_light(tmp):
    """The ten rows that heat the phone fit one or two a night: they need the free ends of a shorter week."""
    print("--- whole weeks with gap runs: Galaxy S26, a shorter week")
    w = weeks_of(tmp, "s26", 86.2, 6, light=("native-", "npu1k-", "tracked"))
    hot = [(side, env) for side, (*_, env) in zip(w.sides, w.gap_runs) if any(a in gf.HOT_ARMS for a, _, _ in side)]
    ok(hot and all(all(gf.place("android", a) != "CPU" for a, _, _ in side) and gf.KINDS["hot-text"].items() <= env.items()
                   for side, env in hot),
       f"weeks: s26: the rows that heat the phone run under the battery stop, no CPU row with them ({[s for s, _ in hot][:2]})")


@fixed_week
def case_plan_form(tmp):
    """The coming nights have the form of schema/night-plan.v1.json, which the page's own test reads too: a change of the writer
    alone is said here."""
    print("--- the form of the coming nights")
    with open(gf.PLAN_FORM, encoding="utf-8") as fh:
        form = json.load(fh)
    GapWeek.files = (ORT, ET)
    w = GapWeek(tmp, "pixel8a", "gapform", 41.9, ("t",), (ORT, ET), not_here=("Qwen3-4B-ONNX",))
    at, serial = datetime.datetime(2016, 1, 3, 12), w.dev.get("serial")

    def live_plan():
        with w.week_on(at, android_state=dj.android_state):
            book = gf.Book(dj, w.schedule, only=w.key)
            args = argparse.Namespace(only=None, release_by=None)
            nights = gf.print_plan(book, args, at, say=lambda *_: None, least=gf.PLAN_DAYS)
            return gf.night_plan(book, args, at, nights=nights)

    with mock.patch.object(dj, "_adb_devices", return_value={}) as adb:
        offline = live_plan()
        w.dev.pop("serial", None)
        adb.reset_mock()
        try:
            ok(offline["jobs"] and live_plan() == offline and not adb.called,
               f"plan form: no serial plans as for an offline phone, without adb ({adb.call_count} calls)")
            devices, slots, real = w.schedule["devices"], w.schedule["slots"], jobtest.frozen_week()
            w.schedule.update(devices=dict(devices, winpc=real["devices"]["winpc"]), slots=slots + [s for s in real["slots"] if s.get("only") == "winpc"])
            try:
                ok(live_plan() == offline, "plan form: a PC with hours on some weekdays has no nights in it, and the phone's stay the same")
            finally:
                w.schedule.update(devices=devices, slots=slots)
        finally:
            w.dev["serial"] = serial
    coming = w.coming(datetime.datetime(2099, 1, 4, 12))
    asked, real_forms = [], dj.forms_there
    ours = lambda k, d: asked.append(k) or real_forms(k, d)  # noqa: E731
    with mock.patch.object(dj, "forms_there", ours), mock.patch.object(fcntl, "flock") as locks:
        ok(w.coming(datetime.datetime(2099, 1, 4, 12), planned=True) == coming and asked == ["pixel8a"],
           f"plan form: the same from the nights that the printed plan has worked out, the caches on record read once ({asked})")
        ok(dj.forms_there is ours, "plan form: the job reads them itself again afterwards")
        ok(not locks.called, f"plan form: a plan takes no lock: it may stand still for hours, and a phone's run would wait for it ({locks.call_args_list[:2]})")
    for name, plan in [("the writer", coming)] + [("the example", e) for e in form["examples"]]:
        jobs = plan["jobs"]
        ok(gf.off_form(plan, form) == [] and {j["reason"] for j in jobs} >= {"weekly", "gap"}
           and all(("list" in j) == (j["reason"] == "weekly") for j in jobs),
           f"plan form: {name}: the form both sides promise ({gf.off_form(plan, form)}, {len(jobs)} jobs)")
    said, real = {}, copy.deepcopy(form["examples"][0])
    for name, change in (("another word for the jobs", lambda p: p.update(nights=p.pop("jobs"))),
                         ("another word for the list", lambda p: p["jobs"][0].update(cells=p["jobs"][0].pop("list"))),
                         ("no date", lambda p: p["jobs"][0].pop("date")),
                         ("a date with its hour", lambda p: p["jobs"][0].update(date="2099-01-05T02:00")),
                         ("minutes as text", lambda p: p["jobs"][0].update(minutes="12")),
                         ("a job without rows", lambda p: p["jobs"][0].update(rows=[])),
                         ("an unknown reason", lambda p: p["jobs"][0].update(reason="night"))):
        plan = copy.deepcopy(real)
        change(plan)
        said[name] = gf.off_form(plan, form)
    ok(all(said.values()), f"plan form: every other form is said ({said})")
    out = os.path.join(tmp, "nights.json")
    with mock.patch.object(gf, "ROOT", ROOT), mock.patch.object(gf, "night_plan", lambda *a: {"nights": []}), mock.patch.object(gf, "Book"), \
            contextlib.redirect_stderr(io.StringIO()) as err:
        rc = gf.main(["nights", "--no-phone", "--json", out])
    ok(rc == 2 and not os.path.exists(out) and "not the form of schema/night-plan.v1.json" in err.getvalue(),
       f"plan form: nothing of another form is written ({rc}: {err.getvalue().strip()[:160]})")


@fixed_week
def case_bad_cell(tmp):
    """A cell that never leaves a record is tried on two nights, the second time alone, and costs no other cell its number."""
    print("--- a cell that fails")
    GapWeek.files = (ORT,)
    w = GapWeek(tmp, "pixel11pro", "gapweek-bad", 232.6, ("t",), (ORT,), bad=("Qwen3-0.6B-ONNX",), not_here=("Qwen3-4B-ONNX",),
                light=("native", "tracked", "executorch", "a"))      # a week that leaves its nights some hours
    w.week(datetime.datetime(2099, 1, 4))
    w.week(datetime.datetime(2099, 1, 11))
    tries = [(f"{b:%m-%d}", rows) for b, _, _, rows, *_ in w.gap_runs if any("Qwen3-0.6B-ONNX long" in r for r in rows)]
    said = [r["reason"] for r in w.lines if "gap_fill.py proposals --device pixel11pro" in r["reason"]]
    ok(len(said) == len({s.split("): ")[0] for s in said}) >= 1 and all("Qwen3-0.6B-ONNX" in s for s in said),
       f"bad cell: the line of its second try names the next command, once a cell ({said})")
    left = w.reasons(datetime.datetime(2099, 1, 18, 12))
    bad = {n: v for n, v in left.items() if "Qwen3-0.6B-ONNX long" in n}
    ok(len(tries) == 2 and len({d for d, _ in tries}) == 2 and set(tries[0][1]) >= set(tries[1][1])
       and all("0.6B" in r and "long-context-1024" in r for r in tries[1][1]),
       f"bad cell: two nights, the second only with the rows it is compared with ({tries})")
    ok([v for v, _ in bad.values()] == [gf.CANNOT] and "failed on 2 nights" in list(bad.values())[0][1], f"bad cell: then its reason ({bad})")
    ok(not any("Qwen3-1.7B-ONNX" in n for n in left), f"bad cell: the row beside it has its number ({sorted(left)})")


@fixed_week
def case_long_run(tmp):
    """A gap run that takes three times what was estimated is stopped when the phone is due back."""
    print("--- a gap run longer than its estimate")
    GapWeek.files = (ORT,)
    w = GapWeek(tmp, "pixel11pro", "gapweek-long", 232.6, ("t",), (ORT,), not_here=("Qwen3-4B-ONNX",), taken=6.0,
                light=("native", "tracked", "ort", "executorch"))      # a week that leaves its nights some hours
    w.week(datetime.datetime(2099, 1, 4), nights=3)
    runs = [(f"{b:%a %H:%M}", f"{e:%H:%M}") for b, e, *_ in w.gap_runs]
    ok(runs and all(e.hour * 60 + e.minute <= 8 * 60 for _, e, *_ in w.gap_runs) and any(e.hour * 60 + e.minute >= 7 * 60 + 50
       for _, e, *_ in w.gap_runs), f"long run: stopped at 08:00 at the latest ({runs})")


def case_week_first(tmp):
    """When a firing goes on to the open cells, and when it does not."""
    print("--- the week comes first")
    n = jobtest.NightBench(tmp, dj, "gapfirst")
    calls, at = [], datetime.datetime(2099, 1, 5, 2)

    def fire(runs=None, **patches):
        calls.clear()
        n.runs = runs or {}
        with mock.patch.object(gf, "firing", lambda job, schedule, largs: calls.append(sorted(largs.skip_tonight))):
            return n.fire(at, no_retake=False, **{"retake_sitting": lambda *a, **k: None, **patches})
    n.stage(n.anchors, n.a, n.b, n.x)
    fire()
    ok(len(calls) == 1 and calls[0] == sorted([n.a, n.b, n.x]), f"firing: after the week's last run the open cells ({calls})")
    fire(admit=lambda *a, **k: (False, "hot", {"anchors": []}))
    ok(not calls, "firing: none after a sitting that was not admitted")
    fire(line_join=mock.Mock(side_effect=dj.NoRoom("line: no room left")))
    ok(len(calls) == 1, "firing: when nothing of the week can start any more, the open cells are asked")
    schedule, dev = n.schedule, n.dev
    book = argparse.Namespace(dj=dj, schedule=schedule, known={}, tmp=argparse.Namespace(name=n.base))
    args = argparse.Namespace(one_part=True)
    with mock.patch.object(gf, "retakes_left", lambda *a: (None, "")), mock.patch.object(gf, "week_look", lambda *a: (args, [1])):
        for until, tag, want in ((at + datetime.timedelta(hours=1), "a", True), (at, "a", False),
                                 (at + datetime.timedelta(hours=1), None, False)):
            with mock.patch.object(dj, "line_room", lambda *a: (until, 1, "x", tag)):
                said = gf.week_waits(book, "nb", dev, args, at, at + datetime.timedelta(hours=6), ())
                ok(bool(said) is want, f"week first: a run of the week that can start until {until:%H:%M} ({tag}): {said or 'free'}")
        with mock.patch.object(dj, "line_room", mock.Mock(side_effect=dj.NoSend("x"))):
            ok(gf.week_waits(book, "nb", dev, args, at, at, ()) == "", "week first: a run held back by the no-send window waits for no night")
    with mock.patch.object(gf, "retakes_left", lambda *a: (args, "x")), mock.patch.object(gf, "week_look", lambda *a: (None, [])), \
            mock.patch.object(dj, "line_room", lambda *a: (at + datetime.timedelta(hours=1), 1, "x", "retake")):
        said = gf.week_waits(book, "nb", dev, args, at, at + datetime.timedelta(hours=6), ())
        ok("pending retake" in said, f"week first: a pending retake too ({said})")
    with n.on(at), mock.patch.dict(os.environ, {"BENCH_PAGE_CELLS": "x", dj.FORWARD_ENV: "the fetch failed"}), \
            mock.patch.object(gf, "Book", mock.Mock(side_effect=RuntimeError("asked"))):
        out, told = gf.fill(dj, schedule, "nb", dev, argparse.Namespace(started_at=at, release_by=None, skip_tonight=set())), []
        sent = gf.evening(dj, schedule, "nb", dev, None, at, [], None, told.append)
    ok(out[0] == dj.EXIT_OK and out[2] == 0 and "stayed behind origin/main" in out[1] and out[1].endswith("the fetch failed; the next "
       "firing asks again") and sent == [] and len(told) == 1 and "the fetch failed" in told[0],
       f"week first: a checkout behind origin/main, which may know more of the week, makes no gap run and sends no file ({out}, {told})")
    # the choice of the gap runs has a time of its own: over it the evening sends what it sends without them
    got, asked, took = {}, [], 0.0

    def slow(*a, **k):
        asked.append(1)
        threading.Event().wait(25)
    for how, patches in (("alone", {}), ("slow", {"Book": slow, "EVENING_LIMIT_S": 0.5})):
        late, lines = jobtest.NightBench(tmp, dj, f"gapslow-{how}"), []
        with contextlib.ExitStack() as held:
            for name, value in patches.items():
                held.enter_context(mock.patch.object(gf, name, value))
            took = time.perf_counter()
            code, sent, night = late.evening(at - datetime.timedelta(hours=5), ledger=lines.append)
            took = time.perf_counter() - took
        got[how] = code, [name for name, _ in sent], sorted(os.path.basename(f) for f in night)
    lines = [e["reason"] for e in lines if e["reason"].startswith("gap: ")]
    ok(got["slow"] == got["alone"] and got["alone"][1] and got["alone"][2] and asked == [1] and took < 20 and len(lines) == 1
       and "TooLong: longer than 0.5 s" in lines[0],
       f"evening: gap runs that take too long to choose leave the week's files as they are, with one ledger line ({got}, {lines})")
    done, dirs = [], ["results/raw/2099-01-05-dashboard-v1-nb-gap-android"]
    look_at = argparse.Namespace(dj=dj, schedule=schedule, rows=lambda items: [])
    with n.on(at), mock.patch.object(gf, "write_list", lambda *a: "gap.cells"), mock.patch.object(gf, "gap_args", lambda *a, **k: args), \
            mock.patch.object(dj, "attempt", lambda *a: (dj.EXIT_OK, "ok", dirs[0], dirs)), \
            mock.patch.object(dj, "payload_dirs", lambda d: d), mock.patch.object(dj, "device_lock", lambda k: None), \
            mock.patch.object(dj, "leave_post", lambda key, d, a, code, made: done.append((key, code, made))), \
            mock.patch.object(dj, "after_phone", lambda more=False: done.append(more)):
        out = gf.sit(look_at, "nb", dev, args, [], at)
    ok(out == (dj.EXIT_OK, True) and done == [("nb", dj.EXIT_OK, dirs), True],
       f"firing: a gap sitting leaves its post for the time after the phone, as one of the week does ({out}, {done})")
    three = list({r.cells["model_id"]: r for f in (ORT, ET) for k, r in gf.rows_of(f).items() if k[0] == "android"}.values())[:3]
    began, look_at.rows = [], lambda items: three[:1]

    def cut_off(schedule, key, dev, number, gargs):     # the sitting made its folder and no SESSION.json
        began.append(dj.campaign_rel(f"2099-01-05-dashboard-v1-nb-{gargs.suffix}", "android"))
        os.makedirs(os.path.join(n.base, began[-1]))
        return dj.EXIT_OK, "ok", began[-1], []
    with n.on(at), mock.patch.object(dj, "rerun_rows_text", lambda schedule, dev, lines: "\n".join(lines)), \
            mock.patch.object(gf, "gap_args", lambda *a, **k: argparse.Namespace(suffix=k["suffix"])), \
            mock.patch.object(dj, "attempt", cut_off), mock.patch.object(dj, "device_lock", lambda k: None), \
            mock.patch.object(dj, "leave_post", lambda *a: None), mock.patch.object(dj, "after_phone", lambda more=False: None):
        # the evening sent the files of three rows, the night has time for one
        sent = set(dj.android_models_of(gf.write_list(dj, schedule, dev, gf.list_path(dj, "nb", "2099-01-05", 1), [r.text for r in three]), dev))
        gf.sit(look_at, "nb", dev, args, [], at)
        gf.sit(look_at, "nb", dev, args, [], at)
        got = [{t[1:3] for t in gf.gap_rows(dj.LOG_DIR, gf.CAMPAIGN_RE.match(os.path.basename(c)), {})} for c in began]
        known = dj.models_of(gf.leftovers(dj, "nb", dev), dev)
    ok(len(sent) >= 2 and sent <= known, f"space: what the evening sent for rows the night did not run can go later too ({sent - known} of {len(sent)} not known)")
    ok(len(set(began)) == 2 and got == [{(three[0].cells["model_id"], three[0].cells["task"])}] * 2,
       f"records: a run that was cut off is judged by the rows of its own list, not by the evening's longer one ({began}, {got})")
    made = []
    one = gf.Class(gf.Cell(0, "nb", "android", "llama.cpp", "m/x", "short-chat", "", "f", "m", gf.OPEN), gf.GAP, "x")
    free = argparse.Namespace(dj=dj, schedule=schedule, classes=lambda: [one])
    for waits, want in (("b1 of the week can still start until 04:00", 0), ("", 1)):
        made.clear()
        with n.on(at), mock.patch.object(gf, "Book", lambda *a, **k: free), mock.patch.object(gf, "week_waits", lambda *a: waits), \
                mock.patch.object(gf, "sittings", lambda *a: ([[one]], {})), \
                mock.patch.object(gf, "sit", lambda *a: made.append(1) or (dj.EXIT_OK, True)):
            out = gf.fill(dj, schedule, "nb", dev, argparse.Namespace(started_at=at, release_by=None, skip_tonight=set()))
        ok(len(made) == want, f"week first: {'no gap run while ' + waits if waits else 'then a gap run'} ({out})")
    made, lines, other = [], [], gf.Class(one.cell._replace(index=1, task="long-context-1024-gen256"), gf.NEEDS, f"{gf.ANEW}: 'x'")
    with n.on(at), mock.patch.object(gf, "Book", lambda *a, **k: argparse.Namespace(dj=dj, schedule=schedule, classes=lambda: [one, other])), \
            mock.patch.object(gf, "week_waits", lambda *a: ""), mock.patch.object(gf, "sittings", lambda *a: ([[one]], {})), \
            mock.patch.object(gf, "sit", lambda *a: made.append(1) or (dj.EXIT_OK, True)), mock.patch.object(dj, "ledger", lines.append):
        out = gf.fill(dj, schedule, "nb", dev, argparse.Namespace(started_at=at, release_by=None, skip_tonight=set()))
    ok(made == [1] and out[2] == 1 and [ln["verdict"] for ln in lines] == ["CONFIG"],
       f"firing: words of the page that are not known are told once, and the other open cells run ({out}, {lines})")
    lines = []
    with mock.patch.object(dj, "ledger", lines.append), mock.patch.object(dj, "local_path", lambda key: ""), \
            mock.patch.dict(os.environ, {"BENCH_PAGE_CELLS": ""}), mock.patch.object(gf, "fill") as fill, \
            contextlib.redirect_stdout(io.StringIO()):
        gf.firing(dj, schedule, argparse.Namespace(only="nb"))
    ok(not lines and not fill.called, "off: on a machine that names no page a firing asks no phone and writes no ledger line")
    gone = os.path.join(tmp, "page-of-no-use.json")
    for text in (None, "", '{"cells": [{"platform"', "{}", '{"cells": []}', "[]"):
        told = []
        if text is not None:
            with open(gone, "w") as fh:
                fh.write(text)
        with n.on(at), mock.patch.dict(os.environ, {"BENCH_PAGE_CELLS": gone}), mock.patch.object(dj, "ledger", lines.append), \
                mock.patch.object(dj, "late_firing", lambda *a: ""), mock.patch.object(dj, "android_state", lambda serial: "device"), \
                mock.patch.object(gf, "stays_behind", lambda job: ""), mock.patch.object(dj, "log", told.append):
            sent = gf.evening(dj, schedule, "nb", dev, None, at, [], None, told.append)
            evening_lines = len(lines)
            gf.firing(dj, schedule, argparse.Namespace(only="nb", started_at=at, release_by=None, skip_tonight=set()))
        ok(sent == [] and evening_lines == 0 and len(lines) == 1 and lines[0]["exit"] == dj.EXIT_OK and lines[0]["reason"].startswith(
            f"gap: nothing run: no page is there ({gone})" if text is None else "gap: nothing run: the page's cells cannot be read ("),
           f"off: a page that is {'not there' if text is None else 'no page: ' + repr(text)} is nothing to do, one ledger line a night ({lines}, {told})")
        lines.clear()
    with mock.patch.dict(os.environ, {"BENCH_PAGE_CELLS": "x"}), \
            mock.patch.object(gf, "fill", mock.Mock(side_effect=RuntimeError("boom"))), mock.patch.object(dj, "ledger", lines.append), \
            contextlib.redirect_stdout(io.StringIO()):
        gf.firing(dj, schedule, argparse.Namespace(only="nb"))
    ok(len(lines) == 1 and "boom" in lines[0]["reason"] and lines[0]["exit"] == dj.EXIT_CONFIG
       and lines[0]["reason"].endswith("; next: python3 scripts/gap_fill.py plan --device nb"),
       f"firing: a fault of its own ends in one ledger line with the next command and goes no further ({lines})")


def case_storage(tmp):
    """A gap run's copies: kept until its night, never in the way of the week, first to go afterwards."""
    with mock.patch.object(dj, "sh", return_value=(1, "more than one device")) as adb:
        for device in ({}, {"serial": ""}, {"serial": None}):
            try:
                free = dj.PhoneNow(device).free
            except KeyError as e:
                free = str(e)
            ok(free is None and not adb.called, f"space: no serial means unknown space without adb ({free}, {adb.call_count} calls)")
            adb.reset_mock()
        ok(dj.PhoneNow({}, free=12.0).free == 12.0 and not adb.called, "space: a supplied reading needs no serial")
    print("--- the phone's space")
    n = jobtest.NightBench(tmp, dj, "gapspace")
    gap = os.path.join(n.base, "gap-2099-01-05-nb.cells")
    with open(n.cells("gapmodel", ("m/g1", 2.0))) as fh, open(gap, "w") as out:
        out.write(fh.read())
    at = datetime.datetime(2099, 1, 5, 3)
    n.stage(n.anchors, n.a, n.b, n.x, gap)
    with n.on(at, android_state=dj.android_state, _adb_devices=lambda *_: {}):
        args = argparse.Namespace(release_by="08:00")
        offline = gf.fill(dj, n.schedule, "nb", n.dev, args)
        without_serial = {k: v for k, v in n.dev.items() if k != "serial"}
        ok(offline[0] == dj.EXIT_DEVICE and gf.fill(dj, n.schedule, "nb", without_serial, args) == offline,
           "space: a firing without a serial ends as it does for an offline phone")
    args = argparse.Namespace(suffix=None, dry_run=False, cells=None, part=None, one_part=True, skip_tonight=set(), week_left=None,
                              part_entry=None, rerun_files={})
    gargs = argparse.Namespace(**dict(vars(args), cells=gap, gap={"rows": [], "cells": [], "launches": {}, "env": {}}))
    prefix = dj.android_models_of(gap, n.dev)
    with n.on(at, sent_ahead=lambda key, now=None: {gap: prefix}):
        weekly, own = dj.Part(n.b, 3.0, "b", dj.HALF), dj.Part(gap, 0.0, "gap", dj.GAP)
        ok(not prefix & dj.kept_models(n.schedule, "nb", n.dev, args, weekly),
           "space: a run of the week may take the room of a copy sent for a gap run")
        ok(prefix <= dj.kept_models(n.schedule, "nb", n.dev, gargs, own), "space: a gap run may not")
        # a file of another program is on the phone and there is too little room: a run of the week would delete it
        n.phone.put("another_model.litertlm", n.blob("another_model", 6.0))
        n.phone.gb = sum(f[0] for f in n.phone.files.values()) / 1e9 + 0.2
        st = {p.tag: dj.part_state(n.schedule, "nb", n.dev, a, {}, p, phone=dj.PhoneNow(n.dev), now=at)
              for p, a in ((own, gargs), (weekly, args))}
        ok(st["gap"].word in (dj.NO_SPACE, dj.UNDER_FLOOR) and not st["gap"].drops
           and st["b"].word == dj.RUNS and st["b"].drops,
           f"space: a gap run without room drops nothing, where a run of the week makes itself room ({st})")
        n.phone.gb = 100.0
        plan = dj.payload_plan(n.schedule, n.dev, gargs, {})
        ok([p.kind for p in plan] == [dj.GAP], f"space: its run is told apart by its kind ({plan})")
    kept = []
    with n.on(at, sent_ahead=lambda key, now=None: {gap: prefix, "matrices/other.cells": {"x"}}, device_key_of=lambda dev: "nb",
              _android_prune_files=lambda serial, keep, dry: kept.append(set(keep)), android_prune=PRUNE):
        dj.android_prune("NB", n.dev, True, n.schedule)
        ok(kept and prefix <= kept[0], f"space: the cleanup at a sitting's end leaves tonight's gap copies ({kept})")
    with n.on(at):
        gone = gf.leftovers(dj, "nb", n.dev)
        ok(gone == [gap], f"space: what an earlier gap run brought is known by its list ({gone})")
        ok(gf.leftovers(dj, "other", n.dev) == [], "space: another phone's lists are not this one's")
        ok(prefix <= dj.evening_spare(n.dev, ({n.a, *gone}, [n.b]), [])[0], "space: its copies are among the first to go in the evening")
        dry = argparse.Namespace(**dict(vars(args), dry_run=True))
        runs = [(dj.Part(n.x, 2.0, "x", dj.EXTRA), 1800, 1200), (weekly, 3600, 3000)]

        def next_file(*a, **k):
            asked.append(([p.cells for p, *_ in a[3]], a[4]))
            return None, {}, [], {}

        for tonight, pending in (([], [n.b]), (runs, [n.b, n.x])):
            asked = []
            with mock.patch.object(dj, "night_runs", lambda *a, **k: tonight[:]), mock.patch.object(dj, "stray_builds", lambda *a: []), \
                    mock.patch.object(dj, "week_files", lambda *a, **k: ([n.a], pending[:])), mock.patch.object(gf, "evening", lambda *a: []), \
                    mock.patch.object(dj, "evening_next", next_file):
                dj.evening_turns(n.schedule, "nb", n.dev, dry, at, at.replace(hour=1, minute=50))
            ok(asked and asked[0][1] == ({n.a, gap}, pending), f"space: the evening step counts gap copies among those done ({asked})")
            ok(asked and all(files == [p.cells for p, *_ in tonight] for files, _ in asked),
               f"space: gap leftovers keep every weekly file once in night_runs order ({asked})")
        rows = [ln.strip() for name in ("e1", "e2") for ln in open(n.cells(name, (f"m/{name}", 1.0))) if f"m/{name}" in ln]
        with mock.patch.object(dj, "rerun_rows_text", lambda schedule, dev, lines: "\n".join(lines)):
            made = [gf.new_list(dj, n.schedule, n.dev, "nb", "2099-01-06", some)[0] for some in (rows, rows[:1], rows, rows[:1])]
        held = [set(gf.rows_of(os.path.join(n.base, p))) for p in made[:2]]
        ok(len(set(made)) == 2 and made[:2] == made[2:] and len(held[0]) == 2 and held[1] < held[0]
           and dj.models_of(made[:1], n.dev) <= dj.models_of(gf.leftovers(dj, "nb", n.dev), n.dev),
           f"space: the night's shorter list leaves the evening's as it is, so what was sent for it stays known ({made}, {held})")
    evening(tmp, at)
    gate = os.path.join(n.base, "results", "raw")
    for name, extra in (("2099-01-05-dashboard-v1-nb-gap-android", {"gap": {"rows": []}}), ("2099-01-05-dashboard-v1-nb-a-android", {})):
        os.makedirs(os.path.join(gate, name))
        with open(os.path.join(gate, name, "SESSION.json"), "w") as fh:
            json.dump(dict({"gate_deferred": [{"row": "r"}]}, **extra), fh)
    with mock.patch.object(dj, "ROOT", n.base):
        ok(list(dj.load_session_gate()) == ["results/raw/2099-01-05-dashboard-v1-nb-a-android"],
           "week: a row a gap run set aside never becomes a rerun run of the week")


def case_by_day(tmp):
    """The lists of the phone's hours by day are the week's: a gap run leaves them their place, their files and their room."""
    print("--- the lists by day come first")
    n = jobtest.NightBench(tmp, dj, "gapday")
    at, hour, gap = datetime.datetime(2099, 1, 5, 2), 3600.0, n.cells("gapmodel", ("m/g1", 2.0))
    before, end = at.replace(day=4, hour=21), at.replace(hour=1, minute=50)
    x, b, own = dj.Part(n.x, 2.0, "x", dj.EXTRA), dj.Part(n.b, 3.0, "b", dj.HALF), dj.Part(gap, 0.0, "gap", dj.GAP)
    # x takes the night's first hour, b is too long for the rest of it and runs by day
    runs, windows = [(x, hour), (b, 5.5 * hour), (own, 0.0)], [(at.replace(hour=9), at.replace(hour=20), 600, False)]
    longer = [(p, s, s) for p, s in runs]       # a run of the night with one more figure (night_runs) is taken as well
    ok([[p.tag for p in dj.day_plan(some, night, windows)] for some in (runs, longer) for night in ([x, own], [x])] == [["b"]] * 4
       and [p.tag for p in dj.night_plan(longer, n.dev, at)] == ["x", "gap"],
       "by day: a gap run is no run of the day, also when the night has no place for it")
    n.stage(n.anchors, n.a, n.b, n.x)

    def room(free):
        n.phone.gb = sum(f[0] for f in n.phone.files.values()) / 1e9 + free

    def ask(free, by_day, done=()):
        room(free)
        with n.on(before):
            send, words, *_ = dj.evening_next(n.schedule, "nb", n.dev, runs, (list(done), [n.b, n.x]), dj.NightBuilds(True, None),
                                              dj.PhoneNow(n.dev), at, end, by_day=by_day)
            return send and send.part.tag, words.get("gap", ""), set(send.drops) if send else set()
    # x and b have their files and add 1 GB each, the gap run brings 2 GB and its cache may take as much
    got = [ask(free, by_day)[:2] for free, by_day in ((5.2, ()), (5.2, windows), (6.2, windows))]
    ok([tag for tag, _ in got] == ["gap", None, "gap"] and "too little" in got[1][1],
       f"by day: in the evening a gap run gets only the room the next day's list leaves ({got})")
    tag, _, drops = ask(2.5, windows, done=[n.a])
    with n.on(before):
        mine, theirs = dj.models_of([n.a], n.dev), dj.models_of([n.b, n.x], n.dev)
    ok(tag == "gap" and drops and all(dj.of_models(d, mine) and not dj.of_models(d, theirs) for d in drops),
       f"by day: the copies that go for it are of lists the week is done with, not the day's ({tag}, {drops})")
    # the gap run's copy is there and another program has filled the phone since: x of the same night needs 1 GB, b by day 1 more
    n.stage(gap)
    with n.on(before):
        brought = dj.models_of([gap], n.dev)
    gave = [ask(room_left, windows, done=[gap])[::2] for room_left in (0.5, 1.5)]
    ok([tag for tag, _ in gave] == ["x", "b"] and all(drops and all(dj.of_models(d, brought) for d in drops) for _, drops in gave),
       f"by day: a run of the week in the same night takes the room of a copy sent for a gap run, and so does a list of the day ({gave})")
    asked = []

    def next_file(*a, by_day=(), **k):
        asked.append((bool(by_day), [p.tag for p, *_ in a[3]], gap in a[4][0]))
        return None, {}, [x], {}

    def nights(schedule, key, dev, args, start, builds, can=None):
        builds.dev = dev        # as the real one notes it
        return longer[:2]
    with n.on(before), mock.patch.object(dj, "night_runs", nights), mock.patch.object(dj, "stray_builds", lambda *a: []), \
            mock.patch.object(dj, "week_files", lambda *a, **k: ([n.a], [n.b])), mock.patch.object(dj, "day_windows", lambda *a: windows), \
            mock.patch.object(gf, "evening", lambda *a: a[7]([own]) and [own]), mock.patch.object(dj, "evening_next", next_file):
        dj.evening_turns(n.schedule, "nb", n.dev, argparse.Namespace(suffix=None, dry_run=True), at, end)
    ok([(day, tags) for day, tags, _ in asked] == [(False, ["x", "b"]), (True, ["x", "b"]), (True, ["x", "b", "gap"]), (True, ["x", "b", "gap"])],
       f"by day: the evening asks for the night, then for the day, then for gap runs beside both ({asked})")
    ok(asked[-1][2], f"by day: from then on the gap run's copies are among the first to go for the week ({asked})")
    # the night: the gap run's file is there and it adds 2 GB; b adds 1 by day
    one = gf.Class(gf.Cell(0, "nb", "android", "a", "m/x", "short-chat", "", "f", "m", gf.OPEN), gf.GAP, "x")
    args = argparse.Namespace(suffix=None, dry_run=False, cells=None, part=None, one_part=True, skip_tonight=set(), week_left=None,
                              part_entry=None, rerun_files={}, started_at=at, release_by=None)
    gargs = argparse.Namespace(**dict(vars(args), cells=gap, gap={"rows": [], "cells": [], "launches": {}, "env": {}}))
    book, told = argparse.Namespace(dj=dj, schedule=n.schedule, classes=lambda: [one], known={}), []
    for free, by_day, there in ((2.2, (), True), (2.2, windows, True), (3.2, windows, True), (2.2, windows, False)):
        n.phone.files.clear()
        n.stage(n.anchors, n.x, gap, *([n.b] if there else []))
        room(free)
        with n.on(at), mock.patch.object(gf, "Book", lambda *a, **k: book), mock.patch.object(gf, "week_waits", lambda *a: ""), \
                mock.patch.object(gf, "stays_behind", lambda job: ""), mock.patch.object(dj, "day_windows", lambda *a: by_day), \
                mock.patch.object(gf, "week_look", lambda *a: (args, [b])), mock.patch.object(gf, "run_seconds", lambda *a: [(60.0, hour)] * len(a[4])), \
                mock.patch.object(gf, "gap_args", lambda *a, **k: gargs), \
                mock.patch.object(gf, "sittings", lambda *a: told.append(a[6]([gap], 0, [one])) or ([], {})):
            gf.fill(dj, n.schedule, "nb", n.dev, args)
    ok([not w for w in told] == [True, False, True, True] and told[1].endswith(" GB too little beside what b of the week takes by day"),
       f"by day: at night a gap run leaves the room of the day's list, and of none that cannot run by day ({told})")


PRUNE = dj.android_prune


def evening(tmp, at):
    """The next file the evening step sends with a gap run behind the week's runs."""
    n = jobtest.NightBench(tmp, dj, "gapevening")
    gap = n.cells("gapmodel", ("m/g1", 2.0))
    start, own, x = at.replace(hour=2), dj.Part(gap, 0.0, "gap", dj.GAP), dj.Part(n.x, 2.0, "x", dj.EXTRA)

    def ask(free, week, *runs):
        n.phone.gb = sum(f[0] for f in n.phone.files.values()) / 1e9 + free
        with n.on(at.replace(day=4, hour=21)):
            send, words, plan, stuck = dj.evening_next(n.schedule, "nb", n.dev, list(runs), week, dj.NightBuilds(True, None),
                                                       dj.PhoneNow(n.dev), start, at.replace(hour=1, minute=50))
            return send and (send.part.tag, sorted(send.drops)), words, [p.tag for p in plan], stuck, dj.models_of([n.a], n.dev), \
                dj.models_of([n.b], n.dev)
    n.stage(n.anchors, n.a, n.b, n.x)
    got, words, plan, stuck, a, b = ask(2.0, ([n.a], [n.b, n.x]), (x, 3600.0), (own, 0.0))
    ok(got and got[0] == "gap" and got[1] and dj.of_models(got[1][0], a) and plan == ["x", "gap"],
       f"evening: a gap run gets the room of a copy the week is done with ({got})")
    got, words, plan, stuck, a, b = ask(3.2, ([], [n.b, n.x]), (x, 3600.0), (own, 0.0))
    ok(got is None and plan == ["x"] and "too little" in words["gap"],
       f"evening: never of a copy a later run of the week needs ({got}, {words})")
    big = n.cells("gapbig", ("m/g2", 20.0))
    asked = [ask(1.0, ([n.a], [n.b, n.x]), (x, 3600.0), (dj.Part(big, 0.0, "gap", kind), 0.0))[::3] for kind in (dj.GAP, dj.EXTRA)]
    ok([(got, len(stuck)) for got, stuck in asked] == [(None, 0), (None, 1)],
       f"evening: no line says that a gap run lacks room, as one does for a run of the week that never fits ({asked})")
    got, words, *_ = ask(3.2, ([], [n.b, n.x]), (x, 3600.0), (dj.Part(gap, 0.0, "y", dj.EXTRA), 0.0))
    ok(got and got[0] == "y" and got[1], f"evening: a run of the week in its place would take that room ({got}, {words})")
    b, hour = dj.Part(n.b, 3.0, "b", dj.HALF), 3600.0
    with n.on(at):
        plan = [p.tag for p in dj.night_plan([(b, 4 * hour), (x, 3 * hour), (dj.Part(n.a, 8.0, "a", dj.HALF), hour), (own, 0.0)],
                                             n.dev, start)]
        ok(plan == ["b", "a", "gap"], f"evening: a run of the week too long for the hours left gives them to a shorter one after it, as the "
           f"firing does; gap runs come behind both ({plan})")
        ok(gf.list_gb(dj, dict(n.dev, split=[{"cells": n.a, "min_free_gb": 50}]), n.a) == dj.files_footprint(n.a, n.dev) < 50
           and gf.list_gb(dj, n.dev, n.a) == 8, "plan: a weekly list takes its figure or the size of its files, whichever is smaller")
        # anchors 0.4 GB; b 2 GB, 3 with its caches by its figure; x 1 GB, 2 by its figure; z 1 GB, 4 with its caches
        dev = dict(n.dev, extra_cells=[*n.dev["extra_cells"], {"cells": n.whole, "min_free_gb": 9.5}])
        book = argparse.Namespace(dj=dj, schedule=n.schedule, space={}, free={}, phone=False)
        need = [round(gf.need_gb(book, "nb", dev, f), 1) for f in ([n.b], [n.x], [n.b, n.x], [n.whole], [n.b, n.whole])]
        ok(need == [3.4, 2.4, 5.4, 10.4, 11.4],
           f"plan: a night's runs need their files once, and each its caches or a push's free space, whichever is more ({need})")
        # y is 1 GB, 2 with its cache, and a newer release beside it caches 1 GB more, which leaves the phone when the run ends
        y = n.cells("gapnew", ("m/y1", 1.0))
        with open(y, encoding="utf-8") as fh:
            row = fh.read()
        with open(y, "a", encoding="utf-8") as fh:
            fh.write(row.rstrip("\n") + " engine-build=v9.9.9 beside=v9.9.9\n")
        need = [round(gf.need_gb(book, "nb", dev, f), 1) for f in ([y], [n.x, y], [y, n.x])]
        ok(need == [3.4, 5.4, 4.4], f"plan: a newer release's caches count for their own run, not for those after it ({need})")
        shelf, got = object.__new__(gf.Shelf), []
        shelf.book, shelf.key, shelf.dev = book, "nb", dev
        for shelf.room in (3.3, 5.3, 5.5, None):
            got.append(getattr(shelf.short([b, x]), "tag", None))
        ok(got == ["b", "x", None, None], f"plan: the first run of a night without room ({got})")
        got = []
        for book.free in ({"nb": 3.3}, {"nb": 3.5}, {"nb": 99.0}):
            got.append(n.b in gf.no_room(book, "nb", n.dev))
        ok(got == [True, False, False], f"plan: a run that never fits on the phone, not one that just does ({got})")
        # with the anchors a takes 8.4 GB, b 3 more, x 2 more: each fits alone, a and b do not fit in one night
        runs, got = [dj.Part(n.a, 8.0, "a", dj.HALF), b, x], []
        book.known = {"rows": [], "session_cells": {}, "session_gate": {}}
        for book.free in ({"nb": 10.5}, {"nb": 99.0}):
            with mock.patch.object(gf, "week_look", lambda *a: (None, runs)), mock.patch.object(gf, "retakes_left", lambda *a: (None, "")), \
                    mock.patch.object(gf, "run_seconds", lambda *a: [(60.0, hour)] * len(a[4])), \
                    mock.patch.object(gf, "spoken_for", lambda *a, **k: {}):
                nights, _ = gf.forecast(book, "nb", n.dev, argparse.Namespace(), [], at.replace(day=4, hour=12), nights=1, least=1)
            got.append([tag for tag, *_ in nights[0].week])
        ok(got == [["a", "x"], ["a", "b", "x"]], f"plan: a run without room beside those before it gives its hours to the next ({got})")
        gates, runs = [], {0: [dj.Part(y, 0.0, "y", dj.EXTRA), x]}
        with mock.patch.object(gf, "week_look", lambda *a: (gates.append(dict(a[5]["session_gate"])), (None, runs.get(len(gates) - 1, [])))[1]), \
                mock.patch.object(gf, "retakes_left", lambda *a: (None, "")), mock.patch.object(gf, "spoken_for", lambda *a, **k: {}), \
                mock.patch.object(gf, "run_seconds", lambda *a: [(60.0, hour)] * len(a[4])):
            gf.forecast(book, "nb", n.dev, argparse.Namespace(), [], at.replace(day=4, hour=12), nights=2, least=2)
        got = [[g["releases"] for g in gate.values()] for gate in gates]
        ok(got == [[], [["v9.9.9"], []]] and book.known["session_gate"] == {},
           f"plan: in the nights after it a list has the numbers of the newer releases it has lines of ({got})")
        # x and y need 5.4 GB with the newer release's cache, 4.4 without; y and x 4.4, as the cache has left the phone before x
        got = []
        for gb, some in ((4.5, [x, runs[0][0]]), (4.5, [runs[0][0], x]), (4.3, [x, runs[0][0]])):
            gates, book.free = [], {"nb": gb}
            with mock.patch.object(gf, "week_look", lambda *a: (gates.append(dict(a[5]["session_gate"])), (None, some if len(gates) == 1 else []))[1]), \
                    mock.patch.object(gf, "retakes_left", lambda *a: (None, "")), mock.patch.object(gf, "spoken_for", lambda *a, **k: {}), \
                    mock.patch.object(gf, "run_seconds", lambda *a: [(60.0, hour)] * len(a[4])):
                nights, _ = gf.forecast(book, "nb", n.dev, argparse.Namespace(), [], at.replace(day=4, hour=12), nights=2, least=2)
            got.append(([tag for tag, *_ in nights[0].week], [g["releases"] for g in gates[1].values()]))
        ok(got == [(["x", "y"], [[], []]), (["y", "x"], [["v9.9.9"], []]), (["x"], [[]])],
           f"plan: a list without room for a newer release's cache runs without its lines, and has no numbers of it ({got})")
        with_y, got = dict(n.dev, extra_cells=[*n.dev["extra_cells"], {"cells": y, "tag": "y"}]), []
        for book.free in ({"nb": 2.3}, {"nb": 2.5}):
            got.append(y in gf.no_room(book, "nb", with_y))
        ok(got == [True, False], f"plan: a list that fits without a newer release's lines has room on the phone ({got})")
        book.free = {"nb": 99.0}
        # the evening has no time for b behind x and sends it nothing; the night comes to it at 07:06, past the no-send window, or at 06:56
        got = []
        for first, then in ((5 * hour + 300, 49 * 60), (5 * hour - 300, 59 * 60)):
            took = {n.x: first, n.b: then}
            with mock.patch.object(gf, "week_look", lambda *a: (None, [x, b])), mock.patch.object(gf, "retakes_left", lambda *a: (None, "")), \
                    mock.patch.object(gf, "spoken_for", lambda *a, **k: {}), \
                    mock.patch.object(gf, "run_seconds", lambda *a: [(60.0, took[p.cells]) for p in a[4]]):
                nights, _ = gf.forecast(book, "nb", n.dev, argparse.Namespace(), [], at.replace(day=4, hour=12), nights=1, least=1)
            got.append([(tag, f"{end:%H:%M}") for tag, _, _, end in nights[0].week])
        ok(got == [[("x", "07:06"), ("b", "07:55")], [("x", "06:56")]],
           f"plan: past the no-send window the night sends a run its files itself, inside it one without them waits ({got})")
        # b's file has 2 GB: on a phone with a limit of 8 MB a second its send takes over four minutes, and b would end too late
        took = {n.x: 5 * hour + 300, n.b: 48 * 60}
        got = []
        for rate in (8e6, None):
            with mock.patch.object(gf, "week_look", lambda *a: (None, [x, b])), mock.patch.object(gf, "retakes_left", lambda *a: (None, "")), \
                    mock.patch.object(gf, "spoken_for", lambda *a, **k: {}), mock.patch.object(dj, "send_rate", lambda key: rate), \
                    mock.patch.object(gf, "run_seconds", lambda *a: [(60.0, took[p.cells]) for p in a[4]]):
                nights, _ = gf.forecast(book, "nb", n.dev, argparse.Namespace(), [], at.replace(day=4, hour=12), nights=1, least=1)
            got.append([(tag, f"{end:%H:%M}") for tag, _, _, end in nights[0].week])
        ok(got == [[("x", "07:06")], [("x", "07:06"), ("b", "07:54")]], f"plan: the time of that send counts, at the pace of the phone ({got})")
        # what it sent stays there: the next night comes to a list with b's file at 06:56, and it runs
        same, asked = n.cells("gapsame", ("m/b1", 2.0)), []
        took = {n.x: 5 * hour + 300, n.b: 49 * 60, y: 5 * hour - 300, same: 59 * 60}
        weeks = [[x, b], [dj.Part(y, 0.0, "y", dj.EXTRA), dj.Part(same, 0.0, "same", dj.EXTRA)]]
        with mock.patch.object(gf, "week_look", lambda *a: (asked.append(1), (None, weeks[len(asked) - 1]))[1]), \
                mock.patch.object(gf, "retakes_left", lambda *a: (None, "")), mock.patch.object(gf, "spoken_for", lambda *a, **k: {}), \
                mock.patch.object(gf, "run_seconds", lambda *a: [(60.0, took[p.cells]) for p in a[4]]):
            nights, _ = gf.forecast(book, "nb", n.dev, argparse.Namespace(), [], at.replace(day=4, hour=12), nights=2, least=2)
        got = [[tag for tag, *_ in night.week] for night in nights]
        ok(got == [["x", "b"], ["y", "same"]], f"plan: a file the night sent is there in the nights after it ({got})")
        shelf, got = object.__new__(gf.Shelf), []
        shelf.dj, shelf.anchors, shelf.sizes = dj, "anchors", {"m0": 1.0, "m1": 2.0, "m2": 4.0, "m3": 3.0}
        shelf.of, shelf.there = {"anchors": {"m0"}, "one": {"m1"}, "two": {"m2"}, "new": {"m3"}}, {"m0", "m1", "m2"}
        for shelf.room, left in ((8.1, ["one", "two"]), (8.1, ["two"]), (5.9, ["one"]), (6.1, ["one"]), (None, ["one", "two"])):
            got.append(shelf.sends("new", left, at.replace(hour=7, minute=1)))
        ok(got == [False, True, False, True, True], f"plan: it does where they have room beside the anchors' and the copies that runs left of the week need ({got})")
        # z has y's file, so it is there; behind y it would end at 07:56, four minutes before the phone goes back, and the job waits up to five
        z = n.cells("gapagain", ("m/y1", 1.0))
        took = {y: 3 * hour, z: 2 * hour + 55 * 60, n.x: 2 * hour}
        with mock.patch.object(gf, "week_look", lambda *a: (None, [dj.Part(f, 0.0, os.path.basename(f)[14:-6], dj.EXTRA) for f in took])),                 mock.patch.object(gf, "retakes_left", lambda *a: (None, "")), mock.patch.object(gf, "spoken_for", lambda *a, **k: {}),                 mock.patch.object(gf, "run_seconds", lambda *a: [(60.0, took[p.cells]) for p in a[4]]):
            nights, _ = gf.forecast(book, "nb", n.dev, argparse.Namespace(), [], at.replace(day=4, hour=12), nights=1, least=1)
        got = [(tag, f"{end:%H:%M}") for tag, _, _, end in nights[0].week]
        ok([tag for tag, _ in got] == ["gapnew", "x"], f"plan: a run behind another one starts only with the five minutes to spare that the job asks for ({got}, back by {nights[0].deadline:%H:%M})")
    lines, left, one = [], [], gf.Class(gf.Cell(0, "nb", "android", "a", "m/x", "short-chat", "", "f", "m", gf.OPEN), gf.GAP, "x")
    with n.on(at, ledger=lines.append), mock.patch.object(gf, "Book", mock.Mock(side_effect=RuntimeError("boom"))):
        got = gf.evening(dj, n.schedule, "nb", n.dev, None, start, [], None, lambda words: None)
    ok(got == [] and len(lines) == 1 and "boom" in lines[0]["reason"] and lines[0]["exit"] == dj.EXIT_CONFIG
       and lines[0]["reason"].endswith("; next: python3 scripts/gap_fill.py plan --device nb"),
       f"evening: a fault of the gap runs ends in one ledger line, and the week has its files ({lines})")
    book = argparse.Namespace(dj=dj, classes=lambda: [one], known={})
    with n.on(at), mock.patch.object(gf, "Book", lambda *a, **k: book), mock.patch.object(gf, "week_look", lambda *a: (None, [])), \
            mock.patch.object(gf, "week_room", lambda *a: None), \
            mock.patch.object(gf, "sittings", lambda *a: left.append(a[5]) or ([], {})):
        gf.evening(dj, n.schedule, "nb", n.dev, None, start, [(dj.Part("r", 0.0, "retake", dj.RETAKE), hour)], None, lambda words: None)
        gf.evening(dj, n.schedule, "nb", n.dev, None, start, [(dj.Part("r", 0.0, "retake", dj.RETAKE), hour), (dj.Part("m", 0.0, "repeat", dj.REPEAT), hour / 2)],
                   None, lambda words: None)
    ok(left == [5 * hour, 4.5 * hour], f"evening: a pending retake's hour is not free, nor what the night's repeat takes ({left})")
    told = []
    name = next(c.prefix for c in dj.part_copies(gap, n.dev))
    for room in (0.5, 99.0):
        with n.on(at), mock.patch.object(gf, "Book", lambda *a, **k: book), mock.patch.object(gf, "week_room", lambda *a: None), \
                mock.patch.object(gf, "week_look", lambda *a: (argparse.Namespace(), [])), \
                mock.patch.object(gf, "spoken_for", lambda *a, **k: {name: ("b", room)}), \
                mock.patch.object(gf, "run_seconds", lambda *a: []), \
                mock.patch.object(gf, "sittings", lambda *a: told.append(a[6]([gap], 0, [one])) or ([], {})):
            gf.evening(dj, n.schedule, "nb", n.dev, None, start, [], lambda made: (None, {made[0].tag: "every copy on the phone"}),
                       lambda words: None)
    ok(told == ["its files come with b of the week", ""],
       f"evening: a file of a later run of the week goes early only with room beside what the runs before it bring ({told})")


def case_monthly(tmp):
    """The lists a device runs once a month are not the gap runs'."""
    print("--- lists that run once a month")
    import compare      # noqa: F401 (its imports have the script too: read before it is replaced here)
    schedule, path = small_week(tmp), os.path.join(tmp, "monthly.cells")
    rows = [r for r in gf.rows_of(ORT).values() if r.cells["platform"] == "android" and not r.cells["anchor"]][:3]
    with open(path, "w") as fh:
        fh.write(rows[0].text + "\n" + rows[1].text + " exclude=too-short\n")
    cells, dev = [page_cell(schedule, "pixel11pro", r) for r in rows], schedule["devices"]["pixel11pro"]
    for owed in (True, False):
        dev["monthly"] = [{"tag": "l", "cells": path, "own_set": path, "expected_hours": 1}]
        stub = argparse.Namespace(due=lambda job, key, d, monday, records, admitted, skip, sessions: d["monthly"] if owed else [])
        with mock.patch.dict(sys.modules, {"long_inputs": stub}), machine(os.path.join(tmp, "monthly"), cells,
                                                                           first=[(f"pixel11pro {rows[0].cells['arm']}", "x")]):
            book, got = look(schedule, os.path.join(tmp, "monthly"))
            said = []
            gf.print_plan(gf.Book(dj, schedule, data=os.path.join(tmp, "monthly"), phone=False, only="pixel11pro"),
                          argparse.Namespace(only=None, release_by=None), datetime.datetime.now(), say=said.append)
            ok(got[0].word == gf.MONTHLY and ("still owed" in got[0].why) is owed
               and [c.cell.index for c in gf.open_runs(book, datetime.date.today())] == [2],
               f"monthly: no gap run takes a row of such a list, owed or not, also when it stands first ({got[0].why})")
            ok(said[0].startswith("open cells of the page: 2 ") and "1 more have a list of their own once a month" in said[0],
               f"monthly: it is not counted as an empty cell ({said[0][:150]})")
            ok(got[1].word == gf.CANNOT and "too-short" in got[1].why, f"monthly: a row the list leaves out keeps its reason ({got[1].why})")
    del dev["monthly"]
    with mock.patch.dict(sys.modules, {"long_inputs": None}), machine(os.path.join(tmp, "monthly"), cells):
        ok(look(schedule, os.path.join(tmp, "monthly"))[1][0].word == gf.GAP, "monthly: without such lists the script is not asked for")


def case_page_day(tmp):
    """A ledger line of the gap runs names the day of the page its cells are from."""
    print("--- the day of the page")
    path, lines, schedule = os.path.join(tmp, "dated.json"), [], {"devices": {"nb": {}}}
    for meta, want in (({"data_as_of": "2026-12-01"}, "page of 2026-12-01: "), ({}, "page of 2026-11-30: "), (None, "")):
        with open(path, "w") as fh:
            json.dump({"cells": [], **({} if meta is None else {"meta": meta})}, fh)
        os.utime(path, (datetime.datetime(2026, 11, 30, 12).timestamp(),) * 2)
        with mock.patch.dict(os.environ, {"BENCH_PAGE_CELLS": path}), mock.patch.object(gf, "fill", lambda *a: (dj.EXIT_OK, "nothing run: x", 0)), \
                mock.patch.object(dj, "ledger", lines.append), contextlib.redirect_stdout(io.StringIO()):
            gf.firing(dj, schedule, argparse.Namespace(only="nb"))
        ok(lines[-1]["reason"] == f"gap: {want}nothing run: x", f"page day: {meta}: {lines[-1]['reason']}")


def case_page_clone(tmp):
    """The page that its own job builds is read as it is published, out of the job's clone."""
    print("--- the page out of a clone")
    origin, clone = os.path.join(tmp, "page-origin"), os.path.join(tmp, "page-clone")
    schedule, key = small_week(tmp), "pixel11pro"
    row = next(r for r in gf.rows_of(ORT).values() if r.cells["platform"] == "android" and not r.cells["anchor"])

    def git(d, *args, day="2026-12-01"):
        subprocess.run(["git", "-c", "user.name=x", "-c", "user.email=x@example.com", "-c", "init.defaultBranch=main", "-C", d, *args], check=True,
                       capture_output=True, env=dict(os.environ, GIT_COMMITTER_DATE=f"{day}T12:00:00Z", GIT_AUTHOR_DATE=f"{day}T12:00:00Z"))

    def published(cells, day):
        write_page(os.path.join(origin, "dist", "cells.json"), cells, (ORT,))
        git(origin, "add", "-A")
        git(origin, "commit", "-q", "-m", "dist", day=day)
    os.makedirs(os.path.join(origin, "dist"))
    git(origin, "init", "-q")
    published([], "2026-12-01")
    git(tmp, "clone", "-q", "--no-checkout", origin, clone)
    d = os.path.join(tmp, "page-of-a-clone")

    def seen():
        with machine(d, []), mock.patch.dict(os.environ, {"BENCH_PAGE_CELLS": clone}):
            return len(look(schedule, d)[1]), gf.page_day(dj)
    ok(seen() == (0, "page of 2026-12-01: "), f"page clone: its cells and its day ({seen()})")
    published([page_cell(schedule, key, row)], "2026-12-03")
    ok(seen() == (0, "page of 2026-12-01: "), "page clone: nothing is fetched here, the page's job does that")
    git(clone, "fetch", "-q", "origin")
    ok(seen() == (1, "page of 2026-12-03: "), f"page clone: the newest page, with a cell that opened since ({seen()})")
    os.makedirs(os.path.join(clone, "dist"))
    write_page(os.path.join(clone, "dist", "cells.json"), [], (ORT,))
    ok(seen()[0] == 1, "page clone: what lies in its folder is not asked")
    git(clone, "update-ref", "-d", gf.PAGE_REF)
    try:
        seen()
        said = ""
    except gf.NoPage as e:
        said = str(e)
    ok("page-clone" in said, f"page clone: a clone without a page is said, no gap run is made ({said})")


def case_daily(tmp):
    """The plan of the coming nights, once a day: begun by the morning check, beside no timing run, and never half a file."""
    print("--- the plan once a day")
    d = os.path.join(tmp, "daily")
    logs, lock, beat = os.path.join(d, "logs"), os.path.join(d, "lock"), os.path.join(d, "beat")
    os.makedirs(logs)
    files = [os.path.join(logs, n) for n in gf.DAILY_FILES]
    work = ("import os, sys, time\n"
            "for i in range(int(sys.argv[1])):\n"
            f"    open({beat!r}, 'a').write('x'); time.sleep(0.02)\n"
            "for f in (sys.argv[3], sys.argv[5]): open(f, 'w').write('new')\nsys.stdout.write('new')\n")
    beats = lambda: os.path.getsize(beat) if os.path.exists(beat) else 0

    def timed(line):
        with open(lock, "w") as fh:
            fh.write(line)

    def run(*command, page="/some/page/cells.json", **limits):
        """-> (exit code, words, what the files hold)."""
        with mock.patch.object(dj, "LOG_DIR", logs), mock.patch.dict(os.environ, {"BENCH_PAGE_CELLS": page, "BENCH_MAC_TIMING_LOCK": lock}), \
                mock.patch.object(gf.adb_throttle.TimingRun, "POLL_S", 0.05), mock.patch.multiple(gf, **{"DAILY_WORK_S": gf.DAILY_WORK_S, **limits}):
            code, words = gf.daily(dj, [sys.executable, *command])
        return code, words, [open(f).read() if os.path.exists(f) else None for f in files]
    ok(run("-c", work, "0", page="off") == (0, "", [None] * 3), "daily: a machine that makes no gap runs makes no plan and says nothing")
    code, words, made = run("-c", work, "1")
    ok(code == 0 and words.startswith("made in ") and made == ["new"] * 3, f"daily: its files are made ({words})")
    for f in files:
        with open(f, "w") as fh:
            fh.write("old")
    code, words, made = run("-c", "import sys; print('a line', file=sys.stderr); sys.exit('gap_fill: no page')")
    ok((code, made) == (1, ["old"] * 3) and words == "not made: exit 1: gap_fill: no page", f"daily: a plan that failed leaves the old one and says why ({words})")
    code, words, made = run("-c", work, "2000", DAILY_WORK_S=0.5)
    n = beats()
    time.sleep(0.3)
    ok((code, made) == (1, ["old"] * 3) and "not over after" in words and beats() == n, f"daily: one that takes too long is ended ({words})")
    # a timing run of this computer: nothing begins beside it, and what runs stands still while it lasts
    os.remove(beat)
    timed(f"timing pid {os.getpid()}")
    seen, got = {}, []
    t = threading.Thread(target=lambda: got.append(run("-c", work, "60")))
    t.start()
    time.sleep(0.6)
    seen["before"] = beats()
    timed("")
    while beats() < 5 and t.is_alive():
        time.sleep(0.01)
    timed(f"timing pid {os.getpid()}")
    time.sleep(0.5)
    seen["still"] = beats()
    time.sleep(0.6)
    seen["still later"] = beats()
    timed("")
    t.join(60)
    ok(seen["before"] == 0 and 5 <= seen["still"] == seen["still later"] < 60 and beats() == 60 and got[0][0] == 0 and got[0][2] == ["new"] * 3,
       f"daily: it waits for a timing run, stands still beside one and goes on after it ({seen}, {got})")
    # The first plan waits after writing, so the two starts cannot miss each other.
    opened, release, finished = (os.path.join(d, name) for name in ("opened", "release", "finished"))
    first = ("import os, sys, time\n"
             "sys.stdout.write('first half '); sys.stdout.flush()\n"
             f"open({opened!r}, 'w').close()\n"
             f"while not os.path.exists({release!r}): time.sleep(0.01)\n"
             "for f in (sys.argv[2], sys.argv[4]): open(f, 'w').write('first plan')\n"
             "sys.stdout.write('second half'); sys.stdout.flush()\n"
             f"open({finished!r}, 'w').close()\n")
    second = "print('a different plan')"
    code = (f"import sys\nsys.path.insert(0, {os.path.join(ROOT, 'scripts')!r})\n"
            f"import dashboard_job as dj, gap_fill as gf\ndj.LOG_DIR = {logs!r}\n"
            "gf.adb_throttle.TimingRun.POLL_S = 0.05\n"
            "rc, words = gf.daily(dj, [sys.executable, '-c', sys.argv[1]])\nprint(words)\nsys.exit(rc)\n")
    env = dict(os.environ, BENCH_PAGE_CELLS=os.path.join(d, "cells.json"), BENCH_MAC_TIMING_LOCK=lock)

    def await_file(path):
        end = time.monotonic() + 120
        while not os.path.exists(path) and time.monotonic() < end:
            time.sleep(0.01)
        assert os.path.exists(path), f"the plan did not write {os.path.basename(path)}"

    def start(body):
        return subprocess.Popen([sys.executable, "-c", code, body], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)

    with start(first) as one:
        try:
            await_file(opened)
            two = subprocess.run([sys.executable, "-c", code, second], capture_output=True, text=True, env=env, timeout=120)
        finally:
            open(release, "w").close()
        stdout, stderr = one.communicate(timeout=120)
    made = [open(f).read() for f in files]
    ok((one.returncode, two.returncode, made) == (0, 0, ["first plan", "first plan", "first half second half"])
       and two.stdout.strip() == "not made: another start is making it",
       f"daily: one at a time ({one.returncode}, {two.returncode}, {made}, {stdout.strip()}, {two.stdout.strip()}, {stderr.strip()})")
    # The plan holds the turn even after the process that started it ends.
    for path in (opened, release, finished):
        os.remove(path)
    with start(first) as one:
        try:
            await_file(opened)
            one.kill()
            one.wait()
            two = subprocess.run([sys.executable, "-c", code, second], capture_output=True, text=True, env=env, timeout=120)
            ok(two.returncode == 0 and two.stdout.strip() == "not made: another start is making it",
               f"daily: the running plan keeps its turn after its starter ends ({two.returncode}, {two.stdout.strip()})")
        finally:
            open(release, "w").close()
    await_file(finished)
    # killed while the plan stands still: the plan goes with it, also after a start with nohup, which leaves SIGHUP ignored
    os.remove(beat)
    body = f"import os\nopen({beat + '.pid'!r}, 'w').write(str(os.getpid()))\n" + work
    parent = subprocess.Popen([sys.executable, "-c", f"import signal, sys\nsignal.signal(signal.SIGHUP, signal.SIG_IGN)\n"
                               f"sys.path.insert(0, {os.path.join(ROOT, 'scripts')!r})\n"
                               f"import dashboard_job as dj, gap_fill as gf\ndj.LOG_DIR = {logs!r}\n"
                               f"gf.daily(dj, [sys.executable, '-c', {body!r}, '3000'])\n"], start_new_session=True,
                              env=dict(os.environ, BENCH_PAGE_CELLS="/some/page/cells.json", BENCH_MAC_TIMING_LOCK=lock))
    end = time.monotonic() + 60
    while beats() < 5 and time.monotonic() < end:
        time.sleep(0.05)
    timed(f"timing pid {os.getpid()}")
    n = -1
    while beats() != n and time.monotonic() < end:      # until it stands still
        n = beats()
        time.sleep(0.5)
    parent.kill()
    parent.wait()
    pid, gone = int(open(beat + ".pid").read()), False
    while not gone and time.monotonic() < end:
        try:
            os.kill(pid, 0)
            time.sleep(0.1)
        except ProcessLookupError:
            gone = True
    if not gone:
        os.kill(pid, 9)
    ok(gone and 5 <= n < 3000, f"daily: ended while the plan stands still, it leaves no plan behind ({n})")
    code, words, _ = run("-c", work, "1", DAILY_WAIT_S=0.3)
    ok(code == 1 and "a timing run used this computer" in words, f"daily: no free moment all day is said ({words})")
    ok(sorted(os.listdir(logs)) == sorted([*gf.DAILY_FILES, gf.DAILY_LOCK]), f"daily: nothing else is left in the logs ({sorted(os.listdir(logs))})")
    # the morning check starts it, whatever came of the check; somebody's look with options does not
    top = os.path.join(d, "checkout")
    os.makedirs(os.path.join(top, "scripts"))
    os.makedirs(os.path.join(top, "logs", "dashboard-job"))
    shutil.copy(os.path.join(ROOT, "scripts", "night_report_guard.py"), os.path.join(top, "scripts"))
    began = os.path.join(top, "began")
    for name, text in (("night_report.py", "raise SystemExit(0 if len(__import__('sys').argv) > 1 else 3)\n"),
                       ("gap_fill.py", f"import sys\nopen({began!r}, 'a').write(' '.join(sys.argv[1:]) + '\\n')\n")):
        with open(os.path.join(top, "scripts", name), "w") as fh:
            fh.write(text)
    codes = [subprocess.run([sys.executable, os.path.join(top, "scripts", "night_report_guard.py"), *argv], capture_output=True, stdin=subprocess.DEVNULL).returncode
             for argv in (["--print-only"], [])]
    end = time.monotonic() + 120
    while not os.path.exists(began) and time.monotonic() < end:
        time.sleep(0.05)
    time.sleep(0.2)
    ok(codes == [0, 3] and os.path.exists(began) and open(began).read() == "daily\n", f"daily: the morning check starts it once, and its own exit code stands ({codes})")


def case_changed_week(tmp):
    """The nights ahead are planned with the week each of them has: a change for some days (schedule.json, for_now) and the
    standing week after it."""
    print("--- a week that is changed for some days")
    schedule, key, path = small_week(tmp), "pixel11pro", os.path.join(tmp, "some-days.cells")
    row = next(r for r in gf.rows_of(ORT).values() if r.cells["platform"] == "android" and not r.cells["anchor"])
    with open(path, "w") as fh:
        fh.write(row.text + "\n")
    noon = datetime.datetime.combine(datetime.date.today(), datetime.time(12))
    until = noon + datetime.timedelta(days=3)
    # one half of the set stays before the list: they fit into the first night together
    schedule["for_now"] = {"until": f"{until:%Y-%m-%dT%H:%M}", "devices": {key: {"set": ["b1"], "first": [
        {"cells": path, "tag": "some-days", "expected_hours": 1, "timeout_hours": 2}]}}}
    d = os.path.join(tmp, "changed-week")
    with machine(d, [page_cell(schedule, key, row)]):
        book, got = look(schedule, d)
        nights, _ = gf.forecast(book, key, schedule["devices"][key], argparse.Namespace(only=None, release_by=None), list(got.values()),
                                noon, least=7)
    ran = [n.start for n in nights if any(f == path for _, f, _, _ in n.week)]
    ok(ran and max(ran) < until <= nights[-1].start, f"changed week: its list is in the nights before {until:%m-%d %H:%M} alone ({ran})")
    ok(not any(n.gaps for n in nights) and got[0].night == ran[0],
       f"changed week: a cell its list has is the week's, not a gap run's ({[n.gaps for n in nights]}, {got[0].night})")
    ok(book.schedule is schedule, "changed week: the look goes on with the schedule it was given")
    # the firing gives the hours a long list does not fit into to a shorter one after it, when its files are there
    # (late_parts); the plan ahead too. Here the phone has every file
    home = os.path.join(tmp, "past")
    os.makedirs(home)
    plain, hours = small_week(home), {"t": 4.0, "a": 5.0, "b1": 1.0}
    with machine(os.path.join(home, "page"), [page_cell(plain, key, row)]), mock.patch.object(gf.Shelf, "models", lambda self, f: set()), \
            mock.patch.object(gf, "run_seconds", lambda book, k, dev, largs, runs, need="": [(600.0, 3600 * hours.get(p.tag, 5.0)) for p in runs]):
        book, got = look(plain, os.path.join(home, "page"))
        nights = gf.forecast(book, key, plain["devices"][key], argparse.Namespace(only=None, release_by=None), list(got.values()),
                             datetime.datetime.combine(datetime.date.today(), datetime.time(12)), least=2)[0]
    ok([[tag for tag, *_ in n.week] for n in nights[:2]] == [["t", "b1"], ["a"]],
       f"plan: a list too long for the rest of a night holds up no shorter one after it ({[[w[0] for w in n.week] for n in nights[:2]]})")

    # Sunday has time for one set of extra rows, then for neither. The first list has had two turns to the second list's one.
    halves = [os.path.join(home, f"dashboard-text-v1-android-{tag}.cells") for tag in ("t", "a")]
    for n, f in enumerate(halves):
        line = f"android llama.cpp m/{n} short-chat file=f.gguf cooldown=120"
        with open(f, "w") as fh:
            fh.write(f"{line}\n{line} engine-build=b99999 beside=b99999\n")
    dev = plain["devices"][key]
    page = page_cell(plain, key, row)
    with machine(os.path.join(home, "turns"), [page]), mock.patch.object(gf.Shelf, "models", lambda self, f: set()):
        book, _ = look(plain, os.path.join(home, "turns"))
        for day, f in enumerate((halves[0], halves[0], halves[1]), 1):
            past = summary_row(plain, key, page, f"2099-01-0{day}-dashboard-v1-pixel11pro-half")
            book.known["rows"].append(past)
            book.known["admitted"][past["campaign"]] = True
            book.known["session_cells"][past["campaign"]] = f
            book.known["session_gate"][past["campaign"]] = {"releases": ["b99999"]}
        for hours, turns in ((1.4, ["b99999"]), (1.6, [])):
            book.took.clear()
            dev.update(split=[{"cells": f, "min_free_gb": 0, "expected_hours": hours} for f in halves], extra_cells=[])
            with mock.patch.object(gf, "week_look", wraps=gf.week_look) as ask:
                nights, _ = gf.forecast(book, key, dev, argparse.Namespace(only=None, release_by=None), [], datetime.datetime(2099, 1, 10, 12), least=1)
            known = ask.call_args.args[5]
            got = {f: known["session_gate"][c]["releases"] for c, f in known["session_cells"].items() if c not in book.known["session_cells"]}
            ran = {f: (end - begin).total_seconds() for _, f, begin, end in nights[0].week}
            ok(got == {halves[0]: [], halves[1]: turns} and (ran[halves[0]] < ran[halves[1]]) == bool(turns),
               f"the forecast gives only the list with fewer turns the extra time when it fits ({hours}, {got}, {ran})")

        # A self-pair gives no release a turn, even with other lists in rotation.
        with open(halves[0], "a") as fh:
            fh.write("# only for the spread: both rows run one version\n")
        book.took.clear()
        dev.update(split=[{"cells": f, "min_free_gb": 0, "expected_hours": 0.3} for f in halves])
        with mock.patch.object(gf, "week_look", wraps=gf.week_look) as ask:
            start = datetime.datetime.fromisoformat(past["timestamp"][:10]) + datetime.timedelta(days=7, hours=12)
            gf.forecast(book, key, dev, argparse.Namespace(only=None, release_by=None), [], start, least=1)
        known = ask.call_args.args[5]
        got = {f: known["session_gate"][c]["releases"] for c, f in known["session_cells"].items() if c not in book.known["session_cells"]}
        ok(got == {halves[0]: [], halves[1]: ["b99999"]}, f"only the real comparison gets a release turn ({got})")


def case_sittings(tmp):
    """Which cells one night's sittings take."""
    print("--- a night's cells")
    first = [gf.Row("m.cells", i, f"android llama.cpp m/{i} short-chat file=f.gguf", {"opts": {}, "job": i}) for i in range(6)]
    book = argparse.Namespace(job_of=lambda c: (c["job"], 4))

    def cls(i, minutes, task="short-chat", arm="llama.cpp", failed=False, rank=9):
        c = gf.Class(gf.Cell(i, "nb", "android", arm, f"m/{i}", task, "", "f", "m", gf.OPEN), gf.GAP, "x", first[i],
                     {"2099-01-01": "x"} if failed else {})
        c.seconds, c.rank = minutes * 60, rank
        return c

    def night(cells, left_min, fits=lambda lists, n, items: ""):
        with mock.patch.object(gf, "list_seconds", lambda b, k, d, a, items: (600 + sum(c.seconds for c in items), "p" + "-".join(
                str(c.cell.index) for c in items))):
            out, words = gf.sittings(book, "nb", {}, None, cells, left_min * 60, fits)
        return [[c.cell.index for c in s] for s in out], {c.index: w for c, w in words.items()}
    a, b, c = cls(0, 30), cls(1, 10), cls(2, 20)
    got = night([a, b, c], 45)
    ok(got == ([[1, 2]], {0: "no time left tonight"}), f"night: the shortest first, as many as fit ({got})")
    got = night([a, b, c], 90, lambda lists, n, items: "no room" if items[-1] is b else "")
    ok(got == ([[2, 0]], {1: "no room"}), f"night: a cell without room gives its time to the next ({got})")
    first[0].cells["job"] = 1       # 0 and 1 are one model
    got = night([a, b, c], 45), night([a, b, c], 55), night([a, b, c], 90)
    ok([g[0] for g in got] == [[[2]], [[1, 0]], [[1, 0, 2]]] and got[0][1] == {0: "no time left tonight", 1: "no time left tonight"},
       f"night: the open cells of one model together or none of them ({got})")
    first[0].cells["job"] = 0
    got = night([cls(0, 30, rank=0), b, c], 45)
    ok(got[0] == [[0]], f"night: a cell of the front list before the shortest ({got})")
    lost = cls(1, 10, rank=0)
    lost.tried = True
    got = night([cls(1, 10, failed=True, rank=0), a, c], 35), night([lost, a, c], 35), night([cls(1, 10, failed=True), a, c], 120)
    ok([g[0] for g in got] == [[[2]], [[2]], [[2, 0], [1]]], f"night: a cell that was tried without a number leaves the time to the others first ({got})")
    got = night([cls(0, 5, failed=True), b, cls(3, 15, "long-context-2048-gen256"),
                 cls(4, 15, gf.TEXT_TASK, "llama.cpp-gpu"), cls(5, 1, gf.TEXT_TASK, "llama.cpp")], 300)
    ok(sorted(got[0]) == [[0], [3], [4], [5, 1]], f"night: a failed cell, a 2K row and a hot row each apart ({got})")
    env = gf.KINDS[cls(4, 15, gf.TEXT_TASK, "llama.cpp-gpu").kind]
    ok(env["BENCH_BATTERY_STOP_C"] == "38.0" and gf.KINDS["2k"] == {"ROUNDS": "3"}, f"night: what each kind tells the runner ({gf.KINDS})")
    path, got = os.path.join(tmp, "rests.cells"), []
    for cooldown in ("", " cooldown=300"):
        with open(path, "w") as fh:
            fh.write("android llama.cpp m/z short-chat anchor=1 runs=3 file=z.gguf\n" + "".join(
                f"android llama.cpp m/{i} short-chat file=f.gguf{more}\n" for i, more in enumerate(("", cooldown, ""))))
        got.append(gf.longer_rests(dj, path))
    ok(got == [0, 3 * 180], f"night: the longer rests after a large model are in a run's length, one a round here ({got})")
    seconds = []
    stub = argparse.Namespace(planned_sitting=lambda *a, **k: None, first_need=lambda s, p: (60.0, 600.0))
    book = argparse.Namespace(dj=stub, schedule=None, trial=lambda dev, rows: "p", rows=lambda items: [],
                              lengths=argparse.Namespace(history={}, row=None))
    for c in (cls(0, 1), cls(3, 15, "long-context-2048-gen256")):
        with mock.patch.object(gf, "longer_rests", lambda job, p: 180), mock.patch.object(
                gf, "gap_args", lambda *a, **k: argparse.Namespace(gap={})):
            seconds.append(gf.list_seconds(book, "nb", {}, None, [c])[0] - gf.hold_eta.GATE_RESERVE_S)
    ok(seconds == [840.0, 660.0], f"night: a run is as long as its launches with these rests; the runner's rounds have their own ({seconds})")
    gap_across_midnight(tmp, b)


def gap_across_midnight(tmp, item):
    start = datetime.datetime(2027, 1, 5, 23, 59, 59)
    now = start
    day = start.date().isoformat()
    next_day = (start + datetime.timedelta(seconds=1)).date().isoformat()
    key, dev = "phone", {"platform": "android", "display": "Phone", "serial": "FAKE"}
    for occupied in (f"{day}-dashboard-v1-{key}-gap", f"{next_day}-dashboard-v1-{key}-gap2"):
        os.makedirs(os.path.join(tmp, dj.campaign_rel(occupied, "android")))

    class Date(datetime.date):
        @classmethod
        def today(cls):
            return now.date()

    def list_text(*_):
        nonlocal now
        now = start + datetime.timedelta(seconds=2)
        return item.row.text + "\n"

    lines = []

    def log(line):
        lines.append(line)
        if "campaign base" in line:
            raise dj.NoRoom("stop at the campaign name")

    args = argparse.Namespace(dry_run=True, cells=None, suffix=None)
    row = item.row._replace(cells={"task": "short-chat", "platform": "android", "arm": "llama.cpp", "runtime": "llama.cpp"})
    book = argparse.Namespace(dj=dj, schedule={}, rows=lambda _: [row])
    book.lengths = argparse.Namespace(row=lambda *_: (None, None, {}))
    with mock.patch.object(dj.datetime, "date", Date), mock.patch.object(gf, "list_text", list_text), \
            mock.patch.multiple(dj, ROOT=tmp, LOG_DIR=os.path.join(tmp, "logs"), open_log=mock.Mock(), log=log,
                                device_lock=mock.Mock(return_value=None), _unlock=mock.Mock(),
                                ledger=mock.Mock(), leave_post=mock.Mock(), after_phone=mock.Mock(),
                                sitting_part=mock.Mock(return_value=(None, "")), sitting_left=mock.Mock(return_value=[]),
                                week_reruns=mock.Mock(return_value={}), phone_gate_env=mock.Mock(return_value={})):
        gf.sit(book, key, dev, args, [item], start)
    name = f"{day}-dashboard-v1-{key}-gap2"
    ok(os.path.isfile(os.path.join(tmp, "logs", f"gap-{day}-{key}.2.cells"))
       and any(f"campaign base {name} " in line for line in lines),
       f"a gap sitting across midnight takes {name}: {' | '.join(lines)}")


def case_battery(tmp):
    """The Android runner's battery stop."""
    print("--- the battery stop")
    sys.path.insert(0, os.path.join(ROOT, "android", "bench"))
    import run_campaign as rc
    cell = {"runtime": "llama.cpp", "model_id": "m/x", "task": gf.TEXT_TASK, "opts": {"backend": "gpu", "file": "f", "engine-build": "b1"}}
    d = os.path.join(tmp, "battery")
    os.makedirs(d)
    clock = {"t": 1000.0}

    def world(temps, stop=38.0, rise=4.1, deadline=float("inf")):
        temps = iter(temps)
        stack = contextlib.ExitStack()
        stack.enter_context(mock.patch.object(rc, "battery", lambda serial: {"temperatureC": next(temps)}))
        stack.enter_context(mock.patch.object(rc, "BATTERY_STOP_C", stop))
        stack.enter_context(mock.patch.object(rc, "GATE_DEADLINE", deadline))
        stack.enter_context(mock.patch.dict(rc.BATTERY, {"rise": rise, "start": None}))
        stack.enter_context(mock.patch.object(rc.time, "time", lambda: clock["t"]))
        stack.enter_context(mock.patch.object(rc.time, "sleep", lambda s: clock.__setitem__("t", clock["t"] + s)))
        stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        return stack
    with world([36.0, 35.0, 33.8]):
        ok(rc.battery_room(cell, d) and rc.BATTERY["start"] == 33.8, "battery: a launch waits until it has the room one launch needs")
    with world([39.9]):
        rc.BATTERY.update(start=33.8)
        rc.battery_rise()
        ok(abs(rc.BATTERY["rise"] - 6.1) < 1e-6, "battery: a launch that adds more than expected raises the room of the next")
    with world([36.0] * 500):
        t0 = clock["t"]
        ok(not rc.battery_room(cell, d) and rc.BATTERY_WAIT <= clock["t"] - t0 <= rc.BATTERY_WAIT + 30, "battery: it waits so long and no longer")
    with open(os.path.join(d, "SKIPPED.txt")) as fh:
        said = fh.read()
    one = gf.Cell(0, "s26", "android", "llama.cpp-gpu", "m/x", gf.TEXT_TASK, "", "f", "m", gf.OPEN)
    ok(gf.names_cell(said.strip(), one), f"battery: a launch that was not made is on record under the cell's name ({said.strip()})")
    with world([36.0] * 500, deadline=clock["t"] + 100):
        t0 = clock["t"]
        ok(not rc.battery_room(cell, d) and clock["t"] - t0 <= 100, "battery: never past the time the phone is due back")
    with world([None] * 500):
        ok(not rc.battery_room(cell, d), "battery: a battery that cannot be read starts nothing")
    with world([], stop=float("inf")):
        ok(rc.battery_room(cell, d), "battery: without the setting nothing is read and nothing waits")


CASES = [case_derive, case_page_day, case_page_clone, case_classes, case_jobs, case_tasks, case_monthly, case_file_tokens, case_no_test, case_records,
         case_changed_week, case_sittings, case_week_first, case_storage, case_by_day, case_battery, case_plan_form, case_daily, case_bad_cell, case_long_run,
         case_weeks_pixel8a, case_weeks_pixel8a_24, case_weeks_pixel8a_21, case_weeks_pixel11pro, case_weeks_s26_light, case_weeks_s26]


def main():
    names = sys.argv[1:]
    with tempfile.TemporaryDirectory(prefix="gap-fill-selftest-") as tmp:
        dj.ANDROID_LOCK_DIR = tmp
        dj.LOCAL_PATHS = os.path.join(tmp, "no-local-paths.json")     # what this computer has set for itself is no part of a case
        for case in CASES:
            if not names or case.__name__[len("case_"):] in names:
                case(tmp)
    for said in jobtest._fails:     # here once more: a check made while the bench keeps the job's output is not seen above
        print("  FAIL " + said)
    print(f"{len(jobtest._fails)} failed" if jobtest._fails else "all ok")
    return 1 if jobtest._fails else 0


if __name__ == "__main__":
    sys.exit(main())

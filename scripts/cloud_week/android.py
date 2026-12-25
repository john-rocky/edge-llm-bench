"""The Android phones of a weekly run: the plan of android/ddp/run_ddp.py with one session per job, and its records."""
import contextlib
import glob
import json
import os
import re
import tempfile
from types import SimpleNamespace

import build_summary
import cloud
import files
import first_look
import release
import run_campaign
import run_cell
import run_ddp
import session
import settings
from bench_common import matches_prompt
from store import StoreError, read_doc, write_doc

HALF = "the other row of its pair= cannot be measured"
REASONS = {
    "llama.cpp-opencl-needs-an-adreno-gpu": "llama.cpp's GPU build runs on Adreno GPUs only, this phone has none",
    "executorch-model-not-on-this-host": "the list names no public file for this ExecuTorch row, and it is not on this computer",
    "engine-build-not-on-this-host": "its engine build could not be fetched",
    "runtime-not-wired-on-ddp": "no driver runs this runtime on a cloud phone",
    "side-build-not-wired-on-ddp": "no driver runs the NPU on a cloud phone"}


def rows_of(path, executorch=False, notes=False):
    """The Android rows of a cells file as they are written, in order, each once, and with `executorch` those that wait for this
    setting. A row with exclude= is a note that nothing is measured there, and why: `notes` asks for these instead."""
    with open(path) as fh:
        lines = list(dict.fromkeys((line.removeprefix(settings.ASKED) if executorch else line).partition("#")[0].strip() for line in fh))
    return [line for line in lines if line.split()[:1] == ["android"] and ("exclude" in release.options(line)) == notes]


def listed_files(path, rows):
    """{repo: {file: {sha256, bytes, revision}}} for every model of the rows: from <list>.files.json beside the list, else asked from the
    Hub; and {(repo, file): NoFile} of those for which it does not say it."""
    named, unread = {}, {}
    if os.path.isfile(beside := re.sub(r"\.cells$", "", path) + ".files.json"):
        with open(beside) as fh:
            named = json.load(fh)
    out = {}
    for runtime, repo, file in {(*row.split()[1:3], release.options(row)["file"]) for row in rows}:
        entry = (named.get(repo) or {}).get(file)
        try:
            if entry or runtime != "executorch":        # its rows name no repository, so the Hub cannot be asked
                out.setdefault(repo, {})[file] = entry or files.on_hub(repo, file)
        except files.NoFile as exc:
            unread[repo, file] = exc
    return out, unread


def requested(ctx, row):
    return not release.is_second(row) or ctx.second_jobs and release.options(row)["turns"] not in ctx.aside


def requested_rows(ctx, path):
    """The Android list in weekly order, cut to the requested models."""
    rows, later = rows_of(path, ctx.settings["executorch"]), []

    look = ctx.settings.get("look")
    if look:        # its few rows, whatever the setting models says
        rows = [row for runtime in look for row in first_look.short(rows, runtime)]
    elif ctx.own_list:
        rows = [row for row in release.taken_first(path, rows) if requested(ctx, row)]
        rows, later = release.first_models(rows, settings.models_of(ctx.settings, ctx.device))
    if not rows:
        raise SystemExit(f"{path}: no Android row")
    return rows, later


def plan(ctx):
    """What this phone would run, and what it would cost. Bills nothing; a run that goes on keeps its first plan."""
    kept = None if ctx.dry_run else read_doc(ctx.store, f"state/{ctx.run}/plan-{ctx.device}.json")
    if kept:
        return kept
    pins, path = session.pins_now(ctx.store.now()), ctx.settings["lists"][ctx.device]
    rows, later = requested_rows(ctx, path)
    over = {}
    look = ctx.settings.get("look")
    bin_dir = os.environ.get("BENCH_ANDROID_BIN_DIR") or run_cell.ANDROID_BIN_DIR
    rows, extra, versions, lost, dropped = release.prepare(rows, ctx, bin_dir)
    rows = release.legacy_rows(rows, ctx)
    listed, unread = listed_files(path, rows)
    if ctx.patient and (waits := [exc for exc in unread.values() if exc.heals]):
        raise StoreError(str(waits[0]))         # the next call may get it
    args = SimpleNamespace(bin_dir=bin_dir, job_timeout=3600, jobs_per_session=1, dry_run=True, litert_only=False,
                           engine_build=None, files=listed, bucket=ctx.settings["bucket"], project=ctx.settings["project"])
    gone = {}       # cloud.plain(row): why its file cannot be had

    def leave_out(more, why):
        """These rows, and with each the other row of its pair. The phone stops when none is left, or when what is missing is no row's file."""
        gone.update(more)
        pairs = {release.options(row).get("pair") for row in rows if cloud.plain(row) in gone} - {None}
        gone.update({cloud.plain(row): HALF for row in rows if release.options(row).get("pair") in pairs and cloud.plain(row) not in gone})
        if not more or not set(map(cloud.plain, rows)) - set(gone):
            raise SystemExit("; ".join(dict.fromkeys(why)))
    if unread:
        leave_out({cloud.plain(row): str(unread[key]) for row in rows if (key := (row.split()[2], release.options(row)["file"])) in unread},
                  map(str, unread.values()))
    with tempfile.TemporaryDirectory() as scratch, extra_pins(extra, scratch), gpu_memory_read(ctx.settings["gpu_memory"]):
        def jobs_of(rows):
            cells = os.path.join(scratch, "list.cells")
            with open(cells, "w") as fh:
                fh.write("".join(f"{row}\n" for row in rows if cloud.plain(row) not in gone))
            p = run_ddp.plan(cells, ctx.device, os.path.basename(ctx.folder("android")), args)
            return first_look.whole(p, (ctx.settings["only"] or {}).get(ctx.device)) if look else p
        while True:
            p, pinned = jobs_of(rows), release.alone(rows)
            # the same jobs without the new versions, for a week that is short of money; a look without them says nothing
            alone = jobs_of(pinned) if 0 < len(pinned) < len(rows) and not look else p
            if ctx.own_list:
                cells, dollars = {}, {}         # of each model: the rows of its jobs, and what they cost
                for job in (s["jobs"][0] for s in alone["sessions"]):
                    lines = [c["cell"]["row"] for c in job.get("cells", [job])]
                    model = release.label_of(lines[0])
                    cells.setdefault(model, []).extend(lines)
                    if not release.is_second(lines[0]):         # the limit cuts a second job before any model
                        dollars[model] = dollars.get(model, 0) + job["estimate"]["jobSeconds"] / 60 * ctx.cloud.price
                rows, more = release.first_models(rows, release.affordable(rows, dollars, ctx.cloud.limit, ctx.phones))
                if more:
                    over = {**{model: cells.get(model, []) for model in more}, **over}
                    continue
            push = [f for j in p["jobs"] + alone["jobs"] for f in [*j["push"], j["wrapper"]]]
            if ctx.dry_run:
                missing = {} if ctx.own_list else files.unreadable(push)
            else:
                missing = files.put_files(ctx.store, push, os.path.join(scratch, "inputs"), ctx.log, ctx.keep, ctx.patient)
            if not missing:
                break
            leave_out({cloud.plain(c["cell"]["row"]): missing[f["object"]] for j in p["jobs"] for c in j.get("cells", [j]) for f in c["push"]
                       if f["object"] in missing}, missing.values())
    parts, short, again = parts_of(p, ctx.device), {part["name"]: part for part in parts_of(alone, ctx.device)}, release.again_in(rows, ctx.again)
    for part in parts:
        if part["name"] in short and len(short[part["name"]]["rows"]) < len(part["rows"]):
            part["pinned_only"] = short[part["name"]]
            kept = set(map(release.same_row, part["pinned_only"]["rows"]))
            if all(row in kept or again.get(row[0]) == row[1] for row in map(release.same_row, part["rows"])):
                part["without"] = release.OLDER
    unpaid = [row for lines in over.values() for row in lines]
    notes = [row for row in rows_of(path, ctx.settings["executorch"], notes=True) if release.label_of(row) in set(map(release.label_of, rows))
             and requested(ctx, row)]
    dropped = [skip for skip in dropped if release.label_of(skip["row"]) in set(map(release.label_of, rows))]
    crowded = [row for row in dropped if row["reason"] not in lost]        # a build that is not to be had is said by itself
    if crowded:
        ctx.less.append([False, f"{len(crowded)} row{'s' * (len(crowded) > 1)} with a new release or a build of your own cannot be measured on {ctx.device}: "
                                f"{crowded[0]['reason']}."])
    planned = {"parts": parts, "device_name": p["device"].get("display", ctx.device), "pins": pins, "extra_pins": extra, "beside": versions, "again": again,
               "skips": [*dropped, *({"row": cell["row"], "reason": REASONS.get(why, why.replace("-", " "))} for cell, why, _ in p["skips"]),
                         *({"row": row, "reason": gone[cloud.plain(row)]} for row in rows if cloud.plain(row) in gone),
                         *({"row": row, "reason": cloud.OVER_BEFORE.format(ctx.cloud.limit)} for row in unpaid),
                         *({"row": row, "reason": release.options(row)["exclude"].replace("-", " ")} for row in notes)],
               "lost": [*lost, *(why for why in dict.fromkeys(gone.values()) if why != HALF)], "less": ctx.less,
               "list": {"file": os.path.basename(path), "sha256": run_cell.sha256_file(path), **ctx.older, **({"later": later} if later else {}),
                        **({"over_limit": list(over)} if over else {})},
               "rows": rows + [skip["row"] for skip in dropped] + unpaid + notes}
    if not ctx.dry_run and not write_doc(ctx.store, f"state/{ctx.run}/plan-{ctx.device}.json", planned):
        return read_doc(ctx.store, f"state/{ctx.run}/plan-{ctx.device}.json")
    return planned


def parts_of(p, device):
    """The jobs of a plan in the form that cloud.py takes."""
    parts, jobs = [], [one["jobs"][0] for one in p["sessions"]]
    names = cloud.job_names(device, [(job.get("turns"), job["displayName"].split("-", 1)[1], job.get("cells", [job])[0]["cell"]["row"])
                                     for job in jobs])
    for one, job, name in zip(p["sessions"], jobs, names):
        parts.append({"name": name,
                      "rows": (rows := [c["cell"]["row"] for c in job.get("cells", [job])]),
                      **({"second": True} if release.is_second(rows[0]) else {}),
                      "minutes": round(job["estimate"]["jobSeconds"] / 60, 1),
                      "most_minutes": round(job["executionTimeout"] / 60, 1),
                      **({"wait_minutes": round(job["estimate"]["clockWaitSeconds"] / 60, 1)} if "clockWaitSeconds" in job["estimate"] else {}),
                      "request": one["request"], "session": run_ddp.stored_plan(one)})
    return parts


@contextlib.contextmanager
def gpu_memory_read(asked):
    """The setting gpu_memory: the switch of android/bench/gpu_memory.py while the jobs are planned."""
    before = os.environ.get("BENCH_GPU_MEMORY")
    if asked:
        os.environ["BENCH_GPU_MEMORY"] = "1"
    try:
        yield
    finally:
        os.environ.pop("BENCH_GPU_MEMORY", None)
        if before is not None:
            os.environ["BENCH_GPU_MEMORY"] = before


@contextlib.contextmanager
def extra_pins(extra, folder):
    """The builds that are not in the repository's pins, for the plan and for the records (run_cell.load_pins)."""
    if not extra:
        yield
        return
    path = os.path.join(folder, "extra-pins.json")
    with open(path, "w") as fh:
        json.dump(extra, fh, indent=1)
    before = os.environ.get("BENCH_EXTRA_PINS")
    os.environ["BENCH_EXTRA_PINS"] = path
    try:
        yield
    finally:
        os.environ.pop("BENCH_EXTRA_PINS")
        if before:
            os.environ["BENCH_EXTRA_PINS"] = before


def run(ctx, planned):
    """The jobs that are still missing, then the records of all of them. The folder has the form of
    `bench matrix --ddp`, so `run_ddp.py --records-only` reads it too."""
    folder = ctx.folder("android")
    ddp, out = os.path.join(folder, "ddp"), os.path.join(folder, "app-path-android")
    os.makedirs(ddp, exist_ok=True)
    os.makedirs(out, exist_ok=True)
    with open(os.path.join(folder, "list.cells"), "w") as fh:
        fh.write("\n".join(planned["rows"]) + "\n")
    started = ctx.store.now()
    index = {part["name"]: part["session"]["index"] for part in planned["parts"]}

    def on_done(job, document):
        n = index[job["name"]]
        run_ddp.write_json(os.path.join(ddp, f"plan-{n}.json"), job["session"])
        run_ddp.write_json(os.path.join(ddp, f"session-{n}.json"), document)
    results = ctx.cloud.run_jobs(planned["parts"], ddp, on_done)
    if glob.glob(os.path.join(ddp, "plan-*.json")):
        with extra_pins(planned["extra_pins"], folder):
            run_ddp.records_only(folder)
    records = []        # of this run's jobs: nothing else is in the folder
    for path in sorted(glob.glob(os.path.join(out, "*.json"))):
        with open(path) as fh:
            records.append((os.path.basename(path), json.load(fh)))
    numbers = {}
    for part, result in zip(map(ctx.cloud.ran, planned["parts"]), results):
        for cell in part["session"]["jobs"][0].get("cells", part["session"]["jobs"]):
            numbers[cell["cell"]["row"]] = why_not(cell, part, result, records, ddp)
    records = [r for _, r in records]
    answer = session.finish(ctx, folder, planned, results, numbers, records, started)
    if planned["beside"]:
        answer["moved"] = first_look.moved(records, run_cell.load_pins()["android_pins"], planned["beside"])
    return answer


def speed(record):
    metrics = record.get("metrics") or {}
    return metrics.get("decodeTokensPerSecond") or metrics.get("promptTokensPerSecond")


def no_number(runs):
    """Why the counted passes give no number, or None when none printed a speed."""
    out = [build_summary.why_no_number(path, r) for path, r in runs if speed(r)
           and r["conditions"].get("countedPass") in (None, r["conditions"].get("iterationIndex"))]
    return (session.no_run_counts(out) or session.why_no_cell(runs)) if out else None


def why_not(cell, part, result, records, ddp):
    """"" when a row has a number, else one sentence why it has none. A run that printed a speed and has a flag that keeps it out of
    every number is none. Rows of two jobs may write records of one name (two files of one model): the session in the record
    tells them apart, and in one job the names differ."""
    mine = {name: r for name, r in records if r["conditions"]["ddp"]["sessionId"] == result["session"]
            and matches_prompt(cell["cell"]["opts"], r)
            and re.match(re.escape(cell["stem"]) + r"_\d{4}-\d\d-\d\dT", name)}
    runs = [(os.path.join(os.path.dirname(ddp), "app-path-android", name), r) for name, r in mine.items()]
    why = no_number(runs)
    if why is not None:
        return why
    if result["state"] != "complete" and not mine:
        return result["reason"]
    side = chr(ord("a") + part["session"]["jobs"][0].get("cells", [cell]).index(cell))
    outputs = os.path.join(ddp, str(result["session"]), "**", "ddp-out")
    told = [open(p).read().strip() for p in sorted(glob.glob(os.path.join(outputs, side, "run*.skipped"), recursive=True))]
    codes = [open(p).read().strip() for p in sorted(glob.glob(os.path.join(outputs, side, "run*.exit"), recursive=True))]
    return (next((t for t in told if "failed" in t or "time limit" in t), "") or
            (f"every run failed, exit code {codes[0]}" if any(c != "0" for c in codes) else "") or
            next(iter(told), "") or
            ("only the first answer of a launch printed a speed, and the second one counts" if any(speed(r) for r in mine.values()) else "it ran and printed no speed"))

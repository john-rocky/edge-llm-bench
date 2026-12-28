"""The iPhones of a weekly run: LiteRT-LM, llama.cpp and MLX (Swift package) on one phone, with no Mac and no signing key.

All rows of the list with one turns=<label> are one job. Its launches run one after the other on one phone, in the order
of the list, so a difference between two rows is never a difference between two phones. The apps are the published ones,
found by their version number (ios/ddp/published_app.py). A newer LiteRT-LM release than the pinned one runs beside it in
the same job: each LiteRT-LM row then has a twin with beside=<tag>.
"""
import hashlib
import json
import math
import os
import pathlib
import re
import shlex
import subprocess
import sys
import tempfile

import settings
import build_summary
from bench_common import JAPANESE_TASK, TEXT_KINDS, text_prompt
import cloud
import files
from parsers import text_integrity
import release
import run_cell
import run_ddp
import session
from store import StoreError, read_doc, write_doc
import validate_cells
from version_trigger import twin_of
sys.path.insert(0, os.path.join(settings.ROOT, "ios", "ddp"))
import model_list  # noqa: E402
import published_app  # noqa: E402
import run_ddp_ios_lm as lab  # noqa: E402

XCODE = "xcode-27-2"        # runs apps on iOS 18.3 and on iOS 27.2
PUSH_LIMIT = 50             # files in one job
LONGEST = 180               # minutes: the platform takes no longer test
# seconds on an iPhone 16 Pro (2026-12-23): the first install and the copy back; the files, per GB; one launch until its
# first run (install, start, load; llama.cpp compiles its GPU code meanwhile); the wait for a cool phone before a launch
# with long inputs (0 to 150 s)
JOB_S, PUSH_S_PER_GB, LAUNCH_S, COOL_S = 25, 25, 15, 110
PROMPT_TPS, REPLY_TPS = 300, 20         # for the estimate only: tokens per second that the rows of the list reach
TEXT_TOKENS = {"short-chat": (20, 128)}
NATIVE = lab.NATIVE_TASK_PREFIX
SIZES = {"pro": " Pro", "promax": " Pro Max", "plus": " Plus", "air": " Air", "e": "e", "": ""}
# The app's settings and the table's note of a row's old context.
OPTIONS = {"runs", "context-tokens", "cool-wait", "turns", "backend", "mlx-native-step", "native-prompt", validate_cells.CONTEXT_WAS}
# what a record has to say to be a number of a row, and in which form
NEEDS = {"timestamp": str, "runtime": str, "task": str, "engineVersion": str, "model": dict, "device": dict, "metrics": dict}
SPEEDS = ("decodeTokensPerSecond", "promptTokensPerSecond")
TWICE = "the phone ran the row before it a second time instead"


def device_name(device):
    """iphone16pro-18-3 -> iPhone 16 Pro"""
    m = re.match(r"(iphone)(\d+)([a-z]*)-", device)
    return f"iPhone {m.group(2)}{SIZES[m.group(3)]}" if m and m.group(3) in SIZES else device


# ---------------------------------------------------------------- the list

def versions(index, new_releases):
    """(the LiteRT-LM release the rows run, the newer one beside it or None), by the published iPhone bundles."""
    published = sorted(index["latest"].get("ios-arm64") or {}, key=published_app.version_key)
    if not published:
        raise SystemExit("no iPhone bundle is published")
    pin = published_app.version_key(run_cell.load_pins()["android_pins"]["litert-lm"])
    base = next((v for v in reversed(published) if published_app.version_key(v) <= pin), published[0])
    return base, published[-1] if new_releases and published[-1] != base else None


def newer_app(index):
    """The LiteRT-LM release that a week measures beside the pinned one, or None. An index without an app for the iPhone is no
    reason to stop the other phones: plan() says it."""
    try:
        return versions(index, True)[1]
    except (SystemExit, AttributeError, KeyError, TypeError, ValueError):
        return None


def rows(path):
    """The rows of a list: each with its app words and model files, or with "skip", the reason why it cannot run. A row that
    asks for something this run cannot do is "refused": its setting is named before anything is paid, and never dropped."""
    errors, _ = validate_cells.validate_file(path)
    if errors:
        raise SystemExit("\n".join(errors))
    beside_it = re.sub(r"\.cells$", "", path) + ".files.json"
    if not os.path.isfile(beside_it):
        raise SystemExit(f"{path}: {os.path.basename(beside_it)} is not beside it, the list of its model files with their sha256")
    with open(beside_it) as fh:
        hub = json.load(fh)
    with open(model_list.CATALOG) as fh:
        extra = {e["id"]: e for rt, entries in json.load(fh).items() if not rt.startswith("_") for e in entries}
    compiled = {mid: place for place, mid in model_list.compiled_ids().items()}
    out = []
    with open(path) as fh:
        lines = [" ".join(raw.partition("#")[0].split()) for raw in fh]
    for line in filter(None, lines):
        platform, runtime, model, task, opts = validate_cells.parse_line(line)
        if platform != "ios":
            continue
        row = {"row": line, "runtime": runtime, "model": model, "task": task, "turns": opts.get("turns"),
               "runs": int(opts.get("runs", 3)), "rest": int(opts.get("cool-wait", 0)), "context": int(opts.get("context-tokens", 0)),
               "entry": extra.get(model)}
        out.append(row)
        if runtime not in published_app.ENGINES or "exclude" in opts:
            row["skip"] = opts.get("exclude", f"the published iPhone apps have no {runtime}").replace("-", " ")
            continue
        wrong = [f"{k}={v}" for k, v in opts.items() if k not in OPTIONS or v == "0"]
        if wrong or not (row["entry"] or model in compiled):
            row.update(refused=True, unknown=not wrong, skip=f"the published iPhone app of {runtime} " + (
                f"cannot do {' '.join(wrong)}" if wrong else "does not know this model, and models/extra-catalog.json has no entry for it"))
            continue
        backend = opts.get("backend", "gpu") if lab.RUNTIMES[runtime]["backends"] else None
        if opts.get("native-prompt") == "text":
            row["nativePrompt"] = "text"
        row["label"] = lab.record_runtime_label(runtime, backend, model)
        step = [word for key in ("mlx-native-step", "native-prompt") if key in opts for word in ("--" + key, opts[key])]
        row["argv"] = lab.yardstick_args(model, task, row["runs"], row["context"], backend, runtime, step)
        if row["rest"]:
            row["argv"] += ["--native-cool-wait", str(row["rest"])]
        repo, file = (row["entry"]["hfRepoId"], row["entry"]["primaryFile"]) if row["entry"] else compiled[model]
        names = [n for n in hub.get(repo, {}) if n == file or not file]
        if not names:
            raise SystemExit(f"{line}: {os.path.basename(beside_it)} does not have its files")
        row["files"] = [{"kind": "model", "name": os.path.basename(n), "sha256": hub[repo][n]["sha256"], "bytes": hub[repo][n]["bytes"],
                         "object": f"{lab.INPUTS}/models/{hub[repo][n]['sha256']}/{os.path.basename(n)}",
                         "device": f"{lab.model_dir(runtime)}/{repo.replace('/', '__')}/{n}",
                         "hub": {"repo": repo, "file": n, "revision": hub[repo][n]["revision"]}} for n in names]
    unclear = [row for row in out if "skip" not in row and any(
        other is not row and same_but_context(row, other) and row["context"] in (0, other["context"]) for other in out if "skip" not in other)]
    for row in unclear:
        row.update(refused=True, skip="it names no context-tokens= of its own, and nothing else tells it from another row of its job")
    return out


def same_but_context(row, other):
    """Are these two launches of one job that only their context size can tell apart?"""
    return bool(row["turns"]) and row.get("nativePrompt") == other.get("nativePrompt") and all(row[k] == other[k] for k in ("turns", "label", "model", "task"))


# ---------------------------------------------------------------- the plan

def once(group):
    """The model files of a job, each once."""
    return list({f["device"]: f for row in group for f in row["files"]}.values())


def seconds(group):
    """(before and after the launches, the launches) of a job, estimated."""
    launches = 0
    for row in group:
        task = row["task"]
        prompt, reply = map(int, task[len(NATIVE):].split("x")) if task.startswith(NATIVE) else TEXT_TOKENS.get(task, (1024, 256))
        launches += LAUNCH_S + (COOL_S if prompt >= 1024 else 0) + row["runs"] * (row["rest"] + prompt / PROMPT_TPS + reply / REPLY_TPS)
    return JOB_S + PUSH_S_PER_GB * sum(f["bytes"] for f in once(group)) / 1e9, launches


def job(name, group):
    """One job of these launches: estimated minutes, the time limit of the test, and the most minutes it can be billed."""
    around, launches = seconds(group)
    limit = min(math.ceil(1.5 * launches / 60) + 5, LONGEST)       # half as long again, and five minutes for a warm phone
    return {"name": name, "rows": [r["row"] for r in group],
            "minutes": round((around + launches) / 60, 1), "most_minutes": math.ceil(around / 60 + limit), "limit": limit, "launches": group}


def jobs_of(listed, base, newer, measured=(), finished=False, again=None):
    """The launches of each job, in the order of the list. A LiteRT-LM row runs with the newer release too, until it is in measured
    (week.measured_beside); then with the newer one alone."""
    jobs = {}
    for row in listed:
        both = newer and row["runtime"] == "litert-lm" and "skip" not in row
        alone = both and (finished or (release.same_row(row["row"])[0], newer) in measured)
        jobs.setdefault(row["turns"] or row["row"], []).append({**row, "release": newer if alone else base})
        if both and not alone:
            jobs[row["turns"] or row["row"]].append({**row, "row": twin_of(row["row"], {"beside": newer}), "release": newer, "beside": True})
        elif alone and (again or {}).get(release.same_row(row["row"])[0]) == base:
            jobs[row["turns"] or row["row"]].append({**row, "row": twin_of(row["row"], {"beside": base}), "release": base, "beside": True, "older": True})
    return list(jobs.values())


def without_text(ctx, jobs, bundles):
    """Leave out the rows that ask for a text (native-prompt=text) where the app of their release does not know the option: they alone
    have no number then. The newer release goes with the pinned one, for its number says something only beside that."""
    apps = {(row["release"], row["runtime"]) for group in jobs for row in group if row.get("nativePrompt") and "skip" not in row}
    old = {app for app in apps if app[0] in bundles and not published_app.knows(bundles[app[0]], app[1], "--native-prompt")}
    without = 0
    for group in jobs:
        alone = False       # the last row of the list, which its other release follows, was left out
        for row in list(group):
            lacks = bool(row.get("nativePrompt")) and "skip" not in row and (row["release"], row["runtime"]) in old
            if "beside" not in row:
                alone = lacks
            elif "older" in row and lacks:
                group.remove(row)
                without += 1
                continue
            if lacks or alone and "beside" in row and "skip" not in row:
                row.update(refused=True, skip=published_app.NO_TEXT)
    if without:
        ctx.less.append([False, f"The older LiteRT-LM release did not run beside the newer one in {without} "
                                f"row{'s' * (without > 1)}: {published_app.NO_TEXT}"])


def that_run(group, beside=True):
    """The rows of a job without those that cannot run; or without the rows of the newer release too."""
    return [row for row in group if "skip" not in row and (beside or "beside" not in row)]


def in_turns(runs, newer_first):
    """The launches of a job in the order they run. The newer release stands next to the pinned one, and before it in every
    second pair: a phone that is slower in the second of two launches is no reason to call a release slower."""
    out = []
    for row in runs:
        if "beside" in row and out and out[-1]["argv"] == row["argv"]:      # the same row with the pinned release
            out.insert(len(out) - (newer_first != ("older" in row)), row)
            newer_first = not newer_first
        else:
            out.append(row)
    return out


def newer_goes_first(ctx):
    """In the first pair of each job? The other way round than in the last run in which this phone had both releases, so every
    row has both orders after two runs."""
    for run in ctx.earlier:
        last = read_doc(ctx.store, f"state/{run}/plan-{ctx.device}.json") or {}
        if last.get("beside") or last.get("again"):
            return not last.get("newer_first", False)
    return False


def first_jobs(ctx, jobs):
    """(the jobs of the bench's own list that this phone runs, the names of the models further down, {model: its rows} of those
    the money does not pay for), by the two rules for every phone (release.py): the first models of the list, and as many of
    them as the phone's part of the money pays for."""
    lines = [group[0]["row"] for group in jobs]         # one job of that list is one model
    pinned = {release.label_of(line): that_run(group, beside=False) for line, group in zip(lines, jobs)}
    dollars = {model: job(model, runs)["minutes"] * ctx.cloud.price for model, runs in pinned.items() if runs}
    lines, later = release.first_models(lines, settings.models_of(ctx.settings, ctx.device))
    lines, more = release.first_models(lines, release.affordable(lines, dollars, ctx.cloud.limit, ctx.phones))
    return jobs[:len(lines)], later, {model: pinned[model] for model in more}


def plan(ctx):
    """What this phone would run, and what it would cost. Bills nothing; a run that goes on keeps its first plan."""
    kept_as = f"state/{ctx.run}/plan-{ctx.device}.json"
    kept = None if ctx.dry_run else read_doc(ctx.store, kept_as)
    if kept:
        return kept
    pins, path = session.pins_now(ctx.store.now()), ctx.settings["lists"][ctx.device]
    base, newer = versions(ctx.index, ctx.settings["new_releases"])
    if base != (pin := run_cell.load_pins()["android_pins"]["litert-lm"]):
        ctx.less.append([False, f"No iPhone app of LiteRT-LM {pin} is published, so the iPhone runs {base}."])
    apps, bundles, lost, base_error = {}, {}, [], None
    for tag in () if ctx.dry_run else tuple(filter(None, (base, newer))):
        app = published_app.find(tag, ctx.index)
        try:
            apps[tag], bundles[tag] = app, published_app.fetch(app)
        except (published_app.AppError, OSError) as exc:
            if tag == base and newer and ctx.again:
                # The older app may be optional. Check the jobs before asking the week to wait for it.
                base_error = exc
                continue
            if tag == base:
                if ctx.patient and isinstance(exc, OSError):
                    raise StoreError(f"{app['name']}: {exc}")       # the next call may get it
                raise
            lost.append(f"litert-lm {tag} is new, but its iPhone app could not be fetched ({str(exc)[:160]})")
            ctx.log(f"{lost[-1]}: this run goes without it")
            newer = apps.pop(tag, None) and None
    listed, ahead = rows(path), []
    for row in listed if ctx.own_list else ():      # the newest list can be ahead of this checkout
        if row.pop("unknown", False):
            row.update(refused=False, skip=release.AHEAD)
    jobs, later, over = jobs_of(listed, base, newer, ctx.measured, ctx.alone_versions.get("iphone") == newer, ctx.again), [], {}
    if not jobs:
        raise SystemExit(f"{path}: no iPhone row")
    without_text(ctx, jobs, bundles)
    if ctx.own_list:
        ahead = [group for group in jobs if not that_run(group) and release.AHEAD in [row["skip"] for row in group]]
        jobs, later, over = first_jobs(ctx, [group for group in jobs if group not in ahead])
    if base_error:
        if any(row["release"] == base and "older" not in row for group in jobs for row in that_run(group)):
            if ctx.patient and isinstance(base_error, OSError):
                raise StoreError(str(base_error))
            raise base_error
        ctx.less.append([False, f"LiteRT-LM {base} could not run beside the newer release because its iPhone app could not be fetched ({str(base_error)[:160]})."])
        jobs = [[row for row in group if "older" not in row] for group in jobs]
    for row in (row for group in over.values() for row in group):
        row["skip"] = cloud.OVER_BEFORE.format(ctx.cloud.limit)
    every = [row for group in [*jobs, *over.values(), *ahead] for row in group]
    if unknown := list(dict.fromkeys(release.label_of(row["row"]) for row in every if row.get("skip") == release.AHEAD)):
        ctx.less.append([False, f"{', '.join(unknown)} cannot be measured on {ctx.device}: {release.AHEAD}."])
    refused = [f"{' '.join(row['row'].split()[1:4])}: {row['skip']}" for row in every if row.get("refused")]
    if ctx.dry_run:
        if any(row.get("nativePrompt") for row in that_run(every)):     # the app is not at hand here: without_text judged nothing
            ctx.less.append([False, "Rows that ask for a text (native-prompt=text) are left out, and cost nothing, where the app does not know them."])
        missing = {} if ctx.own_list else files.unreadable(once(that_run(every)))
    else:
        for words in refused:
            ctx.log(f"{ctx.device}: left out: {words}")
        lost += refused
        with tempfile.TemporaryDirectory() as scratch:
            missing = files.put_files(ctx.store, once(that_run(every)), scratch, ctx.log, ctx.keep, ctx.patient)
    for row, f in [(row, f) for row in every for f in row.get("files", []) if f["object"] in missing]:
        row["skip"] = missing[f["object"]]
    lost += dict.fromkeys(missing.values())
    parts, groups = [], [group for group in jobs if that_run(group)]
    names = cloud.job_names(ctx.device, [(group[0]["turns"], group[0]["model"], group[0]["row"]) for group in groups])
    newer_first = bool(newer) and newer_goes_first(ctx)
    for name, runs, pinned in zip(names, map(that_run, groups), (that_run(group, beside=False) for group in groups)):
        parts.append(job(name, in_turns(runs, newer_first)))
        if 0 < len(pinned) < len(runs):         # what cloud.py sends when the money gets short
            parts[-1]["pinned_only"] = job(name, [{**row} for row in pinned])
            if all("older" in row for row in runs if "beside" in row):
                parts[-1]["without"] = release.OLDER
    if not parts:
        raise SystemExit("; ".join(dict.fromkeys(row["skip"] for row in every)))
    planned = {"parts": parts, "device_name": device_name(ctx.device), "pins": pins, "rows": [row["row"] for row in every], "lost": lost, "less": ctx.less,
               "skips": [{"row": row["row"], "reason": row["skip"]} for row in every if "skip" in row],
               "beside": {"litert-lm": newer} if any("beside" in row and "older" not in row for row in every) else {}, "newer_first": newer_first,
               "again": release.again_in([row["row"] for row in every], ctx.again), "apps": apps,
               "list": {"file": os.path.basename(path), "sha256": run_cell.sha256_file(path), **ctx.older, **({"later": later} if later else {}),
                        **({"over_limit": list(over)} if over else {})}}
    if ctx.dry_run:
        return planned
    with tempfile.TemporaryDirectory() as scratch:
        push = [f for part in parts for form in (part, part.get("pinned_only")) if form for f in prepare(ctx, form, bundles, scratch)]
        if missing := files.put_files(ctx.store, push, os.path.join(scratch, "inputs"), ctx.log, ctx.keep, ctx.patient):
            raise SystemExit("; ".join(missing.values()))
    if not write_doc(ctx.store, kept_as, planned):
        return read_doc(ctx.store, kept_as)
    return planned


def prepare(ctx, part, bundles, scratch):
    """Makes the archive of a job and writes its request into the part -> the archive and the words, for the bucket."""
    group = part["launches"]
    for n, row in enumerate(group, 1):
        row["launch"] = f"{n:02d}-{row['label']}-{row['release']}-{row['task']}" if row["runtime"] == "litert-lm" else f"{n:02d}-{row['label']}-{row['task']}"
    archive = published_app.make([{"bundle": bundles[r["release"]], "runtime": r["runtime"], "name": r["launch"], "args": r["argv"]}
                                  for r in group], os.path.join(scratch, f"{part['name']}-{len(group)}.zip"))
    catalog = {}
    for row in group:
        entries = catalog.setdefault(row["runtime"], [])
        if row["entry"] and row["entry"] not in entries:
            entries.append(row["entry"])
    text = json.dumps(catalog, indent=1, sort_keys=True) + "\n"
    sha, name = hashlib.sha256(text.encode()).hexdigest(), os.path.basename(lab.EXTRA_CATALOG_DEST)
    push = [*once(group), {"kind": "words", "name": name, "object": f"{lab.INPUTS}/args/{sha}/{name}", "device": lab.EXTRA_CATALOG_DEST,
                           "text": text, "sha256": sha, "bytes": len(text.encode())}]
    if len(push) > PUSH_LIMIT:
        raise SystemExit(f"{part['name']}: {len(push)} files to copy, a job takes {PUSH_LIMIT}")
    tests = {"kind": "app", "name": f"{part['name']}.zip", "object": f"{lab.INPUTS}/ios-xctest/{archive['sha256']}/apps.zip",
             "local": archive["path"], "sha256": archive["sha256"], "bytes": archive["bytes"]}
    part["archive"] = {k: tests[k] for k in ("object", "sha256", "bytes")}
    bucket, bundle_id = ctx.settings["bucket"], archive["bundle_id"]

    def at(f):
        return {"gcsInputFile": {"path": f"{bucket}/{f['object']}"}}
    campaign = os.path.basename(ctx.folder("ios"))
    labels = {"harness": "edge-llm-bench", "campaign": campaign, "run": ctx.run, "deviceid": ctx.device, "turns": part["name"]}
    part["request"] = {"sessionConfig": {
        "displayName": campaign[:63],
        "outputDirectoryConfig": {"gcsOutputDirectory": {"path": f"{bucket}/automation/sessions"}},
        "jobConfigs": [{
            "displayName": part["name"], "labels": {k: lab.label_value(v) for k, v in labels.items()},
            "action": {"iosXcTest": {"testsZip": at(tests), "xcodeVersion": XCODE, "xcTestTimeout": f"{60 * part['limit']}s"}},
            "allocationConfig": {"deviceConfigs": [{"requirement": {"deviceId": ctx.device}, "actions": [
                {"iosPushFiles": {"fileConfigs": [{"sourceFile": at(f), "destinationPath": f["device"], "bundleId": bundle_id}
                                                  for f in push]}},
                {"iosPullFiles": {"paths": [{"devicePath": p, "bundleId": bundle_id} for p in lab.PULL]}}]}]}}]}}
    return [*(f for f in push if f["kind"] == "words"), tests]


# ---------------------------------------------------------------- the run and its records

def run(ctx, planned):
    """The jobs that are still missing, then the records of all of them."""
    folder = ctx.folder("ios")
    ddp, out = os.path.join(folder, "ddp"), pathlib.Path(folder, "app-path-ios")
    os.makedirs(ddp, exist_ok=True)
    out.mkdir(exist_ok=True)
    pathlib.Path(folder, "list.cells").write_text("\n".join(planned["rows"]) + "\n")
    pathlib.Path(folder, "FLAGGED.txt").unlink(missing_ok=True)      # a start that goes on writes it again
    started, documents, numbers, records, marked = ctx.store.now(), {}, {}, [], []
    results = ctx.cloud.run_jobs(planned["parts"], ddp, lambda job, document: documents.update({job["name"]: document}))
    for part, result in zip(map(ctx.cloud.ran, planned["parts"]), results):
        document = documents.get(part["name"])
        if not document:
            numbers.update({row: result["reason"] for row in part["rows"]})
            continue
        run_ddp.write_json(os.path.join(ddp, f"session-{part['name']}.json"), document)        # cloud.py took the account's names out
        output = pathlib.Path(ddp, result["session"])
        written, unused, doubts, instead = take(ctx, planned, part, result["session"], document, output, out)
        records += [r for mine in written.values() for r in mine]
        reasons = why_not(part, written, unused, doubts, instead, output, result["reason"], lambda job=part: ctx.cloud.phone_log(job, ddp))
        numbers.update(reasons)
        for row in part["launches"]:
            gates = {r["conditions"]["ddp"]["gate"] for r in written[row["launch"]]} - {"OK"} if not reasons[row["row"]] else set()
            if gates:      # the second: the model and the kind of the reason, which the week after holds against its own
                marked.append((f"{row['label']} {row['model']} {row['task']}",
                               {f"{row['label']} {row['model']}: {gate.partition(' ')[0]}" for gate in gates}))
        # the platform reports one launch of a job; the records say which ones ran
        result["reason"] = "; ".join(sorted({*filter(None, reasons.values()), *(f"{name} does not count: {why}" for name, why in unused.items())}))
        result["state"] = "failed" if result["reason"] else "complete"
        for log in [*output.rglob("system.log"), *output.rglob("*.ips")]:      # they name the phone; the bucket keeps them
            log.unlink()
    kinds, said = sorted({kind for _, found in marked for kind in found}), []
    if marked:      # kept and counted, for a lab phone is not paid for a second time; whoever reads the run hears that they are
        many, rows = len(marked) > 1, ", ".join(row for row, _ in marked)
        words = (f"{ctx.device}: {len(marked)} row{'s' * many} {'count' if many else 'counts'} although "
                 f"the check for heat and spread did not pass {'them' if many else 'it'}: {rows}.")
        planned["less"] = [*planned.get("less", ()), [False, words]]
        before = read_doc(ctx.store, f"state/{ctx.earlier[0]}/device-{ctx.device}.json") if ctx.earlier else None
        said = [words] if set(kinds) <= set((before or {}).get("marked", ())) else []
    answer = session.finish(ctx, folder, planned, results, numbers, records, started)
    # "said_before": sentences that stay in the log, the last line and the file, and are no message a second time
    return {**answer, **({"marked": kinds} if kinds else {}), **({"said_before": said} if said else {})}


def read_record(path):
    """(the record in a file of the app, "") or (None, what is wrong with the file). The words never quote the file: a speed
    does not belong into the log."""
    try:
        record = json.loads(path.read_bytes())
    except ValueError:
        return None, "it is damaged, not readable as JSON"
    try:
        if lacks := [name for name, kind in NEEDS.items() if not isinstance(record.get(name), kind) or not record[name]]:
            return None, f"it is damaged, without {' and '.join(lacks)}"
        build_summary.device_row(str(path), record, {}, campaign="")        # as the summary and the page read it later
        has_speed(record), context_of(record), record["model"]["id"].split("/")
    except (AttributeError, LookupError, TypeError, ValueError):
        return None, "it is damaged, its fields do not have the expected form"
    return record, ""


def has_speed(record):
    return any(float(record["metrics"].get(name) or 0) > 0 for name in SPEEDS)


def context_of(record):
    return int(build_summary.context_tokens_of(record, record["metrics"]) or 0)


def belongs(record, row):
    """Did this launch write this record? Two launches of a job can differ in the release alone, or in the context size."""
    return ((record["runtime"], record["model"]["id"], record["task"]) == (row["label"], row["model"], row["task"])
            and (row["runtime"] != "litert-lm" or record["engineVersion"] == row["release"])
            and text_prompt(record) == (row.get("nativePrompt") == "text")
            and row["context"] in (0, context_of(record)))


def starts(mine, runs):
    """[(file, record)] of a row in the order of their time, by the start of the app that wrote them. The first run of a start is
    its cold one; where that record is lost, a start has no more runs than it was asked for."""
    out = []
    for one in mine:
        if not out or one[1]["metrics"].get("coldRun") or len(out[-1]) == runs:
            out.append([])
        out[-1].append(one)
    return out


def take(ctx, planned, part, session_id, document, output, out):
    """Writes the records of a job's output folder -> ({launch: its records, in the order of their runs}, {file: why it is the
    record of no launch}, {launch: of each run with a speed why it does not count, or ""}, {launch: what the phone ran in its
    place}). A damaged file costs its own run and no other."""
    report = document.get("sessionReport") or {}
    job = next(iter(report.get("jobReports") or []), {})
    execution = next(iter(job.get("executionReports") or []), {})
    times = {f"{what}{end}Time": found.get(f"{end.lower()}Time")
             for what, found in (("session", report), ("job", job), ("execution", execution)) for end in ("Start", "End")}
    index = lab.pulled_index(output)
    found, unused, doubts, written = [], {}, {}, {row["launch"]: [] for row in part["launches"]}
    for name, path in index.items():
        if path.suffix == ".json":
            record, wrong = read_record(path)
            if record:
                found.append((record["timestamp"], name, record))
            else:
                unused[name] = wrong
    for _, name, record in sorted(found, key=lambda one: one[:2]):
        row = next((row for row in part["launches"] if belongs(record, row)), None)
        if row:
            written[row["launch"]].append((name, record))
        else:
            unused[name] = f"no row of this job is {record['runtime']} {record['engineVersion']} with a context of {context_of(record)} tokens"
    # Did a launch do the work of the launch before it once more? The lab could keep the app before (published_app.py says how), it
    # calls such a job passed, and nothing says so but the records.
    instead = {}
    for row, after in zip(part["launches"], [*part["launches"][1:], None]):
        own, *more = starts(written[row["launch"]], row["runs"]) or [[]]
        written[row["launch"]] = own
        if more:
            ctx.log(f"{part['name']}: the phone ran {row['launch']} {len(more) + 1} times, the first one counts")
            if after and not written[after["launch"]]:
                instead[after["launch"]] = TWICE
    for place, row in enumerate(part["launches"], 1):
        mine = written[row["launch"]]
        app, weights = planned["apps"][row["release"]], max(row["files"], key=lambda f: f["bytes"])
        for n, (_, record) in enumerate(mine, 1):
            record["device"]["ddp"] = {"deviceId": ctx.device, "displayName": planned["device_name"]}
            record["conditions"] = {**(record.get("conditions") or {}), "launchIndex": place, "ddp": {
                "sessionId": session_id, "jobId": job.get("id"), "jobName": part["name"], "executionId": execution.get("id"),
                "deviceId": ctx.device, **times, "xcodeVersion": XCODE, "xctestTimeout": f"{60 * part['limit']}s", "runLabel": ctx.run,
                "launch": row["launch"], "launches": len(part["launches"]),
                **({"runIndex": n} if len(mine) == row["runs"] else {}),        # with a run missing, nobody knows which one this is
                "argv": row["argv"], "archiveObject": part["archive"]["object"], "archiveSha256": part["archive"]["sha256"],
                "archiveBuildInfo": {k: app[k] for k in ("tag", "name", "sha256")},
                "modelObject": weights["object"], "modelSha256": weights["sha256"],
                "modelFiles": [{**f["hub"], "sha256": f["sha256"]} for f in row["files"]], **cooled(index, row["launch"])},
                "engineCommand": shlex.join([published_app.APP, *row["argv"]])}
            if not row["task"].startswith(NATIVE):
                record["conditions"]["textCheck"] = text_integrity(record.get("outputSample") or "", check_topic=row["task"] not in TEXT_KINDS,
                                                                   japanese=row["task"] == JAPANESE_TASK)
        written[row["launch"]] = [record for _, record in mine]
        if not mine:
            continue
        paths = [out / name for name, _ in mine]
        for path, (_, record) in zip(paths, mine):
            lab.write_json(path, record)
        said = gate(row["runs"], paths)
        for path, (_, record) in zip(paths, mine):
            record["conditions"]["ddp"]["gate"] = said
            lab.write_json(path, record)
        doubts[row["launch"]] = [session.why_not_counted(path, record) for path, (_, record) in zip(paths, mine) if has_speed(record)]
        if said != "OK":
            with open(out.parent / "FLAGGED.txt", "a") as fh:
                fh.write(f"GATE_FAIL {row['label']} {row['model']} {row['task']} first='{said}' (kept; launch {row['launch']})\n")
    return written, unused, doubts, instead


def cooled(index, launch):
    """What the app says about its wait for a cool phone before this launch; {} for a file that is cut short or not there."""
    path = index.get(f"{launch}.thermal_gate.txt")
    said = lab.parse_build_info(path.read_text(errors="replace")) if path else {}
    try:
        return {"thermalGateWaitedSeconds": int(said["waited_s"]), "thermalGateTimedOut": said["timed_out"] == "1", "thermalGateState": said["state"]}
    except (KeyError, ValueError):
        return {}


def gate(runs, paths):
    """What the check of every iPhone row here says (cell_gate.py): OK, or why not, such as HOT with the state of the phone
    at each start. A row that does not pass stays, marked: a lab phone is not paid for a second time."""
    return subprocess.run([sys.executable, os.path.join(settings.ROOT, "scripts", "cell_gate.py"), "--runs", str(runs), *map(str, paths)],
                          capture_output=True, text=True).stdout.strip()


def why_not(part, written, unused, doubts, instead, output, platform_says, fetch_log=lambda: None):
    """{row: "" when it has a number, else one sentence why it has none}. fetch_log brings the phone's own log into the output:
    it is large, and only an app that ended without a word needs it."""
    index = lab.pulled_index(output)
    launches, left = part["launches"], {}
    for row in launches:        # a file that this launch may have left and that is no record: the app puts these three into its name
        begins = f"{row['label']}_{row['model'].replace('/', '_')}_{row['task']}_"
        left[row["launch"]] = next((f"{name} does not count: {why}" for name, why in unused.items() if name.startswith(begins)), "")
    ran = [n for n, row in enumerate(launches) if written[row["launch"]] or left[row["launch"]]]
    empty = [(n, row) for n, row in enumerate(launches) if all(doubts.get(row["launch"], []))]     # no run with a speed, or none that counts
    out = {row["row"]: "" for row in launches}
    silent = []
    for n, row in empty:
        done, console = index.get(f"{row['launch']}.yardstick.done"), index.get(f"{row['launch']}.console.txt")
        fatal = re.findall(r"^YARDSTICK_FATAL (.*)$", console.read_text(errors="replace") if console else "", re.M)
        out[row["row"]] = (
            f"none of its runs counts: {doubts[row['launch']][0]}" if doubts.get(row["launch"]) else
            "it ran and printed no speed" if written[row["launch"]] else
            left[row["launch"]] if left[row["launch"]] else
            "the phone started another engine's app" if fatal and re.fullmatch(r"runtime=\S+ not_available\s*", fatal[-1]) else
            fatal[-1][:200] if fatal else
            f"the app ended with code {done.read_text(errors='replace').strip()}" if done else
            instead.get(row["launch"], ""))
        if not out[row["row"]]:
            silent.append(n)
    if silent:
        fetch_log()
        stopped, unanswered = phone_stops(output, silent)
    for n in silent:
        out[launches[n]["row"]] = (
            "the app needs more memory than an iPhone gives it" if stopped >= len(silent) else
            "the phone lab's test service did not answer when the app started. This row has no number this time" if n in unanswered else
            # a later launch ran: this app ended by itself. None did: the job may have been over, and the platform says why
            "the app ended before its first run was over" if not platform_says or ran and n < ran[-1] else platform_says)
    return out


def phone_stops(output, silent):
    """How often the phone stopped the app at its memory limit, and the silent launches that the lab's test service did not answer. Each of those
    leaves one line under the app's name. The log does not say which launch a line belongs to: with fewer lines than silent launches none is named."""
    stopped = unanswered = 0
    for path in output.rglob("system.log"):
        with open(path, errors="replace") as fh:
            for line in fh:
                if published_app.APP in line:
                    stopped += "exceeded mem limit" in line
                    unanswered += "EDOServiceGenericException" in line
    return stopped, set(silent) if unanswered >= len(silent) else set()

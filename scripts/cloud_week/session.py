"""SESSION.json of one device in one weekly run: what ran, what it cost, and why a row has no number."""
import datetime
import json
import os
import subprocess
import time

from settings import ROOT
from store import sync

import build_summary
import cloud
import release
import render_leaderboard as judge

SCHEMA = "cloud-week-session.v1"
PIN_FILES = ("android/engine-pins.json", "windows/engine-pins.json", "environment.lock.json")     # as scripts/session_check.py reads them


def iso(seconds):
    return datetime.datetime.fromtimestamp(seconds, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def of_git(root, *words):
    """What git says about this checkout; None where it does not say, and for a copy that lies in a repository of somebody else."""
    try:
        top, said = (subprocess.run(["git", "-C", root, *command], capture_output=True, text=True, timeout=120, check=True).stdout.strip()
                     for command in (["rev-parse", "--show-toplevel"], words))
    except (OSError, subprocess.SubprocessError):
        return None
    return said if os.path.realpath(top) == os.path.realpath(root) else None


def bench_commit(root=ROOT):
    """The commit of the bench that measured, with -dirty behind it when its files were changed."""
    return of_git(root, "describe", "--always", "--abbrev=40", "--dirty", "--exclude=*")


def pins_now(now, root=ROOT):
    """{"commit", "at"}: the newest change of the version pins in this checkout, for a plan that takes its versions from them now. None
    when git does not say, and when one of the files is changed here."""
    if of_git(root, "status", "--porcelain", "--untracked-files=no", "--", *PIN_FILES) != "":
        return None
    commit = of_git(root, "-c", "log.showSignature=false", "log", "-1", "--first-parent", "--format=%H", "--", *PIN_FILES)
    return {"commit": commit, "at": iso(now)} if commit else None


def bench_age(now, root=ROOT):
    """The day of that commit and how old it is, for the last line of a run: a workflow runs the sha that somebody wrote once."""
    made = of_git(root, "-c", "log.showSignature=false", "log", "-1", "--format=%ct")
    return f"; this program is of {time.strftime('%-d %B %Y', time.gmtime(int(made)))}, {max(0, int(now - int(made)) // 86400)} days old" if made else ""


def no_run_counts(reasons):
    """"" when one of a row's runs counts, else why none does. reasons = one for each run with a speed, "" for a run that counts."""
    return "" if "" in reasons else f"it printed a speed that does not count: {'; '.join(dict.fromkeys(reasons))}"


def why_no_cell(runs):
    """"" when the page shows a number for a row of which a run counts by itself, else why it does not. runs = [(file, record)]. The page
    leaves such a row empty where only the launch that also built the engine's file cache is left and another one failed
    (render_leaderboard.cell_row)."""
    rows = [build_summary.as_csv_row(row) for path, record in runs if (row := build_summary.device_row(str(path), record, {}, campaign="one"))]
    if judge.has_number(rows, judge.on_lab_phone(rows[0])):
        return ""
    if all(r["first_ever"] == "True" for r in rows if r["decode_tps"] or r["prefill_tps"]):
        return "only the launch that builds the engine's file cache printed a speed, and another one failed"
    return "it printed a speed in no launch that was whole"


def write(folder, doc, *, durable=False):
    path = os.path.join(folder, "SESSION.json")
    with open(path + ".part", "w") as fh:
        json.dump(doc, fh, indent=1)
        fh.write("\n")
        if durable:
            sync(fh)
    os.replace(path + ".part", path)


def why_not_counted(path, record):
    """Why no page takes a number from this record, in words, or "" when it does: the rule for all of them (render_leaderboard.arm_row)."""
    row = build_summary.as_csv_row(build_summary.device_row(str(path), record, {}, campaign=""))
    return judge.why_not_counted(row, judge.on_lab_phone(row))


def less_of(less):
    """The part of SESSION.json that says what the run did without, in whole sentences; nothing when it had all. less = [[must a person do
    something, sentence]], as a device's plan has it."""
    return {"less": list(dict.fromkeys(words for _, words in less))} if less else {}


# this_mac.py leaves these rows out. They are an extra: only a Mac that had numbers from them is told, once. The page counts them as
# left out (NEVER in history_page/news.py).
NO_PYTHON_MLX = "MLX's Python package is not set up on this Mac, see docs/weekly-on-your-mac.md"


def row_counts(ran, planned, silent, skipped):
    counts = f"{ran} of {planned} rows have a number"
    if silent:
        counts += f", {silent} sent row{'s' if silent != 1 else ''} gave no number"
    if skipped:
        counts += f", the plan left out {skipped} row{'s' if skipped != 1 else ''}"
    return counts


def engines_of(records):
    """The versions the runner observed, by runtime."""
    engines = {}
    for r in records:
        runtime = next((name for name in ("litert-lm", "llama.cpp", "executorch", "mlx") if r["runtime"].startswith(name)),
                       r["runtime"])
        engines.setdefault(runtime, set()).add(r["engineVersion"])
    return {name: sorted(found) for name, found in sorted(engines.items())}


def finish(ctx, folder, planned, results, numbers, records, started):
    """Write the file and give the driver's answer. numbers = {row: "" or why it has no number}, records = the records
    of the folder, planned["lost"] = sentences for the files and builds that could not be had. What the limit cut off, a model,
    a job or the new versions of one, does not make the run less complete: it says so itself. An older version that was to run once more beside
    a release is an extra: where only that was left out, the run did all it had to."""
    started = min([started, *(r["sent"] for r in results if r.get("sent"))])
    cut = [r for r in results if r["reason"].startswith("over the limit")]
    failed = [r for r in results if r["state"] != "complete" and r not in cut]
    fell = [r for r in results if r.get("over_limit")]
    missing = [{"row": row, "reason": why} for row, why in numbers.items() if why] + planned["skips"] + [
        {"row": row, "reason": cloud.OVER.format(ctx.cloud.limit)} for r in fell for row in r["over_limit"]]
    ran = [row for row, why in numbers.items() if not why]
    unsent = cut + [r for r in failed if r["reason"].startswith("not sent: before-paid-job")]
    silent = set(numbers) - set(ran) - {row for r in unsent for row in r["rows"]}
    lost = [f"{r['name']}: {r['reason']}" for r in failed] + planned.get("lost", [])
    over = planned["list"].get("over_limit", [])        # models that were not even planned: their rows are in planned["skips"]
    state = "failed" if not ran else "partial" if lost or silent else "complete"
    identifier = next((r["device"].get("modelIdentifier") for r in records), None)
    money = ctx.cloud
    doc = {"schema": SCHEMA, "bench_commit": bench_commit(), "pins": planned.get("pins"), "run": ctx.run, "device": ctx.device, "device_name": planned["device_name"],
           "device_identifier": identifier and f"{identifier} (DDP {ctx.device})", "platform": os.path.basename(folder).rsplit("-", 1)[-1],
           "campaign": os.path.basename(folder), "started": iso(started), "ended": iso(ctx.store.now()), "state": state,
           "engines": engines_of(records), "list": planned["list"],
           **less_of(planned.get("less")), "beside": planned.get("beside") or {}, **({"again": planned["again"]} if planned.get("again") else {}),
           "jobs": results, "rows_planned": len(planned["rows"]),
           "rows_with_records": len(ran), "records": len(records), "rows_without_number": missing, "changed": None,
           "money": {"price_per_minute": money.price, "estimated": round(sum(p["minutes"] for p in planned["parts"]) * money.price, 2),
                     "most": round(sum(money.most(p) for p in planned["parts"]), 2),
                     "billed": round(sum(r["dollars"] for r in results), 2), "week_so_far": round(money.paid, 2),
                     "limit": money.limit}}
    write(folder, doc)
    minutes = sum(r["minutes_billed"] for r in results)
    counts = row_counts(len(ran), len(planned["rows"]), len(silent), len(planned["skips"]))
    line = (f"{ctx.device}: {state}, {counts}, "
            f"{minutes:.1f} minutes, {doc['money']['billed']:.2f} dollars")
    # with a build of one's own the limit takes a new release first, then the pinned one and the build together: the last line names what fell
    build = release.own_builds(row for part in planned["parts"] for row in part["rows"])
    extra = {part["name"]: part["without"] for part in planned["parts"] if "without" in part}
    names = {release.WITHOUT: [r["name"] for r in fell if r["name"] not in extra],
             release.NEITHER: [r["name"] for r in cut if release.own_builds(r["rows"])] + [cloud.slug(f"{ctx.device}-{model}") for model in over]}
    if cut:
        line += "; over the limit, not measured: " + ", ".join(r["name"] for r in cut)
    for what in dict.fromkeys(extra.get(r["name"], "without the new version") for r in fell):
        line += f"; over the limit, {what}: " + ", ".join(r["name"] for r in fell if extra.get(r["name"], "without the new version") == what)
    if over:
        line += f"; not measured, over the limit by the estimate: {', '.join(over)}"
    line = "; ".join([line, *lost])
    why = "" if ran else next((r["reason"] for r in [*failed, *cut] if r["reason"]), "") or next(iter(missing), {}).get("reason", "")
    return {"state": state, "folders": [folder], "line": line, "cut": len(cut) + sum(r["name"] not in extra for r in fell), "over": len(over), "why": why, "lost": lost,
            "silent": len(silent - {row for r in failed for row in r["rows"]}),      # the rows of a failed job are told with it
            "fell": {words.format(build): of for words, of in names.items() if build and of}}

"""Where a profiled row stands: its place on the page of `./bench page`, its last measurement, and the list that measures it again."""
import glob
import os
import shlex

import rows as rows_mod  # puts scripts/ on the path
from rows import ROOT

import render_dashboard as dash

SCHEDULE = os.path.join(ROOT, "ops", "dashboard-v1", "schedule.json")
MATRICES = os.path.join(ROOT, "matrices")
PLATFORM = {"Android": "android", "Linux": "linux", "macOS": "mac", "iOS": "ios"}
SHOWN = 3
NEW = "path/to/the/new"      # and the ending of the runtime's files


def line_of(record, path, keys=()):
    """The first line of a cells file that measures this row, None without one. keys = the device's names in the schedule."""
    platform, model = PLATFORM.get(record["device"].get("systemName")), record["model"]
    ran = dash.ctx_key(record.get("conditions", {}).get("contextTokens") or record.get("metrics", {}).get("contextTokensConfigured"))
    file = os.path.basename(model.get("file") or model.get("primaryFile") or "")
    try:
        cells = dash.load_cells(path)
    except (OSError, ValueError, KeyError, IndexError, SystemExit):
        return None
    for c in cells:
        if ((c["platform"], c["arm"], c["model_id"], c["task"]) == (platform, record["runtime"], model["id"], record["task"])
                and (not c["context_tokens"] or not ran or c["context_tokens"] == ran)
                and dash.same_file(platform, model["id"], c["opts"].get("file"), file) and not dash.exclusion(c, keys)):
            return c["line"]
    return None


def devices(record):
    """{name: entry} of this very device in the schedule. A line of a list leaves a device out by that name (exclude-on=)."""
    return {key: dev for key, dev in dash.load_schedule(SCHEDULE).get("devices", {}).items() if dev.get("identifier") == record["device"]["modelIdentifier"]}


def scheduled(record):
    """["matrices/<file>:<line>, ..."]: the lists the schedule runs on this very device."""
    out = []
    for key, dev in devices(record).items():
        parts = [(part, kind) for kind in ("split", "parts", "extra_cells", "monthly") for part in dev.get(kind) or [] if isinstance(part, dict)]
        for part, kind in parts + ([(dev, "")] if dev.get("cells") else []):
            line = line_of(record, os.path.join(os.path.dirname(MATRICES), part["cells"]), {key}) if part.get("cells") else None
            if line:
                out.append(f"{part['cells']}:{line}, on the schedule of the {dev.get('display') or key}" + (", once a month" if kind == "monthly" else ""))
    return out


def by_hand(record):
    """["matrices/<file>:<line>"]: the other lists that hold the row for this device, the ones of the followed models first."""
    found, names = [], set(devices(record))
    for path in sorted(glob.glob(os.path.join(MATRICES, "*.cells")), key=lambda p: ("onchange" not in p and "weekly" not in p, p)):
        line = line_of(record, path, names)
        if line:
            found.append(f"matrices/{os.path.basename(path)}:{line}")
    return found


def compare_again(plan, runtime):
    """(words, command) of the comparison that made this plan (compare.json), with a new file for `runtime`, which stands last. Other files
    of the reader's own stay."""
    files = {file["runtime"]: rows_mod.shown(file["local"]) for file in plan["files"] if file.get("local")}
    old = files.pop(runtime, None)
    files[runtime] = NEW + rows_mod.MODEL_FILE.get(runtime, "")
    device = [] if plan.get("platform") in (None, "linux-cpu") else ["--device", plan["device"]]
    with_old = f"with {shlex.quote(f'{runtime}={old}')} there" if old else "without the last --file"
    return (f"Nothing measures it again by itself. The same comparison now, with the new file ({with_old}: with the old one):",
            shlex.join(["./bench", "compare", plan["base"], "--set", plan["set"], *device] + [w for name in files for w in ("--file", f"{name}={files[name]}")]))


def one_line(place, platform):
    """The command that measures one line of a list ("matrices/<file>:<line>") and nothing else of it. The line itself stands in it: a page
    is read long after the list has changed."""
    path, number = place.split(",")[0].rsplit(":", 1)
    with open(os.path.join(os.path.dirname(MATRICES), path), encoding="utf-8") as fh:
        text = fh.read().splitlines()[int(number) - 1].partition(" #")[0].strip()
    return f"echo {shlex.quote(text)} > /tmp/row.cells && ./bench matrix /tmp/row.cells --platform {'iphone' if platform == 'ios' else platform}"


def steps(record, stored):
    """[(words, finished command or "")], what comes after the profile: a new file beside this row's, where the row stands, when it is
    measured next and how it is measured now."""
    runtime, backend, _ = rows_mod.arm(record["runtime"])
    processor = (backend or ("gpu" if record["device"].get("systemName") == "macOS" else "cpu")).upper()
    processor = {"XNNPACK": "CPU", "VULKAN": "GPU", "WEBGPU": "GPU", "QNN": "NPU"}.get(processor, processor)
    out, platform, source = [], PLATFORM.get(record["device"].get("systemName")), stored.get("source")
    folder, plan = rows_mod.comparison_of(os.path.join(ROOT, source)) if source else (None, None)
    if source and platform in ("android", "linux") and runtime in rows_mod.MODEL_FILE and rows_mod.can_run(platform, record["runtime"]):
        starts = ["--controls", "3" if backend == "gpu" else "2"] if platform == "android" else []       # an order of two speeds needs so many
        out.append(("Changed the model file? This runs the new one beside this row's, on the same machine:",
                    rows_mod.command(source, "--beside", NEW + rows_mod.MODEL_FILE[runtime], *starts)))
    if plan:
        return out + [("This run belongs to a comparison. Its report:", f"./bench compare --report {shlex.quote(rows_mod.shown(folder))}"),
                      compare_again(plan, runtime)]
    if stored.get("campaign"):
        out.append((f"This row on the page of ./bench page: {rows_mod.device_name(record['device']['modelIdentifier'])}, {processor}, "
                    f"{rows_mod.logical_model(record['model']['id'])}, {record['task']}. Last measured {stored['date']}.", ""))
    else:
        out.append(("This run is in no table of this repository.", ""))
    lists, hand = scheduled(record), by_hand(record)
    if lists:
        return out + [(f"Measured again by {'; '.join(lists[:SHOWN])}; ./bench dashboard-job auto --dry-run says when. Now, on a phone of your own:",
                       one_line(lists[0], platform))]
    if hand:
        return out + [("Nothing measures it again by itself. Now:", one_line(hand[0], platform))]
    return out + [("Nothing measures it again by itself: no list in matrices/ has this row for this device.", "")]


def lines(record, stored):
    """The same as the last lines of the terminal."""
    return [f"{words} {command}".rstrip() for words, command in steps(record, stored)]

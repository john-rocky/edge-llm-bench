"""Where a profiled row stands: its place on the page of `./bench page`, its last measurement, and the list that measures it again."""
import glob
import os

import rows as rows_mod  # puts scripts/ on the path
from rows import ROOT

import render_dashboard as dash

SCHEDULE = os.path.join(ROOT, "ops", "dashboard-v1", "schedule.json")
MATRICES = os.path.join(ROOT, "matrices")
PLATFORM = {"Android": "android", "macOS": "mac", "iOS": "ios"}
SHOWN = 3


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


def scheduled(record):
    """["matrices/<file>:<line>, ..."]: the lists the schedule runs on this very device."""
    out = []
    for key, dev in dash.load_schedule(SCHEDULE).get("devices", {}).items():
        if dev.get("identifier") != record["device"]["modelIdentifier"]:
            continue
        parts = [(part, kind) for kind in ("split", "parts", "extra_cells", "monthly") for part in dev.get(kind) or [] if isinstance(part, dict)]
        for part, kind in parts + ([(dev, "")] if dev.get("cells") else []):
            line = line_of(record, os.path.join(os.path.dirname(MATRICES), part["cells"]), {key}) if part.get("cells") else None
            if line:
                out.append(f"{part['cells']}:{line}, on the schedule of the {dev.get('display') or key}" + (", once a month" if kind == "monthly" else ""))
    return out


def by_hand(record):
    """["matrices/<file>:<line>"]: the other lists that hold the row, the ones of the followed models first."""
    found = []
    for path in sorted(glob.glob(os.path.join(MATRICES, "*.cells")), key=lambda p: ("onchange" not in p and "weekly" not in p, p)):
        line = line_of(record, path)
        if line:
            found.append(f"matrices/{os.path.basename(path)}:{line}")
    return found


def lines(record, stored):
    runtime, backend, _ = rows_mod.arm(record["runtime"])
    processor = (backend or ("gpu" if record["device"].get("systemName") == "macOS" else "cpu")).upper()
    processor = {"XNNPACK": "CPU", "VULKAN": "GPU", "WEBGPU": "GPU", "QNN": "NPU"}.get(processor, processor)
    if stored.get("campaign"):
        out = [f"This row on the page of ./bench page: {rows_mod.device_name(record['device']['modelIdentifier'])}, {processor}, "
               f"{rows_mod.logical_model(record['model']['id'])}, {record['task']}. Last measured {stored['date']}."]
    else:
        out = ["This run is in no table of this repository."]
    lists = scheduled(record)
    if lists:
        return out + ["Measured again by " + "; ".join(lists[:SHOWN]) + ". When: ./bench dashboard-job auto --dry-run"]
    hand = by_hand(record)
    if hand:
        more = f" and {len(hand) - SHOWN} more" if len(hand) > SHOWN else ""
        return out + [f"No schedule measures it again. It is in {', '.join(hand[:SHOWN])}{more}, which a person starts with ./bench matrix."]
    return out + ["No list measures it again: a new number comes when somebody runs it."]

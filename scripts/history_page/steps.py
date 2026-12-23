"""The commands that look into one change: both versions again on a phone of the reader's own, which commits lie between them, and where the
time or the memory went. A command names a stored record or a line of a list that is there, so it runs as it is printed."""
import json
import os
import re
import shlex

import records
from names import own_build, version_name

DEVICES, SCHEDULE = (os.path.join(records.ROOT, *path) for path in (("android", "ddp", "devices.json"), ("ops", "dashboard-v1", "schedule.json")))

FOLDER = "Put the results folder of this page in place of <results>: the one with raw/ in it."


def commands(data, c):
    """[(what it tells, the command)] for a change on an Android phone. Empty for any other device: its commands stand with the runs."""
    now, before = c["point"], c["prev"]
    if now["platform"] != "android" or c["line"]["own"] or own_build(before["engine"]):
        return []
    metric, processor, versions = c["metric"], c["row"]["processor"], [version(p["engine"]) for p in (before, now)]
    of_lite, memory = now["arm"].startswith("litert-lm"), metric == "mem_peak_mb"
    files = [record(data, p, metric) for p in (before, now)]
    row, out = place(data, c), []
    if memory:
        out += [(f"Where the memory of one run with {version_name(p['engine'])} went: the load, the prompt or the reply.", f"./bench memory {file}")
                for p, file in zip((now, before), files[::-1]) if file]
    if versions[0] == versions[1]:
        return out
    if own := again(c, versions, processor):
        out.append(("Is it so on a phone of your own, on a USB cable? Both versions in turns, 1,024 tokens in and 256 out, with a verdict for the prompt "
                    "speed, the reply speed and the memory. It gets the programs and the model file.", own))
    phone = route(c["row"]["device"])
    if of_lite and row and phone:
        speed = {"prefill_tps": "prefill", "decode_tps": "decode"}.get(metric)
        search = f"./bench bisect {row} --good {versions[0]} --bad {versions[1]} --metric {speed or 'decode'} --route {phone}"
        out.append(("The commits between the two versions, library by library. Nothing is measured." +
                    (" The search for one commit goes by speed, so it is no help with memory." if memory else ""),
                    f"{search} --dry-run"))
    if not memory and files[1] and (of_lite and processor in ("CPU", "GPU") or now["arm"] == "llama.cpp" and processor == "CPU"):
        out.append(("Where the time goes in both versions, on a phone of your own of the same model, on a USB cable. It names the programs it "
                    "needs first.",
                    f"./bench profile {files[1]} --beside {versions[0]} --controls {2 if processor == 'CPU' else 3}"))
    return out


def version(engine):
    """The version as a command takes it: the recorded name, or the version where a commit was recorded."""
    return engine if re.match(r"[vb]\d", engine or "") else version_name(engine)


def again(c, versions, processor):
    """The line for ./bench versions with the very file of the row, None where that command has no such side: another program, an unpublished file."""
    now = c["point"]
    engine = "litert-lm" if now["arm"] in ("litert-lm-gpu", "litert-lm-cpu") else "llama.cpp" if now["arm"] in ("llama.cpp", "llama.cpp-gpu") else None
    tags = [tag.removesuffix("-pregpu").removesuffix("-snapdragon") for tag in versions]
    pattern = r"v\d+(\.\d+)+" if engine == "litert-lm" else r"b\d+"
    if not engine or not now["file"] or c["line"]["repo"].startswith("litert-local/") or not all(re.fullmatch(pattern, tag) for tag in tags):
        return None
    if [int(n) for n in re.findall(r"\d+", tags[0])] >= [int(n) for n in re.findall(r"\d+", tags[1])]:
        return None
    return f"./bench versions {tags[0]} {tags[1]} --model {shlex.quote(c['line']['repo'] + '/' + now['file'])} --backend {processor.lower()}"


def record(data, point, metric):
    """The record of the run whose number is nearest to the one shown, None where it is one line of a file."""
    runs = [run for run in point["all_runs"] if run[metric] and run["record"].endswith(".json")]
    if not runs or not point[metric]:
        return None
    near = min(runs, key=lambda run: abs(run[metric] - point[metric]))
    return shlex.quote(os.path.join(folder(data), near["record"]))


def folder(data):
    """The results folder as the reader types it. The path of another computer would be no help, and is not for a page others see."""
    results = data["folder"].results
    return "results" if os.path.realpath(results) == os.path.realpath(os.path.join(records.ROOT, "results")) else "<results>"


def place(data, c):
    """<list>:<line> of the row: in the list of this checkout where that line is the same today, else in the copy beside the records."""
    from news import list_row
    found = list_row(data["folder"], c["line"], c["point"])
    if not found:
        return None
    try:
        with open(os.path.join(records.ROOT, found["list"]), encoding="utf-8") as fh:
            same = [n for n, line in enumerate(fh, 1) if words(line) == words(found["row"])]
    except OSError:
        same = []
    if same:
        return f"{shlex.quote(found['list'])}:{found['line'] if found['line'] in same else same[0]}"
    sitting = c["point"]["sitting"]
    return shlex.quote(f"{folder(data)}/raw/{sitting}/list.cells") + f":{found['line']}" if sitting in data["folder"].copied else None


def words(line):
    return line.split("#", 1)[0].split()


def route(device):
    """adb:<key> for a phone that hangs on the reader's computer, ddp:<id> for a model only the lab has here, None for a phone in neither list."""
    pool = re.search(r"\(DDP ([^)]*)\)$", device)
    if pool:
        key = (load(DEVICES).get(pool[1]) or {}).get("scheduleKey")
        return f"adb:{key}" if key else f"ddp:{pool[1]}"
    return next((f"adb:{key}" for key, dev in load(SCHEDULE)["devices"].items() if dev.get("identifier") == device), None)


def load(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)

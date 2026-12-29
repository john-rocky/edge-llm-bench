#!/usr/bin/env python3
"""Measure the weekly list on this Mac: the device `this-mac` of `./bench cloud-week` (docs/weekly-on-your-mac.md).

`./bench cloud-week` decides when a week is due and calls plan(), fetch_all() and run() here.

It fetches the released program and the model files, waits until the Mac is quiet (quiet_mac.py), and starts the Mac
runner once per row or pair. A launch that other programs disturbed is set aside and taken again. Runtimes are compared only
inside one session, so a model is measured whole: one that was cut starts again from its first row the next time, and
the models that were finished are not repeated in the same week.

Each session writes <results>/raw/<date>-cloud-week-this-mac-mac/ with the records, SESSION.json (what ran, what did
not and why) and quiet_log.json (what the Mac did before and during each launch).
"""
import argparse
import contextlib
import datetime
import fcntl
import functools
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
import select
import shutil
import signal
import stat
import subprocess
import sys
import tarfile
import time
import zlib
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
from bench_common import atomic_write, matches_prompt  # noqa: E402
import answer_check  # noqa: E402
import bench_setup  # noqa: E402
import compare  # noqa: E402
import compare_screen  # noqa: E402
import drafters  # noqa: E402
import mac_beside  # noqa: E402
import mac_list  # noqa: E402
import mac_host_busy  # noqa: E402
import mac_program  # noqa: E402
import measured_files  # noqa: E402
import mlxlm_mac  # noqa: E402
import program_names  # noqa: E402
import model_files  # noqa: E402
import model_list  # noqa: E402
import quiet_mac  # noqa: E402
import release  # noqa: E402
import run_mac_matrix  # noqa: E402
import version_trigger  # noqa: E402
from settings import end_time, local_settings  # noqa: E402
from session import NO_PYTHON_MLX, bench_commit, less_of  # noqa: E402
from store import Folder, aside, local_doc, sync  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
DRAFTERS = ROOT / "models/drafters.json"
WORK = Path.home() / ".cache/edge-llm-bench/week"
DEVICE = "this-mac"
SCHEMA = "cloud-week-session.v1"  # scripts/cloud_week/week.py: one form for every device
# memory_share: the largest model file without a record of its memory that is started, as a share of this Mac's memory
# disk_gb, hours: what the model files of a week and its launches may take; the list is cut there, from its top
# keep_files: false deletes what this program downloaded for a model as soon as the model is measured
SETTINGS = {"start": "01:00", "end_by": "07:00", "disk_gb": 200, "hours": 6, "memory_share": mac_list.MEMORY_SHARE,
            "beside_models": 6, "keep_files": True, "quiet": {}}
SCHEDULED = "EDGE_LLM_BENCH_SCHEDULED"  # set by the schedule (schedule.py): keep to the hours of the settings
FETCHED = "fetched.json"      # in WORK: size and time of the model files that `fetch` wrote; keep_files deletes no other
TRIES = 3          # launches of one row that may be disturbed before it stays without a number
REST = 30          # seconds between two launches; a row's cooldown= replaces it
GATE_REST = 180    # ... before the one repeat of a launch whose own runs disagree (bench_matrix_mac.sh)
MARGIN = 0.1       # a model starts when its minutes and this share more fit before end_by
TORN = "the engine ended while it wrote a record"
GATE_AGAIN = ("HOT", "SPREAD", "COLLAPSE")
OVERHEAD = 5       # seconds the runner takes around a launch
LOOK = 0.5         # seconds between two looks at whether the runner is done
GPU_LOOK = 10      # seconds between two looks at who uses the GPU during a launch
ROOM = 2e9         # bytes of memory beside a file whose need no record gives
SPARE = 20e9, 100e9  # a download leaves a tenth of the disk free, at least and at most so many bytes
HELD_NIGHTS = 2    # sessions of a week in which a model may find too little free memory or disk
NOTES = ["LiteRT-LM's packed weights are deleted after each launch, so its load time and its peak memory are those of a "
         "first start. The speeds do not change by that."]
GIB = mac_list.GIB
TAGS = {"litert-lm": r"v[0-9]+\.[0-9]+\.[0-9]+", "llama.cpp": r"b[0-9]+"}
PROGRAM_ERRORS = (OSError, EOFError, HTTPException, tarfile.TarError, zlib.error, bench_setup.Stop, *release.NO_FORM)


def python_driver(runtime, opts):
    return runtime in ("mlx-lm", "mlx-vlm") or (runtime == "llama.cpp" and "drafter" in opts)


def long_tokens(row):
    """Nominal length of a Python driver's input above 2,048 tokens."""
    _, runtime, _, task, *_ = row.split()
    if python_driver(runtime, options(row)) and task in mlxlm_mac.TASKS and task.startswith("long-context-"):
        tokens = int(task.split("-")[2])
        if tokens > 2048:
            return tokens
    return 0


class Item:
    """One model of the list with its rows and files."""

    def __init__(self, tracked):
        self.name, self.base = tracked["name"], tracked["base"]
        self.rows, self.files = [], []
        self.planned = {}  # (runtime, model_id) or an excluded row -> planned sha256
        self.needs = {}  # runtime -> GiB of memory its file held in the records
        self.launch_seconds = mac_list.SECONDS.get(self.base)
        self.out = {}  # runtime -> why this Mac does not start its file
        self.later = ""  # why its files or its minutes do not fit the current limits

    def fit(self, memory, share):
        """Leave out the files that are too large for this Mac."""
        for file in self.files:
            if reason := mac_list.too_large(file["bytes"], self.needs.get(file["runtime"]), memory, share):
                self.out[file["runtime"]] = reason
        self.files = [f for f in self.files if f["runtime"] not in self.out]

    def why_not(self, row):
        """Why a row is not measured on this Mac, or ""."""
        reason = options(row).get("exclude")
        if reason:
            return mac_list.in_words(reason)
        if row.split()[1] == "llama.cpp" and "drafter" in options(row) and "llama-server" in self.out:
            return self.out["llama-server"]
        return self.out.get(row.split()[1], "")

    def skipped(self, row, reason):
        """A launch left out, with the content that was planned where known."""
        return {"row": row, "state": "left out", "reason": reason, "planned_sha256": self.planned.get(row, self.planned.get(tuple(row.split()[1:3]), ""))}

    def memory(self, row):
        """Bytes of memory that must be free before a launch. Without a record, half of the Mac's memory is enough to try:
        a small Mac never has a large file and more free, and `trial` tells whether it runs."""
        runtime = row.split()[1]
        size = next(f["bytes"] for f in self.files if f["runtime"] == runtime)
        base = self.needs[runtime] * GIB if runtime in self.needs else min(size + ROOM, compare.memory_bytes() / 2)
        tokens = long_tokens(row)
        # Allow extra room for the growing KV cache and prefill buffers. The exact need is model-dependent.
        return int(base) + tokens * 256 * 1024

    def seconds(self, row):
        """What a row takes on an M4 Max with its rests; a smaller Mac needs longer (docs/weekly-on-your-mac.md)."""
        launch = self.launch_seconds or 10 + 3 * max((f["bytes"] for f in self.files), default=0) / 1e9
        opts = options(row)
        tokens = long_tokens(row)
        if tokens:
            launch += (int(opts.get("runs", 4)) + 1) * (tokens - 2048) / 512
        seconds = launch + int(opts.get("cooldown", REST)) + OVERHEAD
        if "beside" in opts:
            seconds *= launches(row) - 1
        return seconds

    def minutes(self):
        return sum(self.seconds(row) for row in self.rows if not self.why_not(row)) / 60


# ---------------------------------------------------------------- the list and the settings
def options(row):
    return dict(o.split("=", 1) for o in row.split()[4:])


def second_suffix(twin):
    return f"_beside{mac_beside.slug_of(options(twin)['beside'])}"


def launches(row):
    """The first launch and every turn that follows it in a pair."""
    _, runtime, _, task, *_ = row.split()
    return 1 + len(mac_beside.turns(runtime, task, options(row).get("backend", "")))


def mac_settings(settings):
    """The part of cloud-week.json for this Mac, and the list it measures."""
    out = local_settings(settings, DEVICE, SETTINGS)
    if type(out["beside_models"]) is not int or out["beside_models"] < 0:
        raise ValueError(f"{DEVICE}: beside_models is a whole number from 0 up")
    if type(out["keep_files"]) is not bool:
        raise ValueError(f"{DEVICE}: keep_files is true or false")
    path = Path((settings.get("lists") or {}).get(DEVICE) or mac_list.CELLS).expanduser()
    return out, path if path.is_absolute() else ROOT / path


def newest_tables(path, where, fetch):
    """Check that the list and the tables at this commit can make every row, including the anchor."""
    for name in ("tracked-models.json", "file-bits.json"):
        (path.parent / name).write_bytes(fetch(f"{where}/models/{name}", sure=True))
    if not any("drafter" in options(row) for row in run_mac_matrix.mac_rows(path)):
        read_list(path, newest=True)
        return {}
    drafter_path = path.parent / DRAFTERS.name
    drafter_path.write_bytes(fetch(f"{where}/models/{DRAFTERS.name}", sure=True))
    _, items, catalog = read_list(path, newest=True)
    table = drafters.load_table(drafter_path)
    litert = table.get("litert-lm", {})
    helpers = [m["id"] for m in catalog.get("litert-lm", ())
               if litert.get(m["hfRepoId"], {}).get(m["primaryFile"], {}).get("where") == "inside"]
    helpers.extend("llama.cpp " + file["model_id"] for item in items for file in item.files if file.get("where") == "inside")
    write_json(path.parent / "helpers.json", helpers)
    return {"mac_week": helpers, "drafter_table": table}


def read_list(path, newest=False):
    """(the anchor row or "", [Item], the catalog the program reads) of a cells file."""
    data = json.loads((path.parent / "tracked-models.json").read_text()) if newest else model_list.load()
    known = json.loads((path.parent / "file-bits.json" if newest else model_files.BITS_FILE).read_text())
    compiled = model_list.compiled_ids()
    models, tracked = {m["base"]: m for m in data["models"]}, {}
    for model in data["models"]:
        for file in map(model_list.mac_content, model["files"]):
            if file["runtime"] in model_files.RUNTIMES:
                tracked.setdefault((file["runtime"], model_list.catalog_id(file, compiled)), (model, file))
    anchor, anchor_file, items, catalog, seen = "", None, {}, {}, {}
    helpers = None
    for row in run_mac_matrix.mac_rows(path):
        _, runtime, mid, task, *_ = row.split()
        opts = options(row)
        if "beside" in opts:  # this week chooses its own release after the files have been fitted
            continue
        if "exclude" in opts and mid in models:  # a runtime without a file: its row names the model alone
            items.setdefault(mid, Item(models[mid])).rows.append(row)
            continue
        python_mlx = runtime in ("mlx-lm", "mlx-vlm")
        key = ("mlx-swift" if python_mlx else runtime, mid)
        listed = tracked.get(key)
        if runtime == "litert-lm-python":
            listed = next(((m, dict(f, runtime=runtime)) for m, f in tracked.values()
                           if (f["runtime"], f["repo"], f["file"], f["revision"]) ==
                           ("litert-lm", mid, opts.get("file"), opts.get("revision"))), None)
        helper = opts.get("drafter-file")
        inside = runtime == "llama.cpp" and "drafter" in opts and not helper
        if (inside or helper) and helpers is None:
            helpers = drafters.load_table(path.parent / DRAFTERS.name if newest else DRAFTERS)
        if inside:
            listed = drafters.inside_gguf(mid, listed, data["models"], helpers)
        if not listed:
            if newest:
                raise ValueError(f"no file for {runtime} {mid} in tracked-models.json")
            # a list that is newer than this checkout: the other models are measured, and this one says why not
            item = items.setdefault(mid, Item({"name": mid, "base": mid}))
            item.rows.append(row)
            item.out[runtime] = "this checkout does not know the file (docs/model-list.md), git pull may help"
            continue
        model, file = listed
        named = opts.get("file")
        other = file
        if named and named != file["file"]:
            # The program keeps a compiled entry even when the extra catalog repeats its id.
            other = next((f for f in map(model_list.mac_content, model["files"])
                          if (f["runtime"], f["repo"], f["file"]) == (key[0], file["repo"], named)), None)
        if "exclude" in opts:
            item = items.setdefault(model["base"], Item(model))
            item.rows.append(row)
            item.planned[row] = other["sha256"] if other else ""
            continue
        if other is not file:
            if not other or mid in compiled.values():
                raise ValueError(f"{mid}: cannot run file={named}. The catalog names {file['file']}")
            file = other
        if (runtime, mid) in seen and seen[runtime, mid] != file["file"]:
            raise ValueError(f"{mid}: one catalog id cannot run both {seen[runtime, mid]} and {file['file']}")
        if newest and (not re.fullmatch("[0-9a-f]{40}", file["revision"]) or not re.fullmatch("[0-9a-f]{64}", file["sha256"])
                       or file["bytes"] <= 0 or file["shards"] < 1 or Path(file["file"]).is_absolute()
                       or ".." in Path(file["file"]).parts):
            raise ValueError(f"bad file for {mid} in tracked-models.json")
        if runtime == "mlx-vlm" and opts.get("revision") != file["revision"]:
            raise ValueError(f"{mid}: mlx-vlm revision= differs from tracked-models.json")
        if python_mlx:
            file = dict(file, runtime=runtime)
        # Only the Python server opens an unlisted GGUF. It reads the bits after staging.
        if key in tracked and (runtime, mid) not in seen:
            seen[runtime, mid] = file["file"]
            fields = {"id": mid, "displayName": f"{model['name']} ({runtime})", "hfRepoId": file["repo"],
                      "quantization": model_list.quant_label(file, known), "primaryFile": file["file"],
                      "hfFilePatterns": model_list.catalog_patterns(file), "onDiskSizeMB": round(file["bytes"] / 1e6)}
            if model["params_b"]:
                fields["parameterCountB"] = model["params_b"]
            if runtime != "mlx-swift" and not python_mlx and model["thinking"] is not None:
                fields["chatTemplateThinking"] = model["thinking"]
            catalog.setdefault(runtime, []).append(fields)
        selected = {**file, "model_id": mid, "ref": model_list.ref_of(file)}
        if opts.get("anchor") == "1":
            anchor, anchor_file = row, selected
            continue
        item = items.setdefault(model["base"], Item(model))
        item.rows.append(row)
        item.planned[runtime, mid] = file["sha256"]
        if all((f["runtime"], f["model_id"]) != (runtime, mid) for f in item.files):
            item.files.append(selected)
            if held := mac_list.HELD.get(model_list.ref_of(file)):
                item.needs[runtime] = held
        if runtime in ("mlx-swift", "mlx-vlm", "llama.cpp") and helper:
            if runtime == "llama.cpp":
                draft = drafters.gguf_helper(file["repo"], helper, helpers, file["file"])
                if not any(f["ref"] == draft["ref"] for f in item.files):
                    item.files.append(draft)
                continue
            if not (entry := helpers.get(runtime, {}).get(mid, {}).get(helper)):
                raise ValueError(f"{helper} is not a helper for {mid} in models/drafters.json")
            if all((f["runtime"], f["ref"]) != (runtime, helper) for f in item.files):
                item.files.append({**entry, "runtime": runtime, "repo": helper, "file": "", "model_id": helper, "ref": helper})
    if not items:
        raise ValueError(f"{path.name} has no mac rows")
    for item in items.values():
        item.anchor = anchor_file if anchor_file and anchor_file not in item.files else None
    return anchor, list(items.values()), catalog


def once(files):
    """Each file once: the two packages of MLX, or a model and the anchor, can share one folder."""
    return list({f["ref"]: f for f in files}.values())


def staging_files(files):
    """The Python tools load the same folder format as MLX Swift."""
    return once(dict(f, runtime="mlx-swift") if f["runtime"] in ("mlx-lm", "mlx-vlm") else f for f in files)


def without_python_mlx(items):
    """`./bench setup` does not make the environment of MLX's Python package. A Mac where nobody made it leaves those rows out; one that
    is there and is not the registered one fails in the runner."""
    entry, _ = mlxlm_mac.load_entry(ROOT / "environment.lock.json", None, "")
    if os.environ.get("MLXLM_PYTHON") or os.path.lexists(os.path.expanduser(entry["venv"])):
        return
    for item in items:
        if any(f["runtime"] == "mlx-lm" for f in item.files):
            item.out["mlx-lm"] = NO_PYTHON_MLX
            item.files = [f for f in item.files if f["runtime"] != "mlx-lm"]


# ---------------------------------------------------------------- what was done before
def sessions(raw, run):
    """The sessions of one weekly run on this Mac, oldest first: [(folder, SESSION.json)]. run=None: of every run."""
    out = []
    for path in sorted(Path(raw).glob(f"*-cloud-*-{DEVICE}-*/SESSION.json")):
        with contextlib.suppress(OSError, ValueError):
            session = json.loads(path.read_text())
            if session.get("schema") == SCHEMA and session.get("device") == DEVICE and run in (None, session["run"]):
                out.append((path.parent, session))
    return sorted(out, key=lambda pair: pair[1]["started"])


def accounted(job):
    """Each row has its own number or a written reason, in list order."""
    return (len(job["rows"]) == len(job["launches"]) and
            all(line["row"] == row and (line["state"] == "measured" or line.get("reason"))
                for row, line in zip(job["rows"], job["launches"])))


def weekly_limit(job):
    """The reason a skipped model can return if the week's limits change."""
    if job["state"] == "skipped":
        return next((line["reason"] for line in job["launches"]
                     if line.get("reason", "").endswith((" (disk_gb)", " (hours)"))), "")
    return ""


def still_open(items, before):
    """The models that still need a sitting, including those that now fit the week's limits."""
    jobs = [job for _, session in before for job in session["jobs"]]
    settled, limited = set(), set()
    for job in jobs:
        if job["state"] in ("complete", "skipped", "failed") and accounted(job):
            (limited if weekly_limit(job) else settled).add(job["base"])
    held = [job["base"] for job in jobs if job.get("held")]
    return [item for item in items if item.base not in settled and held.count(item.base) < HELD_NIGHTS
            and (item.base not in limited or not item.later)]


def open_rows(items):
    return sum(1 for item in items for row in item.rows if not item.why_not(row))


def write_json(path, value, *, durable=False):
    with atomic_write(path, "w") as stream:
        json.dump(value, stream, indent=1, ensure_ascii=False)
        stream.write("\n")
        if durable:
            sync(stream)


def set_aside(files, mark):
    """Rename captures so that no reader counts them; they stay in the folder."""
    for file in files:
        target, n = file.with_name(f"{file.name}.{mark}"), 1
        while target.exists():
            n += 1
            target = file.with_name(f"{file.name}.{mark}{n}")
        file.rename(target)


def whole(capture):
    """Is every record of the file complete? An engine that is ended while it writes leaves half a line."""
    try:
        return all(isinstance(json.loads(line), dict) for line in capture.read_text().splitlines())
    except ValueError:
        return False


def low_power(captures):
    """Do the records say Low Power Mode was on? They ask macOS itself; `pmset` has other words for it on some Macs."""
    records = (json.loads(line) for file in captures for line in file.read_text().splitlines())
    return any((record.get("device") or {}).get("isLowPowerModeEnabled") for record in records)


def no_names(folder, *, durable=False):
    """The folder may be shown to others: in what the programs printed, the path of the home folder becomes ~."""
    home = str(Path.home()).encode()
    for file in folder.rglob("*"):
        if file.suffix in (".log", ".txt", ".json") and file.is_file() and home in (data := file.read_bytes()):
            if durable and file.name == "SESSION.json":
                with atomic_write(file, "wb") as stream:
                    stream.write(data.replace(home, b"~"))
                    sync(stream)
            else:
                file.write_bytes(data.replace(home, b"~"))


def summed(session):
    """Fill in what follows from the jobs: the counts, and why a row has no number."""
    jobs = session["jobs"]
    without = [{"row": line["row"], "reason": line["reason"]} for job in jobs for line in job["launches"]
               if line["state"] != "measured"]
    without += [{"row": row, "reason": job["reason"]} for job in jobs if job["state"] == "left"
                for row in job["rows"]]
    states = [job["state"] for job in jobs]
    notes = [{"row": line["row"], "note": line["note"]} for job in jobs for line in job["launches"] if "note" in line]
    session.update(rows_planned=sum(len(job["rows"]) for job in jobs), rows_without_number=without, rows_with_note=notes,
                   rows_with_records=sum(line["state"] == "measured" for job in jobs for line in job["launches"]),
                   admitted="complete" in states and not session["problem"])
    gaps = any(line["state"] in ("failed", "disturbed") for job in jobs for line in job["launches"])
    session["state"] = ("partial" if "left" in states or session["admitted"] and gaps else
                        "failed" if not session["admitted"] and set(states) != {"skipped"} else "complete")


def repair_sessions(raw, say):
    for path in sorted(Path(raw).glob(f"*-cloud-*-{DEVICE}-*mac/SESSION.json")):
        try:
            local_doc(path)
        except ValueError:
            for record in path.parent.glob("*.jsonl"):
                aside(record, say, "records without a readable session")
            aside(path, say, "unreadable session")


def close_ended(raw, *, local=False):
    """A session that a power cut or a kill ended wrote no end: set its unfinished model aside and close it."""
    for folder, session in sessions(raw, None):
        if session["ended"]:
            continue
        kept = {name for job in session["jobs"] if job["state"] != "running" for name in job["captures"]}
        set_aside([f for f in folder.glob("*.jsonl") if f.name not in kept | {session["mac"]["anchor"]}], "cut")
        if "look" in session:
            import mac_look
            set_aside([f for f in (folder / "beside").glob("*.jsonl") if str(f.relative_to(folder)) not in kept], "cut")
            mac_look.reject_incomplete(folder)
        for job in session["jobs"]:
            if job["state"] in ("running", "waiting"):
                job.update(state="left", captures=[], launches=[], reason="the session was ended (power, or a kill)")
        session["ended"] = session["started"]
        if local:
            session["interrupted"] = True
        summed(session)
        write_json(folder / "SESSION.json", session, durable=local)
        no_names(folder, durable=local)
    if WORK.is_dir():
        for left in WORK.iterdir():
            if left.is_dir() and not left.is_symlink():
                run_mac_matrix.remove_staged(left.resolve())


# ---------------------------------------------------------------- before a model
def folder_on_disk(path):
    """The nearest folder that exists, to ask how much its disk has free."""
    path = Path(path)
    while not path.is_dir():
        path = path.parent
    return path


def disk_short(item, absent, planned=None):
    """Why the disk is too full, or "". PLANNED carries what the earlier models of a plan leave on each disk, and the most any of
    them needs: their files stay, their caches are removed."""
    hub, work = folder_on_disk(compare.hub_cache()), folder_on_disk(WORK)
    files = sum(f["bytes"] for f in absent)
    caches = compare.cache_need(item.files)[1]
    needs = {hub: (files, 0, " on the download disk"), work: (0, caches, " on the cache disk")}
    if hub.stat().st_dev == work.stat().st_dev:
        needs = {hub: (files, caches, "")}
    reason = ""
    for folder, (stays, passes, where) in needs.items():
        disk = shutil.disk_usage(folder)
        spare = min(max(SPARE[0], disk.total / 10), SPARE[1]) if absent else compare.SPARE_BYTES
        earlier, peak, _ = (planned or {}).get(folder, (0, 0, where))
        need = earlier + stays + passes
        if planned is not None:
            planned[folder] = earlier + stays, max(peak, need + spare), where
        if not reason and disk.free < need + spare:
            detail = (f"the files up to this model, its caches, and {spare / 1e9:.0f} GB that stay free" if planned is not None else
                      f"{files / 1e9:.1f} GB to download, caches, and {spare / 1e9:.0f} GB that stay free")
            reason = f"the disk has {disk.free / 1e9:.1f} GB free and {(need + spare) / 1e9:.1f} GB are needed: {detail}"
            if planned is None:
                break
    return reason


def away(files, say):
    """The reason when a model file lies on a disk that is not connected, or "". The results may be passed on, so only the
    log has the name that the owner gave the disk."""
    for file in files:
        if disk := measured_files.missing_volume(compare.snapshot(file) / (file["file"] or "config.json")):
            say(f"  not connected: the disk {Path(disk).name}")
            return f"{file['ref']} lies on a disk that is not connected"
    return ""


def in_cache(file):
    """What lies in the Hub's cache of a model's files: {path: [bytes, time]}, with [] for a link or a folder."""
    folder, found = compare.snapshot(file), {}
    for path in [folder / name for name in model_list.shards(file)] if file["file"] else folder.glob("*"):
        with contextlib.suppress(OSError):
            info = path.lstat()
            found[str(path)] = [info.st_size, info.st_mtime_ns] if stat.S_ISREG(info.st_mode) else []
    return found


def fetched():
    try:
        known = json.loads((WORK / FETCHED).read_text())
    except (OSError, ValueError):
        known = {}
    return known if isinstance(known, dict) else {}


def remember(known):
    with contextlib.suppress(OSError):      # a full disk: a file that is not noted stays
        WORK.mkdir(parents=True, exist_ok=True)
        write_json(WORK / FETCHED, known)


def fetch(absent, say):
    """Download what is not here. -> why it did not work, or ""."""
    for file in absent:
        say(f"Fetching {file['ref']} ({file['bytes'] / 1e9:.1f} GB)")
        before = in_cache(file)
        try:
            compare.fetch_published(file)
        except (OSError, HTTPException) as exc:
            if getattr(exc, "errno", None) in bench_setup.FULL:
                return "the disk is full"
            return bench_setup.network_reason(exc, file["ref"], "./bench cloud-week")
        except ValueError as exc:
            return str(exc)
        finally:
            if new := {path: info for path, info in in_cache(file).items() if path not in before}:
                remember({**fetched(), **new})
    return ""


def delete_fetched(files, needed, say):
    """Delete what `fetch` wrote of these models and none of `needed` opens, and the folders that are empty then. A file that changed
    since stays."""
    known, needed = fetched(), {path for file in needed for path in in_cache(file)}
    for file in files:
        gone = [path for path, info in in_cache(file).items() if info and known.get(path) == info and path not in needed]
        for path in gone:
            with contextlib.suppress(OSError):      # a disk can go meanwhile
                Path(path).unlink()
                del known[path]
        if gone:
            say(f"Deleted {file['ref']}, {file['bytes'] / 1e9:.1f} GB (keep_files is false)")
            remember(known)
            with contextlib.suppress(OSError):  # another file lies there
                for folder in Path(gone[0]).parents:
                    if folder == compare.hub_cache():
                        break
                    folder.rmdir()


def remaining(items, before, keep_files, say):
    """Check all nights, including models held twice or saved just before a kill."""
    left = still_open(items, before)
    if not keep_files and len(left) < len(items):
        needed = [item.anchor for item in items if item.anchor]
        done = []
        for item in items:
            (needed if item in left else done).extend(item.files)
        delete_fetched(once(done), needed, say)
    return left


def checked_model_files(files):
    """The model files stage_models verified, with their published addresses when they have them."""
    lines = []
    for file in files:
        if not (sha := file.get("capture_sha256")):
            continue
        local = "local" in file
        lines.append({"runtime": file["runtime"], "model_id": file["model_id"],
                      "repo": "" if local else file.get("repo") or "",
                      "revision": "" if local else file.get("revision") or "",
                      "file": Path(file["file"]).name if local else file["file"],
                      "sha256": sha, "bytes": file["bytes"]})
    return lines


def runner_env(folder, models, catalog):
    """The environment of the runner: this program, and only the model files that were checked."""
    home = models / ".home"
    hub = home / ".cache/huggingface/hub"
    env = {k: v for k, v in os.environ.items() if k not in ("BENCH_RAW_ROOT", "FORCE", "RUNS", "BENCH_LOOK_FD", "BENCH_MAC_LOOK")}
    env.update(kv.split("=", 1) for kv in mac_program.runner_env(mac_program.find(ROOT)))
    if compare.caches_with_the_models():
        env["BENCH_LITERT_CACHE_DIR"] = str(models / compare.CACHES)
    env.update(BENCH_EXTRA_CATALOG=str(catalog), BENCH_MODELS_DIR=str(models), HF_HUB_CACHE=str(hub),
               HF_HOME=str(hub.parent), BENCH_MODEL_HOME=str(home), HF_HUB_OFFLINE="1", ROUNDS="1", GATE_RETRY="0",
               CAMPAIGN=folder.name, BENCH_OUT_DIR=str(folder))
    return env


def runner_rests(row, twin):
    """Does the runner rest by itself before it measures this row? It does after the pass that writes LiteRT-LM's weight cache, which
    it makes for a row without a second program (bench_matrix_mac.sh, weight_cache_ours). A rest before that pass, too, gave these
    rows two."""
    _, runtime, _, task, *_ = row.split()
    return (runtime == "litert-lm" and not twin and options(row).get("backend") != "npu"
            and not task.startswith(("asr-rtf-", "vl-", "tts-rtf-")) and os.environ.get("BENCH_LITERT_CACHE_KEEP") != "1")


# ---------------------------------------------------------------- a session
class Session:
    """One run of the list into one campaign folder."""

    def __init__(self, mac, limits, until, folder, session, say, tell, chosen, *, durable=False):
        self.mac, self.limits, self.until, self.folder = mac, limits, until, folder
        self.session, self.say, self.tell, self.log = session, say, tell, []
        self.work = WORK / folder.name
        self.durable = durable
        self.choice = session["mac"]["release"]
        self.failed_new, self.gave = "", False      # did the new program, running alone, give a number in this session?
        self.pace, self.extra = chosen["pace"], {}
        self.retries, self.keep_files = [], chosen.get("keep_files", True)
        if "helpers" in chosen:
            self.extra["BENCH_WEEK_MAC_DRAFTERS"] = str(chosen["helpers"])
            self.extra[drafters.WEEK_TABLE] = str(chosen["helpers"].with_name(DRAFTERS.name))
        if self.choice["tag"] and not self.choice.get("fallback"):
            self.extra["BENCH_RELEASES_INDEX"] = str(chosen["index"])
            if self.choice["mode"] == "beside":
                session["engines"].setdefault("litert-lm", []).append(self.choice["tag"])
            else:
                self.new = chosen["program"]
                session["engines"] = {name: [v] for name, v in mac_program.versions(self.new / "engine-pins.json").items()}

    def alone(self):
        return self.choice["mode"] == "alone" and not self.choice.get("fallback")

    def unproved(self):
        """Has the new program, running alone, given no number yet? Then a failure sends the week back to the pinned one. Once it measured a
        row, a model that it cannot run is a result like any other."""
        return self.alone() and not self.gave

    def save(self):
        write_json(self.folder / "SESSION.json", self.session, durable=self.durable)
        write_json(self.folder / "quiet_log.json", self.log)

    def captures(self):
        return set(self.folder.glob("*.jsonl"))

    @contextlib.contextmanager
    def readings(self, env):
        """For a pair the runner signals the two ends of each launch. It waits for our answer on its input."""
        if "BENCH_MAC_LOOK" not in env:
            yield None, {"stdin": subprocess.DEVNULL}
            return
        read, write = os.pipe()
        with os.fdopen(read, "rb") as events, os.fdopen(write, "wb"):
            env["BENCH_LOOK_FD"] = str(write)
            yield events, {"stdin": subprocess.PIPE, "pass_fds": (write,)}

    def run_rows(self, row, twin, env):
        return self.start_runner(row + ("\n" + twin if twin else ""), env)

    def start_runner(self, row, env):
        """One call of the Mac runner for one row or pair -> the reading after it, with the programs that used the GPU meanwhile
        and are gone. It gets a session of its own, so `end_session` finds the engine too: gtimeout puts it into a
        process group of its own."""
        cells = self.work / "row.cells"
        # The week gives the runner one row or a release pair, never a whole group in turns.
        cells.write_text("".join(" ".join(word for word in line.split() if not word.startswith("turns=")) + "\n"
                                 for line in row.splitlines()))
        gpu, looked = {}, time.monotonic()
        with (self.folder / "runner.log").open("a") as log, self.readings(env) as (events, pipes):
            process = subprocess.Popen(["bash", str(ROOT / "scripts/bench_matrix_mac.sh"), "run", str(cells)], cwd=ROOT,
                                       env={**env, "BENCH_LIST_LAID": "1"},     # list.cells has the week's rows already (scripts/list_copy.py)
                                       **pipes, stdout=log, stderr=subprocess.STDOUT,
                                       start_new_session=True)
            try:
                while True:
                    if events:
                        if select.select([events], [], [], LOOK)[0]:
                            self.reading(events.read(1), gpu)
                            gpu.clear()
                            process.stdin.write(b"go\n")
                            process.stdin.flush()
                        elif process.poll() is not None:
                            self.runner_code = process.returncode
                            break
                    else:
                        with contextlib.suppress(subprocess.TimeoutExpired):
                            self.runner_code = process.wait(LOOK)
                            break
                    if time.monotonic() - looked >= GPU_LOOK:
                        gpu.update(self.mac.gpu())
                        looked = time.monotonic()
            except BaseException:
                if left := compare_screen.end_session(process):
                    self.say(left)
                raise
            finally:
                if process.stdin:
                    process.stdin.close()
                self.names_aside()
        now = self.mac.read()
        return now._replace(gpu={**gpu, **now.gpu})

    def names_aside(self):
        """The runner writes the exact names of other programs beside its records. Here they go where this run's own log names them:
        raw/ is what somebody passes on, and it may lie in no checkout that ignores the file."""
        exact, log = self.folder / program_names.LOCAL_LOG, self.folder.parent.parent / "log"
        with contextlib.suppress(OSError):
            if exact.is_file():
                log.mkdir(exist_ok=True)
                with (log / exact.name).open("a", encoding="utf-8") as stream:
                    stream.write(exact.read_text(encoding="utf-8", errors="replace"))
                exact.unlink()

    def printed(self, start):
        """What the runner printed since byte `start` of its log."""
        with (self.folder / "runner.log").open("rb") as log:
            log.seek(start)
            return log.read().decode(errors="replace")

    def last_words(self, start):
        """Why the launch whose output begins at byte `start` of the log wrote no record."""
        lines = self.printed(start).split("=== campaign dir:", 1)[0].splitlines()
        # The runner prints its own summary after the program and lists earlier failures too.
        code = f"the runner ended with code {self.runner_code}" if self.runner_code else "the launch wrote no record and gave no reason"
        said = []
        for line in reversed(lines):
            if line.startswith("=== CELL "):
                break
            if line.startswith("the program ended with code "):
                code = line
            elif line.strip() and not line.startswith(("===", "REFUSED ", "leg mark ", "dropped a weight cache:",
                                                           "this launch wrote the weight cache itself:", "INFO: [")):
                said.append(line.strip())
        # MLX prints the notes of a compiler and a place in its source below the error itself.
        return next((line for line in said if "Fatal error: " in line), said[0] if said else code)[:300]

    def gate(self, capture, runs, basis):
        ran = subprocess.run([sys.executable, str(ROOT / "scripts/cell_gate.py"), "--basis", basis,
                              "--runs", str(runs), "--jsonl", str(capture)], capture_output=True, text=True)
        return ran.stdout.strip() or "SHORT 0"

    def flag(self, text):
        with (self.folder / "FLAGGED.txt").open("a") as stream:
            stream.write(text + "\n")

    def pinned(self, why, env=None):
        """The new program gave no number. Use the pin for the rest of the run."""
        fallback(self.choice, why)
        self.say(self.choice["fallback"])
        self.session.setdefault("less", []).append(self.choice["fallback"])
        program = mac_program.find(ROOT)
        if env is not None:
            env.update(kv.split("=", 1) for kv in mac_program.runner_env(program))
        self.session["engines"] = {name: [v] for name, v in mac_program.versions(program.pins).items()}

    def pair(self, twin, capture):
        tag = options(twin)["beside"]
        pairs = mac_beside.read_json(self.folder / "beside_pairs.json", {}).get("pairs", [])
        return next((p for p in reversed(pairs) if capture and p["slug"] == capture.stem and p["tag"] == tag), {})

    def refusal(self, twin, capture):
        """Read the runner's decision for this pair, including a refusal before it wrote a pair entry."""
        pair = self.pair(twin, capture)
        if pair and not pair["counts"]:
            return pair["reason"], pair["detail"], pair.get("failed") == "new"
        tag = options(twin)["beside"]
        name = " ".join(twin.split()[1:4]) + f" beside={tag}"
        path = self.folder / "BESIDE.txt"
        prefix = f"REFUSED {name} reason="
        for text in reversed(path.read_text().splitlines() if path.exists() else []):
            if text.startswith(prefix):
                word, _, detail = text[len(prefix):].partition(" ")
                return word, detail, word == "program-failed"
        return "missing", "the second program wrote no record", bool(capture)

    def measure(self, row, env, need, twin="", seconds=0):
        """One runner call per attempt. Only mac_beside decides whether a second capture counts."""
        line, capture = self.launch(row, env, need, twin, seconds)
        if not twin:
            self.gave = self.gave or line["state"] == "measured"
            if self.unproved() and line["state"] == "failed":
                if capture:
                    set_aside([capture], "cut")
                self.pinned(line["reason"], env)
                return [self.launch(row, env, need, seconds=seconds)]
            return [(line, capture)]
        second = {**line, "row": twin}
        other = mac_beside.capture(self.folder, capture.stem, options(twin)["beside"]) if capture else None
        if not other or not other.is_file():
            other = None
            if line["state"] != "disturbed":
                word, detail, failed = self.refusal(twin, capture)
                second = {"row": twin, "state": "failed", "refusal": word, "reason": detail}
                if failed:
                    self.failed_new = detail  # mac_beside stops a program that fails repeatedly
        return [(line, capture), (second, other)]

    def launch(self, row, env, need, twin="", seconds=0):
        """Wait for quiet, run the unit and check the first capture as for an ordinary row."""
        _, runtime, mid, task, *_ = row.split()
        opts = options(row)
        driver = python_driver(runtime, opts)
        rest, disturbed, first_gate, tries, spent = int(opts.get("cooldown", REST)), [], "", 0, 0
        if runner_rests(row, twin):
            rest = min(rest, quiet_mac.WINDOW)
        while True:
            start, seen = quiet_mac.wait(self.mac, self.limits, rest, need, self.until, self.say, self.tell)
            if (twin or long_tokens(row)) and self.mac.clock() + seconds > self.until:
                raise quiet_mac.TimeUp("the pair would pass end_by" if twin else "the row would pass end_by")
            before, log = self.captures(), self.folder / "runner.log"
            legs = set((self.folder / "beside").glob("*.jsonl")) if twin else set()
            tries, logged = tries + 1, log.stat().st_size if log.exists() else 0
            half = {"off": " without the helper", "on": " with the helper", "adaptive": " with the helper, adaptive"}.get(opts.get("drafter"), "")
            self.say(f"{runtime} {mid} {task}{half}" + (f" (launch {tries})" if tries > 1 else ""))
            end = self.run_rows(row, twin, env)
            spent += round(end.awake - start.awake) + rest
            fresh = sorted(self.captures() - before)
            torn = [f for f in fresh if not whole(f)]
            why, told = (quiet_mac.disturbed(start, end, self.limits, named=named) for named in (False, True))
            for file in fresh if not torn else ():      # all of them; the runner's own list has only those that one look finds
                mac_host_busy.merge_conditions(file, {"busyCoresBeforeLaunch": round(seen.cores, 3)})
            later = set((self.folder / "beside").glob("*.jsonl")) - legs if twin else set()
            if not why and not torn and low_power([*fresh, *(f for f in later if whole(f))]):
                why = told = ["Low Power Mode was on"]
            suffix = second_suffix(twin) if twin else ""
            for current in filter(None, (row, twin)):
                files = [f.name for f in fresh if not twin or f.stem.endswith(suffix) == (current == twin)]
                self.log.append({"row": current, "launch": tries, "before": quiet_mac.record(seen, start),
                                 "during": quiet_mac.record(quiet_mac.load(start, end), end),
                                 "disturbed": why, "capture": files})
            done = {"row": row, "launches": tries, "disturbed": len(disturbed)}
            if why:
                disturbed.append("; ".join(why))
                done["disturbed"] = len(disturbed)
                set_aside(fresh, "disturbed")
                set_aside(later, "disturbed")
                self.say(f"  set aside: {'; '.join(told)}")
                if len(disturbed) == TRIES:
                    return {**done, "state": "disturbed", "reason": disturbed[-1]}, None
                continue
            if twin and torn:
                # A cut second capture cannot take a whole pinned capture with it.
                damaged = [f for f in torn if f.stem.endswith(suffix)]
                set_aside(damaged, "cut")
                fresh = [f for f in fresh if f not in damaged]
                torn = [f for f in torn if f not in damaged]
            if torn:
                set_aside(fresh, "cut")
                return {**done, "state": "failed", "reason": TORN}, None
            if runtime == "litert-lm" and task.startswith("native-benchmark-") and any(
                    not matches_prompt(opts, json.loads(line)) for f in fresh for line in f.read_text().splitlines()):
                set_aside(fresh, "cut")
                return {**done, "state": "failed", "reason": "the record used another native prompt"}, None
            unit = fresh
            if twin:
                fresh = [f for f in fresh if not f.stem.endswith(suffix)]
            if not fresh:
                return {**done, "state": "failed", "reason": self.last_words(logged), "no_record": True}, None
            if len(fresh) > 1:
                raise ValueError(f"one row wrote {len(fresh)} captures: {', '.join(f.name for f in fresh)}")
            verdict = self.gate(fresh[0], opts.get("runs", 4), "warm" if driver else "auto")
            if verdict.startswith(("SHORT", "DEAD")):
                set_aside(unit, "cut")
                reason = verdict.split()[2] if verdict.startswith("DEAD ") and " drafter-" in verdict else self.last_words(logged)
                return {**done, "state": "failed", "reason": reason}, None
            if verdict.startswith(GATE_AGAIN) and not first_gate:
                first_gate, rest = verdict, GATE_REST
                set_aside(unit, "attempt1")
                self.say(f"  once more, its runs disagree or were hot: {verdict}")
                continue
            name = f"{runtime} {mid} {task}" + (f" drafter={opts['drafter']}" if "drafter" in opts else "")
            if driver:
                name += f" capture={fresh[0].name}"
            if verdict.startswith("DEGENERATE"):
                self.flag(f"GATE_FAIL {name} verdict='{verdict}' (the reply repeats itself — not retried, "
                          "a re-run repeats it too)")
            elif verdict.startswith(GATE_AGAIN):
                self.flag(f"GATE_FAIL {name} first='{first_gate}' retry='{verdict}' (retry kept; ⚠ "
                          "downstream)")
            done["gate"] = verdict
            if verdict != "OK":
                kind, _, value = verdict.partition(" ")
                words = compare_screen.trouble(kind, value, int(opts.get("runs", 4)))
                done["note"] = (f"{words}: read its speed only together with that" if kind == "DEGENERATE" else
                                f"measured twice, and the second time {words}" if first_gate else words)
            if seen.cores > quiet_mac.RULES["start_cpu_cores"]:     # also where the settings allow more
                done["beside_cores"] = round(seen.cores, 1)
                done["note"] = "; ".join(filter(None, (done.get("note"), f"other programs used {seen.cores:.1f} processor cores beside it")))
            done["seconds"] = spent
            return {**done, "state": "measured"}, fresh[0]

    def trial(self, row, env, need):
        """One launch that never counts, of a file larger than the free memory. -> why the file does not run, or ""."""
        start, _ = quiet_mac.wait(self.mac, self.limits, REST, need, self.until, self.say, self.tell)
        before, log = self.captures(), self.folder / "runner.log"
        logged = log.stat().st_size if log.exists() else 0
        self.say(f"{' '.join(row.split()[1:4])} (a trial, not counted)")
        end = self.start_runner(row, env)
        fresh = self.captures() - before
        seen = quiet_mac.load(start, end)
        self.log.append({"row": row, "launch": "trial", "during": quiet_mac.record(seen, end),
                         "capture": [f.name for f in fresh]})
        set_aside(fresh, "trial")
        if not fresh:
            return self.last_words(logged)
        if seen.swapped > 1e6 * self.limits["drop_swapped_mb"]:
            return f"macOS moved {seen.swapped / 1e6:.0f} MB of memory to the disk"
        return ""

    def larger_than_free(self, item, runtime):
        """What to say about a file that cannot be in memory as a whole, or ""."""
        size = next(f["bytes"] for f in item.files if f["runtime"] == runtime)
        free, memory = self.mac.read().available, compare.memory_bytes()
        if size <= free:
            return ""
        which = "memory" if size > memory else f"free memory ({free / 1e9:.1f} GB)"
        return f"the file ({size / 1e9:.1f} GB) is larger than this Mac's {which}, partly read from disk"

    def too_long(self, item):
        """Why a model waits for another night, or "". One that the end of the hours cuts off is measured again from its first row, so
        it starts only when it fits. The first of a night always starts: a model longer than a night would wait for ever."""
        left = (self.until - self.mac.clock()) / 60
        if not self.captures() or left <= 0:    # when the hours are over, the next wait ends the session and says so
            return ""
        tonight = [("", self.session)] if any(job["state"] == "complete" for job in self.session["jobs"]) else []
        minutes = item.minutes() * (pace(tonight) if tonight else self.pace)
        return "" if minutes * (1 + MARGIN) <= left else f"about {minutes:.0f} minutes, and {left:.0f} are left"

    def model(self, item, job, anchor, catalog):
        """Every row of one model, from links to its checked files."""
        anchor_files = [item.anchor] if anchor and not self.session["mac"]["anchor"] else []
        anchor_files = [f for f in anchor_files if f]
        if away(anchor_files, self.say):    # as after an anchor row that gave no record
            anchor_files, self.session["mac"]["anchor"] = [], "none"
        files = staging_files(item.files + anchor_files)
        absent = compare.missing_models(files, None)
        gone = away(absent, self.say)
        full = "" if gone else disk_short(item, absent)
        if reason := gone or full or fetch(absent, self.say):
            job.update(state="left", reason=reason, held=bool(full))
            return
        queued = len(self.retries)
        models = self.work / f"models-{queued}"
        try:
            compare.stage_models(models, files)
        except (OSError, ValueError) as exc:    # every file is read once more here, and a disk can go meanwhile
            self.say(f"  {exc}")
            job.update(state="left", reason=away(item.files + anchor_files, self.say) or "a model file could not be read")
            run_mac_matrix.remove_staged(models)
            return
        try:
            for f in item.files + anchor_files:     # some were staged as a copy
                f["capture_sha256"] = f["sha256"]
            job["model_files"] = checked_model_files(item.files + anchor_files)
            self.save()
            env = runner_env(self.folder, models, catalog)
            env.update(self.extra)
            if self.alone():
                env.update(YS_BIN=str(self.new / "yardstick"), BENCH_ENGINE_PINS_FILE=str(self.new / "engine-pins.json"))
            if anchor and not self.session["mac"]["anchor"]:
                self.anchor(anchor, env)
            notes = {}
            for i, row in enumerate(item.rows):
                if "beside" in options(row):
                    continue
                twin = item.rows[i + 1] if i + 1 < len(item.rows) and "beside" in options(item.rows[i + 1]) else ""
                runtime = row.split()[1]
                if not item.why_not(row) and runtime not in notes:
                    notes[runtime] = self.larger_than_free(item, runtime)
                    if notes[runtime] and (reason := self.trial(row, env, item.memory(row))):
                        if self.unproved():
                            self.pinned(reason, env)
                            reason = self.trial(row, env, item.memory(row))
                        if reason:
                            reason = away([f for f in item.files if f["runtime"] == runtime], self.say) or reason
                            item.out[runtime] = f"{notes[runtime]}, and its trial run failed: {reason}"
                if reason := item.why_not(row):
                    job["launches"].extend(item.skipped(r, reason) for r in (row, twin) if r)
                    continue
                self.measure_row(item, job, i, row, twin, env, notes[runtime])
            if not any(line["state"] == "measured" for line in job["launches"]) and (gone := away(item.files, self.say)):
                set_aside([self.folder / name for name in job["captures"]], "cut")
                job.update(state="left", reason=gone, captures=[], launches=[])
            else:
                self.finish_model(job)
        except BaseException as exc:
            # Runtimes are compared inside one session only: half a model is no comparison.
            kept = {name for other in self.session["jobs"] if other is not job for name in other["captures"]}
            set_aside([f for f in self.captures() if f.name not in kept | {self.session["mac"]["anchor"]}], "cut")
            job.update(state="left", captures=[], launches=[], reason=str(exc) or f"ended ({type(exc).__name__})")
            job["held"] = isinstance(exc, quiet_mac.NoMemory)
            if not job["held"]:
                raise
        finally:
            # Keep the checked links for a retry. The session removes them with its work folder.
            if len(self.retries) == queued:
                run_mac_matrix.remove_staged(models)

    def anchor(self, row, env, retry=False):
        (line, capture), = self.measure(row, env, 0)
        self.session["mac"]["anchor"] = capture.name if capture else "none"
        if line["state"] == "failed" and not retry:
            self.retries.append((None, functools.partial(self.anchor, row, env, retry=True)))
        self.save()

    def finish_model(self, job):
        if not accounted(job):
            raise ValueError(f"{job['name']} has a row without a number or a reason")
        measured = any(line["state"] == "measured" for line in job["launches"])
        job["state"] = "complete" if measured else "failed"
        job["reason"] = "" if measured else "; ".join(dict.fromkeys(
            line["reason"] for line in job["launches"] if line["reason"] != NO_PYTHON_MLX))

    def measure_row(self, item, job, i, row, twin, env, note, retry=False):
        runtime = row.split()[1]
        seconds = item.seconds(row) + (item.seconds(twin) if twin else 0)
        remaining = seconds * self.pace - int(options(row).get("cooldown", REST))
        result = self.measure(row, env, item.memory(row), twin, remaining)
        first = result[0][0]
        if first["state"] == "failed":
            gone = away([f for f in item.files if f["runtime"] == runtime], self.say)
            if gone:
                first["reason"] = gone
                first.pop("no_record", None)
            elif not retry and "refusal" not in first:  # a first look already retries the whole pair
                self.retries.append((job, functools.partial(self.measure_row, item, job, i, row, twin, env, note, retry=True)))
        elif first["state"] == "measured":
            first["seconds_estimated"] = round(seconds)
        for pos, (line, capture) in enumerate(result, i):
            if retry:
                line["launches"] = line.get("launches", 0) + job["launches"][pos].get("launches", 0)
            if words := "; ".join(filter(None, (line.get("note"), note))):
                line["note"] = words
            if capture:
                job["captures"].append(capture.name)
        job["launches"][i:i + len(result)] = [line for line, _ in result]
        if retry:
            self.finish_model(job)
        self.save()

    def older_program(self, item, job):
        """A missing tensor, or no first record in any pinned launch of this file, explains only this model."""
        if self.choice["mode"] != "beside" or self.choice.get("fallback"):
            return
        for file in item.files:
            if file["runtime"] != "litert-lm":
                continue
            lines = [line for line in job["launches"] if line["row"].split()[2] == file["model_id"]]
            old = [line for line in lines if "beside" not in options(line["row"]) and line["state"] != "left out"]
            if not old or len(lines) == len(old):
                continue
            failed = [line for line in old if line["state"] == "failed"]
            tensor = any(re.search(r"missing.*tensor|tensor.*(missing|not found)|cannot find.*tensor", line["reason"], re.I)
                         for line in failed)
            if not tensor and not all(line.get("no_record") for line in old):
                continue
            version = self.session["engines"]["litert-lm"][0]
            message = f"LiteRT-LM {version} cannot open {file['file']}"
            self.say(message + ".")
            for line in lines:
                if line in failed or line.get("refusal") == "pinned-line":
                    line["detail"], line["reason"] = line["reason"], message
            self.finish_model(job)

    def make_room(self, items, ended=False):
        """With "keep_files": false, the downloads of the models that are done go. The anchor stays, and what a later model opens or a row
        that is tried again."""
        if self.keep_files:
            return
        again = [] if ended else [id(job) for job, _ in self.retries]
        done, needed = [], [item.anchor for item in items if item.anchor]
        for item, job in zip(items, self.session["jobs"]):
            (done if job["state"] in ("complete", "failed") and id(job) not in again else needed).extend(item.files)
        delete_fetched(once(done), needed, self.say)

    def retry_failed(self):
        """One more try after the last model. Running out of time leaves the first answer intact."""
        for job, repeat in self.retries:
            if job and job["state"] == "left":
                continue
            before, began = self.captures(), self.mac.clock()
            try:
                repeat()
            except quiet_mac.NoMemory:
                continue
            except quiet_mac.TimeUp:
                break
            except BaseException:
                set_aside(self.captures() - before, "cut")
                raise
            finally:
                if job:
                    job["minutes"] = round(job["minutes"] + (self.mac.clock() - began) / 60, 1)


def new_folder(raw, now, name, suffix=""):
    """<day of the session>-cloud-week-this-mac-mac, and -r2, -r3 for the later sessions of a day. A run can take several
    nights, so its own date is not the day."""
    date = datetime.date.fromtimestamp(now).isoformat()
    n = 1
    while True:
        folder = Path(raw).resolve() / f"{date}-cloud-{name}-{DEVICE}{f'-r{n}' if n > 1 else ''}-mac{suffix}"
        try:
            folder.mkdir(parents=True)
            return folder
        except FileExistsError:
            n += 1


def describe():
    """What this Mac is. No name of a person or of the computer: the folder may be shown to others."""
    def ask(name):
        return bench_setup.output(["sysctl", "-n", name]) or "unknown"
    return {"model": ask("hw.model"), "chip": ask("machdep.cpu.brand_string"),
            "macos": bench_setup.output(["sw_vers", "-productVersion"]) or "unknown",
            "memory_gb": round(compare.memory_bytes() / GIB)}


class NotNow(Exception):
    """Something else measures on this Mac: the next night goes on."""


@contextlib.contextmanager
def alone():
    """One weekly run at a time on this Mac. The file holds its process number, for the `kill` that ends it cleanly."""
    WORK.mkdir(parents=True, exist_ok=True)
    with (WORK / "running").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise NotNow("another weekly run is going on on this Mac") from None
        lock.truncate(0)
        lock.write(f"{os.getpid()}\n")
        lock.flush()
        try:
            yield
        finally:
            lock.truncate(0)


@contextlib.contextmanager
def awake():
    """Keep the Mac from sleeping for as long as this program lives and the Mac is on its power cable: macOS drops `-s` on
    the battery. The display may go dark."""
    command = shutil.which("caffeinate")
    process = subprocess.Popen([command, "-s", "-w", str(os.getpid())]) if command else None
    try:
        yield
    finally:
        if process:
            process.terminate()
            process.wait()


@contextlib.contextmanager
def program():
    """Get the published program. A build of this checkout is never taken: a weekly number names a release anybody can
    download. $YS_BIN, when set, goes first."""
    given = os.environ.get("YS_BIN")
    if not given:
        bench_setup.setup_mac(ROOT)
        os.environ["YS_BIN"] = str(mac_program.unpacked(ROOT) / "yardstick")
    try:
        yield
    finally:
        if not given:
            del os.environ["YS_BIN"]


def not_now(chosen, mac, *, scheduled=True):
    """Why a start cannot measure anything, or ""."""
    if scheduled and os.environ.get(SCHEDULED) == "1" and end_time(chosen, mac.clock(), True) is None:
        return f"this Mac measures from {chosen['start']} to {chosen['end_by']} only"
    return "" if mac.read().mains else "this Mac runs on its battery"


def in_one_line(function):
    """A wrong setting or another computer ends `./bench cloud-week` with one line, not with a traceback."""
    @functools.wraps(function)
    def call(ctx, **more):
        try:
            bench_setup.check_mac("./bench cloud-week")
            return function(ctx, **more)
        except (ValueError, bench_setup.Stop) as exc:
            raise SystemExit(f"{DEVICE}: {exc}") from None
    return call


def pace(earlier):
    """How long the launches of this Mac took against the estimate for an M4 Max; 1 before its first week. Downloads and
    waiting are not in it. One digit, so that a list does not change from week to week by chance."""
    done = [line for _, session in earlier for job in session["jobs"] if job["state"] == "complete"
            for line in job["launches"] if "seconds_estimated" in line]
    estimated = sum(line["seconds_estimated"] for line in done)
    return max(0.1, round(sum(line["seconds"] for line in done) / estimated, 1)) if estimated else 1


@contextlib.contextmanager
def local_index(path):
    """Only the second program reads this file. Keep the environment of other devices as it was."""
    key = "BENCH_RELEASES_INDEX"
    old = os.environ.get(key)
    os.environ[key] = str(path)
    try:
        yield
    finally:
        if old is None:
            del os.environ[key]
        else:
            os.environ[key] = old


def fallback(choice, reason):
    why = str(reason).replace(str(Path.home()), "~").split(". ", 1)[0].rstrip(".")
    name = f"LiteRT-LM {choice['tag']}" if choice["tag"] else "the new release"
    choice["fallback"] = f"This Mac uses the pinned program because it could not run {name} ({why})."


def newest(index, pinned, standard=True):
    """The newest Mac releases above these pins. The week reports a missing standard archive as a fallback."""
    mac = mac_program.PLATFORM
    versions = {}
    if "litert-lm" in pinned:
        builds = index["latest"].get(mac, {})
        pattern = TAGS["litert-lm"] if standard else r"v\d+(?:\.\d+)+"
        versions["litert-lm"] = [tag for tag in builds if re.fullmatch(pattern, tag) and (not standard or builds[tag].get("standard"))]
    if "llama.cpp" in pinned:
        tags = (r.get("engines", {}).get("llama.cpp", {}).get("version") for r in index["releases"]
                if r.get("platform") == mac and r.get("archives"))
        versions["llama.cpp"] = [tag for tag in tags if re.fullmatch(TAGS["llama.cpp"], tag or "")]
    found = {}
    for runtime, tags in versions.items():
        tag = max(tags, key=mac_program.version_key, default=pinned[runtime])
        if mac_program.version_key(tag) > mac_program.version_key(pinned[runtime]):
            found[runtime] = tag
    return found


def second_program(runtime, tag, setup, index=None, look=None):
    """Check the published name even in a plan. Only a look that fetched its own copy may remove it later."""
    published, archive = mac_program.beside_archive(runtime, tag, ROOT, index)
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._+-]*\.tar\.gz", archive["name"]):
        raise ValueError("unexpected archive name")
    folder = mac_program.beside_root(ROOT) / mac_program.folder_name(archive)
    if setup:
        new = not folder.exists()
        bench_setup.setup_beside(tag, ROOT, index)
        if mac_program.versions(folder / "engine-pins.json").get(runtime) != tag:
            raise ValueError("the program names another release")
        if look is not None:
            if new:
                (folder / ".cloud-look").touch()
            look["folder"] = folder.name
        else:
            (folder / ".cloud-look").unlink(missing_ok=True)  # the week uses this copy now
    return folder, published["tag"], archive


def choose_program(ctx, before, chosen, setup):
    """Keep the first night's choice and index even when another release comes out meanwhile."""
    index_file = chosen["index"]
    choice = {"mode": "pinned", "tag": ""}
    if before:
        choice = before[-1][1]["mac"].get("release", choice)
    elif ctx.settings.get("new_releases") and getattr(ctx, "index", None):
        if ctx.index.get("older"):
            choice["fallback"] = ctx.index["older"]
            return choice
        pinned = mac_program.pinned_tag(ROOT)
        try:
            if tag := newest(ctx.index, {"litert-lm": pinned}, standard=False).get("litert-lm"):
                choice["tag"] = tag
                mac_program.beside_archive("litert-lm", tag, ROOT, ctx.index)
                choice["mode"] = "beside"
                index_file.parent.mkdir(parents=True, exist_ok=True)
                write_json(index_file, ctx.index)
        except (OSError, *release.NO_FORM) as exc:
            fallback(choice, exc)
    if choice["tag"] and not choice.get("fallback"):
        try:
            if not index_file.is_file():
                raise ValueError("the saved index of releases is missing")
            with local_index(index_file):
                chosen["program"], _, _ = second_program("litert-lm", choice["tag"], setup)
        except PROGRAM_ERRORS as exc:
            fallback(choice, exc)
    if choice.get("fallback") and [True, choice["fallback"]] not in ctx.less:
        ctx.less.append([True, choice["fallback"]])
    return choice


def twin(row, tag, lock=None):
    """The second row. A look has already chosen its published program against the pin of the last week."""
    platform, runtime, model, task, opts = release.parse_line(row)
    more, _ = version_trigger.twin_options(platform, runtime, model, task, opts, tag, {}, {}, lock)
    if more and lock is not None:
        more, _ = version_trigger.mac_program_options(ROOT, runtime, runtime, model, task, opts, tag, lock, True)
    return version_trigger.twin_of(row, more) if more else ""


def add_pairs(item, tag, lock, measured):
    rows = []
    for row in item.rows:
        rows.append(row)
        if row.split()[1] != "litert-lm" or item.why_not(row) or (release.same_row(row)[0], tag) in measured:
            continue
        if other := twin(row, tag, lock):
            rows.append(other)
    item.rows = rows


def cut(items, chosen, speed, tag="", measured=(), done=()):
    """Leave out what the disk and the time of the settings do not hold. The list is in the order of value: each model
    takes its part before the ones below it. -> [(name, reason)] of those left out."""
    room, minutes, over = chosen["disk_gb"] * 1e9, chosen["hours"] * 60, []
    left = chosen.get("beside_models", 0)
    lock = mac_program.read_json(ROOT / "environment.lock.json") if tag else None
    # Charge earlier nights first, even if the limits have since gone down. Keep the list order for the remaining models.
    for item in sorted(items, key=lambda i: i.base not in done):
        if item.base in done:
            item.rows = done[item.base]
        pinned = item.rows
        if item.base not in done and tag and left and item.files:
            add_pairs(item, tag, lock, measured)
        size, needs = sum(f["bytes"] for f in once(item.files)), item.minutes() * speed
        if needs > minutes and item.rows != pinned:     # the new release is left out before the model is
            item.rows = pinned
            needs = item.minutes() * speed
        if not item.files:
            continue
        if item.base in done or (size <= room and needs <= minutes):
            room, minutes = room - size, minutes - needs
            if item.base not in done or any("beside" in options(row) for row in item.rows):
                left = max(0, left - 1)
            continue
        if size > room:
            reason = f"left out: {size / 1e9:.0f} GB of files do not fit into what is left of the {chosen['disk_gb']:g} GB of a week (disk_gb)"
        else:
            reason = f"left out: {needs:.0f} minutes do not fit into what is left of the {chosen['hours']:g} hours of a week (hours)"
        item.out.update({f["runtime"]: reason for f in item.files})
        item.files, item.later = [], reason
        over.append((item.name, reason))
    return over


def index_path(results, run):
    return Path(results).resolve() / "log" / f"{run}-mac-releases.json"


def weeks(results):
    """Only weekly sessions set the pace and the pin for this Mac."""
    return [one for one in sessions(Path(results) / "raw", None) if "look" not in one[1]]


def list_for(ctx, setup=False, look=False):
    """(settings, path, anchor row, [Item] with the files this Mac measures, catalog)."""
    chosen, path = mac_settings(ctx.settings)
    newest = getattr(ctx, "new_mac_list", False)
    anchor, items, catalog = read_list(path, newest)
    pairs = any("drafter=" in row for item in items for row in item.rows)
    if pairs and newest:
        chosen["helpers"] = path.parent / "helpers.json"
    elif pairs and (errors := release.validate_file(path)[0]):      # the runner sees one row at a time, and the list may have changed since the run began
        raise ValueError(errors[0])
    for item in items:
        item.fit(compare.memory_bytes(), chosen["memory_share"])
    if ctx.own_list:    # the bench's list. Whoever wrote a list by hand asked for these rows
        without_python_mlx(items)
    # from the weeks before this one, so that a run of several nights keeps its list
    history = weeks(ctx.results)
    before = [one for one in history if one[1]["run"] == ctx.run]
    chosen["pace"] = pace([one for one in history if one[1]["run"] != ctx.run])
    index = chosen["index"] = index_path(ctx.results, ctx.run)
    # Fit a look to the ordinary list. It chooses its own pairs afterwards.
    choice = chosen["release"] = {"mode": "pinned", "tag": ""} if look else choose_program(ctx, before, chosen, setup)
    tag = choice["tag"] if choice["mode"] == "beside" and not choice.get("fallback") else ""
    with local_index(index):
        done = {job["base"]: job["rows"] for _, session in before for job in session["jobs"]
                if job["state"] in ("complete", "failed") and accounted(job)}
        over = not getattr(ctx, "one_off", False) and cut(items, chosen, chosen["pace"], tag, getattr(ctx, "measured", ()), done)
    if tag and not before and not any("beside" in options(row) for item in items for row in item.rows):
        choice["mode"] = "alone"
    # of a list of one's own every model was asked for; of the bench's list a Mac takes what its settings hold, and what is new
    # to that is told once (no_more in week.py)
    if over and not ctx.own_list:
        skipped = {job["base"]: reason for _, session in before for job in session["jobs"]
                   if (reason := weekly_limit(job))}
        missing = [f"{item.name} is {skipped.get(item.base, item.later)}" for item in items if item.later]
        notice = [True, f"this-mac: {'; '.join(missing)}."]
        if notice not in ctx.less:
            ctx.less.append(notice)
    if setup and any(row.split()[1] == "llama.cpp" and "drafter" in options(row) and not item.why_not(row)
                     for item in items for row in item.rows):
        import llama_server_mac
        try:
            chosen["server_tag"] = llama_server_mac.prepare()
        except mlxlm_mac.NotStaged as exc:
            chosen["server_error"] = str(exc)
            ctx.log(str(exc))
            for item in items:
                item.out["llama-server"] = str(exc)
                # Keep a target that the app itself still needs.
                targets = {row.split()[2] for row in item.rows if row.split()[1] == "llama.cpp" and not item.why_not(row)}
                item.files = [f for f in item.files if f["runtime"] != "llama.cpp" or f["model_id"] in targets]
    return chosen, path, anchor, items, catalog


@in_one_line
def plan(ctx, *, mac=None):
    """What this Mac would measure in this run. Reads only: the model files that are here are checked, nothing is
    downloaded and nothing starts. A start that cannot measure now is answered before any file is read: they are up to
    200 GB."""
    chosen, path, _, items, _ = list_for(ctx)
    remaining = still_open(items, sessions(Path(ctx.results) / "raw", ctx.run))
    if not ctx.dry_run and (why := not_now(chosen, mac or quiet_mac.Mac())):
        return {**answer("partial", why), "open_rows": open_rows(remaining)}
    parts, skips, counted, disk = [], [], set(), {}
    for item in remaining:
        if item.later:  # a name each, not a line for each of its rows
            continue
        skips += [{"row": row, "reason": item.why_not(row)} for row in item.rows if item.why_not(row)]
        if item.files:
            anchor = item.anchor if not parts else None
            if anchor and away([anchor], ctx.log):
                anchor = None
            files = staging_files(item.files + ([anchor] if anchor else []))
            absent = [f for f in compare.missing_models(files, None) if f["ref"] not in counted]
            counted.update(f["ref"] for f in absent)
            full = disk_short(item, absent, disk)
            parts.append({"name": item.name, "rows": [row for row in item.rows if not item.why_not(row)],
                          "minutes": round(item.minutes(), 1), "most_minutes": round(TRIES * item.minutes(), 1),
                          "downloads": [f["ref"] for f in absent],
                          "download_gb": round(sum(f["bytes"] for f in absent) / 1e9, 1),
                          "note": away(absent, ctx.log) or full})
    choice, program_line = chosen["release"], ""
    if choice["tag"] and not choice.get("fallback"):
        extra = sum(item.seconds(row) for item in remaining if item.files for row in item.rows if "beside" in options(row))
        how = "beside the pinned program" if choice["mode"] == "beside" else "alone"
        program_line = f"LiteRT-LM {choice['tag']} {how}, {extra * chosen['pace'] / 60:.1f} added minutes"
    free = " and ".join(f"{peak / 1e9:.1f} GB{where}" for _, peak, where in disk.values())
    turns = turns_note((row for part in parts for row in part["rows"]), "will run")
    return {"parts": parts, "skips": skips, "less": ctx.less, "program": program_line, "turns": turns,
            "disk": f"Free disk for all models: {free}" if free else "",
            "list": {"file": path.name, "sha256": answer_check.sha256(path), **ctx.older, "later": [i.name for i in remaining if i.later]}}


@in_one_line
def fetch_all(ctx):
    """Download by day what the night needs -> the models that are not complete here, with the reason."""
    with program():
        short = []
    chosen, _, anchor, items, _ = list_for(ctx, setup=True)
    if not chosen["keep_files"]:
        raise ValueError('with "keep_files": false the night downloads each model itself, and --fetch has nothing to do')
    if why := chosen["release"].get("fallback"):
        short.append(why)
    if chosen.get("server_error"):
        short.append(chosen["server_error"])
    for item in items:
        if not item.files:
            continue
        first = item.anchor if anchor else None
        anchor = ""
        if first and away([first], ctx.log):
            first = None    # the night goes on without it
        absent = compare.missing_models(staging_files(item.files + ([first] if first else [])), None)
        if reason := away(absent, ctx.log) or disk_short(item, absent) or fetch(absent, ctx.log):
            short.append(f"{item.name}: {reason}")
    return short


def answer(state, line, folders=(), more=True):
    """The driver's answer. `more`: another night goes on with this run."""
    return {"state": state, "folders": list(map(str, folders)), "line": line, "open": state == "partial" and more}


def count(number, one, many):
    return [f"{number} {one if number == 1 else many}"] if number else []


def turns_note(rows, verb):
    number = sum("turns" in opts and "beside" not in opts for opts in map(options, rows))
    return f"{number} row{'s' if number != 1 else ''} {verb} one after the other, without turns" if number else ""


def without(jobs):
    """The models that have no number, each with its reason."""
    return [f"no number for {job['name']} ({job['reason']})" for job in jobs if job["state"] == "failed"]


def told(jobs, *more):
    """The jobs in one line: how many models have numbers, and each model that has none with its reason."""
    states = [job["state"] for job in jobs]
    gaps = sum(line["state"] in ("disturbed", "failed") for job in jobs if job["state"] == "complete"
               for line in job["launches"])
    beside = [line["beside_cores"] for job in jobs if job["state"] == "complete" for line in job["launches"] if line.get("beside_cores")]
    turns = turns_note((line["row"] for job in jobs if job["state"] == "complete"
                        for line in job["launches"] if line["state"] == "measured"), "measured")
    return ", ".join(count(states.count("complete"), "model measured", "models measured")
                     + count(states.count("skipped"), "left out on this Mac", "left out on this Mac")
                     + count(states.count("left"), "left for the next time", "left for the next time")
                     + count(gaps, "row without a number", "rows without a number")
                     + without(jobs)
                     + [f"{words} measured beside other programs, up to {max(beside)} processor cores, and marked"
                        for words in count(len(beside), "row", "rows")]
                     + [text for text in dict.fromkeys((turns, *more)) if text])


def shaken(jobs):
    """One sentence for each model of which other programs disturbed a row TRIES times: that row has no number."""
    out = []
    for job in jobs:
        reasons = [line["reason"] for line in job["launches"] if line["state"] == "disturbed"] if job["state"] == "complete" else []
        if reasons:
            out.append(f"no number for {count(len(reasons), 'row', 'rows')[0]} of {job['name']}, disturbed by other programs {TRIES} times "
                       f"({'; '.join(dict.fromkeys(reasons))})")
    return out


def whole_run(before):
    """The answer of a run that no other night goes on with, from all its nights: every folder, and "complete" only when
    each model has its numbers or does not belong on this Mac."""
    last = {}
    for _, session in before:
        for job in session["jobs"]:
            if job["state"] == "complete" and not accounted(job):
                continue
            if last.get(job["base"], {}).get("state") == "complete":
                continue
            if job["state"] == "complete" and session["problem"]:
                job = {**job, "state": "failed", "reason": session["problem"]}
            last[job["base"]] = {**job, "state": "failed"} if job["state"] == "left" else job
    states = {job["state"] for job in last.values()}
    lost = without(last.values()) + shaken(last.values())
    failed = [line for job in last.values() if job["state"] == "complete"
              for line in job["launches"] if line["state"] == "failed"]
    lost.extend(dict.fromkeys(line["reason"] for line in failed if "detail" in line))
    state = "partial" if lost or failed else "complete"
    if "failed" in states:
        state = "partial" if "complete" in states else "failed"
    return {**answer(state, told(last.values()), [folder for folder, _ in before], more=False),
            "lost": lost, "silent": sum("detail" not in line for line in failed), "why": "; ".join(lost)}


def timing_window(held, date):
    """Another measurement already holds this Mac. Leave the start for later without costing a try."""
    try:
        held.enter_context(compare.timing_window("m4max", f"cloud-week {date}"))
    except ValueError as exc:
        raise NotNow(str(exc)) from None


def run(ctx, planned=None, *, mac=None):
    """Measure what this run still misses -> {"state": complete, partial or failed, "folders": [...], "line": "..."}.
    The files on the disk say what is missing, so `planned` is not read."""
    try:
        bench_setup.check_mac("./bench cloud-week")
    except bench_setup.Stop as exc:
        return answer("failed", str(exc))
    chosen, _ = mac_settings(ctx.settings)
    mac = mac or quiet_mac.Mac()
    limits = quiet_mac.rules(chosen["quiet"], mac.cores)
    # A one-off comparison has no weekly budget or closing hour.
    until = float("inf") if getattr(ctx, "one_off", False) else end_time(chosen, mac.clock(), os.environ.get(SCHEDULED) == "1")
    if until is None:
        return answer("partial", not_now(chosen, mac))
    raw = Path(ctx.results) / "raw"
    local = isinstance(getattr(ctx, "store", None), Folder)
    with contextlib.ExitStack() as held:
        try:
            held.enter_context(alone())
            if signal.getsignal(signal.SIGTERM) == signal.SIG_DFL:  # else `./bench cloud-week` ends a run its own way
                held.enter_context(compare.ended_by_signals())
            held.enter_context(awake())
            close_ended(raw, local=local)
            before = sessions(raw, ctx.run)
            if why := not_now(chosen, mac, scheduled=not getattr(ctx, "one_off", False)):
                return answer("partial", why)
            held.enter_context(program())
            chosen, path, anchor, items, catalog = list_for(ctx, setup=True)
            left = remaining(items, before, chosen["keep_files"], ctx.log)
            if not left:
                return whole_run(before)
            timing_window(held, ctx.date)
        except (NotNow, bench_setup.Stop) as exc:  # another measurement, or no program and no network
            return answer("partial", str(exc))
        folder = new_folder(raw, mac.clock(), ctx.settings.get("name") or "week")
        session, stopped = sit(ctx, mac, limits, until, left, anchor, catalog, path, folder, chosen, local=local)
        before = sessions(raw, ctx.run)
        left = remaining(items, before, chosen["keep_files"], ctx.log)
    why = chosen["release"].get("fallback")
    if why and [True, why] not in ctx.less:
        ctx.less.append([True, why])
    if left:
        return {**answer("partial", told(session["jobs"], stopped, session["problem"]), [folder]), "open_rows": open_rows(left)}
    return whole_run(before)


def sit(ctx, mac, limits, until, items, anchor, catalog, path, folder, chosen, driver=Session, *, local=False):
    device = describe()
    engines = mac_program.versions(mac_program.find(ROOT).pins)
    session = {"schema": SCHEMA, "bench_commit": bench_commit(ROOT), "run": ctx.run, "device": DEVICE,
               "device_name": f"{device['model']} ({device['chip']}, {device['memory_gb']} GB)", "platform": "mac",
               "campaign": folder.name, "started": stamp(mac), "ended": None, "state": "partial", "admitted": False,
               "engines": {name: [version] for name, version in engines.items()},
               "list": {"file": path.name, "sha256": answer_check.sha256(path), **ctx.older}, **less_of(ctx.less),
               "jobs": [{"name": item.name, "base": item.base, "state": "waiting", "reason": "",
                         "rows": item.rows, "minutes_estimated": round(item.minutes(), 1), "minutes": 0, "captures": [], "launches": []}
                        for item in items],
               "rows_planned": 0, "rows_with_records": 0, "rows_without_number": [], "rows_with_note": [],
               "problem": "", "notes": NOTES,
               "mac": {**device, "quiet_rules": limits, "anchor": "", "release": chosen["release"]}}
    live = driver(mac, limits, until, folder, session, ctx.log, getattr(ctx, "tell", None) or (lambda text, goes_on: None), chosen,
                   durable=local)
    live.work.mkdir(parents=True, exist_ok=True)
    (folder / "list.cells").write_text("".join(f"{row}\n" for item in items for row in item.rows))  # week.py, history_page
    catalog_file = live.work / "catalog.json"
    write_json(catalog_file, catalog)
    if chosen.get("server_tag"):
        session["mac"]["llama_server"] = chosen["server_tag"]
        live.extra["BENCH_LLAMA_SERVER_READY"] = "1"
    stopped = ""
    try:
        for item, job in zip(items, session["jobs"]):
            why = chosen.get("server_error")
            if why and why in map(item.why_not, item.rows):     # the next run asks for the server again
                job.update(state="left", reason=why)
                ctx.log(f"{item.name} is left for the next time: {why}.")
                continue
            if not item.files:
                job.update(state="skipped", launches=[item.skipped(row, item.why_not(row)) for row in item.rows])
                job["reason"] = "; ".join(dict.fromkeys(line["reason"] for line in job["launches"]))
                ctx.log(f"{item.name} is left out: {job['reason']}.")
                continue
            if why := live.too_long(item):
                job.update(state="left", reason=why)
                ctx.log(f"{item.name} is left for the next time: {why}.")
                continue
            job["state"] = "running"
            live.save()
            ctx.log(f"{item.name}: {len(job['rows'])} rows")
            began = mac.clock()
            try:
                live.model(item, job, anchor, catalog_file)
            except quiet_mac.TimeUp as exc:
                stopped = str(exc)
                break
            finally:
                job["minutes"] = round((mac.clock() - began) / 60, 1)
            if job["state"] == "left":
                ctx.log(f"{item.name} is left for the next time: {job['reason']}.")
            live.make_room(items)
        else:
            live.retry_failed()
    finally:
        # A signal comes here too: what is measured stays, and the folder says what is missing.
        for job in session["jobs"]:
            if job["state"] in ("waiting", "running"):
                job.update(state="left", reason=stopped or "the session was stopped")
        for item, job in zip(items, session["jobs"]):
            if job["state"] in ("complete", "failed"):
                live.older_program(item, job)
        if live.failed_new and not any("beside" in options(line["row"]) and line["state"] == "measured"
                                       for job in session["jobs"] for line in job["launches"]):
            live.pinned(live.failed_new)
        if live.captures():
            try:
                with (folder / "runner.log").open("a") as log:
                    run_mac_matrix.screen_campaign(folder, log)
            except (OSError, ValueError) as exc:
                session["problem"] = f"the replies could not be checked: {exc}"
        session["ended"] = stamp(mac)
        summed(session)
        live.save()
        no_names(folder, durable=local)
        run_mac_matrix.remove_staged(live.work.resolve())
        live.make_room(items, ended=True)
    return session, stopped


def stamp(mac):
    return datetime.datetime.fromtimestamp(mac.clock()).astimezone().isoformat(timespec="seconds")


def show(planned, *, details=False):
    """The plan as --dry-run prints it."""
    if planned.get("program"):
        print(planned["program"])
    for part in planned["parts"]:
        print(f"{part['name']}: {len(part['rows'])} launches, about {part['minutes']:.0f} minutes on an M4 Max, "
              f"{part['download_gb']} GB to download" + (f". Not yet: {part['note']}" if part["note"] else ""))
        if details:
            print("  " + ", ".join(dict.fromkeys(row.split()[1] for row in part["rows"])))
            for name in part["downloads"]:
                print(f"  Download {name}")
    if planned["disk"]:
        print(planned["disk"])
        if details:
            if not any(p["note"] for p in planned["parts"]):
                print("Enough disk space for the model files and caches.")
            print("The listed launches fit this Mac’s memory limit.")
    if planned.get("turns"):
        print(planned["turns"])
    reasons = {}
    for skip in planned["skips"]:
        reasons.setdefault((skip["row"].split()[2], skip["reason"]), []).append(skip["row"])
    for (mid, reason), rows in reasons.items():
        print(f"Left out, {len(rows)} rows of {mid}: {reason}")


def local_context(settings, run, results, dry_run):
    return SimpleNamespace(settings=settings, run=run, date=datetime.date.today().isoformat(), device=DEVICE,
                           own_list=not (settings.get("lists") or {}).get(DEVICE), older={}, less=[],
                           results=results, log=lambda line: print(line, flush=True), dry_run=dry_run)


def download(ctx):
    short = fetch_all(ctx)
    print("\n".join(short) or "Everything is here.")
    return 1 if short else 0


def main(argv=None):
    parser = argparse.ArgumentParser(description="The part of ./bench cloud-week for this Mac, by itself.")
    parser.add_argument("--settings", type=Path, required=True, help="cloud-week.json")
    parser.add_argument("--run", required=True, help="the name of the weekly run the records belong to")
    only = parser.add_mutually_exclusive_group()
    only.add_argument("--dry-run", action="store_true", help="say what would run, and start nothing")
    only.add_argument("--fetch", action="store_true", help="download what is missing, and start nothing")
    args = parser.parse_args(argv)
    try:
        settings = json.loads(args.settings.read_text())
        results = args.settings.absolute().parent / Path(settings.get("results", "cloud-week-results")).expanduser()
        # what week.py knows besides: is it the bench's own list, and what the run goes without
        ctx = local_context(settings, args.run, results, args.dry_run)
        if args.dry_run:
            show(plan(ctx))
            return 0
        if args.fetch:
            return download(ctx)
        result = run(ctx)
    except (OSError, ValueError, bench_setup.Stop, SystemExit) as exc:
        print(exc, file=sys.stderr)
        return 2
    print(result["line"])
    for folder in result["folders"]:
        print(f"Records: {folder}")
    return {"complete": 0, "partial": 1, "failed": 4}[result["state"]]


if __name__ == "__main__":
    sys.exit(main())

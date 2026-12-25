"""A row's name -> the stored run behind it.

A name is a record file, a value of the csv's `source` column, or words: "SM-S942Q litert-lm-cpu litert-community/Qwen3-0.6B Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm
long-context-1024-gen256". Every word has to occur in the row. Words that fit more than one configuration are not guessed
at: the names that fit are printed and nothing runs.
"""
import collections
import copy
import csv
import datetime
import glob
import json
import os
import re
import shlex
import statistics
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
from release_manifest import android_litert_release  # noqa: E402
from bench_common import DEVICE_DISPLAY, get_records, in_cells, left_out_here, logical_model  # noqa: E402

JSON_RECORD = (".json", ".json.attempt1")
JSONL_RECORD = (".jsonl", ".jsonl.attempt1")

RUNS = os.path.join(ROOT, "results", "summary", "device-runs.csv")
MAC_WORKS = False         # a Mac's row is refused so far (host.check)
MODEL_FILE = {"litert-lm": ".litertlm", "llama.cpp": ".gguf"}      # what --beside takes as a file of the reader's own
CONFIG = ("platform", "device", "runtime", "model_id", "model_file", "task", "context_tokens")
# the arm name a record carries -> (runtime, backend, ynnpack)
ARM = re.compile(r"^(litert-lm|llama\.cpp|executorch|onnxruntime-genai)(?:-(cpu|gpu|npu|xnnpack|vulkan|qnn|webgpu))?"
                 r"(?:-(ynnpack|xnnpack))?$")


class NoRow(Exception):
    """The name fits no row, or more than one."""


class CannotProfile(Exception):
    """This row cannot be run with a profile here; the message says why and what can be done."""


def arm(runtime):
    m = ARM.match(runtime)
    if not m:
        return runtime, None, None
    kernels = {None: None, "ynnpack": True, "xnnpack": False}[m.group(3)]
    return m.group(1), m.group(2), kernels


def device_name(device):
    """The name a page shows for a device identifier, a lab phone's pool left out."""
    plain = re.sub(r"\s*\(DDP [^)]*\)$", "", device or "")
    return DEVICE_DISPLAY.get(device) or DEVICE_DISPLAY.get(plain) or device


def table_device(record):
    """The device of a record as the summary names it (build_summary.py): a lab's phone has the lab's name of it behind its own."""
    device = record["device"]
    return f"{device['modelIdentifier']} (DDP {device['ddp'].get('deviceId')})" if isinstance(device.get("ddp"), dict) else device["modelIdentifier"]


def can_run(system, runtime):
    """Whether `profile` runs a row of this runtime's arm on this system, by the csv's names for both (legs.side_of, host.check)."""
    name, backend, _ = arm(runtime)
    if system == "android":
        return name == "litert-lm" and backend in ("cpu", "gpu") or name == "llama.cpp" and backend in (None, "cpu")
    return system == "linux" and name in ("litert-lm", "llama.cpp") or system == "mac" and MAC_WORKS and name in ("litert-lm", "llama.cpp", "mlx-swift")


def shown(path):
    """A path as the reader's shell takes it in this repository's folder: short inside of it."""
    short = os.path.relpath(path, ROOT)
    return os.path.abspath(path) if short.startswith("..") else short


def command(record, *more, shared=False):
    """The finished line that profiles the run of this record file: the one place that writes it. record: its path, or a .jsonl's with
    ":<the record's key>" behind it. shared: for a page that others open, without the folders of this computer in it."""
    full = os.path.join(ROOT, record)
    return shlex.join(["./bench", "profile", os.path.relpath(full, ROOT) if shared else shown(full), *more])


def release_of(tag):
    """The entry of a LiteRT-LM build for Android in releases/index.json (tag: v0.21.0, or v0.21.0-pregpu for its GPU build), None for any other."""
    with open(os.path.join(ROOT, "releases", "index.json"), encoding="utf-8") as fh:
        return android_litert_release(json.load(fh), tag)


def published(row):
    """Whether everybody can get the engine build of a row. A build of the main branch is on the computer that made it only."""
    tag = row.get("_build") or row["engine_version"]          # as legs.side_of: a build beside the release is named apart (history_page/records.py)
    if arm(row["runtime"])[0] == "llama.cpp":
        return bool(re.fullmatch(r"b\d+(-snapdragon)?", tag))
    return bool(release_of(tag) if row["platform"] == "android" else re.fullmatch(r"v\d+(\.\d+)+", tag))


def command_of(row, shared=False):
    """The same for a row of device-runs.csv, or None where `profile` runs no such row or nobody else can get its engine."""
    if not can_run(row["platform"], row["runtime"]) or not row.get("source") or not published(row):
        return None
    key = f":{row['source_record']}" if row["source"].endswith(JSONL_RECORD) and row.get("source_record") else ""
    return command(row["source"] + key, shared=shared)


def short_file(row):
    """The model file without the repository's name in front of it, which Android records carry."""
    name = os.path.basename(row["model_file"] or "")
    return name.removeprefix(row["model_id"].replace("/", "_") + "_")


def model_file(text, runtime):
    """The path behind a --beside that names a model file, None when it names something else."""
    path = os.path.abspath(os.path.expanduser(text))
    if not text.endswith(tuple(MODEL_FILE.values())):
        return None
    if not os.path.isfile(path):
        raise CannotProfile(f"--beside {text}: no such file")
    if not text.endswith(MODEL_FILE.get(runtime, "/")):
        raise CannotProfile(f"--beside {text}: {runtime} does not run such a file")
    return path


def with_file(first, path):
    """The side that runs the row's own command with another model file. Both sides say in their label which file is theirs."""
    other, plain, own = copy.deepcopy(first), first["label"].removesuffix(" with the row's file"), " with the row's file"
    first["label"] = plain + own
    other.update(label=f"{plain} with {os.path.basename(path)}", file=os.path.basename(path),
                 modelPath=path, modelSha256=None, modelBytes=None, repo=None)
    return other


def name_of(row):
    """The full name of a row's configuration. Given back to find(), it finds this configuration."""
    parts = [device_name(row["device"]), row["runtime"], row["model_id"], short_file(row), row["task"]]
    if row["context_tokens"]:
        parts.append(f"ctx{row['context_tokens']}")
    return " ".join(p for p in parts if p)


def name_of_record(record):
    """The same name from the record itself: a run that no table holds has one too."""
    model = record["model"]
    context = record.get("conditions", {}).get("contextTokens") or record.get("metrics", {}).get("contextTokensConfigured")
    return name_of({"device": record["device"]["modelIdentifier"], "runtime": record["runtime"], "model_id": model["id"], "task": record["task"],
                    "model_file": model.get("file") or model.get("primaryFile"), "context_tokens": context if isinstance(context, int) else ""})


def _text(row):
    return " ".join([name_of(row), row["device"], logical_model(row["model_id"]), row["quantization"], row["platform"],
                     row["engine_version"], row["campaign"], row["source"]]).lower()


def _config(row):
    return tuple(row[k] for k in CONFIG)


def load(path=None):
    path = path or RUNS
    try:
        with open(path, newline="", encoding="utf-8") as fh:
            return [r for r in csv.DictReader(fh) if r["decode_tps"]]
    except FileNotFoundError:
        raise CannotProfile(left_out_here(path, root=ROOT) or f"there is no {path}; python3 scripts/build_summary.py writes it") from None


def _group(rows):
    """The rows of the newest campaign of one configuration, newest first."""
    rows = sorted(rows, key=lambda r: r["timestamp"], reverse=True)
    return [r for r in rows if r["campaign"] == rows[0]["campaign"]]


def _campaign(row, rows=None):
    """The runs of this row's configuration in its campaign, the row itself first."""
    return [row] + [r for r in (rows if rows is not None else load()) if r is not row and _config(r) == _config(row) and r["campaign"] == row["campaign"]
                    and (r["source"], r.get("source_record")) != (row["source"], row.get("source_record"))]


def find(name, rows):
    """The newest campaign's runs of the one configuration that `name` says."""
    exact = [r for r in rows if r["source"] and (r["source"] == name or os.path.join(ROOT, r["source"]) == os.path.abspath(name))]
    if exact:
        return _campaign(exact[0], rows)
    rows = in_cells(rows)       # a session that compared two forms of a runtime is no configuration's newest one; the name of its file finds it above
    full = [r for r in rows if name_of(r).lower() == " ".join(name.lower().split())]
    words = [w for w in re.split(r"[\s·|,;]+", name.lower()) if w]
    if not words:
        raise NoRow("an empty name")
    hits = full or [r for r in rows if all(w in _text(r) for w in words)]
    if not hits:
        missing = [w for w in words if not any(w in _text(r) for r in rows)]
        raise NoRow(f"no stored row has all of: {' '.join(words)}" +
                    (f" (no row at all has: {', '.join(missing)})" if missing else ""))
    configs = {}
    for r in hits:
        configs.setdefault(_config(r), []).append(r)
    # a word that is a whole field of some rows ("litert-lm-cpu") means those rows, not every row it occurs in
    if len(configs) > 1:
        def whole(row):
            fields = {f.lower() for f in name_of(row).split()} | {row["model_id"].lower().split("/")[-1]}
            return sum(w in fields for w in words)
        best = max(whole(v[0]) for v in configs.values())
        configs = {k: v for k, v in configs.items() if whole(v[0]) == best}
    if len(configs) > 1:
        newest = sorted(configs.values(), key=lambda v: max(r["timestamp"] for r in v), reverse=True)
        lines = [f"  ./bench profile \"{name_of(v[0])}\"" for v in newest[:12]]
        more = f"\n  ... and {len(newest) - 12} more" if len(newest) > 12 else ""
        raise NoRow(f"{len(configs)} configurations have all of: {' '.join(words)}. One of these names one:\n"
                    + "\n".join(lines) + more)
    return _group(next(iter(configs.values())))


def _from_record(record, source):
    m = record.get("metrics", {})
    return {"decode_tps": m.get("decodeTokensPerSecond"), "prefill_tps": m.get("promptTokensPerSecond"),
            "timestamp": record.get("timestamp", ""), "campaign": "", "source": source}


def _record_file(path, key=None):
    """The record in a file that the reader named, of a .jsonl the one of this key, else the last."""
    try:
        if path.endswith(JSONL_RECORD):
            from build_summary import keyed_jsonl
            records = keyed_jsonl(path)
            record = records.get(key) if key else records[next(reversed(records))] if records else None
        else:
            with open(path, encoding="utf-8", errors="replace") as fh:
                record = json.load(fh)
    except ValueError:
        record = None
    parts = [record.get(k) for k in ("runtime", "task")] if isinstance(record, dict) else [None]
    if not all(parts) or not (record.get("device") or {}).get("modelIdentifier") or not (record.get("model") or {}).get("id"):
        raise CannotProfile(f"{path}{f' has no record {key}, or it' if key else ''} is not the record of a run: it lacks a runtime, a task, a model or a device")
    return record


def record_of(name, rows=None):
    """(record, stored speeds) of a name. The speeds are those of every run of that campaign, so that the page can show
    the number the reader came from."""
    path = os.path.expanduser(name)
    match = re.fullmatch(r"(.+\.jsonl(?:\.attempt1)?):(.*)", path)
    path, key = match.groups() if match else (path, "")
    rel = os.path.relpath(os.path.abspath(path), ROOT)
    if key:
        rows = load() if rows is None else rows
        runs = [r for r in rows if r["source"] in (rel, path) and r.get("source_record") == key]
        if not runs and not os.path.isfile(path):
            raise NoRow(f"{name}: no such record")
        record = _record_file(path, key) if os.path.isfile(path) else read_record(runs[0])
        return record, _stored(_campaign(runs[0], rows), rows) if runs else stored([_from_record(record, name)])
    if os.path.isfile(path) and path.endswith(JSONL_RECORD):
        record = _record_file(path)
        return record, stored([_from_record(record, path)])
    if os.path.isfile(path) and path.endswith(JSON_RECORD):
        record = _record_file(path)
        rows = load() if rows is None else rows
        runs = [r for r in rows if r["source"] == rel]
        return record, _stored(_campaign(runs[0], rows), rows) if runs else stored([_from_record(record, rel)])
    rows = load() if rows is None else rows
    runs = find(name, rows)
    return read_record(runs[0]), _stored(runs, rows)


def read_record(row):
    """The stored record of a csv row: a file of its own, or the line of a .jsonl with the row's time. The README's clone leaves
    results/raw/ out: there the one file comes from git."""
    source = row["source"]
    try:
        with open(os.path.join(ROOT, source), encoding="utf-8") as fh:
            text = fh.read()
    except FileNotFoundError:
        try:
            text = subprocess.run(["git", "-C", ROOT, "show", f"HEAD:{source}"], stdin=subprocess.DEVNULL, capture_output=True, check=True,
                                  timeout=120).stdout.decode("utf-8")
        except (OSError, subprocess.SubprocessError):
            raise CannotProfile(f"the row's record is not in this clone, and git did not get it: {source}: "
                                + get_records([source])) from None
    if not source.endswith(JSONL_RECORD):
        return json.loads(text)
    from build_summary import keyed_jsonl_text
    records = keyed_jsonl_text(text)
    if row.get("source_record") in records:
        return records[row["source_record"]]
    return next((r for r in records.values() if r.get("timestamp") == row["timestamp"]), records[next(reversed(records))])


def _stored(runs, rows):
    """stored() of these runs, with the day of the newest run of their configuration: the reader may have named an older one. The day is
    this computer's, as the weeks of the schedule are; the records have UTC."""
    return dict(stored(runs), newest=_newest(runs[0], rows))


def _newest(run, rows):
    newest = max(r["timestamp"] for r in rows if _config(r) == _config(run))
    return datetime.datetime.fromisoformat(newest.replace("Z", "+00:00")).astimezone().date().isoformat()


def of_today(record, stored_):
    """The speeds that a run keeps of its row (row.json), with the day of the row's newest run in today's table: a page is made again long
    after its run. Unchanged where the table is not here or has no such row."""
    try:
        rows = load()
    except CannotProfile:
        return stored_
    mine = [r for r in rows if r["source"] == stored_.get("source")]
    if len({_config(r) for r in mine}) > 1:           # a .jsonl of many rows
        mine = [r for r in mine if name_of(r) == name_of_record(record)]
    return dict(stored_, newest=_newest(mine[0], rows)) if mine else stored_


def stored(runs):
    """The row's speeds as the tables have them (render_leaderboard.arm_row): the median of the runs that count, cold or warm, never
    both. A row with runs of the other kind only has their median (a Mac row measured once has a first pass and no later one).
    None where no run counts; left_out says why, {reason: runs}. A run on another build's CPU library is left out too: this speed is
    held against another engine's. A record the tables do not hold has its own speed."""
    import render_leaderboard as board
    first = runs[0]
    out = {"date": (first.get("timestamp") or "")[:10], "campaign": first.get("campaign", ""), "source": first["source"]}
    if not first.get("platform"):
        speeds = [float(first[k]) if first.get(k) not in (None, "") else None for k in ("decode_tps", "prefill_tps")]
        return dict(out, decode=speeds[0], prefill=speeds[1], runs=1, regime=None, left_out={})
    foreign = collections.Counter(why for r in runs for why in board.run_flags.parts_words([board.run_flags.row_flags(r)]))
    if foreign:
        runs = [r for r in runs if not board.run_flags.parts_words([board.run_flags.row_flags(r)])]
        if not runs:
            return dict(out, decode=None, prefill=None, runs=0, regime=None, left_out=dict(foreign))
    a = board.arm_row(runs)
    known = first["platform"] in board.REGIME or first["task"].startswith(board.PROTOCOL_TASK_PREFIX)
    warm = (board.headline_regime(first["platform"], first["task"], a) if known else "warm" if a["warm_n"] else "cold") == "warm"
    prefill = a["prefill"]
    if not a["warm_n" if warm else "cold_n"] and a["cold_n" if warm else "warm_n"]:
        warm = not warm
        # arm_row has a prompt speed for the tables' kind only
        there = [r for r in board.latest_session(runs)[0] if r["cold_run"] == str(not warm) and not board.why_not_counted(r)]
        prompt = [float(r["prefill_tps"]) for r in there if r["prefill_tps"] and board.run_flags.PROMPT_CLOCK_EARLY not in board.run_flags.row_flags(r)]
        prefill = statistics.median(prompt) if prompt else None
    left = foreign + collections.Counter(why for why in map(board.why_not_counted, runs) if why)
    return dict(out, decode=a["warm"] if warm else a["cold_median"], prefill=prefill, runs=a["warm_n"] if warm else a["cold_n"],
                regime="warm" if warm else "cold", left_out=dict(left))


def comparison_of(record):
    """(folder, compare.json's content) of the comparison that this record file belongs to, or (None, None)."""
    folder = os.path.dirname(os.path.abspath(os.path.expanduser(record.partition(".jsonl:")[0] if ".jsonl:" in record else record)))
    for _ in range(3):                             # the records lie in it, or in app-path-<system>/ below it
        try:
            with open(os.path.join(folder, "compare.json"), encoding="utf-8") as fh:
                found = json.load(fh)
        except (OSError, ValueError):
            found = None
        if isinstance(found, dict) and isinstance(found.get("files"), list):
            return folder, found
        folder = os.path.dirname(folder)
    return None, None


def compared_files(names):
    """The paths of the model files that the comparisons of these record files used, outside of the Hugging Face cache: a file of the
    reader's own (compare --file), or one in the models folder. Whether it is the row's very file is for the one who takes it."""
    out = []
    for name in names:
        for file in (comparison_of(name)[1] or {}).get("files", []):
            if file.get("local"):
                out.append(file["local"])
            elif file.get("file"):
                import compare
                try:
                    folders = [file["source_directory"]] if file.get("source_directory") else [compare.model_directory(file)]
                except (KeyError, ValueError, TypeError):
                    continue
                out += [os.path.join(folder, file["file"]) for folder in folders]
    return out


def how_to_download(side):
    """"`hf download ...` gets it; " for a file that a repository of the Hugging Face Hub has, else nothing."""
    return f"`hf download {shlex.quote(side['repo'])} {shlex.quote(side['file'])}` gets the newest one of that name; " if side.get("repo") else ""


def in_same_folder(name, record, runtime):
    """The record file of `runtime` that lies in the folder of the record file `name`, for the same task and device: a comparison
    keeps its sides together. The newest one of the same model. One of another name only in a folder of `./bench compare`, which
    runs one model (each runtime's file lies in a repository with a name of its own); a campaign's folder has many models."""
    from build_summary import comparison_campaign_of
    path = os.path.expanduser(name)
    if not (os.path.isfile(path) and path.endswith(JSON_RECORD + JSONL_RECORD)):
        return None
    found, folder = [], os.path.dirname(os.path.abspath(path))
    for other in sorted(os.path.join(folder, f) for f in os.listdir(folder) if f.endswith((".json", ".jsonl"))):
        try:
            rec = record_of(other, [])[0]
            same = (rec["runtime"] == runtime and rec["task"] == record["task"] and not rec.get("conditions", {}).get("profiling")
                    and rec["device"]["modelIdentifier"] == record["device"]["modelIdentifier"])
        except (NoRow, CannotProfile, OSError, KeyError, TypeError, AttributeError):   # compare.json, a table, a cut-off file
            continue
        if same and not os.path.samefile(other, path):
            found.append((logical_model(rec["model"]["id"]), rec.get("timestamp", ""), other))
    mine = [f for f in found if f[0] == logical_model(record["model"]["id"])]
    if not mine and len({f[0] for f in found}) == 1 and comparison_campaign_of(path, {}):
        mine = found
    return max(mine, key=lambda f: f[1])[2] if mine else None


def say_models(sides):
    """Sides of models with different names carry the name in their label, so that the page and the dry run say it."""
    if len({logical_model(s["modelId"]) for s in sides}) > 1:
        for side in sides:
            side["label"] += f" ({os.path.basename(side['modelId'])})"
    return sides


def beside_runtime(record, runtime, rows):
    """The newest row of another runtime for the same model, device and task."""
    device = record["device"]["modelIdentifier"]
    wanted = [r for r in rows if r["runtime"] == runtime and device_name(r["device"]) == device_name(device)
              and logical_model(r["model_id"]) == logical_model(record["model"]["id"]) and r["task"] == record["task"]]
    if not wanted:
        raise NoRow(f"no {runtime} row of {logical_model(record['model']['id'])} on {device_name(device)} for {record['task']}")
    wanted.sort(key=lambda r: r["timestamp"], reverse=True)
    return name_of(wanted[0]), wanted[0]["source"]

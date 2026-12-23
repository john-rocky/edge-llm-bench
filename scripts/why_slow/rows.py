"""A row's name -> the stored run behind it.

A name is a record file, a value of the csv's `source` column, or words: "Pixel 8a litert-lm-cpu Qwen3-0.6B
long-context-1024-gen256". Every word has to occur in the row. Words that fit more than one configuration are not guessed
at: the names that fit are printed and nothing runs.
"""
import collections
import csv
import glob
import json
import os
import re
import statistics
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
from bench_common import DEVICE_DISPLAY, get_records, left_out_here, logical_model  # noqa: E402

RUNS = os.path.join(ROOT, "results", "summary", "device-runs.csv")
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


def short_file(row):
    """The model file without the repository's name in front of it, which Android records carry."""
    name = os.path.basename(row["model_file"] or "")
    return name.removeprefix(row["model_id"].replace("/", "_") + "_")


def name_of(row):
    """The full name of a row's configuration. Given back to find(), it finds this configuration."""
    parts = [device_name(row["device"]), row["runtime"], row["model_id"], short_file(row), row["task"]]
    if row["context_tokens"]:
        parts.append(f"ctx{row['context_tokens']}")
    return " ".join(p for p in parts if p)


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


def find(name, rows):
    """The newest campaign's runs of the one configuration that `name` says."""
    exact = [r for r in rows if r["source"] and (r["source"] == name or os.path.join(ROOT, r["source"]) == os.path.abspath(name))]
    if exact:
        same = [r for r in rows if _config(r) == _config(exact[0]) and r["campaign"] == exact[0]["campaign"]]
        return exact + [r for r in same if r is not exact[0]]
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


def _record_file(path):
    """The record in a file that the reader named, of a .jsonl the last one."""
    with open(path, encoding="utf-8", errors="replace") as fh:
        text = fh.read().strip()
    try:
        record = json.loads(text.splitlines()[-1] if path.endswith(".jsonl") and text else text)
    except ValueError:
        record = None
    parts = [record.get(k) for k in ("runtime", "task")] if isinstance(record, dict) else [None]
    if not all(parts) or not (record.get("device") or {}).get("modelIdentifier") or not (record.get("model") or {}).get("id"):
        raise CannotProfile(f"{path} is not the record of a run: it lacks a runtime, a task, a model or a device")
    return record


def record_of(name, rows=None):
    """(record, stored speeds) of a name. The speeds are those of every run of that campaign, so that the page can show
    the number the reader came from."""
    path = os.path.expanduser(name)
    if os.path.isfile(path) and path.endswith(".jsonl"):
        record = _record_file(path)
        return record, stored([_from_record(record, path)])
    if os.path.isfile(path) and path.endswith(".json"):
        record = _record_file(path)
        rel = os.path.relpath(os.path.abspath(path), ROOT)
        runs = [r for r in (rows if rows is not None else load()) if r["source"] == rel]
        runs = find(rel, rows if rows is not None else load()) if runs else []
        return record, stored(runs or [_from_record(record, rel)])
    runs = find(name, rows if rows is not None else load())
    return read_record(runs[0]), stored(runs)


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
    if not source.endswith(".jsonl"):
        return json.loads(text)
    records = [json.loads(line) for line in text.split("\n") if line.strip()]
    return next((r for r in records if r.get("timestamp") == row["timestamp"]), records[-1])


def stored(runs):
    """The row's speeds as the tables have them (render_leaderboard.arm_row): the median of the runs that count, cold or warm, never
    both. A row with runs of the other kind only has their median (a Mac row measured once has a first pass and no later one).
    None where no run counts; left_out says why, {reason: runs}. A record the tables do not hold has its own speed."""
    import render_leaderboard as board
    first = runs[0]
    out = {"date": (first.get("timestamp") or "")[:10], "campaign": first.get("campaign", ""), "source": first["source"]}
    if not first.get("platform"):
        speeds = [float(first[k]) if first.get(k) not in (None, "") else None for k in ("decode_tps", "prefill_tps")]
        return dict(out, decode=speeds[0], prefill=speeds[1], runs=1, regime=None, left_out={})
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
    left = collections.Counter(why for why in map(board.why_not_counted, runs) if why)
    return dict(out, decode=a["warm"] if warm else a["cold_median"], prefill=prefill, runs=a["warm_n"] if warm else a["cold_n"],
                regime="warm" if warm else "cold", left_out=dict(left))


def in_same_folder(name, record, runtime):
    """The record file of `runtime` that lies in the folder of the record file `name`, for the same task and device: a comparison
    keeps its sides together. The newest one of the same model. One of another name only in a folder of `./bench compare`, which
    runs one model (each runtime's file lies in a repository with a name of its own); a campaign's folder has many models."""
    from build_summary import comparison_campaign_of
    path = os.path.expanduser(name)
    if not (os.path.isfile(path) and path.endswith((".json", ".jsonl"))):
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

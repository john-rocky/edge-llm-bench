"""The rows of a newer release that failed beside the pinned one -> results/summary/beside-failures.csv

A beside=<release> line runs a newer release in the place of the pinned one, right before or after it. When it gives no run that
counts, device-runs.csv has nothing to say about it, and "not measured yet" would be wrong. So this file has one line for each row
of a campaign whose newer release failed there while the pinned release of the same row gave a run that counts.

Only what the release itself did is a line. The phone runner says it with its end code (WHAT), into the campaign's FAILURES.txt; a
computer's record says it itself (of_record). A phone that went away, a hold, a full disk or the end of the night has none of these,
and is no line. The words are fixed; no text of a log is copied.
"""
import csv
import json
import os
import re
from collections import Counter, defaultdict

NAME = "beside-failures.csv"
FIELDS = ["day", "campaign", "list", "device", "platform", "runtime", "engine_version", "beside_version", "model_id", "model_file",
          "model_sha256", "backend", "task", "context_tokens", "what", "tries"]
IDENTITY = ("device", "platform", "runtime", "engine_version", "model_id", "model_file", "model_sha256", "task", "context_tokens")
TEXT, NO_START, TIME = 65, 69, 124
WHAT = {TEXT: "reply failed its check", NO_START: "did not start", TIME: "timed out"}       # and from 128 on "crashed": a signal
BACKENDS = ("cpu", "gpu", "npu")


def end_code(exit_code, text_failed=False, speed=None, over=False, ours=False):
    """What the phone runner ends with for a launch of a newer release that gave no clean run: a code of WHAT, the engine's own from 128
    on, or 1 for everything that does not say what the release did. OVER: it took all the time a launch has. OURS: the phone went away,
    or the night's end cut it short."""
    if ours:
        return 1
    if over:
        return TIME
    if exit_code >= 128:
        return exit_code
    if exit_code and not speed:
        return NO_START
    return TEXT if text_failed else 1


def what(code):
    return "crashed" if 128 <= code < 256 else WHAT.get(code)


def of_record(row):
    """What a computer's row of device-runs.csv says its run did, or None. A negative exit code is a signal's or, on Windows, the
    system's own (access violation). A phone's says it by its end code: the end of the night ends a launch there with a signal too."""
    if row["platform"] == "android":
        return None
    flags = (row.get("run_flags") or "").split(",")
    codes = [int(f[len("engine-exit-"):]) for f in flags if re.fullmatch(r"engine-exit--?\d+", f)]
    if any(code < 0 or code >= 128 for code in codes):
        return "crashed"
    if {"engine-timeout", "timeout"} & set(flags):
        return WHAT[TIME]
    return WHAT[TEXT] if (row.get("text_check") or "").startswith("FAIL") else None


def lines(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read().splitlines()
    except OSError:
        return []


def failed(folder, rows=()):
    """{(runtime, model, task, release, file or "", context or ""): Counter of WHAT} of one campaign: its FAILURES.txt and its ROWS."""
    out = defaultdict(Counter)
    for row in rows:
        if beside_of(row) and of_record(row):
            out[(row["runtime"], row["model_id"], row["task"], beside_of(row), os.path.basename(row["model_file"]), row["context_tokens"])][
                of_record(row)] += 1
    for sub in ("", "app-path-android"):
        for line in lines(os.path.join(folder, sub, "FAILURES.txt")):
            words = line.split()
            opts = dict(w.split("=", 1) for w in words[3:] if "=" in w)
            code = opts.get("rc", "")
            if len(words) < 5 or not opts.get("beside") or not re.fullmatch(r"\d+", code) or not what(int(code)):
                continue
            file, context = opts.get("file", ""), opts.get("context-tokens", "")
            out[(*words[:3], opts["beside"], "" if file == "auto" else os.path.basename(file), "" if context == "default" else context)][
                what(int(code))] += 1
    return out


def counts(row):
    """Did this row of device-runs.csv give a speed that a number may read?"""
    import run_flags
    return (not row.get("session_rejected") and not run_flags.ended(row)
            and not (row.get("text_check") or "").startswith("FAIL") and row.get("backend_registered") != "false"
            and row.get("first_ever") != "True" and bool(row.get("decode_tps") or row.get("prefill_tps")))


def beside_of(row):
    """The release of a row whose capture has it in its name, or "". A phone's is …__beside<release>_<time>_run1.json and a PC's
    …__beside<release>.jsonl; a Mac's …_beside<release>_<12 digits>.jsonl has "_" for each "." (dashboard_job.mac_capture_name). The
    version its engine names does not say it: on a PC that is the archive's name."""
    name = os.path.basename(row["source"])
    found = re.search(r"__beside([^_]+)(?:_.*)?\.jsonl?$", name)
    if found:
        return found[1]
    found = re.search(r"[^_]_beside(.+?)(?:_[0-9a-f]{12})?\.jsonl$", name)
    return found[1].replace("_", ".") if found else ""


def list_of(folder):
    try:
        with open(os.path.join(folder, "SESSION.json"), encoding="utf-8") as fh:
            cells = json.load(fh).get("cells")
    except (OSError, ValueError, AttributeError):
        return ""
    return os.path.basename(cells) if isinstance(cells, str) else ""


def of_campaign(folder, campaign, rows):
    """The lines of one campaign. ROWS: its rows of device-runs.csv, values as text."""
    out, counted = [], [r for r in rows if counts(r)]
    if any(r["platform"] == "ios" for r in counted) and "-beside-" in campaign:
        # A refused pair leaves no captures in the session, even of the pinned launch that passed.
        info = json.loads("\n".join(lines(os.path.join(folder, "SESSION.json"))) or "{}")
        for f in info.get("beside_failures", []):
            out.append(dict(f, day=os.path.basename(campaign)[:10], campaign=campaign, list=list_of(folder)))
    for (runtime, model, task, release, file, context), said in sorted(failed(folder, rows).items()):
        names = ("", file, f"{model.replace('/', '_')}_{file}")      # a phone keeps a file under its repository's name (run_cell.device_name)

        def same(row):
            return (row["runtime"] == runtime and row["model_id"] == model and row["task"] == task
                    and (not file or os.path.basename(row["model_file"]) in names)
                    and (not context or row["context_tokens"] in ("", context)))         # empty: the record does not say it
        pinned = {(r["model_file"], r["context_tokens"], r["device"]): r for r in counted if same(r) and not beside_of(r)}
        if len(pinned) != 1:        # nothing to stand beside, or a line that does not say which of two rows it means
            continue
        row, = pinned.values()
        if any(same(r) and beside_of(r) == release for r in counted):
            continue
        name = os.path.basename(campaign)
        # a Mac's bare llama.cpp and litert-lm are the GPU's by custom, and nothing in the row says so
        backend = next((part for part in runtime.split("-") if part in BACKENDS), "")
        out.append({**{k: row[k] for k in IDENTITY},
                    "day": name[:10] if re.match(r"\d{4}-\d\d-\d\d\b", name) else row["timestamp"][:10], "campaign": campaign,
                    "list": list_of(folder), "beside_version": release, "tries": str(sum(said.values())),
                    "backend": backend or ("cpu" if runtime == "llama.cpp" and row["platform"] == "android" else ""),
                    # the word said most often; of two the one that stands first in the alphabet, so that a rebuild says the same
                    "what": min(said, key=lambda word: (-said[word], word))})
    return out


def build(root, rows, committed="", left_out=()):
    """All lines. ROWS: device-runs.csv's rows as text. COMMITTED: the committed file's text, whose lines stay for the campaigns that a
    small clone LEFT_OUT of its disk."""
    away = {"/".join(path.split("/")[:3]) for path in left_out}
    out = [{k: row.get(k) or "" for k in FIELDS} for row in csv.DictReader(committed.splitlines()) if row.get("campaign") in away]
    runs = defaultdict(list)
    for row in rows:
        runs[row["campaign"]].append(row)
    for campaign, its in runs.items():
        if campaign not in away:
            out += of_campaign(os.path.join(root, campaign), campaign, its)
    return sorted(out, key=lambda r: [r[k] for k in ("day", "campaign", "runtime", "beside_version", "model_id", "model_file", "task",
                                                     "context_tokens")])

"""Read one results folder: its records, the sittings they came from, and what was skipped, failed or unreadable.

The folder is the one every bench command fills: raw/<sitting>/ with one JSON record per run, SESSION.json,
SKIPPED.txt and FAILURES.txt. The records are read by build_summary.py, so a run is here what it is in
results/summary/device-runs.csv. Stdlib only, no network.
"""
import collections
import csv
import functools
import glob
import json
import math
import os
import re
import sys

SCRIPTS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ROOT = os.path.dirname(SCRIPTS)
sys.path.insert(0, SCRIPTS)
import build_summary  # noqa: E402
import record_conditions  # noqa: E402
import lab_pairs  # noqa: E402
import list_copy  # noqa: E402
from bench_common import TEXT_KINDS, drafter_of, in_cells, matches_prompt, plain_arm  # noqa: E402
import measured_files  # noqa: E402
import run_flags  # noqa: E402
from render_dashboard import arm_of, load_admission, withdrawn_words  # noqa: E402
from validate_cells import METAL_BUILD, parse_exclude_on, parse_line, sampler_of, stamped_release  # noqa: E402

# the tasks that measure decode and prompt speed; speech, image and energy tasks have their own reports
SPEED_TASK = re.compile(rf"^(short-chat|{'|'.join(TEXT_KINDS)}|long-context(-.+)?|native-benchmark-\d+x\d+)$")
PLATFORMS = ("android", "ios", "mac", "windows", "linux")   # the first word of a line of a cells file


class Folder:
    """What one results folder holds. rows = device-runs.csv rows (strings), each with the record's own details
    under keys that start with "_"."""

    def __init__(self, results):
        self.results = os.path.abspath(results)
        self.raw = os.path.join(self.results, "raw")
        self.rows, self.skipped, self.failed = [], [], []
        self.broken = []                           # [(file that is not JSON, why)]
        self.unusable = []                         # [(readable file without a number for this page, why)]
        self.sessions = {}                         # sitting -> its SESSION.json
        self.rejected = {}                         # sitting -> why its runs do not count
        self.withdrawn = {}                        # those of them that were published before -> the same
        self.other_tasks = collections.Counter()   # tasks this page does not show -> runs
        self.commands = {}                         # sitting -> [(cells file, line number, parsed line)]
        self.planned = {}                          # sitting -> the lines it had to run, where they are known for certain
        self.copied = set()                        # the sittings that keep a copy of their list beside the records
        # what a reader has to know of this folder, for example that some runs are not in it: it stands at the head of the page
        self.note = " ".join(_lines(os.path.join(self.results, "page-note.txt")))
        self.devices = []                          # what else names a device, in the form of a SESSION.json

    def named(self):
        """What names the devices; a session says it last."""
        return [*self.devices, *self.sessions.values()]


def only_comparisons(results):
    """The folders that ./bench compare wrote, where a results folder holds nothing else or is one of them; [] where it holds more."""
    raw = os.path.join(results, "raw")
    names = [name for name in sorted(os.listdir(raw)) if not name.startswith(".") and (name.endswith(".jsonl") or os.path.isdir(os.path.join(raw, name)))
             ] if os.path.isdir(raw) else []
    folders = [results] if is_comparison(results) else [os.path.join(raw, name) for name in names]
    return folders if all(map(is_comparison, folders)) else []


def is_comparison(folder):
    return os.path.isfile(os.path.join(folder, "compare.json"))


def ynnpack_rounds(raw):
    """Campaigns read by scripts/ynnpack_onoff.py, including their anchor phases."""
    rounds = set()
    for path in glob.glob(os.path.join(raw, "*", "compare.json")):
        manifest = read_json(path)
        if isinstance(manifest, dict) and manifest.get("purpose") == "ynnpack-onoff":
            rounds.add(os.path.basename(os.path.dirname(path)))
    return rounds


def read(results, say=lambda words: None):
    """-> Folder. A record that cannot be read or used is listed in .broken or .unusable and never stops the rest. say: is told how
    far it is."""
    import render_leaderboard
    render_leaderboard.use_results(results)
    folder = Folder(results)
    if not os.path.isdir(folder.raw):
        return folder
    rounds = ynnpack_rounds(folder.raw)
    waiting = {name for name in os.listdir(folder.raw) if os.path.isdir(os.path.join(folder.raw, name))} - rounds
    every = len(waiting)
    admitted = load_admission(raw_dirs=[folder.raw])
    for path in sorted(glob.glob(os.path.join(folder.raw, "*", "SESSION.json"))):
        name = os.path.basename(os.path.dirname(path))
        if name in rounds:
            continue
        session = read_json(path)
        if not isinstance(session, dict):
            folder.broken.append((_rel(folder, path), "not a readable JSON object"))
            continue
        if os.path.isfile(os.path.join(os.path.dirname(path), list_copy.SPREAD)):
            continue        # its records are left out below: no run, no list and no session of this page
        folder.sessions[name] = session
        if not admitted.get(name, True):
            if words := withdrawn_words(session):
                folder.withdrawn[name] = words
            folder.rejected[name] = words or build_summary.why_rejected(session)
    seen, screens = set(), {}
    for path, record, key in build_summary.iter_device_records(raw_dirs=[folder.raw], with_source_key=True,
                                                               exclude_comparisons=True):
        seen.add(path)
        waiting.discard(path[len(folder.raw) + 1:].split(os.sep, 1)[0])
        say(f"read {len(seen):,} files of records, of {every - len(waiting):,} of {every:,} folders")
        try:
            if build_summary.is_engine_trial(record):
                continue
            row = build_summary.device_row(path, record, screens, raw_dirs=[folder.raw])
            if row is None:
                folder.unusable.append((_rel(folder, path), "it has no measurements"))
                continue
            details, passes = _details(folder, path, record, key), []
            for row in build_summary.launch_pass_rows(row, path, record):       # a launch with its passes inside it: one row for each, as in the summary
                row = build_summary.as_csv_row(row)
                row.update(details)
                row["engine_version"] = _program(row)
                # where the judge finds the record again (render_leaderboard._raw_file), also in a folder outside this checkout: the job of
                # a device lab and the whole reply stand in no column
                row.update(source=path, source_record=key, _means=means_held(row, record.get("metrics") or {}))
                if row["campaign"] in folder.withdrawn:
                    row["_withdrawn"] = folder.withdrawn[row["campaign"]]
                passes.append(row)
        except (AttributeError, TypeError, ValueError, LookupError) as error:
            folder.unusable.append((_rel(folder, path), f"its fields do not have the expected form ({error})"))
            continue
        for row in passes:
            _take(folder, row, _rel(folder, path))
    # LiteRT-LM's time to the first token as the summary has it: the measured step in place of the average one that the engine adds
    folder.rows = [{**row, **{k: v for k, v in build_summary.as_csv_row(full).items() if k.startswith(("ttft_", "reply_"))}}
                   for row, full in zip(folder.rows, build_summary.with_first_tokens(folder.rows))]
    build_summary.mark_first_ever_launches(folder.rows)     # as in the summary: a launch that built the cache is out with every pass
    build_summary.mark_the_models_word(folder.rows)
    build_summary.cpu_library.fill(folder.rows)
    folder.rows[:] = in_cells(folder.rows, all_sessions=True)      # the page says why a withdrawn number is gone
    say("looking for files that cannot be read")
    folder.broken += [(_rel(folder, p), why) for p, why in _unreadable(folder.raw, seen)]
    for name in sorted(set(os.listdir(folder.raw)) - rounds):
        if os.path.isdir(os.path.join(folder.raw, name)):
            _read_notes(folder, name)
    return folder


def _take(folder, row, name):
    """One run into .rows, or into the list that says why the page does not show it."""
    if not all(row[k] for k in ("device", "runtime", "model_id", "task", "timestamp")):
        folder.unusable.append((name, "it does not name its device, runtime, model, task and time"))
    elif not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}:\d{2})?", row["timestamp"]):
        folder.unusable.append((name, f"its time is {row['timestamp'][:30]!r}"))
    elif not SPEED_TASK.match(row["task"]):
        if os.path.normpath(row["campaign"]).split(os.sep)[0] not in folder.rejected:
            folder.other_tasks[row["task"]] += 1
    else:
        row["campaign"] = os.path.normpath(row["campaign"]).split(os.sep)[0]
        if run_flags.lost_question(row) and not row["text_check"].startswith("FAIL"):
            row["text_check"] = "FAIL:" + run_flags.NO_QUESTION     # the text check rule then leaves the run out
        folder.rows.append(row)


def add_from_summary(folder, left_out):
    """The runs whose records this clone keeps off the disk (left_out, bench_common.left_out_records) from the summary beside them:
    every number, and which sessions do not count. -> how many; None where the summary does not say which count."""
    path = os.path.join(folder.results, "summary", "device-runs.csv")
    try:
        with open(path, encoding="utf-8", newline="") as fh:
            read = csv.DictReader(fh)
            if not {"source", "session_rejected"} <= set(read.fieldnames or ()):
                return None
            rows = [row for row in read if left_out is None or row["source"] in left_out]
    except OSError:
        return None
    return add_summary_rows(folder, rows)


def add_summary_rows(folder, rows):
    """Add a selection of device-runs.csv to a folder, as for a sparse checkout."""
    before = len(folder.rows)
    for row in rows:
        name, row["campaign"] = (row[key].split("results/", 1)[-1] for key in ("source", "campaign"))
        row["campaign"] = row["campaign"].split("raw/", 1)[-1]
        key = row.get("source_record") or ""
        row.update({"_record": name + (f" ({'record ' + key if not key.startswith('line:') else key})" if key else ""), "_command": "",
                    "_build": "", "_sha256": row.get("model_sha256") or "", "_revision": "", "_known_by": "" if row.get("model_sha256") else "name", "_commit": "", "_unit": "", "_input_file": ""})
        sitting = row["campaign"].split("/")[0]
        if row["session_rejected"]:
            folder.rejected[sitting] = row["session_rejected"]
        known = folder.sessions.setdefault(sitting, {"started": row["timestamp"]})
        known["started"] = min(known["started"], row["timestamp"])
        _take(folder, row, name)
    return len(folder.rows) - before


def _rel(folder, path):
    return os.path.relpath(path, folder.results)


def read_json(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def means_held(row, metrics):
    """The speeds of which a record holds the mean of the program's repetitions, while its row shows one of them: the records of
    llama.cpp's own test until 2026-12-23. The later ones hold the repetition itself."""
    held = []
    for speed, name in (("prefill", "promptTokensPerSecond"), ("decode", "decodeTokensPerSecond")):
        mean, shown = row[f"{speed}_tps_mean"], row[f"{speed}_tps"]
        if metrics.get(name) and mean and shown and math.isclose(metrics[name], float(mean), rel_tol=1e-4) \
                and not math.isclose(float(mean), float(shown), rel_tol=1e-4):
            held.append(speed)
    return tuple(held)


def _details(folder, path, record, key):
    """What the page says about one run besides its numbers."""
    conditions = record.get("conditions") if isinstance(record.get("conditions"), dict) else {}
    model = record.get("model") or {}
    device = record.get("device") or {}
    sha256, said = record_conditions.of_record(record, path)      # an older record does not say it itself
    commit = measured_files.commit_of(record)
    return {"_record": _rel(folder, path) + (f" ({'record ' + key if not key.startswith('line:') else key})" if key else ""),
            "_command": str(conditions.get("engineCommand") or ""),
            "_build": str(conditions.get("engineBuild") or ""),
            "_sha256": measured_files.model_sha256(sha256), "_known_by": measured_files.known_by(said) or ("" if sha256 or commit else "name"), "_commit": commit,
            # the contents of the files that the run opened, for a record that keeps them there and not at the model
            "_opened": tuple(f["sha256"] for f in conditions.get("openedFiles") or [] if isinstance(f, dict) and measured_files.is_sha256(f.get("sha256"))),
            "_opened_files": conditions.get("openedFiles") or (),
            # what memoryGpuNotInResidentMB is a part of: the state the launch stayed in longest, not the peak
            "_gpu_steady_mb": (conditions.get("gpuMemory") or {}).get("steadyMB"),
            "_revision": str(record.get("modelRevision") or model.get("hfRevision") or ""),
            "_hf_revision": model.get("hfRevision"),
            "_unit": str(device.get("serialSha256") or "")[:8],
            "_launch": _launch(record, conditions, os.path.relpath(path, folder.raw).split(os.sep)[0]),
            "_input_file": str(model.get("file") or model.get("primaryFile") or "")}


def _launch(record, conditions, session):
    """What lab_pairs.py reads of a launch in a job of a device-lab phone, or in a session of the bench's own phone whose driver wrote
    the round into the record; None for every other run."""
    job, place = (conditions.get(k) if isinstance(conditions.get(k), dict) else {} for k in ("ddp", "roundPlace"))
    named = all(job.get(k) for k in ("sessionId", "jobId", "runIndex")) or not conditions.get("ddp") and place.get("round")
    return lab_pairs.launch(record, None, None, session) if named else None
def _program(row):
    """The version a run ran, by the name of its file. llama.cpp has two files of one release for Android: the pinned row on the one for
    Snapdragon is stamped b13368-snapdragon, a newer release beside it with the release alone (validate_cells.stamped_release), and
    conditions.engineBuild says that it ran that file, too. Under two kinds of names the two would never be compared."""
    build, version = row["_build"], row["engine_version"]
    return build if build and version and stamped_release(build, version) == version else version


def _unreadable(raw, seen):
    """Record files that iter_device_records passed over without a word, with the reason. A file it dropped as a
    copy of a record it had read is not one of them."""
    out = []
    comparisons = {}
    for path in build_summary.record_paths([raw]):
        if path in seen or build_summary.comparison_campaign_of(path, comparisons) is not None:
            continue
        first = build_summary.first_file(path)
        # Android notes identify a retry even if its JSON was damaged. On
        # Apple devices the gate needs readable data to establish a retry.
        if path.endswith(build_summary.SET_ASIDE) and not build_summary.made_again(path):
            continue
        try:
            if path.endswith(".jsonl"):
                with open(path, encoding="utf-8", errors="replace") as fh:
                    if not any(line.lstrip().startswith("{") for line in fh):
                        continue        # native console log
            if not build_summary.file_records(path) and first:
                raise ValueError("empty file")
        except (OSError, ValueError, AttributeError, TypeError) as error:
            reason = "unreadable first attempt" if first else "not readable as JSON"
            out.append((path, f"{reason} ({str(error)[:80]})"))
    return out


def _stopped(line, code):
    """What a line of FAILURES.txt says of its row. Only a code of 128 or more is the runtime's own: a signal ended it. A smaller one can
    be the bench's, which stops before a run too (another build on the phone, a file that did not get there)."""
    if "no-job-report" in line:
        return "the device lab gave no report of its job"
    if re.search(r"\bpreflight\b", line):
        return "the check before the run stopped it" + (f" ({found[1]})" if (found := re.search(r"\((exit -?\d+)\)", line)) else "")
    said = "the runtime stopped with an error" if (code or 0) >= 128 else "a run of it ended with an error"
    return said + (f" (exit code {code})" if code else "")


@functools.cache
def _weekly_lists():
    """Fallbacks used before the weekly lists changed. These sessions have no copy of their own.
    Keep the old line numbers too. A fallback is not evidence that the whole list was run."""
    return read_json(os.path.join(os.path.dirname(__file__), "weekly_lists.json")) or {}


def _read_notes(folder, name):
    """SKIPPED.txt and FAILURES.txt of a sitting, and the lines of the cells file it ran."""
    base = os.path.join(folder.raw, name)
    for sub in ("", "app-path-android"):
        for line in _lines(os.path.join(base, sub, "SKIPPED.txt")):
            line, _, reason = line.partition(" reason=")
            words = line.split()
            if len(words) < 4 or not words[0].endswith(("SKIP", "SKIPPED")):
                continue
            folder.skipped.append({"sitting": name, "arm": _with_backend(words[1:]), "model_id": words[2], "file": file_of(line),
                                   "task": words[3], "reason": reason.strip(), "beside": beside_of(line)})
        failures = collections.Counter()
        for line in _lines(os.path.join(base, sub, "FAILURES.txt")):
            line = line.partition(" reason=")[0]
            words = line.split()
            words = words[1:] if words and words[0] == "FAIL" else words
            if len(words) < 3:
                continue
            code, context = re.search(r"(?<![\w-])(?:rc|exit)=(-?\d+)", line), re.search(r"\b(?:ctx|context-tokens)=(\d+)", line)
            pick = next((w[8:] for w in words[3:] if w.startswith("sampler=")), "")
            text = "native-prompt=text" in words or words[0].endswith("-prompt-text")
            failures[(_with_backend(words), words[1], file_of(line), words[2], code.group(1) if code else "", beside_of(line),
                      _stopped(line, code and int(code.group(1))), context.group(1) if context else "", pick, text)] += 1
        for (arm, model_id, file, task, code, beside, why, context, pick, text), times in failures.items():
            folder.failed.append({"sitting": name, "arm": arm, "model_id": model_id, "file": file, "task": task,
                                  "code": code, "times": times, "beside": beside, "why": why, "context": context, **({"sampler": pick} if pick else {}),
                                  **({"native-prompt": "text"} if text else {})})
    session = folder.sessions.get(name, {})
    listed = session.get("list")
    cells = session.get("cells") or (listed.get("file") if isinstance(listed, dict) else None)
    # A matrix run by hand has no SESSION.json. Its runner names the list in the provenance file.
    manual = not cells and not session
    if manual:
        cells = next((line[7:] for line in _lines(os.path.join(base, "session_provenance.txt")) if line.startswith("cells: ")), None)
    if isinstance(cells, str) and re.fullmatch(r"[\w./-]+\.cells", cells) and ".." not in cells:
        copy = os.path.join(base, "list.cells")   # the list as it was run; the one of the checkout may be newer
        own = os.path.isfile(copy)
        shown = os.path.basename(cells) if os.path.isabs(cells) else cells      # a place on somebody's computer is not for a page
        if manual:
            rows = _cells(copy if own else os.path.join(ROOT, cells), shown)
            if not any(c["opts"].get("sampler") or c["opts"].get("native-prompt") for c in rows):
                return
            folder.commands[name] = rows
            folder.planned[name] = [c for c in rows if not c["opts"].get("manual")]
            if own:
                folder.copied.add(name)
            return
        folder.copied.update([name] if own else [])
        previous = _weekly_lists()
        if not own and previous.get("sessions", {}).get(name) == cells:
            folder.commands[name] = _cells(("weekly", cells), shown, previous["lists"][cells])
        else:
            folder.commands[name] = _cells(copy if own else os.path.join(ROOT, cells), shown)
        planned = [c for c in folder.commands[name] if c["platform"] == platform_of(session)
                   and session.get("device_key") not in c["exclude_on"]]
        if own or (planned and len(planned) == session.get("cells_expected")):
            folder.planned[name] = planned


def platform_of(session):
    """android, ios, mac or windows, as the lists name it; '' where the sitting does not say."""
    said = str(session.get("platform") or "")
    return {"ddp": "android", "iphone": "ios"}.get(said, said)


def file_of(line):
    """The file= of a cells line or of a line about one, else ''."""
    found = re.search(r"\bfile=(\S+)", line)
    return found.group(1) if found else ""


def beside_of(line):
    """The version that a line names because it runs beside the pinned one (beside=), None where it names none."""
    found = re.search(r"\bbeside=(\S+)", line)
    return found.group(1) if found else None


def _half(words):
    """The end of the name of a row with or without its helper model, "" for any other row."""
    half = drafter_of(words[0]) or next((word[8:] for word in words[3:] if word.startswith("drafter=")), "")
    return f"-drafter-{half}" if half else ""


def _with_backend(words):
    """SKIPPED.txt and FAILURES.txt name a runtime with its processor (litert-lm-gpu) or as runtime plus backend=."""
    runtime = plain_arm(words[0])
    opts = dict(w.split("=", 1) for w in words[3:] if "=" in w)
    backend = "metal" if METAL_BUILD.fullmatch(opts.get("engine-build", "")) else opts.get("backend")
    if backend and not runtime.endswith("-" + backend):
        runtime += "-" + backend
    return runtime + _half(words)


def _lines(path, blank=False):
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return [line.strip() for line in fh if blank or line.strip()]
    except OSError:
        return []


def _parse(text):
    try:
        return parse_line(text)
    except ValueError:
        platform, runtime, model_id, task, *more = text.split()
        if platform not in PLATFORMS:
            raise
        return platform, runtime, model_id, task, dict(option.split("=", 1) for option in more)


def matches_sampler(cell, point):
    """Match the list option to the program's stamp, even when the file itself specifies greedy decoding."""
    pick = cell["opts"].get("sampler")
    return all(matches_prompt(cell["opts"], r) and (not pick or sampler_of(r) == pick) for r in point["rows"])


def row_of(text):
    """(arm, model id, task) of a line of a cells file, None when it is none. An option this checkout does not know is no obstacle."""
    try:
        platform, runtime, model_id, task, opts = _parse(text)
    except ValueError:
        return None
    return arm_of(platform, runtime, opts), model_id, task


def lines_behind(folder, p):
    """The lines of the list that gave this point (standings.make_point): its runtime, model, file and task, first the one with its context."""
    found = [c for c in folder.commands.get(p["sitting"], []) if c["arm"] == p["arm"] and c["model_id"] == p["model_id"]
             and c["task"] == p["task"] and matches_sampler(c, p) and os.path.basename(c["opts"].get("file", p["file"])) == os.path.basename(p["file"])]
    return sorted(found, key=lambda c: c["opts"].get("context-tokens") != p["rows"][-1]["context_tokens"])


def list_lines(path):
    """The lines of a cells file, as _cells reads them."""
    return _cells(path, os.path.basename(path))


_CELLS = {}


def _cells(path, name, lines=None):
    """The lines of a cells file as (file, line text, its number, arm, model id, task, options); [] when it is not in this checkout.
    A line with an option this checkout does not know (the list came from another one) is read by its words."""
    if path not in _CELLS:
        out = []
        if lines is None:
            lines = _lines(path, blank=True)
        for count, raw in enumerate(lines, 1):
            text = raw.split("#", 1)[0].strip()
            try:
                platform, runtime, model_id, task, opts = _parse(text) if text else (None,) * 5
                if platform:
                    out.append({"file": name, "line": text, "number": count, "platform": platform, "arm": arm_of(platform, runtime, opts),
                                "model_id": model_id, "task": task, "opts": opts,
                                "exclude_on": parse_exclude_on(opts["exclude-on"]) if opts.get("exclude-on") else {}})
            except ValueError:
                continue
        _CELLS[path] = out
    return _CELLS[path]

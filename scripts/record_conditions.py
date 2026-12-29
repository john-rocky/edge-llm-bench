#!/usr/bin/env python3
"""The conditions a number shares with somebody else's before the two can stand side by side, for the records of the iPhone
app and the Mac's yardstick: which run of its process a record is, the CPU threads, the bytes of the model file, the size of
the context (docs/check-against.md). The Windows runner (scripts/run_windows_matrix.py, windows/run_job.ps1) writes the same
into its own records, and missing() asks them of those too.

The program itself writes some of them. fill() adds the others to the records of a launch that has just ended, missing()
names what a record still lacks (the conditions note in session_check.py), and read() gives all of them for a comparison, for
records of older runners too, each with what it is known from. None is guessed: what neither the record nor a file of
its session proves stays absent. Other programs write their own conditions. All programs can identify the unit and a Mac build can name its day.
The Android runner records GGML_OPENCL_FA_GMEM in conditions.engineSettings when a phone's GPU setting or set= supplies it.
conditions.openclFaGmem contains the OpenCL program names from the engine's log. An empty list means the switch was on and
the log showed no on-chip attention program.

    python3 scripts/record_conditions.py launch OUTPUT.jsonl --offset BYTES --runs N    the Mac runner, after a launch
    python3 scripts/record_conditions.py folder CAMPAIGN/device-jsonl                   the iPhone runner, after a pull
    python3 scripts/record_conditions.py bundle MODEL_ID DEVICE APP                     the iPhone runner, before a Core AI cell
"""
import argparse
import functools
import json
import logging
import os
import re
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from types import SimpleNamespace

import measured_files
from measured_files import one_hash, parts  # noqa: F401  (the Windows runner imports parts)
import model_bits
import which_unit
from bench_common import LITERT_CPU_THREADS, TEXT_PROMPT, atomic_write, build_day, engine_of, plain_arm, released, text_prompt

ENGINE_DEFAULT = "engine default"   # conditions.threads of a run that set no number (the Android runner's word)
OLD_FILES = measured_files.OLD_FILES
FAMILIES = ("litert-lm", "llama.cpp", "mlx-swift")
TASKS = re.compile(r"native-benchmark-\d+x\d+$|short-chat(?:$|-)|long-context-")
# HFDownloader.sideLoadedNamespaces and ExecuTorchRuntime's: files with no public repository behind them
SIDE_LOADED = ("own/", "local/", "litert-local/", "own-export/")
RUNNER_FORM = 2     # provenance.runnerForm: a runner of this form adds the known conditions; a record without it is older
COMMIT = re.compile(r"[0-9a-f]{40}")
NO_HASH = "the bundle carries no hash"      # a Core AI bundle whose maker left main.hash out: nothing can name it
CPU = re.compile(r"-cpu(-ynnpack)?$")    # the end of the name of an arm that runs on the CPU
WINDOWS = ("2026-10-windows-cli-", "2026-12-windows-undisturbed-")   # the start of metrics.harnessStamp of scripts/run_windows_matrix.py's records


def is_app(record):
    """Whether the iPhone app or the Mac's yardstick measured it, whoever wrote the record down."""
    stamp = (record.get("metrics") or {}).get("harnessStamp") or record.get("harnessStamp") or ""
    return re.match(r"\d{4}-\d\d-\d\d-protocol-r\d", str(stamp)) is not None


def is_windows(record):
    """Whether the Windows runner wrote it (scripts/run_windows_matrix.py)."""
    return str((record.get("metrics") or {}).get("harnessStamp") or "").startswith(WINDOWS)


def family(record):
    return CPU.sub("", plain_arm(record.get("runtime")))


def core_ai(record):
    return str(record.get("runtime") or "").startswith("core-ai")


def on_cpu(record):
    return CPU.search(plain_arm(record.get("runtime"))) is not None


def prompt_words(row):
    """What a fixed-length run read, from a record or a summary row."""
    if not (row.get("task") or "").startswith("native-benchmark-"):
        return ""
    if engine_of(row["runtime"]) == "litert-lm-python":
        return '"How are you", truncated or zero-padded'
    if engine_of(row["runtime"]) != "litert-lm":
        return "random tokens"
    stamp = (row.get("metrics") or {}).get("harnessStamp") or row.get("harnessStamp")
    if (row.get("conditions") or {}).get("nativePrompt") == "text" or text_prompt(row) or TEXT_PROMPT in (stamp or ""):
        return "a text"
    return "one token, repeated"


def clock_words(platform, task, arm, name, metric, row):
    """The clock behind an ordered number, including any change from the recorded interval.
    row is the result of arm_row for the runs used. See measurement.md, TTFT, Prefill and Decode."""
    native = task.startswith("native-benchmark-")
    apple = platform in ("mac", "ios") and not arm.startswith("llama.cpp-drafter-")
    llama, lite = arm.startswith("llama.cpp"), arm.startswith("litert-lm")
    bench = llama and native and not apple
    owner = "llama-bench" if bench else "llama-server" if llama and not apple else name
    if llama and not apple and not native and not any("server" in s or "-pass" in s for s in row["stamps"]):
        owner = "llama-cli" if platform != "linux" and not row.get("request_timed") else "llama-server"
    if arm.startswith("mlx-lm"):
        owner = "MLX Python"
    elif arm.startswith("mlx-swift"):
        owner = "MLX Swift"

    def window(start, stop, change="", instrument=owner):
        return {"owner": instrument, "start": start, "stop": stop, **({"conversion": change} if change else {})}

    prompt, first = "start of the prompt pass", "first output token"
    if metric == "ttft_ms":
        if not native and apple and row["ttft_clock"] != "prompt pass and first pick":
            return window("generation call", "first streamed text", instrument="test app" if "-protocol-r" in " ".join(row["stamps"]) else owner)
        if lite:
            step = "estimated first step" if row["ttft_ends"] else "first step of this pass"
            return window("opening the conversation" if platform == "android" else prompt, first,
                          f"prompt time plus the {step}")
        if platform == "android" and arm.startswith(("onnxruntime-genai", "executorch")):
            return window("opening the conversation", first, "includes the recorded time before the runner started its clock")
        return window(prompt, first, "server prompt_ms excludes delivery to the client" if owner == "llama-server" else "")
    if metric == "prefill_tps":
        if lite:
            return window(prompt, "before the last prompt token", "add the first reply step up to the first output token")
        scores = bench or arm.startswith("onnxruntime-genai") or (arm.startswith("executorch") and "gemma-4" in row["model_id"].lower())
        return window(prompt, "scores ready before the first pick" if scores else first)
    if bench:
        return window("start of the timed decode repetition", "last forced step")
    if lite:
        if row["reply_converted"] and row["wall_reply"]:
            return window("first streamed text", "last streamed text", "count the steps between texts", "test app")
        return window("before the first output token", "last output token",
                      "remove the first step from the reply" if row["reply_converted"] else "rate includes the first step")
    if llama and apple and row["wall_reply"] and not row["reply_converted"] and row["has_reply_rate"]:
        return window("before the first output token", "last output token")
    return window(first, "last output token", "count the steps after the first token" if row["reply_converted"] else "")


def file_name(record):
    """The model file inside its repository, None for a folder (MLX) and for a record that names none."""
    model = record.get("model") or {}
    return model.get("file") or model.get("primaryFile") or None


def llama_threads(cores):
    """LlamaCppRuntime.swift, `let nThreads`: the one rule the app has had since its first version."""
    return max(1, min(8, cores - 2))


def threads(record):
    """(the CPU threads of a CPU run, what says so), (None, None) where nothing does and for a GPU run."""
    conditions, cores = record.get("conditions") or {}, (record.get("device") or {}).get("processorCount")
    said = conditions.get("intraOpThreads") or conditions.get("threads") or conditions.get("cpuThreads")
    if said:
        return said, "the record"
    if conditions.get("cpuThreadsPolicy"):   # ExecuTorch: the number is the engine's, and this build did not log it
        return ENGINE_DEFAULT, "the record"
    if not (is_app(record) and on_cpu(record)):
        return None, None
    if family(record) == "llama.cpp" and isinstance(cores, int):
        return llama_threads(cores), f"the program's rule for the {cores} cores the record names"
    if family(record) == "litert-lm":
        return ENGINE_DEFAULT, "the program sets no number"
    return None, None


def context(record):
    """The size of the context a run allocated, None where the record has none. An MLX cache grows with the text: a size
    in its record is the one the row was asked with, and allocates nothing."""
    metrics, conditions = record.get("metrics") or {}, record.get("conditions") or {}
    return next((v for v in (metrics.get("contextTokensConfigured"), conditions.get("contextTokens"),
                             conditions.get("contextTokensAllocated")) if isinstance(v, int) and v), None)


def said_by_session(record, folder):
    """(the sha256 that a file of the record's own session names for its model file, that file's name). The runners write a
    Core AI bundle's own main.hash there; the rest is in OLD_FILES, with the file that says it."""
    if core_ai(record):
        try:
            text = Path(folder, "session_provenance.txt").read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None, None
        model = re.escape(str((record.get("model") or {}).get("id")))
        found = set(re.findall(rf"^core-ai bundle {model}: .* main\.hash=([0-9a-f]{{64}}|n/a)(?:\s|$)", text, re.M))
        if found == {"n/a"}:
            return None, NO_HASH
        return (found.pop(), "main.hash in session_provenance.txt") if len(found) == 1 else (None, None)
    said = measured_files.old_files()["sessions"].get((os.path.basename(str(folder)), os.path.basename(str(file_name(record)))), {})
    return said.get("sha256"), said.get("said_in")


@functools.lru_cache(maxsize=256)
def _mac_session_files(path, stamp):
    """Index the verified files by runtime and model id. Conflicting entries say nothing."""
    try:
        with open(path, encoding="utf-8") as fh:
            session = json.load(fh)
        own = session.get("schema") == "cloud-week-session.v1" and session.get("device") == "this-mac"
        jobs = session.get("jobs", ()) if own else (session.get("cloud_week") or {}).get("jobs", ())     # scripts/mac_week_import.py writes the second form
        found = {}
        for job in jobs:
            for line in job.get("model_files") or ():
                if (not isinstance(line, dict) or not line.get("runtime") or not line.get("model_id")
                        or not measured_files.is_sha256(line.get("sha256"))):
                    continue
                key = line["runtime"], line["model_id"]
                if found.setdefault(key, line) != line:
                    found[key] = None
        return found
    except (OSError, ValueError, AttributeError, KeyError, TypeError):
        return {}


def mac_session_files(folder):
    """Verified model files of this sitting, or an empty index for an older session."""
    path = os.path.join(folder, "SESSION.json")
    try:
        stamp = os.stat(path).st_mtime_ns
    except OSError:
        return {}
    return _mac_session_files(path, stamp)


@functools.lru_cache(maxsize=256)
def _file_mismatch(folder, runtime, model, reported, checked):
    logging.getLogger(__name__).warning("%s: %s %s recorded model sha256 %s; SESSION.json checked %s",
                                       os.path.basename(folder), runtime, model, reported, checked)


def mac_model_file(record, folder):
    """The file of this record's job in a weekly Mac session, when it agrees with the record."""
    model = record.get("model") or {}
    runtime, mid = engine_of(record.get("runtime")), model.get("id")
    line = mac_session_files(folder).get((runtime, mid))
    if line is None:
        return None
    if (sha := model.get("sha256")) and sha != line["sha256"]:
        _file_mismatch(folder, runtime, mid, sha, line["sha256"])
        return None
    repo = model.get("hfRepoId")
    revision = record.get("modelRevision") or model.get("hfRevision")
    if (repo and line.get("repo") and repo != line["repo"]
            or revision and line.get("revision") and revision != line["revision"]
            or line.get("file") and os.path.basename(file_name(record) or line["file"]) != os.path.basename(line["file"])):
        return None
    return line


def model_sha256(record, path):
    """The record's checksum or the one its own weekly Mac session verified."""
    line = mac_model_file(record, os.path.dirname(os.path.abspath(path)))
    return (record.get("model") or {}).get("sha256") or (line and line["sha256"])


def of_record(record, path):
    """measured_files.of_record, with the file that the record's own weekly Mac session verified."""
    line = mac_model_file(record, os.path.dirname(os.path.abspath(path)))
    if line and not record["model"].get("sha256"):
        return line["sha256"], "SESSION.json"
    return measured_files.of_record(record, path)


def model_file(record, folder=None):
    """What says which bytes a run read -> sha256, repo, revision (each None when not known) and `why`. A commit of a
    public repository fixes every file in it. `folder`: the record's session under results/raw."""
    if folder and (line := mac_model_file(record, folder)):
        own = (record.get("model") or {}).get("sha256")
        return SimpleNamespace(sha256=own or line["sha256"], repo=line.get("repo") or None,
                               revision=line.get("revision") or None, why="the record" if own else "SESSION.json")
    model = record.get("model") or {}
    repo, name = model.get("hfRepoId") or None, file_name(record)
    revision = str(record.get("modelRevision") or model.get("hfRevision") or "").lower()
    out = SimpleNamespace(sha256=model.get("sha256"), repo=repo, why="the record",
                          revision=revision if COMMIT.fullmatch(revision) else None)
    if not out.sha256 and repo and out.revision:
        out.sha256 = measured_files.at_commit(repo, name, out.revision)
        out.why = "the commit the record names"
    elif not out.sha256 and folder:
        out.sha256, out.why = said_by_session(record, folder)
    return out


def session_folder(path):
    """The session a record's file belongs to: the nearest folder above it that has the session's own notes."""
    return next((str(d) for d in list(Path(path).parents)[:3]
                 if any((d / name).is_file() for name in ("session_provenance.txt", "NOTES.md"))
                 or mac_session_files(d)), None)


def read(record, path=None):
    """The conditions of a stored record -> threads, sha256, repo, revision, context, prompt, run, runs, and why: {name: its source}."""
    conditions = (record.get("conditions") or {}) if is_app(record) else {}
    count, count_why = threads(record)
    file = model_file(record, path and session_folder(path))
    return SimpleNamespace(threads=count, sha256=file.sha256, repo=file.repo, revision=file.revision, context=context(record), prompt=prompt_words(record),
                           run=conditions.get("run"), runs=conditions.get("runs"), why={"threads": count_why, "file": file.why})


# ------------------------------------------------------------------------------------------------ new records

def here(record, session=None):
    """(the sha256 of the file a Mac run has just read, who says so), from the place the program looks first (HFDownloader):
    the folder under Documents/models, then the Hub cache at the commit the record names. A cache names a file by its
    sha256; any other file is read. A Core AI bundle is named by its own main.hash, which the runner wrote into `session`."""
    if core_ai(record):
        sha, why = said_by_session(record, session) if session else (None, None)
        return sha, "bundle" if sha else "none" if why == NO_HASH else None
    model = record.get("model") or {}
    repo, name, revision = str(model.get("hfRepoId") or ""), file_name(record), str(record.get("modelRevision") or "")
    mlx = family(record) == "mlx-swift"
    if not repo or not (mlx or name):
        return None, None
    models = os.environ.get("BENCH_MODELS_DIR") or os.path.expanduser("~/Documents/models")
    folder = os.path.join(models, family(record), repo.replace("/", "__"))
    if not os.path.exists(os.path.join(folder, "config.json" if mlx else name)):
        folder = os.path.join(measured_files.repo_dir(repo), "snapshots", revision or "none")

    def sha(part):
        path = os.path.join(folder, part)
        return (measured_files.blob_sha256(path) or measured_files.sha256_of(path)) if os.path.isfile(path) else None

    found = measured_files.folder_key(folder) if mlx else one_hash(name, sha)
    return (found, "host") if found else (model_file(record).sha256, "commit")


@functools.lru_cache(maxsize=None)
def ask_hub(repo, name, revision):
    """The sha256 the Hub names for a file at a commit, from the head of its answer; the file is not fetched. None without
    a network, and where HF_HUB_OFFLINE is set."""
    if os.environ.get("HF_HUB_OFFLINE", "0").lower() in ("1", "true", "yes", "on"):
        return None

    class Stay(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *_):
            return None    # the hash is in the redirect itself

    url = f"https://huggingface.co/{repo}/resolve/{revision}/{urllib.parse.quote(name)}"
    try:
        with urllib.request.build_opener(Stay).open(urllib.request.Request(url, method="HEAD"), timeout=10) as answer:
            headers = answer.headers
    except urllib.error.HTTPError as error:
        headers = error.headers
    except OSError:
        return None
    sha = str(headers.get("X-Linked-Etag") or "").strip('"')
    return sha if measured_files.is_sha256(sha) else None


def on_the_hub(record, session=None):
    """(the sha256 of the file an iPhone run read, who says so): a list of ours, this computer's Hub cache or the Hub itself
    has it for the commit the record names. A Core AI bundle as in here()."""
    if core_ai(record):
        return here(record, session)
    file, name = model_file(record), file_name(record)
    if not file.sha256 and file.repo and file.revision:
        folder = os.path.join(measured_files.repo_dir(file.repo), "snapshots", file.revision)
        file.sha256 = one_hash(name, lambda part: measured_files.blob_sha256(os.path.join(folder, part))
                               or ask_hub(file.repo, part, file.revision)) if name else measured_files.folder_key(folder)
    return file.sha256, "commit"


def asks(record):
    """Whether the conditions below are asked of a record: the app's four engines on the tasks whose speeds are compared, and
    every record of the Windows runner."""
    return is_windows(record) or is_app(record) and (family(record) in FAMILIES or core_ai(record)) and TASKS.match(str(record.get("task") or "")) is not None


def fill(record, run=None, runs=None, sha256=None, sha_source=None):
    """Adds to a new record of the app what it lacks of its conditions. `run`: which run of its launch it is, for a task
    whose record does not say. `sha256`: of the file it read, `sha_source` who read it: "host" = the bytes on this
    computer, "commit" = the commit the record names, "bundle" = the main.hash inside a Core AI bundle,
    "none" = that bundle has none."""
    if not asks(record):
        return record
    provenance = record["provenance"] = {**(record.get("provenance") or {}), "runnerForm": RUNNER_FORM}
    conditions = record.setdefault("conditions", {}) or {}
    if core_ai(record) and isinstance(conditions.get("trial"), int):    # its benchmark counts from 0, the warm-up trial
        run, runs = conditions["trial"] + 1, None
    if run and "run" not in conditions:
        conditions.update({"run": run, "runs": runs} if runs else {"run": run})
    count, said_by = threads(record)
    if count == ENGINE_DEFAULT and family(record) == "litert-lm":    # the number this version of the engine sets itself
        count = LITERT_CPU_THREADS.get(record.get("engineVersion"), count)
    if count and "intraOpThreads" not in conditions:
        conditions["threads"] = count
        if isinstance(count, int) and said_by != "the record":
            conditions["threadsChosenBy"] = "engine" if family(record) == "litert-lm" else "bench"
    if sha256 and record["model"].get("sha256") in (None, sha256):
        record["model"]["sha256"], provenance["modelShaSource"] = sha256, sha_source
    elif sha_source == "none" and not record["model"].get("sha256"):
        provenance["modelShaSource"] = sha_source
    record["conditions"] = conditions
    if not conditions:
        del record["conditions"]
    return record


def fill_in_order(records, sha_of, runs=None):
    """fill() for the records of one cell in the order they were measured: a cold run begins a launch. Runs whose first one
    is not among them stay without a number."""
    run, shas = 0, {}
    for record in records:
        if not asks(record):
            continue
        cold = (record.get("metrics") or {}).get("coldRun")
        run = 1 if cold else run + 1 if run else 0
        key = (record["runtime"], record["model"].get("hfRepoId"), file_name(record), record.get("modelRevision"))
        if key not in shas:
            shas[key] = sha_of(record)
        # A later pull can insert an earlier reply. Recompute only numbers we inferred.
        provenance = record.get("provenance") or {}
        conditions = record.get("conditions") or {}
        if provenance.get("runSource") == "coldRun order":
            conditions.pop("run", None)
        inferred = run and not cold and not runs and "run" not in conditions and not isinstance(conditions.get("trial"), int)
        fill(record, run, runs, *shas[key])
        if inferred:
            record["provenance"]["runSource"] = "coldRun order"


def name_helper(record, iphone=None):
    """Says in conditions.drafter where the helper model is: "inside" the model's file (LiteRT-LM), or "beside" it, a repository of its own
    (MLX). That one gets the sha256 of its content: on a Mac read where the program looks, on an iPhone, which cannot be read, that of the
    commit that the app names, as for the model itself."""
    helper = (record.get("conditions") or {}).get("drafter")
    if not isinstance(helper, dict) or "where" in helper:
        return
    repo = helper.get("repo")
    helper["where"] = "beside" if repo or helper.get("file") else "inside"
    if not repo or helper.get("sha256"):
        return
    import drafters
    known = drafters.load_table().get(family(record), {}).get(record["model"].get("hfRepoId"), {}).get(repo, {})
    registered = helper.get("revision") and helper["revision"] == known.get("revision")
    sha, how = (iphone or here)({**record, "model": {"hfRepoId": repo}, "modelRevision": helper.get("revision")})
    if not iphone and how != "host":        # only what this computer holds says what ran on it
        return
    if not sha and registered and iphone:       # the Hub gave no answer
        sha = known.get("sha256")
    if not sha:
        return
    helper["sha256"] = sha
    if sha == known.get("sha256") and known.get("revision"):
        helper["revision"] = known["revision"]
    elif registered and not iphone:       # the folder was changed after the download
        helper.pop("revision", None)


def new_form(record):
    """Only call a runner older in the note when its form is absent or below RUNNER_FORM."""
    version = (record.get("provenance") or {}).get("runnerForm")
    if version is None:
        return False
    if isinstance(version, str) and re.fullmatch(r"[0-9]+", version):
        try:
            return int(version) >= RUNNER_FORM
        except ValueError:  # Too many digits to convert.
            return True
    # An unknown stamp is no evidence for the older-runner wording.
    return not isinstance(version, (int, float)) or version >= RUNNER_FORM


def no_hash(record):
    """Whether it ran a Core AI bundle that carries no hash. That is the bundle's own lack: the record says it and is taken."""
    return core_ai(record) and (record.get("provenance") or {}).get("modelShaSource") == "none"


def bundle_on_phone(model_id, device, app):
    """The line of session_provenance.txt that says which Core AI bundle lies on an iPhone, read from the phone: the main
    asset its metadata.json names, and the hash that asset carries, "n/a" where it carries none (as the Mac runner says it).
    Only the phone's own list of the asset's files says that there is none: a read that failed says nothing about it."""
    source = Path(measured_files.ROOT, "ios/BenchmarkApp/Sources/Runtimes/CoreAIRuntime.swift").read_text(encoding="utf-8")
    known = re.search(rf'case "{re.escape(model_id)}":\s*return \("([^"]+)"', source)
    if not known:
        raise ValueError(f"{model_id} has no bundle folder in CoreAIRuntime.swift")
    folder = f"Documents/CoreAIModels/{known[1]}"
    with tempfile.TemporaryDirectory() as temp:
        def pull(name):
            to = Path(temp, os.path.basename(name))
            ran = subprocess.run(["xcrun", "devicectl", "device", "copy", "from", "--device", device, "--domain-type", "appDataContainer",
                                  "--domain-identifier", app, "--source", f"{folder}/{name}", "--destination", str(to)],
                                 capture_output=True, text=True, errors="replace", timeout=120)
            if ran.returncode or not to.is_file():
                raise ValueError(f"{folder}/{name} was not read from the phone: {(ran.stderr or ran.stdout).strip()[-200:]}")
            return to.read_bytes()

        def names(directory):
            to = Path(temp, "files.json")
            ran = subprocess.run(["xcrun", "devicectl", "device", "info", "files", "--device", device, "--domain-type", "appDataContainer",
                                  "--domain-identifier", app, "--subdirectory", f"{folder}/{directory}", "-j", str(to)],
                                 capture_output=True, text=True, errors="replace", timeout=120)
            found = [] if ran.returncode else json.loads(to.read_text(encoding="utf-8"))["result"]["files"]
            if not found:       # an asset has files: an empty list is no answer
                raise ValueError(f"the files of {folder}/{directory} were not listed: {(ran.stderr or ran.stdout).strip()[-200:]}")
            return {os.path.basename(e["relativePath"].rstrip("/")) for e in found}
        asset = json.loads(pull("metadata.json"))["assets"]["main"]
        try:
            found = pull(asset + "/main.hash").hex()
        except ValueError:
            if "main.hash" in names(asset):
                raise
            found = "n/a"
        return f"core-ai bundle {model_id}: phone {folder} main={asset} main.hash={found}"


def missing(record):
    """The conditions a record does not state, as words. A file without a public repository is one that nobody else can have,
    so its hash is not asked for."""
    if not asks(record):
        return []
    conditions, model = record.get("conditions") or {}, record["model"]
    mlx = family(record) == "mlx-swift"
    known = model.get("sha256") or no_hash(record) or mlx and COMMIT.fullmatch(str(record.get("modelRevision") or ""))
    run, cpu, size = conditions.get("run"), on_cpu(record), context(record)
    if is_windows(record):
        # a llama-bench run is two processes, and each launch's tests say which repetition its number is; the CPU llama.cpp
        # arm's name ends with no "-cpu"; an NPU file fixes its own size, which the record says in words
        launches = conditions.get("launches") or []
        run = run or bool(launches) and all(launch.get("llamaBenchTests") for launch in launches)
        cpu = cpu or record.get("runtime") == "llama.cpp"
        size = conditions.get("contextTokens")
    return [word for word, absent in (
        ("which run of its process it is (conditions.run)", not run),
        ("the CPU threads (conditions.threads)", cpu and not conditions.get("threads")),
        ("the sha256 of the model file (model.sha256)",
         not known and not str(model.get("hfRepoId") or "").startswith(SIDE_LOADED)),
        ("the size of the context", not mlx and not size)) if absent]


def add_machine(record, mac=False):
    """The machine that ran it, as its runner read it (BENCH_UNIT), never the computer that a phone hangs on. For a Mac also the day of a build
    that is no release: a date in its version, or that of the program that `./bench compare` was given."""
    if which_unit.valid(unit := os.environ.get("BENCH_UNIT")):
        record.setdefault("unit", unit)
    version = record.get("engineVersion")
    if mac and not released(version):
        day = build_day(version, version) or is_app(record) and os.environ.get("BENCH_OWN_PROGRAM_DAY")
        if day:
            record.setdefault("release_day", day)


def fill_launch(output, offset=0, runs=None):
    """The records a Mac launch appended to `output` from byte `offset` on. A line a time limit cut off stays as it is."""
    raw = output.read_bytes() if output.exists() else b""
    if offset and raw[offset - 1:offset] != b"\n":
        raise ValueError(f"{output}: byte {offset} is not the start of a line")
    lines, records = raw[offset:].splitlines(keepends=True), {}
    for i, line in enumerate(lines):
        try:
            records[i] = json.loads(line)
        except ValueError:
            if i < len(lines) - 1 or line.endswith(b"\n"):
                raise
    if not records:
        return
    before = {i: json.dumps(record) for i, record in records.items()}
    fill_in_order(list(records.values()), lambda record: here(record, output.parent), runs)
    for i, record in records.items():
        add_machine(record, mac=True)
        if is_app(record):
            name_helper(record)
        text, end = lines[i].rstrip(), lines[i][len(lines[i].rstrip()):]
        if json.dumps(record) != before[i]:      # a line with nothing to add keeps the program's own bytes
            text = json.dumps(record, ensure_ascii=text.isascii()).encode()     # a line end that a reply holds stays escaped
        lines[i] = text + (end if end.endswith(b"\n") else end + b"\n")
    mode = output.stat().st_mode & 0o777
    with atomic_write(output, "wb") as fh:
        os.fchmod(fh.fileno(), mode)
        fh.write(raw[:offset] + b"".join(lines))


def fill_folder(folder, mac=False):
    """The records of an iPhone sitting or native import, one file each."""
    cells = {}
    for path in folder.glob("*.json"):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except ValueError:
            continue    # session_check.py names it
        if not isinstance(record, dict) or not record.get("runtime"):
            continue
        key = (record["runtime"], record["model"].get("id"), record["task"], text_prompt(record)) if asks(record) else None
        cells.setdefault(key, []).append((str(record.get("timestamp") or ""), str(path), record, json.dumps(record)))
        add_machine(record, mac)
    for cell in cells.values():
        cell.sort(key=lambda r: r[:2])
        fill_in_order([record for _, _, record, _ in cell], lambda record: on_the_hub(record, folder.parent))
        for _, path, record, before in cell:
            name_helper(record, on_the_hub)
            if json.dumps(record) != before:
                with atomic_write(path, "w", encoding="utf-8") as fh:
                    fh.write(json.dumps(record, indent=2, sort_keys=True, ensure_ascii=False) + "\n")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="command", required=True)
    launch = sub.add_parser("launch")
    launch.add_argument("output", type=Path)
    launch.add_argument("--offset", type=int, default=0)
    launch.add_argument("--runs", type=int)
    folder = sub.add_parser("folder")
    folder.add_argument("folder", type=Path)
    folder.add_argument("--mac", action="store_true")
    bundle = sub.add_parser("bundle")
    for name in ("model_id", "device", "app"):
        bundle.add_argument(name)
    args = ap.parse_args(argv)
    try:
        if args.command == "launch":
            fill_launch(args.output, args.offset, args.runs)
        elif args.command == "folder":
            fill_folder(args.folder, args.mac)
        else:
            print(bundle_on_phone(args.model_id, args.device, args.app))
    except (KeyError, OSError, ValueError, subprocess.SubprocessError) as exc:
        print(f"record_conditions: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

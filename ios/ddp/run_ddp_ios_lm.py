#!/usr/bin/env python3
"""Runs one cell of the bench app on a Developer Device Platform (DDP) iPhone and writes its records.

DDP runs iOS as XCTest (`gcloud beta device-run sessions submit xctest`). The archive from
ios/ddp/build_xctest.sh holds the lab build of the app (ios/BenchmarkApp/project-ddp.yml) and its test
(Tests/DDP), which runs the app's own headless path once, in the app's process, with the words in
Documents/yardstick_args.json: the argv scripts/bench_matrix_iphone.sh gives the app on the attached
iPhone. One call = one cell = one session (one device, one job): the model is pushed from a
content-addressed object in --bucket (uploaded from the local HF cache only when it is missing),
the argv file from the campaign's ddp/ directory; Documents/results/ and Documents/out/ are pulled
back, and the app's records are written with the session's identity:

  <campaign>/device-jsonl/<the app's record name>   + device.ddp, conditions.ddp (build_summary reads it)
  <campaign>/console_<runtime>_<model>_<task>.txt   the run's stdout and stderr, under the attached
                                                    iPhone runner's name (appended, one header per session)
  <campaign>/ddp/<session>/                         plan.json, ddp_session.json, args.json, console.txt,
                                                    records.txt, yardstick.done
  <campaign>/ddp-raw/<session>/                     the pulled tree as the lab returned it (gitignored;
                                                    the lab's system.log and junit.xml are kept here)

  ios/ddp/run_ddp_ios_lm.py --device iphone16pro-18-3 --model-id litert-community/Qwen3-1.7B --backend gpu --dry-run
  ios/ddp/run_ddp_ios_lm.py --device iphone16pro-18-3 --model-id litert-community/Qwen3-1.7B --backend gpu  # billed
  ios/ddp/run_ddp_ios_lm.py --runtime llama.cpp --extra-catalog <file> --model-id <an id of it> --backend cpu …
  ios/ddp/run_ddp_ios_lm.py --runtime executorch --extra-catalog <file> --model-id own-export/<…> --model-file <pte> --model-file <tokenizer> …
  ios/ddp/run_ddp_ios_lm.py --runtime mlx-swift --model-id mlx-community/Qwen3.5-0.8B-MLX-4bit …
  ios/ddp/run_ddp_ios_lm.py … --collect <session id>     # wait for a session submitted earlier with the same flags
  ios/ddp/run_ddp_ios_lm.py --records-only results/raw/<campaign>/ddp/<session id>     # records again, no network

--dry-run prints the plan (JSON lines, then one table) and the gcloud command, and runs no subprocess:
no gcloud, no network (the model is looked up in the local HF cache only); paths are printed
relative to the repository, or with ~ for the home directory. The model ids are ios/ddp/models.json's
(LiteRT-LM) and ios/ddp/models_competitive.json's (the llama.cpp, ExecuTorch and MLX arms; one lab build
per arm: build_xctest.sh --engine, whose archive is the default --archive of the --runtime). A model not
on the Hub (an own export) is pushed from local files: --model-file, once per file of the entry.
--extra-catalog PATH (default: env BENCH_EXTRA_CATALOG) adds the ids of another harness's catalog file
({"<runtime>": [<ModelInfo fields, plus "files">]}, the file ModelCatalog.swift reads) to those two
files, add-only (an id already there is refused, exit 2), and pushes it to
Documents/models/extra-catalog.json so the app's catalog holds the same ids.

Exit status (as litert-samples' run_ddp_ios.py): 0 the job passed and its records are written; 2 bad
inputs (a model id not in models.json, a timeout outside 1m-1h, no archive or one without a manifest
and BUILD_INFO, a device that is not an iPhone, a collected session that does not match the flags);
3 gcloud missing, or a gcloud command that failed or printed something unexpected before the session
ended; 4 the job did not pass (whatever records came back are written); 5 the job passed but no
record or no yardstick.done came back (also when the download failed); 130 interrupted, with the
session named so it can be cancelled.
"""
from __future__ import annotations

import argparse
import contextlib
import datetime
import hashlib
import json
import os
import pathlib
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import zipfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "scripts"))
import before_paid_job  # noqa: E402
import engine_settings  # noqa: E402
import measured_files  # noqa: E402
import record_conditions  # noqa: E402

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(ROOT / "android" / "ddp"))
import billing  # noqa: E402
import scrub  # noqa: E402
MODELS = HERE / "models.json"
MODELS_COMPETITIVE = HERE / "models_competitive.json"
DEFAULT_ARCHIVE = HERE / "out" / "BenchmarkApp-ddp-xctest.zip"
INPUTS = "automation/inputs/edge-llm-bench"
RUNTIME = "litert-lm"  # RuntimeKind.mediaPipe's raw value: the default --runtime
# --runtime (a RuntimeKind raw value) -> the lab build's archive (build_xctest.sh --engine), the app's
# backend flag and its values (none: the arm is fixed by the model, e.g. an ExecuTorch export's delegate).
RUNTIMES = {
    "litert-lm": {"archive": "BenchmarkApp-ddp-xctest.zip", "flag": "--litert-backend", "backends": ("cpu", "gpu")},
    "llama.cpp": {"archive": "BenchmarkApp-ddp-llamacpp-xctest.zip", "flag": "--llama-backend",
                  "backends": ("cpu", "gpu")},
    "executorch": {"archive": "BenchmarkApp-ddp-executorch-xctest.zip", "flag": None, "backends": ()},
    "mlx-swift": {"archive": "BenchmarkApp-ddp-mlx-xctest.zip", "flag": None, "backends": ()},
}


def model_dir(runtime: str) -> str:
    """HFDownloader.modelDirectory(runtime:, …): Documents/models/<runtime raw value>."""
    return f"/Documents/models/{runtime}"


MODEL_DIR = model_dir(RUNTIME)
ARGS_DEST = "/Documents/yardstick_args.json"
EXTRA_CATALOG_DEST = "/Documents/models/extra-catalog.json"  # ModelCatalog.loadExtraCatalog reads it
PULL = ("/Documents/results", "/Documents/out")
# --xctest-timeout by backend
TIMEOUT = {"gpu": "15m", "cpu": "30m"}
# the wait past --xctest-timeout: the lab's preparation (install, a push of up to 2.6 GB) and cleanup
WAIT_MARGIN_MIN = 45
POLL_SECS = 30
DESCRIBE_TRIES = 3
FIND_TRIES = 6
LABEL_MAX = 63
CAMPAIGN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
DEVICE = re.compile(r"[a-z0-9][a-z0-9-]*")
# --task native-benchmark-<prefill>x<decode> (the cells grammar, scripts/validate_cells.py NATIVE_TASK):
# the app calls LiteRT-LM's own benchmark() instead of a task and writes one record per call
# (HeadlessAutoRun.nativeTaskSize in ios/BenchmarkApp/Sources/BenchmarkApp.swift).
NATIVE_TASK_PREFIX = "native-benchmark-"
NATIVE_TASK = re.compile(NATIVE_TASK_PREFIX + r"[1-9]\d*x[1-9]\d*")
EXIT_INPUT, EXIT_GCLOUD, EXIT_JOB, EXIT_RESULTS, EXIT_INTERRUPTED = 2, 3, 4, 5, 130
PROJECT_PLACEHOLDER = billing.PROJECT_PLACEHOLDER


class InputError(Exception):
    """A bad input: exit 2."""


class GcloudError(Exception):
    """A gcloud command that could not run, failed, or printed something unexpected: exit 3."""


# ---------------------------------------------------------------- helpers

def shown(path) -> str:
    """A path as printed: relative to the repository when inside it, else with ~ for the home dir."""
    p = os.path.abspath(str(path))
    root, home = str(ROOT), os.path.expanduser("~")
    if p == root or p.startswith(root + os.sep):
        return os.path.relpath(p, root)
    if p.startswith(home + os.sep):
        return "~" + p[len(home):]
    return p


def label_value(text) -> str:
    """A label value in the GCP label form (lowercase, digits, - and _, <= 63 bytes), as android/ddp/run_ddp.py."""
    return re.sub(r"[^a-z0-9_-]", "-", str(text).lower())[:LABEL_MAX]


def sha256_file(path) -> str:
    p = pathlib.Path(path).resolve()
    try:
        st = p.stat()
    except OSError:
        st = None
    key = (str(p), st.st_size, st.st_mtime_ns) if st is not None else None
    lock = None
    if key is not None:
        with _BATCH_LOCK:
            if _FILE_SHAS is not None:
                if key in _FILE_SHAS:
                    return _FILE_SHAS[key]
                lock = _OBJECT_LOCKS.setdefault(f"sha256:{key[0]}", threading.Lock())
    if lock is not None:
        with lock:
            with _BATCH_LOCK:
                if _FILE_SHAS is not None and key in _FILE_SHAS:
                    return _FILE_SHAS[key]
            h = hashlib.sha256()
            with open(path, "rb") as fh:
                for block in iter(lambda: fh.read(1 << 20), b""):
                    h.update(block)
            digest = h.hexdigest()
            with _BATCH_LOCK:
                if _FILE_SHAS is not None:
                    _FILE_SHAS[key] = digest
            return digest
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def tail(text: str, lines: int = 8) -> str:
    return "\n".join(text.strip().splitlines()[-lines:])


def load_models(extra_catalog=None) -> dict:
    """models.json (LiteRT-LM) and models_competitive.json, plus the entries of extra_catalog (a
    BENCH_EXTRA_CATALOG file); every entry gets its runtime and file list."""
    out = {}
    for path, default_runtime in ((MODELS, RUNTIME), (MODELS_COMPETITIVE, None)):
        if not path.is_file():
            continue
        with open(path) as fh:
            for k, v in json.load(fh).items():
                if k.startswith("_"):
                    continue
                v = dict(v)
                v.setdefault("runtime", default_runtime)
                v["files"] = list(v.get("files") or [v["file"]])
                v.setdefault("file", v["files"][0])
                out[k] = v
    if extra_catalog:
        for k, v in load_extra_catalog(extra_catalog).items():
            if k in out:
                raise InputError(f"--extra-catalog {shown(extra_catalog)}: {k!r} is already in {shown(MODELS)} or "
                                 f"{shown(MODELS_COMPETITIVE)} (the extra catalog only adds ids)")
            out[k] = v
    return out


def load_extra_catalog(path) -> dict:
    """A BENCH_EXTRA_CATALOG file -> {id: {"runtime", "hfRepoId", "files", "file"}}. The file is
    {"<runtime>": [<entry>, ...]} with the cells runtime words of RUNTIMES as keys (keys starting
    with _ are comments); an entry has ModelInfo's fields (ios/BenchmarkApp/Sources/Models/
    ModelCatalog.swift reads the same file) and an optional "files", the files pushed together
    (default: [primaryFile])."""
    try:
        with open(path) as fh:
            data = json.load(fh)
    except (OSError, ValueError) as exc:
        raise InputError(f"--extra-catalog {shown(path)}: {exc}") from None
    if not isinstance(data, dict):
        raise InputError(f"--extra-catalog {shown(path)}: not a {{runtime: [entries]}} object")
    out = {}
    for runtime, entries in data.items():
        if runtime.startswith("_"):
            continue
        if runtime not in RUNTIMES or not isinstance(entries, list):
            raise InputError(f"--extra-catalog {shown(path)}: {runtime!r} is not a list under a runtime of "
                             f"{', '.join(RUNTIMES)}")
        for e in entries:
            if not (isinstance(e, dict) and all(isinstance(e.get(k), str) and e.get(k)
                                                for k in ("id", "hfRepoId", "primaryFile"))):
                raise InputError(f"--extra-catalog {shown(path)}: a {runtime} entry without id, hfRepoId and "
                                 f"primaryFile ({str(e)[:80]})")
            if e["id"] in out:
                raise InputError(f"--extra-catalog {shown(path)}: {e['id']!r} twice")
            files = list(e.get("files") or [e["primaryFile"]])
            out[e["id"]] = {"runtime": runtime, "hfRepoId": e["hfRepoId"], "files": files, "file": files[0]}
    return out


def drafter_suffix(app_args):
    return next((f"-drafter-{v}" for k, v in zip(app_args, app_args[1:]) if k in ("--litert-drafter", "--mlx-drafter")), "")


def record_runtime_label(runtime: str, backend, model_id: str, app_args=()) -> str:
    """The record's runtime id, as the app's adapters write it (recordRuntimeLabel)."""
    if runtime in ("litert-lm", "llama.cpp"):
        runtime += "-cpu" if backend == "cpu" else ""
    if runtime == "executorch":
        return "executorch-mlx" if "-mlx-" in model_id else "executorch-xnnpack"
    return runtime + drafter_suffix(app_args)


def has_litert_ynnpack(argv: list) -> bool:
    """True when the app's argv enables LiteRT-LM's YNNPACK CPU kernels (--litert-ynnpack on)."""
    return any(argv[i:i + 2] == ["--litert-ynnpack", "on"] for i in range(len(argv) - 1))


def parse_build_info(text: str) -> dict:
    """BUILD_INFO's key=value lines (build_xctest.sh)."""
    out = {}
    for line in (text or "").splitlines():
        key, sep, value = line.partition("=")
        if sep and key.strip():
            out[key.strip()] = value.strip()
    return out


def manifest_targets(manifest) -> list:
    """The test targets of an .xctestrun: FormatVersion 1 keeps them at the top level, 2 under
    TestConfigurations[].TestTargets[]."""
    if not isinstance(manifest, dict):
        return []
    targets = [v for v in manifest.values() if isinstance(v, dict)]
    for config in manifest.get("TestConfigurations") or []:
        targets += [t for t in (config.get("TestTargets") or []) if isinstance(t, dict)] if isinstance(config, dict) else []
    return targets


def read_archive(path: pathlib.Path) -> dict:
    """The archive's app bundle id (the manifest's TestHostBundleIdentifier), BUILD_INFO, manifest name, sha256."""
    bundle_id = build_info = manifest_name = None
    try:
        with zipfile.ZipFile(path) as zf:
            for name in zf.namelist():
                if name == "BUILD_INFO":
                    build_info = zf.read(name).decode(errors="replace").strip()
                elif name.endswith(".xctestrun") and "/" not in name.lstrip("./") and bundle_id is None:
                    for target in manifest_targets(plistlib.loads(zf.read(name))):
                        if target.get("TestHostBundleIdentifier"):
                            bundle_id = target["TestHostBundleIdentifier"]
                            manifest_name = name.lstrip("./")
                            break
    except (zipfile.BadZipFile, plistlib.InvalidFileException, ValueError, OSError):
        pass
    if not bundle_id or not build_info:
        raise InputError(f"{shown(path)} is not an archive from ios/ddp/build_xctest.sh (no manifest with a "
                         "TestHostBundleIdentifier, or no BUILD_INFO)")
    return {"local": str(path), "bytes": path.stat().st_size, "sha256": sha256_file(path), "bundleId": bundle_id,
            "manifest": manifest_name, "buildInfo": parse_build_info(build_info)}


def model_file(hf_repo: str, filename: str, offline: bool) -> dict:
    """The model's file in the local HF cache and its sha256: the content models/measured-files.json names, else the one
    the Hub has now (measured_files.find). offline: the cache only, no network (uncached = no sha); else a download when
    it is not cached."""
    found = measured_files.find(hf_repo, filename)
    if offline and found.path is None:
        return {"local": None, "bytes": None, "sha256": None, "uncached": found.why}
    if not offline and (found.path is None or found.want is None):
        try:
            from huggingface_hub import hf_hub_download
        except ImportError:
            raise InputError(f"{hf_repo} {filename}: huggingface_hub is not installed (pip install huggingface_hub)")
        at = {"revision": found.want["revision"]} if found.want else {}
        if found.state == measured_files.CUT:
            at["force_download"] = True
        try:
            local = hf_hub_download(hf_repo, filename, **at)
        except Exception as exc:  # noqa: BLE001 — a failed download
            raise InputError(f"{hf_repo} {filename}: download failed: {exc}")
        found = found._replace(path=local, sha256=measured_files.blob_sha256(local))
    try:
        sha = measured_files.check_sha256(found, sha256_file)
    except ValueError as exc:
        raise InputError(str(exc))
    real = os.path.realpath(found.path)
    return {"local": real, "bytes": os.path.getsize(real), "sha256": sha}


def yardstick_args(model_id: str, task: str, runs: int, context_tokens, backend, runtime: str = RUNTIME, extra=()) -> list:
    """The app's argv after `--`, in scripts/bench_matrix_iphone.sh's order."""
    args = ["--yardstick-autorun", "--runtime", runtime, "--model-id", model_id, "--task", task, "--runs", str(runs)]
    if context_tokens:
        args += ["--context-tokens", str(context_tokens)]
    flag = RUNTIMES[runtime]["flag"]
    if flag and backend:
        args += [flag, backend]
    return engine_settings.settings("mlx-native", runtime, [*args, *extra]).args


def console_name(model_id: str, task: str, runtime: str = RUNTIME, app_args=()) -> str:
    """Use the attached phone runner's name for each sampler."""
    suffix = next((f"_sampler-{v}" for k, v in zip(app_args, app_args[1:])
                   if k == "--litert-sampler" and v in ("file", "top1")), "")
    suffix += drafter_suffix(app_args).replace("-drafter-", "_drafter-")
    if ("--native-prompt", "text") in zip(app_args, app_args[1:]):
        suffix += "_prompt-text"
    return "console_" + re.sub(r"[/.]", "_", f"{runtime}_{model_id}_{task}") + suffix + ".txt"


def timeout_minutes(text: str) -> int:
    m = re.fullmatch(r"([1-9]\d*)([mh])", text or "")
    return int(m.group(1)) * (60 if m.group(2) == "h" else 1) if m else 0


# ---------------------------------------------------------------- the plan

def plan(args) -> dict:
    """Everything a submission needs, checked; no subprocess, no network in a dry run."""
    extra = args.extra_catalog
    models = load_models(extra)
    if args.model_id not in models:
        raise InputError(f"--model-id {args.model_id!r} is not in {shown(MODELS)} or {shown(MODELS_COMPETITIVE)} "
                         f"({', '.join(sorted(models))})")
    entry = models[args.model_id]
    runtime = args.runtime
    if runtime not in RUNTIMES:
        raise InputError(f"--runtime {runtime!r}: one of {', '.join(RUNTIMES)}")
    if entry["runtime"] != runtime:
        raise InputError(f"--model-id {args.model_id!r} is a {entry['runtime']} model, not {runtime}; pass "
                         f"--runtime {entry['runtime']}")
    backends = RUNTIMES[runtime]["backends"]
    if backends and args.backend not in backends:
        raise InputError(f"--backend: {' or '.join(backends)} for {runtime}")
    if not backends and args.backend:
        raise InputError(f"--backend: {runtime} takes none (the model fixes the arm)")
    if not DEVICE.fullmatch(args.device or ""):
        raise InputError(f"--device {args.device!r}: a DDP device id, e.g. iphone16pro-18-3")
    if not CAMPAIGN.fullmatch(args.campaign):
        raise InputError(f"--campaign {args.campaign!r}: ^[A-Za-z0-9][A-Za-z0-9._-]*$")
    if args.runs < 1:
        raise InputError(f"--runs {args.runs}: at least 1")
    if args.context_tokens is not None and args.context_tokens <= 0:
        raise InputError(f"--context-tokens {args.context_tokens}: a positive token count")
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", args.task):
        raise InputError(f"--task {args.task!r}: a task id of the app (BenchmarkTaskCatalog), e.g. short-chat")
    if args.task.startswith(NATIVE_TASK_PREFIX):
        if not NATIVE_TASK.fullmatch(args.task):
            raise InputError(f"--task {args.task!r}: {NATIVE_TASK_PREFIX}<prefill>x<decode>, e.g. {NATIVE_TASK_PREFIX}1024x256")
        if runtime not in (RUNTIME, "mlx-swift", "llama.cpp"):
            raise InputError(f"--task {args.task!r} requires --runtime litert-lm, mlx-swift, or llama.cpp (got {runtime})")
    timeout = args.timeout or TIMEOUT[args.backend or "gpu"]
    minutes = timeout_minutes(timeout)
    if not 1 <= minutes <= 60:
        raise InputError(f"--timeout {timeout!r} is not between 1m and 1h (the lab's --xctest-timeout range)")
    if not re.fullmatch(r"[a-z0-9][a-z0-9.-]*", args.xcode_version):
        raise InputError(f"--xcode-version {args.xcode_version!r}: an id of `gcloud beta device-run software-versions list`")
    archive_path = pathlib.Path(args.archive or HERE / "out" / RUNTIMES[runtime]["archive"])
    if not archive_path.is_file():
        raise InputError(f"no test archive at {shown(archive_path)}; run ios/ddp/build_xctest.sh first")
    archive = read_archive(archive_path)
    if "--native-prompt" in (args.app_arg or ()):
        with zipfile.ZipFile(archive_path) as zf:
            if not any(b"--native-prompt" in zf.read(n) for n in zf.namelist() if n.endswith(".app/BenchmarkAppDDP")):
                raise InputError("Update BenchmarkApp and rebuild the iPhone test archive for --native-prompt.")
    archive["object"] = f"{INPUTS}/ios-xctest/{archive['sha256']}/{archive_path.name}"
    archive["url"] = f"{args.bucket}/{archive['object']}"
    bundle = archive["bundleId"]
    local_files = {pathlib.Path(f).name: pathlib.Path(f) for f in (args.model_file or [])}
    if local_files and set(local_files) != set(entry["files"]):
        raise InputError(f"--model-file names {sorted(local_files)}; {args.model_id} needs {entry['files']}")
    model_list = []
    for name in entry["files"]:
        if name in local_files:
            path = local_files[name]
            if not path.is_file():
                raise InputError(f"--model-file {shown(path)}: no such file")
            model = {"local": str(path.resolve()), "bytes": path.stat().st_size, "sha256": sha256_file(path)}
        else:
            # the cache only: a billed run downloads an uncached model later, before its upload
            model = model_file(entry["hfRepoId"], name, offline=True)
        model["file"] = name
        model["object"] = f"{INPUTS}/models/{model['sha256'] or 'UNCACHED'}/{name}"
        model["url"] = f"{args.bucket}/{model['object']}"
        model["dest"] = f"{model_dir(runtime)}/{entry['hfRepoId'].replace('/', '__')}/{name}"
        if args.flat_model_push:  # DDPHarness moves a file pushed into Documents/ to the model directory
            model["dest"] = f"/Documents/{name}"
        model_list.append(model)
    model = model_list[0]
    run = uuid.uuid4().hex[:12]
    campaign_dir = pathlib.Path(args.raw_root) / args.campaign
    args_file = campaign_dir / "ddp" / f"args-{run}.json"
    record_runtime = record_runtime_label(runtime, args.backend, args.model_id, args.app_arg or ())
    build_info = archive["buildInfo"]
    engine_version = build_info.get("engine_version") or build_info.get("litert_lm", "unknown")
    labels = {"harness": "edge-llm-bench", "campaign": label_value(args.campaign),
              "runtime": label_value(record_runtime), "model": label_value(args.model_id.replace("/", "--")),
              "task": label_value(args.task), "backend": args.backend or "model", "deviceid": label_value(args.device),
              "engine": label_value(engine_version), "run": run}
    extra_push = []
    extra_info = None
    if extra:
        extra_path = pathlib.Path(extra).expanduser().resolve()
        extra_info = {"path": str(extra_path), "sha256": sha256_file(extra_path)}
        extra_push = [{"source": str(extra_path), "dest": f"{bundle}:{EXTRA_CATALOG_DEST}"}]
    for source in [m["url"] for m in model_list] + [x["source"] for x in extra_push] + [str(args_file)]:
        if "," in source or "=" in source:
            raise InputError(f"{source}: gcloud takes no ',' or '=' in a pushed path")
    return {"device": args.device, "modelId": args.model_id, "hfRepoId": entry["hfRepoId"], "file": entry["file"],
            "runtime": runtime, "backend": args.backend or "model", "recordRuntime": record_runtime,
            "task": args.task, "runs": args.runs,
            "contextTokens": args.context_tokens, "timeout": timeout, "timeoutMinutes": minutes,
            "xcodeVersion": args.xcode_version, "project": args.project, "bucket": args.bucket,
            "campaign": args.campaign, "campaignDir": str(campaign_dir), "argsFile": str(args_file),
            "args": yardstick_args(args.model_id, args.task, args.runs, args.context_tokens, args.backend, runtime,
                                   args.app_arg or ()),
            "bundleId": bundle, "archive": archive, "model": model, "models": model_list, "labels": labels,
            "run": run,
            "extraCatalog": extra_info,
            "push": [{"source": m["url"], "dest": f"{bundle}:{m['dest']}"} for m in model_list] + extra_push
                    + [{"source": str(args_file), "dest": f"{bundle}:{ARGS_DEST}"}],
            "pull": [f"{bundle}:{p}" for p in PULL],
            "consoleName": console_name(args.model_id, args.task, runtime, args.app_arg or ())}


def submit_command(p: dict) -> list:
    """The `sessions submit xctest` argv (gcloud's; --format and --project are added when it runs)."""
    return ["beta", "device-run", "sessions", "submit", "xctest",
            f"--device={p['device']}",
            f"--test={p['archive']['url']}",
            "--other-files-to-push=" + ",".join(f"{x['source']}={x['dest']}" for x in p["push"]),
            "--paths-to-pull=" + ",".join(p["pull"]),
            f"--xctest-timeout={p['timeout']}",
            f"--xcode-version={p['xcodeVersion']}",
            "--labels=" + ",".join(f"{k}={v}" for k, v in p["labels"].items()),
            "--async"]


def print_plan(p: dict, collect=None) -> None:
    m, a = p["model"], p["archive"]
    cmd = submit_command(p)
    shown_cmd = ["gcloud"] + [c.replace(p["argsFile"], shown(p["argsFile"])) for c in cmd] \
        + ["--format=json", f"--project={p['project']}"]
    print(json.dumps({"plan": {k: p[k] for k in ("device", "modelId", "file", "backend", "recordRuntime", "task",
                                                 "runs", "contextTokens", "timeout", "xcodeVersion", "bundleId",
                                                 "campaign", "run")}}))
    print(json.dumps({"args": p["args"]}))
    print(json.dumps({"model": {"local": shown(m["local"]) if m.get("local") else None, "bytes": m.get("bytes"),
                                "sha256": m.get("sha256"), "object": m["url"], "uncached": m.get("uncached")}}))
    print(json.dumps({"archive": {"local": shown(a["local"]), "bytes": a["bytes"], "sha256": a["sha256"],
                                  "manifest": a["manifest"], "object": a["url"], "buildInfo": a["buildInfo"]}}))
    print(json.dumps({"push": [{**x, "source": shown(x["source"]) if not x["source"].startswith("gs://")
                                else x["source"]} for x in p["push"]]}))
    print(json.dumps({"pull": p["pull"]}))
    print(json.dumps({"labels": p["labels"], "count": len(p["labels"])}))
    print(json.dumps({"command": shown_cmd}))
    rows = [("device", p["device"]),
            ("model", f"{p['modelId']} — {p['file']} ({m['bytes']:,} bytes, sha256 {m['sha256']})"
             if m.get("sha256") else f"{p['modelId']} — {p['file']} (not in the local HF cache: {m.get('uncached')})"),
            ("backend / record runtime", f"{p['backend']} / {p['recordRuntime']}"),
            ("task / runs / context", f"{p['task']} / {p['runs']} / {p['contextTokens'] or 'derived by the app'}"),
            ("push 1 (model)", f"{m['url']} → {p['push'][0]['dest']}"),
            ("push (argv)", f"{shown(p['argsFile'])} → {p['push'][-1]['dest']}"),
            ("pull", ", ".join(p["pull"])),
            ("--xctest-timeout", p["timeout"]),
            ("--xcode-version", p["xcodeVersion"]),
            (f"labels ({len(p['labels'])})", ", ".join(f"{k}={v}" for k, v in p["labels"].items())),
            ("archive", f"{shown(a['local'])} ({a['bytes']:,} bytes, sha256 {a['sha256']}) → {a['url']}"),
            ("archive BUILD_INFO", f"{a['buildInfo'].get('engine_runtime', 'litert-lm')}="
                                   f"{a['buildInfo'].get('engine_version') or a['buildInfo'].get('litert_lm')}, "
                                   f"{a['buildInfo'].get('engine_artifact') or a['buildInfo'].get('litert_lm_artifact')}, "
                                   f"{a['buildInfo'].get('xcode')}"),
            ("records", f"{shown(p['campaignDir'])}/device-jsonl/, {p['consoleName']}")]
    print("\n| field | value |\n|---|---|")
    for k, v in rows:
        print(f"| {k} | {v} |")
    if collect:
        print(f"\n# collecting session {collect}, submitting nothing")
    else:
        print("\n# " + " ".join(shown_cmd))


# ---------------------------------------------------------------- gcloud (the billed path)

def gcloud(*args, project=None) -> str:
    # Some gcloud installs carry `device-run ... xctest` on the alpha track only:
    # DDP_GCLOUD_TRACK=alpha selects it.
    if args[:2] == ("beta", "device-run"):
        args = (os.environ.get("DDP_GCLOUD_TRACK", "beta"), *args[1:])
    cmd = ["gcloud", *args] + ([f"--project={project}"] if project else [])
    try:
        res = subprocess.run(cmd, capture_output=True, text=True)
    except FileNotFoundError:
        raise GcloudError("gcloud is not on PATH; install the Google Cloud CLI and log in") from None
    if res.returncode != 0:
        raise GcloudError(f"`{' '.join(cmd[:6])} ...` failed:\n{tail(res.stderr)}")
    return res.stdout


def gcloud_json(*args, project=None):
    out = gcloud(*args, "--format=json", project=project)
    try:
        return json.loads(out)
    except json.JSONDecodeError:
        raise GcloudError(f"`gcloud {' '.join(args[:6])} ...` printed no JSON:\n{tail(out)}") from None


def object_exists(url: str) -> bool:
    try:
        res = subprocess.run(["gcloud", "storage", "ls", url], capture_output=True, text=True)
    except FileNotFoundError:
        raise GcloudError("gcloud is not on PATH; install the Google Cloud CLI and log in") from None
    return res.returncode == 0


_BATCH_LOCK = threading.Lock()
_OBJECT_LOCKS: dict[str, threading.Lock] = {}
_VERIFIED_OBJECTS: set[str] | None = None
_CATALOG_DEVICES: dict[tuple[str, str], dict | None] | None = None
_FILE_SHAS: dict[tuple[str, int, int], str] | None = None
_BATCH_JOBS: int = 1
_LAYOUT_LOCK = threading.Lock()


@contextlib.contextmanager
def session_batch(jobs: int = 1):
    """Shares verified gs:// object, device-catalog, and sha256 lookups across one matrix batch."""
    global _VERIFIED_OBJECTS, _CATALOG_DEVICES, _FILE_SHAS, _BATCH_JOBS
    with _BATCH_LOCK:
        nested = _VERIFIED_OBJECTS is not None
        if not nested:
            _VERIFIED_OBJECTS = set()
            _CATALOG_DEVICES = {}
            _FILE_SHAS = {}
            _BATCH_JOBS = max(1, int(jobs))
    try:
        yield
    finally:
        if not nested:
            with _BATCH_LOCK:
                _VERIFIED_OBJECTS = None
                _CATALOG_DEVICES = None
                _FILE_SHAS = None
                _BATCH_JOBS = 1


def ensure_object(local, url: str) -> None:
    """Uploads `local` to `url` unless an object is already there (content-addressed: same path, same bytes)."""
    with _BATCH_LOCK:
        if _VERIFIED_OBJECTS is not None and url in _VERIFIED_OBJECTS:
            print(f"in bucket: {url}")
            return
        lock = _OBJECT_LOCKS.setdefault(url, threading.Lock())
    with lock:
        with _BATCH_LOCK:
            if _VERIFIED_OBJECTS is not None and url in _VERIFIED_OBJECTS:
                print(f"in bucket: {url}")
                return
        if object_exists(url):
            print(f"in bucket: {url}")
            with _BATCH_LOCK:
                if _VERIFIED_OBJECTS is not None:
                    _VERIFIED_OBJECTS.add(url)
            return
        if not local:
            raise InputError(f"{url} is not in the bucket and there is no local file to upload")
        print(f"uploading {shown(local)} ({os.path.getsize(local):,} bytes) -> {url}", flush=True)
        gcloud("storage", "cp", str(local), url)
        with _BATCH_LOCK:
            if _VERIFIED_OBJECTS is not None:
                _VERIFIED_OBJECTS.add(url)


def catalog_device(device_id: str, project) -> dict | None:
    key = (device_id, str(project))
    with _BATCH_LOCK:
        if _CATALOG_DEVICES is not None and key in _CATALOG_DEVICES:
            return _CATALOG_DEVICES[key]
        lock = _OBJECT_LOCKS.setdefault(f"device:{project}:{device_id}", threading.Lock())
    with lock:
        with _BATCH_LOCK:
            if _CATALOG_DEVICES is not None and key in _CATALOG_DEVICES:
                return _CATALOG_DEVICES[key]
        found = None
        for entry in gcloud_json("beta", "device-run", "devices", "list", project=project):
            if isinstance(entry, dict) and entry.get("name", "").rsplit("/", 1)[-1] == device_id:
                found = entry
                break
        with _BATCH_LOCK:
            if _CATALOG_DEVICES is not None:
                _CATALOG_DEVICES[key] = found
        return found


def session_id(submitted) -> str | None:
    """The session id from what `submit --async` printed, when it printed one (gcloud 587 prints [])."""
    if isinstance(submitted, list):
        submitted = next((s for s in submitted if isinstance(s, dict)), {})
    if not isinstance(submitted, dict):
        return None
    for value in (submitted.get("name"), (submitted.get("metadata") or {}).get("session")):
        if isinstance(value, str) and "/sessions/" in value:
            return value.rsplit("/", 1)[-1]
    return None


def session_labels(session: dict) -> dict:
    jobs = (session.get("sessionConfig") or {}).get("jobConfigs") or []
    return (jobs[0].get("labels") or {}) if jobs and isinstance(jobs[0], dict) else {}


def session_device(session: dict):
    jobs = (session.get("sessionConfig") or {}).get("jobConfigs") or []
    configs = ((jobs[0].get("allocationConfig") or {}).get("deviceConfigs") or []) if jobs else []
    return ((configs[0].get("requirement") or {}).get("deviceId")) if configs else None


def find_session(run: str, project) -> str | None:
    """The id of the session labelled run=<run> in `sessions list`; retried while the list lags."""
    for attempt in range(FIND_TRIES):
        for session in gcloud_json("beta", "device-run", "sessions", "list", project=project):
            if isinstance(session, dict) and session_labels(session).get("run") == run:
                return session.get("name", "").rsplit("/", 1)[-1] or None
        if attempt + 1 < FIND_TRIES:
            time.sleep(10)
    return None


def describe(sid: str, project) -> dict:
    for attempt in range(DESCRIBE_TRIES):
        try:
            session = gcloud_json("beta", "device-run", "sessions", "describe", sid, "--full", project=project)
            return session if isinstance(session, dict) else {}
        except GcloudError:
            if attempt + 1 == DESCRIBE_TRIES:
                raise
            time.sleep(POLL_SECS)
    raise AssertionError("unreachable")


def wait_for_session(sid: str, project, max_secs: float) -> dict:
    with _BATCH_LOCK:
        jobs = _BATCH_JOBS
    if jobs > 1:
        # When N sessions queue against a single physical iPhone in the DDP pool,
        # the tail session can wait up to (N - 1) * xctestTimeout before starting.
        exec_budget = max(900.0, float(max_secs) - WAIT_MARGIN_MIN * 60.0)
        max_secs = float(max_secs) + (jobs - 1) * exec_budget
    deadline = time.monotonic() + max_secs
    while True:
        session = describe(sid, project)
        report = session.get("sessionReport") or {}
        status = (report.get("status") or {}).get("statusType", "pending")
        if status == "DONE" or report.get("endTime"):
            return session
        if time.monotonic() >= deadline:
            raise GcloudError(f"session {sid} is still {status} after {int(max_secs)} s; "
                              f"`gcloud beta device-run sessions cancel {sid}` stops it")
        print(f"# {status}; next check in {POLL_SECS} s", flush=True)
        time.sleep(POLL_SECS)


def execution_prefix(job: dict):
    """The GCS directory of the job's execution, from any of its output files."""
    for execution in job.get("executionReports") or []:
        for f in execution.get("outputFiles") or []:
            m = re.match(r"(.*/execution-[^/]+/)", (f.get("gcsOutputFile") or {}).get("path", ""))
            if m:
                return m.group(1)
    return None


# ---------------------------------------------------------------- records

def home_as_tilde(obj):
    """obj with the home directory written as ~ in every string: plan.json is committed, and the argv file,
    the campaign directory and the argv push source are host paths."""
    home = os.path.expanduser("~").rstrip(os.sep)
    if isinstance(obj, str):
        return obj.replace(home + os.sep, "~" + os.sep) if home else obj
    if isinstance(obj, dict):
        return {k: home_as_tilde(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [home_as_tilde(v) for v in obj]
    return obj


def write_json(path: pathlib.Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w") as fh:
        json.dump(obj, fh, indent=2, sort_keys=True)
        fh.write("\n")


def pulled_index(raw_dir: pathlib.Path) -> dict:
    """Pulled file name -> path. The lab drops the device path (artifacts/<name>), so files are found by
    name; of two files of one name, the shallower path is taken."""
    index = {}
    for p in sorted(raw_dir.rglob("*"), key=lambda q: (len(q.relative_to(raw_dir).parts), str(q))):
        if p.is_file() and p.name not in index:
            index[p.name] = p
    return index


def ddp_conditions(sid: str, p: dict, session: dict) -> dict:
    report = session.get("sessionReport") or {}
    job = next(iter(report.get("jobReports") or []), {}) or {}
    ex = next(iter(job.get("executionReports") or []), {}) or {}
    jobs = (session.get("sessionConfig") or {}).get("jobConfigs") or [{}]
    action = ((jobs[0] or {}).get("action") or {}).get("iosXcTest") or {}
    prefix = execution_prefix(job)
    return {"sessionId": sid, "jobId": job.get("id"), "jobName": job.get("displayName"),
            "executionId": ex.get("id"),
            "executionDir": prefix.rstrip("/").rsplit("/", 1)[-1] if prefix else None,
            "deviceId": p["device"],
            "sessionStartTime": report.get("startTime"), "sessionEndTime": report.get("endTime"),
            "jobStartTime": job.get("startTime"), "jobEndTime": job.get("endTime"),
            "executionStartTime": ex.get("startTime"), "executionEndTime": ex.get("endTime"),
            "xctestTimeout": action.get("xcTestTimeout") or p["timeout"],
            "xcodeVersion": action.get("xcodeVersion") or p["xcodeVersion"],
            "resultType": (job.get("result") or {}).get("resultType"),
            "runLabel": session_labels(session).get("run") or p["run"],
            "argv": p["args"],
            "modelObject": p["model"]["url"], "modelSha256": p["model"]["sha256"],
            "modelDestination": p["push"][0]["dest"],
            "archiveObject": p["archive"]["url"], "archiveSha256": p["archive"]["sha256"],
            "archiveBuildInfo": p["archive"]["buildInfo"],
            **({"extraCatalogSha256": p["extraCatalog"]["sha256"]} if p.get("extraCatalog") else {})}


def lay_out(session_dir: pathlib.Path) -> dict:
    """Writes the session's records, console and lab files from <campaign>/ddp/<session>/ (plan.json,
    ddp_session.json) and <campaign>/ddp-raw/<session>/ (the pulled tree). No network; the same files
    again on a second call. -> {"records": n, "done": code or None, "notes": [...]}"""
    p = json.loads((session_dir / "plan.json").read_text())
    session = json.loads((session_dir / "ddp_session.json").read_text())
    sid = session_dir.name
    campaign_dir = session_dir.parent.parent
    raw_dir = campaign_dir / "ddp-raw" / sid
    index = pulled_index(raw_dir) if raw_dir.is_dir() else {}
    notes = []
    for name in ("records.txt", "yardstick.done", "console.txt"):
        if name in index:
            shutil.copyfile(index[name], session_dir / name)
        else:
            notes.append(f"no {name} came back")
    names = []
    if "records.txt" in index:
        names = [n.strip() for n in index["records.txt"].read_text().splitlines() if n.strip()]
    else:  # an older test, or a run that ended before writing it: the cell's own record names
        prefix = f"{p['recordRuntime']}_{p['modelId'].replace('/', '_')}_{p['task']}_"
        names = sorted(n for n in index if n.startswith(prefix) and n.endswith(".json"))
    catalog = p.get("catalog") or {}
    device_ddp = {"deviceId": p["device"], "displayName": catalog.get("displayName"),
                  "osVersion": catalog.get("osVersion")}
    cond = ddp_conditions(sid, p, session)
    gate = parse_build_info(index["thermal_gate.txt"].read_text()) if "thermal_gate.txt" in index else {}
    if gate:  # DDPHarness.waitForNominalThermal: the wait before run 1 (Documents/out/thermal_gate.txt)
        waited = gate.get("waited_s", "")
        cond.update(thermalGateWaitedSeconds=int(waited) if waited.isdigit() else None,
                    thermalGateTimedOut=gate.get("timed_out") == "1", thermalGateState=gate.get("state"))
    out = campaign_dir / "device-jsonl"
    from bench_common import text_prompt
    args = p.get("args") or []
    text = ("--native-prompt", "text") in zip(args, args[1:])
    ynnpack_arm = p["recordRuntime"].partition("-drafter-")[0] == "litert-lm-cpu" and has_litert_ynnpack(p.get("args") or [])
    records = []
    for name in names:
        if name not in index:
            notes.append(f"{name} is named in records.txt but did not come back")
            continue
        if name.endswith(".ndjson"):  # an endurance session's turn series, beside its record
            out.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(index[name], out / name)
            continue
        if not name.endswith(".json"):
            continue
        try:
            rec = json.loads(index[name].read_text())
        except (OSError, ValueError) as exc:
            notes.append(f"{name}: not a JSON record ({exc})")
            continue
        got = (rec.get("runtime"), (rec.get("model") or {}).get("id"), rec.get("task"))
        if got != (p["recordRuntime"], p["modelId"], p["task"]):
            notes.append(f"{name}: runtime / model / task {got} is not this cell's; not written")
            continue
        if text_prompt(rec) != text:
            notes.append(f"{name}: wrong native prompt, not written")
            continue
        if ynnpack_arm:
            rec["runtime"] = "litert-lm-cpu-ynnpack" + drafter_suffix(args)
        records.append((rec.get("timestamp") or "", name, rec))
    records.sort()
    sha256 = (p.get("model") or {}).get("sha256")   # of the file that was put on the phone
    record_conditions.fill_in_order([rec for _, _, rec in records], lambda rec: (sha256, "host"), p.get("runs"))
    for i, (_, name, rec) in enumerate(records, 1):
        record_conditions.name_helper(rec, record_conditions.on_the_hub)
        rec.setdefault("device", {})["ddp"] = device_ddp
        rec.setdefault("conditions", {})["ddp"] = {**cond, "runIndex": i}
        write_json(out / name, rec)
    if "console.txt" in index:
        console = campaign_dir / p["consoleName"]
        header = (f"=== DDP session {sid}: {p['device']}, {p['recordRuntime']}, {p['modelId']}, {p['task']}, "
                  f"runs={p['runs']} ===")
        with _LAYOUT_LOCK:
            before = console.read_text(errors="replace") if console.exists() else ""
            if header not in before:
                with open(console, "a") as fh:
                    fh.write(header + "\n" + index["console.txt"].read_text(errors="replace"))
    done = None
    try:
        done = int((session_dir / "yardstick.done").read_text().strip())
    except (OSError, ValueError):
        pass
    return {"records": len(records), "done": done, "notes": notes}


def records_only(session_dir: pathlib.Path) -> int:
    for name in ("plan.json", "ddp_session.json"):
        if not (session_dir / name).is_file():
            print(f"run_ddp_ios_lm.py: --records-only {shown(session_dir)}: no {name} (the dir a run or "
                  "--collect wrote under <campaign>/ddp/)", file=sys.stderr)
            return EXIT_INPUT
    result = lay_out(session_dir)
    p = json.loads((session_dir / "plan.json").read_text())
    for note in result["notes"]:
        print(f"# {note}")
    print(f"{result['records']} record(s) of {p['runs']} run(s) -> {shown(session_dir.parent.parent / 'device-jsonl')}; "
          f"yardstick.done {result['done']}")
    return 0 if result["records"] else EXIT_RESULTS


# ---------------------------------------------------------------- main

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    ap.add_argument("--device", help="a DDP iPhone id (gcloud beta device-run devices list), e.g. iphone16pro-18-3")
    ap.add_argument("--model-id", help="an id of ios/ddp/models.json (the app's catalog id)")
    ap.add_argument("--runtime", default=RUNTIME, choices=sorted(RUNTIMES),
                    help="the app's --runtime: the arm, and the lab build it needs (default: %(default)s)")
    ap.add_argument("--backend", choices=["cpu", "gpu"],
                    help="the arm's backend flag: --litert-backend (litert-lm) or --llama-backend (llama.cpp); "
                         "executorch and mlx-swift take none")
    ap.add_argument("--app-arg", action="append", metavar="WORD",
                    help="one more word for the app's argv, after the cell's own (repeat it), e.g. "
                         "--app-arg=--litert-ynnpack --app-arg=on")
    ap.add_argument("--extra-catalog", metavar="PATH", default=os.environ.get("BENCH_EXTRA_CATALOG") or None,
                    help="another harness's catalog file ({runtime: [ModelInfo fields + files]}): its ids are added "
                         "(add-only) and it is pushed to Documents/models/extra-catalog.json (default: env "
                         "BENCH_EXTRA_CATALOG)")
    ap.add_argument("--model-file", action="append", metavar="PATH",
                    help="push this local file instead of the Hub's (an own export); once per file of the entry")
    ap.add_argument("--task", default="short-chat",
                    help="the app's --task, or native-benchmark-<prefill>x<decode> for LiteRT-LM's own benchmark() "
                         "(default: %(default)s)")
    ap.add_argument("--runs", type=int, default=4, help="the app's --runs: run 1 cold, 2..N warm (default: %(default)s)")
    ap.add_argument("--context-tokens", type=int, help="the app's --context-tokens (default: derived by the app)")
    ap.add_argument("--archive", default=None,
                    help="the archive build_xctest.sh wrote (default: ios/ddp/out/<the --runtime's archive>, "
                         f"e.g. {DEFAULT_ARCHIVE.name} for litert-lm)")
    ap.add_argument("--campaign", default=None,
                    help="results/raw/<campaign> (default: <today>-ddp-<device>-ios)")
    ap.add_argument("--timeout", default=None, help="the lab's --xctest-timeout, 1m to 1h (default: gpu 15m, cpu 30m)")
    ap.add_argument("--xcode-version", default="xcode-26-2", help="the lab's Xcode (software-versions list; default: %(default)s)")
    ap.add_argument("--project", help="the Cloud project the session is billed to (default: $BENCH_CLOUD_PROJECT)")
    ap.add_argument("--bucket", help="gs://<bucket>[/<prefix>] for the content-addressed inputs "
                                     "(default: $BENCH_CLOUD_BUCKET, else gs://<project>-devicerun)")
    ap.add_argument("--flat-model-push", action="store_true",
                    help="push the model to Documents/<file>; the test moves it into the app's model directory")
    ap.add_argument("--dry-run", action="store_true", help="print the plan and the gcloud command; run nothing")
    ap.add_argument("--collect", metavar="SESSION_ID",
                    help="submit nothing: wait for this session (submitted with the same flags) and write its records")
    ap.add_argument("--records-only", metavar="SESSION_DIR",
                    help="records again from results/raw/<campaign>/ddp/<session> (no network); takes nothing else")
    args = ap.parse_args(argv)
    if args.records_only:
        if args.device or args.model_id or args.backend or args.collect or args.dry_run:
            ap.error("--records-only takes the session dir alone")
        return records_only(pathlib.Path(args.records_only))
    if not (args.device and args.model_id):
        ap.error("--device and --model-id are required (or --records-only <session dir>)")
    if RUNTIMES[args.runtime]["backends"] and not args.backend:
        ap.error(f"--backend is required for --runtime {args.runtime}")
    try:
        print(billing.who_pays(args), flush=True)
    except billing.NotNamed as why:
        print(f"run_ddp_ios_lm.py: {why}", file=sys.stderr)
        return EXIT_INPUT
    if not args.dry_run:
        billing.hide_names(args)
    args.project = args.project or PROJECT_PLACEHOLDER
    args.bucket = args.bucket or f"gs://{args.project}-devicerun"
    args.campaign = args.campaign or f"{datetime.date.today().isoformat()}-ddp-{args.device}-ios"
    args.raw_root = os.environ.get("BENCH_RAW_ROOT") or str(ROOT / "results" / "raw")
    try:
        p = plan(args)
    except InputError as e:
        print(f"run_ddp_ios_lm.py: {e}", file=sys.stderr)
        return EXIT_INPUT
    print_plan(p, collect=args.collect)
    if args.dry_run:
        if _VERIFIED_OBJECTS is None and not args.collect:
            before_paid_job.dry_run()
        return 0

    campaign_dir = pathlib.Path(p["campaignDir"])
    ddp_dir = campaign_dir / "ddp"
    sid = args.collect
    try:
        ddp_dir.mkdir(parents=True, exist_ok=True)
        pathlib.Path(p["argsFile"]).write_text(json.dumps(p["args"]) + "\n")
        device = catalog_device(p["device"], p["project"])
        if device is None or str(device.get("platform")).lower() != "ios":
            print(f"run_ddp_ios_lm.py: {p['device']} is "
                  f"{'not in the catalog' if device is None else device.get('platform')}, not an iPhone; "
                  "`gcloud beta device-run devices list` shows the ids", file=sys.stderr)
            return EXIT_INPUT
        p["catalog"] = {k: device.get(k) for k in ("name", "displayName", "osVersion", "modelCode", "platform")}
        if sid is None:
            for i, m in enumerate(p["models"]):
                if m.get("uncached") or not m.get("sha256"):
                    m.pop("uncached", None)
                    m.update(model_file(p["hfRepoId"], m["file"], offline=False))
                    m["object"] = f"{INPUTS}/models/{m['sha256']}/{m['file']}"
                    m["url"] = p["push"][i]["source"] = f"{p['bucket']}/{m['object']}"
                ensure_object(m.get("local"), m["url"])
            p["model"] = p["models"][0]
            ensure_object(p["archive"]["local"], p["archive"]["url"])
            why = before_paid_job.ask(p["run"], p["timeoutMinutes"])
            if why:
                raise GcloudError(why)
            submitted = gcloud_json(*submit_command(p), project=p["project"])
            sid = session_id(submitted) or find_session(p["run"], p["project"])
            if sid is None:
                raise GcloudError(f"the submission printed no session id and no session carries the label "
                                  f"run={p['run']}; `gcloud beta device-run sessions list` shows what was submitted")
            print(f"# session {sid}; `gcloud beta device-run sessions cancel {sid}` stops it", flush=True)
        session_dir = ddp_dir / sid
        session_dir.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(p["argsFile"], session_dir / "args.json")
        os.remove(p["argsFile"])
        if p.get("extraCatalog"):  # the catalog the app read, beside its argv
            shutil.copyfile(p["extraCatalog"]["path"], session_dir / "extra-catalog.json")
        plan_out = home_as_tilde(json.loads(json.dumps(p)))
        for part in [plan_out["model"], plan_out["archive"]] + plan_out.get("models", []):
            part.pop("local", None)  # host paths stay out of the campaign dir
        plan_out["sessionId"] = sid
        write_json(session_dir / "plan.json", scrub.nameless(plan_out, p["project"], p["bucket"]))
        session = wait_for_session(sid, p["project"], (p["timeoutMinutes"] + WAIT_MARGIN_MIN) * 60)
    except InputError as e:
        print(f"run_ddp_ios_lm.py: {e}", file=sys.stderr)
        return EXIT_INPUT
    except GcloudError as e:
        print(f"run_ddp_ios_lm.py: {e}", file=sys.stderr)
        return EXIT_GCLOUD
    except KeyboardInterrupt:
        what = f"session {sid}" if sid else f"the session labelled run={p['run']}, if the submission went through"
        print(f"\nrun_ddp_ios_lm.py: interrupted; {what} keeps running until it ends or "
              "`gcloud beta device-run sessions cancel <id>` stops it", file=sys.stderr)
        return EXIT_INTERRUPTED

    if args.collect:
        labels = session_labels(session)
        expected = {"model": p["labels"]["model"], "backend": p["backend"], "task": p["labels"]["task"]}
        mismatch = [f"{k} {labels.get(k)!r}" for k, v in expected.items() if labels.get(k) != v]
        if session_device(session) != p["device"]:
            mismatch.append(f"device {session_device(session)!r}")
        if mismatch:
            print(f"run_ddp_ios_lm.py: session {sid} ran {', '.join(mismatch)}, not what the flags say; "
                  "pass the flags it was submitted with", file=sys.stderr)
            return EXIT_INPUT
        plan_out["run"] = labels.get("run") or p["run"]
        write_json(session_dir / "plan.json", scrub.nameless(plan_out, p["project"], p["bucket"]))
    write_json(session_dir / "ddp_session.json", scrub.nameless(session, p["project"], p["bucket"]))
    report = session.get("sessionReport") or {}
    jobs = report.get("jobReports") or []
    if len(jobs) != 1:
        print(f"run_ddp_ios_lm.py: session {sid} reports {len(jobs)} jobs for one device; "
              f"see {shown(session_dir / 'ddp_session.json')}", file=sys.stderr)
        return EXIT_GCLOUD
    result = (jobs[0].get("result") or {}).get("resultType", "UNKNOWN")
    print(f"\njob {jobs[0].get('displayName') or jobs[0].get('id')}: {result}")
    raw_dir = campaign_dir / "ddp-raw" / sid
    prefix = execution_prefix(jobs[0])
    try:
        if prefix is not None:
            raw_dir.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=raw_dir) as tmp:
                gcloud("storage", "cp", "-r", f"{prefix}artifacts", f"{prefix}system.log", f"{prefix}junit.xml",
                       f"{tmp}/")
                for item in pathlib.Path(tmp).iterdir():
                    target = raw_dir / item.name
                    if target.exists():
                        shutil.rmtree(target) if target.is_dir() else target.unlink()
                    shutil.move(str(item), target)
    except GcloudError as e:
        print(f"run_ddp_ios_lm.py: {e}", file=sys.stderr)  # the verdict below says what is missing
    except KeyboardInterrupt:
        print(f"\nrun_ddp_ios_lm.py: interrupted while downloading; `--collect {sid}` writes it later", file=sys.stderr)
        return EXIT_INTERRUPTED
    laid = lay_out(session_dir)
    for note in laid["notes"]:
        print(f"# {note}")
    console = session_dir / "console.txt"
    for line in console.read_text(errors="replace").splitlines() if console.exists() else []:
        if line.startswith(("YARDSTICK_RUN_OK", "YARDSTICK_NATIVE_OK", "YARDSTICK_RUN_FAIL", "YARDSTICK_FATAL",
                            "YARDSTICK_ALL_DONE")):
            print("  " + line[:200])
    print(f"{laid['records']} record(s) -> {shown(campaign_dir / 'device-jsonl')}; yardstick.done {laid['done']}; "
          f"session files {shown(session_dir)}")
    if result != "PASSED":
        junit = raw_dir / "junit.xml"
        detail = tail(junit.read_text(errors="replace"), 12) if junit.exists() else "no junit.xml came back"
        print(f"run_ddp_ios_lm.py: the job ended {result}; {detail}", file=sys.stderr)
        return EXIT_JOB
    if not laid["records"] or laid["done"] is None:
        print(f"run_ddp_ios_lm.py: the job passed but {'no record' if not laid['records'] else 'no yardstick.done'} "
              f"came back (a run past --xctest-timeout {p['timeout']} leaves this too)", file=sys.stderr)
        return EXIT_RESULTS
    return 0


if __name__ == "__main__":
    sys.exit(main())

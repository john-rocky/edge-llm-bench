#!/usr/bin/env python3
"""Runs the mac rows of cells files through a pluggable executor.

The Mac counterpart of android/ddp/run_ddp.py's executor registry. The job description is
the cells file (matrices/README.md grammar; only `mac` rows are run) and the records are
scripts/bench_matrix_mac.sh's own: results/raw/<campaign>/<slug>.jsonl plus
session_provenance.txt and SKIPPED.txt. What changes between executors is only where that
runner runs:

  local   (default) scripts/bench_matrix_mac.sh run <cells...> on this Mac, as before.

Another harness can register its own executor, e.g. one that ships the repo to a lab Mac,
runs the same runner there and brings results/raw/<campaign>/ back:

  import run_mac_matrix
  run_mac_matrix.register_executor("lab", fn)   # fn(cells, campaign, campaign_dir, args) -> int
  sys.exit(run_mac_matrix.main(["--executor", "lab", "matrices/x.cells"]))

An executor must leave the campaign's records in `campaign_dir` (the same files the local
runner writes) and return the runner's exit status. The runner's environment knobs (RUNS,
BASE_COOLDOWN, ROUNDS, GATE_RETRY, ET_MODEL_DIR, YS_BIN, ...) are the executor's to pass on.

  scripts/run_mac_matrix.py <cells> --campaign <date>-<name>-mac
  scripts/run_mac_matrix.py <cells> --dry-run

A cells file may live anywhere (another harness's own matrices included): it is read from the
path given, relative to the current directory.
"""

import argparse
import contextlib
import csv
import datetime
import fcntl
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
RUNNER = REPO / "scripts" / "bench_matrix_mac.sh"


def raw_root() -> Path:
    """Where campaigns live: BENCH_RAW_ROOT (as android/ddp/run_ddp.py reads it), else results/raw."""
    return Path(os.environ.get("BENCH_RAW_ROOT") or REPO / "results" / "raw")


def comparison_root(campaign):
    """The dedicated cache location, independent of the checkout."""
    if not campaign or Path(campaign).name != campaign or campaign in (".", ".."):
        raise ValueError("private campaign must be a single directory name")
    root = Path.home().resolve() / ".cache/edge-llm-bench/compare" / campaign
    link = next((folder for folder in (root, *root.parents) if folder.is_symlink()), None)
    if link:
        raise ValueError(f"comparisons need a real folder at {root.parent}, and {link} is a link to {link.resolve()}")
    checkout = next((folder for folder in (root, *root.parents)
                     if (folder / ".git").is_file() or (folder / ".git/HEAD").is_file() or folder == REPO.resolve()), None)
    if checkout:
        raise ValueError(f"{checkout} is a Git checkout, and the records of a comparison stay outside of one. Give this command "
                         "another home folder: put HOME=/another/folder in front of it. Its downloads go there too.")
    if root.resolve() != root:
        raise ValueError(f"comparisons need a real folder at {root.parent}")
    return root


def private_root(campaign):
    """The folder that everything of a private comparison stays in; None for a public comparison and for an ordinary run,
    whose BENCH_RAW_ROOT is any folder its caller chose, as in the phone runners (run_ddp.py, run_ddp_ios_matrix.py)."""
    if not os.environ.get("BENCH_RAW_ROOT") or raw_root() == (REPO / "results/raw").resolve():
        return None
    private = Path.home().resolve() / ".cache/edge-llm-bench/compare"
    if not os.environ.get("BENCH_MODEL_HOME") and not (raw_root() / campaign).resolve().is_relative_to(private):
        return None  # not a comparison: compare.py sets BENCH_MODEL_HOME
    root = comparison_root(campaign)
    if raw_root() != root / "raw":
        raise ValueError("BENCH_RAW_ROOT must be the campaign's fixed private raw directory")
    return root


def write_target(path, root):
    """Check the resolved destination immediately before handing it to a writer."""
    target = path.resolve()
    if root is not None and not target.is_relative_to(root):
        raise ValueError(f"private write outside comparison cache: {path}")
    return target


def comparison_summary_target(path, root, campaign):
    """A comparison writes its summary only in its own folder, never the repository's summaries
    (CLAUDE.md: those are rebuilt from the git index) or another campaign's."""
    target = write_target(path, root)
    if not target.is_relative_to(comparison_root(campaign)):
        raise ValueError(f"comparison summary must be in the campaign's own folder: {path}")
    return target


def run_lock(plan, campaign):
    """The lock of a comparison's one run, held as long as the returned file is open. While another run of it is going
    on, this one is refused before it touches the staged models."""
    lock = (plan / ".run.lock").open("w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lock.close()
        raise ValueError(f"{campaign}: another run of this comparison is going on") from None
    return lock


def remove_staged(models):
    """Remove the folder of model links a comparison made for itself. rmtree takes a link away and never goes through
    it, so the files of the Hub cache, or a caller's own, stay as they are."""
    if models.is_symlink() or models.resolve() != models:
        raise ValueError(f"not removed, it leads elsewhere: {models}")
    while models.exists():
        with contextlib.suppress(FileNotFoundError):  # after Ctrl-C the runner and compare.py both remove it
            shutil.rmtree(models)


COMPILED = "Library/Caches/coreai-cache"  # below the home folder: macOS keeps there what it compiled of Core AI models


def new_compiled_copies(models, files, program):
    """The folders in which macOS will keep what it compiles for `program` from the staged Core AI models, where there is
    none yet: <macOS build>/<name of the program>/<the model's main.hash>. Each is as large as its model, and macOS leaves
    it there. One that is there already belongs to somebody else's run."""
    import bench_setup
    bundles = [artifact_path(models, file) for file in files if file["runtime"] == "core-ai"]
    build = bundles and bench_setup.output(["sw_vers", "-buildVersion"])
    if not build:
        return []
    root = Path.home() / COMPILED / build / Path(program).name
    hashes = [path.read_bytes().hex() for bundle in bundles for path in bundle.glob("*.aimodel/main.hash")]
    return [root / name for name in hashes if len(name) == 64 and not (root / name).exists()]


def remove_compiled(copies):
    """Remove the copies that new_compiled_copies found missing before the run -> those that are still there."""
    for copy in copies:
        shutil.rmtree(copy, ignore_errors=True)
    return [copy for copy in copies if copy.exists()]


def arm_of(runtime, backend=None):
    """The runtime a cell's records name: ExecuTorch's carry the delegate."""
    return f"{runtime}-{backend}" if runtime == "executorch" else runtime


def identity_of(file):
    """(runtime, model id) of a file's records."""
    return arm_of(file["runtime"], file.get("backend")), file["model_id"]


def artifact_directory(models, file):
    if file["runtime"] == "core-ai":  # the program looks for a bundle under the folder name it knows
        return models / file["runtime"] / file["folder"]
    # MLX's downloader uses the catalog ID. The others use hfRepoId.
    repo = file["model_id"] if file["runtime"] == "mlx-swift" else file["repo"]
    return models / file["runtime"] / repo.replace("/", "__")


def artifact_path(models, file):
    directory = artifact_directory(models, file)
    return directory if file["runtime"] == "core-ai" else directory / file["file"]


def matches_artifact(record, file):
    model = record.get("model", {})
    repo = model.get("hfRepoId")
    name = model.get("file") or model.get("primaryFile")
    digest = model.get("sha256")
    return ((not repo or repo == file["repo"])
            and (not name or not file["file"] or Path(name).name == Path(file["file"]).name)
            and (not digest or digest == file["sha256"]))


def campaign_records(directory, *, exclude_comparisons=False):
    """Read the existing device record shapes using literal directory traversal."""
    from build_summary import comparison_campaign_of, keyed_jsonl

    seen = set()
    json_files = []
    jsonl_files = []
    comparisons = {}
    for parent, _, names in os.walk(directory):
        folder = Path(parent)
        if folder == Path(directory) / "beside":  # the launches only a pair of releases is judged on (mac_beside.py)
            continue
        for name in sorted(names):
            path = folder / name
            if name.endswith(".json") and (folder.name.startswith("app-path") or folder.name == "device-jsonl"):
                json_files.append(path)
            elif name.endswith(".jsonl") and (folder == directory or folder.parent == directory):
                jsonl_files.append(path)
    for path in sorted(json_files) + sorted(jsonl_files):
        if exclude_comparisons and comparison_campaign_of(path, comparisons) is not None:
            continue
        try:
            records = {"": json.loads(path.read_text())} if path.suffix == ".json" else keyed_jsonl(path)
        except (OSError, ValueError, AttributeError, TypeError):
            continue
        for key, record in records.items():
            if not isinstance(record, dict):
                continue
            rid = record.get("id")
            if rid and rid in seen:
                continue
            if rid:
                seen.add(rid)
            if isinstance(record.get("device"), str):
                record["device"] = {"modelIdentifier": record["device"]}
            device = record.setdefault("device", {})
            if (path.suffix == ".jsonl" and path.parent.name == "raw"
                    and device.get("modelIdentifier") in ("arm64", "", None)):
                device["modelIdentifier"] = path.name.split("-", 1)[0]
            yield str(path), record, key


def captured_hashes(directory):
    path = directory / "artifact_hashes.json"
    return json.loads(path.read_text()) if path.is_file() else {}


def capture_files(manifest):
    files = manifest["files"]
    anchor = manifest.get("anchor")
    return files + [anchor] if anchor else files


def mlx_capture_revision(file):
    return file["sha256"][:40] if "local" in file else file["revision"]


def validate_capture_manifest(manifest, cells):
    """Validate the selected arms and return the requested comparison cells."""
    import model_files

    files = manifest.get("files")
    anchor = manifest.get("anchor")
    if (not isinstance(files, list) or len(files) < 2
            or any(not isinstance(file, dict) for file in files)
            or (anchor is not None and not isinstance(anchor, dict))
            or manifest.get("set") not in model_files.SETS
            or not manifest.get("base")):
        raise ValueError("invalid comparison manifest")
    for file in files:
        if (file["runtime"] not in model_files.RUNTIMES + model_files.EXTRA_RUNTIMES
                or model_files.set_of(file["bits"]) != manifest["set"]):
            raise ValueError("invalid comparison manifest: selected runtime or bits")
    identities = {(file["runtime"], file["model_id"]) for file in capture_files(manifest)}
    if len(identities) != len(capture_files(manifest)):
        raise ValueError("invalid comparison manifest: duplicate arms")
    selected = {(file["runtime"], file["model_id"]) for file in files}
    requested = set()
    requested_cells = set()
    selected_cells = {}
    for path in cells:
        for line in mac_rows(path):
            _, runtime, model_id, task, *options = line.split()
            requested.add((runtime, model_id))
            if (runtime, model_id) in selected:
                # Only the start number may change between rounds of one measurement.
                key = runtime, model_id, task
                row, _, start = line.partition(" start=")
                starts = selected_cells.setdefault(key, [])
                if (starts and row != starts[0] or (start or "1") != str(len(starts) + 1)
                        or len(starts) >= manifest.get("starts", 1)):
                    raise ValueError(f"comparison cells repeat {runtime} {model_id} {task}")
                starts.append(row)
                if "anchor=1" not in options:
                    backend = next((option[8:] for option in options if option.startswith("backend=")), None)
                    requested_cells.add((arm_of(runtime, backend), model_id, task))
    if any(len(group) != manifest.get("starts", 1) for group in selected_cells.values() if "anchor=1" not in group[0]):
        raise ValueError("the comparison plan lacks a start")
    if requested != identities:
        raise ValueError("comparison cells do not match the manifest: " +
                         ", ".join(f"{rt} {mid}" for rt, mid in sorted(requested ^ identities)))
    return [list(cell) for cell in sorted(requested_cells)]


def verify_artifacts(manifest):
    """Hash staged files and the actual Hub snapshots used by MLX launches."""
    from answer_check import content_key, sha256

    models = Path(os.environ["BENCH_MODELS_DIR"])
    catalog_path = Path(os.environ["BENCH_EXTRA_CATALOG"])
    if sha256(catalog_path) != manifest["catalog_sha256"]:
        raise ValueError("comparison catalog changed")
    catalog = json.loads(catalog_path.read_text())
    if not os.environ.get("BENCH_MODEL_HOME"):
        raise ValueError("comparison capture requires BENCH_MODEL_HOME")
    home = Path(os.environ["BENCH_MODEL_HOME"])
    cache = Path(os.environ["HF_HUB_CACHE"]).resolve()
    if ((home / "Documents/models").resolve() != models.resolve()
            or any(path.resolve() != cache for path in (
                home / ".cache/huggingface/hub", home / "Library/Caches/huggingface/hub",
                Path(os.environ["HF_HOME"]) / "hub"))):
        raise ValueError("comparison model home or Hub cache changed")
    verified = {}
    for file in manifest["files"]:
        entries = [entry for entry in catalog[file["runtime"]] if entry["id"] == file["model_id"]]
        if len(entries) != 1 or (entries[0]["hfRepoId"], entries[0]["primaryFile"]) != (file["repo"], file["file"]):
            raise ValueError(f"comparison catalog changed: {file['model_id']}")
    for file in capture_files(manifest):
        path = artifact_path(models, file)
        digest = content_key(path, file["runtime"])
        if digest != file["capture_sha256"] or digest != file["sha256"]:
            raise ValueError(f"comparison artifact changed: {path}")
        if file["runtime"] == "mlx-swift":
            repo = cache / ("models--" + file["model_id"].replace("/", "--"))
            revision = mlx_capture_revision(file)
            snapshot = repo / "snapshots" / revision
            if ((repo / "refs/main").read_text().strip() != revision
                    or snapshot.resolve() != path.resolve()
                    or content_key(snapshot) != digest):
                raise ValueError(f"comparison MLX cache changed: {snapshot}")
        verified[identity_of(file)] = digest
    return verified


def name_core_ai_file(directory, file):
    """The program describes a Core AI model from its own catalog, whichever bundle lies in the folder. The records of
    a comparison describe the bundle it staged and checked."""
    from bench_common import atomic_write

    entries = json.loads(Path(os.environ["BENCH_EXTRA_CATALOG"]).read_text())["core-ai"]
    entry = next(entry for entry in entries if entry["id"] == file["model_id"])
    for path in directory.glob("core-ai_*.jsonl"):
        records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
        for record in records:
            if (record.get("runtime"), record["model"].get("id")) == ("core-ai", file["model_id"]):
                record["model"].update(entry, sha256=file["sha256"])
        with atomic_write(path, "w", encoding="utf-8") as stream:
            stream.writelines(json.dumps(record, ensure_ascii=False) + "\n" for record in records)


def screen_campaign(directory, log=None):
    """A completed checker writes its verdict JSON even when the verdict is HOLD. `log`: where its lines go instead of
    the terminal."""
    with tempfile.TemporaryDirectory() as temp:
        verdict = Path(temp) / "verdict.json"
        result = subprocess.run([sys.executable, str(REPO / "scripts" / "session_check.py"),
                                 str(directory), "--quiet", "--json", str(verdict)],
                                **({"stdout": log} if log else {}))
        if result.returncode not in (0, 1) or not verdict.is_file():
            raise ValueError(f"text checker failed (exit {result.returncode})")
        result_doc = json.loads(verdict.read_text())
        checked, = result_doc["dirs"]
        screen = checked.get("text_screen")
        if screen and screen["state"] not in ("written", "rewritten", "unchanged", "removed"):
            raise ValueError(f"text checker could not save its screen: {screen['state']}")
        from build_summary import TEXT_SCREEN_SCHEMA, text_check_of
        path = directory / "text_screen.json"
        sidecar = json.loads(path.read_text()) if path.is_file() else None
        if sidecar is not None and sidecar.get("schema") != TEXT_SCREEN_SCHEMA:
            raise ValueError("text checker wrote an invalid screen")
        for _, record, _ in campaign_records(directory):
            task = record.get("task") or ""
            if (record.get("metrics") and task.startswith(("short-chat", "long-context-"))
                    and not text_check_of(record, sidecar)):
                raise ValueError(f"text checker did not screen record {record.get('id')}")


def mac_rows(cells_path: Path) -> list:
    """The cells file's mac rows (comments and blank lines dropped)."""
    rows = []
    for line in cells_path.read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if line and line.split()[0] == "mac":
            rows.append(line)
    return rows


def run_local(cells: list, campaign: str, campaign_dir: Path, args) -> int:
    """bench_matrix_mac.sh on this Mac, once per cells file into one campaign."""
    if campaign_dir.resolve() != (raw_root() / campaign).resolve():
        print(f"run_mac_matrix: the local runner writes {raw_root() / campaign}, "
              f"not BENCH_RAW_ROOT ({campaign_dir})", file=sys.stderr)
        return 2
    env = dict(os.environ, CAMPAIGN=campaign)
    if os.environ.get("BENCH_RAW_ROOT"):
        env["BENCH_RAW_ROOT"] = str(raw_root().resolve())
    for cells_file in cells:
        cmd = ["bash", str(RUNNER), "run", str(cells_file)] + (["--dry-run"] if args.dry_run else [])
        rc = subprocess.run(cmd, env=env, check=False).returncode
        if rc:
            return rc
    return 0


EXECUTORS = {"local": run_local}


def register_executor(name, fn):
    """Register an executor fn(cells, campaign, campaign_dir, args) -> exit status."""
    EXECUTORS[name] = fn


def build_records_summary(directory, summary_dir, root, raw_dirs, *, comparison=False):
    """Use the standard summary row and text-screen readers with literal record paths.

    A comparison capture passes its own campaign directory and comparison=True."""
    from build_summary import DEVICE_FIELDS, atomic_write, comparison_campaign_of, device_row, mark_first_ever_launches

    screens, rows = {}, []
    captures, comparisons = {}, {}
    for source, record, key in campaign_records(directory, exclude_comparisons=root is None and not comparison):
        campaign = comparison_campaign_of(source, comparisons)
        row = device_row(source, record, screens, raw_dirs=raw_dirs)
        if row is not None:
            # Private summaries admit comparison measurements with completed sidecars.
            if campaign and campaign not in captures:
                path = Path(campaign) / "compare.json"
                captures[campaign] = None
                if path.is_file():
                    manifest = json.loads(path.read_text())
                    files = {identity_of(f): f for f in capture_files(manifest)}
                    captures[campaign] = files, captured_hashes(path.parent)
            capture = captures.get(campaign)
            if capture is not None:
                files, hashes = capture
                file = files.get((record.get("runtime"), row["model_id"]))    # a manifest names the program's runtime, whichever build it has
                if (file is None or not file.get("capture_sha256")
                        or file["capture_sha256"] != file["sha256"]
                        or hashes.get(record.get("id")) != file["capture_sha256"]
                        or not matches_artifact(record, file)
                        or ((row["task"] or "").startswith(("short-chat", "long-context-")) and not row["text_check"])):
                    continue
            row["source_record"] = key
            rows.append(row)
    mark_first_ever_launches(rows)
    rows.sort(key=lambda row: (row["campaign"], row["timestamp"] or ""))
    path = write_target(summary_dir / "device-runs.csv", root)
    path.parent.mkdir(parents=True, exist_ok=True)
    with atomic_write(path, "w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=DEVICE_FIELDS)
        writer.writeheader()
        writer.writerows(rows)
    return path, len(rows)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    ap.add_argument("cells", nargs="+", type=Path, help="cells files; their mac rows run")
    ap.add_argument("--campaign", help="campaign dir name (default: env CAMPAIGN, else <date>-mac-matrix)")
    ap.add_argument("--executor", default="local", choices=sorted(EXECUTORS),
                    help="where the runner runs (default: %(default)s)")
    ap.add_argument("--dry-run", action="store_true", help="the runner's --dry-run: print, write nothing")
    if os.environ.get("BENCH_RAW_ROOT") or any(arg in argv for arg in ("--cleanup-staged", "--help", "-h")):
        ap.add_argument("--cleanup-staged", action="store_true", help="remove this comparison's staged models after capture")
    if os.environ.get("BENCH_RAW_ROOT"):
        ap.add_argument("--summary-dir", type=Path,
                        help="screen the captured text and build device-runs.csv in this directory")
    ap.set_defaults(summary_dir=None, cleanup_staged=False)
    args = ap.parse_args(argv)
    for c in args.cells:
        if not c.is_file():
            ap.error(f"{c}: no such cells file")
    if not any(mac_rows(c) for c in args.cells):
        ap.error("no mac rows in " + ", ".join(map(str, args.cells)))
    campaign = args.campaign or os.environ.get("CAMPAIGN") or f"{datetime.date.today().isoformat()}-mac-matrix"
    campaign_dir = raw_root() / campaign
    comparison = args.cleanup_staged or os.environ.get("BENCH_MODEL_HOME")
    if not comparison and (campaign_dir / "compare.json").is_file():
        print("run_mac_matrix: ordinary runs cannot target a comparison campaign", file=sys.stderr)
        return 2
    if not os.environ.get("BENCH_RAW_ROOT"):
        if not args.dry_run and comparison:
            print("run_mac_matrix: comparison capture requires BENCH_RAW_ROOT and --summary-dir", file=sys.stderr)
            return 2
        return EXECUTORS[args.executor](args.cells, campaign, campaign_dir, args)
    cleanup = running = None
    compiled = []
    try:
        root = private_root(campaign)
        if args.dry_run:
            return EXECUTORS[args.executor](args.cells, campaign, campaign_dir, args)
        campaign_dir = write_target(campaign_dir, root)
        models = None
        if args.cleanup_staged:
            plan = comparison_root(campaign) / ("plans" if root else "")
            models = plan / "models"
            if (Path(os.environ["BENCH_MODELS_DIR"]) != models or models.resolve() != models
                    or Path(os.environ["BENCH_EXTRA_CATALOG"]) != plan / "catalog.json"):
                raise ValueError("cleanup requires this campaign's own staged model directory")
            running = run_lock(plan, campaign)
            # From here on the models are this run's, and every ending removes them. A launch that the queue tries
            # again stages them anew.
            cleanup = models
        manifest_path = campaign_dir / "compare.json"
        manifest = None
        if manifest_path.is_file():
            manifest = json.loads(manifest_path.read_text())
            if not isinstance(manifest, dict):
                raise ValueError(f"{manifest_path}: invalid comparison manifest")
        if comparison and manifest is None:
            raise ValueError("comparison capture requires a comparison manifest")
        hashes = {}
        if manifest is not None:
            requested_cells = validate_capture_manifest(manifest, args.cells)
            if any(campaign_records(campaign_dir)):
                raise ValueError(f"{campaign_dir}: cannot resume a comparison with existing records; start a new campaign")
            if args.summary_dir is None:
                raise ValueError("comparison capture requires a text screen and summary")
            if not os.environ.get("BENCH_MODEL_HOME"):
                raise ValueError("comparison capture requires BENCH_MODEL_HOME")
            summary_target = comparison_summary_target(args.summary_dir, root, campaign)
            for parent in (summary_target, *summary_target.parents):
                if parent.exists() and not parent.is_dir():
                    raise ValueError(f"summary directory is not a directory: {parent}")
            for path in (args.summary_dir / "device-runs.csv", campaign_dir / "text_screen.json",
                         campaign_dir / "text_screen.json.tmp", campaign_dir / "artifact_hashes.json"):
                target = write_target(path, root)
                if target.exists() and not target.is_file():
                    raise ValueError(f"comparison output is not a file: {target}")
            if models is not None and not models.exists():
                # The queue can retry a launch that produced no records, and each launch removes its models.
                # Use the original sources recorded by the planner, outside the staging dir.
                from compare import stage_models
                stage_models(models, capture_files(manifest))
            verified = verify_artifacts(manifest)
            if manifest.get("requested_cells") != requested_cells:
                # Preserve the cells actually launched, including on an incomplete capture.
                from bench_common import atomic_write
                manifest["requested_cells"] = requested_cells
                with atomic_write(manifest_path, "w") as stream:
                    json.dump(manifest, stream, indent=2)
                    stream.write("\n")
            if models is not None:
                compiled = new_compiled_copies(models, manifest["files"], os.environ.get("YS_BIN") or "yardstick")
        rc = EXECUTORS[args.executor](args.cells, campaign, campaign_dir, args)
        if rc:
            return rc
        if manifest is not None:
            if verify_artifacts(manifest) != verified:
                raise ValueError("comparison artifacts changed during capture")
            files = {identity_of(f): f for f in capture_files(manifest)}
            for file in manifest["files"]:
                if file["runtime"] == "core-ai":
                    name_core_ai_file(campaign_dir, file)
            for _, record, _ in campaign_records(campaign_dir):
                rid = record.get("id")
                identity = record.get("runtime"), record.get("model", {}).get("id")
                if not rid or identity not in verified or not matches_artifact(record, files[identity]):
                    raise ValueError(f"record {rid} does not match the staged artifact")
                hashes[rid] = verified[identity]
        if args.summary_dir is not None and campaign_dir.is_dir():
            write_target(campaign_dir / "text_screen.json", root)
            write_target(campaign_dir / "text_screen.json.tmp", root)
            screen_campaign(campaign_dir)
            if manifest is not None:
                from bench_common import atomic_write
                with atomic_write(write_target(campaign_dir / "artifact_hashes.json", root), "w") as stream:
                    json.dump(hashes, stream, indent=2)
            public = REPO / "results" / "raw"
            if root is None and manifest is None and raw_root().resolve() == public.resolve():
                roots = None if campaign_dir.parent == public else [str(campaign_dir.parent)]
                directory = campaign_dir.parent
            else:
                # The summary of a comparison, or of a run into its caller's own folder, covers only its own campaign.
                roots = [str(campaign_dir.parent)]
                directory = campaign_dir
            if manifest is not None:
                comparison_summary_target(args.summary_dir / "device-runs.csv", root, campaign)
            path, count = build_records_summary(directory, args.summary_dir, root, roots,
                                                comparison=manifest is not None)
            print(f"Summary: {path} ({count} rows)")
        if manifest is not None:
            from compare import comparison_rows, require_measured_cells
            require_measured_cells(manifest, comparison_rows(campaign_dir, manifest, hashes))
        return 0
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"run_mac_matrix: {exc}", file=sys.stderr)
        return 2
    finally:
        if cleanup is not None:
            remove_staged(cleanup)
        for copy in remove_compiled(compiled):
            print(f"run_mac_matrix: the copy that macOS compiled of the Core AI model is still there: {copy}", file=sys.stderr)
        if running is not None:
            running.close()


def terminate(signum, _frame):
    # Let the capture's finally block run on a normal queue termination.
    raise SystemExit(128 + signum)


if __name__ == "__main__":
    if "--cleanup-staged" in sys.argv:
        for number in (signal.SIGTERM, signal.SIGHUP):
            signal.signal(number, terminate)
    sys.exit(main())

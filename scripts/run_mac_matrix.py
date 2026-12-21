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
import csv
import datetime
import json
import os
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
    if (root.resolve() != root or root.is_relative_to(REPO.resolve())
            or any((p / ".git").is_file() or (p / ".git/HEAD").is_file()
                   for p in (root, *root.parents))):
        raise ValueError("comparison cache must be outside Git checkouts")
    return root


def private_root(campaign):
    if not os.environ.get("BENCH_RAW_ROOT") or raw_root() == (REPO / "results/raw").resolve():
        return None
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


def artifact_directory(models, file):
    # MLX's downloader uses the catalog ID. The other two use hfRepoId.
    repo = file["model_id"] if file["runtime"] == "mlx-swift" else file["repo"]
    return models / file["runtime"] / repo.replace("/", "__")


def artifact_path(models, file):
    return artifact_directory(models, file) / file["file"]


def matches_artifact(record, file):
    model = record.get("model", {})
    repo = model.get("hfRepoId")
    name = model.get("file") or model.get("primaryFile")
    digest = model.get("sha256")
    return ((not repo or repo == file["repo"])
            and (not name or not file["file"] or Path(name).name == Path(file["file"]).name)
            and (not digest or digest == file["sha256"]))


def campaign_records(directory):
    """Read the existing device record shapes using literal directory traversal."""
    from build_summary import keyed_jsonl

    seen = set()
    json_files = []
    jsonl_files = []
    for parent, _, names in os.walk(directory):
        folder = Path(parent)
        for name in sorted(names):
            path = folder / name
            if name.endswith(".json") and (folder.name.startswith("app-path") or folder.name == "device-jsonl"):
                json_files.append(path)
            elif name.endswith(".jsonl") and (folder == directory or folder.parent == directory):
                jsonl_files.append(path)
    for path in sorted(json_files) + sorted(jsonl_files):
        try:
            records = {"": json.loads(path.read_text())} if path.suffix == ".json" else keyed_jsonl(path)
        except (OSError, ValueError):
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


def verify_artifacts(manifest):
    """Hash staged files and the actual Hub snapshots used by MLX launches."""
    from answer_check import content_key, sha256

    models = Path(os.environ["BENCH_MODELS_DIR"])
    catalog_path = Path(os.environ["BENCH_EXTRA_CATALOG"])
    if sha256(catalog_path) != manifest["catalog_sha256"]:
        raise ValueError("comparison catalog changed")
    catalog = json.loads(catalog_path.read_text())
    home = Path(os.environ["BENCH_MODEL_HOME"]) if os.environ.get("BENCH_MODEL_HOME") else None
    if home is not None:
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
        digest = content_key(path)
        if digest != file["capture_sha256"] or digest != file["sha256"]:
            raise ValueError(f"comparison artifact changed: {path}")
        if file["runtime"] == "mlx-swift" and "source_directory" in file:
            repo = Path(os.environ["HF_HUB_CACHE"]) / ("models--" + file["model_id"].replace("/", "--"))
            snapshot = repo / "snapshots" / file["revision"]
            if ((repo / "refs/main").read_text().strip() != file["revision"]
                    or snapshot.resolve() != Path(file["source_directory"])
                    or content_key(snapshot) != digest):
                raise ValueError(f"comparison MLX cache changed: {snapshot}")
        if home is not None and file["runtime"] == "mlx-swift" and "local" in file:
            repo = models / ".local-home/.cache/huggingface/hub" / ("models--" + file["model_id"].replace("/", "--"))
            revision = (repo / "refs/main").read_text().strip()
            if (repo / "snapshots" / revision).resolve() != path.resolve():
                raise ValueError(f"comparison local MLX cache changed: {repo}")
        verified[file["runtime"], file["model_id"]] = digest
    return verified


def screen_campaign(directory):
    """A completed checker writes its verdict JSON even when the verdict is HOLD."""
    with tempfile.TemporaryDirectory() as temp:
        verdict = Path(temp) / "verdict.json"
        result = subprocess.run([sys.executable, str(REPO / "scripts" / "session_check.py"),
                                 str(directory), "--quiet", "--json", str(verdict)])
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
            task = record.get("task", "")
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
    if campaign_dir != raw_root() / campaign:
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


def build_records_summary(directory, summary_dir, root, raw_dirs):
    """Use the standard summary row and text-screen readers with literal record paths."""
    from build_summary import DEVICE_FIELDS, atomic_write, campaign_dir_of, device_row

    screens, rows = {}, []
    captures = {}
    for source, record, key in campaign_records(directory):
        row = device_row(source, record, screens, raw_dirs=raw_dirs)
        if row is not None:
            # A public summary also reads earlier campaigns, including interrupted
            # comparisons. Admit their measurements only with completed sidecars.
            campaign = campaign_dir_of(source, raw_dirs=raw_dirs)
            if campaign and campaign not in captures:
                path = Path(campaign) / "compare.json"
                captures[campaign] = None
                if path.is_file():
                    manifest = json.loads(path.read_text())
                    files = {(f["runtime"], f["model_id"]): f for f in capture_files(manifest)}
                    captures[campaign] = files, captured_hashes(path.parent)
            capture = captures.get(campaign)
            if capture is not None:
                files, hashes = capture
                file = files.get((row["runtime"], row["model_id"]))
                if (file is None or not file.get("capture_sha256")
                        or file["capture_sha256"] != file["sha256"]
                        or hashes.get(record.get("id")) != file["capture_sha256"]
                        or not matches_artifact(record, file)
                        or (row["task"].startswith(("short-chat", "long-context-")) and not row["text_check"])):
                    continue
            row["source_record"] = key
            rows.append(row)
    rows.sort(key=lambda row: (row["campaign"], row["timestamp"] or ""))
    path = write_target(summary_dir / "device-runs.csv", root)
    path.parent.mkdir(parents=True, exist_ok=True)
    with atomic_write(path, "w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=DEVICE_FIELDS)
        writer.writeheader()
        writer.writerows(rows)
    return path, len(rows)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    ap.add_argument("cells", nargs="+", type=Path, help="cells files; their mac rows run")
    ap.add_argument("--campaign", help="campaign dir name (default: env CAMPAIGN, else <date>-mac-matrix)")
    ap.add_argument("--executor", default="local", choices=sorted(EXECUTORS),
                    help="where the runner runs (default: %(default)s)")
    ap.add_argument("--dry-run", action="store_true", help="the runner's --dry-run: print, write nothing")
    ap.add_argument("--cleanup-staged", action="store_true", help="remove this comparison's staged models after capture")
    if os.environ.get("BENCH_RAW_ROOT"):
        ap.add_argument("--summary-dir", type=Path,
                        help="screen the captured text and build device-runs.csv in this directory")
    ap.set_defaults(summary_dir=None)
    args = ap.parse_args(argv)
    for c in args.cells:
        if not c.is_file():
            ap.error(f"{c}: no such cells file")
    if not any(mac_rows(c) for c in args.cells):
        ap.error("no mac rows in " + ", ".join(map(str, args.cells)))
    campaign = args.campaign or os.environ.get("CAMPAIGN") or f"{datetime.date.today().isoformat()}-mac-matrix"
    campaign_dir = raw_root() / campaign
    if not os.environ.get("BENCH_RAW_ROOT"):
        if not args.dry_run and (args.cleanup_staged or (campaign_dir / "compare.json").is_file()):
            print("run_mac_matrix: comparison capture requires BENCH_RAW_ROOT and --summary-dir", file=sys.stderr)
            return 2
        return EXECUTORS[args.executor](args.cells, campaign, campaign_dir, args)
    cleanup = None
    try:
        root = private_root(campaign)
        if args.dry_run:
            return EXECUTORS[args.executor](args.cells, campaign, campaign_dir, args)
        campaign_dir = write_target(campaign_dir, root)
        if args.cleanup_staged:
            plan = comparison_root(campaign) / ("plans" if root else "")
            models = plan / "models"
            if (Path(os.environ["BENCH_MODELS_DIR"]) != models or models.resolve() != models
                    or Path(os.environ["BENCH_EXTRA_CATALOG"]) != plan / "catalog.json"):
                raise ValueError("cleanup requires this campaign's own staged model directory")
            cleanup = models
        manifest_path = campaign_dir / "compare.json"
        manifest = None
        if manifest_path.is_file():
            manifest = json.loads(manifest_path.read_text())
            if not isinstance(manifest, dict):
                raise ValueError(f"{manifest_path}: invalid comparison manifest")
        if args.cleanup_staged and manifest is None:
            raise ValueError("staged cleanup requires a comparison manifest")
        hashes = {}
        if manifest is not None:
            if any(campaign_records(campaign_dir)):
                raise ValueError(f"{campaign_dir}: cannot resume a comparison with existing records; start a new campaign")
            if args.summary_dir is None:
                raise ValueError("comparison capture requires a text screen and summary")
            if cleanup is not None and not cleanup.exists():
                # The queue can retry a launch that produced no records. Use the
                # original sources recorded by the planner, outside the staging dir.
                from compare import stage_models
                stage_models(cleanup, capture_files(manifest))
            verified = verify_artifacts(manifest)
        rc = EXECUTORS[args.executor](args.cells, campaign, campaign_dir, args)
        if rc:
            return rc
        if manifest is not None:
            if verify_artifacts(manifest) != verified:
                raise ValueError("comparison artifacts changed during capture")
            files = {(f["runtime"], f["model_id"]): f for f in capture_files(manifest)}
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
            if root is None:
                public = REPO / "results" / "raw"
                roots = None if campaign_dir.parent == public else [str(campaign_dir.parent)]
                directory = campaign_dir.parent
            else:
                roots = [str(campaign_dir.parent)]
                directory = campaign_dir
            path, count = build_records_summary(directory, args.summary_dir, root, roots)
            print(f"Summary: {path} ({count} rows)")
        return 0
    except (OSError, ValueError, KeyError) as exc:
        print(f"run_mac_matrix: {exc}", file=sys.stderr)
        return 2
    finally:
        if cleanup is not None and cleanup.exists():
            shutil.rmtree(cleanup)


def terminate(signum, _frame):
    # Let the capture's finally block run on a normal queue termination.
    raise SystemExit(128 + signum)


if __name__ == "__main__":
    if "--cleanup-staged" in sys.argv:
        signal.signal(signal.SIGTERM, terminate)
    sys.exit(main())

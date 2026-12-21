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
path given, relative to the current directory. BENCH_RAW_ROOT can point outside
the checkout. With --summary-dir the captured records are text-screened and a
device-runs.csv is built in that directory.
"""

import argparse
import csv
import datetime
import os
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
RUNNER = REPO / "scripts" / "bench_matrix_mac.sh"


def raw_root() -> Path:
    """Where campaigns live: BENCH_RAW_ROOT (as android/ddp/run_ddp.py reads it), else results/raw."""
    return Path(os.environ.get("BENCH_RAW_ROOT") or REPO / "results" / "raw")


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


def build_campaign_summary(campaign_dir, summary_dir):
    """Use the summary's row and text-screen readers for this campaign alone."""
    from build_summary import DEVICE_FIELDS, atomic_write, device_row, iter_device_records

    screens, rows = {}, []
    roots = [str(campaign_dir.parent)]
    for source, record, key in iter_device_records(raw_dirs=[str(campaign_dir)], with_source_key=True):
        row = device_row(source, record, screens, raw_dirs=roots)
        if row is not None:
            row["source_record"] = key
            rows.append(row)
    rows.sort(key=lambda row: (row["campaign"], row["timestamp"] or ""))
    summary_dir.mkdir(parents=True, exist_ok=True)
    path = summary_dir / "device-runs.csv"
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
    ap.add_argument("--summary-dir", type=Path,
                    help="screen the captured text and build device-runs.csv in this directory")
    args = ap.parse_args(argv)
    for c in args.cells:
        if not c.is_file():
            ap.error(f"{c}: no such cells file")
    if not any(mac_rows(c) for c in args.cells):
        ap.error("no mac rows in " + ", ".join(map(str, args.cells)))
    campaign = args.campaign or os.environ.get("CAMPAIGN") or f"{datetime.date.today().isoformat()}-mac-matrix"
    campaign_dir = raw_root() / campaign
    rc = EXECUTORS[args.executor](args.cells, campaign, campaign_dir, args)
    if args.summary_dir is not None and not args.dry_run and campaign_dir.is_dir():
        # A hand-run campaign gets a HOLD from the session checker by design;
        # its text screen is still the authoritative per-record verdict.
        screen = subprocess.run([sys.executable, str(REPO / "scripts" / "session_check.py"),
                                 str(campaign_dir), "--quiet"])
        if screen.returncode not in (0, 1):
            rc = rc or screen.returncode
        from build_summary import build_device
        public = REPO / "results" / "raw"
        if raw_root().resolve() == public.resolve():
            roots = None if campaign_dir.parent.resolve() == public.resolve() else [str(campaign_dir.parent)]
            path, count = build_device(raw_dirs=roots, out_dir=str(args.summary_dir))
        else:
            path, count = build_campaign_summary(campaign_dir, args.summary_dir)
        print(f"Summary: {path} ({count} rows)")
    return rc


if __name__ == "__main__":
    sys.exit(main())

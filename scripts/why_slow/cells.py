"""`./bench profile <file>.cells`: every Android LiteRT-LM row and llama.cpp CPU row of a cells file, one after the other.

Each row first runs as `./bench matrix` runs it (android/bench/run_campaign.py: thermal gate, cooldown, capture gate). That
record is an ordinary speed row in <campaign>/app-path-android/, and it is the row that is then profiled, into
<campaign>/profiles/<row>/. profiles/PROFILE.md lists the pages, SKIPPED.txt and FAILURES.txt what has none and why.

With --max-num-tokens a row runs once per context size. The control runs then stay in profiles/controls-ctx<N>/: rows that
differ only in context would pool into one median in the summary, and a CPU step grows with the context.
"""
import json
import os
import sys
import time

import legs as legs_mod
from rows import ROOT

import list_copy
import run_campaign

LARGE_CONTEXT = 8192  # the 32771-token GPU profile rebooted a Galaxy S26 (2026-09-11)


class RowError(Exception):
    """This row has no page; the message goes to FAILURES.txt."""


def note(path, line):
    print(line, flush=True)
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(line + "\n")


def load_record(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def usable_control(path):
    record = load_record(path)
    conditions = record.get("conditions", {})
    return (conditions.get("exitCode") == 0 and "backend-not-registered" not in (conditions.get("protocolFlags") or [])
            and bool(record.get("metrics", {}).get("decodeTokensPerSecond")))


def cooldown(cell):
    return int(cell["opts"].get("cooldown", run_campaign.COOLDOWN))


def control_run(cell, context, out_dir):
    """One ordinary run of the cell -> the path of its new record, or RowError. A run that built the engine's cache is
    repeated once: its speed is not the row's."""
    cell = dict(cell, opts=dict(cell["opts"], runs="1", **({"context-tokens": str(context)} if context else {})))
    for attempt in (1, 2):
        before = set(run_campaign.cell_records(cell, out_dir))
        run_campaign.wait_nominal(out_dir)
        run_campaign.run_cell_once(cell, out_dir, 1)
        run_campaign.apply_gate(cell, out_dir, 1)  # a hot or dead run is put aside and repeated once, as in matrix
        new = sorted(p for p in run_campaign.cell_records(cell, out_dir) if p not in before)
        if not new:
            raise RowError("the control run left no record")
        if not usable_control(new[-1]):
            raise RowError(f"the control run failed (record {os.path.basename(new[-1])})")
        if attempt == 1 and load_record(new[-1]).get("metrics", {}).get("firstEver"):
            print("the control run built the engine's cache: cooldown, then one more", flush=True)
            time.sleep(cooldown(cell))
            continue
        return new[-1]


def reason_against(cell):
    """Why a row of the file cannot be profiled on a phone, or None."""
    runtime, backend = cell["runtime"], cell["opts"].get("backend")
    if runtime == "litert-lm":
        return None if backend in ("cpu", "gpu") else "litert-lm-row-needs-backend-cpu-or-gpu"
    if runtime == "llama.cpp":
        return None if backend in (None, "cpu") else "llama.cpp-gpu-build-has-no-timers"
    return f"no-profile-for-{runtime}"


def tag_of(cell, context):
    stem = os.path.splitext(os.path.basename(cell["opts"].get("file", "")))[0]
    return "_".join(x for x in (run_campaign.arm_of(cell), cell["model_id"].replace("/", "_"), stem, cell["task"], f"ctx{context}" if context else "") if x)


def index(folder, rows):
    """profiles/PROFILE.md: one line a row, the page beside it."""
    lines = ["# Where the time goes", "",
             "One page a row. The speed is the control run's; a run with a profiler on is never a speed result.", "",
             "| row | decode tok/s | where decode time goes | page |", "|---|---|---|---|"]
    for name, result, page in rows:
        speed = result["stored"].get("decode")
        lines.append(f"| {name} | {speed:.1f} | {result['headline']} | [{page}]({page}) |" if speed else f"| {name} | | {result['headline']} | [{page}]({page}) |")
    with open(os.path.join(folder, "PROFILE.md"), "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")


def main(cells_file, args, profile_row):
    """profile_row(record path, out) -> its result (report.build). 0 = every row has a complete page, 1 = one has not,
    2 = no row to profile, or a context size that is refused."""
    sizes = [int(n) for n in args.max_num_tokens.split(",") if n.strip()] if args.max_num_tokens else None
    anchors, payload, skipped = run_campaign.parse_cells(cells_file)
    campaign = f"{args.campaign or time.strftime('%Y-%m-%d') + '-profile'}-android"
    root = os.path.join(os.environ.get("BENCH_RAW_ROOT") or os.path.join(ROOT, "results", "raw"), campaign)
    folder = os.path.join(root, "profiles")
    reasons = [(cell, reason) for cell, reason in skipped] + [(cell, "anchor-row") for cell in anchors] + \
              [(cell, reason_against(cell)) for cell in payload if reason_against(cell)]
    cells = [cell for cell in payload if not reason_against(cell)]
    wanted = [(cell, size) for cell in cells for size in (sizes or [int(cell["opts"]["context-tokens"]) if cell["opts"].get("context-tokens") else None])]
    too_large = sorted({size for _, size in wanted if size and size > LARGE_CONTEXT})
    if too_large and not args.allow_large_context:
        print(f"error: context {too_large[0]} is above {LARGE_CONTEXT}: a GPU profile at 32771 tokens rebooted a phone. "
              "--allow-large-context runs it all the same", file=sys.stderr)
        return 2
    if not wanted:
        for cell, reason in reasons:
            print(f"CELL_SKIP {run_campaign.cell_id(cell)} reason={reason}")
        print("error: no Android row in this file that can be profiled", file=sys.stderr)
        return 2
    if args.dry_run:
        for cell, size in wanted:
            print(f"control run, then its profile: {tag_of(cell, size)}")
        return 0
    os.makedirs(folder, exist_ok=True)
    for cell, reason in reasons:
        note(os.path.join(folder, "SKIPPED.txt"), f"CELL_SKIP {run_campaign.cell_id(cell)} reason={reason}")
    with open(os.path.join(folder, "session_provenance.txt"), "a", encoding="utf-8") as fh:
        fh.write(f"profile session start {time.strftime('%F %T')} cells={list_copy.lay(os.path.abspath(cells_file), root, ROOT, more=True)} cooldown={run_campaign.COOLDOWN}s sizes={sizes or 'per row'}\n")
    done, failed = [], 0
    for n, (cell, size) in enumerate(wanted):
        tag = tag_of(cell, size)
        out = os.path.join(folder, tag)
        if os.path.isfile(os.path.join(out, "profile.json")):      # an earlier try of this file made its page; one that failed left none
            note(os.path.join(folder, "SKIPPED.txt"), f"CELL_SKIP {run_campaign.cell_id(cell)} reason=already-profiled ({tag}); use a new --campaign")
            with open(os.path.join(out, "profile.json"), encoding="utf-8") as fh:
                done.append((tag, json.load(fh), f"{tag}/profile.html"))
            failed += not done[-1][1]["complete"]
            index(folder, done)
            continue
        speed_dir = os.path.join(folder, f"controls-ctx{size}") if sizes else os.path.join(root, "app-path-android")
        os.makedirs(speed_dir, exist_ok=True)
        if n:
            time.sleep(cooldown(cell))
        try:
            record = control_run(cell, size, speed_dir)
            time.sleep(cooldown(cell))
            run_campaign.wait_nominal(folder)
            print(f"\n=== profile {tag} ({time.strftime('%H:%M:%S')})", flush=True)
            result = profile_row(record, out)
        except (RowError, legs_mod.CannotProfile, SystemExit, RuntimeError, OSError, IndexError, KeyError, ValueError) as e:
            note(os.path.join(folder, "FAILURES.txt"), f"{tag}: {e}")
            failed += 1
            continue
        done.append((tag, result, f"{tag}/profile.html"))
        failed += not result["complete"]
        index(folder, done)
    print(f"\nprofiles: {folder}")
    return 1 if failed else 0

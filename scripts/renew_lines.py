#!/usr/bin/env python3
"""Renew the tables used to compare runtimes, from this checkout's records, and add the addresses of the new model files.

With --check, leave the files alone and exit 1 for a missing line or one
more than a tenth too narrow. Exit 2 if a step failed.
"""
import argparse
import csv
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

import public_files

ROOT = Path(__file__).resolve().parents[1]
SYSTEMS = "methodology/device-systems.tsv"
COST = "devices/beside-cost.tsv"
MOVES = "scripts/data/version_moves.json"
SWINGS = "next/lists/swings.jsonl"
LINES = ("devices/conditions-differ.tsv", "devices/collapsed-replies.tsv", "devices/sittings-differ.json",
         "methodology/widths.tsv", "scripts/data/memory_moves.json", MOVES, COST)
ADDRESSES = "models/public-files.tsv"     # an order needs both files in reach of every reader, so a new file needs its line
ASK_S = 300         # for all questions about them: what has no answer by then is asked the next time
TABLES = (SYSTEMS, *LINES, SWINGS, ADDRESSES)
UNCHANGED = "No lines or orders changed."
# Tables of what was seen, without a limit. The last day of a system changes every night and moves no count.
SEEN = {"collapsed-replies.tsv": "campaign device runtime release model_id model_file task", "device-systems.tsv": "platform device first_day os_version os_build security_patch gpu_driver",
        "public-files.tsv": "repository file sha256 revision run_as"}


def run(root, script, *args, limit=None):
    result = subprocess.run([sys.executable, "-B", root / "scripts" / script, *args], cwd=root,
                            capture_output=True, text=True, encoding="utf-8", timeout=limit)
    # count_conditions asks for review with 3, after writing both tables.
    if result.returncode and not (script == "count_conditions.py" and result.returncode == 3):
        last = (result.stderr.strip() or result.stdout.strip() or "no details").splitlines()[-1]
        raise RuntimeError(f"{script} exited {result.returncode}. {last}")
    return result.stdout


def own_summary(folder, target):
    """The folder's summary can name sources relative to raw/ or to the checkout."""
    import render_leaderboard as board
    shared = board.shared_devices()
    count = 0
    with (folder / "summary/device-runs.csv").open(encoding="utf-8", newline="") as f, target.open("w", encoding="utf-8", newline="") as out:
        reader = csv.DictReader(f)
        writer = csv.DictWriter(out, reader.fieldnames)
        writer.writeheader()
        for r in reader:
            if board.own_device(r["device"], shared):
                for field in ("source", "campaign"):
                    value = r[field]
                    if value:
                        path = ROOT / value
                        relative = (path.relative_to(folder / "raw") if path.is_relative_to(folder / "raw")
                                    else value.removeprefix("results/raw/").removeprefix("raw/"))
                        r[field] = str(Path("results/raw") / relative)
                writer.writerow(r)
                count += 1
    return count


def prepare(work, folder):
    """Each counter reads the files of the preceding step, including at import time."""
    for component in ("scripts", "methodology", "devices"):
        shutil.copytree(ROOT / component, work / component, ignore=shutil.ignore_patterns("__pycache__", "*.local.json"))
    for name in ("android", "windows", "matrices", "ops", "prompts", "environment.lock.json", "schema", "evaldata"):
        (work / name).symlink_to(ROOT / name, target_is_directory=(ROOT / name).is_dir())
    # right_answers.py takes a count only of a file that these lists or the models name. The swings are counted again here.
    lists = (work / SWINGS).parent
    lists.mkdir(parents=True)
    for path in (ROOT / SWINGS).parent.glob("*"):
        if path.name != Path(SWINGS).name:
            (lists / path.name).symlink_to(path, target_is_directory=path.is_dir())
    (work / "models").mkdir()
    for path in (ROOT / "models").iterdir():
        if path.name == Path(ADDRESSES).name:
            shutil.copyfile(path, work / ADDRESSES)
        else:
            (work / "models" / path.name).symlink_to(path, target_is_directory=path.is_dir())
    results = work / "results"
    summary = results / "summary"
    summary.mkdir(parents=True)
    raw = (folder or ROOT / "results") / "raw"
    if not raw.is_dir():
        raise RuntimeError("The results folder needs a raw folder.")
    (results / "raw").symlink_to(raw, target_is_directory=True)
    if folder:
        for name in (*LINES, "order-lines.tsv"):
            source = folder / Path(name).name
            if source.is_file():
                shutil.copyfile(source, results / source.name)
        return own_summary(folder, summary / "device-runs.csv")
    # right_answers.py reads the counts, stored_reply.py the replies that a reading found wrong. Both go on without a word when their file is missing.
    for name in ("trials", "school-maths", "failures-found-by-reading.tsv"):
        (results / name).symlink_to(ROOT / "results" / name, target_is_directory=(ROOT / "results" / name).is_dir())
    run(ROOT, "build_summary.py", "--out-dir", summary)
    return True


def orders(root, *args):
    """One winner per comparison, including separate comparisons at 4 and 8 bits."""
    found = {}
    for line in run(root, "pair_orders.py", "--counted", *args).splitlines():
        p = json.loads(line)
        names = [r["runtime"] for r in p["rows"]]
        key = (p["device"], p["platform"], p["unit"] or p["backend"], p["model"], p["task"], p["metric"],
               f'{p["size"]} bit' if p["size"] else "", *sorted(names))
        found[key] = names[p["leads"]]
    return found


def moved(before, after):
    for key in sorted(before.keys() | after.keys()):
        a, b = before.get(key), after.get(key)
        if a != b:
            what = f"New lead for {b}" if not a else f"Lost lead for {a}" if not b else f"Lead reversed from {a} to {b}"
            yield f"{what} in {' '.join(filter(None, key[:-2]))}, {key[-2]} vs {key[-1]}"


def key(row, fields):
    return tuple(str(row[k] or "") for k in fields.split())


def lines(path):
    """The limits the readers use, keyed by the comparison each governs."""
    import changed
    import memory_moves as memory
    import widths
    if not path.exists():
        return {}
    with path.open(encoding="utf-8", newline="") as f:
        if path.name == "swings.jsonl":
            return {(r["id"],): (r["percent"], "") for r in map(json.loads, (line for line in f if line.strip()))}
        rows = json.load(f) if path.suffix == ".json" else list(csv.DictReader((line for line in f if not line.startswith("#")), delimiter="\t"))
    out = {}
    if path.name == "conditions-differ.tsv":
        for r in rows:
            out[key(r, "device place task number")] = (float(r["times"]),
                "{runtime} {release} {model_file}, {set_a} {value_a} and {set_b} {value_b}".format(**r))
    elif path.name == "beside-cost.tsv":
        for r in rows:
            if r["reading"] == "whole machine":
                out[key(r, "machine engine threads number task cores_from cores_to")] = float(r["cost_pct"]), r["from"]
    elif path.name in SEEN:
        for r in rows:
            out[key(r, SEEN[path.name])] = (0, "")
    elif path.name == "sittings-differ.json":
        for r in rows["rows"]:
            for metric, wide in r["wide"].items():
                k = (*key(r, "device place task state"), metric)
                out[k + ("",)] = r[metric], ""
                out[k + ("before repair",)] = wide, ""
    elif path.name == "widths.tsv":
        for r in rows:
            k = key(r, "device_kind processor number task")
            if r["how_counted"].startswith(widths.SPECIAL):
                k += key(r, "measured_on runtimes how_counted")
            out[k] = float(r["width_percent"]), "{largest_device} {largest_day} {largest_file} {largest_launches}".format(**r)
    elif path.name == "memory_moves.json":
        for group, fields in (("groups", memory.GROUP), ("lines", memory.LINE)):
            for r in rows[group]:
                if (r["versions"] if group == "groups" else r["pairs"] >= memory.PAIRS):
                    out[key(r, " ".join(fields))] = (math.inf if r["line"] is None else r["line"], "")
    else:
        for r in rows["places"]:
            out[key(r, "device processor runtime prompt metric")] = max(changed.ONE_NIGHT, changed.move_limit(r["pairs"], r["sizes"])), ""
        for r in rows["thin"]:
            out[key(r, "machine processor metric")] = r["limit"], ""
    return out


def compare(files, sources, morning=False):
    notes, stale = [], False
    if all(old.exists() and old.read_bytes() == new.read_bytes() for old, new in files):
        return notes, stale
    for old, new in files:
        name = old.name
        a, b = lines(old), lines(new)
        added, gone = b.keys() - a.keys(), a.keys() - b.keys()
        common = sorted(a.keys() & b.keys())
        wider = [k for k in common if b[k][0] > a[k][0] * 1.1]
        narrower = sum(b[k][0] < a[k][0] for k in common)
        if name == "widths.tsv" and not old.exists():
            with new.open(encoding="utf-8", newline="") as f:
                # The template also supplies defaults to places with too few pairs.
                stale |= any(int(r["sets"]) for r in csv.DictReader(f, delimiter="\t"))
        else:
            stale |= bool(added or wider)
        if morning:
            if wider:
                devices = ", ".join(sorted({k[1] if name == "memory_moves.json" and len(k) == 6 else k[0] for k in wider}))
                notes.append(f"{Path(name).stem} widened {len(wider)} lines for {devices}.")
            elif added or narrower or gone:
                notes.append(f"{Path(name).stem} had {len(added)} new, {narrower} narrower and {len(gone)} gone.")
        else:
            notes.append(f"{Path(name).name}  {len(added)} new, {len(wider)} wider by over 10%, {narrower} narrower, {len(gone)} gone")
        by_source = {}
        for k in wider:
            value, evidence = b[k]
            evidence = sources.get(k) or evidence
            if morning and name == "conditions-differ.tsv":
                evidence = k[-1] + " in " + evidence.split(", ", 1)[-1]
            by_source.setdefault(evidence, []).append(f"{' '.join(filter(None, k))} {a[k][0]:g} to {value:g}")
        if morning and by_source:
            # Several metrics often come from the very same sets.
            sets = dict.fromkeys(re.findall(r"\b\d{4}-\d\d-\d\d-[\w.-]+", " ".join(by_source)))
            if sets and name != "conditions-differ.tsv":
                notes.append("Sets include " + ", ".join(sets) + ".")
            else:
                notes.append(". ".join(by_source) + ".")
        elif not morning:
            for evidence, changes in by_source.items():
                notes.append(f"  {', '.join(changes)}  {evidence}".rstrip())
    return notes, stale


def install(files):
    """Replace only changed files. Keep the originals through the last rename."""
    with tempfile.TemporaryDirectory(dir=files[0][0].parent) as tmp:
        done = []
        try:
            for i, (dst, src) in enumerate(files):
                if dst.exists() and dst.read_bytes() == src.read_bytes():
                    continue
                backup, ready = Path(tmp) / str(i), Path(tmp) / "ready"
                if dst.exists():
                    shutil.copy2(dst, backup)
                shutil.copyfile(src, ready)
                os.replace(ready, dst)
                done.append((dst, backup))
        except BaseException:
            for dst, backup in reversed(done):
                if backup.exists():
                    os.replace(backup, dst)
                else:
                    dst.unlink()
            raise


def renew(work, check, morning=False, folder=None):
    from bench_common import left_out_records
    if folder is None and left_out_records(ROOT):
        raise RuntimeError("The full set of raw records is needed.")
    if not prepare(work, folder):
        print(UNCHANGED)
        return 0
    costs = run(work, "count_beside_cost.py", "--write", "--sources", *(["--own"] if folder else []))
    # Read the old limits from the checkout against exactly the same summary.
    before, said = orders(ROOT, "--summary", work / "results/summary/device-runs.csv"), []
    if folder:
        shutil.copyfile(work / COST, work / "results/beside-cost.tsv")
    if not folder and not check:
        try:
            said = run(work, "public_files.py", "--add-open", "--summary", work / "results/summary/device-runs.csv", limit=ASK_S).splitlines()
        except (RuntimeError, subprocess.TimeoutExpired):     # the other tables do not wait for the network, and the fault may name a repository
            said = [public_files.WAITS]
    if not folder:
        # The counts keep the time before and after an update apart, so they need a line for every device and system.
        systems, fresh = work / SYSTEMS, work / "device-systems.tsv"
        fresh.write_text(run(work, "device_systems.py", "."), encoding="utf-8")
        if lines(fresh).keys() != lines(systems).keys():
            shutil.copyfile(fresh, systems)
    run(work, "count_conditions.py", "--write")
    sources = {}

    def remember(output):
        for line in output.splitlines():
            if line.startswith("SOURCE "):
                *k, text = json.loads(line[7:])
                sources[tuple(k)] = text

    remember(costs)
    for script in ("count_sittings_differ.py", "widths.py", "memory_moves.py", "count_moves.py"):
        args = [] if script == "widths.py" else ["--write"]
        if folder and script in ("count_sittings_differ.py", "widths.py"):
            args.append("--own")
        remember(run(work, script, "--sources", *args))
    if not folder:
        # first_swings keeps a person's lines and replaces only its own.
        if (ROOT / SWINGS).exists():
            shutil.copyfile(ROOT / SWINGS, work / SWINGS)
        run(work, ROOT / "next/tools/first_swings.py", "--moves", work / MOVES, "--lists", (work / SWINGS).parent)
    files = [(ROOT / f, work / f) for f in (LINES if folder else TABLES)]
    if folder:
        # Read the new files through the same selection as the page, keeping the shared ones intact.
        for original, counted in files:
            counted.replace(work / "results" / counted.name)
            shutil.copyfile(original, counted)
        files = [(folder / f.name, work / "results" / f.name) for _, f in files]
    notes, stale = compare(files, sources, morning)
    changes = list(moved(before, orders(work)))
    if notes and not changes:
        notes.append("No orders changed.")
    notes.extend(changes[:10])
    if len(changes) > 10:
        notes.append(f"and {len(changes) - 10} more orders")
    if not check:
        install(files)
    notes.extend(said)
    if morning:
        print(" ".join(notes))
    else:
        print("\n".join(notes) or UNCHANGED)
    return int(check and stale)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="report only")
    parser.add_argument("--morning", action="store_true", help="write the report on one line")
    parser.add_argument("--results", type=Path, metavar="DIR", help="count only your own devices and keep the tables in DIR")
    args = parser.parse_args(argv)
    try:
        with tempfile.TemporaryDirectory() as tmp:
            return renew(Path(tmp), args.check, args.morning, args.results and args.results.resolve())
    except (OSError, ValueError, RuntimeError, KeyError, csv.Error) as error:
        print("Line renewal failed. " + re.sub(r"/[^ '\"]+/", "", str(error)), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.dont_write_bytecode = True
    sys.exit(main())

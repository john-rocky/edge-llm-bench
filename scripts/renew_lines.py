#!/usr/bin/env python3
"""Renew the six tables used to compare runtimes, from this checkout's records.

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

ROOT = Path(__file__).resolve().parents[1]
TABLES = ("devices/conditions-differ.tsv", "devices/collapsed-replies.tsv", "devices/sittings-differ.json",
          "methodology/widths.tsv", "scripts/data/memory_moves.json", "scripts/data/version_moves.json")
UNCHANGED = "No lines or orders changed."


def run(root, script, *args):
    result = subprocess.run([sys.executable, "-B", root / "scripts" / script, *args], cwd=root,
                            capture_output=True, text=True, encoding="utf-8")
    # count_conditions asks for review with 3, after writing both tables.
    if result.returncode and not (script == "count_conditions.py" and result.returncode == 3):
        last = (result.stderr.strip() or result.stdout.strip() or "no details").splitlines()[-1]
        raise RuntimeError(f"{script} exited {result.returncode}. {last}")
    return result.stdout


def prepare(work):
    """Each counter reads the files of the preceding step, including at import time."""
    for folder in ("scripts", "methodology", "devices"):
        shutil.copytree(ROOT / folder, work / folder, ignore=shutil.ignore_patterns("__pycache__", "*.local.json"))
    for name in ("android", "models", "matrices", "ops", "prompts", "environment.lock.json", "schema", "results/raw"):
        (work / name).parent.mkdir(exist_ok=True)
        (work / name).symlink_to(ROOT / name, target_is_directory=(ROOT / name).is_dir())
    run(ROOT, "build_summary.py", "--out-dir", work / "results/summary")


def orders(root):
    """One winner per comparison, including separate comparisons at 4 and 8 bits."""
    found = {}
    for line in run(root, "pair_orders.py", "--counted").splitlines():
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
        rows = json.load(f) if path.suffix == ".json" else list(csv.DictReader(f, delimiter="\t"))
    out = {}
    if path.name == "conditions-differ.tsv":
        for r in rows:
            out[key(r, "device place task number")] = (float(r["times"]),
                "{runtime} {release} {model_file}, {set_a} {value_a} and {set_b} {value_b}".format(**r))
    elif path.name == "collapsed-replies.tsv":
        for r in rows:
            out[key(r, "campaign device runtime release model_id model_file task")] = (0, "")
    elif path.name == "sittings-differ.json":
        for r in rows["rows"]:
            for metric, wide in r["wide"].items():
                k = (*key(r, "device place task state"), metric)
                out[k + ("",)] = r[metric], ""
                out[k + ("before repair",)] = wide, ""
    elif path.name == "widths.tsv":
        for r in rows:
            k = key(r, "device_kind processor number task")
            if r["how_counted"].startswith((widths.IN_TWO_STATES, widths.TWO_SAMPLERS)):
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


def compare(old, new, sources):
    notes, stale = [], False
    for name in TABLES:
        if (old / name).exists() and (old / name).read_bytes() == (new / name).read_bytes():
            continue
        a, b = lines(old / name), lines(new / name)
        added, gone = b.keys() - a.keys(), a.keys() - b.keys()
        common = sorted(a.keys() & b.keys())
        wider = [k for k in common if b[k][0] > a[k][0] * 1.1]
        narrower = sum(b[k][0] < a[k][0] for k in common)
        stale |= bool(added or wider)
        notes.append(f"{Path(name).name}  {len(added)} new, {len(wider)} wider by over 10%, {narrower} narrower, {len(gone)} gone")
        by_source = {}
        for k in wider:
            value, evidence = b[k]
            by_source.setdefault(sources.get(k) or evidence, []).append(f"{' '.join(filter(None, k))} {a[k][0]:g} to {value:g}")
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


def renew(work, check):
    from bench_common import left_out_records
    if left_out_records(ROOT) or not (ROOT / "results/raw").is_dir():
        raise RuntimeError("The full set of raw records is needed.")
    prepare(work)
    before = orders(work)
    run(work, "count_conditions.py", "--write")
    sources = {}
    for script in ("count_sittings_differ.py", "widths.py", "memory_moves.py", "count_moves.py"):
        output = run(work, script, "--sources", *([] if script == "widths.py" else ["--write"]))
        for line in output.splitlines():
            if line.startswith("SOURCE "):
                *k, text = json.loads(line[7:])
                sources[tuple(k)] = text
    notes, stale = compare(ROOT, work, sources)
    changes = list(moved(before, orders(work)))
    if notes and not changes:
        notes.append("No orders changed.")
    notes.extend(changes[:10])
    if len(changes) > 10:
        notes.append(f"and {len(changes) - 10} more orders")
    if not check:
        install([(ROOT / f, work / f) for f in TABLES])
    print("\n".join(notes) or UNCHANGED)
    return int(check and stale)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="report only")
    args = parser.parse_args(argv)
    try:
        with tempfile.TemporaryDirectory() as tmp:
            return renew(Path(tmp), args.check)
    except (OSError, ValueError, RuntimeError, KeyError, csv.Error) as error:
        print("Line renewal failed. " + re.sub(r"/[^ '\"]+/", "", str(error)), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.dont_write_bytecode = True
    sys.exit(main())

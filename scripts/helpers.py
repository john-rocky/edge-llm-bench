#!/usr/bin/env python3
"""Measure the same six replies with and without a helper model on this Mac."""
import argparse
from collections import defaultdict
from datetime import date
import hashlib
import os
from pathlib import Path
import sys
from sys import platform
import tempfile

import drafters
from bench_common import HELPER_PROGRAMS, HELPER_QUESTIONS, atomic_write

sys.path.insert(0, str(Path(__file__).resolve().parent / "cloud_week"))


def listing(path, programs):
    import this_mac
    models = {m["base"]: m for m in drafters.tracked_models().values()}
    _, items, _ = this_mac.read_list(path)
    items.sort(key=lambda item: models[item.base]["params_b"])
    for item in items:
        size = sum(f["bytes"] for f in this_mac.once(item.files))
        print(f"{models[item.base]['id']}  {size / 1e9:.2f} GB")
        for program in dict.fromkeys(row.split()[1] for row in item.rows):
            files = [f for f in item.files if f["runtime"] == program]
            names = [f"{f['ref']} ({f['bytes'] / 1e9:.2f} GB)" for f in files]
            if len(names) == 1:
                names.append("helper inside")
            print(f"  {program}  " + " + ".join(names))
    options = "".join(f" --program {p}" for p in programs)
    print(f"Start with ./bench helpers {models[items[0].base]['id']}{options} --dry-run")
    return 0


def folder(args, text):
    if args.out:
        return args.out.expanduser().resolve()
    import run_mac_matrix
    key = hashlib.sha256(text.encode()).hexdigest()[:12]
    label = "-".join(args.models)[:80]
    suffix = f"-helpers-{label}-{key}-mac"
    today = run_mac_matrix.comparison_root(f"{date.today()}{suffix}")
    for earlier in sorted(today.parent.glob("*" + suffix), reverse=True):
        if (earlier / "raw").exists() and not (earlier / "page/index.html").exists():
            return run_mac_matrix.comparison_root(earlier.name)
    return today


def report(ctx):
    import this_mac
    import run_flags
    import render_leaderboard as judge
    from history_page import history
    rows, failures = defaultdict(list), defaultdict(list)
    if history.main(["page", "--results", str(ctx.results)], helper_rows=rows):
        return 1
    sessions = this_mac.sessions(ctx.results / "raw", ctx.run)
    jobs = {job["base"]: job for _, session in sessions for job in session["jobs"]}
    for job in jobs.values():
        for launch in job["launches"]:
            if launch["state"] == "measured":
                continue
            _, program, _, task, *_ = launch["row"].split()
            half = this_mac.options(launch["row"]).get("drafter", "")
            why = launch["reason"]
            reason = run_flags.meaning(why) if why.startswith("drafter-") else why
            failures[task].append(f"{job['name']}, {program} {half}: {reason}")
    for problem in {session["problem"] for _, session in sessions if session["problem"]}:
        print(problem)
    if rows:
        print("\nWith and without a helper model")
        print("Reply speed in tokens per second. Ratio = with ÷ without. First token in ms, without / with.")
        print(judge.HELPER_TEXT_NOTE)
    for task, question in HELPER_QUESTIONS.items():
        print(f"\n{question}")
        lines = [("model", "program", "without", "with", "ratio", "accepted", "same text", "first token")]
        for model, program, off, on, ratio, accepted, _, _, same, first, _ in rows[task]:
            speeds = []
            for half, word in (("without", off), ("with", on)):
                speed, _, why = word.partition(" (") if word.startswith("— (") else (word, "", "")
                speeds.append(speed)
                if why:
                    failures[task].append(f"{model}, {program} {half}: {why[:-1]}")
            lines.append((model, program, *speeds, ratio, accepted, same, first))
        widths = [max(map(len, column)) for column in zip(*lines)]
        for line in lines if rows[task] else ():
            print("  ".join(word.ljust(width) for word, width in zip(line, widths)).rstrip())
        for why in failures[task]:
            print(why)
    print(f"\nPage: {ctx.results / 'page/index.html'}")
    return 0


def available(lines):
    import this_mac
    import mlxlm_mac as mlx
    if any(line.startswith("mac mlx-vlm ") for line in lines):
        entry, _ = mlx.load_entry(this_mac.ROOT / "environment.lock.json", None, "", mlx.VLM)
        if not os.access(mlx.registered_python(entry, "", mlx.VLM), os.X_OK):
            home = entry["venv"]
            python = entry["python"].rsplit(".", 1)[0]
            print(f"Skipping mlx-vlm. With Python {entry['python']}, run\n"
                  f"  python{python} -m venv {home}\n"
                  f"  {home}/bin/python -m pip install --no-deps --only-binary=:all: -r {entry['spec']}")
            lines = [line for line in lines if not line.startswith("mac mlx-vlm ")]
    if not any(line.startswith("mac ") for line in lines):
        return []
    if not os.environ.get("YS_BIN") and not this_mac.mac_program.unpacked():
        archive = this_mac.mac_program.released_archive()[2]
        print(f"The runner downloads the Mac program ({this_mac.bench_setup.megabytes(archive['bytes'])}). "
              f"To install it separately run {this_mac.mac_program.SETUP}.")
    if any(line.startswith("mac llama.cpp ") and "drafter=" in line for line in lines):
        import llama_server_mac as server
        tag, archive = server.release()
        if not os.environ.get("LLAMA_SERVER") and not (server.cache() / tag / archive["name"]).is_file():
            print(f"The runner downloads llama.cpp’s llama-server {tag} ({this_mac.bench_setup.megabytes(archive['bytes'])}). "
                  "To install it separately run python3 scripts/llama_server_mac.py --prepare")
    return lines


def measure(args, lines, scratch):
    import this_mac
    lines = available(lines)
    if not lines:
        return 1
    text = "\n".join(lines) + "\n"
    root = folder(args, text)
    cells = (scratch if args.dry_run or args.fetch else root) / "helpers.cells"
    settings = {"devices": [this_mac.DEVICE], "lists": {this_mac.DEVICE: str(cells)},
                "name": "helpers", "new_releases": False, "results": "."}
    ctx = this_mac.local_context(settings, "helpers", root, args.dry_run)
    ctx.one_off, ctx.store = True, this_mac.Folder(root)
    saved = root / cells.name
    used = (root / "raw").exists() or (root / "cloud-week.json").exists()
    if (saved.exists() or used) and not (saved.is_file() and saved.read_text() == text):
        raise ValueError(f"{root} holds another run, choose a different --out folder.")
    cells.parent.mkdir(parents=True, exist_ok=True)
    with atomic_write(cells) as out:
        out.write(text)
    if args.dry_run:
        print("Six questions per program, with and without the helper where available.")
        plan = this_mac.plan(ctx)
        this_mac.show(plan, details=True)
        if not plan["parts"] and not plan["skips"]:
            print(f"No models left to measure in {root}.")
        return 0
    if args.fetch:
        return this_mac.download(ctx)
    this_mac.write_json(root / "cloud-week.json", settings)
    print(f"Results: {root}", flush=True)
    result = this_mac.run(ctx)
    if result["open"] or not result["folders"]:
        print(result["line"])
        return 1
    return report(ctx) or int(result["state"] != "complete")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="./bench helpers", description=__doc__)
    ap.add_argument("models", nargs="*", metavar="MODEL")
    ap.add_argument("--list", action="store_true", help="list models, files and download sizes")
    ap.add_argument("--plain", action="store_true", help="include programs without a helper for this model")
    ap.add_argument("--program", action="append", choices=HELPER_PROGRAMS, help="only this program, may be given again for another")
    ap.add_argument("--out", type=Path, metavar="FOLDER")
    how = ap.add_mutually_exclusive_group()
    how.add_argument("--dry-run", action="store_true", help="check time, downloads, disk and memory")
    how.add_argument("--fetch", action="store_true", help="download only")
    args = ap.parse_args(argv)
    if platform != "darwin":
        print("./bench helpers needs a Mac.", file=sys.stderr)
        return 1
    args.models = [] if args.list else list(dict.fromkeys(args.models))
    args.plain = bool(args.models and args.plain)
    args.helper = None
    try:
        lines = list(drafters.mac_rows(args, drafters.load_table(), args.program or HELPER_PROGRAMS))
    except ValueError as exc:
        print(f"{str(exc).rstrip('.')}, try ./bench helpers --list.", file=sys.stderr)
        return 1
    import this_mac
    try:
        with tempfile.TemporaryDirectory() as tmp:
            if not args.models:
                path = Path(tmp) / "helpers.cells"
                path.write_text("\n".join(lines))
                return listing(path, args.program or [])
            return measure(args, lines, Path(tmp))
    except (OSError, ValueError, this_mac.bench_setup.Stop) as exc:
        print(exc, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("Stopped. Repeat the command to continue.")
        return 1


if __name__ == "__main__":
    sys.exit(main())

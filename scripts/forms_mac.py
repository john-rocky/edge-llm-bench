"""Prepare and run the Mac lists. Only the matrix runner launches a model."""
import collections
import hashlib
import itertools
import json
import math
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import subprocess
import sys

import bench_setup
import compare
import fastest_forms
import mac_program
import stage_mac
from bench_common import atomic_write, logical_model

ROOT = stage_mac.ROOT
CATALOG = ROOT / "matrices/new-mac-forms.catalog.json"
REST_TURNS = re.compile(r"(?:-w[0-9]+)+-(?:native|text)$")


def short_name(label):
    return REST_TURNS.sub("", label) if REST_TURNS.search(label) else label.split("-")[0]


def groups(paths, models):
    wanted = set(filter(None, map(fastest_forms.one_model, models.split(","))))
    found = set()
    for path in paths:
        aliases, alias = {}, ""
        for line in path.read_text().splitlines():
            if line.startswith("# ") and len(line.split()) == 2 and "/" in line:
                alias = line.split()[1]
            elif line.startswith("mac "):
                aliases[line] = alias
        rows = stage_mac.run_mac_matrix.mac_rows(path)
        for label, block in itertools.groupby(rows, lambda row: row.split("turns=")[1].split()[0]):
            rows = list(block)
            mid = rows[0].split()[2]
            alias = aliases[rows[0]]
            model = logical_model(alias if REST_TURNS.search(label) else mid).split(" (")[0]
            names = [label, short_name(label), model, mid.split("/")[1], alias, alias.split("/")[-1]]
            matches = wanted.intersection(map(fastest_forms.one_model, names))
            if not wanted or matches:
                found.update(matches)
                yield model, label, rows
    if wanted - found:
        raise ValueError("Unknown model " + ", ".join(sorted(wanted - found)) + ". See ./bench forms --plan.")


def package(row):
    runtime = row.split()[1]
    if runtime == "mlx-lm":
        version = row.split("beside=")[1].split()[0] if "beside=" in row else ""
        cmd = [sys.executable, str(ROOT / "scripts/mlxlm_mac.py"), "--print-python"]
        python = bench_setup.output(cmd + (["--beside", version] if version else []))
        name = "mlx" + (version or "0.32.5").replace(".", "")
        packages = "-r tools/python-envs/" + name + ".requirements.txt"
    elif runtime == "onnxruntime-genai":
        python = os.environ.get("ORTGENAI_PYTHON", str(Path.home() / ".venvs/ortgenai-0.17.1/bin/python"))
        packages = "onnxruntime-genai==0.17.1 onnxruntime==1.30.0 onnxruntime-ep-webgpu==0.4.0 huggingface_hub onnx jsonschema"
    else:
        return "" if mac_program.find() else "Run ./bench setup mac"
    if not python:
        return "Check the Python version in environment.lock.json and run ./bench doctor"
    if os.access(python, os.X_OK):
        return ""
    folder = shlex.quote(str(Path(python).parent.parent))
    return f"Run python3.14 -m venv {folder} && {shlex.quote(python)} -m pip install {packages}"


def size(f):
    if "bytes" in f:
        return f["bytes"]
    if f["runtime"] == "onnxruntime-genai":
        return sum(pin["bytes"] for name, pin in stage_mac.measured_files.names_at(f["repo"], f["revision"]).items()
                   if name.startswith(f["file"] + "/"))
    # Apple exports have a pin for the main file only. Allow one GB per billion weights.
    return stage_mac.prefetch_models.offline_sizes()[0].get((f["repo"], f["file"]), 700_000_000 if "0.6b" in f["model_id"] else 1_800_000_000)


def plan(paths, models, root, run, skipped=None):
    """Resolve the same pins as stage_mac. No Hub access, including on a cache miss."""
    os.environ.update(BENCH_EXTRA_CATALOG=str(CATALOG), HF_HUB_CACHE=str(root / "hub"),
                      BENCH_MODELS_DIR=str(root / "models"), BENCH_COREAI_MODELS_DIR=str(root / "core-ai"))
    resolve = stage_mac.inventory()
    memory = compare.memory_bytes()
    free = shutil.disk_usage(stage_mac.prefetch_models.existing_ancestor(root)).free
    fetch, count = 0, 0
    available, pins, repairs = {}, {}, {}
    print(f"Memory {memory / 2**30:.0f} GB. Keep 25 GB free on disk.")
    for model, label, rows in groups(paths, models):
        selected, names, pending = [], [], {}
        for row in rows:
            _, runtime, mid, task, *options = row.split()
            description = f"{runtime} {mid}" + next((" " + o for o in options if o.startswith("beside=")), "")
            description = description.replace("litert-lm ", "LiteRT-LM ", 1)
            if runtime == "mlx-lm" and "beside=" not in row:
                description += " " + json.loads((ROOT / "environment.lock.json").read_text())["arms"]["mlx-lm"]["mac"]["engine_version"]
            try:
                f = resolve(row)
                key = f["repo"], f["revision"], f["file"]
                if key not in pins:
                    amount = size(f)
                    try:
                        stage_mac.stage(root, f, check=True)
                        need = 0
                    except (OSError, ValueError, KeyError):
                        need = amount
                    pins[key] = amount, need
                amount, need = pins[key]
            except (KeyError, ValueError, OSError) as exc:
                print(f"Skip {description} – missing file information ({exc}). Run git pull and try again.")
                continue
            if amount > memory * compare.MEMORY_SHARE:
                print(f"Skip {description} – {amount / 1e9:.1f} GB exceeds {compare.MEMORY_SHARE:.0%} of memory.")
                continue
            env = runtime if runtime in ("mlx-lm", "onnxruntime-genai") else "Mac program", "beside=" in row
            if env not in repairs:
                try:
                    repairs[env] = package(row)
                except ValueError as exc:
                    repairs[env] = str(exc)
                if repairs[env]:
                    print(f"{description} needs a package. {repairs[env]}")
            if run and repairs[env]:
                if skipped is not None:
                    reason = repairs[env].replace(str(Path.home()), "~")
                    skipped.setdefault(label, []).append({"row": row, "reason": reason})
                continue
            deficit = fetch + sum(pending.values()) + need + 25_200_000_000 - free
            if need and key not in pending and deficit > 0:
                deficit = math.ceil(deficit / 1e9)
                print(f"Low disk space for {description}. Free {deficit} GB or try ./bench forms --models q06. Check df -h ~.")
                if run:
                    continue
            pending[key] = need
            selected.append((row, f))
            names.append(description)
        if len(selected) >= 2:
            print(f"{model} ({label}) – " + ", ".join(names))
            fetch += sum(pending.values())
            for key in pending:
                pins[key] = pins[key][0], 0
            count += len(selected)
            available[label] = selected
        elif selected:
            print(f"Skip {names[0]} – no other row is ready for {label}.")
    # Two launches per row, with the runner's 30 second pause plus loading and four passes.
    print(f"{2*count} launches, about {fetch/1e9:.1f} GB to fetch and {math.ceil(count*1.6)} minutes to measure.", flush=True)
    return available


def resume(folder):
    """An interrupted append can leave part of a launch. Keep it apart before the runner counts the completed ones."""
    for path in folder.glob("*.jsonl"):
        lines = path.read_bytes().splitlines(keepends=True)
        start = 0
        for i, line in enumerate(lines):
            try:
                record = json.loads(line)
            except ValueError:
                if i != len(lines) - 1:
                    raise
                break
            if record["metrics"].get("coldRun"):
                start = i
            # These lists ask for four passes, including the warm-up in Python.
            if i - start == 3:
                start = i + 1
        if start < len(lines):
            with atomic_write(path.with_suffix(".partial"), "wb") as out:
                out.writelines(lines[start:])
            with atomic_write(path, "wb") as out:
                out.writelines(lines[:start])


def matrix(cells, raw, campaign, log):
    env = dict(os.environ, BENCH_RAW_ROOT=str(raw), HF_HUB_OFFLINE="1", BENCH_SUMMARY_LATER="1", ROUNDS="1", FORCE="0")
    env.pop("BENCH_OUT_DIR", None)
    cmd = [str(ROOT / "bench"), "matrix", str(cells), "--platform", "mac", "--campaign", campaign]
    resume(raw / (campaign + "-mac"))
    with log.open("a") as out:
        child = subprocess.Popen(cmd, env=env, stdout=out, stderr=subprocess.STDOUT, start_new_session=True)
        try:
            rc = child.wait()
        except KeyboardInterrupt:
            os.killpg(child.pid, signal.SIGINT)
            child.wait()
            raise
    if rc in (-signal.SIGINT, -signal.SIGTERM, 130, 143):
        raise KeyboardInterrupt
    return rc


def run(paths, args, device):
    root = Path.home() / ".cache/edge-llm-bench/new-mac"
    skipped = {}
    available = plan(paths, args.models, root, not args.plan, skipped)
    if args.plan:
        return []
    if not device:
        raise ValueError("Measure on a Mac. Use ./bench forms --read FOLDER to read existing runs here.")
    root.mkdir(parents=True, exist_ok=True)
    raw = ROOT / "results/raw" if args.publish else root / "raw"
    if args.publish and device not in compare.render_leaderboard._shown_devices().values():
        raise ValueError("This Mac has no public rows. Run ./bench forms without --publish.")
    ready, done, omissions = {}, {}, {}
    for label in dict.fromkeys([*available, *skipped]):
        rows = []
        for row, f in available.get(label, ()):
            key = f["repo"], f["revision"], f["file"]
            if key not in done:
                try:
                    stage_mac.stage(root, f)
                    stage_mac.stage(root, f, check=True)
                    done[key] = True
                except Exception as exc:
                    print(f"Skip {f['model_id']} – {exc}. Check df -h ~ and run ./bench forms again.")
                    done[key] = False
            if done[key]:
                rows.append(row)
        if len(rows) >= 2 or label in skipped:
            # Keep both tasks of an extra comparison in one campaign for the text check.
            campaign_label = label.rsplit("-", 1)[0] if REST_TURNS.search(label) else label
            if label in skipped:
                omissions.setdefault(campaign_label, []).extend(skipped[label])
            if len(rows) >= 2:
                ready.setdefault(campaign_label, []).extend(rows)
    folders = []
    for label, rows in ready.items():
        text = "\n".join(rows) + "\n"
        # A changed list, release or device starts a fresh set. The runner skips captured launches on a restart.
        key = hashlib.sha256((device + text + (ROOT / "environment.lock.json").read_text()).encode()).hexdigest()[:12]
        state = root / (label + "-" + key)
        state.mkdir(exist_ok=True)
        cells, log = state / "trial.cells", state / "matrix.log"
        cells.write_text(text)
        campaign = "forms-" + state.name
        folder = raw / (campaign + "-mac")
        print(f"Measuring {label}. Log in {log}", flush=True)
        if matrix(cells, raw, campaign, log):
            print(f"Could not finish {label}. See {log} and run ./bench forms again.")
            continue
        if not folder.is_dir():
            print(f"No records for {label}. See {log}.")
            continue
        skipped_file = folder / "forms-skipped.json"
        if label in omissions:
            with atomic_write(skipped_file, encoding="utf-8") as out:
                out.write(json.dumps(omissions[label], indent=2) + "\n")
        else:
            skipped_file.unlink(missing_ok=True)
        for name in ("FAILURES.txt", "SKIPPED.txt"):
            if (folder / name).is_file():
                print((folder / name).read_text().strip())
        try:
            with log.open("a") as out:
                stage_mac.run_mac_matrix.screen_campaign(folder, out)
        except (ValueError, OSError, subprocess.CalledProcessError) as exc:
            print(f"Skip {label} – {exc}. See {log}.")
            continue
        folders.append(folder)
    return folders

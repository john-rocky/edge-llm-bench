#!/usr/bin/env python3
"""Compare a model's same-bits files in one Mac matrix sitting.

Scope: honest operator mistakes and the record shapes written by the Mac runners.
Out of scope: deliberately setting TMPDIR under results/, redirecting links or
swapping files during a sitting (review findings 1 and 3).
"""
import argparse
from collections import defaultdict
import datetime
import json
import math
import os
from pathlib import Path
import re
import shlex
import shutil
import statistics
import subprocess
import sys
import tempfile
import uuid
from urllib.parse import quote

import answer_check
from bench_common import atomic_write
import build_summary
import cell_gate
import model_bits
import model_files
import model_list
import render_leaderboard
import run_mac_matrix

ROOT = model_list.ROOT
TASKS = model_list.TASKS["mac"]
DEFAULT_RUN_SECONDS = {
    "litert-lm": 60,
    "llama.cpp": 30,
    "mlx-swift": 30,
}
HOLD_MARGIN = 1.25
HOLD_SETUP_SECONDS = 180


def valid_time(value):
    return isinstance(value, (int, float)) and math.isfinite(value) and value >= 0


def run_seconds(metrics):
    """Estimate elapsed seconds from recorded wall time or the timed run phases."""
    wall = metrics.get("wallSeconds")
    if valid_time(wall) and wall > 0:
        return wall

    load = metrics.get("loadTimeSeconds", 0)
    if not valid_time(load):
        return None

    # TTFT includes prefill and is in milliseconds. Prefer the wall-clock
    # decode rate, whose denominator excludes TTFT, to reconstruct generation
    # time independently of historical totalGenerationTimeSeconds values.
    ttft = metrics.get("firstTokenLatencyMS")
    tokens = metrics.get("generatedTokenCount")
    rate = metrics.get("decodeTokensPerSecondWallClock")
    if not valid_time(rate) or rate == 0:
        rate = metrics.get("decodeTokensPerSecond")
    if valid_time(ttft) and valid_time(tokens) and valid_time(rate) and rate > 0:
        generation = ttft / 1000 + tokens / rate
    else:
        generation = metrics.get("totalGenerationTimeSeconds")
    if valid_time(generation) and generation > 0:
        return load + generation
    return None


# Process start and teardown around each run, which no record times: the real sittings of
# 2026-12-22 ran 7-8 s a run longer than their records' load + generation times.
RUN_OVERHEAD_SECONDS = 8


def hold_seconds(cells):
    """Budget each Mac cell from the median recorded run of the same runtime, model and task.

    The longest run of a runtime/task over every model is not a budget: one large model or one stalled
    run set a 0.6B cell to 49 minutes a run (2026-12-22). Without records of the same model the cell
    falls back to the median over the runtime's runs of that task, then to the runtime's default."""
    durations = defaultdict(list)
    for _, record in build_summary.iter_device_records([str(ROOT / "results/raw")]):
        if build_summary.platform_of(record) != "mac":
            continue
        duration = run_seconds(record.get("metrics") or {})
        if duration is None:
            continue
        durations[record.get("runtime"), (record.get("model") or {}).get("id"), record.get("task")].append(duration)
    history = {key: statistics.median(values) for key, values in durations.items()}
    # Without records of the same model, the median over the runtime's runs of that task (never the longest).
    by_task = defaultdict(list)
    for (runtime, _, task), values in durations.items():
        by_task[runtime, task].extend(values)
    task_history = {key: statistics.median(values) for key, values in by_task.items()}

    total = 0
    for i, row in enumerate(cells.splitlines()):
        _, runtime, mid, task, *options = row.split()
        opts = dict(opt.split("=", 1) for opt in options)
        runs = int(opts.get("runs", os.environ.get("RUNS", 4)))
        cooldown = int(opts.get("cooldown", os.environ.get("BASE_COOLDOWN",
                                                           model_list.MAC_COOLDOWN_SECONDS))) if i else 0
        # A LiteRT-LM cell names repo/name/file; its records name the repo/name
        observed = history.get((runtime, mid, task), history.get((runtime, "/".join(mid.split("/")[:2]), task),
                                                                task_history.get((runtime, task))))
        seconds = observed if observed is not None else DEFAULT_RUN_SECONDS[runtime]
        total += runs * (seconds + RUN_OVERHEAD_SECONDS) + cooldown
        print(f"Hold estimate {runtime} {mid} {task}: {runs} x ({seconds:g}s + {RUN_OVERHEAD_SECONDS}s) "
              f"({'history' if observed is not None else 'default'}) + {cooldown}s cooldown")
    hold = math.ceil(total * HOLD_MARGIN + HOLD_SETUP_SECONDS)
    print(f"Hold-max: {hold}s ({total:g}s cells + {HOLD_MARGIN - 1:.0%} margin "
          f"+ {HOLD_SETUP_SECONDS}s setup/cleanup)")
    return hold


def resolve_model(base):
    data = model_list.load()
    known = json.loads(model_files.BITS_FILE.read_text()) if model_files.BITS_FILE.exists() else {}
    model = next((m for m in data["models"] if m["base"].casefold() == base.casefold()), None)
    if model is None:
        if not re.fullmatch(r"[\w.-]+/[\w.-]+", base):
            raise ValueError("expected ORG/NAME")
        # Supplying known makes add a purely in-memory discovery, including its bit cache.
        today = datetime.datetime.now(datetime.timezone.utc).date().isoformat()
        model = model_list.add(data, base, ["pipeline"], None, today, known=known)
    return data, model, known


def bit_label(bits):
    widths = ", ".join(f"{g} {model_bits.group_width(bits, g)}"
                       for g in ("body", "head", "embedding", "ple")
                       if model_bits.group_width(bits, g) is not None)
    return f"{widths}; {bits['bpw']} bits/weight"


def overrides(values, target_set):
    found = {}
    for value in values:
        runtime, sep, name = value.partition("=")
        if not sep or not name:
            raise ValueError("--file expects RUNTIME=PATH")
        if runtime in found:
            raise ValueError(f"duplicate --file for {runtime}")
        path = Path(name).expanduser().absolute()
        if not path.exists():
            raise ValueError(f"local file not found: {path}")
        if runtime not in model_files.RUNTIMES:
            raise ValueError(f"{runtime}: model_bits has no same-bits reader for this runtime "
                             "(ExecuTorch .pte is currently unsupported)")
        try:
            if path.suffix == ".gguf" and not path.is_dir():
                names = model_bits.shard_names(path.name, (p.name for p in path.parent.iterdir()))
                if path.name not in names:
                    raise ValueError("requested file is not a member of its named GGUF split")
            bits = model_bits.read_model(str(path))
        except model_files.UNREADABLE as exc:
            raise ValueError(f"{path}: cannot read bits: {exc}") from exc
        actual = model_files.set_of(bits)
        if actual != target_set:
            raise ValueError(f"{runtime} {path}: requested set {target_set}, read set "
                             f"{actual or 'none'} ({bit_label(bits)})")
        if bits["format"] != model_files.FORMATS[runtime]:
            raise ValueError(f"{runtime}: expected {model_files.FORMATS[runtime]}, read {bits['format']}")
        if path.is_dir():
            if not mlx_complete(path):
                raise ValueError(f"{path}: incomplete local MLX directory (weights, config or tokenizer missing)")
            files = [path / n for n in model_bits.mlx_shards([p.name for p in path.iterdir()])]
            primary = ""
        elif bits["format"] == "gguf":
            files = [path.parent / n for n in model_bits.shard_names(path.name, (p.name for p in path.parent.iterdir()))]
            primary = files[0].name
        else:
            files, primary = [path], path.name
        found[runtime] = {"runtime": runtime, "local": str(path), "file": primary,
                          "bytes": sum(p.stat().st_size for p in files), "shards": len(files),
                          "set": actual, "bits": bits, "ref": str(path),
                          "parts": [p.name for p in files],
                          "sha256": answer_check.content_key(path)}
    return found


def select_files(model, known, target_set, local, platform="mac"):
    selected = []
    for runtime in model_files.RUNTIMES:
        if runtime in local:
            selected.append(local[runtime])
            continue
        slot = model["sets"].get(target_set, {}).get(runtime, {})
        if isinstance(slot, list) and slot:
            candidates = [f for f in model_list.members(model, target_set, runtime)
                          if model_list.ref_of(f) in slot]
            if not candidates:
                raise ValueError(f"{runtime}: inconsistent model list slot {slot}")
            # Prefer the list's tested file, but comparisons also measure new, unchecked files.
            # The sitting's GPU rows take the same file as the platform's GPU rows (model_list.GPU_FORM).
            file = model_list.pick(model, target_set, runtime, "gpu", platform)
            if file not in candidates:
                file = candidates[0]
            bits = known[file["sha256"]]
            if model_files.set_of(bits) != target_set or bits["format"] != model_files.FORMATS[runtime]:
                raise ValueError(f"{model_list.ref_of(file)}: stored read bits do not match {target_set}/{runtime}")
            selected.append({**file, "ref": model_list.ref_of(file), "bits": bits})
        else:
            reason = slot if isinstance(slot, dict) else {}
            print(f"{runtime}: missing from {target_set}: {reason.get('missing', 'no public file')}")
            near = list(reason.get("other_files", []))
            near.extend(f"{model_list.ref_of(f)} ({f['set']}, {bit_label(known[f['sha256']])})"
                        for f in model["files"] if f["runtime"] == runtime and f["set"] is not None)
            for ref in near:
                print(f"  nearest: {ref}")
    for file in selected:
        if "local" in file:
            for other in selected:
                if other is not file and not model_files.same_shape(file["bits"], other["bits"]):
                    raise ValueError(f"{file['ref']} and {other['ref']} have different weight group sizes")
    return selected


def tracked_cells(model, selected):
    """Read the tracked same-bits blocks, matching their annotated file references."""
    header = f"# --- {model['name']} {selected[0]['set']} ---"
    tracked = {}
    for name in ("dashboard-tracked-v1-mac.cells", "dashboard-tracked-onchange-v1-mac.cells"):
        path = ROOT / "matrices" / name
        if not path.is_file():
            continue
        refs = set()
        in_block = False
        for line in path.read_text().splitlines():
            if line.startswith("# --- "):
                in_block = line == header
                refs = set()
            elif in_block and line.startswith("#   "):
                refs.add(line[4:].split(" revision ", 1)[0])
            elif in_block and line.startswith("mac "):
                _, runtime, _, task, *_ = line.split()
                if task in TASKS and any(f["runtime"] == runtime and "local" not in f
                                         and f["ref"] in refs for f in selected):
                    tracked[runtime, task] = line
    return tracked


def make_cells(model, selected, campaign):
    tracked = tracked_cells(model, selected)
    compiled = None
    catalog = {}
    for file in selected:
        runtime = file["runtime"]
        if "local" in file:
            file["repo"] = f"local/{campaign}-{runtime}"
            mid = file["repo"]
        elif all((runtime, task) in tracked for task in TASKS):
            mid = tracked[runtime, TASKS[0]].split()[2]
        else:
            if compiled is None:
                try:
                    compiled = model_list.compiled_ids()
                except FileNotFoundError as exc:
                    raise ValueError("compiled model catalog is missing; cannot resolve "
                                     f"the model ID for {file['ref']}") from exc
            mid = model_list.catalog_id(file, compiled)
        file["model_id"] = mid
        patterns = ["*"]
        if file["file"]:
            patterns = file["parts"] if "local" in file else model_list.shards(file)
        fields = {"id": mid, "displayName": f"{model['name']} ({file['set']})",
                  "hfRepoId": file["repo"], "primaryFile": file["file"],
                  "hfFilePatterns": patterns,
                  "quantization": bit_label(file["bits"]),
                  "onDiskSizeMB": round(file["bytes"] / 1e6)}
        if model.get("params_b"):
            fields["parameterCountB"] = model["params_b"]
        if runtime in ("litert-lm", "llama.cpp") and model.get("thinking") is not None:
            fields["chatTemplateThinking"] = model["thinking"]
        catalog.setdefault(runtime, []).append(fields)
    rows = []
    for task in TASKS:
        for file in selected:
            if (file["runtime"], task) in tracked:
                rows.append(tracked[file["runtime"], task])
                continue
            options = ["runs=4"]
            if file["bytes"] > model_list.HEAVY_BYTES:
                options.append("cooldown=60")
            options.append("context-tokens=2048")
            if "local" in file:
                options.append("local=1")
            rows.append(" ".join(["mac", file["runtime"], file["model_id"], task, *options]))
    cells = "\n".join([model_list.MAC_ANCHOR, *rows]) + "\n"
    return cells, catalog


def locations(campaign, private):
    root = run_mac_matrix.comparison_root(campaign)
    if private:
        return root / "plans", root / "raw", root / "summary"
    # Public records go to results/raw; results/summary is rebuilt from the git index only (CLAUDE.md).
    return root, (ROOT / "results" / "raw").resolve(), root / "summary"


def yardstick():
    """The Mac yardstick the sitting runs: $YS_BIN, else this checkout's own build."""
    default = ROOT / ".build" / "dd-mac" / "Build" / "Products" / "Release" / "yardstick"
    path = Path(os.environ.get("YS_BIN") or default)
    if not path.is_file():
        raise ValueError(f"no yardstick at {path}: build it with scripts/build_yardstick_mac.sh or set YS_BIN")
    return path.resolve()


def queue_command(label, campaign, plan, raw, summary, hold, released=True):
    import dashboard_job  # this machine's queue tool lives outside the repo (BENCH_QUIET_TOOLS / LOCAL_PATHS)
    queue = Path(dashboard_job.quiet_tools_dir() or ".").expanduser() / "band_queue.py"
    lane = os.environ.get("WEEKLY_MAC_QUEUE_LANE", "m4max")
    home = plan / "models/.home"
    hf_home = home / ".cache/huggingface"
    cache = hf_home / "hub"
    body = ["env", *([f"YS_BIN={yardstick()}"] if os.environ.get("YS_BIN") else []),
            f"BENCH_RAW_ROOT={raw}", f"BENCH_EXTRA_CATALOG={plan / 'catalog.json'}",
            f"BENCH_MODELS_DIR={plan / 'models'}", f"HF_HUB_CACHE={cache}",
            f"HF_HOME={hf_home}", f"BENCH_MODEL_HOME={home}",
            "HF_HUB_OFFLINE=1", "ROUNDS=1",
            sys.executable, str(ROOT / "scripts" / "run_mac_matrix.py"), str(plan / "compare.cells"),
            "--campaign", campaign, "--summary-dir", str(summary), "--cleanup-staged"]
    return [sys.executable, str(queue), "add", "--lane", lane, "--kind", "bench",
            "--label", label, "--hold-max", str(hold), "--mem-need", "24",
            # The queue's status board shows this note as the entry's owner; COMPARE_OWNER names the caller.
            "--note", f"{os.environ.get('COMPARE_OWNER') or 'compare.py (owner not named: set COMPARE_OWNER)'}"
                      f": same-bits comparison {label}",
            # The host queue asks every timing which speed work it serves; this one lines up runtimes.
            "--part", f"lineup:same-bits comparison of one model across runtimes ({label})",
            # Arms from the model list are released builds and public files; a --file override is not.
            *(["--released-only", "every arm runs the pinned released engine on a public model-list file"]
              if released else []),
            "--cwd", str(ROOT), "--form", "Model conversion comparison, Mac GPU, prefill 1024, "
            "decode 256, context 2048, 4 runs per arm and task",
            # The queue numbers an entry only with a dry check: the body itself with the runner's --dry-run.
            # band_queue reads a leading `env NAME=VALUE` as the check switch, so the body follows it whole.
            "--dry-check", shlex.join(["env", "COMPARE_DRY_CHECK=1", *body, "--dry-run"]), "--", *body]


def submit_queue(command):
    """The host timing queue prints the new job ID."""
    if sys.platform != "darwin":
        raise ValueError("the Mac queue can only be submitted on macOS; use --dry-run here")
    return subprocess.check_output(command, text=True, cwd=ROOT).strip()


def link_or_copy(source, target):
    """Use the bytes behind snapshot symlinks, with a copy across volumes."""
    try:
        os.link(Path(source).resolve(strict=True), target)
    except OSError:
        return shutil.copy2(source, target)
    return target


def stage_local(file, root):
    path = Path(file["local"])
    dest = root / file["runtime"] / file["repo"].replace("/", "__")
    if path.is_dir():
        shutil.copytree(path, dest, copy_function=link_or_copy)
    else:
        dest.mkdir(parents=True)
        for name in file["parts"]:
            link_or_copy(path.parent / name, dest / name)
    # Verify the staged artifact, since the caller may still be converting it.
    staged = dest / file["file"] if file["file"] else dest
    bits = model_bits.read_model(str(staged))
    if any(bits[k] != file["bits"][k] for k in ("format", "groups", "bpw", "tied_head")):
        raise ValueError(f"{path}: bits changed while staging")
    if answer_check.content_key(staged) != file["sha256"]:
        raise ValueError(f"{path}: content changed while staging")


def hub_cache():
    home = Path(os.environ.get("HF_HOME") or Path.home() / ".cache/huggingface").expanduser()
    return Path(os.environ.get("HF_HUB_CACHE") or home / "hub").expanduser().resolve()


def mlx_types():
    """Read the pinned Swift model factory registries, or the checked-in type list."""
    scripts_root = Path(__file__).resolve().parents[1]
    fallback = json.loads((scripts_root / "models/mlx-swift-types.json").read_text())
    lock = json.loads((scripts_root / "environment.lock.json").read_text())
    revision = lock["arms"]["mlx-swift-lm"]["mac"]["revision"]
    derived = Path(os.environ.get("DD_MAC") or ROOT / ".build/dd-mac")
    for checkout in (ROOT / "ios/BenchmarkApp/Vendored/mlx-swift-lm",
                     ROOT / "ios/BenchmarkApp/.build/checkouts/mlx-swift-lm",
                     derived / "SourcePackages/checkouts/mlx-swift-lm"):
        factories = [checkout / name for name in fallback["sources"]]
        if all(path.is_file() for path in factories):
            if (checkout / ".git").exists():
                head = subprocess.run(["git", "-C", str(checkout), "rev-parse", "HEAD"],
                                      capture_output=True, text=True, check=False)
                if head.returncode != 0 or head.stdout.strip() != revision:
                    continue
            else:
                # Vendored exports can carry the source revision without Git metadata.
                witness = checkout / "REVISION"
                try:
                    vendored_revision = witness.read_text().strip()
                except OSError:
                    continue
                if vendored_revision != revision:
                    continue
            types = set()
            for path in factories:
                source = path.read_text()
                # Match literal model-type keys regardless of the factory expression,
                # including aliases assigned through a dictionary subscript.
                types.update(re.findall(r'"([a-z0-9][\w.-]*)"\s*:', source))
                types.update(re.findall(r'\[\s*"([a-z0-9][\w.-]*)"\s*\]\s*=', source))
            if types:
                if fallback["revision"] == revision:
                    types.update(fallback["model_types"])
                return types
    if fallback["revision"] != revision:
        raise ValueError(f"MLX Swift model type list needs updating for {revision}")
    return set(fallback["model_types"])


def unsupported_mlx(files, args):
    """Check the actual config at the selected revision, before staging or queueing."""
    dropped = []
    for file in files:
        if file["runtime"] != "mlx-swift":
            continue
        directory = Path(file["local"]) if "local" in file else snapshot(file)
        if not verified_source(file, directory):
            # Missing inputs are handled by the completeness preflight. A dry run
            # can still show the prospective cells without downloading anything.
            if args.dry_run:
                print(f"mlx-swift: model type check pending (unverified {directory})")
            continue
        config = json.loads((directory / "config.json").read_text())
        model_type = config.get("model_type") if isinstance(config, dict) else None
        if not isinstance(model_type, str) or model_type not in mlx_types():
            reason = f"unsupported model type: {model_type!r} (pinned mlx-swift-lm)"
            dropped.append({"runtime": file["runtime"], "ref": file["ref"], "reason": reason})
            print(f"Dropped mlx-swift {file['ref']}: {reason}")
    return dropped


def hub_repo(file):
    # The MLX loader opens the catalog ID, while file-based runtimes use hfRepoId.
    repo = file["model_id"] if file["runtime"] == "mlx-swift" else file["repo"]
    return hub_cache() / ("models--" + repo.replace("/", "--"))


def snapshot(file):
    return hub_repo(file) / "snapshots" / file["revision"]


def model_directory(file):
    root = Path(os.environ.get("BENCH_MODELS_DIR") or Path.home() / "Documents/models").expanduser()
    return run_mac_matrix.artifact_directory(root, file)


def present(path):
    return path.is_file() and path.stat().st_size > 0


def mlx_complete(directory):
    """Check the model and tokenizer, including every indexed weight shard."""
    try:
        if not all(present(directory / name) for name in ("config.json", "tokenizer_config.json")):
            return False
        if not (present(directory / "tokenizer.json") or present(directory / "tokenizer.model")
                or all(present(directory / name) for name in ("vocab.json", "merges.txt"))):
            return False
        names = [p.name for p in directory.iterdir()]
        shards = model_bits.mlx_shards(names)
        if not all(present(directory / name) for name in shards):
            return False
        for index in directory.glob("*.safetensors.index.json"):
            weights = json.loads(index.read_text())["weight_map"]
            if not isinstance(weights, dict) or not weights:
                return False
            if any(not isinstance(name, str) or name not in shards for name in weights.values()):
                return False
        return all(present(directory / name) for name in model_bits.MLX_SIDE_FILES if name in names)
    except (OSError, ValueError, KeyError, TypeError):
        return False


def verified_source(file, directory):
    try:
        complete = (all(present(directory / name) for name in model_list.shards(file))
                    if file["file"] else mlx_complete(directory))
        return complete and answer_check.content_key(directory / file["file"]) == file["sha256"]
    except (OSError, ValueError):
        return False


def published_source(file):
    cached = snapshot(file)
    if file["runtime"] == "mlx-swift":
        # The comparison home supplies its own main ref for this detached revision.
        return cached if verified_source(file, cached) else None
    return next((directory for directory in (model_directory(file), cached)
                 if verified_source(file, directory)), None)


def stage_published(file, root):
    """Stage verified local inputs only; no Hub requests in the queue path."""
    source = Path(file["source_directory"]) if "source_directory" in file else published_source(file)
    if source is None or not verified_source(file, source):
        raise ValueError(f"{file['ref']}: local model missing or incomplete; run compare --fetch")
    dest = run_mac_matrix.artifact_directory(root, file)
    if file["file"]:
        dest.mkdir(parents=True)
        for name in model_list.shards(file):
            target = dest / name
            target.parent.mkdir(parents=True, exist_ok=True)
            link_or_copy(source / name, target)
    else:
        shutil.copytree(source, dest, copy_function=link_or_copy)


def fetch_published(file):
    """Populate a revision-addressed snapshot without changing ordinary model selection."""
    dest = snapshot(file)
    if not verified_source(file, dest):
        # Reuse a complete ordinary MLX directory if the repo cache was lost.
        local = model_directory(file)
        if not file["file"] and verified_source(file, local):
            dest.mkdir(parents=True, exist_ok=True)
            names = model_bits.mlx_shards([p.name for p in local.iterdir()])
            names += [name for name in model_bits.MLX_SIDE_FILES if present(local / name)]
            for name in names:
                # Replace a dangling snapshot link without writing through it into blobs/.
                with (local / name).open("rb") as source, atomic_write(dest / name, "wb") as target:
                    shutil.copyfileobj(source, target)
        else:
            revision, available = model_bits.hub_files(file["repo"], file["revision"])
            if revision != file["revision"]:
                raise ValueError(f"{file['ref']}: selected revision changed")
            names = (model_list.shards(file) if file["file"] else
                     model_bits.mlx_shards(available) + [n for n in model_bits.MLX_SIDE_FILES if n in available])
            # Inspect the metadata so partial downloads are replaced, not trusted.
            missing = []
            for name in names:
                path = dest / name
                size = available[name]["size"]
                digest = available[name].get("sha256")
                if (not present(path) or (size is not None and path.stat().st_size != size)
                        or (digest and answer_check.sha256(path) != digest)):
                    missing.append(name)
            # If every size matches but the content key differs, refresh the files.
            for name in missing or names:
                path = dest / name
                path.parent.mkdir(parents=True, exist_ok=True)
                url = f"{model_bits.HUB}/{file['repo']}/resolve/{revision}/{quote(name)}"
                with model_bits.open_hub(url) as source, atomic_write(path, "wb") as target:
                    shutil.copyfileobj(source, target)
                    size = available[name]["size"]
                    if size is not None and target.tell() != size:
                        raise ValueError(f"{file['ref']}: incomplete download of {name}")
    if not verified_source(file, dest):
        raise ValueError(f"{file['ref']}: fetched model is incomplete or does not match selected content")


def anchor_file(selected):
    """Resolve the same anchor that make_cells adds to every sitting."""
    _, runtime, repo, *_ = model_list.MAC_ANCHOR.split()
    if any(f["runtime"] == runtime and f["model_id"] == repo for f in selected):
        return None
    anchor = next((f for model in model_list.load()["models"] for f in model["files"]
                   if f["runtime"] == runtime and f["repo"] == repo and not f["file"]), None)
    if anchor is None:
        raise ValueError(f"the model list has no pinned session anchor {repo}")
    return {**anchor, "model_id": repo, "ref": model_list.ref_of(anchor)}


def missing_models(files, anchor):
    required = files + ([anchor] if anchor else [])
    return [file for file in required if "local" not in file and published_source(file) is None]


def fetch_command(args):
    command = [sys.executable, str(ROOT / "scripts/compare.py"), args.model,
               "--set", args.set, "--device", args.device, "--fetch"]
    if args.private:
        command.append("--private")
    for override in args.file:
        command.extend(["--file", override])
    return shlex.join(command)


def stage_models(root, files):
    """Publish the complete, verified staging directory in one rename."""
    if root.exists() or root.is_symlink():
        raise FileExistsError(root)
    with tempfile.TemporaryDirectory(prefix=f".{root.name}-", dir=root.parent) as temp:
        staged_root = Path(temp)
        populate_models(staged_root, files)
        staged_root.rename(root)
    for file in files:
        file["capture_sha256"] = file["sha256"]


def populate_models(root, files):
    """Populate only campaign-owned models, including the CLI's default home layouts."""
    for file in files:
        if "local" in file:
            stage_local(file, root)
        else:
            stage_published(file, root)
        staged = run_mac_matrix.artifact_path(root, file)
        digest = answer_check.content_key(staged)
        if digest != file["sha256"]:
            raise ValueError(f"{file['ref']}: staged artifact does not match selected content")

    # The binary's Foundation Documents lookup and HubClient's default cache
    # lookup both derive from its home directory. Only the child process gets
    # this home; the Python runner keeps the real home and raw/summary paths.
    home = root / ".home"
    cache = home / ".cache/huggingface/hub"
    for file in files:
        if file["runtime"] != "mlx-swift":
            continue
        repo = cache / ("models--" + file["model_id"].replace("/", "--"))
        revision = run_mac_matrix.mlx_capture_revision(file)
        (repo / "refs").mkdir(parents=True)
        (repo / "refs/main").write_text(revision)
        (repo / "snapshots").mkdir()
        snapshot = repo / "snapshots" / revision
        snapshot.symlink_to(os.path.relpath(run_mac_matrix.artifact_path(root, file), snapshot.parent),
                            target_is_directory=True)
    make_model_home(home, root, cache)


def make_model_home(home, models, cache):
    documents = home / "Documents"
    documents.mkdir(parents=True)
    (documents / "models").symlink_to(os.path.relpath(models, documents), target_is_directory=True)
    for parent in (home / ".cache/huggingface", home / "Library/Caches/huggingface"):
        parent.mkdir(parents=True, exist_ok=True)
        hub = parent / "hub"
        if hub != cache:
            hub.symlink_to(os.path.relpath(cache, hub.parent), target_is_directory=True)
    # Keep existing runtime caches available through both home-relative cache
    # layouts. Hugging Face is the exception: it must see only pinned inputs.
    real_home = Path.home()
    real_xdg = Path(os.environ.get("XDG_CACHE_HOME") or real_home / ".cache").expanduser().absolute()
    for source, target in ((real_xdg, home / ".cache"),
                           (real_home / "Library/Caches", home / "Library/Caches")):
        if source.is_dir():
            for entry in source.iterdir():
                if entry.name.casefold() not in ("huggingface", "edge-llm-bench"):
                    (target / entry.name).symlink_to(entry, target_is_directory=entry.is_dir())
    logs = real_home / "Library/Logs"
    if logs.is_dir():
        (home / "Library/Logs").symlink_to(logs.resolve(), target_is_directory=True)


def write_plan(plan, raw, campaign, cells, catalog, model, selected, target_set, private, dropped=()):
    root = run_mac_matrix.comparison_root(campaign)
    root.mkdir(mode=0o700, parents=True, exist_ok=False)
    if private:
        plan.mkdir(mode=0o700)
        raw.mkdir(mode=0o700)
    (root / "summary").mkdir(mode=0o700)
    (plan / "compare.cells").write_text(cells)
    (plan / "catalog.json").write_text(json.dumps(catalog, indent=2) + "\n")
    anchor = anchor_file(selected)
    files = selected + ([anchor] if anchor else [])
    for file in files:
        if "local" not in file:
            source = published_source(file)
            if source is None:
                raise ValueError(f"{file['ref']}: local model missing or incomplete; run compare --fetch")
            file["source_directory"] = str(source.resolve())
    stage_models(plan / "models", files)
    campaign_dir = raw / campaign
    campaign_dir.mkdir(mode=0o700, parents=True, exist_ok=False)
    manifest = {"base": model["base"], "set": target_set, "thinking": model.get("thinking"), "files": selected,
                "catalog_sha256": answer_check.sha256(plan / "catalog.json"), "anchor": anchor, "dropped": dropped}
    manifest["requested_cells"] = run_mac_matrix.validate_capture_manifest(manifest, [plan / "compare.cells"])
    (campaign_dir / "compare.json").write_text(json.dumps(manifest, indent=2) + "\n")


def prepare(args):
    if args.device == "linux-cpu":
        raise ValueError("linux-cpu is not supported by the bench's runners today")
    data, model, known = resolve_model(args.model)
    device = data["devices"].get(args.device)
    if not device or device["platform"] != "mac":
        raise ValueError(f"{args.device}: comparison queue currently supports Mac devices only")
    files = select_files(model, known, args.set, overrides(args.file, args.set), device["platform"])
    for file in files:
        print(f"{file['runtime']}: {file['ref']} ({file['set']}; {bit_label(file['bits'])})")
    if len(files) < 2:
        raise ValueError(f"{args.set}: at least two runtime files are needed for a comparison")
    slug = re.sub(r"[^a-z0-9.]+", "-", model["id"].lower()).strip("-.")
    label = f"compare-{slug}-{args.set}"
    campaign = f"{datetime.date.today()}-{label}-{uuid.uuid4().hex[:8]}-mac"
    plan, raw, summary = locations(campaign, args.private)
    cells, catalog = make_cells(model, files, campaign)
    if args.fetch:
        anchor = anchor_file(files)
        for file in missing_models(files, anchor):
            print(f"Fetching {file['ref']}")
            fetch_published(file)
    dropped = unsupported_mlx(files, args)
    if dropped:
        files = [file for file in files if file["runtime"] != "mlx-swift"]
        if len(files) < 2:
            raise ValueError(f"{args.set}: at least two supported runtime files are needed for a comparison")
        cells, catalog = make_cells(model, files, campaign)
    print(f"Thinking: {model.get('thinking') if model.get('thinking') is not None else 'model default'}")
    print(f"Records: {raw / campaign}\nSummary: {summary}")
    print(f"Cells ({plan / 'compare.cells'}):\n{cells}", end="")
    if not args.dry_run:
        anchor = anchor_file(files)
        missing = missing_models(files, anchor)
        if args.fetch:
            if missing:
                raise ValueError("model inputs remain incomplete after fetching")
            print("All model inputs are local.")
            return
        if missing:
            names = "\n".join(f"  {file['runtime']} {file['model_id']} ({file['ref']})" for file in missing)
            raise ValueError(f"missing or incomplete model inputs:\n{names}\nRun {fetch_command(args)} before queueing.")
    command = queue_command(label, campaign, plan, raw, summary, hold_seconds(cells),
                            released=not any(file.get("local") for file in files))
    print(f"Queue: {shlex.join(command)}")
    if args.dry_run:
        return
    if args.device in model.get("skip", {}) or any(f["bytes"] > device["max_file_bytes"] for f in files):
        raise ValueError(f"{args.device}: {model_list.holds(data, model, args.device, files)}")
    yardstick()  # refuse before queueing, not seconds into the sitting
    write_plan(plan, raw, campaign, cells, catalog, model, files, args.set, args.private, dropped)
    print(f"Queue ID: {submit_queue(command)}")


def number(value):
    return "—" if value is None else f"{value:.2f}"


def record_set(record):
    """Read an explicit set or per-group widths, never infer a set from a file name."""
    model = record.get("model", {})
    bits = model.get("bits")
    if isinstance(bits, dict):
        groups = bits.get("groups", bits)
        if not isinstance(groups, dict):
            return None
        widths = {g: {"width": str(v.get("width") if isinstance(v, dict) else v)}
                  for g, v in groups.items()}
        return model_files.set_of({"groups": widths})
    label = bits if isinstance(bits, str) else model.get("quantization")
    # The comparison catalog itself stamps this group-width label on its records.
    if isinstance(label, str):
        if label in model_files.SETS:
            return label
        widths = re.fullmatch(r"body (\d+), head (\d+), embedding (\d+)(?:, ple (\d+))?; .+ bits/weight", label)
        if widths:
            return model_files.set_of({"groups": {g: {"width": w} for g, w in zip(
                ("body", "head", "embedding", "ple"), widths.groups()) if w is not None}})
    return None


def recipe_key(record, manifest):
    """The prompt and decoding settings that are not in device-runs.csv.

    Mac records omit thinking and chatTemplate on arms using their normal
    templates. The llama.cpp arm stamps template-default and jinja explicitly
    (fairness-rules.md, same-budget). Native benchmarks have no parameters.
    """
    conditions = record.get("conditions") or {}
    thinking = conditions.get("thinking")
    if thinking in (None, "template-default"):
        thinking = record["model"].get("chatTemplateThinking", manifest.get("thinking"))
    template = conditions.get("chatTemplate") or "jinja"
    parameters = tuple(sorted((record.get("parameters") or {}).items()))
    return parameters, thinking, template, conditions.get("sampler")


def comparison_rows(directory, manifest, hashes):
    """Records that can be attributed to a selected comparison arm."""
    files = {(f["runtime"], f["model_id"]): f for f in manifest["files"]}
    target_set = manifest.get("set")
    if target_set not in model_files.SETS:
        raise ValueError(f"{directory}: comparison manifest has no valid set")
    screens = {}
    raw_dirs = [str(directory.parent)]
    for source, record, _ in run_mac_matrix.campaign_records(directory):
        if (record.get("conditions") or {}).get("chatTemplate") == "bare":
            continue
        row = build_summary.device_row(source, record, screens, raw_dirs=raw_dirs)
        if row is None or row["task"] not in TASKS or not row["model_id"]:
            continue
        # A run the runner's thermal gate calls HOT is not paired (cell_gate.py; empty states pass there too).
        if row["thermal_initial"] not in set(cell_gate.OK_THERMAL.split(",")) | {"", None}:
            continue
        identity = (row["runtime"], row["model_id"])
        if identity not in files:
            continue
        observed_set = record_set(record)
        file = files[identity]
        expected_hash = file.get("capture_sha256")
        if (not expected_hash or expected_hash != file.get("sha256")
                or hashes.get(record.get("id")) != expected_hash):
            continue
        if not run_mac_matrix.matches_artifact(record, file):
            continue
        if row["task"].startswith(render_leaderboard.LONG_CONTEXT_TASK_PREFIX) and not row["text_check"]:
            continue
        if (model_files.set_of(file["bits"]) != target_set
                or (observed_set is not None and observed_set != target_set)
                or (record.get("model", {}).get("bits") is not None and observed_set is None)):
            continue
        yield row, record


def require_measured_cells(manifest, rows):
    """Require a usable warm run with both timing rates in every requested cell."""
    # Older plans requested both standard tasks for each selected arm.
    requested = manifest.get("requested_cells")
    if requested is None:
        requested = [(f["runtime"], f["model_id"], task) for f in manifest["files"] for task in TASKS]
    requested = {tuple(cell) for cell in requested}
    measured = set()
    for row, _ in rows:
        text_check = row["text_check"] or ""
        if (row["cold_run"] is not False or row["first_ever"] or text_check.startswith("FAIL")
                or (row["task"].startswith(("short-chat", "long-context-")) and not text_check.startswith("PASS"))
                or row["backend_registered"] == "false"
                or (row["cpu_capped"] == "true" and not render_leaderboard.shallow_cap(build_summary.as_csv_row(row)))):
            continue
        if all(not isinstance(row[key], bool) and valid_time(row[key]) and row[key] > 0
               for key in ("prefill_tps", "decode_tps")):
            measured.add((row["runtime"], row["model_id"], row["task"]))
    missing = sorted(requested - measured)
    if missing:
        raise ValueError("incomplete comparison cells: " + ", ".join(" ".join(cell) for cell in missing))


def report_campaign(directory):
    manifest_path = directory / "compare.json"
    if not directory.is_dir() or not manifest_path.is_file():
        raise ValueError(f"{directory}: expected a single campaign directory containing compare.json (raw/<campaign>)")
    manifest = json.loads(manifest_path.read_text())
    if not isinstance(manifest, dict):
        raise ValueError(f"{manifest_path}: invalid comparison manifest")
    files = {(f["runtime"], f["model_id"]): f for f in manifest["files"]}
    target_set = manifest.get("set")
    records = list(comparison_rows(directory, manifest, run_mac_matrix.captured_hashes(directory)))
    groups = defaultdict(lambda: defaultdict(list))
    for row, record in records:
        identity = row["runtime"], row["model_id"]
        group = (row["campaign"], row["platform"], row["device"], row["task"],
                 row["context_tokens"], row["prompt_version"], manifest["base"], target_set,
                 recipe_key(record, manifest))
        groups[group][(*identity, row["model_file"])].append(build_summary.as_csv_row(row))
    for (campaign, platform, device, task, context, prompt, base, set_name, _), arms in sorted(
            groups.items(), key=lambda x: str(x[0])):
        print(f"\n{base} {set_name} | {platform} {device} | {task} | ctx={context} | "
              f"prompt={prompt or 'default'} | {campaign}")
        print("| Runtime | Warm prefill tok/s | Warm decode tok/s | Warm n | Decode spread % | Text check | File | Bits |")
        print("|---|---:|---:|---:|---:|---|---|---|")
        results = []
        for identity, rows in sorted(arms.items(), key=lambda x: str(x[0])):
            # Every aggregate, including the text-check counts, comes from arm_row.
            arm = render_leaderboard.arm_row(rows)
            runtime, mid, recorded_file = identity
            file = files[runtime, mid]
            bits = bit_label(file["bits"])
            ref = file["ref"]
            text = (f"{arm['text_fail_n']} fail / {arm['text_checked_n']} checked"
                    if arm["text_checked_n"] else "unchecked")
            if arm["text_fail_flags"]:
                text += f" ({arm['text_fail_flags']})"
            prefill = arm["prefill"] if arm["prefill_regime"] == "warm" else None
            print(f"| {runtime} | {number(prefill)} | {number(arm['warm'])} | {arm['warm_n']} | "
                  f"{number(arm['spread']) if arm['warm_n'] else '—'} | {text} | {ref} | {bits} |")
            results.append((runtime, ref, prefill, arm["warm"]))
        for runtime, ref, prefill, decode in results:
            if runtime != "litert-lm":
                continue
            for other, other_ref, p, d in results:
                if other == runtime:
                    continue
                print(f"LiteRT-LM / {other} ({ref} / {other_ref}): "
                      f"prefill {number(prefill / p if prefill is not None and p else None)}x, "
                      f"decode {number(decode / d if decode is not None and d else None)}x")
    require_measured_cells(manifest, records)
    return bool(groups)


def report(path, private):
    if private:
        root = Path.home().resolve() / ".cache/edge-llm-bench/compare"
        paths = []
        if root.is_dir():
            for campaign in sorted(root.iterdir()):
                directory = campaign / "raw" / campaign.name
                if (directory / "compare.json").is_file():
                    paths.append(directory)
    else:
        paths = [path.expanduser().resolve()]
    measured = False
    failures = []
    for directory in paths:
        try:
            measured |= report_campaign(directory)
        except ValueError as exc:
            failures.append(f"{directory.name}: {exc}")
    if failures:
        raise ValueError("\n".join(failures))
    if not measured:
        raise ValueError("no comparison records found")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", nargs="?", help="ORG/NAME")
    parser.add_argument("--set", choices=list(model_files.SETS), default="w8")
    parser.add_argument("--device", default="m4max")
    parser.add_argument("--file", action="append", default=[], metavar="RUNTIME=PATH")
    parser.add_argument("--private", action="store_true", help="keep the sitting in the private comparison cache")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--fetch", action="store_true",
                      help="download missing model inputs to local storage, without queueing a sitting")
    parser.add_argument("--report", nargs="?", const="", metavar="CAMPAIGN_DIR")
    args = parser.parse_args(argv)
    try:
        if args.report is not None:
            if args.model or args.file or args.dry_run or args.fetch or bool(args.report) == bool(args.private):
                parser.error("--report needs one campaign directory containing compare.json or --private")
            report(Path(args.report) if args.report else None, args.private)
        else:
            if not args.model:
                parser.error("ORG/NAME is required")
            prepare(args)
    except (ValueError, OSError, KeyError, subprocess.CalledProcessError) as exc:
        print(f"compare: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())

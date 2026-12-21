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
import subprocess
import sys
import uuid
from urllib.parse import quote

import answer_check
import build_summary
import model_bits
import model_files
import model_list
import render_leaderboard
import run_mac_matrix

ROOT = model_list.ROOT
TASKS = model_list.TASKS["mac"]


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


def select_files(model, known, target_set, local):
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
            file = model_list.pick(model, target_set, runtime)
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
    # Use the model-list row estimate, including cooldown and anchor overhead.
    estimates = model_list.k_rung_groups(model, rows)
    seconds = sum(n if n is not None else 60 * max(10, math.ceil(model.get("params_b") or 10))
                  + model_list.K_RUNG_OVERHEAD_SECONDS + 60 for _, n in estimates)
    hold = math.ceil(seconds * 1.25)
    cells = "\n".join([model_list.MAC_ANCHOR, *rows]) + "\n"
    return cells, catalog, hold


def locations(campaign, private):
    root = run_mac_matrix.comparison_root(campaign)
    if private:
        return root / "plans", root / "raw", root / "summary"
    return root, (ROOT / "results" / "raw").resolve(), (ROOT / "results" / "summary").resolve()


def yardstick():
    """The Mac yardstick the sitting runs: $YS_BIN, else this checkout's own build."""
    default = ROOT / ".build" / "dd-mac" / "Build" / "Products" / "Release" / "yardstick"
    path = Path(os.environ.get("YS_BIN") or default)
    if not path.is_file():
        raise ValueError(f"no yardstick at {path}: build it with scripts/build_yardstick_mac.sh or set YS_BIN")
    return path.resolve()


def queue_command(label, campaign, plan, raw, summary, hold, released=True):
    import dashboard_job  # this machine's queue tool lives outside the repo (BENCH_QUIET_TOOLS / LOCAL_PATHS)
    queue = Path(dashboard_job.quiet_tools_dir() or ".") / "band_queue.py"
    lane = os.environ.get("WEEKLY_MAC_QUEUE_LANE", "m4max")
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
            "decode 256, context 2048, 4 runs per arm and task", "--",
            "env", *([f"YS_BIN={yardstick()}"] if os.environ.get("YS_BIN") else []),
            f"BENCH_RAW_ROOT={raw}", f"BENCH_EXTRA_CATALOG={plan / 'catalog.json'}",
            f"BENCH_MODELS_DIR={plan / 'models'}", "ROUNDS=1",
            sys.executable, str(ROOT / "scripts" / "run_mac_matrix.py"), str(plan / "compare.cells"),
            "--campaign", campaign, "--summary-dir", str(summary)]


def submit_queue(command):
    """The host timing queue prints the new job ID."""
    if sys.platform != "darwin":
        raise ValueError("the Mac queue can only be submitted on macOS; use --dry-run here")
    return subprocess.check_output(command, text=True, cwd=ROOT).strip()


def stage_local(file, root):
    path = Path(file["local"])
    dest = root / file["runtime"] / file["repo"].replace("/", "__")
    if path.is_dir():
        shutil.copytree(path, dest)
    else:
        dest.mkdir(parents=True)
        for name in file["parts"]:
            shutil.copy2(path.parent / name, dest / name)
    # Verify the staged artifact, since the caller may still be converting it.
    staged = dest / file["file"] if file["file"] else dest
    bits = model_bits.read_model(str(staged))
    if any(bits[k] != file["bits"][k] for k in ("format", "groups", "bpw", "tied_head")):
        raise ValueError(f"{path}: bits changed while staging")
    if answer_check.content_key(staged) != file["sha256"]:
        raise ValueError(f"{path}: content changed while staging")


def stage_published(file, root):
    """Use a verified local copy or download the selected immutable Hub revision."""
    dest = run_mac_matrix.artifact_directory(root, file)
    folder = dest.relative_to(root)
    hub = Path(os.environ.get("HF_HUB_CACHE") or
               Path(os.environ.get("HF_HOME", Path.home() / ".cache/huggingface")) / "hub").expanduser()
    candidates = [Path(os.environ.get("BENCH_MODELS_DIR", Path.home() / "Documents/models")).expanduser() / folder,
                  hub / ("models--" + file["repo"].replace("/", "--")) / "snapshots" / file["revision"]]
    for candidate in candidates:
        path = candidate / file["file"] if file["file"] else candidate
        if not path.exists():
            continue
        try:
            digest = answer_check.content_key(path)
        except (OSError, ValueError):
            continue  # An incomplete local cache may still have a complete pinned Hub snapshot.
        if digest != file["sha256"]:
            continue
        if file["file"]:
            dest.mkdir(parents=True)
            for name in model_list.shards(file):
                target = dest / name
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(candidate / name, target)
        else:
            shutil.copytree(candidate, dest)
        return
    revision, available = model_bits.hub_files(file["repo"], file["revision"])
    if revision != file["revision"]:
        raise ValueError(f"{file['ref']}: selected revision changed")
    names = (model_list.shards(file) if file["file"] else
             model_bits.mlx_shards(available) + [n for n in model_bits.MLX_SIDE_FILES if n in available])
    dest.mkdir(parents=True)
    for name in names:
        url = f"{model_bits.HUB}/{file['repo']}/resolve/{revision}/{quote(name)}"
        path = dest / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with model_bits.open_hub(url) as source, path.open("wb") as target:
            shutil.copyfileobj(source, target)


def stage_anchor(root, selected):
    """The Mac loader requires the ordinary anchor in the sitting's staged model directory too."""
    _, runtime, repo, *_ = model_list.MAC_ANCHOR.split()
    if any(f["runtime"] == runtime and f["model_id"] == repo for f in selected):
        return None
    anchor = next((f for model in model_list.load()["models"] for f in model["files"]
                   if f["runtime"] == runtime and f["repo"] == repo and not f["file"]), None)
    if anchor is None:
        raise ValueError(f"the model list has no pinned session anchor {repo}")
    anchor = {**anchor, "model_id": repo, "ref": model_list.ref_of(anchor)}
    stage_published(anchor, root)
    digest = answer_check.content_key(run_mac_matrix.artifact_path(root, anchor))
    if digest != anchor["sha256"]:
        raise ValueError(f"{repo}: staged anchor does not match selected content")
    anchor["capture_sha256"] = digest
    return anchor


def write_plan(plan, raw, campaign, cells, catalog, model, selected, target_set, private):
    root = run_mac_matrix.comparison_root(campaign)
    root.mkdir(mode=0o700, parents=True, exist_ok=False)
    if private:
        plan.mkdir(mode=0o700)
        raw.mkdir(mode=0o700)
        (root / "summary").mkdir(mode=0o700)
    (plan / "compare.cells").write_text(cells)
    (plan / "catalog.json").write_text(json.dumps(catalog, indent=2) + "\n")
    (plan / "models").mkdir()
    for file in selected:
        if "local" in file:
            stage_local(file, plan / "models")
        else:
            stage_published(file, plan / "models")
        staged = run_mac_matrix.artifact_path(plan / "models", file)
        digest = answer_check.content_key(staged)
        if digest != file["sha256"]:
            raise ValueError(f"{file['ref']}: staged artifact does not match selected content")
        file["capture_sha256"] = digest
    anchor = stage_anchor(plan / "models", selected)
    campaign_dir = raw / campaign
    campaign_dir.mkdir(mode=0o700, parents=True, exist_ok=False)
    (campaign_dir / "compare.json").write_text(json.dumps(
        {"base": model["base"], "set": target_set, "thinking": model.get("thinking"), "files": selected,
         "catalog_sha256": answer_check.sha256(plan / "catalog.json"), "anchor": anchor},
        indent=2) + "\n")


def prepare(args):
    if args.device == "linux-cpu":
        raise ValueError("linux-cpu is not supported by the bench's runners today")
    data, model, known = resolve_model(args.model)
    device = data["devices"].get(args.device)
    if not device or device["platform"] != "mac":
        raise ValueError(f"{args.device}: comparison queue currently supports Mac devices only")
    files = select_files(model, known, args.set, overrides(args.file, args.set))
    for file in files:
        print(f"{file['runtime']}: {file['ref']} ({file['set']}; {bit_label(file['bits'])})")
    if len(files) < 2:
        raise ValueError(f"{args.set}: at least two runtime files are needed for a comparison")
    slug = re.sub(r"[^a-z0-9.]+", "-", model["id"].lower()).strip("-.")
    label = f"compare-{slug}-{args.set}"
    campaign = f"{datetime.date.today()}-{label}-{uuid.uuid4().hex[:8]}-mac"
    plan, raw, summary = locations(campaign, args.private)
    cells, catalog, hold = make_cells(model, files, campaign)
    print(f"Thinking: {model.get('thinking') if model.get('thinking') is not None else 'model default'}")
    print(f"Records: {raw / campaign}\nSummary: {summary}")
    print(f"Cells ({plan / 'compare.cells'}):\n{cells}", end="")
    command = queue_command(label, campaign, plan, raw, summary, hold,
                            released=not any(file.get("local") for file in files))
    print(f"Queue: {shlex.join(command)}")
    if args.dry_run:
        return
    if args.device in model.get("skip", {}) or any(f["bytes"] > device["max_file_bytes"] for f in files):
        raise ValueError(f"{args.device}: {model_list.holds(data, model, args.device, files)}")
    yardstick()  # refuse before queueing, not seconds into the sitting
    write_plan(plan, raw, campaign, cells, catalog, model, files, args.set, args.private)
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


def report_campaign(directory):
    manifest_path = directory / "compare.json"
    if not directory.is_dir() or not manifest_path.is_file():
        raise ValueError(f"{directory}: expected a single campaign directory containing compare.json (raw/<campaign>)")
    manifest = json.loads(manifest_path.read_text())
    if not isinstance(manifest, dict):
        raise ValueError(f"{manifest_path}: invalid comparison manifest")
    files = {(f["runtime"], f["model_id"]): f for f in manifest["files"]}
    target_set = manifest.get("set")
    if target_set not in model_files.SETS:
        raise ValueError(f"{directory}: comparison manifest has no valid set")
    groups = defaultdict(lambda: defaultdict(list))
    screens = {}
    raw_dirs = [str(directory.parent)]
    hashes = run_mac_matrix.captured_hashes(directory)
    for source, record, _ in run_mac_matrix.campaign_records(directory):
        if (record.get("conditions") or {}).get("chatTemplate") == "bare":
            continue
        row = build_summary.device_row(source, record, screens, raw_dirs=raw_dirs)
        if row is None or row["task"] not in TASKS or not row["model_id"]:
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
    for directory in paths:
        measured |= report_campaign(directory)
    if not measured:
        raise ValueError("no comparison records found")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", nargs="?", help="ORG/NAME")
    parser.add_argument("--set", choices=list(model_files.SETS), default="w8")
    parser.add_argument("--device", default="m4max")
    parser.add_argument("--file", action="append", default=[], metavar="RUNTIME=PATH")
    parser.add_argument("--private", action="store_true", help="keep the sitting in the private comparison cache")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--report", nargs="?", const="", metavar="CAMPAIGN_DIR")
    args = parser.parse_args(argv)
    try:
        if args.report is not None:
            if args.model or args.file or args.dry_run or bool(args.report) == bool(args.private):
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

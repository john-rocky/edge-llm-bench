#!/usr/bin/env python3
"""Compare a model's same-bits files in one Mac matrix sitting."""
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

import answer_check
import build_summary
import model_bits
import model_files
import model_list
import render_leaderboard
from bench_common import logical_model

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


def outside_repo(path):
    path = path.expanduser().resolve()

    def overlaps(other):
        return path.is_relative_to(other) or other.is_relative_to(path)

    if overlaps(ROOT.resolve()):
        raise ValueError("--private must be outside the repository")
    # Follow directory aliases transitively, visiting each resolved directory once.
    pending = [ROOT / "results"]
    seen = set()
    while pending:
        entry = pending.pop()
        try:
            resolved = entry.resolve()
        except RuntimeError as exc:
            raise ValueError(f"cannot resolve public results path {entry}") from exc
        if overlaps(resolved):
            raise ValueError("--private must be outside the repository's public results")
        if resolved not in seen and resolved.is_dir():
            seen.add(resolved)
            pending.extend(resolved.iterdir())
    return path


def locations(campaign, private):
    if private is not None:
        private = outside_repo(private)
        raw = outside_repo(private / "raw")
        summary = outside_repo(private / "summary" / campaign)
        plan = outside_repo(private / "plans" / campaign)
        if not all(path.is_relative_to(private) for path in (raw, summary, plan)):
            raise ValueError("private paths must stay inside the requested directory")
    else:
        raw = ROOT / "results" / "raw"
        summary = ROOT / "results" / "summary"
        plan = Path.home() / ".cache" / "edge-llm-bench" / "compare" / campaign
    return plan, raw, summary


def queue_command(label, campaign, plan, raw, summary, hold):
    import dashboard_job  # this machine's queue tool lives outside the repo (BENCH_QUIET_TOOLS / LOCAL_PATHS)
    queue = Path(dashboard_job.quiet_tools_dir() or ".") / "band_queue.py"
    lane = os.environ.get("WEEKLY_MAC_QUEUE_LANE", "m4max")
    return [sys.executable, str(queue), "add", "--lane", lane, "--kind", "bench",
            "--label", label, "--hold-max", str(hold), "--mem-need", "24",
            "--cwd", str(ROOT), "--form", "Model conversion comparison, Mac GPU, prefill 1024, "
            "decode 256, context 2048, 4 runs per arm and task", "--",
            "env", f"BENCH_RAW_ROOT={raw}", f"BENCH_EXTRA_CATALOG={plan / 'catalog.json'}",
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


def write_plan(plan, raw, campaign, cells, catalog, model, selected, target_set, private):
    plan.mkdir(parents=True, exist_ok=False)
    (plan / "compare.cells").write_text(cells)
    (plan / "catalog.json").write_text(json.dumps(catalog, indent=2) + "\n")
    (plan / "models").mkdir()
    for file in selected:
        if "local" in file:
            stage_local(file, plan / "models")
    campaign_dir = raw / campaign
    if private is not None:
        outside_repo(campaign_dir)
    campaign_dir.mkdir(parents=True, exist_ok=False)
    (campaign_dir / "compare.json").write_text(json.dumps(
        {"base": model["base"], "set": target_set, "thinking": model.get("thinking"), "files": selected},
        indent=2) + "\n")


def prepare(args):
    if args.device == "linux-cpu":
        raise ValueError("linux-cpu is not supported by the bench's runners today")
    if args.private is not None:
        outside_repo(args.private)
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
    command = queue_command(label, campaign, plan, raw, summary, hold)
    print(f"Queue: {shlex.join(command)}")
    if args.dry_run:
        return
    if args.device in model.get("skip", {}) or any(f["bytes"] > device["max_file_bytes"] for f in files):
        raise ValueError(f"{args.device}: {model_list.holds(data, model, args.device, files)}")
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


def content_hash(model):
    hashes = [model[key] for key in ("sha256", "contentHash", "content_hash") if model.get(key)]
    if hashes and isinstance(hashes[0], str) and all(value == hashes[0] for value in hashes):
        return hashes[0]
    return None


def report_campaign(directory):
    manifest_path = directory / "compare.json"
    manifest = json.loads(manifest_path.read_text()) if manifest_path.is_file() else {}
    files = {(f["runtime"], f["model_id"]): f for f in manifest.get("files", [])}
    target_set = manifest.get("set")
    if manifest and target_set not in model_files.SETS:
        raise ValueError(f"{directory}: comparison manifest has no valid set")
    groups = defaultdict(lambda: defaultdict(list))
    screens = {}
    raw_dirs = [str(directory.parent)]
    tracked = model_list.load()["models"] if not manifest and model_list.LIST.exists() else []
    for source, record in build_summary.iter_device_records(raw_dirs=[str(directory)]):
        row = build_summary.device_row(source, record, screens, raw_dirs=raw_dirs)
        if row is None or row["task"] not in TASKS or not row["model_id"]:
            continue
        identity = (row["runtime"], row["model_id"])
        if manifest and identity not in files:
            continue
        observed_set = record_set(record)
        if manifest:
            file = files[identity]
            expected_hash = content_hash(file)
            if not expected_hash or content_hash(record.get("model", {})) != expected_hash:
                continue
            recorded_file = row["model_file"]
            if recorded_file and file["file"] and recorded_file != Path(file["file"]).name:
                continue
            if (model_files.set_of(file["bits"]) != target_set
                    or (observed_set is not None and observed_set != target_set)
                    or (record.get("model", {}).get("bits") is not None and observed_set is None)):
                continue
            set_name = target_set
        else:
            if observed_set is None:
                raise ValueError(f"{directory}: no comparison manifest or recorded same-bits set for {identity}")
            set_name = observed_set
        base = manifest.get("base")
        if not base:
            candidates = [m["base"] for m in tracked if m["base"] == row["model_id"]
                          or model_list.covers(m, row["model_id"])]
            base = candidates[0] if len(candidates) == 1 else logical_model(row["model_id"])
        group = (row["campaign"], row["platform"], row["device"], row["task"],
                 row["context_tokens"], row["prompt_version"], base, set_name)
        groups[group][(*identity, row["model_file"])].append(build_summary.as_csv_row(row))
    for (campaign, platform, device, task, context, prompt, base, set_name), arms in sorted(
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
            file = files.get((runtime, mid))
            bits = bit_label(file["bits"]) if file else set_name
            ref = file["ref"] if file else arm["model_file"] or mid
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
        root = outside_repo(private)
        # Private comparison root can hold several independent sittings.
        raw = root / "raw"
        paths = sorted(p for p in raw.iterdir() if p.is_dir()) if raw.is_dir() else []
        paths = paths or [root]
    else:
        paths = [path.expanduser().resolve()]
    measured = False
    for directory in paths:
        if not directory.is_dir():
            raise ValueError(f"no campaign directory: {directory}")
        measured |= report_campaign(directory)
    if not measured:
        raise ValueError("no comparison records found")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", nargs="?", help="ORG/NAME")
    parser.add_argument("--set", choices=list(model_files.SETS), default="w8")
    parser.add_argument("--device", default="m4max")
    parser.add_argument("--file", action="append", default=[], metavar="RUNTIME=PATH")
    parser.add_argument("--private", type=Path, metavar="DIR")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--report", nargs="?", const="", metavar="CAMPAIGN_DIR")
    args = parser.parse_args(argv)
    try:
        if args.report is not None:
            if args.model or args.file or args.dry_run or bool(args.report) == bool(args.private):
                parser.error("--report needs either a campaign directory or --private DIR")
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

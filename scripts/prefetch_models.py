#!/usr/bin/env python3
"""Prefetch the Hub inputs of a Mac or Android cells file before any benchmark timing.

An Android file's models come to this computer, which sends them to its phones: at night the job downloads nothing.
Dry runs are offline: sizes from the checked-in catalogs are estimates when
there is no per-file manifest. Real runs use current Hub file metadata for
both completeness and the disk guard. No model bytes are fetched until the
whole sitting's downloads and estimated runtime caches fit with 50 GB to spare
(BENCH_PREFETCH_MIN_FREE, in bytes, sets another reserve for a host).
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from fnmatch import fnmatchcase
from glob import escape
import json
import multiprocessing
import os
from pathlib import Path
import re
import shutil
import sys

import measured_files

ROOT = Path(__file__).resolve().parents[1]
# The reserve every volume keeps after the sitting's downloads and runtime caches; a host with a higher floor
# for its own disk names it in BENCH_PREFETCH_MIN_FREE (bytes).
MIN_FREE = int(os.environ.get("BENCH_PREFETCH_MIN_FREE") or 50_000_000_000)
# The most a run may download, in bytes: a timing slot is not spent on a download. Empty = no limit. With --left-out the rows
# that do not fit into it are left out and the others run (as those whose files cannot come for another reason); without, the run
# stops before its first download.
MAX_FETCH = os.environ.get("BENCH_PREFETCH_MAX_FETCH", "")
# The slowest a download may be, in bytes a second, and what each call gets beside that, in seconds. With --left-out one that takes longer has
# broken off: the library waits without an end for a server that sends little by little, and the sitting's time goes by.
SLOWEST, GRACE = 5_000_000, 120
Process = multiprocessing.get_context("spawn").Process
# MLX loads weights, configuration and tokenizer assets via HubDownloaderBridge.
# The MLX tokenizer uses tokenizer.json; merges.txt is not requested.
MLX_PATTERNS = ("*.safetensors", "*.json", "*.model", "*.tiktoken", "*.jinja")
LOCAL_RUNTIMES = {"executorch", "core-ai", "core-ai-ane", "core-ai-gpu", "core-ai-cpu"}
LOCAL_PREFIXES = ("litert-local/", "own/", "local/")


@dataclass(frozen=True)
class Target:
    repo: str
    patterns: tuple
    primary: str = ""
    revision: str = "main"


@dataclass
class Row:
    line: str
    runtime: str
    model: str
    target: Target | None
    estimate: int | None = None
    staged_repo: str = ""
    task: str = ""
    backend: str = ""
    local_target: Target | None = None
    cell: str = ""          # the row as bench_matrix_mac.sh lists it: "<runtime> <model> <task> [k=v ...]"
    anchor: bool = False


@dataclass
class Plan:
    revision: str
    files: dict
    missing: dict   # not in this revision's snapshot folder
    fetch: dict     # of those, what is nowhere in the cache: the bytes a download moves


@dataclass(frozen=True)
class RuntimeCache:
    directory: Path
    model: str | tuple
    retained: int | None
    transient: int | None

    @property
    def bytes(self):
        if self.retained is None or self.transient is None:
            return None
        return self.retained + self.transient


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def cache_dir():
    home = os.environ.get("HF_HOME") or str(Path(os.environ.get("XDG_CACHE_HOME") or "~/.cache") / "huggingface")
    return Path(os.environ.get("HF_HUB_CACHE") or os.environ.get("HUGGINGFACE_HUB_CACHE") or
                Path(home) / "hub").expanduser().resolve()


COMMENT = re.compile(r'("(?:[^"\\\n]|\\.)*")|//[^\n]*|/\*.*?\*/', re.S)


def compiled_entry(text):
    """The fields of one literal ModelInfo. "unread" names those that stand there in a form this reader does not know (a list
    or a size by name, a sum): only a cells file that uses the entry stops on it (resolve_rows)."""
    text = COMMENT.sub(lambda m: m[1] or "", text)
    fields = dict(re.findall(r'^\s*(id|hfRepoId|primaryFile): "([^"]*)"', text, re.M))
    unread = [name for name in ("hfRepoId", "primaryFile") if name not in fields and re.search(rf"\b{name}:", text)]
    # A list may stand on several lines, with a comma after its last name; a name may hold a bracket.
    names = re.search(r'^\s*hfFilePatterns: \[\s*((?:"(?:[^"\\\n]|\\.)*"\s*(?:,\s*)?)*)\]\s*(?:,|\Z)', text, re.M)
    try:
        if names:
            fields["hfFilePatterns"] = json.loads(f"[{names[1].strip().rstrip(',')}]")
        elif "hfFilePatterns:" in text:
            raise ValueError
        else:
            fields["hfFilePatterns"] = ["*"]
    except ValueError:
        unread.append("hfFilePatterns")
    size = re.search(r"^\s*onDiskSizeMB: ([^,\n]+)", text, re.M)
    try:        # a number may be written 32_898
        fields["onDiskSizeMB"] = float(size[1].replace("_", "")) if size and size[1].strip() != "nil" else None
    except ValueError:
        unread.append("onDiskSizeMB")
    if unread:
        fields["unread"] = ", ".join(unread)
    return fields


def catalogs(extra_catalog=None):
    """Read the literal ModelInfo declarations, then the add-only JSON catalog.

    Keep the same compiled-entry precedence as ModelCatalog.withExtra. IDs
    are opaque: their final components need not resemble the actual files.
    """
    swift = (ROOT / "ios/BenchmarkApp/Sources/Models/ModelCatalog.swift").read_text()
    result = {}
    for runtime, block in re.findall(r'withExtra\("([^"]+)", \[(.*?)\n    \]\)', swift, re.S):
        for entry in re.findall(r'ModelInfo\(\n(.*?)\n        \)', block, re.S):
            fields = compiled_entry(entry)
            if "id" not in fields:      # a row that names it says that it is absent
                print(f"The compiled {runtime} catalog has an entry whose id cannot be read: {' '.join(entry.split())[:120]}", file=sys.stderr)
                continue
            result[runtime, fields["id"]] = fields
    extra = Path(extra_catalog or os.environ.get("BENCH_EXTRA_CATALOG") or ROOT / "models/extra-catalog.json").expanduser()
    for runtime, entries in read_json(extra).items():
        if runtime.startswith("_"):
            continue
        for entry in entries:
            result.setdefault((runtime, entry["id"]), entry)
    return result


def resolve_rows(path, platform, catalog, anchors_only=False):
    rows, texts = [], {}
    for lineno, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        cols = raw.split("#", 1)[0].split()
        if not cols or cols[0] != platform:
            continue
        if len(cols) < 4:
            raise ValueError(f"{path}:{lineno}: expected platform runtime model task")
        _, runtime, model, task, *options = cols
        opts = dict(option.split("=", 1) for option in options)
        if "exclude" in opts or opts.get("manual") == "1" or (anchors_only and opts.get("anchor") != "1"):
            continue
        if "beside" in opts and runtime != "executorch":
            continue  # bench_matrix_mac.sh skips unsupported beside lines
        line = f"{path.name}:{lineno}" if anchors_only else str(lineno)
        texts[line] = " ".join(cols[1:]), opts.get("anchor") == "1"
        if runtime in LOCAL_RUNTIMES:
            rows.append(Row(line, runtime, model, None))
            continue
        if runtime == "litert-lm" and task.startswith("vl-"):
            # bench_matrix_mac.sh dispatches these to vl_response_mac.py,
            # which takes the repo and filename directly from the cells line.
            filename = opts.get("file")
            if not filename or not re.fullmatch(r"[^/\s]+/[^/\s]+", model):
                raise ValueError(f"{path}:{lineno}: VL requires a Hub repo and file=")
            rows.append(Row(line, runtime, model, Target(model, (filename,), filename),
                            task=task, backend=opts.get("backend", "")))
            continue
        if runtime == "litert-lm" and opts.get("backend") == "npu":
            # The dedicated NPU driver uses the pinned file, not the Swift catalog.
            filename, revision = opts.get("file"), opts.get("revision")
            if not filename or not revision:
                raise ValueError(f"{path}:{lineno}: NPU requires file= and revision=")
            rows.append(Row(line, runtime, model, Target(model, (filename,), filename, revision),
                            task=task, backend="npu"))
            continue
        if platform == "android" and runtime in ("litert-lm", "llama.cpp"):
            # The row names its Hub repo and file. The phone writes the runtime caches, not this computer.
            filename = opts.get("file")
            if not filename:
                raise ValueError(f"{path}:{lineno}: an Android row requires file=")
            local = filename.startswith(("/", "~"))
            rows.append(Row(line, runtime, model, None if local else Target(model, (filename,), filename, opts.get("revision", "main")),
                            task=task, backend="cpu"))
            continue
        if runtime == "onnxruntime-genai":
            folder, revision = opts.get("file"), opts.get("revision")
            if not folder or not revision:
                raise ValueError(f"{path}:{lineno}: ONNX requires file= and revision=")
            target = Target(model, (f"{folder}/*",), f"{folder}/genai_config.json", revision)
            rows.append(Row(line, runtime, model, target))
            continue
        if platform == "mac" and runtime == "llama.cpp" and "drafter" in opts:
            import drafters
            for item in drafters.mac_pair(model, opts.get("drafter-file")):
                name = item["file"]
                target = Target(item["repo"], (name,), name, item["revision"])
                rows.append(Row(line, runtime, model, target, item["bytes"], staged_repo=item["repo"], task=task))
            continue
        if runtime == "litert-lm-python":
            filename, revision = opts.get("file"), opts.get("revision")
            if not filename or not revision:
                raise ValueError(f"{path}:{lineno}: {runtime} requires file= and revision=")
            rows.append(Row(line, runtime, model, Target(model, (filename,), filename, revision), task=task))
            continue
        if runtime in ("mlx-lm", "mlx-vlm"):
            # The row names the Hub revision of its folder, or a folder of this computer (scripts/mlxlm_mac.py), not an id of the catalog.
            revision = opts.get("revision")
            if "file" not in opts and not revision:
                raise ValueError(f"{path}:{lineno}: MLX's Python package requires file= or revision=")
            rows.append(Row(line, runtime, model, None if "file" in opts else Target(model, MLX_PATTERNS, "config.json", revision)))
            if runtime == "mlx-vlm":
                helper = opts.get("drafter-file")
                import drafters     # here: a list without such a row needs no more than this file's own copies
                entry = drafters.load_table().get(runtime, {}).get(model, {}).get(helper)
                if not entry or entry["where"] != "beside":
                    raise ValueError(f"{path}:{lineno}: {helper} is not a helper model for {model}")
                rows.append(Row(line, runtime, model, Target(helper, MLX_PATTERNS, "config.json", entry["revision"]), entry["bytes"]))
            continue
        if runtime not in ("mlx-swift", "litert-lm", "llama.cpp"):
            raise ValueError(f"{path}:{lineno}: unsupported runtime {runtime}")
        entry = catalog.get((runtime, model))
        if entry is None:
            raise ValueError(f"{path}:{lineno}: {runtime} model {model!r} absent from catalog")
        if entry.get("unread"):
            raise ValueError(f"{path}:{lineno}: cannot read {entry['unread']} of the compiled {runtime} model {model!r}")
        repo = entry["hfRepoId"]
        if runtime == "mlx-swift":
            # MLXRuntime uses ModelConfiguration(id: model.id), and the bridge
            # uses that id for the Hub request; hfRepoId only locates staged files.
            target = Target(model, MLX_PATTERNS, "config.json")
        else:
            patterns = entry["hfFilePatterns"]
            if not isinstance(patterns, list) or not all(isinstance(p, str) and p for p in patterns):
                raise ValueError(f"{path}:{lineno}: invalid hfFilePatterns for {model}")
            target = Target(repo, tuple(patterns), entry.get("primaryFile", ""))
        local = repo.startswith(LOCAL_PREFIXES)
        if not local and (not re.fullmatch(r"[^/\s]+/[^/\s]+", target.repo) or not target.patterns):
            raise ValueError(f"{path}:{lineno}: invalid Hub target for {model}")
        size = entry.get("onDiskSizeMB")
        rows.append(Row(line, runtime, model, None if local else target,
                        round(size * 1e6) if size is not None else None,
                        staged_repo=repo, task=task, backend=opts.get("backend", ""),
                        local_target=target if local else None))
        if runtime == "mlx-swift" and opts.get("drafter-file"):    # its helper model, a repository of its own
            rows.append(Row(line, runtime, model, Target(opts["drafter-file"], MLX_PATTERNS, "config.json"), task=task))
    for row in rows:
        row.cell, row.anchor = texts[row.line]
    return rows


def repo_dir(cache, repo):
    return cache / ("models--" + repo.replace("/", "--"))


def cached_revision(cache, target):
    if re.fullmatch(r"[0-9a-f]{40}", target.revision):
        return target.revision
    try:
        rev = (repo_dir(cache, target.repo) / "refs" / target.revision).read_text().strip()
        if re.fullmatch(r"[0-9a-f]{40}", rev):
            return rev
    except OSError:
        pass
    return None


def recorded_files(target):
    """{name: entry} of the files of a target that models/measured-files.json names."""
    return {} if target.revision != "main" else {name: want for (repo, name), want in measured_files.load_record().items()
                                                 if repo == target.repo and matches(name, target.patterns)}


def local_snapshot(cache, target):
    """The snapshot folder that holds a target here: the pinned revision's; else the one with the measured content of its
    files, whatever commit it is; with no record of them, the one refs/main names."""
    wanted = recorded_files(target)
    if wanted:
        return next((Path(top) for top in measured_files.snapshots(target.repo, str(cache))
                     if all(measured_files.holds(top, name, want) for name, want in wanted.items())), None)
    rev = cached_revision(cache, target)
    return repo_dir(cache, target.repo) / "snapshots" / rev if rev else None


def is_here(cache, target, name, size):
    """Whether the measured content of one file of a target is in the cache, whole."""
    pinned = target.revision if re.fullmatch(r"[0-9a-f]{40}", target.revision) else None
    found = measured_files.find(target.repo, name, pinned, hub=str(cache))
    return found.state == measured_files.HERE and complete(Path(found.path), size)


def complete(path, size):
    try:
        return path.is_file() and (size is None or path.stat().st_size == size)
    except OSError:
        return False


def matches(name, patterns):
    return any(fnmatchcase(name, pattern) for pattern in patterns)


def litert_bundle_candidates(paths):
    # MediaPipeRuntime.locateModelFile prefers standard LiteRT bundles.
    bundles = [path for path in paths if path.suffix == ".litertlm"]
    standard = [path for path in bundles if not any(variant in path.name.lower()
                for variant in ("-web", "intel", "qualcomm"))]
    return standard or bundles or [path for path in paths if path.suffix == ".task"]


def staged_location(row):
    """The local path the runner actually tries before requesting Hub files."""
    target = row.target or row.local_target
    if target is None:
        return None
    if row.task.startswith("vl-"):
        from vl_response_mac import sha256

        # The VL CLI takes any snapshot of the requested file, even without refs/main.
        base = repo_dir(Path.home() / ".cache/huggingface/hub", target.repo)
        for path in (base / "snapshots").glob(f"*/{target.primary}"):
            if path.is_file():
                return path
        root = Path(os.environ.get("VL_MODEL_DIR", ROOT / ".build/vl-models"))
        path = root / target.primary
        sums = root / "HF_SHA256SUMS"
        if path.is_file() and sums.is_file():
            for line in sums.read_text().splitlines():
                parts = line.split()
                if len(parts) == 3 and parts[1:] == [target.repo, target.primary]:
                    if sha256(path) == parts[0]:
                        return path
                    break
        return None
    if not row.staged_repo:
        return None
    # HFDownloader.modelDirectory: a release can override Documents/models.
    root = Path(os.environ.get("BENCH_MODELS_DIR", Path.home() / "Documents/models"))
    directory = root / row.runtime / row.staged_repo.replace("/", "__")
    if target.primary:
        path = directory / target.primary
        if path.is_file():
            return path.parent if row.runtime == "mlx-swift" else path
    elif row.runtime == "litert-lm":
        # MediaPipeRuntime.locateModelFile with no primaryFile looks only at
        # the immediate directory, selecting a standard LiteRT bundle first.
        files = litert_bundle_candidates([path for path in directory.glob("*") if path.is_file()])
        if files:
            return files[0]
    return None


def matches_any_file(directory, patterns):
    return any(path.is_file() and matches(path.relative_to(directory).as_posix(), patterns)
               for path in directory.rglob("*"))


def runner_cache(row, cache):
    """Select the cache of the runner that will actually load this row."""
    if row.task.startswith("vl-"):
        return (Path.home() / ".cache/huggingface/hub").resolve()
    if row.backend == "npu" and row.runtime == "litert-lm":
        home = Path(os.environ.get("HF_HOME", "~/.cache/huggingface")).expanduser()
        return Path(os.environ.get("HF_HUB_CACHE", home / "hub")).expanduser().resolve()
    if not row.staged_repo:
        return cache
    if os.environ.get("HF_HUB_CACHE"):
        return Path(os.environ["HF_HUB_CACHE"]).expanduser().resolve()
    if os.environ.get("HF_HOME"):
        return (Path(os.environ["HF_HOME"]).expanduser() / "hub").resolve()
    # HubClient.default uses the Apple caches directory in a sandboxed app,
    # and ~/.cache on the non-sandboxed Mac CLI. HFDownloader.resolvedRevision
    # probes other paths for provenance only, not for model loading.
    if "APP_SANDBOX_CONTAINER_ID" in os.environ:
        return (Path.home() / "Library/Caches/huggingface/hub").resolve()
    return (Path.home() / ".cache/huggingface/hub").resolve()


def replaced(target, metadata):
    """A line for each file of a target whose content on the Hub is not the one models/measured-files.json names. The app
    loads the branch, whatever the record names, so the sitting measures another file than the week before: it goes on and
    says so here."""
    if target.revision != "main":
        return []
    out = []
    for name in metadata[1]:
        want = measured_files.recorded(target.repo, name) if matches(name, target.patterns) else None
        tag = (metadata[2] if len(metadata) > 2 else {}).get(name)
        if want and tag and tag not in (want["sha256"], want.get("git_id")) and (
                measured_files.is_sha256(tag) or want.get("git_id")):
            big = measured_files.is_sha256(tag)
            out.append(f"NOT THE RECORDED FILE: {target.repo} {name}: the app loads the Hub's main, so this sitting measures "
                       f"{'sha256' if big else 'git id'} {tag[:8]}…; the record names {measured_files.describe(want)}"
                       + ("" if big else f", git id {want['git_id'][:8]}…"))
    return out


def content_tags(info):
    """{name: what the Hub names its content by} of a repo's files: the sha256 of a big one, the git blob id of a small."""
    return {file.rfilename: getattr(getattr(file, "lfs", None), "sha256", None) or getattr(file, "blob_id", None)
            for file in info.siblings}


def content_here(cache, repo, name, size, tag):
    """Whether the bytes the Hub named for a file are in the cache under any commit. `tag`: the sha256 of a big file, the
    git blob id of a small one; the cache names a repo's blobs by it."""
    if measured_files.is_sha256(tag):
        return measured_files.find(repo, name, sha256=tag, size=size, hub=str(cache)).state == measured_files.HERE
    return bool(tag) and complete(repo_dir(cache, repo) / "blobs" / tag, size)


def live_plan(cache, target, metadata):
    revision, available, *rest = metadata
    tags = rest[0] if rest else {}
    files = {name: size for name, size in available.items() if matches(name, target.patterns)}
    required = [target.primary] if target.primary else []
    if target.patterns == MLX_PATTERNS:
        # The optional tokenizer formats vary, but MLX must have weights.
        required.append("*.safetensors")
    else:
        required.extend(target.patterns)
    if target.primary.endswith("/genai_config.json"):
        required.append(target.primary.replace("genai_config.json", "model.onnx"))
    absent = [pattern for pattern in required if not any(fnmatchcase(name, pattern) for name in files)]
    if not files or absent:
        raise ValueError(f"{target.repo}@{revision}: no matching files or missing {absent}")
    if any(size is None or size < 0 for size in files.values()):
        raise ValueError(f"{target.repo}@{revision}: file sizes unavailable")
    snapshot = repo_dir(cache, target.repo) / "snapshots" / revision
    missing = {name: size for name, size in files.items() if not complete(snapshot / name, size)}
    # A complete snapshot without the branch ref still needs the downloader to
    # establish refs/main, but needs no model bytes. Neither does a file whose
    # content another snapshot of the cache holds: the downloader links it.
    fetch = {name: size for name, size in missing.items()
             if not content_here(cache, target.repo, name, size, tags.get(name))}
    return Plan(revision, files, missing, fetch)


def offline_sizes():
    """Recorded file sizes and aggregate weight sizes for offline reporting."""
    sizes, weights = {}, {}
    for model in read_json(ROOT / "models/tracked-models.json")["models"]:
        for file in model["files"]:
            if file["file"] and file.get("shards", 1) == 1:
                sizes[file["repo"], file["file"]] = file["bytes"]
            elif not file["file"]:
                weights[file["repo"]] = file["bytes"]
    for entry in read_json(ROOT / "models/artifact-bytes.json")["artifacts"]:
        source = entry["source"]
        if not source.startswith("hf:"):
            continue
        repo = source[3:]
        names = entry.get("resolved_files", [])
        if len(names) == 1:
            sizes.setdefault((repo, names[0]), entry["bytes"])
        if entry["arm"] == "mlx-swift":
            weights.setdefault(repo, entry["bytes"])
    return sizes, weights


def offline_status(cache, target, known, estimate):
    snapshot = local_snapshot(cache, target)
    amount = f"~{estimate}" if estimate is not None else "unknown"
    if not snapshot and not recorded_files(target) and (repo_dir(cache, target.repo) / "snapshots").is_dir():
        return "unverified (no cached ref)", amount, None
    if known:
        missing = {name: size for name, size in known.items() if not is_here(cache, target, name, size)}
        if not missing:
            status = "cached (recorded sizes)" if all(size is not None for size in known.values()) else "cached (local files)"
            return status, "0", snapshot
        if all(size is not None for size in missing.values()):
            amount = str(sum(missing.values()))
        return "missing", amount, None
    if snapshot and target.patterns == MLX_PATTERNS:
        # Without Hub metadata we can inspect the cached config, weights and
        # shard index, but cannot know every optional tokenizer/config file.
        if not complete(snapshot / target.primary, None) or not matches_any_file(snapshot, ("*.safetensors",)):
            return "missing", amount, None
        index = snapshot / "model.safetensors.index.json"
        if index.is_file():
            try:
                shards = set(read_json(index)["weight_map"].values())
            except (OSError, KeyError, ValueError, AttributeError, TypeError):
                return "unverified (shard index)", amount, snapshot
            if any(not complete(snapshot / name, None) for name in shards):
                return "missing (weight shard)", amount, snapshot
        if any(path.is_symlink() and not path.is_file() and matches(path.relative_to(snapshot).as_posix(), target.patterns)
               for path in snapshot.rglob("*")):
            return "missing (broken cache link)", amount, snapshot
        if matches_any_file(snapshot, ("tokenizer.json", "*.model", "*.tiktoken")):
            return "cached (manifest unverified)", "0", snapshot
        return "unverified (tokenizer)", amount, snapshot
    if snapshot and snapshot.is_dir():
        return "unverified (local snapshot)", amount, snapshot
    return "missing", amount, None


def model_bytes(row, files, snapshot=None):
    """Size of the input bundle, including when it is already cached."""
    target = row.target or row.local_target
    if target.primary:
        size = files.get(target.primary)
        if size is None and snapshot is not None:
            path = snapshot / target.primary
            if path.is_file():
                size = path.stat().st_size
        return size if size is not None else row.estimate
    # The Swift fallback selects one bundle. Use the largest candidate when
    # no primary filename is specified, to cover whichever it selects.
    sizes = [size for name, size in files.items()
             if name.endswith((".litertlm", ".task")) and size is not None]
    return max(sizes) if sizes else row.estimate


def runtime_cache(row, location=None, files=None, snapshot=None):
    if row.runtime != "litert-lm" or row.backend == "cpu":
        return None
    target = row.target or row.local_target
    files = files or {}
    if location is None and snapshot is not None:
        if target.primary:
            candidate = snapshot / target.primary
        else:
            # With no primary filename, only credit a cache when the Swift
            # runner's preferred bundle is unambiguous after prefetch.
            paths = {snapshot / name for name in files if "/" not in name}
            paths.update(path for path in snapshot.glob("*") if path.is_file())
            candidates = litert_bundle_candidates(paths)
            candidate = candidates[0] if len(candidates) == 1 else None
        if candidate is not None and complete(candidate, files.get(candidate.relative_to(snapshot).as_posix())):
            location = candidate
    if location is not None:
        stat = location.stat()
        size = stat.st_size
        model = str(location.resolve())
    else:
        size = model_bytes(row, files, snapshot)
        model = (target.repo, target.revision, target.primary or target.patterns)
    if row.backend == "npu":
        directory = os.environ.get("LITERTLM_NPU_CACHE_DIR") or (
            Path.home() / ".cache/edge-llm-bench/litert-lm-npu" / target.revision)
        # The compiled CoreAI bundle persists across cells. Use one model's
        # worth of storage as a proxy. The SDK's hashed cache name is unknown
        # here, so we cannot identify a matching compiled bundle.
        return RuntimeCache(Path(directory).expanduser().resolve(), model, size, 0)
    elif row.task.startswith("vl-"):
        directory = os.environ.get("VL_CACHE_ROOT") or ROOT / ".build/vl-cache"
        # The direct VL driver bypasses drop_weight_caches and keeps both files
        # under its own model-specific subdirectory.
        name = target.repo.split("/")[-1]
        directory = Path(directory) / re.sub(r"[^A-Za-z0-9_.-]", "_", f"{name}_{target.primary}")
    else:
        directory = os.environ.get("BENCH_LITERT_CACHE_DIR") or os.environ.get("TMPDIR") or "/tmp"
        # bench_matrix_mac.sh drops newly written, unused weight caches after
        # each row. The model's program cache remains for later cells.
    directory = Path(directory).expanduser().resolve()
    # On 2026-12-21 the 15.38 GB 27B bundle wrote 4.51 GB of GPU programs;
    # smaller bundles also used less than 30% of their model file size.
    programs = (3 * size + 9) // 10 if size is not None else None
    weights = size
    if location is not None:
        # Keep the basename passed to the engine (a Hub snapshot may symlink
        # to a differently named blob) and stat the underlying model file.
        model = f"{location.name}_{stat.st_mtime_ns // 1_000_000_000}_{size}"
        if (directory / f"{model}_mldrift_program_cache.bin").is_file():
            programs = 0
        if (directory / f"{model}_mldrift_weight_cache.bin").is_file():
            weights = 0
    if row.task.startswith("vl-"):
        # The VL driver retains weights as well as programs across launches.
        retained = programs + weights if programs is not None and weights is not None else None
        return RuntimeCache(directory, model, retained, 0)
    return RuntimeCache(directory, model, programs, weights)


TABLE_HEADER = "line\truntime\trepo\tfiles\tstatus\tbytes needed\tlocation\truntime cache bytes (est.)\truntime cache location"


def offline_lists():
    """What the checked-in lists say of file sizes: offline_sizes(), and the files of the ONNX folders."""
    return (*offline_sizes(), {(entry["model_id"], entry["revision"], f'{entry["folder"]}/*'):
                               {f'{entry["folder"]}/{name}': meta["bytes"] for name, meta in entry["files"].items()}
                               for entry in read_json(ROOT / "models/ortgenai-recipes.json")["recipes"]})


def offline_files(row, sizes, weights, ort_manifests):
    """({file: its size or None}, estimate of the whole) of a row's target as those lists have it; {} when they do not name its files."""
    target = row.target
    exact = all(not any(c in name for c in "*?[") for name in target.patterns)
    return ({name: sizes.get((target.repo, name)) for name in target.patterns} if exact else
            ort_manifests.get((target.repo, target.revision, target.patterns[0]), {})), weights.get(target.repo, row.estimate)


def dry_report(rows, cache, staged):
    lists = offline_lists()
    print("Offline resolution; ~bytes = catalog estimate (MLX weights/config sizes may differ).")
    print(TABLE_HEADER)
    extras = []
    for row, location in zip(rows, staged):
        target = row.target
        if target is None:
            extra = runtime_cache(row, location)
            extras.append(extra)
            print_local(row, extra)
            continue
        if location is not None:
            extra = runtime_cache(row, location)
            extras.append(extra)
            print_row(row, target.patterns, "staged", 0, location, extra)
            continue
        known, estimate = offline_files(row, *lists)
        base = runner_cache(row, cache)
        status, amount, location = offline_status(base, target, known, estimate)
        extra = runtime_cache(row, files=known, snapshot=location)
        extras.append(extra)
        print_row(row, target.patterns, status, amount, location, extra)
    report_volumes({}, extras, dry=True)


def cache_columns(extra):
    if extra is None:
        return "0\t-"
    return f"{extra.bytes if extra.bytes is not None else 'unknown'}\t{extra.directory}"


def print_local(row, extra=None):
    print(f"{row.line}\t{row.runtime}\t{row.model}\t-\tlocal\t0\t-\t{cache_columns(extra)}")


def print_row(row, files, status, amount, location=None, extra=None):
    target = row.target
    repo = target.repo + (f"@{target.revision}" if target.revision != "main" else "")
    print(f"{row.line}\t{row.runtime}\t{repo}\t{', '.join(files)}\t{status}\t{amount}\t{location or '-'}\t{cache_columns(extra)}")


def existing_ancestor(cache):
    # Resolve a not-yet-created cache to its nearest existing ancestor, on the
    # same volume; do not create cache directories before the disk check.
    while not cache.exists():
        cache = cache.parent
    return cache


def free_space(cache):
    return shutil.disk_usage(existing_ancestor(cache)).free


def volume_device(path):
    return existing_ancestor(path).stat().st_dev


def report_volumes(downloads, extras, dry=False, say=print):
    """Combine demands on the same filesystem, even via different paths -> whether all fit."""
    roots = dict.fromkeys([*downloads, *(extra.directory for extra in extras if extra)])
    volumes = {}
    for root in roots:
        volumes.setdefault(volume_device(root), []).append(root)
    fits = True
    for paths in volumes.values():
        needed = sum(downloads.get(path, 0) for path in paths)
        caches = [extra for extra in extras if extra and extra.directory in paths]
        if any(extra.bytes is None for extra in caches):
            if not dry:
                raise ValueError(f"Runtime cache size unavailable on {', '.join(map(str, paths))}")
            peak = "unknown"
        else:
            persistent = {}
            for extra in caches:
                key = extra.directory, extra.model
                persistent[key] = max(persistent.get(key, 0), extra.retained)
            peak = sum(persistent.values()) + max((extra.transient for extra in caches), default=0)
        label = ", ".join(map(str, paths))
        if dry:
            print(f"Volume {label}: {peak} estimated peak runtime cache bytes")
            continue
        free = free_space(paths[0])
        say(f"Volume {label}: {needed} unique bytes needed; {peak} estimated peak runtime cache bytes; "
            f"{free} bytes free; reserve {MIN_FREE} bytes", flush=True)
        if free < MIN_FREE + needed + peak:
            fits = False
    if not fits:
        say(f"STOP: sitting's downloads and runtime caches would leave less than {MIN_FREE / 1e9:g} GB free",
            file=sys.stderr)
    return fits


def fetch_limit():
    """MAX_FETCH as a number of bytes, or None."""
    if not MAX_FETCH.strip():
        return None
    if not MAX_FETCH.strip().isdigit():
        raise ValueError(f"BENCH_PREFETCH_MAX_FETCH is {MAX_FETCH!r}, not a number of bytes")
    return int(MAX_FETCH)


def too_big(wants, limit):
    """The rows whose missing files do not fit into `limit` bytes, as {position in `wants`: the bytes it lacks}. `wants`: one
    (row, {file: bytes to download}) each. The anchors come first, then the rows that lack least; a file counts once."""
    taken, out = {}, {}
    for i in sorted(range(len(wants)), key=lambda i: (not wants[i][0].anchor, sum(wants[i][1].values()))):
        files = wants[i][1]
        more = sum(size for name, size in files.items() if name not in taken)
        if more and sum(taken.values()) + more > limit:
            out[i] = sum(files.values())
        else:
            taken.update(files)
    return out


def lacked(row, files, why):
    """What a row lacks and why it did not come, in words that a published record may have: "<repo> <file> (5.3 GB, <why>)", or
    "<repo> * (<n> files, 9.0 GB, <why>)" when there are several. `files`: too_big's; none when the Hub did not say which."""
    names = [name for *_, name in files] or list(row.target.patterns)
    size = [f"{len(files)} files"] * (len(files) > 1) + [f"{sum(files.values()) / 1e9:.1f} GB"] * bool(files)
    return f"{row.target.repo} {names[0] if len(names) == 1 else '*'} ({', '.join([*size, why])})"


# Why a row was left out (lacked). The error itself is in the log alone: it can name a folder or a disk of this computer.
OVER_LIMIT = "over the limit of this run"
NO_ANSWER = "the Hub does not answer"
NOT_LISTED = "not on the Hub as our list has it"
NO_ROOM = "no room for it on the disk"
BROKE_OFF = "the download broke off"
CHANGED = "it changed on the Hub meanwhile"


SIZES = {}     # {(repo, file): bytes} of this run's files, by the Hub (with_an_end)


class Changed(RuntimeError):
    """The Hub has other bytes under the branch now than when the sitting's files were counted."""


def without_hub(row, cache, lists):
    """(the snapshot folder that holds a row's files, their sizes as recorded) when this computer has them all, judged without the Hub as the
    dry run does (offline_status); (None, {}) otherwise. `lists`: offline_lists()."""
    known, estimate = offline_files(row, *lists)
    status, _, snapshot = offline_status(cache, row.target, known, estimate)
    return (snapshot, known) if status.startswith("cached") and snapshot else (None, {})


def leave_room(wants, extras, out, bases):
    """The rows to leave out because the disk has no room for all, by position: first the one that needs most, until the others
    fit. None when they do not fit without any download either: then no file is the reason."""
    more = {}
    while not report_volumes(*sums(wants, extras, {**out, **more}, bases), say=lambda *a, **k: None):
        left = [i for i, (row, files) in enumerate(wants) if files and not row.anchor and i not in out and i not in more]
        if not left:
            return None
        most = max(left, key=lambda i: sum(wants[i][1].values()))
        more[most] = NO_ROOM
    return more


def sums(wants, extras, out, bases):
    """({cache folder: bytes to download}, [runtime caches]) of the rows that are not left out; a file counts once. `bases`: the cache folders
    in use; the reserve holds on their disk also when nothing is downloaded."""
    files = {name: size for i, (_, want) in enumerate(wants) if i not in out for name, size in want.items()}
    downloads = dict.fromkeys(bases, 0)
    for (base, *_), size in files.items():
        downloads[base] += size
    return downloads, [extra for i, extra in enumerate(extras) if i not in out]


def with_an_end(download, sizes):
    """`download` (snapshot_download) in a process of its own, ended after GRACE seconds and the time its bytes take at SLOWEST. What came
    stays in the cache, and the next try goes on there. `sizes`: {(repo, file): bytes}, filled by prefetch."""
    def call(**kwargs):
        size = sum(sizes.get((kwargs["repo_id"], re.sub(r"\[(.)\]", r"\1", name))) or 0 for name in kwargs["allow_patterns"])
        limit = GRACE + size / SLOWEST
        child = Process(target=download, kwargs=kwargs, daemon=True)
        child.start()
        child.join(limit)
        if child.is_alive():
            child.kill()
            child.join()
            raise TimeoutError(f"ended after {limit:.0f} s, for {size} bytes")
        if child.exitcode:
            raise RuntimeError(f"the download ended with {child.exitcode}, its error is above")
    return call


def fetch(download, base, repo, requested, revision, missing):
    """Downloads the files `missing` of a repo. Missing/truncated files only. Force a re-download of an existing snapshot entry that
    is incomplete (Hub normally trusts an existing path), and of no other: its bytes were not counted."""
    snapshot = repo_dir(base, repo) / "snapshots" / revision
    cut = [name for name in missing if (snapshot / name).is_file()]
    for names, force in ((cut, True), ([name for name in missing if name not in cut], False)):
        if names or (not cut and not force):
            download(repo_id=repo, revision=requested, cache_dir=str(base),
                     allow_patterns=[escape(name) for name in names], force_download=force)


def settle(api, download, target, base, plan, tags):
    """The last look at one target's files after the downloads; raises when they are not all here as they were counted."""
    revision = plan.revision
    if cached_revision(base, target) != revision:
        # The repo moved meanwhile, and the runner reads the branch. The sitting goes on when its files, those that
        # were here before too, have the same bytes there, and the branch's folder then gets a link to each.
        info = api.model_info(target.repo, revision=target.revision, files_metadata=True, timeout=60)
        now = content_tags(info)
        changed = sorted(name for name in plan.files if not tags.get(name) or now.get(name) != tags[name])
        if changed:
            raise Changed(f"{target.repo}: {', '.join(changed)} changed on the Hub during prefetch; retry the sitting")
        download(repo_id=target.repo, revision=target.revision, cache_dir=str(base),
                 allow_patterns=[escape(name) for name in plan.files], force_download=False)
        revision = info.sha
        if cached_revision(base, target) != revision:
            raise Changed(f"{target.repo}: revision changed during prefetch; retry the sitting")
    snapshot = repo_dir(base, target.repo) / "snapshots" / revision
    if any(not complete(snapshot / name, size) for name, size in plan.files.items()):
        raise RuntimeError(f"{target.repo}: incomplete snapshot after prefetch")


def prefetch(rows, cache, api, download, staged, left_out=None, look=False):
    """Fetches what the rows lack -> exit code. With `left_out` (a file) a row whose files cannot come is left out and named there, whatever the
    reason, and the others run: the Hub does not answer for its repo, there is no room, the download breaks off. Without it the first of these ends the run.
    `look`: stops before the first download, when it is known what can come."""
    metadata, plans, lists = {}, {}, None
    print(TABLE_HEADER)
    wants, keys = [], []     # per row: (row, what it has to download), its plan
    extras, out = [], {}     # per row: its runtime cache; {position: why it is left out}
    for row, location in zip(rows, staged):
        target = row.target
        if target is None:
            extra = runtime_cache(row, location)
            extras.append(extra)
            wants.append((row, {}))
            keys.append(None)
            print_local(row, extra)
            continue
        if location is not None:
            extra = runtime_cache(row, location)
            extras.append(extra)
            wants.append((row, {}))
            keys.append(None)
            print_row(row, target.patterns, "staged", 0, location, extra)
            continue
        key, base = (target.repo, target.revision), runner_cache(row, cache)
        try:
            if key not in metadata:
                try:
                    info = api.model_info(target.repo, revision=target.revision, files_metadata=True, timeout=60)
                    metadata[key] = info.sha, {file.rfilename: file.size for file in info.siblings}, content_tags(info)
                except Exception as exc:
                    metadata[key] = exc     # asked once for each repo: every question can take the network's whole patience
            if isinstance(metadata[key], Exception):
                raise metadata[key]
            if (target, base) not in plans:
                for words in replaced(target, metadata[key]):
                    print(words, flush=True)
            plan = plans.get((target, base)) or live_plan(base, target, metadata[key])
        except Exception as exc:
            if not left_out:
                raise
            why = NO_ANSWER if isinstance(metadata[key], Exception) else NOT_LISTED
            lists = lists or offline_lists()
            snapshot, known = without_hub(row, base, lists)
            extra = runtime_cache(row, files=known, snapshot=snapshot) if snapshot else None
            print(f"{row.cell}: {why}: {exc}")
            if snapshot and (extra is None or extra.bytes is not None):
                print_row(row, target.patterns, "cached (without the Hub)", 0, snapshot, extra)
            else:
                out[len(wants)] = why
            extras.append(extra)
            wants.append((row, {}))
            keys.append(None)
            continue
        plans[target, base] = plan
        SIZES.update({(target.repo, name): size for name, size in plan.files.items()})
        ready = not plan.missing and cached_revision(base, target) == plan.revision
        snapshot = repo_dir(base, target.repo) / "snapshots" / plan.revision
        extra = runtime_cache(row, files=plan.files, snapshot=snapshot)
        extras.append(extra)
        status = "cached" if ready or not plan.fetch else "missing"
        print_row(row, plan.files, status, sum(plan.fetch.values()), snapshot, extra)
        wants.append((row, {(base, target.repo, plan.revision, name): size for name, size in plan.fetch.items()}))
        keys.append((target, base))

    def named():
        """Writes the rows left out so far -> whether the run has to stop for them: an anchor is among them, or every row."""
        # read by the runner (scripts/bench_matrix_mac.sh, BENCH_CELLS_LEFT_OUT): "<row><tab><what it lacks>" each
        Path(left_out).write_text("".join(f"{wants[i][0].cell}\t{lacked(*wants[i], out[i])}\n" for i in sorted(out)), encoding="utf-8")
        anchor = any(wants[i][0].anchor for i in out)
        if anchor or out and all(i in out or row.anchor for i, (row, _) in enumerate(wants)):
            print(f"STOP: the files of {'an anchor' if anchor else 'every row'} are not here yet: fetch them before the sitting", file=sys.stderr)
            return True
        return False

    limit = fetch_limit()
    if left_out:
        for i, size in sorted(too_big(wants, limit).items() if limit is not None else ()):
            out[i] = OVER_LIMIT
            print(f"LEFT OUT {wants[i][0].cell}: {size} bytes are not here yet, and this run may download {limit} at most "
                  "(BENCH_PREFETCH_MAX_FETCH)")
        out.update(leave_room(wants, extras, out, [base for _, base in plans]) or {})
        if named():
            return 3
        plans = {key: plan for key, plan in plans.items() if any(k == key and i not in out for i, k in enumerate(keys))}
    # A dedicated CLI may use a different cache. Sum all missing bytes on each
    # volume before downloading anything, including overlapping cache roots.
    downloads, caches = sums(wants, extras, out, [base for _, base in plans])
    if not report_volumes(downloads, caches):
        return 3
    if limit is not None and sum(downloads.values()) > limit:
        print(f"STOP: {sum(downloads.values())} bytes are not here yet, and this run may download {limit} at most "
              "(BENCH_PREFETCH_MAX_FETCH): fetch them before the sitting", file=sys.stderr)
        return 3
    if look:
        return 0

    # Group requests by repo/revision, including overlapping rows and patterns.
    pending = {}
    for (target, base), plan in plans.items():
        key = base, target.repo, target.revision, plan.revision
        pending.setdefault(key, []).append((target, plan))
    failed = {}     # key of a plan -> why its files did not come
    for (base, repo, requested, revision), wanted in pending.items():
        missing = {name: size for _, plan in wanted for name, size in plan.missing.items()}
        if not missing and cached_revision(base, Target(repo, (), revision=requested)) == revision:
            continue
        try:
            fetch(download, base, repo, requested, revision, missing)
        except Exception as exc:
            if not left_out:
                raise
            print(f"{repo}: {BROKE_OFF}: {exc}")
            if len(wanted) == 1:
                failed[wanted[0][0], base] = BROKE_OFF
            for target, plan in wanted if len(wanted) > 1 else ():      # one file that does not come keeps no other one away
                try:
                    fetch(download, base, repo, requested, revision, plan.missing)
                except Exception as again:
                    print(f"{repo} {', '.join(plan.missing)}: {BROKE_OFF}: {again}")
                    failed[target, base] = BROKE_OFF
    for (target, base), plan in plans.items():
        if (target, base) in failed:
            continue
        try:
            settle(api, download, target, base, plan, metadata[target.repo, target.revision][2])
        except Exception as exc:
            if not left_out:
                raise
            print(f"{target.repo}: {exc}")
            failed[target, base] = CHANGED if isinstance(exc, Changed) else BROKE_OFF
    lists = lists or (offline_lists() if failed else None)
    for i, key in enumerate(keys):
        if key in failed and i not in out and (wants[i][1] or not without_hub(wants[i][0], key[1], lists)[0]):
            out[i] = failed[key]
    if left_out and named():
        return 3
    if failed and not report_volumes(*sums([(row, {}) for row, _ in wants], extras, out, [base for _, base in plans])):
        return 3        # the disk got full meanwhile: that is why it broke off, and nothing can be measured on it
    print("All Hub inputs present." if not out else f"All Hub inputs present but those of {len(out)} rows left out.")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cells", type=Path)
    parser.add_argument("--platform", choices=["mac", "android"], help="default: mac when the file has Mac rows, else android")
    parser.add_argument("--anchors", type=Path, help="also prefetch the dashboard's separate anchor phase")
    parser.add_argument("--extra-catalog", help="extra catalog for the payload, with anchors using the environment's catalog")
    parser.add_argument("--left-out", metavar="FILE", help="leave out the rows whose files cannot come (more than BENCH_PREFETCH_MAX_FETCH, "
                        "no room, the Hub does not answer, a download that breaks off), write them to this file, and go on with the others")
    parser.add_argument("--dry-run", action="store_true", help="offline resolution only")
    parser.add_argument("--look", action="store_true", help="ask the Hub what is missing and whether it may and can be fetched; download nothing")
    args = parser.parse_args(argv)
    try:
        there = {line.split()[0] for line in args.cells.read_text(encoding="utf-8").splitlines() if line.split("#", 1)[0].strip()}
        args.platform = args.platform or ("mac" if "mac" in there else "android")
        if args.platform not in there:
            raise ValueError(f"{args.cells}: no {args.platform} row, so nothing was looked for")
        fetch_limit()
        catalog = catalogs(args.extra_catalog)
        rows = resolve_rows(args.cells, args.platform, catalog)
        if args.anchors:
            anchor_catalog = catalogs() if args.extra_catalog else catalog
            rows = resolve_rows(args.anchors, args.platform, anchor_catalog, anchors_only=True) + rows
        cache = cache_dir()
        staged = [staged_location(row) for row in rows]
        if args.dry_run:
            dry_report(rows, cache, staged)
            return 0
        needs_hub = any(row.target and location is None for row, location in zip(rows, staged))
        if needs_hub:
            from huggingface_hub import HfApi, snapshot_download
    except (OSError, ValueError, KeyError, TypeError, AttributeError, ImportError) as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2
    try:
        return prefetch(rows, cache, HfApi() if needs_hub else None,
                        (with_an_end(snapshot_download, SIZES) if args.left_out else snapshot_download) if needs_hub else None, staged, args.left_out, args.look)
    except Exception as exc:
        print(f"Prefetch failed: {exc}", file=sys.stderr)
        return 4


if __name__ == "__main__":
    sys.exit(main())

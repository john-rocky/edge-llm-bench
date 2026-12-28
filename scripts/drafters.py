#!/usr/bin/env python3
"""Which model files hold a small helper model that guesses the next tokens for the large one (speculative decoding, MTP).

    scripts/drafters.py add litert-lm litert-community/gemma-4-E2B-it-litert-lm gemma-4-E2B-it.litertlm
    scripts/drafters.py add llama.cpp unsloth/gemma-4-E2B-it-GGUF mtp-gemma-4-E2B-it.gguf
    scripts/drafters.py add mlx-swift mlx-community/Qwen3.5-4B-4bit mlx-community/Qwen3.5-4B-MTP-4bit
    scripts/drafters.py check

reads the header of a file on the Hub (no download) and writes its line into models/drafters.json; a file without a helper is refused.
The list check (scripts/validate_cells.py) asks this table for every row with drafter=.
The check command reads models/helper-words.tsv, the dated words that the two pages show.

    {runtime: {repository: {file: {"where": "inside" or "beside", "revision": commit, "sha256": of the file}}}}

inside: the model's own file holds the helper (a .litertlm section named tf_lite_mtp_drafter; a GGUF with nextn_predict_layers).
beside: the file is the helper of the model files of its repository (a GGUF of the architecture <model>-assistant), named by drafter-file=.
For MLX the helper is a repository of its own: {"where": "beside", "revision", "sha256", "bytes", "shards"} as in models/tracked-models.json.
"""
import argparse
from collections import defaultdict
import csv
from datetime import date
from functools import lru_cache
import json
import os
from pathlib import Path
import re
import sys
from urllib.parse import urlsplit

from bench_common import logical_model
import model_bits

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TABLE = os.path.join(ROOT, "models", "drafters.json")
WORDS_FILE = Path(ROOT, "models", "helper-words.tsv")
OMITTED_FILE = Path(ROOT, "models", "helper-tools-left-out.tsv")
WORD_COLUMNS = ("model", "program", "word", "day", "source", "note")
HELPER_PROGRAMS = {"litert-lm": "LiteRT-LM", "mlx-swift": "MLX", "mlx-vlm": "mlx-vlm", "llama.cpp": "llama.cpp"}
PROGRAMS = {*HELPER_PROGRAMS, "core-ai", "executorch", "onnxruntime-genai"}
WORDS = {"published", "other tool only", "none found", "did not run here"}
NOT_LOOKED = "not looked at yet"
WEEK_TABLE = "BENCH_WEEK_MAC_DRAFTER_TABLE"
# The text MTP families used here, by mlx-vlm 0.8.6's speculative/drafters and models.
VLM_MTP_TARGETS = {
    "qwen3_5_mtp": {"qwen3_5", "qwen3_5_text", "qwen3_5_moe", "qwen3_5_moe_text", "qwen3_next"},
    "gemma4_assistant": {"gemma4", "gemma4_text"},
    "gemma4_unified_assistant": {"gemma4_unified", "gemma4_unified_text"},
}


def load_table(path=None):
    with open(path or os.environ.get(WEEK_TABLE) or TABLE, encoding="utf-8") as fh:
        return json.load(fh)


@lru_cache(None)
def tracked_models():
    with open(os.path.join(ROOT, "models", "tracked-models.json"), encoding="utf-8") as fh:
        return {m["id"]: m for m in json.load(fh)["models"]}


@lru_cache(None)
def model_index():
    import model_files      # here and below: it changes the search path, and the tables load this module
    names, files = defaultdict(set), defaultdict(set)
    for mid, model in tracked_models().items():
        for name in (mid, model["name"], model["base"].split("/")[-1]):
            names[model_files.norm(name)].add(mid)
        for repo, file in [(model["base"], ""), *((f["repo"], f["file"]) for f in model["files"])]:
            files[repo.lower()].add(mid)
            if file:
                files[repo.lower(), Path(file).name.lower()].add(mid)
    return names, files


def tracked_id(artifact, file="", label=""):
    """Find the model of a recorded file or a repository in drafters.json."""
    import model_files
    names, files = model_index()
    repo = "/".join(artifact.split("/")[:2]).lower()
    for found in (files.get((repo, Path(file).name.lower())), files.get(repo),
                  names.get(model_files.norm(label)), names.get(model_files.norm(logical_model(artifact)))):
        if found and len(found) == 1:
            return next(iter(found))
    return None


def tsv_rows(path, columns):
    with open(path, encoding="utf-8", newline="") as fh:
        rows = csv.reader(fh, delimiter="\t", quoting=csv.QUOTE_NONE)
        if tuple(next(rows, ())) != columns:
            raise ValueError(f"{path}: expected header with {', '.join(columns)}")
        for n, row in enumerate(rows, 2):
            if len(row) != len(columns):
                raise ValueError(f"{path}:{n}: expected {len(columns)} tab-separated cells")
            yield n, [value.strip() for value in row]


@lru_cache(None)
def load_words():
    return {(mid, program): (word, day) for _, (mid, program, word, day, _, _) in tsv_rows(WORDS_FILE, WORD_COLUMNS)}


def helper_word(mid, program):
    """The dated word of a pair, "—" where the program has no listed file of this model (mlx-vlm opens the folders of mlx-swift)."""
    if entry := load_words().get((mid, program)):
        return f"{entry[0]} ({entry[1]})"
    runtime = "mlx-swift" if program == "mlx-vlm" else program
    if mid in tracked_models() and runtime in HELPER_PROGRAMS and runtime not in {f["runtime"] for f in tracked_models()[mid]["files"]}:
        return "—"
    return NOT_LOOKED


def availability_rows(models):
    """One row per model on the page, even when several files or devices ran it."""
    seen = {}
    for label, artifact, file in models:
        mid = tracked_id(artifact, file, label)
        seen[mid or label] = tracked_models()[mid]["name"] if mid else label
    return [(label, *(helper_word(mid, program) for program in HELPER_PROGRAMS))
            for mid, label in sorted(seen.items(), key=lambda item: item[1].casefold())]


def _source_exists(source):
    try:
        url = urlsplit(source)
        if url.scheme in ("http", "https"):
            return bool(url.hostname) and not any(c.isspace() for c in source)
        root = Path(ROOT)
        path = (root / source).resolve()
        return not url.scheme and not Path(source).is_absolute() and path.is_relative_to(root) and path.is_file()
    except (OSError, ValueError):
        return False


def _is_day(day):
    try:
        return date.fromisoformat(day).isoformat() == day
    except ValueError:
        return False


def check_words(path):
    table = load_table(TABLE)
    registered = {(tracked_id(repo, file), program) for program, repos in table.items()
                  for repo, entries in repos.items() for file in entries}
    seen = set()
    for n, (mid, program, word, day, source, note) in tsv_rows(path, WORD_COLUMNS):
        pair = mid, program
        if mid not in tracked_models():
            why = f"unknown model {mid!r}"
        elif program not in PROGRAMS:
            why = f"unknown program {program!r}"
        elif word not in WORDS:
            why = f"unknown word {word!r}"
        elif not _is_day(day):
            why = "day must be a date in YYYY-MM-DD form"
        elif not _source_exists(source):
            why = "source must be a public address or a repository file"
        elif pair in seen:
            why = f"duplicate pair {mid} / {program}"
        elif word == "none found" and pair in registered:
            why = "none found conflicts with models/drafters.json"
        elif word == "published" and program in HELPER_PROGRAMS and pair not in registered and not note:
            why = "published needs a pair in models/drafters.json or a note explaining why it has none"
        elif word == "did not run here" and not note:
            why = "did not run here needs a note saying what happened"
        else:
            seen.add(pair)
            continue
        raise ValueError(f"{path}:{n}: {why}")
    return len(seen)


def where(source, name=""):
    """"inside" or "beside" for an open model file, None for one without a helper model."""
    if source.read(0, 8) == b"LITERTLM":
        return "inside" if any("mtp_drafter" in str(value).lower() for section in model_bits.litertlm_sections(source)
                               for value in section["items"].values()) else None
    _, values = model_bits.gguf_facts(model_bits.Cursor(source))
    if not name and isinstance(source, model_bits.LocalFile):
        name = source.fh.name
    arch = values.get("general.architecture") or ""
    if arch.endswith("-assistant") or arch == "dflash" or Path(name).name.startswith("mtp-"):
        return "beside"
    return "inside" if values.get(f"{arch}.nextn_predict_layers") else None


SPEC_TYPES = ("draft-mtp", "draft-dspark", "draft-dflash2")


def gguf_address(target, name):
    """A sibling file or OWNER/NAME/FILE in another repository."""
    if not re.fullmatch(r"(?:(?:[\w.-]+/){2})?[\w.-]+\.gguf", name) or {"..", "."}.intersection(name.split("/")):
        raise ValueError("drafter-file= needs FILE.gguf or OWNER/NAME/FILE.gguf")
    repo, _, file = name.rpartition("/")
    return repo or target, file


def gguf_bits(name):
    found = re.search(r"(?:^|[._-])(?:I?Q|BF|F)([0-9]+)", name, re.I)
    return int(found[1]) if found else None


def gguf_helper(target, name, table=None, model_file=None):
    repo, file = gguf_address(target, name)
    entries = (load_table() if table is None else table).get("llama.cpp", {}).get(target, {})
    entry = entries.get(name, {})
    if entry.get("where") != "beside":
        raise ValueError(f"drafter-file={name}: not a helper model in models/drafters.json (python3 scripts/drafters.py add llama.cpp {target} {name})")
    if (type(entry.get("bytes")) is not int or entry["bytes"] <= 0 or not re.fullmatch("[0-9a-f]{40}", entry.get("revision", ""))
            or not re.fullmatch("[0-9a-f]{64}", entry.get("sha256", ""))):
        raise ValueError(f"{name}: Mac needs the helper's size, revision and sha256. Run python3 scripts/drafters.py add llama.cpp {target} {name}")
    if entry.get("specType", "draft-mtp") not in SPEC_TYPES or ("draftMax" in entry and
            (type(entry["draftMax"]) is not int or entry["draftMax"] < 1)):
        raise ValueError(f"{name}: invalid specType or draftMax in models/drafters.json")
    if repo == target and model_file and name.startswith("mtp-") and (bits := gguf_bits(model_file)):
        # The closest number of bits among the registered siblings, as in find_best_sibling.
        distance = {key: abs(width - bits) for key, value in entries.items()
                    if key.startswith("mtp-") and value["where"] == "beside" and (width := gguf_bits(key))}
        if distance and distance.get(name) != min(distance.values()):
            raise ValueError(f"{model_file}: the closest helper is drafter-file={min(distance, key=distance.get)}")
    return dict(entry, repo=repo, file=file, runtime="llama.cpp", shards=1, ref=f"{repo}/{file}", model_id=name)


def mac_gguf(mid):
    """Use the same file and thinking setting as the weekly Mac catalog, including its newer list."""
    import model_list
    models = tracked_models().values()
    if os.environ.get(WEEK_TABLE):
        models = json.loads(Path(os.environ[WEEK_TABLE]).with_name("tracked-models.json").read_text())["models"]
    compiled = model_list.compiled_ids()
    for model in models:
        for file in map(model_list.mac_content, model["files"]):
            if file["runtime"] == "llama.cpp" and model_list.catalog_id(file, compiled) == mid:
                return dict(file, thinking=model["thinking"], model_id=mid)
    raise ValueError(f"no file for llama.cpp {mid} in tracked-models.json")


def mlx_entry(target, helper, revision, runtime="mlx-swift"):
    if not all(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9][A-Za-z0-9._-]*", repo) for repo in (target, helper)):
        raise ValueError("MLX target and helper must each be OWNER/NAME")
    import model_files
    commit, weights, files = model_files.weight_files(helper, "", revision)
    config = model_bits.repo_json(target)
    draft = model_bits.repo_json(helper, revision=commit)
    kind, helper_kind = config.get("model_type", ""), draft.get("model_type", "")
    if runtime == "mlx-swift" and any(t.startswith(("gemma4", "gemma_4")) for t in (kind, helper_kind)):
        raise ValueError("Gemma 4 helpers require MLXVLM and its Gemma 4 target. The Mac program links MLXLLM.")
    qwen = helper_kind in ("qwen3_5_mtp", "qwen3_8_mtp") and kind in (
        "qwen3_5", "qwen3_5_text", "qwen3_5_moe", "qwen3_8", "qwen3_8_text", "qwen3_8_moe")
    dspark = (runtime == "mlx-swift" and kind in ("lfm2", "lfm2_moe") and helper_kind == "qwen3"
              and "Lfm2DSparkDraftModel" in draft.get("architectures", []))
    fits = kind in VLM_MTP_TARGETS.get(helper_kind, ()) if runtime == "mlx-vlm" else qwen or dspark
    if not fits:
        raise ValueError(f"MLX helper model_type {helper_kind!r} is incompatible with {kind!r}")
    config = config.get("text_config", config)
    backbone = draft.get("backbone_hidden_size")
    draft = draft.get("text_config", draft)
    hidden = draft.get("hidden_size")
    if dspark:
        hidden = draft.get("target_hidden_size", hidden)
    if helper_kind in ("gemma4_assistant", "gemma4_unified_assistant"):
        hidden = backbone
    for key, value in (("hidden_size", hidden), ("vocab_size", draft.get("vocab_size"))):
        if type(value) is not int or value <= 0 or value != config.get(key):
            raise ValueError(f"MLX helper {key} {value!r} does not match the target's {config.get(key)!r}")
    return {"where": "beside", "revision": commit, "bytes": sum(f["size"] for f in weights.values()),
            "shards": len(weights), "sha256": model_files.identity(helper, commit, weights, files)["sha256"]}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = ap.add_subparsers(dest="command", required=True)
    add = commands.add_parser("add")
    add.add_argument("runtime", choices=HELPER_PROGRAMS)
    add.add_argument("repo")
    add.add_argument("file")
    add.add_argument("--revision", default="main")
    add.add_argument("--block-size", type=int, help="mlx-vlm: the --draft-block-size that the helper's own page asks for; without it the helper's config decides")
    add.add_argument("--spec-type", choices=SPEC_TYPES)
    add.add_argument("--draft-max", type=int)
    check = commands.add_parser("check")
    check.add_argument("path", nargs="?", type=Path, default=WORDS_FILE)
    args = ap.parse_args(argv)
    if args.command == "check":
        try:
            count = check_words(args.path)
        except (OSError, ValueError) as exc:
            sys.exit(str(exc))
        print(f"OK {args.path}: {count} model and program pairs")
        return
    if args.spec_type or args.draft_max is not None:
        if args.runtime != "llama.cpp":
            ap.error("--spec-type and --draft-max are for llama.cpp")
        if args.draft_max is not None and args.draft_max < 1:
            ap.error("--draft-max must be positive")
    if args.runtime in ("mlx-swift", "mlx-vlm"):
        try:
            entry = mlx_entry(args.repo, args.file, args.revision, args.runtime)
            if args.block_size:
                if args.runtime != "mlx-vlm" or args.block_size < 2:
                    raise ValueError("--block-size is for mlx-vlm, two tokens or more")
                entry["blockSize"] = args.block_size
        except ValueError as exc:
            sys.exit(str(exc))
    else:
        try:
            repo, file = gguf_address(args.repo, args.file) if args.runtime == "llama.cpp" else (args.repo, args.file)
        except ValueError as exc:
            ap.error(str(exc))
        commit, files = model_bits.hub_files(repo, args.revision)
        if file not in files:
            sys.exit(f"{repo} has no file {file} at {commit}")
        info = files[file]
        found = where(model_bits.HubFile(repo, file, commit, info["size"]), file)
        if not found:
            sys.exit(f"{repo} {file}: its header names no helper model")
        entry = {"where": found, "revision": commit, "sha256": info["sha256"]}
        if found == "beside":
            entry["bytes"] = info["size"]
        if args.spec_type:
            entry["specType"] = args.spec_type
        if args.draft_max:
            entry["draftMax"] = args.draft_max
    with open(TABLE, encoding="utf-8") as fh:
        table = json.load(fh)
    table.setdefault(args.runtime, {}).setdefault(args.repo, {})[args.file] = entry
    with open(TABLE, "w", encoding="utf-8") as fh:
        json.dump(table, fh, indent=1, sort_keys=True)
        fh.write("\n")
    print(f"{args.repo} {args.file}: {entry['where']}")


if __name__ == "__main__":
    main()

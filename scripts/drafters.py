#!/usr/bin/env python3
"""Which model files hold a small helper model that guesses the next tokens for the large one (speculative decoding, MTP).

    scripts/drafters.py find [MODEL ...] [--reread] [--write]
    scripts/drafters.py rows [MODEL ...] [--plain] [--helper OWNER/NAME] [--out FILE]
    scripts/drafters.py add litert-lm litert-community/gemma-4-E2B-it-litert-lm gemma-4-E2B-it.litertlm [--mode adaptive]
    scripts/drafters.py add llama.cpp unsloth/gemma-4-E2B-it-GGUF mtp-gemma-4-E2B-it.gguf
    scripts/drafters.py add llama.cpp unsloth/Qwen3.5-2B-MTP-GGUF Qwen3.5-2B-Q4_0.gguf --model qwen3.5-2b --draft-max 6
    scripts/drafters.py add mlx-swift mlx-community/Qwen3.5-4B-4bit mlx-community/Qwen3.5-4B-MTP-4bit
    scripts/drafters.py check

The find command looks for compatible helpers and reports other accounts for review. Only --write changes the lists.
The rows command writes a Mac list for the named models or for all models with a helper.
The add command reads the header of a file on the Hub and writes its line into models/drafters.json. A file without a helper is refused.
The list check (scripts/validate_cells.py) asks this table for every row with drafter=.
The check command reads models/helper-words.tsv and models/card-languages.tsv, the dated words that the two pages show.

    {runtime: {repository: {file: {"where": "inside" or "beside", "revision": commit, "sha256": of the file}}}}

inside: the model's own file holds the helper (a .litertlm section named tf_lite_mtp_drafter; a GGUF with a positive draft layer count and .nextn. tensors).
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
import tempfile
from urllib.parse import urlsplit

from bench_common import HELPER_PROGRAMS, HELPER_QUESTIONS, atomic_write, logical_model
import model_bits

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TABLE = os.path.join(ROOT, "models", "drafters.json")
WORDS_FILE = Path(ROOT, "models", "helper-words.tsv")
LANGUAGES_FILE = Path(ROOT, "models", "card-languages.tsv")
LANGUAGE_COLUMNS = ("model", "japanese", "day", "source")
OMITTED_FILE = Path(ROOT, "models", "helper-tools-left-out.tsv")
WORD_COLUMNS = ("model", "program", "word", "day", "source", "note")
OWN_FILES = "mlboydaisuke/"      # files converted for this benchmark
PROGRAMS = {*HELPER_PROGRAMS, "core-ai", "executorch", "onnxruntime-genai"}
WORDS = {"published", "other tool only", "none found", "did not run here"}
NOT_LOOKED = "not looked at yet"
WEEK_TABLE = "BENCH_WEEK_MAC_DRAFTER_TABLE"
# mlx-vlm 0.8.6 models with rollback_speculative_cache, and the text MTP families used here.
SWIFT_QWEN = {"qwen3_5", "qwen3_5_text", "qwen3_5_moe", "qwen3_8", "qwen3_8_text", "qwen3_8_moe"}
SWIFT_LFM = {"lfm2", "lfm2_moe"}
VLM_ROLLBACK = {"gemma4", "lfm2", "llama", "qwen3", "qwen3_5"}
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


def extra_ggufs(table):
    for repo, entries in table.get("llama.cpp", {}).items():
        for file, entry in entries.items():
            if entry.get("where") == "inside" and entry.get("model") in tracked_models():
                yield dict(entry, repo=repo, file=file, runtime="llama.cpp")


@lru_cache(None)
def inside_models():
    """The tracked model of each extra GGUF, by its exact repository and file; none in a checkout without the list."""
    try:
        return {(f["repo"], f["file"]): f["model"] for f in extra_ggufs(load_table())}
    except FileNotFoundError:
        return {}


def tracked_id(artifact, file="", label=""):
    """Find the model of a recorded file or a repository in drafters.json."""
    import model_files
    names, files = model_index()
    repo = "/".join(artifact.split("/")[:2])
    name = Path(file).name.removeprefix(repo.replace("/", "_") + "_")     # on a phone the file's name begins with the repository
    if mid := inside_models().get((repo, name)):
        return mid
    repo = repo.lower()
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


@lru_cache(None)
def load_languages():
    return {mid: japanese for _, (mid, japanese, _, _) in tsv_rows(LANGUAGES_FILE, LANGUAGE_COLUMNS)}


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


def registrations(table):
    """Resolve each helper against its target files, including shared repositories."""
    for program, repos in table.items():
        for repo, entries in repos.items():
            for key, entry in entries.items():
                for target in entry.get("targets", [key]):
                    yield tracked_id(repo, target), program, repo, key, entry


def registered_models(table):
    return {mid for mid, *_ in registrations(table) if mid}


def dated_rows(path, columns):
    day, source = columns.index("day"), columns.index("source")
    for n, row in tsv_rows(path, columns):
        if row[0] not in tracked_models():
            raise ValueError(f"{path}:{n}: unknown model {row[0]!r}")
        if not _is_day(row[day]):
            raise ValueError(f"{path}:{n}: day must be a date in YYYY-MM-DD form")
        if not _source_exists(row[source]):
            raise ValueError(f"{path}:{n}: source must be a public address or a repository file")
        yield n, row


def language_rows():
    rows = {}
    for n, row in dated_rows(LANGUAGES_FILE, LANGUAGE_COLUMNS):
        mid, japanese, _, _ = row
        if japanese not in ("yes", "no", "no list"):
            raise ValueError(f"{LANGUAGES_FILE}:{n}: unknown word {japanese!r}")
        if mid in rows:
            raise ValueError(f"{LANGUAGES_FILE}:{n}: duplicate model {mid}")
        rows[mid] = row
    return rows


def check_words(path):
    registered = {(mid, program) for mid, program, *_ in registrations(load_table(TABLE))}
    seen = set()
    for n, (mid, program, word, _, _, note) in dated_rows(path, WORD_COLUMNS):
        pair = mid, program
        if program not in PROGRAMS:
            why = f"unknown program {program!r}"
        elif word not in WORDS:
            why = f"unknown word {word!r}"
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


def helper_header(source, name):
    """Return the GGUF metadata and the location of the helper, if any."""
    if source.read(0, 8) == b"LITERTLM":
        return {}, model_bits.litertlm_helper(source, model_bits.litertlm_sections(source))
    cursor = model_bits.Cursor(source)
    count, values = model_bits.gguf_facts(cursor)
    return values, model_bits.gguf_where(values, name, model_bits.gguf_tensors(cursor, count))


def where(source, name=""):
    """Whether the file holds a helper inside, is a separate helper, or neither."""
    return helper_header(source, name or model_bits.source_name(source))[1]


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


def gguf_distance(name, bits):
    width = gguf_bits(name)
    return abs(width - bits) if width and bits else float("inf")


def check_gguf(entry, target, name):
    if (type(entry.get("bytes")) is not int or entry["bytes"] <= 0 or not re.fullmatch("[0-9a-f]{40}", entry.get("revision", ""))
            or not re.fullmatch("[0-9a-f]{64}", entry.get("sha256", ""))):
        model = f" --model {entry['model']}" if entry.get("model") else ""
        raise ValueError(f"{name}: Mac needs the helper's size, revision and sha256. Run python3 scripts/drafters.py add llama.cpp {target} {name}{model}")
    if entry.get("specType", "draft-mtp") not in SPEC_TYPES or ("draftMax" in entry and
            (type(entry["draftMax"]) is not int or entry["draftMax"] < 1)):
        raise ValueError(f"{name}: invalid specType or draftMax in models/drafters.json")


def applies(entry, file):
    return entry["where"] == "beside" and (not file or "targets" not in entry or file in entry["targets"])


def gguf_helper(target, name, table=None, model_file=None):
    repo, file = gguf_address(target, name)
    entries = (load_table() if table is None else table).get("llama.cpp", {}).get(target, {})
    entry = entries.get(name, {})
    if not entry or not applies(entry, model_file):
        raise ValueError(f"drafter-file={name}: not a helper model in models/drafters.json (python3 scripts/drafters.py add llama.cpp {target} {name})")
    check_gguf(entry, target, name)
    if repo == target and model_file and name.startswith("mtp-") and (bits := gguf_bits(model_file)):
        # The closest number of bits among the registered siblings, as in find_best_sibling.
        distance = {key: gguf_distance(key, bits) for key, value in entries.items()
                    if key.startswith("mtp-") and applies(value, model_file) and gguf_bits(key)}
        if distance and distance.get(name) != min(distance.values()):
            raise ValueError(f"{model_file}: the closest helper is drafter-file={min(distance, key=distance.get)}")
    return dict(entry, repo=repo, file=file, runtime="llama.cpp", shards=1, ref=f"{repo}/{file}", model_id=name)


def inside_gguf(mid, listed, models, table):
    """Resolve only a Mac drafter pair. A helper-only file never enters the weekly list."""
    if listed:
        model, file = listed
        repo, name = file["repo"], file["file"]
    else:
        if mid.count("/") != 2:
            raise ValueError("Mac llama.cpp needs drafter-file=FILE.gguf or a model file with a helper inside")
        repo, name = gguf_address("", mid.removesuffix(".gguf") + ".gguf")
    entry = table.get("llama.cpp", {}).get(repo, {}).get(name, {})
    add = f"python3 scripts/drafters.py add llama.cpp {repo} {name}"
    if entry.get("where") != "inside":
        raise ValueError(f"{name} holds no helper model by models/drafters.json ({add})")
    if listed and "bytes" not in entry:
        entry = dict(entry, bytes=file.get("bytes"))
    check_gguf(entry, repo, name)
    if entry.get("specType", "draft-mtp") != "draft-mtp":
        raise ValueError(f"{name}: a helper inside the model file needs draft-mtp")
    if not listed:
        model = next((m for m in models if m["id"] == entry.get("model")), None)
        if not model:
            raise ValueError(f"{name} needs a model from tracked-models.json ({add} --model ID)")
    return model, dict(entry, repo=repo, file=name, runtime="llama.cpp", shards=1)


def mac_gguf(mid, *, inside=False, table=None):
    """The file as the weekly Mac catalog has it, including its newer list. No program thinks in these rows (RunConditions.noThoughts)."""
    import model_list
    models = tracked_models().values()
    if os.environ.get(WEEK_TABLE):
        models = json.loads(Path(os.environ[WEEK_TABLE]).with_name("tracked-models.json").read_text())["models"]
    compiled = model_list.compiled_ids()
    listed = next(((model, file) for model in models for file in map(model_list.mac_content, model["files"])
                   if file["runtime"] == "llama.cpp" and model_list.catalog_id(file, compiled) == mid), None)
    if inside:
        listed = inside_gguf(mid, listed, models, load_table() if table is None else table)
    if not listed:
        raise ValueError(f"no file for llama.cpp {mid} in tracked-models.json")
    model, file = listed
    return dict(file, thinking=False, model_id=mid)


def mac_pair(mid, helper=None, table=None):
    file = mac_gguf(mid, inside=not helper, table=table)
    if not helper:
        return (file,)
    return file, gguf_helper(file["repo"], helper, table, file["file"])


def vlm_dspark(draft):
    """The three layouts read by mlx-vlm 0.8.6's DSparkConfig.from_dict."""
    architectures = draft.get("architectures") or []
    return (draft.get("speculators_model_type") == "dspark" or draft.get("model_type") == "dspark"
            or "Qwen3DSparkModel" in architectures or "Lfm2DSparkDraftModel" in architectures
            or (draft.get("dflash_config") or {}).get("projector_type") == "dspark")


def check_mlx_address(target, helper):
    if not all(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9][A-Za-z0-9._-]*", repo) for repo in (target, helper)):
        raise ValueError("MLX target and helper must each be OWNER/NAME")


def mlx_entry(target, helper, revision, runtime="mlx-swift"):
    import model_files
    import model_list
    check_mlx_address(target, helper)
    commit, weights, files = model_files.weight_files(helper, "", revision)
    listed = next((model_list.mac_content(f)["revision"] for model in tracked_models().values() for f in model["files"]
                   if f["runtime"] == "mlx-swift" and f["repo"] == target), "main")
    check_mlx(model_bits.repo_json(target, revision=listed), model_bits.repo_json(helper, revision=commit), runtime)
    return mlx_record(helper, commit, weights, files)


def mlx_kinds(kind, draft, runtime):
    helper_kind = draft.get("model_type", "")
    if runtime == "mlx-swift" and any(t.startswith(("gemma4", "gemma_4")) for t in (kind, helper_kind)):
        raise ValueError("Gemma 4 helpers require MLXVLM and its Gemma 4 target. The Mac program links MLXLLM.")
    qwen = helper_kind in ("qwen3_5_mtp", "qwen3_8_mtp") and kind in SWIFT_QWEN
    swift_dspark = (runtime == "mlx-swift" and kind in SWIFT_LFM and helper_kind == "qwen3"
                    and "Lfm2DSparkDraftModel" in draft.get("architectures", []))
    dspark = runtime == "mlx-vlm" and vlm_dspark(draft)
    fits = kind in VLM_MTP_TARGETS.get(helper_kind, ()) if runtime == "mlx-vlm" else qwen or swift_dspark
    if not dspark and not fits:
        raise ValueError(f"MLX helper architecture {helper_kind!r} is incompatible with {kind!r}")
    return swift_dspark, dspark


class DimensionMismatch(ValueError):
    """The helper fits the architecture but has different dimensions."""


def check_mlx(config, draft, runtime):
    kind = config.get("model_type", "")
    swift_dspark, dspark = mlx_kinds(kind, draft, runtime)
    if dspark:
        draft = {**(draft.get("transformer_layer_config") or {}), **draft}
    config = config.get("text_config", config)
    helper_kind, backbone = draft.get("model_type"), draft.get("backbone_hidden_size")
    draft = draft.get("text_config", draft)
    hidden = draft.get("hidden_size")
    if swift_dspark:
        hidden = draft.get("target_hidden_size", hidden)
    if helper_kind in ("gemma4_assistant", "gemma4_unified_assistant"):
        hidden = backbone
    for key, value in (("hidden_size", hidden), ("vocab_size", draft.get("vocab_size"))):
        if type(value) is not int or value <= 0 or value != config.get(key):
            field = "embedding length (hidden size)" if key == "hidden_size" else "vocabulary size"
            if dspark:
                raise DimensionMismatch(f"The DSpark helper's {field} is {value!r} but the model's is {config.get(key)!r}.")
            raise DimensionMismatch(f"MLX helper {key} {value!r} does not match the target's {field} of {config.get(key)!r}")
    if dspark:
        metadata = draft.get("dflash_config") or {}
        depth = config.get("num_hidden_layers")
        expected = metadata.get("num_target_layers", draft.get("num_target_layers"))
        if expected is not None and expected != depth:
            raise ValueError(f"DSpark needs {expected} target layers but this model has {depth}.")
        layers = metadata.get("target_layer_ids", draft.get("target_layer_ids", draft.get("aux_hidden_state_layer_ids", [])))
        if type(depth) is not int or depth < 1:
            raise ValueError("The target model must give its number of layers.")
        if not isinstance(layers, list) or any(type(i) is not int or i < 0 or i >= depth for i in layers):
            raise ValueError("DSpark names a layer outside this model's range.")
        if kind not in VLM_ROLLBACK:
            raise ValueError(f"mlx-vlm 0.8.6 cannot take back guessed tokens for {kind!r}.")


def mlx_record(helper, commit, weights, files):
    import model_files
    return {"where": "beside", "revision": commit, "bytes": sum(f["size"] for f in weights.values()),
            "shards": len(weights), "sha256": model_files.identity(helper, commit, weights, files)["sha256"]}


def row_target(program, files, table, helper, plain, fastest=None):
    """A file with a helper, its separate helper if any, and the mode to pair with off.
    The program's fastest file in the model list comes first, then the lightest that others published, then the lightest
    made for this benchmark. A GGUF under 4 bits comes last."""
    candidates = sorted(files, key=lambda f: (f"{f['repo']}/{f['file']}".rstrip("/") != fastest,
                                              (gguf_bits(f["file"]) or 4) < 4, f["repo"].startswith(OWN_FILES), f["bytes"]))
    for file in candidates:
        repo, name = file["repo"], file["file"]
        entries = table.get(program, {}).get(repo, {})
        entry = entries.get(name, {})
        if entry.get("where") == "inside":
            adaptive = program == "litert-lm" and entry.get("mode") == "adaptive"
            return file, None, "adaptive" if adaptive else "on"
        beside = [key for key, value in entries.items() if applies(value, name)]
        if program == "llama.cpp":
            for key in beside:
                try:
                    gguf_helper(repo, key, table, name)
                except ValueError:
                    if key == beside[-1]:
                        raise
                else:
                    return file, key, "on"
        elif beside and program in ("mlx-swift", "mlx-vlm"):
            if len(beside) == 1:
                return file, beside[0], "on"
            if helper not in beside:
                raise ValueError(f"{program} has several helpers for {repo} ({', '.join(beside)}). Choose one with --helper OWNER/NAME.")
            return file, helper, "on"
    if plain and candidates:
        return candidates[0], None, None


def question_rows(targets, question, turn):
    order = list(targets)
    first = turn % len(order)
    for program in order[first:] + order[:first]:
        target, revision, helper, mode = targets[program]
        row = f"mac {program} {target} {question} runs=4"
        if program == "mlx-vlm":
            row += f" revision={revision}"
        else:
            row += " context-tokens=2048"
            if question == "short-chat" and program != "llama.cpp":
                row += " context-was=672"
        if helper:
            row += f" drafter-file={helper}"
        if mode:
            for half in (("off", mode) if turn % 2 else (mode, "off")):
                yield f"{row} drafter={half}"
        else:
            yield row


def mac_rows(args, table, programs=None):
    import model_list
    compiled = model_list.compiled_ids()
    models = tracked_models()
    extra = defaultdict(list)
    for file in extra_ggufs(table):
        extra[file["model"]].append(file)
    yield "# Mac runs with and without a helper model that guesses the next tokens for the large model to check."
    yield "# Across six questions the programs take turns going first, and each pair swaps the order of its two runs."
    turn = 0
    for mid in args.models or models:
        if mid not in models:
            raise ValueError(f"Unknown model {mid!r}.")
        files = defaultdict(list)
        for file in map(model_list.mac_content, models[mid]["files"]):
            files[file["runtime"]].append(file)
        files["llama.cpp"].extend(extra[mid])
        targets = {}
        for program in HELPER_PROGRAMS:
            if programs is not None and program not in programs:
                continue
            runtime = "mlx-swift" if program == "mlx-vlm" else program
            fastest = (models[mid].get("fastest") or {}).get(runtime, {}).get("ref")
            choice = row_target(program, files[runtime], table, args.helper, args.plain and program != "mlx-vlm", fastest)
            if choice:
                file, helper, mode = choice
                targets[program] = model_list.catalog_id(file, compiled), file.get("revision"), helper, mode
        paired = any(mode for _, _, _, mode in targets.values())
        if not args.models and not paired:
            continue
        if not targets or (programs is not None and not paired):
            raise ValueError(f"{mid} has no registered helper for a Mac program.")
        yield ""
        yield f"# {mid}"
        for program in HELPER_PROGRAMS:
            if program not in targets and (programs is None or program in programs):
                word = helper_word(mid, program)
                yield f"# {program} omitted: {word}" + (", not registered in models/drafters.json" if word.startswith("published") else "")
        for question in HELPER_QUESTIONS:
            yield from question_rows(targets, question, turn)
            turn += 1


def write_rows(args):
    import validate_cells
    table = load_table()
    output = atomic_write(args.out, encoding="utf-8") if args.out else tempfile.NamedTemporaryFile(mode="w+", encoding="utf-8")
    with output as fh:
        for line in mac_rows(args, table):
            print(line, file=fh)
        fh.flush()
        errors, _ = validate_cells.validate_file(fh.name, drafter_table=table)
        if errors:
            raise ValueError("\n".join(errors))
        if not args.out:
            fh.seek(0)
            sys.stdout.write(fh.read())


def save_table(table):
    with atomic_write(TABLE, encoding="utf-8") as fh:
        json.dump(table, fh, indent=1, sort_keys=True)
        fh.write("\n")


def file_entry(program, location, revision, sha, size):
    entry = dict(where=location, revision=revision, sha256=sha)
    if program == "llama.cpp":
        entry["bytes"] = size
    return entry


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = ap.add_subparsers(dest="command", required=True)
    find = commands.add_parser("find", help="look for Mac helpers on the Hub")
    find.add_argument("models", metavar="MODEL", nargs="*", help="tracked model id (default: all active models)")
    find.add_argument("--write", action="store_true", help="save the helpers, their publication dates and model card languages")
    find.add_argument("--reread", action="store_true", help="read listed GGUF and LiteRT-LM headers and model cards again")
    rows = commands.add_parser("rows", help="write a Mac list with and without a helper model")
    rows.add_argument("models", metavar="MODEL", nargs="*", help="tracked model id (default: all models with a helper)")
    rows.add_argument("--plain", action="store_true", help="also run LiteRT-LM, MLX and llama.cpp where they have no registered helper")
    rows.add_argument("--helper", metavar="OWNER/NAME", help="choose between several MLX helpers for one file")
    rows.add_argument("--out", metavar="FILE", help="write the list here instead of printing it")
    add = commands.add_parser("add")
    add.add_argument("runtime", choices=HELPER_PROGRAMS)
    add.add_argument("repo")
    add.add_argument("file")
    add.add_argument("--revision", default="main")
    add.add_argument("--mode", choices=("on", "adaptive"), help="the mode the LiteRT-LM file's page recommends")
    add.add_argument("--block-size", type=int, help="mlx-vlm: the --draft-block-size that the helper's own page asks for; without it the helper's config decides")
    add.add_argument("--spec-type", choices=SPEC_TYPES)
    add.add_argument("--draft-max", type=int)
    add.add_argument("--model", help="tracked model id for an unlisted GGUF with a helper inside")
    check = commands.add_parser("check")
    check.add_argument("path", nargs="?", type=Path, default=WORDS_FILE)
    args = ap.parse_args(argv)
    if args.command in ("rows", "check", "find"):
        try:
            if args.command == "find":
                from helper_search import find_helpers
                # Share the rules and table paths without importing this script a second time.
                return find_helpers(args, sys.modules[__name__])
            if args.command == "rows":
                return write_rows(args)
            count = check_words(args.path)
            missing = registered_models(load_table(TABLE)) - language_rows().keys()
            if missing:
                raise ValueError(f"{LANGUAGES_FILE}: missing models: {', '.join(sorted(missing))}")
        except (OSError, ValueError) as exc:
            sys.exit(str(exc))
        print(f"OK {args.path}: {count} model and program pairs")
        return
    if args.mode and args.runtime != "litert-lm":
        ap.error("--mode is for LiteRT-LM only")
    if args.model is not None and (args.runtime != "llama.cpp" or args.model not in tracked_models()):
        ap.error("--model needs a llama.cpp model id from tracked-models.json")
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
        entry = file_entry(args.runtime, found, commit, info["sha256"], info["size"])
        if args.mode:
            entry["mode"] = args.mode
        if args.runtime == "llama.cpp":
            if found == "inside" and (repo != args.repo or args.spec_type not in (None, "draft-mtp")):
                ap.error("a helper inside the file needs its own repository and draft-mtp")
            if args.model:
                if found != "inside":
                    ap.error("--model is for a helper inside the model file")
                entry["model"] = args.model
        if args.spec_type:
            entry["specType"] = args.spec_type
        if args.draft_max:
            entry["draftMax"] = args.draft_max
    table = load_table(TABLE)
    table.setdefault(args.runtime, {}).setdefault(args.repo, {})[args.file] = entry
    save_table(table)
    print(f"{args.repo} {args.file}: {entry['where']}")


if __name__ == "__main__":
    sys.exit(main())

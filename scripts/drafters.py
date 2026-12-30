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
SWIFT_QWEN = {"qwen3_5", "qwen3_5_text", "qwen3_5_moe", "qwen3_8", "qwen3_8_text", "qwen3_8_moe"}
SWIFT_LFM = {"lfm2", "lfm2_moe"}
MLX_LABELS = {"mtp": "MTP", "dspark": "DSpark", "dflash": "DFlash", "dflash2": "DFlash2"}
# mlx-vlm 0.8.6 language models with layer capture and rollback_speculative_cache.
VLM_ROLLBACK = {
    "gemma4", "gemma4_unified", "lfm2", "lfm2_moe", "lfm2_vl", "lfm2-vl", "llama", "mistral", "iquestcoder", "nanbeige",
    "qwen3", "internvl", "oxr", "mage_vl", "llava_onevision2", "qwen3_5", "qwen3_5_text", "qwen3_5_moe", "qwen3_5_moe_text",
    "minicpmv4_6", "minicpmv4_7", "clef", "prism_hadamard_qwen35", "qwen4_exp", "qwen4", "qwen4_text", "qwen4_moe", "qwen4_moe_text",
    "deepseek_v41", "inkling2", "inkling2_loop", "kimi_k3", "laguna", "minicpm5_moe", "minimax_m3", "minimax_m3_vl",
    "mistral3", "mistral_large4", "muse_glimmer", "nemotron_h", "nemotron_h_puzzle", "nemotron_h_nano_omni",
    "nemotron_h_omni", "nemotronh_nano_omni_reasoning_v3", "ricursive",
}
VLM_MTP_TARGETS = {
    "qwen3_5_mtp": {"qwen3_5", "qwen3_5_text", "qwen3_5_moe", "qwen3_5_moe_text"},
    "gemma4_assistant": {"gemma4"},
    "gemma4_unified_assistant": {"gemma4_unified"},
    "qwen4_exp_mtp": {"qwen4_exp", "qwen4_moe", "qwen4_moe_text"},
    "bailing_hybrid_mtp": {"bailing_hybrid"},
    "deepseek_v4_mtp": {"deepseek_v4"},
    "ernie5_5_mtp": {"ernie5_5_moe"},
    "glm5_next_mtp": {"glm5_next"},
    "glm_moe_dsa_mtp": {"glm_moe_dsa"},
    "granite_docling_mtp": {"granite_docling"},
    "hy_v4_mtp": {"hy_v4"},
    "inkling_mtp": {"inkling", "inkling_mm_model"},
    "mellum_mtp": {"mellum"},
    "mistral5_mtp": {"mistral5"},
    "nemotron_h_mtp": {"nemotron_h", "nemotron_h_puzzle", "nemotron_h_nano_omni", "nemotron_h_omni", "nemotronh_nano_omni_reasoning_v3"},
}
VLM_DSPARK_TARGETS = {
    "deepseek_v4_dspark": {"deepseek_v4"},
    "deepseek_v41_dspark": {"deepseek_v41"},
    "inkling2_dspark": {"inkling2", "inkling2_loop"},
    "mistral_large4_dspark": {"mistral_large4"},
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


def check_first(program, repo, entries):
    first = None
    for key, entry in entries.items():
        if "first" not in entry:
            continue
        url = entry["first"]
        if program not in ("mlx-swift", "mlx-vlm") or entry.get("where") != "beside":
            raise ValueError("first is for MLX helpers only")
        if not isinstance(url, str) or not url.startswith("https://") or not _source_exists(url):
            raise ValueError(f"{program} {repo} {key}: first needs an https address")
        if first is not None:
            raise ValueError(f"{program} {repo}: two helpers marked first: {first}, {key}")
        first = key
    return first


def check_revisions(table):
    """Both MLX programs read a helper from one folder, so every entry of its repository needs the same revision."""
    seen = {}
    for program in ("mlx-swift", "mlx-vlm"):
        for repo, entries in table.get(program, {}).items():
            for helper, entry in entries.items():
                if not isinstance(entry.get("revision"), str) or not re.fullmatch("[0-9a-f]{40}", entry["revision"]):
                    raise ValueError(f"{program} {repo} {helper}: missing or invalid revision")
                name, revision = seen.setdefault(helper, (f"{program} {repo}", entry["revision"]))
                if revision != entry.get("revision"):
                    raise ValueError(f"{helper} has two revisions: {revision} ({name}) and {entry.get('revision')} ({program} {repo})")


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
        elif word in ("none found", "other tool only") and pair in registered:
            why = f"{word} conflicts with models/drafters.json"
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
    if runtime == "mlx-swift":
        if any(t.startswith(("gemma4", "gemma_4")) for t in (kind, helper_kind)):
            raise ValueError("Gemma 4 helpers require MLXVLM and its Gemma 4 target. The Mac program links MLXLLM.")
        if helper_kind in ("qwen3_5_mtp", "qwen3_8_mtp") and kind in SWIFT_QWEN:
            return "mtp"
        if kind in SWIFT_LFM and helper_kind == "qwen3" and "Lfm2DSparkDraftModel" in draft.get("architectures", []):
            return "dspark"
    else:
        # mlx_vlm/utils.py get_model_type dispatches before the round loop is chosen.
        spec = draft.get("speculators_model_type")
        helper_kind = (helper_kind or spec or "").lower()
        architectures = draft.get("architectures") or []
        metadata = draft.get("dflash_config")
        if not helper_kind or draft.get("model_file") or "eagle3" in (helper_kind, spec) or any("eagle3" in a.lower() for a in architectures):
            raise ValueError(f"Missing or incompatible mlx-vlm helper architecture {helper_kind!r}")
        if "DFlash2DraftModel" in architectures:
            if not isinstance(metadata, dict):
                raise ValueError("DFlash2 needs a dflash_config object")
            return "dflash2"
        if metadata is not None and not isinstance(metadata, dict):
            raise ValueError("DFlash and DSpark need a dflash_config object")
        if "Gemma4DSparkModel" in architectures:
            return "dspark"
        if "Qwen3DSparkModel" in architectures or spec == "dspark":
            helper_kind = "dspark"
        elif metadata is not None:
            rank = draft.get("markov_rank") or metadata.get("markov_rank") or 0
            helper_kind = "dspark" if metadata.get("projector_type") == "dspark" or int(rank) > 0 else helper_kind + "_dflash"
        elif helper_kind in ("dspark", "qwen3_dspark"):
            raise ValueError("DSpark needs a dflash_config object")
        if helper_kind == "dspark":
            if (metadata or {}).get("projector_type") not in (None, "dspark"):
                raise ValueError("Incompatible DSpark projector")
            return "dspark"
        if helper_kind == "laguna_dflash" and draft.get("model_type") == "laguna":
            return "dflash"
        if helper_kind in ("qwen3_dflash", "gemma4_dflash", "muse_glimmer_assistant"):
            return "dflash"
        if helper_kind == "gemma4_dspark" or kind in VLM_DSPARK_TARGETS.get(helper_kind, ()):
            return "dspark"
        if kind in VLM_MTP_TARGETS.get(helper_kind, ()):
            return "mtp"
    raise ValueError(f"MLX helper architecture {helper_kind!r} is incompatible with {kind!r}")


class DimensionMismatch(ValueError):
    """The helper fits the architecture but has different dimensions."""


def check_mlx(config, draft, runtime):
    kind = config.get("model_type", "")
    algorithm = mlx_kinds(kind, draft, runtime)
    label = MLX_LABELS[algorithm]
    if runtime == "mlx-vlm" and algorithm == "dspark":
        draft = {**(draft.get("transformer_layer_config") or {}), **draft}
    config = config.get("text_config") or config
    helper_kind = draft.get("model_type")
    text = draft
    if algorithm == "mtp" or runtime == "mlx-swift" or helper_kind in VLM_DSPARK_TARGETS:
        text = draft.get("text_config", draft)
    hidden = text.get("hidden_size")
    if runtime == "mlx-swift" and algorithm == "dspark":
        hidden = text.get("target_hidden_size", hidden)
    if runtime == "mlx-vlm" and algorithm == "mtp":
        hidden = draft.get("backbone_hidden_size") or draft.get("target_hidden_size") or hidden
    for key, value in (("hidden_size", hidden), ("vocab_size", text.get("vocab_size"))):
        if type(value) is not int or value <= 0 or value != config.get(key):
            field = "embedding length (hidden size)" if key == "hidden_size" else "vocabulary size"
            raise DimensionMismatch(f"MLX {label} helper {key} {value!r} does not match the target's {field} of {config.get(key)!r}")
    if runtime == "mlx-swift":
        return
    if algorithm == "mtp":
        fields = {
            "qwen4_exp_mtp": ("hc_count",),
            "bailing_hybrid_mtp": ("num_hidden_layers",),
            "ernie5_5_mtp": ("num_hidden_layers", "hc_mult", "n_routed_experts"),
            "hy_v4_mtp": ("num_attention_heads", "qk_nope_head_dim", "v_head_dim", "kv_lora_rank", "n_routed_experts", "moe_intermediate_size"),
        }
        for key in fields.get(helper_kind, ()):
            if config.get(key) != text.get(key):
                raise DimensionMismatch(f"MTP helper {key} does not match the target")
        return

    check_vlm_layers(kind, config, draft, algorithm)


def check_vlm_layers(kind, config, draft, algorithm):
    # A block drafter's own layer count need not equal the target's depth.
    label = MLX_LABELS[algorithm]
    helper_kind = draft.get("model_type")
    metadata = {**draft, **(draft.get("dflash_config") or {})}
    depth = config.get("num_hidden_layers")
    if type(depth) is not int or depth < 1:
        raise ValueError(f"The target model must give its number of layers for {label}.")
    expected = metadata.get("num_target_layers")
    layers = metadata.get("target_layer_ids", None if algorithm == "dspark" else [1, 8, 15, 22, 29])
    if algorithm == "dflash2":
        if expected is None:
            expected = draft.get("num_target_layers")
        for key in ("block_size", "conv_kernel_size", "conv_group_size", "selector_rank", "selector_top_k"):
            if type(metadata.get(key)) is not int or metadata[key] <= 0:
                raise ValueError(f"DFlash2 needs a positive {key}.")
        if config["hidden_size"] % metadata["conv_group_size"]:
            raise ValueError("DFlash2 conv_group_size must divide the hidden size.")
        if metadata["selector_top_k"] > config["vocab_size"] or not 0 <= metadata.get("mask_token_id", 248070) < config["vocab_size"]:
            raise ValueError("DFlash2 selector or mask is outside the vocabulary.")
        block = metadata.get("runtime_block_size", min(5, metadata["block_size"]))
        if block is not None and (type(block) is not int or not 2 <= block <= metadata["block_size"]):
            raise ValueError("DFlash2 runtime_block_size must be between 2 and block_size.")
        if draft.get("is_causal") or draft.get("hidden_act", "silu") != "silu":
            raise ValueError("DFlash2 needs noncausal blocks and SiLU.")
    elif helper_kind in VLM_DSPARK_TARGETS:
        text = draft.get("text_config") or {}
        expected = text.get("num_hidden_layers")
        mtp = text.get("mtp_config") or {}
        if helper_kind == "mistral_large4_dspark":
            layers = [int(i) for i in mtp.get("target_activation_layers", "").split(",")]
        elif helper_kind == "inkling2_dspark":
            layers = mtp.get("target_layer_ids")
            loop = config.get("loop_config") or {}
            if any(text.get(k) != config.get(k) for k in ("model_type", "loop_config", "num_hidden_layers")):
                raise ValueError("DSpark needs the matching Inkling 2 model.")
            # This model can also tap the state after the last layer visit.
            visits = depth + (loop["core_end"] - loop["core_start"]) * (loop["num_passes"] - 1) if loop else depth
            if not layers or layers[-1] != visits:
                raise ValueError("DSpark needs the last Inkling 2 layer visit.")
            expected = depth = visits + 1
        else:
            layers = layers or text.get("dspark_target_layer_ids")
    elif algorithm == "dspark":
        if helper_kind == "gemma4_dspark" or "Gemma4DSparkModel" in (draft.get("architectures") or []):
            if expected is None:
                raise ValueError("Gemma 4 DSpark needs the target depth.")
        elif draft.get("dflash_config") is None:
            layers = draft.get("aux_hidden_state_layer_ids", layers)
    elif helper_kind == "muse_glimmer_assistant":
        if kind != "muse_glimmer":
            raise ValueError("Muse Glimmer DFlash needs a Muse Glimmer model.")
        expected = draft.get("num_target_layers", 52)
        layers = draft.get("target_layer_ids") or [1, 13, 25, 37, 49]
    elif helper_kind == "laguna":
        if expected is None or not layers or len(layers) != draft.get("num_hidden_layers"):
            raise ValueError("Laguna DFlash needs the target depth and one target layer per draft layer.")
    if kind == "mistral3" and config.get("model_type") != "mistral4":
        raise ValueError(f"{label} needs a Mistral 4 text model to capture layers.")
    if expected is not None and expected != depth:
        raise ValueError(f"{label} needs {expected} target layers but this model has {depth}.")
    if not isinstance(layers, list) or not layers or any(type(i) is not int or i < 0 or i >= depth for i in layers):
        raise ValueError(f"{label} names a layer outside this model's range.")
    if layers != sorted(set(layers)):
        raise ValueError(f"{label} needs unique, increasing target layer numbers.")
    # Plain DFlash can also verify through a shared cache transaction.
    if kind == "deepseek_v4" and (helper_kind == "deepseek_v4_dspark" or algorithm == "dflash" and helper_kind != "laguna"):
        return
    if kind not in VLM_ROLLBACK:
        raise ValueError(f"mlx-vlm 0.8.6 cannot take back guessed tokens for {kind!r} with {label}.")


def mlx_record(helper, commit, weights, files):
    import model_files
    keys = model_files.identity(helper, commit, weights, files)
    return {"where": "beside", "revision": commit, "bytes": sum(f["size"] for f in weights.values()),
            "shards": len(weights), "sha256": keys.get("fetched_sha256", keys["sha256"])}     # of the files a run fetches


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
            if helper is None:
                helper = check_first(program, repo, entries)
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


def without_bits(table):
    """The model files with a helper inside that models/file-bits.json does not know. Most of them stand in no model list."""
    import model_files
    known = json.loads(model_files.BITS_FILE.read_text(encoding="utf-8"))
    return [(f"{repo}/{name}", entry) for repos in table.values() for repo, entries in sorted(repos.items())
            for name, entry in sorted(entries.items()) if entry["where"] == "inside" and entry["sha256"] not in known]


def read_bits(table):
    import model_files
    known = json.loads(model_files.BITS_FILE.read_text(encoding="utf-8"))
    missing = without_bits(table)
    for ref, entry in missing:
        read = model_bits.read_model(ref, entry["revision"])
        if [f["sha256"] for f in read.get("files", {}).values()] != [entry["sha256"]]:     # a folder of this name lies here, or the file has parts
            raise ValueError(f"{ref}: what was read is not the registered file")
        model_files.remember(known, entry["sha256"], ref, read)
        print(f"{ref}: {model_files.describe(known[entry['sha256']])}")
    if missing:
        model_files.keep_bits(known)


def save_table(table):
    check_revisions(table)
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
    add.add_argument("--first", metavar="URL", help="MLX: https page recommending this helper for the model")
    add.add_argument("--block-size", type=int, help="mlx-vlm: the --draft-block-size that the helper's own page asks for; without it the helper's config decides")
    add.add_argument("--spec-type", choices=SPEC_TYPES)
    add.add_argument("--draft-max", type=int)
    add.add_argument("--model", help="tracked model id for an unlisted GGUF with a helper inside")
    commands.add_parser("bits", help="read the bits of the model files with a helper inside that models/file-bits.json does not know")
    check = commands.add_parser("check")
    check.add_argument("path", nargs="?", type=Path, default=WORDS_FILE)
    args = ap.parse_args(argv)
    if args.command in ("rows", "check", "find", "bits"):
        try:
            if args.command == "bits":
                return read_bits(load_table(TABLE))
            if args.command == "find":
                from helper_search import find_helpers
                # Share the rules and table paths without importing this script a second time.
                return find_helpers(args, sys.modules[__name__])
            if args.command == "rows":
                return write_rows(args)
            count = check_words(args.path)
            table = load_table(TABLE)
            for program, repos in table.items():
                for repo, entries in repos.items():
                    check_first(program, repo, entries)
            check_revisions(table)
            missing = registered_models(table) - language_rows().keys()
            if missing:
                raise ValueError(f"{LANGUAGES_FILE}: missing models: {', '.join(sorted(missing))}")
            if missing := without_bits(table):
                raise ValueError(f"models/file-bits.json: run python3 scripts/drafters.py bits, missing: {', '.join(ref for ref, _ in missing)}")
        except (OSError, ValueError) as exc:
            sys.exit(str(exc))
        print(f"OK {args.path}: {count} model and program pairs")
        return
    if args.first is not None and args.runtime not in ("mlx-swift", "mlx-vlm"):
        ap.error("--first is for MLX helpers only")
    if args.mode and args.runtime != "litert-lm":
        ap.error("--mode is for LiteRT-LM only")
    if args.model is not None and (args.runtime != "llama.cpp" or args.model not in tracked_models()):
        ap.error("--model needs a llama.cpp model id from tracked-models.json")
    if args.spec_type or args.draft_max is not None:
        if args.runtime != "llama.cpp":
            ap.error("--spec-type and --draft-max are for llama.cpp")
        if args.draft_max is not None and args.draft_max < 1:
            ap.error("--draft-max must be positive")
    table = load_table(TABLE)
    if args.runtime in ("mlx-swift", "mlx-vlm"):
        try:
            entries = table.get(args.runtime, {}).get(args.repo, {})
            first = args.first if args.first is not None else entries.get(args.file, {}).get("first")
            if first is not None:
                check_first(args.runtime, args.repo, {**entries, args.file: dict(where="beside", first=first)})
            entry = mlx_entry(args.repo, args.file, args.revision, args.runtime)
            if first is not None:
                entry["first"] = first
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
    table.setdefault(args.runtime, {}).setdefault(args.repo, {})[args.file] = entry
    try:
        save_table(table)
    except ValueError as exc:
        sys.exit(str(exc))
    print(f"{args.repo} {args.file}: {entry['where']}")


if __name__ == "__main__":
    sys.exit(main())

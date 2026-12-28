"""ExecuTorch and Core AI in a comparison (compare.py).

LiteRT-LM, llama.cpp and MLX make a set of the model list. These two join it when the list has a checked file of the
model at the same bits (model_list.extra_arms), or when --file names one. They run the text task only. This module has
what they need beside their model file:

  executorch  the recipe.json of the export, the tokenizer and chat template of the checkpoint it was made from, the
              prompt written with that template (executorch/make_prompts.py), and the ExecuTorch runner
  core-ai     the folder name under which the benchmark program looks for the model's bundle
"""
import contextlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

import answer_check
import coreai_bytecode
import executorch_mac
import model_bits
import model_files
import model_list
import render_leaderboard
import run_mac_matrix

parsers = executorch_mac.parsers
SCRIPTS = Path(__file__).resolve().parent
TEXT, = (task for task in model_list.TASKS["mac"] if not task.startswith("native-benchmark-"))
CONTEXT = "2048"
PROMPT_FILES = ("config.json", "tokenizer.json", "tokenizer_config.json", "chat_template.jinja")
RECIPES = "recipes.json"
RUN_SECONDS = 60  # one run, on a machine without a record of the runtime
# Core AI compiles a model for the Mac at its first load. Models for the Neural Engine took 46 s to 717 s on an M4 Max
# (docs/coreai-arm-v1.md). Nobody has timed one for the GPU, which this command uses, so the budget is the longest of those.
FIRST_LOAD_SECONDS = 720
# (seconds, more per GB of the file) of one run on an M4 Max, as compare_screen.RUN_SECONDS has them for the others: the
# median launches of the stored long-text records since 2026-10-08, with files of 0.5, 1.2 and 2.5 GB. A run is a
# process of its own that also loads the file and, but for the first, writes the answer once before the counted time.
USUAL_RUN = {"executorch-xnnpack": (5, 8.5), "executorch-mlx": (1.2, 2.1)}


# ---------------------------------------------------------------- which files
def local_file(runtime, path, bits):
    """What the model list stores of a file, for one that --file names."""
    if runtime == "core-ai":
        if not (path / "metadata.json").is_file():
            path, = (manifest.parent for manifest in path.glob("*/metadata.json"))  # model_bits has read this one
        size = sum(part.stat().st_size for part in path.rglob("*") if part.is_file())
        found = {"file": "", "parts": ["*"]}
    else:
        size = path.stat().st_size
        found = {"file": path.name, "parts": [path.name],
                 **model_files.recipe_options(recipe_of(path), path.name, answer_check.sha256(path), bits)}
    return {"runtime": runtime, "local": str(path), "bytes": size, "shards": 1, "set": model_files.set_of(bits),
            "bits": bits, "ref": str(path), "sha256": answer_check.content_key(path, runtime), **found}


def select(model, known, target_set, local, others, limit):
    """(the files of the two runtimes that join the files of `others`, [(runtime, why)] of the listed files this Mac cannot
    run). Those are left out, so they never stop the comparison; a file that --file names is refused with the reason."""
    found = []
    for runtime, file, _ in model_list.extra_arms(model, target_set, "mac"):
        if runtime not in local:
            bits = known[file["sha256"]]
            if model_files.set_of(bits) != target_set or bits["format"] != model_files.FORMATS[runtime]:
                raise ValueError(f"{model_list.ref_of(file)}: stored read bits do not match {target_set}/{runtime}")
            found.append({**file, "ref": model_list.ref_of(file), "bits": bits})
    found += [file for runtime in model_files.EXTRA_RUNTIMES for file in local.get(runtime, ())]
    kept, not_here = [], []
    for file in found:
        for other in others + found:
            if (other is not file and ("local" in file or "local" in other)
                    and not model_files.same_shape(file["bits"], other["bits"])):
                raise ValueError(f"{file['ref']} and {other['ref']} have different weight group sizes")
        if file["runtime"] == "core-ai":
            file["folder"] = program_folders().get(core_ai_id(file, model))
        file.update(options=model_list.extra_options(file, "mac"), thinking=model.get("thinking"))
        why = cannot_run(file, model, limit)
        if why and "local" in file:
            raise ValueError(f"{file['ref']}: {why}")
        if why:
            print(f"{file['runtime']}: {file['ref']} left out: {why}")
            not_here.append((file["runtime"], why))
        else:
            kept.append(file)
    return kept, not_here


def caches(bundle):
    """The shapes of what a Core AI bundle keeps between two steps, an open dimension below 0."""
    asset = bundle / json.loads((bundle / "metadata.json").read_text())["assets"]["main"]
    return next(g.states for g in coreai_bytecode.read(asset / "main.mlirb")[0] if g.name == "main")


def other_context(bundle):
    """Why a Core AI bundle does not fit the context length that every runtime gets here, or None. The export sets the
    longest context (max_context_length). The GPU engine takes only a bundle whose caches can grow (CoreAIPipelinedEngine.swift
    wants two with an open dimension), and an export made with 2,048 gets caches of a fixed size (TraceSpec.caches_are_static).
    Caches that grow double from 256 until the text fits, so a longer limit gives this task the same 2,048. The shape decides,
    not the length. An ExecuTorch file has its check where its recipe is read (model_files.recipe_options)."""
    length = (json.loads((bundle / "metadata.json").read_text()).get("language") or {}).get("max_context_length")
    if not isinstance(length, int) or length < int(CONTEXT):
        return ((f"it was exported for a context of {length:,} tokens" if isinstance(length, int) else
                 "it does not say for which context length it was exported")
                + f", and this comparison gives every runtime {int(CONTEXT):,}")
    if sum(any(size < 0 for size in shape) for shape in caches(bundle)) < 2:
        return ("its caches have a fixed size, and Core AI's engine for the GPU loads only a model whose caches can grow: "
                "export it again with --max-context-length 4096")
    return None


def cannot_run(file, model, limit):
    """Why this Mac does not measure the file, or None."""
    if file["bytes"] > limit:
        return f"its file has {file['bytes'] / 1e9:.1f} GB, and this Mac takes files up to {limit / 1e9:.1f} GB"
    if file["runtime"] == "core-ai":
        if not file["folder"]:
            return f"the benchmark program does not know this model at these bits ({core_ai_id(file, model)})"
        # a listed file has this check once it is here (compare.other_contexts)
        return other_context(Path(file["local"])) if "local" in file else None
    runner = parsers.executorch_runner_for(file["file"])
    if runner != "llama_main":
        return ("its program for this family of models has no warm-up, and only runs after a warm-up count here" if runner
                else "none of its programs here reads this family of models")
    program = executorch_mac.runner_directory(file["backend"]) / runner
    if not program.is_file():
        return (f"its program is not here: {program} (docs/executorch-arm-v1.md, \"Mac build\", names the release "
                "that has it)")
    if not has_transformers():
        return ("the Python package transformers, which writes its prompt, is not here: install it, or name a Python "
                "that has it in ET_PYTHON")
    return None


def versions(files, pins_file):
    """{runtime: version} of the two runtimes, as their records will name it. Core AI is part of the benchmark program,
    ExecuTorch's program is one of its own."""
    found = {}
    for file in files:
        if file["runtime"] == "core-ai" and pins_file:
            with contextlib.suppress(OSError, ValueError, KeyError, TypeError):
                found["core-ai"] = json.loads(Path(pins_file).read_text())["core-ai"]["version"]
        elif file["runtime"] == "executorch":
            folder = executorch_mac.runner_directory(file["backend"])
            program = "llama_main" if launch_per_run([file]) else executorch_mac.program_of("llama_main", 2, file["backend"])
            version = executorch_mac.witness(program, answer_check.sha256(folder / program), file["backend"])
            if not version.startswith("unknown"):
                found["executorch"] = version
    return found


def model_id(file, model):
    """The id of a --file entry in the run: Core AI's program knows its own only."""
    return core_ai_id(file, model) if file["runtime"] == "core-ai" else f"{file['repo']}-ctx{CONTEXT}"


def core_ai_id(file, model):
    if "local" in file:  # the id a listed file of this model and these bits has
        file = {**file, "repo": f"local/{model['base'].split('/')[-1]}-CoreAI-{file['set']}"}
    return model_list.catalog_id(file, {})


def program_folders():
    """{Core AI model id: the folder of its bundle} of the benchmark program."""
    source = model_list.ROOT / "ios/BenchmarkApp/Sources/Runtimes/CoreAIRuntime.swift"
    text = source.read_text() if source.is_file() else ""
    return dict(re.findall(r'case "(core-ai/[^"]+)":\s*return \("([^"]+)"', text))


# ---------------------------------------------------------------- their inputs
def recipe_of(pte):
    path = pte.with_name(model_bits.pte_recipe(pte.name))
    return json.loads(path.read_text())


def published_names(file, available):
    """The files of the Hub repo that make the model."""
    if file["runtime"] == "core-ai":
        return [name for name in available if name.startswith(file["file"] + "/")]
    return [file["file"], model_bits.pte_recipe(file["file"])]


def verified(file, directory):
    """Whether the directory has the whole file, with the content the model list names."""
    path = directory / file["file"]
    if file["runtime"] == "core-ai":
        return path.is_dir() and answer_check.content_key(path, "core-ai") == file["sha256"]
    return path.is_file() and answer_check.sha256(path) == file["sha256"] == recipe_of(path).get("pte_sha256")


def tokenizer_source(file, directory, cache):
    """(repo, revision, its folder in the Hub cache) of the checkpoint an ExecuTorch file was made from."""
    checkpoint = recipe_of(directory / file["file"])["checkpoint"]
    repo, revision = checkpoint["hf_repo"], checkpoint["revision"]
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo) or not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise ValueError(f"{file['ref']}: its recipe.json names no Hub repo and revision of the checkpoint")
    return repo, revision, cache / ("models--" + repo.replace("/", "--")) / "snapshots" / revision


def tokenizer_ready(file, directory, cache):
    """Whether the tokenizer the file was exported with and its chat template are here."""
    folder = tokenizer_source(file, directory, cache)[2]
    tokenizer = folder / "tokenizer.json"
    return ((folder / "tokenizer_config.json").is_file() and tokenizer.is_file()
            and answer_check.sha256(tokenizer) == recipe_of(directory / file["file"])["tokenizer"]["sha256"])


def fetched_config(runtime, path, cache):
    """The config.json of the model a --file entry was made from, where the Hub cache has it, else None. With it the file is
    read without the Hub. --fetch puts the one of an ExecuTorch file there, beside its tokenizer."""
    with contextlib.suppress(OSError, ValueError, KeyError, TypeError):
        if runtime == "executorch":
            folder = tokenizer_source({"file": path.name, "ref": str(path)}, path.parent, cache)[2]
        else:  # a Core AI bundle names its model without a revision
            repo = cache / ("models--" + (model_bits._coreai_asset(path)[1] or "").replace("/", "--"))
            folder = repo / "snapshots" / (repo / "refs/main").read_text().strip()
        return json.loads((folder / "config.json").read_text())
    return None


def prompt_python():
    return os.environ.get("ET_PYTHON") or sys.executable


def has_transformers():
    check = "import importlib.util, sys; sys.exit(importlib.util.find_spec('transformers') is None)"
    return subprocess.run([prompt_python(), "-c", check]).returncode == 0


def write_prompt(file, folder):
    """The text task as the runner reads it: written with the chat template of the file's checkpoint."""
    command = [prompt_python(), str(SCRIPTS / "executorch/make_prompts.py"), "--snapshot", file["tokenizer_directory"],
               "--suffix", "chat", "--out-dir", str(folder), "--tasks", TEXT]
    if file["thinking"] is not None:
        command += ["--thinking", "on" if file["thinking"] else "off"]
    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode:
        raise ValueError(f"{file['ref']}: its prompt was not written: {last_line(result.stderr)}")


def last_line(text):
    return (text.strip().splitlines() or ["no message"])[-1]


def stage(file, source, dest, link, label):
    """The file and what its runner reads beside it, at `dest`."""
    if file["runtime"] == "core-ai":
        shutil.copytree(source / file["file"], dest, copy_function=link)
        return
    pte = dest / file["file"]
    pte.parent.mkdir(parents=True)
    link(source / file["file"], pte)
    link(source / model_bits.pte_recipe(file["file"]), dest / model_bits.pte_recipe(file["file"]))
    recipe = recipe_of(pte)
    link(Path(file["tokenizer_directory"]) / "tokenizer.json", pte.with_name(Path(recipe["tokenizer"]["file"]).name))
    write_prompt(file, pte.with_suffix(".prompts"))
    # The runner refuses a recipe name it has no facts for. parsers.py has those of the weekly files.
    facts = {} if file["recipe"] in parsers.EXECUTORCH_RECIPES else {file["recipe"]: {
        "runner": "llama_main", "executorch": str(recipe["executorch"]), "label": label,
        "args": recipe.get("export_args", {})}}
    (dest / RECIPES).write_text(json.dumps(facts, indent=2) + "\n")
    # The runner's own check of all of it, before the session begins.
    options = dict(option.split("=", 1) for option in file["options"])
    check = subprocess.run(
        [sys.executable, str(SCRIPTS / "executorch_mac.py"), "--model-id", file["model_id"], "--file", options["file"],
         "--recipe", options["recipe"], "--backend", options["backend"], "--task", TEXT, "--context-tokens", CONTEXT,
         "--output", str(dest / "unused.jsonl"), "--dry-run"],
        env={**os.environ, **executorch_env(dest), **launch_per_run([file])}, capture_output=True, text=True)
    if check.returncode:
        raise ValueError(f"{file['ref']}: {last_line(check.stderr)}")


def launch_per_run(files):
    """The setting for ExecuTorch folders without the program that makes several passes in one process: the maker's program
    then runs once per run, with a warm-up. {} where every folder has it."""
    have = all((executorch_mac.runner_directory(file["backend"]) / parsers.EXECUTORCH_PASS_PROGRAMS["llama_main"]).is_file()
               for file in files)
    return {} if have else {"ET_LAUNCH_PER_RUN": "1"}


def executorch_env(folder):
    return {"ET_MODEL_DIR": str(folder), "BENCH_EXTRA_RECIPES": str(folder / RECIPES)}


def runner_env(models, files):
    """NAME=VALUE for the Mac runner: where the staged files of the two runtimes are. A queued run starts without this
    shell's settings, so the ones that name the ExecuTorch runner and its Python go with it."""
    env = {}
    for file in files:
        if file["runtime"] == "executorch":
            env.update(executorch_env(run_mac_matrix.artifact_directory(models, file)))
            env.update({name: os.environ[name] for name in ("ET_PYTHON", "ET_PAUSE", "ET_CPU_THREADS") if os.environ.get(name)})
            env.update(launch_per_run([f for f in files if f["runtime"] == "executorch"]))
            if os.environ.get("ET_MAC_RUNNER_DIR"):
                env["ET_MAC_RUNNER_DIR"] = os.path.abspath(os.environ["ET_MAC_RUNNER_DIR"])
        elif file["runtime"] == "core-ai":
            env["BENCH_COREAI_MODELS_DIR"] = str(models / "core-ai")
    return [f"{name}={value}" for name, value in env.items()]


# ---------------------------------------------------------------- their time
def added_seconds(runtime, start=None):
    """(once, per run): what a row of the runtime takes beside its runs."""
    if runtime == "core-ai" and start in (None, 1):
        return FIRST_LOAD_SECONDS, 0
    return 0, int(os.environ.get("ET_PAUSE", 30)) if runtime == "executorch" else 0


# ---------------------------------------------------------------- phones
def phone_lacks(row, file, platform):
    """Why a phone's row of the two runtimes would not measure the listed `file`, or None. The row alone does not say:
    the weekly runs use the same names for other files."""
    _, runtime, _, task, *options = row.split()
    if runtime == "core-ai":
        # Under the id of an 8-bit bundle the app can hold the weekly 4-bit one, and its records do not say which ran.
        return ("nothing reads which Core AI bundle lies on the phone, so it may be another one than "
                f"{model_list.ref_of(file)}")
    if runtime == "executorch" and platform == "android":
        options = dict(option.split("=", 1) for option in options)
        try:
            inputs = parsers.executorch_inputs(
                os.environ.get("ET_MODEL_DIR", str(model_list.ROOT / "models/executorch")),
                options["file"], task, options["recipe"], str(model_list.ROOT))
        except ValueError as exc:
            return str(exc)
        if inputs["pteSha256"] != file["sha256"]:
            return f"{inputs['pte']} is another file than {model_list.ref_of(file)}: its sha256 is {inputs['pteSha256']}"
    return None


def names_listed_file(record, files):
    """Whether a phone's record names the content of the listed file it stands for. True for the other runtimes, whose
    rows are tied to their files elsewhere."""
    runtime = str(record.get("runtime"))
    own = next((name for name in model_files.EXTRA_RUNTIMES if runtime == name or runtime.startswith(name + "-")), None)
    return own is None or (record.get("model") or {}).get("sha256") in {
        file["sha256"] for file in files if file["runtime"] == own}


# ---------------------------------------------------------------- the report
def on_cpu(arm):
    """Whether a Mac comparison runs this arm on the CPU. All others run on the GPU there."""
    return render_leaderboard.place("mac", arm) == "CPU"


def same_words(record):
    """The settings of an ExecuTorch record under the names the other runtimes' records use: its runner takes the
    likeliest token, which is temperature 0, and calls the most tokens it may write a budget."""
    conditions = record.get("conditions") or {}
    if str(record.get("runtime")).startswith("executorch-") and conditions.get("sampler") == parsers.EXECUTORCH_SAMPLER:
        return {**record, "parameters": {"maxTokens": conditions.get("maxOutputTokens"), "temperature": 0, "topP": 1},
                "conditions": {name: value for name, value in conditions.items() if name != "sampler"}}
    return record


def print_notes(platform, records):
    """Under the tables: how the rows of the two runtimes were measured, where it differs from the others."""
    seen = {row["runtime"]: record for row, record in records}
    for arm, record in sorted(seen.items()):
        if platform in ("android", "ios"):
            if arm.startswith("executorch-"):
                print(f"{arm} runs the text task only. Its prefill time includes turning the text into tokens.")
            elif arm.startswith("core-ai"):
                print(f"{arm} runs the text task only.")
            continue
        version = record.get("engineVersion") or "(version not named)"
        if arm.startswith("executorch-"):
            threads = (record.get("conditions") or {}).get("cpuThreads")
            threads = f"{threads} threads" if threads else "its runner chooses the number of threads"
            where = {"executorch-xnnpack": f"on the CPU (XNNPACK, {threads})", "executorch-mlx": "on the GPU (MLX delegate)"}
            runs = ""
            if platform == "mac":
                stamp = (record.get("metrics") or {}).get("harnessStamp") or record.get("harnessStamp") or ""
                if "passes" in stamp.split("+")[1:]:
                    runs = " The four runs of a start share one process."
                else:
                    runs = (" Each start uses four processes, one per run. In runs 2 to 4, each process writes an extra answer "
                            "before timing the next one.")
            print(f"{arm}: ExecuTorch {version} {where.get(arm, '')}".rstrip()
                  + ("; the other runtimes use the GPU" if platform == "mac" and on_cpu(arm) else "") + ". "
                  "It runs the text task only. Its prefill time includes turning the text into tokens." + runs)
        elif arm.startswith("core-ai"):
            print(f"{arm}: Core AI {version} on the GPU. It runs the text task only."
                  + (" Its first load compiles the model for this Mac and is in no number." if platform == "mac" else ""))

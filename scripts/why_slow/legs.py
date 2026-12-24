"""A stored run -> the launches that explain it, for an Android phone.

A side is one engine build with one model file. Each side gets its own folder on the phone, so two builds never read
each other's caches, and these launches:

  warm       the engine writes its caches; not read
  control    the row's own command, no profiling
  short/long the row's command with the engine's own timers on, stopped after SHORT and after LONG tokens: LiteRT-LM adds
             prompt and decode up in one table, and only the difference of two launches takes them apart (read_ops.py)
  functions  the row's command under simpleperf

The row's command comes from the same function as every measured run (android/bench/run_cell.py engine_command).
"""
import copy
import json
import os
import shlex
import re
import sys

import rows as rows_mod
from rows import ROOT, CannotProfile

sys.path.insert(0, os.path.join(ROOT, "android", "ddp"))
sys.path.insert(0, os.path.join(ROOT, "android", "bench"))
import phone_settings  # noqa: E402
import run_cell  # noqa: E402
import run_ddp  # noqa: E402

DEVICE_ROOT = f"{run_cell.DEV_DIR}/why"
# The profile buffer holds 512 * 1024 events and then drops the rest (LiteRT, runtime/compiled_model.cc). A decode step of
# the models measured here records 2,300 to 4,000 of them, so 64 steps and the prompt fit.
SHORT, LONG = 2, 66
ITERATIONS = re.compile(r" --num_iterations=\d+")


def raw_file(record):
    return os.path.basename(record["model"]["file"]).removeprefix(record["model"]["id"].replace("/", "_") + "_")


def mask_of(record):
    """The cores the row's engine was held to, "" for none, as the record says (conditions.cpuAffinity); None where it does not."""
    said = record.get("conditions", {}).get("cpuAffinity") or ""
    mask = re.fullmatch(r"taskset ([0-9a-fA-F]+)", said)
    return mask[1] if mask else "" if said == "none" else None


def side_of(record, label=None, engine=None):
    runtime, backend, ynnpack = rows_mod.arm(record["runtime"])
    if runtime not in ("litert-lm", "llama.cpp", "executorch") or backend in ("npu", "qnn"):
        raise CannotProfile(f"{record['runtime']}: `profile` runs LiteRT-LM on the CPU and the GPU, and llama.cpp on the CPU")
    # engineVersion is the release's name; a build beside the pinned one (a release's GPU build, <tag>-pregpu) is named in the conditions
    tag = engine or record.get("conditions", {}).get("engineBuild") or record["engineVersion"]
    context = record.get("conditions", {}).get("contextTokens")
    return {"label": label or f"{record['runtime']} {tag}", "arm": record["runtime"], "runtime": runtime, "backend": backend,
            "ynnpack": ynnpack, "engine": tag, "modelId": record["model"]["id"], "repo": record["model"].get("hfRepoId"), "file": raw_file(record),
            "phone": (record.get("device") or {}).get("modelIdentifier"), "mask": mask_of(record),
            "modelSha256": record["model"].get("sha256"), "modelBytes": record["model"].get("bytes"), "task": record["task"],
            "context": context if isinstance(context, int) else None,
            "cores": record.get("conditions", {}).get("cpuAffinity"),
            "promptTokens": record.get("metrics", {}).get("promptTokenCount"),
            "generatedTokens": record.get("metrics", {}).get("generatedTokenCount")}


def is_engine_version(text, runtime, pins):
    return text in pins.get(runtime, {}) or bool(re.fullmatch(r"v\d+\.\d+\.\d+[A-Za-z0-9._-]*|b\d+", text))


def sides_for(record, beside, all_rows, pins):
    """The row's side, then one per --beside: an engine version, a runtime's name, a model file, or another row's name."""
    first = side_of(record)
    out = [first]
    for text in beside:
        if is_engine_version(text, first["runtime"], pins):
            # the row ran a release's GPU build or its Snapdragon file: of the other release the same kind
            kind = next((f"{text}{k}" for k in ("-pregpu", "-snapdragon") if first["engine"].endswith(k)), None)
            out.append(side_of(record, engine=kind if kind in pins.get(first["runtime"], {}) else text))
            continue
        if path := rows_mod.model_file(text, first["runtime"]):
            out.append(rows_mod.with_file(first, path))
            continue
        if rows_mod.ARM.match(text):
            _, source = rows_mod.beside_runtime(record, text, all_rows)
            other = rows_mod.read_record(next(r for r in all_rows if r["source"] == source))
        else:
            other, _ = rows_mod.record_of(text, all_rows)
        out.append(side_of(other))
    for n, side in enumerate(out):
        side["key"] = "abcdefgh"[n]
    return rows_mod.say_models(out)


def how_to_get(runtime, tag, bin_dir):
    """The finished command that puts a published build into the folder of the builds, None for a build that is not published."""
    default = os.path.join(ROOT, "android", "bin")
    where = "android/bin" if os.path.abspath(bin_dir) == default else shlex.quote(os.path.abspath(bin_dir))
    if runtime == "llama.cpp":
        release = re.fullmatch(r"(b\d+)(-snapdragon)?", tag)
        return release and (f"LLAMA_TAG={release[1]} " + ("LLAMA_FLAVOR=snapdragon " if release[2] else "") +
                            (f"BENCH_BIN_ROOT={where} " if where != "android/bin" else "") + "android/scripts/fetch_llama_android.sh")
    if runtime != "litert-lm":
        return None
    from pin_bump import RELEASE_DOWNLOAD
    with open(os.path.join(ROOT, "releases", "index.json"), encoding="utf-8") as fh:
        published = json.load(fh)["latest"].get("android-arm64", {})
    build = published.get(tag.removesuffix("-pregpu"), {}).get("pregpu" if tag.endswith("-pregpu") else "standard")
    if not build:
        return None
    archive = build["archives"][0]
    return (f"mkdir -p {where} && curl -fL {RELEASE_DOWNLOAD}/{build['tag']}/{archive} | tar xz -C {where} && "
            f"mv {where}/{archive.removesuffix('.tar.gz')} {where}/{tag}")


class NoBuild(CannotProfile):
    """One side's build is not on this computer."""


def engine_files(side, bin_dir, pins):
    """The build's files, each checked against its pin (run_ddp.cell_engine_files), under this side's folder."""
    pins = copy.deepcopy(pins)
    opts = {"backend": side["backend"], "file": side["file"]}
    if side["runtime"] == "llama.cpp":
        if side["backend"]:
            raise CannotProfile("llama.cpp on a phone's GPU: its release build has no per-operation timers "
                                "(GGML_OPENCL_PROFILING is a build option)")
        pins["android_pins"]["llama.cpp"] = side["engine"]
    elif side["runtime"] == "executorch":
        opts["engine-build"] = side["engine"]
    try:
        _, files = run_ddp.cell_engine_files(bin_dir, {"runtime": side["runtime"], "opts": opts}, pins, side["engine"])
    except (SystemExit, run_ddp.NotHere) as e:  # a fresh clone holds no engine
        if "missing" not in str(e):
            raise CannotProfile(f"{side['label']}: its build cannot be used: {e}") from None
        command = how_to_get(side["runtime"], side["engine"], bin_dir)
        raise NoBuild(f"{side['label']}: its build is not on this computer. " +
                            (f"This gets it, from the repository's folder:\n  {command}\nOr --bin-dir names the folder it is in" if command
                             else f"It is not published ({e}); android/README.md says how to build one, --bin-dir names the folder it is in")) from None
    folder = f"{DEVICE_ROOT}/{side['key']}"
    return [dict(f, device=folder + f["device"].removeprefix(run_cell.DEV_DIR)) for f in files]


def commands(side, model_dev, prompt_dev, budget):
    """[(phase or None, command, tool)]: the row's command, one launch long. llama-bench times prompt and decode in two."""
    if side["runtime"] == "executorch":
        raise CannotProfile("ExecuTorch: its published runners time no operation and carry no function names, so a profile would show nothing")
    phases = run_cell.LLAMA_BENCH_PHASES if run_cell.llama_bench_two_launch(side["runtime"], side["task"]) else (None,)
    out = []
    for phase in phases:
        command, tool, _, _ = run_cell.engine_command(side["runtime"], side["backend"], model_dev, side["task"], prompt_dev,
                                                      budget, None, side["context"], ynnpack=side["ynnpack"],
                                                      engine_build=side["engine"], bench_phase=phase)
        if side["runtime"] == "llama.cpp" and not side["backend"] and side["engine"].endswith("-snapdragon"):
            command += run_cell.SNAPDRAGON_CPU_FLAGS  # this file takes the GPU unless told: engine_command says it to a side build only
        if side["runtime"] == "llama.cpp" and not phase:  # its log then says how long prompt and decode took, not only the speeds
            command += " -lv 3"
        out.append((phase, ITERATIONS.sub(" --num_iterations=1", command), tool))
    return out


def with_tokens(command, tokens):
    """The same command, stopped after `tokens` generated tokens."""
    changed = re.sub(r"--benchmark_decode_tokens=[1-9]\d*", f"--benchmark_decode_tokens={tokens}", command)
    if changed == command:
        changed = re.sub(r"--max_output_tokens=\d+", f"--max_output_tokens={tokens}", command)
    if changed == command:
        raise ValueError(f"no token count in: {command}")
    return changed


def make(sides, mask, cool, limit, budgets, functions=True, controls=1):
    """[{name, kind, side, phase, tokens, ...}] in running order: every kind goes round the sides before the next kind. A side
    runs on its own row's cores; mask = for a row that does not name them (None: what the bench sets on this phone)."""
    out = []

    def add(kind, side, command, phase=None, tokens=None, cooldown=cool):
        n = len(out) + 1
        folder = f"{DEVICE_ROOT}/{side['key']}"
        suffix = f"-{phase}" if phase else f"-{tokens}" if kind == "timers" else ""
        more = phone_settings.library_folder(side.get("phone")) if not side["backend"] and side["engine"].endswith("-snapdragon") else ""
        out.append({"name": f"{n:02d}-{kind}-{side['key']}{suffix}", "kind": kind, "side": side["key"], "phase": phase,
                    "tokens": tokens, "dir": folder, "cool": cooldown, "limit": limit,
                    "mask": phone_settings.cpu_mask(side["runtime"], side.get("phone"), mask if side["mask"] is None else side["mask"]) or "none",
                    "env": f"LD_LIBRARY_PATH=.{more and ':' + more}", "link": f"{side['modelDevice']}={side['modelName']}", "command": command})

    for side in sides:
        side["modelName"] = os.path.basename(side["modelDevice"])
        side["commands"] = commands(side, f"{DEVICE_ROOT}/{side['key']}/{side['modelName']}",
                                    f"{run_cell.DEV_DIR}/prompts/{side['task']}.txt", budgets.get(side["task"]))
    for side in sides:
        _, command, _ = side["commands"][0]
        if side["runtime"] == "litert-lm":
            add("warm", side, with_tokens(command, 8), cooldown=0)
    for n in range(controls):
        for side in reversed(sides) if n % 2 else sides:
            for phase, command, _ in side["commands"]:
                add("control", side, command, phase)
                out[-1]["round"] = n
    for side in sides if functions else ():
        for phase, command, _ in side["commands"]:
            add("functions", side, command, phase)
    for tokens in (SHORT, LONG):
        for side in sides:
            if side["runtime"] == "litert-lm":
                add("timers", side, with_tokens(side["commands"][0][1], tokens) + " --enable_profiling", tokens=tokens)
    return out


def tsv(legs):
    lines = []
    for leg in legs:
        fields = [leg["name"], leg["kind"], leg["dir"], str(leg["cool"]), str(leg["limit"]), leg["mask"], leg["env"],
                  leg["link"], leg["command"]]
        if any("\t" in f or "\n" in f or not f for f in fields):
            raise ValueError(f"{leg['name']}: a field the list cannot carry: {fields}")
        lines.append("\t".join(fields))
    return "\n".join(lines) + "\n"

"""What the records of a phone comparison say about the engines that ran."""
from collections import defaultdict
import functools
import re

import build_summary
from bench_common import build_words, engine_of
import compare_screen
import mac_program
import record_truth
import render_leaderboard
import same_way


MISSING = "not recorded"
PACKAGE = "maker's package"
OURS = "our own build"


def build(row, record):
    """Match the recorded program, since one release can have several builds."""
    arm = build_summary.record_arm(record)
    engine, platform = engine_of(arm), row["platform"]
    artifact = str(record.get("engineArtifact") or "")
    program = artifact.rpartition("sha256:")[2]
    named = str((record.get("conditions") or {}).get("engineBuild") or "")
    if words := build_words(arm):
        return f"{OURS} ({words})"
    if render_leaderboard._our_build(platform, (arm, dict(model_id=row["model_id"], programs=[program])))[0]:
        return OURS
    if named.lower() in ("source", "ours") or re.search(r"built from|source build|selfbuilt|our own build", f"{artifact} {named}", re.I):
        return OURS
    if platform == "android":
        if engine == "litert-lm" and (tag := same_way.pinned(program)[0]):
            return f"{OURS} ({tag})"
        if engine == "llama.cpp" and any(program in files for (runtime, _), files in record_truth.engine_files().items() if runtime == engine):
            return PACKAGE
        if engine == "executorch" and program in executorch_programs():
            return OURS
    if named.lower() == "package" or re.search(r"CLiteRTLM[.]xcframework[.]zip@|llama-b\d+-(?:xcframework[.]zip|bin-android-)|Google Maven|release aar|release ios xcframework|maker's package",
                 f"{artifact} {named} {record.get('engineVersion') or ''}", re.I):
        return PACKAGE
    return f"build {MISSING}" + (f" ({named})" if named else "")


@functools.cache
def executorch_programs():
    """The Android runners built here from ExecuTorch source."""
    return {sha for pin in record_truth._json("android/engine-pins.json")["executorch"].values()
            for key, sha in pin.items() if key.endswith("_sha256") and isinstance(sha, str)}


# Some lines of the settings table describe several flags together. Read only the defaults they specify.
DEFAULTS = {
    "512, Snapdragon script 1024 for chat and NPU bench": {"n_ubatch": "512"},
    "C API true, common tools false": {"swa_full": "true"},
    "automatic slots, shifting off, interactive CLI": {"-st": "off", "--no-context-shift": "on"},
    "empty list, both counts 0": {"bosCount": "0", "eosCount": "0"},
    "Python 256, Swift nil, tokenizer stop IDs": {"maxTokens": "nil"},
    "process telemetry policy, variables unset": {"ORT_DISABLE_TELEMETRY": "unset"},
    "benchmark CPU, no extra provider": {"-e": "cpu"},
    "16 tokens, random input off": {"-l": "16", "--use_random_tokens": "off"},
    "one pass, no rest": {"--num_iterations": "1", "--sleep_between_iterations": "0"},
    "local runner 1 pass, no rest": {"--passes": "1", "--rest": "0"},
    "local runner 1 pass, no rest, warmup off": {"--passes": "1", "--rest": "0", "--warmup": "off"},
    "server warmup on, wrapper 2, bench 5": {"--no-warmup": "off", "--passes": "2", "-r": "5"},
    "on, requests inherit server, 8192 MiB, 32 checkpoints": {"--no-cache-prompt": "off", "--cache-ram": "8192", "--ctx-checkpoints": "32"},
    "512 with depth 0": {"-p": "512", "-d": "0"},
    "Python 256 each, advanced program off with both 0": {"--benchmark": "off", "--benchmark_prefill_tokens": "0", "--benchmark_decode_tokens": "0"},
    "automatic (0 or unset), verifier 256, endurance 4096": {"--max_num_tokens": "0", "maxNumTokens": "0", "max_num_tokens": "0"},
    "unset or -1, endurance 256": {"--max_output_tokens": "-1", "maxOutputTokens": "-1", "maxOutputToken": "-1", "max_output_tokens": "-1"},
    "CPU, Python Benchmark requires a choice, endurance GPU, Windows name empty and preference unset": {"--backend": "cpu", "backend": "cpu"},
    "automatic device and layers (-1)": {"-ngl": "-1", "n_gpu_layers": "-1", "--device": "auto"},
    "40 and 1.0 or model": {"--top-k": "40", "--repeat-penalty": "1.0"},
    "tools trained length, C API 512 with batch 2048": {"n_ctx": "512", "n_batch": "2048"},
    "1 warmup, 5 measured passes": {"-w": "1", "-r": "5"},
    "1024 prompt, 256 reply in local runner": {"--prefill_tokens": "1024", "--decode_tokens": "256"},
    "temperature 0.6, top-p 1": {"temperature": "0.6", "topP": "1"},
}


@functools.cache
def defaults(engine, platform, native, runner, place):
    """Flag to default for this runtime. Leave out defaults that depend on the model or an unknown script."""
    found = {}
    snapdragon = runner == "snapdragon" and place in ("GPU", "NPU")
    for row in build_summary.engine_settings():
        if row["runtime"] != engine:
            continue
        words = row["makers_default"]
        if words == "512, Snapdragon script 1024 for chat and NPU bench" and snapdragon:
            found["-ub"] = "1024" if not native or place == "NPU" else "512"
        elif words == "bench 128, otherwise -1, stop tokens honored":
            found.update({"-n": "128" if native else "-1", "n_predict": "-1", "max_tokens": "-1", "ignore_eos": "off"})
        elif words == "benchmark 128, text tool requires count" and native:
            found["-g"] = "128"
        elif words == "0.8, Gemma 4 runner 0":
            found["--temperature"] = {"gemma4": "0", "llama_main": "0.8"}.get(runner, ("0", "0.8"))
        elif words == "-1, Gemma 4 runner 100":
            found["--max_new_tokens"] = {"gemma4": "100", "llama_main": "-1"}.get(runner, ("100", "-1"))
        for flag in row["names"].split():
            value = DEFAULTS.get(words, {}).get(flag)
            if re.fullmatch(r"true|false|on|off|auto|automatic|none|unset|detected|-?\d+(?:\.\d+)?(?: \(.*\))?", words):
                value = words.split()[0]
            elif words.startswith("no mask"):
                value = "none"
            elif words == "auto where built, off on iOS":
                value = "off" if platform == "ios" else "auto"
            elif words == "off without an override":
                value = "off"
            elif words == "auto in tools, on in script":
                value = "on" if snapdragon and not native else "auto"
            elif words.startswith("unset in "):
                value = "unset"
            elif words == "conversation" and flag == "--use_session":
                value = "false"
            if value is not None:
                found.setdefault(flag, value)
    return found


def value_of(value):
    if value is None:
        return MISSING
    if isinstance(value, list):
        return " / ".join(map(value_of, value))
    return " ".join(str(value).split()) if not isinstance(value, bool) else str(value).lower()


def differs(value, default):
    if isinstance(value, list):
        return any(differs(item, default) for item in value)
    if value is None:
        return False
    # When the runner is unknown, the value must differ from each possible default.
    if isinstance(default, tuple):
        return all(differs(value, possible) for possible in default)
    actual = value_of(value).lower()
    if default in ("true", "false", "on", "off"):
        return actual not in (("true", "on", "1") if default in ("true", "on") else ("false", "off", "0"))
    if default in ("0", "1") and actual.endswith("s"):
        actual = actual[:-1]
    try:
        return float(actual) != float(default)
    except ValueError:
        return actual != default


THREADS = ("-t", "--threads", "--num_threads", "--num_cpu_threads", "--cpu_threads", "thread_count", "n_threads", "intra_op_num_threads")


def details(engine, records):
    builds, threads, changes = set(), set(), defaultdict(set)
    missing = False
    for row, record in records:
        builds.add(build(row, record))
        conditions = record.get("conditions") or {}
        settings = conditions.get("engineSettings")
        missing |= not isinstance(settings, dict)
        settings = settings if isinstance(settings, dict) else {}
        count = conditions.get("threads") or conditions.get("cpuThreads") or conditions.get("intraOpThreads") or row["cpu_threads"]
        if count in (None, "", "default", "engine default", MISSING):
            count = next((settings[k] for k in THREADS if k in settings), None)
        threads.add(value_of(count))
        title = "ONNX Runtime" if engine == "onnxruntime-genai" else compare_screen.called(engine)
        command = f"{conditions.get('engineCommand')} {conditions.get('engineBuild')}"
        runner = next((name for name in ("gemma4", "llama_main", "snapdragon") if name in command.lower()), None)
        native = row["task"].startswith(render_leaderboard.PROTOCOL_TASK_PREFIX)
        known = defaults(title, row["platform"], native, runner, render_leaderboard.place(row["platform"], row["runtime"]))
        for flag, value in settings.items():
            if flag in known and differs(value, known[flag]) and flag not in THREADS:
                changes[flag].add(value_of(value))
    words = [" / ".join(sorted(builds)), "CPU threads " + " / ".join(sorted(threads))]
    words += [f"{flag}={' or '.join(sorted(values))}" for flag, values in sorted(changes.items())]
    if missing:
        words.append(f"settings {MISSING}" if not changes else f"some settings {MISSING}")
    return ", ".join(words)


def print_engines(records):
    """One entry per engine, with separate settings where its CPU and GPU ran differently."""
    engines = defaultdict(lambda: defaultdict(list))
    for row, record in records:
        engines[engine_of(row["runtime"])][row["runtime"]].append((row, record))
    prefix = "Engines: "
    for engine, arms in sorted(engines.items()):
        versions = {record.get("engineVersion") or MISSING for runs in arms.values() for _, record in runs}
        version = " / ".join(sorted(versions))
        name = mac_program.text({engine: version}) if engine in mac_program.NAMES else f"{compare_screen.called(engine)} {version}"
        lines = {arm: details(engine, runs) for arm, runs in sorted(arms.items())}
        summary = next(iter(lines.values())) if len(set(lines.values())) == 1 else " | ".join(f"{arm} {line}" for arm, line in lines.items())
        print(f"{prefix}{name}, {summary}.")
        prefix = " " * len(prefix)

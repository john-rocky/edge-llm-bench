#!/usr/bin/env python3
"""Two versions of one engine on one Android phone, with one command.

  ./bench versions v0.20.2 v0.21.0 --model qwen3-0.6b            # LiteRT-LM on the phone's GPU
  ./bench versions v0.21.0 ./my-build --model qwen3-0.6b         # a build of your own in place of the newer version
  ./bench versions b13132 b13368 --model qwen3-0.6b              # llama.cpp on the phone's CPU
  ./bench versions v0.20.2 v0.21.0 --model qwen3-0.6b --dry-run  # what it would fetch and run, without a phone

Both builds are fetched, checked and put on the phone, each in a folder of its own: what else is on the phone stays as
it is. They start in turns (old, new, new, old, ...), and the records go into one folder for this phone, pair and model. The
same command on another night adds that night to it. At the end stands a verdict for the prompt speed, the reply speed
and the memory, in the words of ./bench digest and by its rule (scripts/changed.py), and what decides it when it is open.

A build of your own is a folder with litert_lm_advanced_main and the .so files it loads, or a .tar.gz of them, on this
computer or at an https address.

Exit codes: 0 no change; 10 a number changed; 3 not decided yet; 1 the run broke off or one side has no number, and
what was measured is kept; 2 refused, nothing was measured; 130 stopped with Ctrl-C, what was measured is kept.
"""
import argparse
import contextlib
import datetime
import functools
import hashlib
import http.client
import io
import json
import os
from pathlib import Path
import re
import shlex
import signal
import subprocess
import sys
import tarfile
import time
from types import SimpleNamespace
import urllib.request
import zlib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _folder in ("scripts", "scripts/cloud_week", "scripts/history_page", "android/bench", "android/ddp", "android/scripts"):
    sys.path.insert(0, os.path.join(ROOT, _folder))

import bench_setup  # noqa: E402
import changed  # noqa: E402
import device_ids  # noqa: E402
import exit_codes  # noqa: E402
import model_list  # noqa: E402
import run_campaign  # noqa: E402
import run_cell  # noqa: E402
from engine_bisect_lib import builds, routes  # noqa: E402

TASK, CONTEXT = "native-benchmark-1024x256", 2048      # the head task of the page: 1,024 tokens in, 256 out, no first answers
NAMES = {"litert-lm": "LiteRT-LM", "llama.cpp": "llama.cpp"}
SUFFIX = {"litert-lm": ".litertlm", "llama.cpp": ".gguf"}
TOOL = {"litert-lm": "litert_lm_advanced_main", "llama.cpp": "bin/llama-bench"}
METRICS = (("prefill_tps", "Prompt speed, tokens per second"), ("decode_tps", "Reply speed, tokens per second"),
           ("mem_peak_mb", "Memory, MB"))
NO_CHANGE, BROKEN, REFUSED = exit_codes.DONE, exit_codes.TROUBLE, exit_codes.NO_ANSWER
OPEN, CHANGED, STOPPED = exit_codes.OPEN, exit_codes.CHANGED, exit_codes.STOPPED
GIVE_UP = 3     # so many first launches of a version without a number, and no more are made
POLL_S = float(os.environ.get("BENCH_VERSIONS_POLL") or 3)
NOT_OURS = "BENCH_SESSION_DEADLINE", "BENCH_STRICT_SMOKE", "BENCH_REVIEW_AFTER_LAUNCH", "BENCH_RESERVATION", "BENCH_ACCURACY_WITNESS"


class Refusal(Exception):
    """Nothing was measured: why, and what to type next."""


def say(text=""):
    print(text, flush=True)


# ---------------------------------------------------------------- what to compare

def version(text):
    """(engine, its tag) of a release as a person types it, None for anything else."""
    if re.fullmatch(r"v?\d+(\.\d+)+", text):
        return "litert-lm", "v" + text.removeprefix("v")
    return ("llama.cpp", text) if re.fullmatch(r"b\d+", text) else None


def number(tag):
    return tuple(int(n) for n in re.findall(r"\d+", tag))


def sides(old, new, engine, model):
    """(engine, OLD's tag, NEW's tag, or None for a build of one's own)"""
    a, b = version(old), version(new)
    if a is None:
        raise Refusal(f"{old}: OLD is a release, for example v0.20.2 or b13132. A build of your own goes in place of NEW: "
                      f"./bench versions v0.21.0 {old} --model {model}")
    if engine and engine != a[0]:
        raise Refusal(f"{old} is a version of {NAMES[a[0]]}, not of {NAMES[engine]}: leave --engine out")
    if b is None and not (new.startswith(("https://", "http://")) or os.path.exists(os.path.expanduser(new))):
        raise Refusal(f"{new}: no such file, and no release. NEW is a release (v0.21.0), or your own build: a folder, a .tar.gz "
                      "or its https address")
    if b is None and a[0] != "litert-lm":
        raise Refusal("a build of your own can be a LiteRT-LM one only. For llama.cpp give two releases: "
                      f"./bench versions {old} b13368 --model {model}")
    if b and a[0] != b[0]:
        raise Refusal(f"{old} is {NAMES[a[0]]} and {new} is {NAMES[b[0]]}: give two versions of one engine")
    if b and number(b[1]) <= number(a[1]):
        raise Refusal(f"{old} is {'the same version as' if number(a[1]) == number(b[1]) else 'newer than'} {new}: "
                      + ("give two different ones" if number(a[1]) == number(b[1]) else
                         f"the older one comes first, ./bench versions {new} {old} --model {model}"))
    return a[0], a[1], b and b[1]


def model(name, runtime, backend):
    """(model id, file=, bytes or None) of a listed name, ORG/REPO, ORG/REPO/FILE or a file on this computer."""
    path, suffix = os.path.expanduser(name), SUFFIX[runtime]
    if os.path.isfile(path):
        if not path.endswith(suffix) or re.search(r"[\s#]", os.path.abspath(path)):
            raise Refusal(f"{name}: {NAMES[runtime]} needs a {suffix} file, at a path without spaces")
        # many files are called model.litertlm: the content is in the name, so that no two of them become one model
        stem = re.sub(r"[^\w.-]+", "-", os.path.basename(path).removesuffix(suffix))
        return f"local/{stem}-{builds.sha256_file(path)[:8]}", os.path.abspath(path), os.path.getsize(path)
    data = model_list.load()
    files = [f for m in data["models"] for f in m["files"] if f["runtime"] == runtime]
    if found := re.fullmatch(r"([\w.-]+/[\w.-]+)/([^\s#]+)", name):
        if not name.endswith(suffix):
            raise Refusal(f"{name}: {NAMES[runtime]} needs a {suffix} file")
        size = next((f["bytes"] for f in files if (f["repo"], f["file"]) == found.groups()), None)
        return found[1], found[2], size
    listed = model_list.find(data, name)
    repo = [] if listed else [f for f in files if f["repo"].casefold() == name.casefold()]
    of = listed or next((m for m in data["models"] if repo and repo[0] in m["files"]), None)
    if of is None:
        near = ", ".join(m["id"] for m in model_list.nearest(data, name))
        raise Refusal(f"{name}: not in the list of models. " + (f"The nearest names: {near}. " if near else "")
                      + f"All names: docs/model-list.md. Any other file: --model ORG/REPO/FILE{suffix}, or the path of a file")
    picked = [model_list.pick(of, bits, runtime, backend, "android") for bits in ("w4", "w8", "w4e8", "w4h8")]
    chosen = next((f for f in picked if f and (not repo or f in repo)), None) or next(iter(repo), None)
    if chosen is None:
        raise Refusal(f"{name}: the list has no tested {suffix} file of it. Name one: --model ORG/REPO/FILE{suffix}")
    return chosen["repo"], chosen["file"], chosen["bytes"]


def here(model_id, file, size):
    """The path of a model file that this computer has already, or None. The run takes it as it is: a second night measures the file of
    the first one, also where the Hub has another one under that name by then, and needs neither the network nor the Hub's package."""
    import measured_files
    if os.path.isabs(file):
        return file
    found = measured_files.find(model_id, file)
    fits = found.state == measured_files.HERE and os.path.basename(found.path) == file and not re.search(r"[\s#]", found.path)
    return os.path.abspath(found.path) if fits and size in (None, os.path.getsize(found.path)) else None


# ---------------------------------------------------------------- the builds

def label_of(runtime, backend, tag, published, library=True):
    """The build of a release that runs on this processor. LiteRT-LM on the GPU: the one with Google's own GPU library, where it is
    published; before v0.19.0 the only one has it. library=False: the one whose GPU part is compiled in."""
    if runtime == "llama.cpp":
        return tag + ("-snapdragon" if backend == "gpu" else "")
    kinds = published.get(tag)
    if kinds is None:
        there = ", ".join(sorted(published, key=number))
        raise Refusal(f"LiteRT-LM {tag} has no published Android build. There are {there}. A version of your own build goes in place of NEW")
    return f"{tag}-pregpu" if backend == "gpu" and library and "pregpu" in kinds else tag


def packed(path):
    """A build folder as one archive: the same bytes for the same files, so that its name says what is in it."""
    out, names = io.BytesIO(), sorted(n for n in os.listdir(path) if n.startswith("litert_lm_") or n.endswith(".so"))
    with tarfile.open(fileobj=out, mode="w", format=tarfile.USTAR_FORMAT) as tar:
        for name in names:
            if os.path.isfile(os.path.join(path, name)):
                info = tarfile.TarInfo(name)
                info.size, info.mode = os.path.getsize(os.path.join(path, name)), 0o755
                with open(os.path.join(path, name), "rb") as fh:
                    tar.addfile(info, fh)
    return out.getvalue()


NO_BUILD = (f"has no {TOOL['litert-lm']}. A build of your own is the folder with that program and the .so files it loads, or a .tar.gz of "
            "them: the same command again with its path")


@functools.lru_cache(maxsize=1)
def own_archive(where):
    """The bytes of a build of one's own, a folder, an archive, or an archive at an address, once it is seen that it can be one: the
    program this command starts is in it, and no file is the stand-in that git-lfs leaves for one it has not fetched."""
    import pins_add
    if where.startswith(("https://", "http://")):
        with urllib.request.urlopen(where, timeout=120) as answer:
            data = answer.read()
    else:
        path = Path(where).expanduser()
        data = packed(path) if path.is_dir() else path.read_bytes()
    try:
        with tarfile.open(fileobj=io.BytesIO(data)) as tar:
            files = {os.path.basename(m.name): tar.extractfile(m).read(len(pins_add.LFS_POINTER)) for m in tar if m.isfile()}
    except (tarfile.TarError, EOFError, zlib.error, OSError):
        raise Refusal(f"{where} is no folder and no .tar.gz, or is damaged, and {NO_BUILD}") from None
    if TOOL["litert-lm"] not in files:
        raise Refusal(f"{where} {NO_BUILD}")
    if missing := [name for name, start in files.items() if start == pins_add.LFS_POINTER]:
        raise Refusal(f"{where}: git-lfs has not fetched {', '.join(missing)}: git lfs pull in the checkout it comes from, build again, then the "
                      "same command again")
    return data


def own_build(where):
    """A build of one's own in android/bin -> (its label, its entry of the pins)."""
    import pins_add
    import release
    data = own_archive(where)
    name, sha = own_name(data)
    engine = {"label": name, "sha256": sha, "archive": where.rstrip("/")}
    label, folder = release.own_folder(SimpleNamespace(read_url=lambda _: data), run_cell.ANDROID_BIN_DIR, engine, say)
    shas = {file: builds.sha256_file(os.path.join(folder, file)) for file in sorted(os.listdir(folder))}
    return label, {"requested_tag": label, "observed": label, "engine_version": label, "built": f"./bench versions, from {os.path.basename(engine['archive'])}",
                   **{f"{tool}_sha256": shas[tool] for tool in pins_add.TOOLS if tool in shas},
                   "so_files": {file: sha for file, sha in shas.items() if file.endswith(".so")}}


def own_name(data):
    """(the first twelve characters of its sha256, the sha256)"""
    sha = hashlib.sha256(data).hexdigest()
    return sha[:12], sha


def fetched(runtime, label, index, pins):
    """The checked build in android/bin -> its entry of the pins."""
    import release
    entry = release.fetch(run_cell.ANDROID_BIN_DIR, runtime, label, index, say)
    if entry is None and label not in pins.get(runtime, {}):
        raise Refusal(f"{release.folder_of(run_cell.ANDROID_BIN_DIR, runtime, label)} was not fetched by this repository, and nothing here tells "
                      f"whether it is the published {label}: move that folder away, then the same command again")
    return entry


def host_build(runtime, label):
    import release
    return run_cell.SideBuild(runtime, label, f"{run_cell.ENGINES_DIR}/{label}", release.folder_of(run_cell.ANDROID_BIN_DIR, runtime, label))


def get_builds(runtime, backend, old, new, own, index, folder):
    """Both builds on this computer, checked -> [OLD's label, NEW's label]. A build that android/engine-pins.json does not have gets its entry
    in pins.json of the results folder, which every program of this run reads (BENCH_EXTRA_PINS)."""
    import version_trigger
    import side_build_fetch
    pins, extra, published = run_cell.load_pins(), {}, index["latest"].get("android-arm64", {})
    if own:
        new_label, entry = own_build(own)
        same = next((k for k, other in pins["litert-lm"].items() if k != new_label and version_trigger.stamped_as(entry, other)), None)
        if same:
            raise Refusal(f"{own} holds the files of LiteRT-LM {same}: to compare that release, give its version")
        extra["litert-lm"] = {new_label: entry}
        # a build that loads Google's GPU library is held against the release's build that does so too
        labels = [label_of(runtime, backend, old, published, any("Accelerator" in file for file in entry["so_files"])), new_label]
    else:
        labels = [label_of(runtime, backend, tag, published) for tag in (old, new)]
    for label in labels[:1] if own else labels:
        entry = fetched(runtime, label, index, pins)
        if label not in pins.get(runtime, {}):
            extra.setdefault(runtime, {})[label] = entry
    if extra:
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, "pins.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(extra, fh, indent=1)
        os.environ["BENCH_EXTRA_PINS"] = path
    pins = run_cell.load_pins()
    for label in labels:
        build = host_build(runtime, label)
        if why := side_build_fetch.check_programs(build, pins, [f"{build.path}/{TOOL[runtime]}"], index):
            raise Refusal(f"{build.local} is not the published {label} ({why}): move that folder away, then the same command again")
    return labels


def made_differently(labels, backend):
    """Whether the two builds came out of different compilers, as far as that is on record; '' where it is not."""
    registry = builds.Registry()
    if not all(label in registry.pins for label in labels):
        return ""
    return "; ".join(builds.recipe_differences(*(registry.facts(label) for label in labels), backend) or [])


# ---------------------------------------------------------------- the phone

def phone(name, typed):
    """(serial, model) of the phone: its serial, its short name in this user's device_ids.json, or the only one attached. typed: the
    command, for the line that says what to do."""
    serial = (device_ids.load().get(name) or {}).get("serial") or name
    try:
        serial = bench_setup.choose_phone(serial, typed, "--device")
    except bench_setup.Stop as exc:
        raise Refusal(f"{exc}{' Give one of them to --device, or leave it out' if str(exc).startswith(f'No phone {serial} ') else ''}") from None
    abi = bench_setup.adb(serial, "shell", "getprop ro.product.cpu.abi", timeout=30)[1]
    if abi and not abi.startswith("arm64"):
        raise Refusal(f"the phone {serial} runs {abi} programs, and the engines are built for arm64-v8a: take another phone, --device SERIAL")
    return serial, bench_setup.phone_model(serial)


def put(runtime, labels, model_id, file, serial):
    """Both builds on the phone, in engines/<label>, and the model. A folder that is there is used when it is that build, and never
    written over."""
    with open(os.path.join(ROOT, "ops", "dashboard-v1", "schedule.json"), encoding="utf-8") as fh:
        devices = {k: d for k, d in json.load(fh)["devices"].items() if d.get("platform") == "android"}
    try:
        with bench_setup.phone_lock(serial, devices):
            for label in labels:
                build = host_build(runtime, label)
                tool = f"{build.path}/{TOOL[runtime]}"
                if tool in run_cell.adb(["shell", f"ls -d {tool} 2>/dev/null; true"], serial).split():
                    if why := run_cell.side_build_witness(tool, serial):
                        raise Refusal(f"{build.path} on the phone is not {NAMES[runtime]} {label} ({why}). Take it away: "
                                      f"adb -s {serial} shell rm -rf {build.path}, then the same command again")
                    say(f"{NAMES[runtime]} {label}: already on the phone")
                    continue
                say(f"{NAMES[runtime]} {label}: copying it to the phone")
                run_cell.push_side_build(build, serial)
            say(f"The model {os.path.basename(file)}: {'' if os.path.isabs(file) else 'fetched and '}copied to the phone where it is not there yet")
            run_cell.ensure_model(model_id, file, runtime, serial)
    except bench_setup.Stop as exc:
        raise Refusal(f"{exc} Then the same command again") from None
    except subprocess.SubprocessError as exc:
        raise Refusal(f"the copy to the phone broke off ({type(exc).__name__}): check the cable and the phone's free storage, then the same "
                      "command again") from None


def quiet(serial, labels):
    """After a start that was ended here: end what it left running on the phone -> True when the phone says that nothing is."""
    code, said = bench_setup.adb(serial, "shell", "ps -A -o PID,ARGS", timeout=20)
    left = [line.split(None, 1) for line in said.splitlines()]
    pids = [p[0] for p in left if len(p) == 2 and p[0].isdigit() and any(f"{run_cell.ENGINES_DIR}/{label}/" in p[1] for label in labels)]
    if pids:
        bench_setup.adb(serial, "shell", f"kill -9 {' '.join(pids)}", timeout=20)
    return code == 0


# ---------------------------------------------------------------- the list and the run

def rows(runtime, backend, labels, names, model_id, file, runs):
    """The two lines of the list, alike but for the build."""
    options = [f"backend={backend}"] if runtime == "litert-lm" or backend == "gpu" else []
    options += [f"file={file}", f"context-tokens={CONTEXT}", f"runs={runs}"] + (["regime=warm"] if runtime == "litert-lm" else [])
    options += ["local=1"] if os.path.isabs(file) else []
    return [f"android {runtime} {model_id} {TASK} {' '.join(options)} engine-build={label} beside={name}" for label, name in zip(labels, names)]


def cell_of(line):
    """A line of the list as the runner reads it."""
    _, runtime, model_id, task, *options = line.split()
    return {"runtime": runtime, "model_id": model_id, "task": task, "opts": dict(o.split("=", 1) for o in options)}


def minutes(lines, size, rest, runs, identifier=""):
    """About how long the launches take, by the speeds of this phone, or by the planning defaults."""
    import turns
    with open(os.path.join(ROOT, "android", "ddp", "devices.json"), encoding="utf-8") as fh:
        phones = {k: d for k, d in json.load(fh).items() if isinstance(d, dict) and d.get("speeds")}
    speeds = next((d["speeds"] for d in phones.values() if d.get("display") == identifier), turns.DEFAULT_SPEEDS)
    seconds = 0
    for cell in map(cell_of, lines):
        both = run_cell.llama_bench_two_launch(cell["runtime"], cell["task"])
        commands = [f"-r {n}" for n in (1, 5)] if both else None
        seconds += runs * (sum(turns.launch_seconds(cell, run_campaign.arm_of(cell), size, speeds, commands, 2)) + rest * (2 if both else 1))
    count = max(1, round((seconds - rest) / 60))
    return f"{count} minute{'' if count == 1 else 's'}"


def launches(folder):
    """[(version, prompt speed, reply speed)] of the records so far, in the order they were measured; None for a speed without a number."""
    out = []
    for path in Path(folder).glob("app-path-android/*.json"):
        with contextlib.suppress(ValueError, OSError, KeyError, TypeError):
            record = json.loads(path.read_text(encoding="utf-8"))
            metrics = record["metrics"]
            out.append((record["conditions"]["launchIndex"], record["engineVersion"], metrics.get("promptTokensPerSecond"),
                        metrics.get("decodeTokensPerSecond")))
    return [row[1:] for row in sorted(out, key=lambda row: row[0])]


def end(child):
    """End the runner and what it started on this computer."""
    for name, wait in (("SIGTERM", 10), ("SIGKILL", 10)):
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(child.pid, getattr(signal, name))
        with contextlib.suppress(subprocess.TimeoutExpired):
            child.wait(wait)
            return


def measured(done):
    return [row for row in done if row[1] or row[2]]


def measure(listed, folder, serial, labels, names, runs, rest):
    """The runner of every Android campaign over the list, in rounds -> (what went wrong or "", whether a person stopped it)."""
    env = {k: v for k, v in os.environ.items() if k not in NOT_OURS}
    env.update(BENCH_ANDROID_SERIAL=serial, BENCH_RAW_ROOT=os.path.dirname(folder), CAMPAIGN=os.path.basename(folder), ROUNDS=str(runs),
               COOLDOWN=str(rest), BENCH_SITTING="1", BENCH_DRIVER_START_EPOCH=str(time.time()))
    total, told, waits = runs * 2, 0, 0
    ends = routes.Ends()
    with open(os.path.join(folder, "run.log"), "ab") as log:
        child = subprocess.Popen([sys.executable, os.path.join(ROOT, "android", "bench", "run_campaign.py"), listed], stdout=log,
                                 stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, env=env, start_new_session=True)

        def progress():
            nonlocal told, waits
            done = launches(folder)
            for name, prompt, reply in done[told:]:
                told += 1
                say(f"  {told} of {total}  {name}: " + (f"prompt {prompt or 0:,.0f}, reply {reply or 0:,.1f} tokens per second" if prompt or reply else
                                                       "no number"))
            warm = lines_of(folder, "THERMAL_GATE.txt")
            if len(warm) > waits:
                waits = len(warm)
                say("  the phone was still warm after the wait; the next launch began all the same")
            return next((name for name in names if len(own := [row for row in done if row[0] == name]) >= GIVE_UP and not measured(own)), None)
        try:
            while child.poll() is None:
                time.sleep(POLL_S)
                if dead := progress():
                    with ends:
                        end(child)
                        quiet(serial, labels)
                    return f"{dead} gave no number in its first {GIVE_UP} launches{last_words(folder, dead)}", False
            progress()
        except (KeyboardInterrupt, SystemExit):
            with ends:
                end(child)
                answered = quiet(serial, labels)
                progress()
            return "you stopped it" + ("" if answered else "; the phone does not answer, a launch that still runs there ends by itself"), True
    return why_ended(folder, serial, child.returncode), False


def last_words(folder, name):
    """What the last launch of a version said: the line that names an error, or the last one, and where the whole text is."""
    logs = sorted(Path(folder).glob(f"app-path-android/*__beside{name}_*.log"), key=os.path.getmtime)
    if not logs:
        return f": {folder}/run.log says why"
    said = [line.strip() for line in logs[-1].read_text(encoding="utf-8", errors="replace").splitlines() if line.strip() and "EXIT_CODE=" not in line]
    named = [line for line in said if re.search(r"CANNOT LINK|error|fault|abort|not found|no such", line, re.I)] or said[-1:]
    return (f". The last one said: {named[-1][:200]}" if named else "") + f" (the whole text: {logs[-1]})"


def lines_of(folder, name):
    path = os.path.join(folder, "app-path-android", name)
    with contextlib.suppress(OSError), open(path, encoding="utf-8", errors="replace") as fh:
        return [line.strip() for line in fh if line.strip()]
    return []


def why_ended(folder, serial, code):
    """What ended the runner before the last launch, in words; "" when nothing did."""
    if code == 0:
        return ""
    stop = " ".join(lines_of(folder, "SITTING_STOP.txt"))
    if "non-nominal" in stop:
        return "the phone stayed too warm: three launches began warm although each of them had waited. Let it cool down, out of its case and off a charger pad"
    if bench_setup.adb(serial, "get-state", timeout=20)[1] != "device":
        return "the phone was lost: check the cable"
    if code == 3:
        return "another benchmark is running on the phone: wait until it ends"
    failed = lines_of(folder, "FAILURES.txt")
    name = re.search(r"beside=(\S+)", failed[-1]) if failed else None
    return (f"a launch of {name[1]} gave no number" if name else f"the runner ended with exit code {code}") + f": {folder}/run.log says why"


# ---------------------------------------------------------------- the verdict

def of_this_list(data, cell):
    """The lines of the page for the model file and the processor of this run: a results folder can hold more than one."""
    wanted = run_campaign.arm_of(cell), cell["model_id"], os.path.basename(cell["opts"]["file"])
    return [x for x in data["lines"] if (x["arm"], x["repo"], os.path.basename(x["file"])) == wanted]


def verdicts(lines, old, new):
    """(the line NEW stands on, [(metric, name of the speed, its step in the terms of news.py, or None)])"""
    from news import _side
    line = next((x for x in lines if x["current"]["engine"] == new), None)
    out = []
    for metric, name in METRICS:
        step = next((s for s in line["steps"][metric] if s["prev_engine"] == old), None) if line else None
        out.append((metric, name, step and {**step, "sides": [_side(step[k], metric) for k in ("prev", "point")]}))
    return line, out


def too_small(step):
    """A difference that one night does not call and a second one could: "; every run is lower, by 4 %", else ''."""
    pct, side = changed.percent(*step["sides"]), changed.apart(*step["sides"])
    return f"; every run is {'higher' if side > 0 else 'lower'}, by {abs(pct):.0f} %" if side and abs(pct) > changed.MORE_NIGHTS else ""


def in_words(line, metric, step):
    """The verdict on one speed, as the rule gives it."""
    from words import change_words
    nights = step["times"]
    where = line["device"], changed.processor(line["platform"], line["arm"]), changed.runtime(line["arm"]), line["task"], metric.removesuffix("_tps")
    if not changed.tells(*step["sides"]) and step["verdict"] not in ("faster", "slower"):       # a change far past what two runs do by themselves is called
        return changed.FEW_WORDS
    if step["verdict"] in ("faster", "slower"):
        return f"{change_words(metric, step['prev_value'], step['value'])}, {changed.ONE_NIGHT_WORDS if nights == 1 else f'on {nights} nights'}"
    if step["verdict"] == "open":
        return f"not decided yet: {change_words(metric, step['prev_value'], step['value'], beside=False)}; {'; '.join(step['why'])}"
    same = "no change" if nights > 1 else f"no change of more than {changed.ONE_NIGHT:.0f} %, {changed.ONE_NIGHT_WORDS}{too_small(step)}"
    return same + (". It says little here: on this processor more than half of the falls of 20 % are missed"
                   if changed.blind(*where, nights=nights) else "")


def judged(step):
    """A step's part in the exit code."""
    if step is None:
        return BROKEN
    if not changed.tells(*step["sides"]) and step["verdict"] not in ("faster", "slower"):
        return OPEN
    return {"faster": CHANGED, "slower": CHANGED, "small": NO_CHANGE}.get(step["verdict"], OPEN)


def side_words(name, side, metric):
    from words import number as shown
    runs = f"{side['n']} run{'' if side['n'] == 1 else 's'}"
    return f"{name} {shown(metric, side['median'])} ({shown(metric, side['low'])} to {shown(metric, side['high'])}, {runs})"


def next_night(step):
    """' after 10:15 on 24 December': when the night after the one that this verdict rests on begins, by the rule's own cut, on this
    computer's clock and a few minutes later; '' where it has begun."""
    first = min(changed.moment(step[side]["began"]) for side in ("prev", "point"))
    at = (first + datetime.timedelta(hours=changed.NEW_NIGHT, minutes=5)).astimezone()
    at += datetime.timedelta(minutes=-at.minute % 5)
    return f" after {at:%H:%M} on {at.day} {at:%B}" if at > datetime.datetime.now().astimezone() else ""


def what_now(found):
    """What decides what is open, or confirms a change that rests on one night; "" where nothing is left to do."""
    steps = [step for _, _, step in found if step]
    open_, calls = [s for s in steps if judged(s) == OPEN], [s for s in steps if judged(s) == CHANGED]
    if any(not changed.tells(*s["sides"]) for s in open_):
        return "the same command again. A verdict needs three counted runs of each version in one go"
    if once := [s for s in open_ if s["times"] == 1]:
        return f"the same command again{next_night(once[0])}. A second night decides it, and its runs are added to these"
    if open_:
        return "nothing more. The two versions lie closer together than this phone's own ups and downs, and another night like these does not change that"
    if once := [s for s in calls if s["times"] == 1]:
        return f"to confirm it on a second night, the same command again{next_night(once[0])}"
    if small := [s for s in steps if judged(s) == NO_CHANGE and s["times"] == 1 and too_small(s)]:
        return (f"to know whether the {abs(changed.percent(*small[0]['sides'])):.0f} % are real, the same command again{next_night(small[0])}. "
                f"Two nights call a change of more than {changed.MORE_NIGHTS:.0f} %")
    return ""


def report(results, cell, old, new, names):
    """The end of every run -> its exit code, as far as the numbers decide it."""
    import digest
    import history
    import news
    import records
    from words import day
    subject = NAMES[cell["runtime"]]
    data = news.compute(records.read(results), subject)
    lines = of_this_list(data, cell)
    line, found = verdicts(lines, old, new)
    say()
    for metric, name, step in found:
        if step:
            say(f"{name}: " + ", ".join(side_words(n, side, metric) for n, side in zip(names, step["sides"])) + f": {in_words(line, metric, step)}"
                + ("." if step["point"]["sitting"] in data["last"] else f" (measured on {day(step['point']['captured'])}; this run has too few)."))
        elif metric != "mem_peak_mb":
            have = {p["engine"] for x in lines for p in x["every"] if p[metric]}
            without = [n for engine, n in zip((old, new), names) if engine not in have]
            say(f"{name}: no verdict, " + (f"{' and '.join(without)} gave no number that counts." if without else
                                           "the two versions have no numbers from one run."))
    # what the digest says besides: a change that an earlier night showed and this one does not, and a version without a number
    for more in filter(None, (digest.back_line(data), digest.missing_words(data, data["missing"]))):
        say(more)
    if now := what_now(found):
        say(f"\nWhat to do now: {now}.")
    with contextlib.redirect_stdout(io.StringIO()):
        history.main(["page", "--results", results, "--subject", subject])
        history.main(["digest", "--results", results, "--subject", subject])
    codes = {judged(step) for metric, _, step in found if step or metric != "mem_peak_mb"}
    return next(code for code in (BROKEN, CHANGED, OPEN, NO_CHANGE) if code in codes)


# ---------------------------------------------------------------- the command

def plan(args, runtime, backend, old, new, tag, file, size, model_id, index, typed):
    """--dry-run: what would be fetched and run. Nothing is, and no phone is asked."""
    import measured_files
    import side_build_fetch
    published = index["latest"].get("android-arm64", {})
    own = None if new else args.new
    kinds = [label_of(runtime, backend, tag, published) for tag in filter(None, (old, new))]
    say("To fetch:")
    for label in kinds:
        build = host_build(runtime, label)
        source = side_build_fetch.source(build, index)
        if source is None:
            raise Refusal(f"{NAMES[runtime]} {label} has no published build")
        say(f"  {NAMES[runtime]} {label}: " + ("here already" if os.path.isdir(build.local) else
                                               f"{source.name}, {bench_setup.megabytes(source.bytes)}" if source.bytes else
                                               "from llama.cpp's own release; its size is not known here"))
    if own:
        say(f"  your build {own}: " + ("from its address; its name comes from its sha256" if own.startswith("http") else "here already"))
        kinds.append(tag)
    here = os.path.isabs(file) or bool(measured_files.find(model_id, file, None).path)
    say(f"  the model {model_id} {os.path.basename(file)}: "
        + ("here already" if here else bench_setup.megabytes(size) if size else "its size is not known here"))
    lines = rows(runtime, backend, kinds, [old, new or kinds[-1]], model_id, file, args.runs)
    say("\nThe list:\n" + "\n".join(f"  {line}" for line in lines))
    say(f"\n{args.runs * 2} launches, {args.runs} of each version, in turns, {args.rest} s rest between two: about "
        f"{minutes(lines, size, args.rest, args.runs)} on the phone, after everything is copied to it.")
    if note := made_differently(kinds, backend):
        say(f"The two builds were not made in the same way, and a difference can come from that too: {note}.")
    say(f"\nNothing was fetched. To measure it: {typed}")
    return NO_CHANGE


def slug(text):
    return re.sub(r"[^a-z0-9.]+", "-", text.lower()).strip("-")


def results_name(identifier, serial, runtime, backend, old, tag, model_id, file):
    """The folder of one phone, pair and model. A model id of a file on this computer names the file already."""
    words = [identifier, hashlib.sha256(serial.encode()).hexdigest()[:4], runtime, backend, old, tag, model_id]
    return "-".join(map(slug, words + ([] if os.path.isabs(file) else [file.removesuffix(SUFFIX[runtime])])))


def run(args, typed):
    import release
    runtime, old, new = sides(args.old, args.new, args.engine, args.model)
    backend = args.backend or ("gpu" if runtime == "litert-lm" else "cpu")
    if args.runs < changed.MIN_RUNS:
        raise Refusal(f"--runs {args.runs}: the rule needs {changed.MIN_RUNS} counted runs of each version or more; 5 leave room for one that does not count")
    model_id, file, size = model(args.model, runtime, backend)
    own = None if new else args.new
    away = own and own.startswith("http") and args.dry_run      # it is not fetched, so nobody knows its name yet
    tag = new or ("own-ITS-SHA256" if away else f"own-{own_name(own_archive(own))[0]}")
    say(f"{NAMES[runtime]} {old} and {new or 'your build ' + own}, on the phone's {backend.upper()}, with {model_id} {os.path.basename(file)}")
    index = release.read_index()
    if args.dry_run:
        return plan(args, runtime, backend, old, new, tag, file, size, model_id, index, typed)
    local = here(model_id, file, size)
    if not local:
        try:
            import huggingface_hub  # noqa: F401
        except ImportError:
            raise Refusal("the model download needs one Python package: python3 -m venv ~/elb-venv && . ~/elb-venv/bin/activate && "
                          "pip install huggingface_hub, then the same command again") from None
    serial, identifier = phone(args.device, typed)
    say(f"Phone: {identifier} ({serial})")
    results = os.path.abspath(args.results or os.path.join(
        "versions-results", results_name(identifier, serial, runtime, backend, old, tag, model_id, file)))
    labels = get_builds(runtime, backend, old, new, own, index, results)
    names, file = [old, new or labels[1]], local or file
    put(runtime, labels, model_id, file, serial)
    started = datetime.datetime.now().astimezone()
    folder = os.path.join(results, "raw", f"{started:%Y-%m-%d-%H%M%S}-versions")
    os.makedirs(folder)
    lines = rows(runtime, backend, labels, names, model_id, file, args.runs)
    listed = os.path.join(folder, "list.cells")
    with open(listed, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    with open(os.path.join(folder, "SESSION.json"), "w", encoding="utf-8") as fh:
        json.dump({"schema": "bench-versions.v1", "run": os.path.basename(folder), "platform": "android", "device_identifier": identifier,
                   "cells": "list.cells", "cells_expected": 2, "started": started.isoformat(timespec="seconds"), "command": typed}, fh, indent=1)
    if note := made_differently(labels, backend):
        say(f"The two builds were not made in the same way, and a difference can come from that too: {note}.")
    say(f"{args.runs * 2} launches in turns, {args.rest} s rest between two: about {minutes(lines, size, args.rest, args.runs, identifier)}. "
        "Ctrl-C ends it and keeps what is measured.")
    ended, person = measure(listed, folder, serial, labels, names, args.runs, args.rest)
    done = len(measured(launches(folder)))
    if ended:
        say(f"\n{'Ended before its time: ' if done < args.runs * 2 else ''}{ended}. {done} of {args.runs * 2} launches are measured and kept.")
    shown = ["the own build" if own and name == names[1] else name for name in names]
    code = report(results, cell_of(lines[0]), names[0], names[1], shown) if done else BROKEN
    say(f"\nThe records: {results}" + (" (page/index.html shows them)" if done else ""))
    return STOPPED if person else BROKEN if ended else code


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    parser = argparse.ArgumentParser(prog="./bench versions", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("old", metavar="OLD", help="a release: v0.20.2 (LiteRT-LM), b13132 (llama.cpp)")
    parser.add_argument("new", metavar="NEW", help="a newer release, or a LiteRT-LM build of your own: a folder, a .tar.gz or its https address")
    parser.add_argument("--model", required=True, help="a name of the list (qwen3-0.6b), ORG/REPO, ORG/REPO/FILE, or a file on this computer")
    parser.add_argument("--device", metavar="PHONE", help="the phone's serial, or its short name in this computer's device_ids.json; without it: the "
                                                          "only one attached")
    parser.add_argument("--engine", choices=tuple(NAMES), help="the engine is read from OLD; this only checks it")
    parser.add_argument("--backend", choices=("gpu", "cpu"), help="default: gpu for LiteRT-LM, cpu for llama.cpp")
    parser.add_argument("--runs", type=int, default=5, metavar="N", help="launches of each version (default 5; the rule needs 3 that count)")
    parser.add_argument("--rest", type=int, default=60, metavar="S", help="seconds between two launches (default 60)")
    parser.add_argument("--results", metavar="DIR", help="default: a folder for this phone, pair and model below versions-results/")
    parser.add_argument("--dry-run", action="store_true", help="what it would fetch and run; no phone is needed")
    args = parser.parse_args(argv)
    typed = shlex.join(["./bench", "versions", *(word for word in argv if word != "--dry-run")])
    try:
        return run(args, typed)
    except KeyboardInterrupt:
        print("\nversions: stopped. The same command begins again; what was measured before stays", file=sys.stderr)
        return STOPPED
    except (Refusal, SystemExit, OSError, ValueError, RuntimeError, EOFError, http.client.HTTPException, tarfile.TarError, zlib.error,
            subprocess.SubprocessError) as exc:
        if isinstance(exc, SystemExit) and isinstance(exc.code, int):
            raise
        print(f"versions: {exc}", file=sys.stderr)
        return REFUSED


if __name__ == "__main__":
    sys.exit(main())

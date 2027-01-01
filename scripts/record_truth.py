"""record_truth: can this record be true?

A record says which file ran on which engine, where, and how fast. Most of that is said a second time somewhere else: in
the engine's own log, in the list of the engines' builds, in the list of the model files, in the clock of the whole launch.
This module compares the two. scripts/session_check.py asks it for every sitting before the sitting is stored, on every
platform alike, and holds the sitting for a person where the two differ.

Each question (QUESTIONS) gets one run and answers

  None   it cannot be asked: this record or its log does not hold the second source. That is "not known", never "fine":
         unasked() counts these per runtime, so that a question only one engine can be asked is seen
  ""     both sources agree
  words  a doubt: what the record says and what the other source says

changed_midway() reads a whole sitting: one engine file and one model file per row, from the first launch to the last.
What a reply says (loops, word salad) is not asked here.
"""
import collections
import datetime
import functools
import hashlib
import json
import math
import os
import re
import statistics

import build_summary
import parsers
import prompt_clock
import public_files
import run_flags
from bench_common import bandwidth_utilization, plain_arm

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SHA = re.compile(r"[0-9a-f]{64}")
# a version inside an artifact's name: CLiteRTLM.xcframework.zip@v0.21.0, llama-b13368-xcframework.zip
VERSION_IN_NAME = re.compile(r"@(v?\d+\.\d+\.\d+)|(?<![0-9a-z])(b\d{4,6})(?![0-9a-z])")
# llama.cpp names its build in every log: "build : b13368-7b923e60a" (llama-cli), "build_number": 13368 (llama-bench)
LLAMA_BUILD = re.compile(r'(?m)^build\s*:\s*b?(\d+)|"build_number":\s*(\d+)')
MODEL_IN_LOG = re.compile(r'(?m)^(?:model_assets: model_path|model\s*):\s*(\S+)|"model_filename":\s*"([^"]+)"')
BACKEND_WORD = re.compile(r"(?i)choose backend: (\w+)|--backend[= ](\w+)")
DELEGATED = re.compile(r"Replacing (\d+) out of (\d+) node")
LAYERS_ON_GPU = re.compile(r"offloaded (\d+)/(\d+) layers to GPU")
# how far a true record strays, read on every stored record since 2026-11-23 (docs/session-check-v1.md, "Can the record be true?")
SAME_SPEED = 0.01           # a record's speed against the one its log prints
FIRST_TOKEN = (0.5, 2.0)    # the first token's time over the prompt's tokens / its speed, from LONG_PROMPT tokens on (a cold pass: up to 1.82)
LONG_PROMPT = 128
CLOCK_SLACK = (1.02, 1.0)   # the launch's own clock: 2 % and one second
RUN_SLACK = (1.05, 0.0)     # the Mac and iPhone runners' clock starts with the prompt and stops with the last token (up to 1.007)
# Mac and iPhone: median of clock seconds / seconds at the two speeds, over each stored row.
RUN_SECONDS = 0.1           # fixed overhead for generation alone
FIXED_SECONDS = 0.5         # clocks that include setup or draining the stream
RUN_TIMES = 2.0             # generation alone: up to 1.0775
LAUNCH_TIMES = 6.0          # process clock less measured load: up to 5.4021
DRAIN_TIMES = 13.0          # old app clock including uncounted output after the cap: up to 12.0095
TWO_CLOCKS = (0.8, 1.25)    # the engine's speed over the runner's own for one cell, median of the later passes (0.90 to 1.17)
GPU_SHARE = 0.9             # of a GPU row's graph nodes, how many the GPU has to hold
LETTERS_A_TOKEN = 2.0       # a reply of N tokens in Latin letters has at least twice as many letters; in other scripts 0.5
MEMORY_CEILING = 100.0      # % of the memory's bandwidth that reading the weights once a token may take
SAMPLE = 190                # the Mac and iPhone runners store the reply's first 200 letters: a shorter one is the whole reply
SENTENCE_END = tuple(".!?。！？:：…*`)\"'”’』」）|>]}-")
# whose own word metrics.stopReason is on a phone or a PC. The runners of the others conclude "stop" from a count below the budget, and a
# reply that was cut has that, too
SAYS_WHY = ("llama.cpp", "onnxruntime-genai")
# the kinds of line that need no full stop: an item of a list, a line that begins in bold, a row of a table, a heading. Such a line is
# through where the others of its kind have none either
NO_STOP = tuple(re.compile(begin) for begin in (r"[-*+\u2022\u2013]\s+", r"\d{1,3}[.)]\s+", r"\*\*", r"\|", r"#{1,6}\s+"))
LINE_END = tuple(".!?。！？…|")
HALF = "\ufffd\u200d"      # what a letter or an emoji leaves that was cut in its middle
SENTENCE_INSIDE = re.compile(r"[.!?]\s|[。！？]")

FILE_TODO = ("if the Hub replaced the file, read its bits (scripts/model_files.py <base model>), so that models/file-bits.json knows it; "
             "else push the right file and retake the row")


class Run:
    """One record with what its log and its reply say; `floor` = the fewest tokens any engine ever counted for its prompt
    with the same model, `ran` = the sha256 of every file that ran under this name in an earlier set of runs. `ordered`: the caller also asks
    the order of two numbers, which reads the prompt's second clock itself (render_leaderboard._second_clock); then two_clocks leaves the
    prompt to it, and the first token has the same room as there. A set of runs has narrower limits here.
    `beside` is the word after forms= on the line for this row."""
    def __init__(self, path, record, log=None, reply=None, floor=None, ran=(), ordered=False, beside=""):
        self.ordered = ordered
        self.path, self.record, self.log, self.reply, self.floor, self.ran = path, record, log or "", reply, floor, set(ran)
        self.beside = beside
        if reply and record.get("runtime", "").startswith("llama"): self.reply = reply.rsplit("(truncated)", 1)[-1]     # llama-cli's echo of the prompt
        self.metrics, self.conditions = record.get("metrics") or {}, record.get("conditions") or {}
        self.model = record.get("model") or {}
        self.runtime, self.stamp = record.get("runtime") or "", str(record.get("engineVersion") or "")
        self.platform = build_summary.platform_of(record)
        self.engine = next((e for e in ("litert-lm", "llama.cpp") if self.runtime.startswith(e)), None)

    def number(self, *names):
        """The first of the metrics or conditions that holds a number."""
        for name in names:
            for source in (self.metrics, self.conditions):
                if isinstance(source.get(name), (int, float)) and not isinstance(source.get(name), bool): return source[name]
        return None

    @property
    def file(self):
        """(repo, file name) in small letters, as the model lists write them. On a phone the file name starts with the model id."""
        own = str(self.model.get("id") or "")
        repo = "/".join(str(self.model.get("hfRepoId") or own).split("/")[:2])
        name = os.path.basename(str(self.model.get("file") or self.model.get("primaryFile") or ""))
        for prefix in (own, repo): name = name.removeprefix(prefix.replace("/", "_") + "_")
        return repo.lower(), name.lower()

    @property
    def speeds(self):
        return self.number("promptTokensPerSecond", "prefillTokensPerSecond"), self.number("decodeTokensPerSecond")


def _json(rel):
    with open(os.path.join(ROOT, rel), encoding="utf-8") as fh: return json.load(fh)


@functools.cache
def known_files():
    """sha256 -> {"names": {(repo, file)}, "bits": what models/file-bits.json read, None = not known}."""
    out = collections.defaultdict(lambda: {"names": set(), "bits": None})
    for sha, entry in _json("models/file-bits.json").items():
        repo = "/".join(entry["read_from"].split("/")[:2])
        out[sha]["bits"] = entry
        out[sha]["names"].add((repo.lower(), os.path.basename(entry["read_from"]).lower()))
        if entry["read_from"] == repo: out[sha]["names"].add((repo.lower(), ""))     # an MLX model is its whole repository: a row names no file of it
    fetched = []
    for model in _json("models/tracked-models.json")["models"]:
        for f in model["files"]:
            if sha := f.get("sha256"):
                out[sha]["names"].add((f["repo"].lower(), os.path.basename(f["file"]).lower()))
                if other := f.get("fetched_sha256"): fetched.append((sha, other))
    for sha, other in fetched:
        out[other]["names"].update(out[sha]["names"])
        if out[sha]["bits"] is not None: out[other]["bits"] = out[sha]["bits"]
    recipes = _json("models/ortgenai-recipes.json")
    for sha in SHA.findall(json.dumps(recipes)): out[sha]
    # The record names the recipe folder. The bits table names model.onnx inside it.
    for recipe in recipes["recipes"]:
        if sha := recipe.get("model_onnx_sha256"):
            out[sha]["names"].add((recipe["model_id"].lower(), os.path.basename(recipe["folder"]).lower()))
    return dict(out)


@functools.cache
def files_by_name():
    """(repo, file) -> the sha256 of every file the model lists know under that name."""
    out = collections.defaultdict(set)
    for sha, entry in known_files().items():
        for name in entry["names"]: out[name].add(sha)
    return dict(out)


@functools.cache
def engine_files():
    """(engine, tag) -> the sha256 of every tool of that build, side builds ("v0.21.0-pregpu") under their own tag."""
    pins = _json("android/engine-pins.json")
    return {(engine, tag): {v for k, v in entry.items() if isinstance(v, str) and k.endswith("_sha256") and SHA.fullmatch(v)}
            for engine in ("litert-lm", "llama.cpp") for tag, entry in pins[engine].items() if isinstance(entry, dict)}


# ---------------------------------------------------------------- the model file

def file_known(run):
    """The bytes that ran are a file we know, or ran under this name before. A name nobody knows yet is a file's first run."""
    sha = run.model.get("sha256")
    if not sha: return None
    if sha in known_files() or sha in run.ran: return ""
    others = files_by_name().get(run.file, set()) | run.ran
    if not others: return None
    return (f"{run.file[1]} has other bytes than before (sha256 {sha[:12]}, known: "
            f"{', '.join(sorted(s[:12] for s in others)[:3])}): {FILE_TODO}")


def file_name(run):
    """The bytes that ran belong to the name the row shows, and the engine opened that name."""
    opened = {re.split(r"[\\/]", a or b)[-1] for a, b in MODEL_IN_LOG.findall(run.log)}      # a Windows log has backslashes, read here on any computer
    own = os.path.basename(str(run.model.get("file") or ""))
    if opened and own and opened != {own}:
        return f"the engine's log opened {', '.join(sorted(opened))}, the row names {own}"
    known = known_files().get(run.model.get("sha256") or "")
    if not (known and known["names"]): return "" if opened and own else None
    if run.file in known["names"]: return ""
    # a model that no repository of the Hub holds (Core AI, an export of our own) goes by the id that the table of the files has for its bytes
    line = public_files.load(public_files.TABLE)[0].get(run.model["sha256"])
    if line and run.model.get("id") in line["run_as"].split(", "): return ""
    names = ", ".join(sorted("/".join(n) for n in known["names"]))
    return f"sha256 {run.model['sha256'][:12]} is {names}, the row names {'/'.join(run.file)}"


def file_width(shas, part, rank=0):
    """Width by share of weights, only if every candidate names it and agrees."""
    found = set()
    for sha in shas:
        bits = (known_files().get(sha) or {}).get("bits") or {}
        widths = bits.get("groups", {}).get(part, {}).get("widths") or {}
        if len(widths) <= rank: return None
        found.add(sorted(widths, key=widths.get, reverse=True)[rank])
    return next(iter(found)) if len(found) == 1 else None


def file_label(run):
    """Check the main body width (Q4_K_M: 4) and explicit claims about other widths."""
    # a Mac or iPhone record without a sha256: what every file the lists know under its name has
    repo, name = run.file
    text = str(run.model.get("quantization") or "")
    if run.runtime.startswith("onnxruntime-genai"):
        # The app names the config inside the recipe folder.
        if name == "genai_config.json":
            name = os.path.basename(os.path.dirname(run.model.get("file") or run.model.get("primaryFile"))).lower()
    if run.runtime == "mlx-lm" and name == run.model.get("hfRevision"):
        name = ""     # a snapshot of the whole repository
    named = files_by_name().get((repo, name), set())
    shas = {run.model["sha256"]} if run.model.get("sha256") else named
    label = re.match(r"(?:body +)?(?:INT|Q|IQ|FP|BF)(\d+)", text, re.I)
    if not label:
        label = re.match(r"(?:body +|mlx-affine-)?(\d+)[ -]?bits?\b", text, re.I)
    width = file_width(shas, "body") if label else None
    if width and label.group(1) != width:
        return f"the label says {text[:40]!r}, most weights of the file have {width} bits"
    if run.runtime.startswith("mlx") and (embedding := re.search(r"\bembedding +(\d+)[ -]?bits?\b", text, re.I)):
        bits = file_width(shas | named, "embedding")
        if not bits: return None
        if embedding.group(1) != bits:
            return f"the label says embedding {embedding.group(1)}-bit, the file's embedding has {bits} bits"
    if run.runtime.startswith("onnxruntime-genai") and (mixed := re.match(r"(?:body +)?int\d+\s*\+\s*int(\d+)\b", text, re.I)):
        bits = file_width(shas | named, "body", 1)
        if not bits: return None
        if mixed.group(1) != bits:
            return f"the label says {mixed.group()!r}, the second width of the file's body is {bits} bits"
    return "" if width else None


# ---------------------------------------------------------------- the engine

def engine_file(run):
    """The engine's file is one of the build the row is stamped with."""
    art = str(run.record.get("engineArtifact") or "")
    if SHA.fullmatch(art):
        built = str(run.conditions.get("engineBuild") or run.stamp)
        known = [v for (e, tag), v in engine_files().items() if e == run.engine and (tag in (run.stamp, built) or tag.startswith(run.stamp + "-"))]
        if not known: return None
        if art in set().union(*known): return ""
        whose = sorted(tag for (e, tag), v in engine_files().items() if e == run.engine and art in v)
        return f"stamped {run.stamp}, but the engine's file {art[:12]} is {' / '.join(whose) if whose else 'of no build we know'}"
    named = {a or b for a, b in VERSION_IN_NAME.findall(art)}
    if not named: return None
    return "" if run.stamp in named else f"stamped {run.stamp}, but the engine's file is {art[:80]}"


def engine_log(run):
    """The build the engine names itself, and the folder it was started from, are the stamp's."""
    asked = False
    if run.engine == "llama.cpp" and (own := re.match(r"b(\d+)", run.stamp)):
        said = {a or b for a, b in LLAMA_BUILD.findall(run.log)}
        asked = bool(said)
        if said and said != {own.group(1)}: return f"stamped {run.stamp}, but the log says build {', '.join('b' + s for s in sorted(said))}"
    folders = set(re.findall(r"/engines/([^/\s:]+)/", str(run.conditions.get("engineCommand") or "")))
    built = str(run.conditions.get("engineBuild") or "")
    if " " in built: built = ""      # a build of main on a Mac: a sentence on how it was made, no name (import_litert_cli.py)
    if folders and built:
        asked = True
        if folders != {built}: return f"recorded as {built}, but started from the folder {', '.join(sorted(folders))}"
    stamp, built = run.stamp.replace("@", "-"), built.replace("@", "-")      # main@b7c40ea81 and main-b7c40ea81 are one build
    if built and stamp and built != stamp and not built.startswith(stamp + "-"):
        return f"stamped {run.stamp}, but recorded as {built}"
    return "" if asked else None


def engine_place(run):
    """The engine worked on the processor the row names."""
    arm = plain_arm(run.runtime)
    gpu, cpu = arm.endswith("-gpu"), "-cpu" in arm or arm == "llama.cpp" and run.platform == "android"
    if not (gpu or cpu): return None
    lines = run.conditions.get("backendRegistered")
    lines = "\n".join(map(str, lines)) if isinstance(lines, list) else ""
    own = lines + "\n" + str(run.conditions.get("engineCommand") or "") + "\n" + run.log
    want = "gpu" if gpu else "cpu"
    said = {(a or b).lower() for a, b in BACKEND_WORD.findall(own)}
    if said and said != {want}: return f"a {want.upper()} row, but the engine says backend {', '.join(sorted(said - {want}))}"
    parts = [tuple(map(int, p)) for p in DELEGATED.findall(lines) or DELEGATED.findall(run.log)]
    if gpu and parts and (share := sum(a for a, _ in parts) / max(1, sum(b for _, b in parts))) < GPU_SHARE:
        return f"a GPU row, but the GPU took {share:.0%} of the graph's nodes and the CPU ran the rest"
    layers = [tuple(map(int, p)) for p in LAYERS_ON_GPU.findall(own)]
    counts = {int(n) for n in re.findall(r'"n_gpu_layers": (-?\d+)', own)}
    if gpu and any(a < b for a, b in layers): return f"a GPU row, but only {layers[0][0]} of {layers[0][1]} layers ran on the GPU"
    if gpu and 0 in counts: return "a GPU row, but no layer ran on the GPU"
    return "" if said or parts or layers or counts else None


# ---------------------------------------------------------------- the numbers

def _log_speeds(run):
    """[(prompt speed, reply speed)] the engine printed itself, one per pass."""
    log = run.log.split("===ENGINE_OUTPUT===", 1)[-1]
    if run.runtime.startswith("litert-lm"):
        found = parsers.parse_litert_iterations(log) or [parsers.parse_litert(log)]
        return [(m.get("promptTokensPerSecond"), m.get("decodeTokensPerSecond")) for m in found]
    if parsers.is_llama_bench_record(run.record):
        out = {"prefill": set(), "decode": set()}
        for chunk in re.split(r"(?m)^===LAUNCH \d+/\d+ \w+===$", run.log):
            try: tests = parsers.parse_llama_bench_json(chunk)
            except (ValueError, AttributeError, TypeError): continue
            for t in tests: out[t["kind"]] |= {v for v in (t["avg_ts"], *(t.get("samples_ts") or [])) if v}
        return [(p, None) for p in out["prefill"]] + [(None, d) for d in out["decode"]]
    if run.engine == "llama.cpp":
        if run.conditions.get("countedPass"):       # a phone's launch of two replies: the server's log, the speeds of each
            found = [one["metrics"] for one in parsers.parse_llama_two_pass(run.log)[0]]
            return [(m.get("promptTokensPerSecond"), m.get("decodeTokensPerSecond")) for m in found]
        m = parsers.parse_llama_cli(log)
        return [(m.get("promptTokensPerSecond"), m.get("decodeTokensPerSecond"))]
    return []


def speed_log(run):
    """The record's speeds are the ones the engine printed."""
    if not run.log or run.platform != "android" or not run.engine: return None
    printed = _log_speeds(run)
    words, asked = [], False
    for name, own, seen in zip(("prompt", "reply"), run.speeds, zip(*printed) if printed else ((), ())):
        seen = [v for v in seen if v]
        if own is None or not seen: continue
        asked = True
        if not any(abs(own - v) <= SAME_SPEED * v + 0.01 for v in seen):
            words.append(f"{name} speed {own:g} in the record, {' / '.join(f'{v:g}' for v in seen[:3])} in the engine's log")
    return "; ".join(words) if words else "" if asked else None


# Elapsed less load and the interval between starts, over seconds at the reported speeds.
# Android logs through 2026-12-24: 334 long texts below 10 s reached 1.429, 578 longer ones 1.711.
ANDROID_SHORT = 1.43
ANDROID_ROOM = 1.72
ANDROID_ROUNDING = 0.052    # elapsed to tenths, load and the two starts to milliseconds


def android_pass_time(first, run):
    """(room for a close order, doubt) for the counted answer after checking both passes of the launch."""
    def start(r):
        try:
            t = datetime.datetime.fromisoformat(str(r.conditions.get("passStartedAt")).replace("Z", "+00:00"))
        except ValueError:
            return None
        return t if t.tzinfo else None

    began, counted = first and start(first), start(run)
    if not began or not counted:
        return None, "cannot check the second answer without a valid passStartedAt for both passes"
    for answer, name in ((first, "first"), (run, "second")):
        clock = () if answer is first else ("elapsedSeconds", "loadSeconds")
        for field in (*clock, "promptTokenCount", "promptTokensPerSecond", "generatedTokenCount", "decodeTokensPerSecond"):
            value = answer.number(field)
            if value is None or not math.isfinite(value) or value < 0 or value == 0 and field != "loadSeconds":
                return None, f"cannot check the {name} answer without a valid {field}"
    interval = (counted - began).total_seconds()
    rest = run.number("restBeforePassSeconds")
    if interval <= 0 or rest is not None and not 0 <= rest <= interval + ANDROID_ROUNDING:
        return None, "passStartedAt and restBeforePassSeconds leave no time for the first answer"
    asked = run.number("restBeforeSecondPassSeconds")
    if asked is None:
        asked = first.number("restBeforeSecondPassSeconds")
    if asked is None or not math.isfinite(asked) or asked < 0:
        return None, "cannot check the first answer without a valid restBeforeSecondPassSeconds"

    # Loading ends before the first start. Only the requested rest belongs inside the interval between starts.
    remaining = run.number("elapsedSeconds") - run.number("loadSeconds") - interval
    for answer, name, left, after in ((first, "first", interval - asked, "the requested rest"),
                                      (run, "second", remaining, "loading and the first pass with its rest")):
        prompt, reply = answer.speeds
        need = answer.number("promptTokenCount") / prompt + answer.number("generatedTokenCount") / reply
        room = ANDROID_SHORT if need < 10 and answer.record["task"].startswith("long-context-") else ANDROID_ROOM
        if left <= 0 or left + ANDROID_ROUNDING < need or left > need * room + ANDROID_ROUNDING:
            return None, (f"the reported speeds need {need:.2f} s for the {name} answer, but the launch clock leaves "
                          f"{left:.2f} s after {after}")
    return room, ""


def speed_time(run):
    """Tokens, speeds and clocks of one run fit each other."""
    prompt, reply = run.speeds
    tokens, made = run.number("promptTokenCount"), run.number("generatedTokenCount")
    for name in ("promptTokensPerSecond", "prefillTokensPerSecond", "decodeTokensPerSecond", "firstTokenLatencyMS"):
        if isinstance(run.metrics.get(name), str): return f"{name} is the text {run.metrics[name]!r}, no number: no reader counts this run"
    if any(v is not None and v <= 0 for v in (prompt, reply)): return f"a speed of {min(v for v in (prompt, reply) if v is not None):g} tokens a second"
    asked = False
    first = run.number("firstTokenLatencyMS")
    # an endurance run counts the prompts of all its turns together
    if first is not None and prompt and tokens and tokens >= LONG_PROMPT and not str(run.record.get("task")).startswith("endurance"):
        asked, need = True, tokens / prompt * 1000
        latest = need * FIRST_TOKEN[1]
        if run.ordered and reply:       # a first pass is in no number of theirs, and its first text may come late
            latest = math.inf if run.metrics.get("coldRun") else prompt_clock.latest_first_text(need / 1000, reply) * 1000
        if not need * FIRST_TOKEN[0] <= first <= latest:
            return f"the first token after {first:g} ms, but {tokens:g} prompt tokens at {prompt:g} a second take {need:.0f} ms"
    wall, slack = run.number("elapsedSeconds", "launchWallSeconds", "wallSeconds"), CLOCK_SLACK
    if wall is None: wall, slack = run.number("totalGenerationTimeSeconds"), RUN_SLACK
    if wall and reply and made:
        asked, need = True, made / reply + (tokens / prompt if tokens and prompt else 0)
        if need > wall * slack[0] + slack[1]:
            return f"{made:g} tokens at {reply:g} a second and the prompt take {need:.1f} s, but the whole run took {wall:.1f} s"
    used = bandwidth_utilization(reply, run.runtime, run.model.get("id") or "", (run.record.get("device") or {}).get("modelIdentifier") or "",
                                 run.platform, str(run.model.get("file") or ""), str(run.record.get("timestamp") or "")[:10],
                                 sha256=str(run.model.get("sha256") or "")) if reply else None
    if used:
        asked = True
        if used["pct"] > MEMORY_CEILING:
            return f"{reply:g} tokens a second would read {used['pct'] / 100:.1f} times what this device's memory can deliver"
    return "" if asked else None


def speed_clock(run):
    """Clock name, comparable seconds and limit. None if setup cannot be separated from the answer."""
    task = str(run.record.get("task") or "")
    # An endurance rate is a median across turns. Image and audio preprocessing have no token rate.
    if task.startswith(("endurance", "vl-", "asr-", "tts-")) or run.record.get("endurance"):
        return None
    stamp = str(run.metrics.get("harnessStamp") or run.record.get("harnessStamp") or "")
    generation = run.number("totalGenerationTimeSeconds")
    if generation is not None:
        # Before the engine cap the app counted a limited reply, then drained the stream to the context bound.
        drain = run.engine == "litert-lm" and (stamp == "2026-07-30-protocol-r4" or "+litert-cap-drain" in stamp)
        return "totalGenerationTimeSeconds", generation, DRAIN_TIMES if drain else RUN_TIMES
    wall = run.number("wallSeconds")
    if wall is not None:
        # The old LiteRT benchmark() built an engine on every pass, including warm passes.
        if run.engine != "litert-lm" or not task.startswith("native-benchmark-") or prompt_clock.ONE_ENGINE in stamp:
            return "wallSeconds", wall, RUN_TIMES
        name = "wallSeconds"
    elif (wall := run.number("launchWallSeconds")) is not None:
        name = "launchWallSeconds"
        if "+passes" in stamp:                 # executorch_mac.py repeats one process clock on every pass
            return None
        if stamp.startswith("mlx-lm-mac-"):     # mlxlm_mac.py starts the pass timer after loading
            return name, wall, RUN_TIMES
    elif (wall := run.number("elapsedSeconds")) is not None:
        name = "elapsedSeconds"
    else:
        return None
    load = run.number("loadTimeSeconds", "loadSeconds", "modelLoadSeconds")
    # Old benchmark() can count initialization twice. Subtracting it gives a lower bound at best.
    if load is not None and 0 <= load < wall:
        return name, wall - load, LAUNCH_TIMES
    return None


def too_long(runs, unasked=None):
    """Compare like clocks within a row. One slow pass need not condemn the other passes."""
    groups = collections.defaultdict(list)
    for run in runs:
        if run.platform not in ("mac", "ios"): continue
        prompt, reply = run.speeds
        tokens, made = run.number("promptTokenCount"), run.number("generatedTokenCount")
        clock = speed_clock(run)
        if not clock or not all(v and v > 0 for v in (prompt, reply, tokens, made, clock[1])):
            if unasked is not None and prompt and reply:
                unasked["speed-clock", run.platform, run.runtime] += 1
            continue
        name, wall, limit = clock
        groups[name, limit].append((wall, tokens / prompt + made / reply))
    if not groups: return None
    doubts = []
    for (name, limit), times in sorted(groups.items()):
        fixed = RUN_SECONDS if limit == RUN_TIMES else FIXED_SECONDS
        if statistics.median((wall - fixed) / need for wall, need in times) > limit:
            ratio = statistics.median(wall / need for wall, need in times)
            doubts.append(f"the runs took {ratio:.2f} times as long as their speeds imply ({name} median, limit {limit:g} plus {fixed:g} s)")
    return "; ".join(doubts)


def memory_size(run):
    """No run holds more memory than its device has (the most any stored run held: 51 %)."""
    has = (run.record.get("device") or {}).get("physicalMemoryMB")
    held = [(v, k) for k, v in run.metrics.items() if k.startswith("memory") and k.endswith("MB") and run.number(k) is not None]
    if not (has and held): return None
    most, name = max(held)
    return "" if most <= has else f"{name} is {most:g} MB, the device has {has:g} MB"


def prompt_whole(run):
    """An engine that prints no count of its prompt's tokens was busy long enough to have read the whole prompt."""
    prompt, reply = run.speeds
    wall = run.number("elapsedSeconds")
    if run.number("promptTokenCount") is not None or not (run.floor and run.floor >= LONG_PROMPT and prompt and reply and wall): return None
    need = run.floor / prompt + len(run.reply or "") / 6.5 / reply       # no engine made more than 6.03 letters a token
    return "" if need <= wall * CLOCK_SLACK[0] + CLOCK_SLACK[1] else (
        f"the prompt has at least {run.floor} tokens; at {prompt:g} a second they and the reply take {need:.1f} s, "
        f"but the whole run took {wall:.1f} s: the prompt was cut")


def kept_whole(run):
    """Whether the record's outputSample is the whole reply, by the checksum that the runner took of the whole one."""
    sample, whole = run.record.get("outputSample"), run.conditions.get("textOutputSHA256")
    return bool(sample and whole) and hashlib.sha256(sample.encode(errors="replace")).hexdigest() == whole


def may_end_here(text):
    """Whether a model can have ended its reply with these letters, where nobody says that it did. A list item, a heading and a table row
    go without a full stop, an emoji stands in its place, and other scripts than the Latin one often leave it out. What is left breaks
    off: a Latin sentence, an item whose list has full stops, a block of code or bold words that nobody closed, half a letter."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    last, sign = lines[-1], lines[-1][-1] > "\u024f"
    if last[-1] in HALF:
        return False
    if text.endswith(SENTENCE_END) or sign and not last[-1].isalpha():
        return True
    if text.count("```") % 2 or last.count("**") % 2:
        return False
    if kind := next((k for k in NO_STOP if k.match(last)), None):
        others = [line.rstrip("*_`\"'”’)」』）") for line in lines[:-1] if kind.match(line)]
        return not SENTENCE_INSIDE.search(kind.sub("", last, count=1)) and not any(line.endswith(LINE_END) for line in others)
    return sign


def _of_an_app(run):
    return run.platform in ("mac", "ios") and str(run.record.get("task")).startswith(("short-chat", "long-context-"))


def _budget(run):
    return run.number("outputTokenBudget") or (run.record.get("parameters") or {}).get("maxTokens")


def reply_counted(run):
    """The stored reply has the letters that its token count needs. Where the count is wrong, the decode speed is wrong with it."""
    text, made, budget, app = (run.reply or "").strip(), run.number("generatedTokenCount"), _budget(run), _of_an_app(run)
    if app and run.reply is None: return "no reply is stored: nobody can read what this speed wrote"
    if not text or app and not made: return None     # an empty reply: the text screen reads that
    # most runners cut an outputSample at 200 letters
    if not app and run.record.get("outputSample") is not None and not kept_whole(run): return None
    # a launch that ignored its budget (litert_lm_main) counted its hidden thinking too, which is not in the reply: gen-budget reads that
    if not app and (not budget or made and made > budget): return None
    need = (made or 0) * (LETTERS_A_TOKEN if sum(c < "\u0250" for c in text) > 0.9 * len(text) else 0.5)
    return "" if len(text) >= (min(SAMPLE, need) if app else need) else f"{made:g} tokens counted, but the reply has {len(text)} letters"


def reply_ended(run):
    """The reply stopped at its budget or at an end of its own. That says nothing about its speed."""
    counted = reply_counted(run)
    if counted != "" or _of_an_app(run): return None if counted is None else ""     # those runners keep a reply's first letters
    text, made, budget = run.reply.strip(), run.number("generatedTokenCount"), _budget(run)
    short = made < budget if made else len(text) < budget * 2
    says = run.metrics.get("stopReason") if run.runtime.startswith(SAYS_WHY) else None
    # an engine that names a limit is believed as well: then only a sentence that is through speaks for the reply
    if short and says != "stop" and not (text.endswith(SENTENCE_END) if says else may_end_here(text)):
        return f"the reply stops in the middle ({text[-30:]!r}) after {f'{made:g} tokens' if made else f'{len(text)} letters'} of {budget:g} tokens allowed"
    return ""


def reply_whole(run):
    """Both questions about one reply."""
    return reply_counted(run) or reply_ended(run)


def _tool(run):
    """The program a launch started: one release's builds have several (litert_lm_main, litert_lm_advanced_main)."""
    started = re.search(r"(?:^|/| )(litert_lm_\w+|llama-[a-z]+)(?= |$)", str(run.conditions.get("engineCommand") or ""))
    if started: return started.group(1).replace("-", "_")
    if run.runtime.startswith("executorch"):     # its program goes by the model's family, and native benchmarks have one of their own
        return f"{run.file[1] or run.model.get('id')} {str(run.record.get('task')).startswith('native-')}"
    names = {k.removesuffix("_sha256") for e in ("litert-lm", "llama.cpp") for entry in _json("android/engine-pins.json")[e].values()
             if isinstance(entry, dict) for k, v in entry.items() if v == run.record.get("engineArtifact")}
    return min(names, default=run.record.get("task") or "")


QUESTIONS = (("file-unknown", file_known), ("file-name", file_name), ("file-label", file_label),
             ("engine-file", engine_file), ("engine-log", engine_log), ("engine-place", engine_place),
             ("speed-log", speed_log), ("speed-time", speed_time), ("memory-size", memory_size), ("prompt-cut", prompt_whole),
             ("reply-count", reply_counted), ("reply-cut", reply_ended))
RULES = tuple(name for name, _ in QUESTIONS) + ("speed-clock", "two-clocks", "changed-midway")


def two_clocks(runs):
    """The engine's clock and the runner's own give one cell the same speeds -> [words]. Read over the later passes together:
    a single pass strays further. The runner counts the texts of a reply, and a round with a helper model hands all its tokens
    over in one text."""
    def runners(r, name):
        clock, helper = r.number(name + "WallClock"), r.conditions.get("drafter")
        texts, tokens = r.number("streamedChunkCount"), r.number("generatedTokenCount")
        if name == "decodeTokensPerSecond" and clock and isinstance(helper, dict) and helper.get("guessedTokens") and tokens and texts and texts > 1:
            return clock * (tokens - 1) / (texts - 1)
        return clock

    out = []
    for what, name, least in (("prompt", "promptTokensPerSecond", LONG_PROMPT), ("reply", "decodeTokensPerSecond", 0)):
        both = [(own, clock) for r in runs if r.metrics.get("coldRun") is False and (r.number("promptTokenCount") or 0) >= least
                and (own := r.number(name)) and (clock := runners(r, name))
                and not (what == "prompt" and r.ordered)
                and not (what == "prompt" and run_flags.PROMPT_CLOCK_EARLY in run_flags.flags_of(r.record))]
        if both and not TWO_CLOCKS[0] <= (ratio := statistics.median(a / b for a, b in both)) <= TWO_CLOCKS[1]:
            own, clock = (statistics.median(x) for x in zip(*both))
            out.append(f"{what} speed {own:g} by the engine's clock, {clock:g} by the runner's ({ratio:.2f} times)")
    return out


def _midway(runs):
    """(may it be, words, runs) for every row of a session that ran more than one engine file or more than one model file. The launches are read
    in their order.

    It may be on a row that the session's list runs in two forms (forms=), when the two take turns: one swap for good is a change. The two
    forms may differ in the engine or in the model file, not in both: then the session cannot say which of them made a difference."""
    def engine(r): return str(r.record.get("engineArtifact") or "")
    def build(r): return r.stamp, str(r.conditions.get("engineBuild") or "")
    def file(r): return str(r.model.get("sha256") or r.record.get("modelRevision") or "")
    for what, value, row in (("engine", engine, lambda r: (r.runtime, *build(r), _tool(r))),
                             ("model file", file, lambda r: (r.runtime, r.model.get("id"), r.file[1], r.model.get("quantization")))):
        rows = collections.defaultdict(list)
        for r in runs:
            if value(r): rows[row(r) + ((r.model.get("id"), r.record.get("task"), r.beside) if r.beside else ())].append(r)
        for key, rs in rows.items():
            rs.sort(key=lambda r: str(r.record.get("timestamp") or ""))
            turns = [r for i, r in enumerate(rs) if not i or value(r) != value(rs[i - 1])]
            steps = ", then ".join(f"{value(r)[-64:][:12]} from {str(r.record.get('timestamp'))[:19]}" for r in turns[:3])
            name = " ".join(str(k) for k in key[:2] if k)
            if rs[0].beside and len(turns) > 2 and len({value(r) for r in rs}) == 2:
                yield True, f"{name}: two {what}s take turns, as forms={rs[0].beside} in the session's list says ({steps})", rs
            elif len(turns) > 1:
                yield False, (f"{name}: the {what} changed in the middle of the session ({steps}): "
                              f"these launches are no repeats of one number; retake the row"), rs
    forms = collections.defaultdict(list)
    for r in runs:
        if r.beside: forms[r.model.get("id"), r.record.get("task"), r.beside].append(r)
    for (model, task, word), rs in forms.items():
        files = collections.defaultdict(set)
        for r in rs:
            if file(r): files[r.file[1]].add(file(r))
        both = [name for name, some in files.items() if len(some) > 1]
        if both and len({(engine(r), *build(r)) for r in rs}) > 1:
            yield False, (f"{model} {task}: the two forms (forms={word}) differ in the engine and in the bytes of {both[0] or 'the model file'}: "
                          f"nobody can say which of them made a difference; retake the row with one file"), rs


def changed_midway(runs):
    """One row of a session runs one engine file and one model file, or two in turns where its list says so -> [words]."""
    return [words for words, _ in turns_midway(runs)]


def turns_midway(runs):
    """changed_midway() with the runs of the row beside each: [(words, [Run])]."""
    return [(words, rs) for may, words, rs in _midway(runs) if not may]


def forms_in_turns(runs):
    """What the two forms of a row are, by the records -> [words], for a person to hold against the list."""
    return [words for may, words, _ in _midway(runs) if may]


def doubts(cells):
    """{cell: [Run]} of one sitting -> ([(rule, words, the runs of the row it is about)], {(rule, platform, runtime): runs it could not be asked of})."""
    found, unasked = [], collections.Counter()
    for cell, runs in cells.items():
        for rule, ask in QUESTIONS:
            words = collections.Counter()
            for run in runs:
                said = ask(run)
                if said is None: unasked[rule, run.platform, run.runtime] += 1
                elif said: words[said] += 1
            for text, n in list(words.items())[:1]:
                found.append((rule, f"{cell}: {sum(words.values())} of {len(runs)} runs: {text}", runs))
        if text := too_long(runs, unasked):
            found.append(("speed-clock", f"{cell}: {text}", runs))
        found += [("two-clocks", f"{cell}: {text}", runs) for text in two_clocks(runs)]
    return found + [("changed-midway", text, rs) for text, rs in turns_midway([r for runs in cells.values() for r in runs])], unasked

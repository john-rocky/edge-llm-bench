"""Were two numbers of ONE runtime measured in the same way? The one place that says so. Whoever holds a runtime against its own past
asks here before it says faster, slower, more or less: over time or over versions, on a page, in a text, in an alarm or in a check.
For two different runtimes it is render_leaderboard.unlike.

What a maker changed is no part of the way: a new version, and the files of a new release, stay visible as the change they are. How
we built a version is one: the same version built anew is no change of the runtime, and a step to another version that was also built
in another way is not the release's alone. Nor is a step between launches that compiled their programs for the phone's GPU and
launches that took them from the cache. Nor is one across an update of the device's own system, after which one and the same program can run
at another speed. Such a step shows its numbers with the reason beside them, and nobody calls it (step_note). It is called again
where the older version has run on the new system too, which somebody has to start.
Memory on a phone's GPU is not even held against each other where one side is known to have compiled those programs and the other not
(memory_apart). Where nobody recorded it, two versions in one session are compared, and a step from one session to another is shown without a call.
What the bench chose is: which pass of a launch counts and what ran before it, the rest before it, the threads, the cores, the options
it passes, which of a release's files and which of its programs it takes, the room for tokens, the text and how long the reply to it
went on, and the program that keeps the time (the harness stamp).

  p = regression_watch.point_of(rows)   # a point from its summary rows; p["way"] = same_way.way(rows, arm_row(rows))
  same_way.changes(old, new, metric)    # two points -> [what changed, in plain words]; [] = the same way, as far as the records say
  same_way.apart(old, new, metric)      # whether they may not be compared: another way, or replies of another kind
  same_way.same_system(old, new)        # "yes", "no" or "not recorded": did both run under one system of the device? Only "yes" is called
  same_way.sentence(day, changes)       # what a reader is told at the break
  same_way.may_compare(doc, ...)        # the same answer for a pair of runs from results/summary/own-past.json, without the records

A part that one side did not record is no difference, for nobody knows it; an option that a side does not name ran at the
engine's own default (DEFAULTS). A part that moves some metrics only is asked for those only (ONLY).
"""
import collections
import datetime
import functools
import json
import os
import re

import cpu_weights

METRICS = ("decode_tps", "prefill_tps", "mem_peak_mb", "ttft_ms")
MEMORY = "mem"      # the start of a metric's name: the memory is that of the whole run, whichever pass counts for the speeds
# what a run had whose record names no such option
DEFAULTS = {"CPU weight cache": "off", "batch": "2048", "ubatch": "512", "flash": "auto", "poll": "0", "drafting": "off", "rest": "0", "cache type": "f16", "ynnpack": "default", "cooling": "none",
            "on-chip attention": "off", "qos": "off", "app": "Release"}
ONLY = {"cooling": ("decode_tps", "prefill_tps", "ttft_ms"), "weight cache": ("mem_peak_mb",), "first token": ("ttft_ms",), "reply": ("decode_tps",)}
KEPT = ("program", "cores", "picked", "threads", "room")      # parts that stay as they are from one session to the next until the bench changes them (fill_in)
LONGER = 2          # times: the speed of a much longer reply is the mean over a fuller cache
# from here on the Mac's runner deleted LiteRT-LM's weight cache for the GPU after each launch, until it began to write metrics.firstEver;
# before, a launch found what the one before it had left
CACHE_DELETED = "2026-12-19T10:22:03Z"
# the parts in the order in which a reader hears of them, and how the sentence about each begins; any other option comes last
BEGINS = {"state": "what counts is ", "rest": "", "cooling": "", "file": "", "program": "run by ", "cores": "on ", "picked": "on ", "threads": "", "ubatch": "the prompt goes in steps of ",
          "batch": "up to ", "flash": "flash attention: ", "cache type": "the cache holds ", "poll": "asking the NPU without a pause: ",
          "drafting": "speculative decoding: ", "on-chip attention": "attention in the GPU's on-chip memory (GGML_OPENCL_FA_GMEM): ",
          "ynnpack": "YNNPACK: ", "room": "room for ", "thinking": "the model is asked ",
          "prompt": "a prompt of ", "reply": "a reply of ",
          "qos": "", "app": "our app is a ", "weight cache": "each launch ", "first token": "the first token is timed as "}

FILES = {"": "the release's plain file", "snapdragon": "the release's file for Snapdragon phones", "win-cpu-x64": "the release's CPU file",
         "win-vulkan-x64": "the release's Vulkan file", "win-cuda-x64": "the release's CUDA file"}
STATES = {"first pass": "the first pass of a new program", "after a start-up run": "the first pass of a new program, after a short warm-up of its own",
          "after a full pass": "a pass after a full one in the same program", "new engine in a used process": "a pass on a newly loaded model"}
# how the GPU library of an Android build of LiteRT-LM comes in (conditions.gpuAccelerator, read off the engine's own log line). The
# release's source links it in; our weekly builds load the one that Google ships by itself, which is much faster at prompts
SHIPPED, LINKED = "prebuilt-dynamic", "static-source"
LIBRARY = {SHIPPED: "loads the separately shipped GPU library", LINKED: "has its GPU library compiled in"}
# whether the launches that count compiled their programs for the phone's GPU: that alone can move the reply speed
PROGRAMS = {"compiled": "each launch compiled its programs for the GPU", "cache": "each launch took its programs for the GPU from the cache",
            "partly": "each launch compiled some of its programs for the GPU and took the others from the cache"}
NOT_ON_RECORD = "it is not on record"
# A prompt of fewer than 128 tokens (prompt_clock.FEWEST_TOKENS) is read in so short a time that noise can hide a real loss. So its
# speed and the time to the first token are shown, and no change of them is called.
OF_THE_PROMPT = ("prefill_tps", "ttft_ms")
NOTED = ("system", "gpu library", "build", "gpu programs", "short prompt")      # the parts that step_note judges
SYSTEMS = {"android": "Android", "ios": "iOS", "mac": "macOS", "windows": "Windows", "linux": "Linux"}
WHOSE = {"macOS": "the Mac", "Windows": "the PC", "Linux": "the computer"}       # else a phone
WAITS = ("system", "system unknown")       # kinds of step_note that end by themselves: when the older version has run beside the new one
NO_CHANGE = ("short prompt",)      # kinds of step_note that name no change between the two sides
UPDATED = re.compile(r"the (phone|Mac|PC|computer)'s system was updated in between|another phone of this kind ran")
# parts of the harness stamp: the parts of the way that tell the same, and what the others mean
TOLD = {"CPU weight cache": ("cpu-weight-cache",), "state": ("two-pass", "three-pass", "four-pass", "five-pass", "litert-one-engine"), "threads": ("threads-",), "room": ("chat-ctx-",)}
STAMPS = (("text-prompt", "LiteRT-LM reads a text instead of filling the prompt with one token"),
          ("mlx-default-step", "MLX reads the prompt in steps of its package's own size"), ("mlx-step-", "MLX reads the prompt in steps of a size of our own"),
          ("mlx-chunk-", "MLX reads the prompt in chunks of another size"), ("mlx-text-class", "MLX loads the model with its class for text"),
          ("mlx-sdpa", "MLX runs with another attention kernel"), ("litert-file-sampler", "LiteRT-LM picks the next token the way the model file says"),
          ("litert-top1", "LiteRT-LM always takes the most likely token"), ("litert-cap-engine", "the engine stops by itself after the set number of tokens; before, our app stopped it"),
          ("chat-ctx-", "a short chat has the room for tokens of the other tasks"),
          ("llama-swa-window", "llama.cpp's cache is as long as the model's sliding window, no longer as long as the context"),
          ("llama-clear-cells", "our program no longer fills llama.cpp's whole cache with zeros before each prompt, which was inside the time to the "
                                "first token"), ("llama-bench-d", "the reply is timed after the prompt"),
          ("prompt-clock-early", "the app stopped llama.cpp's prompt clock too early"),
          ("threads-", "the number of threads is another one"), ("ddp-route", "it runs on a phone in a device lab"),
          ("litert-one-engine", "all passes of a launch use one loaded model"),
          *((f"{word}-pass", f"each launch does the task {word} times") for word in ("two", "three", "four", "five")))
SILENT_STAMPS = {"mlx-step-1024", "onchip-attention", cpu_weights.LEGACY_STAMP}      # already the default or in run_settings


# ---------------------------------------------------------------- what a record says

def settings_of(record, picks=False):
    """The summary's run_settings of one raw record, what the bench set for the engine: "program=llama-bench; threads=4; ubatch=512".
    The cores of a phone stand in a column of their own (cpu_mask). picks: this engine binds itself to cores, whatever mask the bench starts
    it with (LiteRT-LM on Google's chips): "picked=2-5/f0" are the cores it was seen on and that mask; left out where nobody looked."""
    c = record.get("conditions") if isinstance(record.get("conditions"), dict) else {}
    mask = str(c.get("cpuAffinity") or "").split()
    launches = c.get("launches") if isinstance(c.get("launches"), list) else []
    commands = [str(x.get("engineCommand") or "") for x in (c, *launches) if isinstance(x, dict)]

    def option(*names):
        found = re.search(rf"(?:^|\s)(?:{'|'.join(names)})[= ](\S+)", " ".join(commands))
        return found[1] if found else None
    guessing = option("--speculative_decoding", "--spec-type")
    asked = (c.get("thinking") if isinstance(c.get("thinking"), bool)
             else "default" if c.get("thinking") == "template-default" or "template default" in str(c.get("chatMode")) else None)
    built = pinned(record.get("engineArtifact"))
    android_gpu = str(record.get("runtime")).startswith("litert-lm-gpu") and "ndroid" in str((record.get("device") or {}).get("systemName"))
    found = {
        # which program it was, the file says for certain; many older records keep no command
        "program": built[1] or c.get("program") or next(filter(None, map(program, commands)), None),
        "gpu library": (c.get("gpuAccelerator") if c.get("gpuAccelerator") in LIBRARY else "unknown") if android_gpu else None,
        "threads": first(c.get("intraOpThreads") if c.get("threadsChosenBy") == "model" else None,
                         c.get("threads"), c.get("cpuThreads"), option("-t", "--threads", "--num_cpu_threads", "--cpu_threads", "--num_threads")),
        "batch": option("-b", "--batch-size"), "ubatch": first(c.get("ubatch"), option("-ub", "--ubatch-size")),
        "flash": first(c.get("flashAttn"), option("-fa", "--flash-attn")), "cache type": option("-ctk", "--cache-type-k"),
        "poll": first(c.get("hexagonOpPoll")), "drafting": {"none": "off", "false": "off"}.get(guessing, guessing),
        "ynnpack": first(c.get("ynnpackRequested")),
        # the programs of llama.cpp's OpenCL backend that the switch adds, as the engine built them; no field without the switch, and
        # an empty one ran without them all the same
        "on-chip attention": "on" if c.get("openclFaGmem") else None,
        "picked": f"{c['cpusAllowedList']}/{'none' if mask[0] == 'none' else mask[-1]}" if picks and mask and c.get("cpusAllowedList") else None,
        "sampler": (c.get("sampler") or c.get("nativeSampler")) if str(record.get("runtime")).startswith("litert-lm")
                   or str(c.get("sampler")).startswith("model file") else None,
        "thinking": {True: "on", False: "off"}.get(asked, asked),
        "gpu programs": c["gpuPrograms"].get("state") if isinstance(c.get("gpuPrograms"), dict) else None,
        "qos": ("on" if c["engineQos"].get("state") == "high" else "off") if isinstance(c.get("engineQos"), dict) else None,
        "app": (record.get("device") or {}).get("buildConfiguration") if (record.get("device") or {}).get("buildConfiguration") == "Debug" else None,
        "rest": first(*(c.get(k) for k in ("restBeforeSecondPassSeconds", "restBeforeSeconds", "pauseBetweenRunsSeconds")))}
    if state := cpu_weights.recorded(record):
        found["CPU weight cache"] = state
    return "; ".join(f"{name}={value}" for name, value in found.items() if value)


def program(command):
    """The name of the program that a command starts: "LD_LIBRARY_PATH=x taskset f0 ./llama-bench -m y" -> "llama-bench"."""
    for word in re.sub(r"\bcd \S+ *(&&|;)", " ", command).replace("'", " ").replace('"', " ").split():
        if not re.match(r"[A-Za-z_]+=|(sh|bash|env|exec|nice|taskset|-c|[0-9a-f]+)$", word):
            name = re.split(r"[/\\]", word)[-1].removesuffix(".exe")
            return {"llama_two_pass.sh": "llama-server"}.get(name, name if re.fullmatch(r"[\w.-]+", name) else "")
    return ""


def first(*values):
    """The first of these values that is there, without what a record explains behind it: "512 (llama-bench default)" -> "512",
    "engine default" -> "default"."""
    value = next((v for v in values if v not in (None, "") and not isinstance(v, (dict, list))), None)
    if value is None:
        return None
    return f"{value:g}" if isinstance(value, float) else "default" if str(value) == "engine default" else re.split(r"[ ,(]", str(value).strip())[0]


@functools.lru_cache(maxsize=None)
def _pins():
    """{sha256 of a LiteRT-LM program of ours for Android: (the build it belongs to, the program)}, from android/engine-pins.json."""
    try:
        with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "android", "engine-pins.json"), encoding="utf-8") as fh:
            builds = json.load(fh)["litert-lm"]
    except (OSError, KeyError, ValueError):
        return {}
    return {sha: (build, name.removesuffix("_sha256")) for build, pin in builds.items() if isinstance(pin, dict)
            for name, sha in pin.items() if name.endswith("_main_sha256") and isinstance(sha, str)}


def pinned(artifact):
    """(which of our builds, which program) of a file that ran, as its sha256 says; (None, None) for a file that is not in the pins."""
    return _pins().get(artifact or "", (None, None))


# ---------------------------------------------------------------- the way of one number

def release_file(version):
    """Which of a release's files a version names: "" for v0.21.0 and b13368, "snapdragon" for b13368-snapdragon, None for a build
    that is no release."""
    found = re.fullmatch(r"v?\d+(?:\.\d+)+(?:-([a-z].*))?|b\d+(?:-(.+))?", version or "")
    return re.sub(r"-?\d+(\.\d+)+", "", found[1] or found[2] or "") if found else None


def together(values):
    """The values of a part in one session as one: "" where nobody recorded it, and two of them are like no single one."""
    return " and ".join(sorted({str(v) for v in values if v}))


def short_prompt(task, tokens):
    """The length of a prompt that is too short for its speed to be judged (OF_THE_PROMPT), in words, else "". Where no record says how many
    tokens it had the task does."""
    from prompt_clock import FEWEST_TOKENS
    match = re.search(r"-(\d+)x\d+$", task or "")
    few = tokens < FEWEST_TOKENS if tokens else task == "short-chat" or bool(match) and int(match[1]) < FEWEST_TOKENS
    return "" if not few else f"{tokens:,.0f} tokens" if tokens else "some 20 tokens"


def too_short(few, metric="prefill_tps"):
    return f"a prompt of {few} is too short to judge {'its speed' if metric == 'prefill_tps' else 'the time to its first token'}; the 1K text decides"


def way(rows, a):
    """{part: value} of one number, from its summary rows and from what arm_row made of them. A part that nobody recorded is left out."""
    from bench_common import launch_rows, without_short_launches
    from render_leaderboard import UNSAID, _prepared_cpu_weights, context_words, headline_state
    from stored_reply import task_budgets
    plat, task = rows[0].get("platform") or "", rows[0].get("task") or ""
    counted = launch_rows(without_short_launches([r for r in rows if not _prepared_cpu_weights(r)] or rows))
    files = {release_file(r.get("engine_version")) for r in counted}
    room = context_words(plat, task, (rows[0].get("runtime") or "", a))     # an engine that takes what the work needs has none
    out = {"state": headline_state(plat, task, a), "file": together(FILES.get(f, f) for f in files) if None not in files else "",
           "room": room.removeprefix("context of ") if room.startswith(("context of ", "more than one")) else "", "prompt": a.get("prompt_tokens"),
           "first token": together([a.get("first_token_clock"), *(r.get("ttft_how") for r in counted)])}
    if a.get("package"):
        out["Windows package"] = True
    if a.get("cooled"):
        out["cooling"] = "waited"
    if a.get("gen_tokens"):
        limit = task_budgets().get(task)
        out["reply"] = (a["gen_tokens"], bool(limit) and any(int(float(r.get("gen_tokens") or 0)) > limit for r in counted))
    if plat == "mac" and rows[0].get("runtime") in ("litert-lm", "litert-lm-metal"):
        # a launch that is marked as one that built the cache is in no number where another one is there (arm_row)
        built = [r.get("first_ever") == "True" or not r.get("first_ever") and (r.get("timestamp") or "") >= CACHE_DELETED for r in counted]
        built = [b for b, r in zip(built, counted) if r.get("first_ever") != "True"] or built
        out["weight cache"] = "anew" if any(built) else "in place"
    named = [dict(part.split("=", 1) for part in (r.get("run_settings") or "").split("; ") if "=" in part) for r in counted]
    for settings, row in zip(named, counted):
        if state := cpu_weights.state_of_row(row):
            settings["CPU weight cache"] = state
    for name in {k for one in named for k in one}:
        out[name] = together(one.get(name) or DEFAULTS.get(name) for one in named)
    ran = [r for r in counted if str(r.get("first_ever")) != "True"] or counted
    if plat == "android" and (rows[0].get("runtime") or "").startswith("litert-lm-gpu"):
        out["gpu programs"] = together(r.get("gpu_programs") or (re.findall(r"gpu programs=(\w+)", r.get("run_settings") or "") or ["unknown"])[0] for r in ran)
    out["build"] = together(pinned(r.get("engine_artifact"))[0] or r.get("engine_artifact") for r in counted)
    out["system"] = system_of(counted)
    if not any(map(picks_cores, counted)):
        out["cores"] = together(ran_on(r["cpu_mask"]) for r in counted if r.get("cpu_mask") not in (None, "", UNSAID))
    out["short prompt"] = short_prompt(task, a.get("prompt_tokens"))
    return {name: value for name, value in out.items() if value}


def fill_in(points):
    """The points of one cell, in time order. What one of them did not record of its settings is what the next later one that did has:
    a session from before the records held the program's name ran the program of the first session that names it. Without this a
    comparison that goes back over a change would take such a session for one that ran like today's."""
    known = collections.defaultdict(dict)
    for p in reversed(points):
        way = p.get("way") or {}
        package = bool(way.get("Windows package"))
        p["way"] = {**known[package], **way}
        known[package] = {part: p["way"][part] for part in KEPT if part in p["way"]}
    return points


# ---------------------------------------------------------------- the device's own system

def system_of(rows):
    """The systems that the device ran in these summary rows, each as (name, version, which one of that version, Android's build): the third is
    the security patch of an Android version, the build of an iOS, a macOS or a Linux kernel, the last number of a Windows; "" for what a
    record does not say.
    An iPhone's record says "27.2", the name of all of its betas too; its session's file names the build (os_build). A device lab has its iPhones
    under the released version, which is in the phone's name there, so the version of such a record is enough. An update of an Android can
    keep the patch, and its build is on record since 24 December 2026 only: it tells two systems apart where both sides name it."""
    out = {}
    for r in rows:
        name, version = SYSTEMS.get(r.get("platform"), r.get("platform") or ""), r.get("os_version") or ""
        if name == "Windows":
            found = re.search(r"(\d+\.\d+\.\d+)(?:\.(\d+))?$", version)
        elif name == "Linux":
            found = re.fullmatch(r"(\d\S*)()", version)      # the kernel, "6.8.0-155-generic"
        else:
            found = re.search(r"(\d[\d.]*)(?: \((?:Build )?(\w+)\))?$", version)
        version, which = (found[1], found[2] or "") if found else ("", "")
        lab = " (DDP " in (r.get("device") or "")
        which = r.get("security_patch") or "" if name == "Android" else which or r.get("os_build") or ("released" if lab and version and name == "iOS" else "")
        build = r.get("os_build") or "" if name == "Android" else ""
        out.setdefault((name + " in a lab" * lab, version, which), set()).add(build)
    return tuple(sorted((*system, build) for system, builds in out.items() for build in (builds - {""} or {""})))


# What Apple calls a build of a system that was not released yet: its list of releases, https://developer.apple.com/news/releases/ (5 October 2026).
BETAS = {"24B5099f": "beta 3"}


def beta(build):
    """" beta 3", or " beta" for a build whose number of Apple's is not in BETAS: the letter at the end of such a build is a small one. "" for every other build."""
    return f" {BETAS.get(build, 'beta')}" if re.fullmatch(r"\d\d[A-Z]\d+[a-z]", build or "") else ""


def _systems(side):
    """system_of a point, of one summary row or of several, and the session it is of."""
    if isinstance(side, dict) and "way" in side:
        return tuple(map(tuple, (side["way"] or {}).get("system") or ())), side.get("sitting") or side.get("campaign")
    rows = [side] if isinstance(side, dict) else list(side)
    sessions = {r.get("campaign") for r in rows}
    return system_of(rows), sessions.pop() if len(sessions) == 1 else None


def same_system(old, new):
    """Did two sides of one runtime on one device run under one system of that device: "yes", "no" or "not recorded"? A side is a point, or
    its summary rows, or one of them. Two sides of one session always did. Only "yes" lets anybody say faster, slower, more or less."""
    (a, session), (b, other) = _systems(old), _systems(new)
    if session and session == other:
        return "yes"
    if len(a) != 1 or len(b) != 1:      # nothing on record, or two systems in one session
        return "no" if a and b and not {x[:3] for x in a} & {x[:3] for x in b} else "not recorded"
    if any(x and y and x != y for x, y in zip(a[0], b[0])):
        return "no"
    return "yes" if all(a[0][:3]) and all(b[0][:3]) else "not recorded"


def system_words(old, new):
    """What a reader is told where same_system does not say "yes", else ""."""
    answer, (a, _), (b, _) = same_system(old, new), _systems(old), _systems(new)
    if answer == "yes":
        return ""
    name = next((one[0] for one in (*b, *a) if one[0]), "").removesuffix(" in a lab")
    whose = WHOSE.get(name, "the phone")
    if answer == "not recorded":
        return f"{NOT_ON_RECORD} whether {whose} had the same system both times"
    patches = len(a) == len(b) == 1 and a[0][1] == b[0][1]
    builds = patches and a[0][2] == b[0][2]
    was, now = (" and ".join(build if builds else which if patches else f"{name} {version.removeprefix('10.0.') if name == 'Windows' else version}{beta(which)}"
                             for _, version, which, build in side) for side in (a, b))
    which = f"{name} {a[0][1].removeprefix('10.0.')}, build " if patches and (builds or name != "Android") else ""
    if any(one[0].endswith(" in a lab") for one in (*a, *b)):
        return f"another phone of this kind ran, with another system ({which}{now}; before, {was})"
    return f"{whose}'s system was updated in between ({which}{was} to {now})"


# ---------------------------------------------------------------- two numbers of one runtime

def different_programs(old, new):
    return bool((old.get("way") or {}).get("Windows package")) != bool((new.get("way") or {}).get("Windows package"))


def changes(old, new, metric="decode_tps", but=()):
    """How two points of one runtime were measured differently, in plain words; [] = nothing on record. A point has its "way", and
    beside it "prompt" (the version of the text), "harness" (the stamp) and "regime". but: parts that the caller judges itself."""
    if different_programs(old, new):
        return ["one set of runs used Google's package for Windows and the other used our own build"]
    one, other, found = old.get("way") or {}, new.get("way") or {}, {}
    for name in sorted({*one, *other} - {*but, *NOTED}, key=lambda n: (list(BEGINS).index(n) if n in BEGINS else len(BEGINS), n)):
        a, b = one.get(name, DEFAULTS.get(name)), other.get(name, DEFAULTS.get(name))
        if metric in ONLY.get(name, (metric,)) and not (name in ("state", "rest", "thinking") and metric.startswith(MEMORY)) and (
                differ(name, a, b) if name != "thinking" else thinks_unlike(a, b, one.get("prompt"), other.get("prompt"))):
            if name == "CPU weight cache":
                found[name] = ("LiteRT-LM now loads its CPU weight cache and the launch that wrote it does not count"
                               if b == "loaded" else "LiteRT-LM no longer loads its CPU weight cache")
                continue
            found[name] = f"{BEGINS.get(name, name + ': ')}{words(name, b)}; before, {words(name, a)}"
    out = list(found.values())
    if "state" not in found and not metric.startswith(MEMORY) and old.get("regime") != new.get("regime"):
        out.insert(0, "another pass of a launch counts")
    if (old.get("prompt") or "") != (new.get("prompt") or ""):
        out.append("the text of the task is another one")
    # some launches did the task twice and counted the second pass before the stamp said so: there its word is no news
    known = [side.get("state") == "after a full pass" and not re.search(r"(three|four|five)-pass", p.get("harness") or "") for side, p in ((one, old), (other, new))]
    silent = {"two-pass"} if all(known) else set()
    if metric not in ("prefill_tps", "ttft_ms"):        # run_flags.py: such a run counts, only its prompt speed does not
        silent.add("prompt-clock-early")
    step = step_note(old, new, metric) if not {*NOTED} & {*but} else None
    if metric.startswith(MEMORY) and (why := memory_apart(old, new)):
        out.append(why)
    return out + stamp_words(old.get("harness"), new.get("harness"), found, silent) + ([step["said"]] if step and step["kind"] not in NO_CHANGE else [])


def thinks_unlike(a, b, prompt, before):
    """Asked to think, asked not to, or left to the template of its file: another question where the prompt is another one by it."""
    return ("on" in (a, b) or None not in (a, b)) and a != b and prompt != before


def one_sitting(old, new):
    return bool(old.get("sitting")) and old["sitting"] == new.get("sitting")


def memory_apart(old, new):
    """Why the memory of two points on a phone's GPU is not compared, or "": where the launches that count are known to have done unlike things
    with their programs for the GPU. Where nobody recorded it, see programs_unknown."""
    a, b = ((p.get("way") or {}).get("gpu programs") for p in (old, new))
    if not (a or b) or a == b and (a in PROGRAMS or one_sitting(old, new)) or "unknown" in f"{a or 'unknown'} {b or 'unknown'}":
        return ""
    if a in PROGRAMS and b in PROGRAMS:
        return f"{PROGRAMS[b]}; before, {PROGRAMS[a]}"
    mixed = dict.fromkeys(p.get("engine") or "one side" for p, x in ((old, a), (new, b)) if x not in PROGRAMS)
    return f"the launches of {' and '.join(mixed)} were not alike: some compiled their programs for the GPU, some took them from the cache"


def programs_unknown(old, new):
    """What keeps a step of the memory on a phone's GPU from being called where the records do not say whether the launches compiled their
    programs for the GPU, or "". In one session the runner did the same for both versions, so there the step is theirs."""
    states = [(p.get("way") or {}).get("gpu programs") for p in (old, new)]
    lost = dict.fromkeys(p.get("engine") or "one side" for p, state in zip((old, new), states) if "unknown" in (state or "unknown"))
    if not any(states) or not lost or one_sitting(old, new):
        return ""
    return f"{NOT_ON_RECORD} whether the launches of {' and '.join(lost)} compiled their programs for the GPU or took them from the cache"


def step_note(old, new, metric="decode_tps"):
    """What keeps the step between two points from being called, though both numbers are shown: {"kind", "said"}, else None. kind:
    "short prompt" = the speed of a prompt of fewer than 128 tokens, whatever else sets the two apart;
    "ours" = one version, built by us in two ways: never a change of the runtime; "both" = another version and another kind of build at
    once: not the release's alone; "unknown" = the record of one side does not say how its GPU library came in, and so nobody knows
    whether it was the release; "programs" = one side compiled its programs for the GPU, the other took them from the cache (a speed; of
    memory memory_apart speaks); "programs unknown" = nobody knows whether they did (the memory only); "system" = the device's system was updated in between; "system unknown" = nobody knows whether it was."""
    one, other, was, now = old.get("way") or {}, new.get("way") or {}, old.get("engine") or "the older version", new.get("engine") or "the newer version"
    from regression_rule import false_stamp
    if metric in OF_THE_PROMPT and (few := other.get("short prompt") or one.get("short prompt")):
        return {"kind": "short prompt", "said": too_short(few, metric)}
    system = same_system(old, new) if one.get("system") or other.get("system") else "yes"
    if system == "no":
        return {"kind": "system", "said": system_words(old, new)}
    a, b = one.get("gpu library"), other.get("gpu library")
    if a and b and (a != b or a not in LIBRARY):
        said = [LIBRARY.get(x) or ("ran on both kinds of build" if " and " in x else None) for x in (a, b)]
        if not all(said):
            missing = " and ".join(dict.fromkeys(v for v, words_ in ((now, said[1]), (was, said[0])) if not words_))
            return {"kind": "unknown", "said": f"{NOT_ON_RECORD} how the GPU library of {missing} came in"}
        if was == now:
            return {"kind": "ours", "said": f"our build of {now} is another one: it {said[1]}; before, it {said[0].replace('loads', 'loaded').replace('has', 'had')}"}
        return {"kind": "both", "said": f"the builds are of two kinds: {now} {said[1]}, {was} {said[0]}. So this step is not the release's alone"}
    if was == now and one.get("build") and other.get("build") and one["build"] != other["build"] and not (false_stamp(old) or false_stamp(new)):
        return {"kind": "ours", "said": f"another build or file of {now} ran than before"}
    a, b = one.get("gpu programs"), other.get("gpu programs")
    if a and b and a != b and "unknown" not in a + b and not metric.startswith(MEMORY):
        said = [PROGRAMS.get(x, "the launches were not alike: some compiled their programs for the GPU, some took them from the cache") for x in (b, a)]
        return {"kind": "programs", "said": f"{said[0]}; before, {said[1]}"}
    if metric.startswith(MEMORY) and (said := programs_unknown(old, new)):
        return {"kind": "programs unknown", "said": said}
    return {"kind": "system unknown", "said": system_words(old, new)} if system == "not recorded" else None


def said_of(step):
    """What a reader is told of a step that step_note speaks of, where the number did move; where it did not, "unchanged" is true all the same."""
    return f"cannot be said yet: {step['said']}" if step["kind"] in WAITS else step["said"]


def only_noted(old, new, metric="decode_tps"):
    """step_note of two points that nothing else sets apart, else None: such a step is shown, with its reason and no verdict."""
    step = step_note(old, new, metric)
    return step if step and changes(old, new, metric) == [step["said"]] * (step["kind"] not in NO_CHANGE) and not reply_changes(old, new) else None


def same_file(old, new):
    """Whether two points ran one model file, as far as their records say: by its content where both name it, whatever it is called."""
    contents, names = [], []
    for p in (old, new):
        file = p.get("model_file") if isinstance(p.get("model_file"), dict) else {}
        contents.append(p.get("sha256") or file.get("sha256"))
        names.append(p.get("files") or file.get("names"))
    return contents[0] == contents[1] if all(contents) else not all(names) or names[0] == names[1]


def reply_changes(old, new):
    """(what the replies of the old point are said to be, the same of the new one), such as ("", "the reply repeats itself"), or None
    where nothing sets them apart. regression_watch.harness_of writes it behind the stamp."""
    said = [together(re.findall(r" \(([^)]*)\)", p.get("harness") or "")) for p in (old, new)]
    return tuple(said) if said[0] != said[1] else None


def apart(old, new, metric="decode_tps", but=()):
    """Whether two points of one runtime may not be compared."""
    return bool(changes(old, new, metric, but) or reply_changes(old, new))


def differ(name, a, b):
    if a is None or b is None:
        return False
    if name == "prompt":        # a line break or a start mark of a model's template makes no other question
        return abs(a - b) > max(2, min(a, b) / 100)
    if name == "picked":        # other cores under the same mask are the maker's choice, and so are the same cores under another one
        return all({x.split("/")[i] for x in a.split(" and ")} != {x.split("/")[i] for x in b.split(" and ")} for i in (0, 1))
    if name == "reply":         # past the length that the task asks for where the other one stops there, or much longer
        return a[1] != b[1] or max(a[0], b[0]) > LONGER * min(a[0], b[0])
    return a != b


def stamp_words(old, new, told=(), silent=frozenset()):
    """What the harness stamps of two numbers say that the parts told already do not; [] where they are the same."""
    a, b = (set(re.sub(r" \([^)]*\)", "", stamp or "").split("+")) - SILENT_STAMPS - silent for stamp in (old, new))
    known = tuple(start for part in told for start in TOLD.get(part, ()))
    left = [(part, side is b) for side, others in ((b, a), (a, b)) for part in sorted(side - others) if not part.startswith(known or "\n")]
    out = [text if now else f"no longer: {text}" for part, now in left for start, text in STAMPS if part.startswith(start)]
    return out or (["the task is run in another way"] if left else [])


def words(name, value):
    """The value of one part of the way, for a reader; BEGINS stands before it."""
    if name == "state":
        return " and ".join(STATES.get(state, state) for state in value.split(" / "))
    if name == "cores":
        return "any core" if value == "none" else f"cores {value.replace('-', ' to ')} only"
    if name == "picked":
        return " and ".join(sorted({words("cores", one.split("/")[0]) for one in value.split(" and ")}))
    if name == "threads":
        return "as many threads as the engine likes" if value == "default" else f"{value} threads"
    if name == "thinking":
        return {"on": "to think before it answers", "off": "to answer at once", "default": "as its file has it"}.get(value, "what it was asked is not on record")
    if name == "qos":
        return ("the engine is kept out of Windows' power saving" if value == "on" else "Windows decided how much power the engine gets")
    if name == "app":
        return f"{value} build"
    if name == "room" and value.startswith("more than one"):
        return "different numbers of tokens from run to run"
    if name == "rest":
        return "no rest between the passes" if value == "0" else f"{value} seconds of rest ahead of the pass that counts"
    if name == "cooling":
        return "each launch waited until the phone was below a set temperature" if value == "waited" else "no launch waited for a temperature"
    if name == "prompt":
        return f"{value:,.0f} tokens"
    if name == "reply":
        return f"{value[0]:,.0f} tokens"
    if name == "weight cache":
        return "found the model's weights prepared" if value == "in place" else "prepared the model's weights anew"
    if value == "default":
        return "as the engine has it"
    if name == "poll":
        return "no" if value == "0" else "yes"
    return value + {"ubatch": " tokens", "batch": " tokens at once"}.get(name, "")


def picks_cores(row):
    """Whether the engine of this summary row binds itself to cores (build_summary.picks_its_cores): LiteRT-LM on Google's chips. There a
    mask of ours says nothing about where it ran; what was seen stands in run_settings."""
    return ", picked " in (row.get("cpu_mask") or "") or (row.get("runtime") or "").startswith("litert-lm") and (row.get("device") or "").startswith("Pixel")


def ran_on(setup):
    """The cores of a phone's run, from the summary's cpu_mask: "7c" -> "2-6", "none" = any. Where somebody else bound the engine, the ones
    it ran on count ("none, ran on 0-3")."""
    mask, _, cores = setup.partition(", ran on ")
    if cores or mask == "none":
        return cores or mask
    found = [i for i in range(64) if int(mask, 16) >> i & 1]
    return f"{found[0]}-{found[-1]}" if len(found) > 1 and found[-1] - found[0] == len(found) - 1 else ",".join(map(str, found))


def listed(found):
    return " ".join(f"{text[:1].upper()}{text[1:]}." for text in found)


def only_unknown(found):
    """Whether these changes only say what nobody recorded: then nothing is known to be new, and still nothing is compared."""
    return all(text.startswith(NOT_ON_RECORD) for text in found)


def only_updated(found):
    """Whether these changes say nothing but that the device's own system was updated in between."""
    return bool(found) and all("'s system was updated in between" in text for text in found)


def sentence(day, found):
    """What a reader is told at a break: since when, and what changed. Nothing in it says better or worse."""
    at = datetime.date.fromisoformat(day[:10])
    if only_unknown(found):
        return f"Not compared with the numbers before {at.day} {at:%B} {at.year}. {listed(found)}"
    if all(map(UPDATED.match, found)):
        return f"Since {at.day} {at:%B} {at.year}: {listed(found)} Whether the runtime itself got faster or slower across this day cannot be said yet."
    return f"Measured in a new way since {at.day} {at:%B} {at.year}: {listed(found)} The numbers before and after this day are not compared."


# ---------------------------------------------------------------- the answer for every pair of runs, as a file

CELL = ("platform", "device", "runtime", "model_id", "task")
NOT_CALLED = "Shown, and called neither better nor worse."


def why_not(old, new, metric):
    """Why two points of one cell are not compared, in one sentence for a reader, or ''."""
    if not different_programs(old, new) and not same_file(old, new):
        return "Not compared: the model file was replaced between the two runs."
    return reason(old, new, metric)


def reason(old, new, metric):
    """The same of two points of one model file: apart() in words. Where only step_note speaks, it begins with NOT_CALLED."""
    if step := only_noted(old, new, metric):
        return f"{NOT_CALLED} {listed([step['said']])}"
    found = changes(old, new, metric)
    if found and only_unknown(found):
        return f"Not compared. {listed(found)}"
    if found:
        return f"Not compared, measured in different ways. {listed(found)}"
    if said := reply_changes(old, new):
        return f"Not compared: {'; '.join(f'{when}, {text}' for when, text in zip(('before', 'now'), said) if text)}."
    return ""


def own_past(rows):
    """results/summary/own-past.json from the summary's rows. For each cell its runs in time order, and which pairs of them are not
    compared: "no" holds [place of the newer run, first and last place of the older ones, place of the metrics, place of the reason].
    Each folder has the point of the program its row shows (point_of). A newer release beside the pinned one is no point of the cell
    (regression_watch.build_series): its program would look like another build of the pinned release. Read it with may_compare."""
    from regression_watch import point_of
    from bench_common import in_cells
    from render_dashboard import is_beside_capture
    cells = collections.defaultdict(lambda: collections.defaultdict(list))
    for r in in_cells(rows):
        cell = tuple(r.get(k) or "" for k in CELL)
        if not is_beside_capture(*(r.get(k) or "" for k in ("platform", "runtime", "model_id", "task", "source"))):
            cells[cell][os.path.basename(r.get("campaign") or "")].append(r)
    reasons, groups, known, out = {}, {}, {}, []
    for cell, runs in sorted(cells.items()):
        points = fill_in(sorted(({**point_of(found), "run": run} for run, found in runs.items()), key=lambda p: (p["captured"] or "", p["run"])))
        for p in points:        # most runs of a cell are alike: each two ways are compared once, and so is one way with itself (memory_apart)
            p["like"] = json.dumps({k: v for k, v in p.items() if k not in ("captured", "began", "run")}, sort_keys=True)
        no = []
        for n, new in enumerate(points):
            before = {}     # the last entry of this run for each reason
            for i, old in enumerate(points[:n]):
                if (old["like"], new["like"]) not in known:
                    whys = known[old["like"], new["like"]] = collections.defaultdict(list)
                    for metric in METRICS:
                        if why := why_not(old, new, metric):
                            whys[why].append(metric)
                for why, metrics in known[old["like"], new["like"]].items():
                    what = groups.setdefault(tuple(metrics), len(groups)), reasons.setdefault(why, len(reasons))
                    if what in before and before[what][2] == i - 1:
                        before[what][2] = i
                    else:
                        before[what] = [n, i, i, *what]
                        no.append(before[what])
        out.append({**dict(zip(CELL, cell)), "runs": [p["run"] for p in points], "no": no})
    return {"schema": "own-past.v1", "metrics": [list(g) for g in groups], "reasons": list(reasons), "cells": out}


def may_compare(doc, cell, old, new, metric):
    """-> (whether the numbers of two runs of one cell may be compared, else why not in one sentence). doc: own-past.json; cell: its
    platform, device, runtime, model_id and task; old, new: the names of their folders under results/raw. A run that the file does
    not know is not compared."""
    found = next((c for c in doc["cells"] if all(c[k] == v for k, v in zip(CELL, cell))), None)
    if not found or old not in found["runs"] or new not in found["runs"]:
        return False, "Not compared: it is not known how one of the two was measured."
    i, n = sorted((found["runs"].index(old), found["runs"].index(new)))
    for newer, start, end, metrics, reason in found["no"]:
        if newer == n and start <= i <= end and metric in doc["metrics"][metrics]:
            return False, doc["reasons"][reason]
    return True, ""


def write_own_past(rows, folder):
    path, doc = os.path.join(folder, "own-past.json"), own_past(rows)
    from bench_common import atomic_write
    with atomic_write(path, "w") as fh:
        fh.write("{" + ",\n".join(f"{json.dumps(k)}: " + ("[\n" + ",\n".join(json.dumps(x, separators=(",", ":")) for x in v) + "\n]" if isinstance(v, list)
                                                              else json.dumps(v)) for k, v in doc.items()) + "}\n")
    return path, len(doc["cells"])

#!/usr/bin/env python3
"""The long-input lists: 4K and 8K tokens of input on the Galaxy S26, 4K to 32K on the Mac, once a month.

    python3 scripts/long_inputs.py          # the lists that have no admitted sitting yet this month
    python3 scripts/model_list.py write     # writes the lists (matrices/dashboard-longinput-v1-*.cells)

The phone uses the files from the weekly same-bits lists (MODELS). The Mac uses each runtime's own file from the
weekly comparison (matrices/mac-weekly-v1.cells). A monthly run needs no extra model files. Where the Mac ran another
file before, its rows stay, excluded, and keep their last number. One file is one sitting
and holds every arm of its comparisons: numbers of two sittings are not set side by side. For an input of N K:

    speed    native-benchmark-<(N-1)K>x256 in a context of N K: each engine's own benchmark, the counts stated
    answers  a long-context text in the same context: the same real text on every engine, read before a speed is used

The text of N K is the longest one that fits the context with its chat template and 256 tokens more (TEXT_TOKENS):
long-context-8192 / 16384 / 32768-gen256, and at 4K long-context-3072-gen256, since long-context-4096-gen256 needs 4,207.
A LiteRT-LM file that is too short for a row, or that nobody read yet (models/context-lengths.json), keeps the row, excluded, with the reason:
these lists never stop the weekly tables from being written.
What counts: methodology/fairness-rules.md, long-context-rule. When it runs: docs/dashboard-recurring-job-v1.md.
"""
from __future__ import annotations

import collections
import datetime
import json
import re
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
MODELS = (("qwen3.5-0.8b", "w8"), ("qwen3-1.7b", "w4"))     # (id in models/tracked-models.json, its same-bits set)
Length = collections.namedtuple("Length", "name context speed answers")
LENGTHS = (Length("4K", 4096, "native-benchmark-3072x256", "long-context-3072-gen256"),
           Length("8K", 8192, "native-benchmark-7168x256", "long-context-8192-gen256"),
           Length("16K", 16384, "native-benchmark-15360x256", "long-context-16384-gen256"),
           Length("32K", 32768, "native-benchmark-31744x256", "long-context-32768-gen256"))
PHONE_LENGTHS = LENGTHS[:2]
# why the Galaxy S26 has no sitting of the longer ones: their rows stand excluded with these words at the end of each model's
# longest list, where a page reads why a place is empty
NOT_TRIED = "not-tried-on-this-phone-yet-4k-and-8k-come-first"
RESTARTED = "a-gpu-run-with-a-context-of-32771-tokens-restarted-this-phone-on-2026-09-11"    # docs/profiling-subcommand-design.md
# tokens of the answer prompts with the chat template, the longer of the two models (their tokenizers, 2026-12-23)
TEXT_TOKENS = {"long-context-3072-gen256": 3015, "long-context-8192-gen256": 7847,
               "long-context-16384-gen256": 15731, "long-context-32768-gen256": 30623}
OUTPUT = 256
# a LiteRT-LM file's content -> (the tokens its cache holds, the bytes one token takes in it as the file states them,
# the lengths its prefill signatures take), read from the file: scripts/litertlm_context.py. The daily scripts/newest_files.py
# adds a newer file of these models
FILES_FILE = ROOT / "models" / "context-lengths.json"
FILES = {sha: (held, per_token, tuple(prefill)) for sha, (held, per_token, prefill) in json.loads(FILES_FILE.read_text()).items()}
PINS = ROOT / "android" / "engine-pins.json"
# the build of a release that a phone's GPU rows run, as the pin table names it. llama.cpp's is its maker's file for Snapdragon
# phones, and its CPU rows run it too (own_build)
GPU_BUILD = {"litert-lm": "-pregpu", "llama.cpp": "-snapdragon"}
REPLACED = "another-public-file-of-this-model-runs-here"     # a row that runs no more and keeps its last number (validate_cells.KEEPS_LAST_NUMBER)
STOPPED = "# no rows, this model left the weekly lists"
MAC_COOLDOWN = 100      # as the weekly context ladder of matrices/dashboard-nk-context-v1-mac-qwen06.cells


def asked(task: str) -> int:
    """The tokens a row needs its context to hold."""
    fixed = re.match(r"native-benchmark-(\d+)x(\d+)$", task)
    return int(fixed[1]) + int(fixed[2]) if fixed else TEXT_TOKENS[task] + OUTPUT


# A launch of a long row starts with the phone's battery at this many degrees C or less, as android/scripts/executorch_smoke_s26.sh
# does. On 2026-10-08 one 1,024-token llama-bench launch raised the Galaxy S26's battery by up to 6.4 C, a short chat by 1.6 C at most.
BATTERY_MAX = 36


def llama_gpu_build(pins):
    """The public Snapdragon GPU release if it is ahead of the Android pin."""
    import fastest_forms
    release = pins["android_pins"]["llama.cpp"]
    for form in fastest_forms.table():
        if form["id"] == "android-gpu-llama.cpp" and form["status"] == "fastest" and fastest_forms.older(release, form["release"]):
            release = form["release"]
    return release + GPU_BUILD["llama.cpp"]


def gpu_build(runtime: str, backend="gpu") -> tuple[str, bool]:
    """The build of this arm and whether the pin table has it."""
    pins = json.loads(PINS.read_text())
    label = (llama_gpu_build(pins) if (runtime, backend) == ("llama.cpp", "gpu")
             else pins["android_pins"][runtime] + GPU_BUILD[runtime])
    return label, label in pins[runtime]


def arms(d: dict, m: dict, s: str, platform: str, ml) -> list[tuple[str, str, dict | None]]:
    """[(runtime, backend, file)] of a model on a platform, LiteRT-LM first; a file is None where none passed the answer
    check, and for a model that left the weekly lists. A phone runs what its weekly table runs: while a newer file waits for
    its answers, the older one."""
    if platform == "mac":
        files = {} if m.get("retired") else ml.week_files(d, m, "mac")[1]
        return [(runtime, backend, files.get((runtime, backend)))
                for runtime, backend in (("litert-lm", "gpu"), ("llama.cpp", ""), ("mlx-swift", ""))]
    wanted = [("litert-lm", "gpu"), ("llama.cpp", "gpu"), ("litert-lm", "cpu"), ("llama.cpp", "cpu")]
    if m.get("retired"):
        return [(runtime, backend, None) for runtime, backend in wanted]
    m = ml.phone_files(m)[0]
    return [(runtime, backend, ml.pick(m, s, runtime, backend if runtime == "litert-lm" else "gpu", platform))
            for runtime, backend in wanted]


def list_path(platform: str, n: Length, model: str = "") -> Path:
    return ROOT / "matrices" / f"dashboard-longinput-v1-{platform}-{n.name.lower()}{model and '-' + model}.cells"


def replaced(name: str, n: Length, found: list, ml) -> list[list[str]]:
    """The rows of the files that a Mac ran in this list before those of `found`, read from the list as it stands (its section `name`). They stay in it,
    excluded, however often the files change: a row that goes takes its last number out of the tables."""
    path, now, kept, here = list_path("mac", n), {(runtime, ml.catalog_id(f, ml.compiled_ids())) for runtime, _, f in found}, [], False
    for line in path.read_text(encoding="utf-8").splitlines() if path.is_file() else ():
        here = line == f"# --- {name} ---" if line.startswith("# --- ") else here
        row = line.split()
        if not here or line.startswith("#") or len(row) < 4 or (row[1], row[2]) in now:
            continue
        why = {o for o in row[4:] if o.startswith("exclude=")}
        if why <= {f"exclude={REPLACED}"}:      # a row that was excluded for another reason never ran
            kept.append([o for o in row if o not in why] + [f"exclude={REPLACED}"])
    return kept


def own_build(runtime: str, backend: str) -> bool:
    """Whether a phone's row names a build (gpu_build): every GPU row, and llama.cpp's CPU rows, which run_cell.py keeps on the
    CPU (SNAPDRAGON_CPU_FLAGS)."""
    return backend == "gpu" or runtime == "llama.cpp"


def unread(d: dict, ml) -> list[dict]:
    """The LiteRT-LM files of these lists whose length nobody has read."""
    by_id = {m["id"]: m for m in d["models"]}
    files = [f for i, s in MODELS if i in by_id for platform in ("android", "mac") for runtime, _, f in arms(d, by_id[i], s, platform, ml)
             if runtime == "litert-lm" and f and f["sha256"] not in FILES]
    return list({f["sha256"]: f for f in files}.values())


def write_files() -> None:
    FILES_FILE.write_text(json.dumps({sha: [held, per_token, list(prefill)] for sha, (held, per_token, prefill) in sorted(FILES.items())}, indent=1) + "\n")


def left_out(runtime: str, backend: str, n: Length) -> str:
    """Why the Galaxy S26 has no sitting of a longer row."""
    return RESTARTED if (runtime, backend, n.name) == ("litert-lm", "gpu", "32K") else NOT_TRIED


def why_not(runtime: str, backend: str, f: dict, platform: str, task: str) -> str:
    """Why a row cannot run, "" = it can."""
    if platform == "android" and own_build(runtime, backend) and not gpu_build(runtime, backend)[1]:
        return f"no-{gpu_build(runtime, backend)[0]}-in-android-engine-pins.json"
    if runtime == "litert-lm":
        held = FILES.get(f["sha256"], (None,))[0]
        if held is None:
            return "context-length-of-this-file-not-read-yet"
        if held < asked(task):
            return f"bundle-kv-{held}-entries-{asked(task)}-needed"
    return ""


def rows(d: dict, m: dict, s: str, platform: str, n: Length, ml, no_sitting: bool = False) -> list[str]:
    """A model's rows of one length: the answers, then the speeds. `no_sitting`: the speeds alone, excluded (left_out)."""
    if m.get("retired"):
        return [STOPPED]
    out, found = [], arms(d, m, s, platform, ml)
    two = {x for p in m.get("beside", []) for x in (ml.ref_of(p["old"]), p["new"])}     # the Hub has another content under a name of these
    unchecked = sorted({runtime for runtime, _, f in found if f is None})
    if unchecked:
        return [f"# no rows, no file that passed the answer check: {', '.join(unchecked)}"]
    earlier = replaced(m["name"], n, found, ml) if platform == "mac" else []
    for task in (n.speed,) if no_sitting else (n.answers, n.speed):
        native = task == n.speed
        for runtime, backend, f in found:
            why, o = left_out(runtime, backend, n) if no_sitting else why_not(runtime, backend, f, platform, task), []
            if platform == "android":
                if backend == "gpu" or runtime == "litert-lm":
                    o.append(f"backend={backend}")
                if own_build(runtime, backend) and not (why and runtime == "litert-lm"):    # pin_bump.py moves no excluded row's build
                    build = gpu_build(runtime, backend if not no_sitting else "")[0]
                    o.append(f"engine-build={build}")
                if native and runtime == "litert-lm":
                    o.append("regime=warm")     # llama-bench is warm by itself
                if not native:
                    o.append("runs=1")
                o.append(f"file={f['file']}")
                if ml.ref_of(f) in two:
                    o.append(f"revision={f['revision']}")
                if not (native and runtime == "llama.cpp"):     # llama-bench sizes its own context
                    o.append(f"context-tokens={n.context}")
                if not why:
                    o.append(f"battery-max={BATTERY_MAX}")
                model = f["repo"]
            else:
                o += ([f"backend={backend}"] if backend else []) + ["runs=4", f"cooldown={MAC_COOLDOWN}",
                                                                   f"context-tokens={n.context}"]
                model = ml.catalog_id(f, ml.compiled_ids())
            if why:
                o.append(f"exclude={why}")
            out.append(" ".join([platform, runtime, model, task, *o, *ml.native_prompt(runtime, task, ml.ref_of(f), m.get("experts"))]))
        out += [" ".join(row) for row in earlier if row[3] == task]
    return out


def memory(d: dict, models: list, platform: str, n: Length, ml) -> list[str]:
    """Header lines: what the cache takes, per model."""
    out = []
    for m, s in models:
        name = f"{m['name']} {s}" if platform == "android" else m["name"]
        if m.get("retired"):
            continue
        f = arms(d, m, s, platform, ml)[0][2]
        if f is None or f["sha256"] not in FILES:
            out.append(f"#   {name}: not read (scripts/litertlm_context.py, then models/context-lengths.json)")
            continue
        held, per_token, prefill = FILES[f["sha256"]]
        out.append(f"#   {name}: {n.context * per_token / 2**20:,.0f} MiB; the file holds "
                   f"up to {held:,} tokens and has prefill signatures of {' and '.join(f'{p:,}' for p in prefill)}")
    return out


HEAD = """\
# Long inputs, {where}: once a month, after everything the week has to run (docs/dashboard-recurring-job-v1.md).
# GENERATED by scripts/model_list.py write from models/tracked-models.json and scripts/long_inputs.py: edit those.
# {files}
# Speed rows: each engine's own benchmark, {speed:,} tokens in and 256 out in a context of {context:,}.
# Answer rows: the same real text on every engine, {text:,} tokens with the chat template, in the same context.
# A speed is used only when the answer of the same file, context and engine version was sound (methodology/fairness-rules.md,
# long-context-rule): a native-benchmark row has no text of its own.
# LiteRT-LM allocates context-tokens= at load (--max_num_tokens) and reads the prompt through its prefill signatures.
{engines}
# Cache memory of LiteRT-LM as its file states it (32-bit; a GPU may hold it narrower); llama.cpp's 16-bit one is half:
"""
FILE_RULES = {
    "android": "The files are the weekly same-bits lists' own: every runtime's file stores each weight group at the same width.",
    "mac": "Each runtime uses its own file from the weekly comparison on a Mac (matrices/mac-weekly-v1.cells). An excluded row keeps the last "
           "number\n# of the file that ran here before.",
}
ENGINES = {
    "android": """\
# llama.cpp: the text rows pass -c; batches of 512 tokens with flash attention on its automatic setting on the CPU,
# -ub 1024 and -fa on for the GPU. The speed rows are llama-bench's two launches: it sizes its own context and gets
# neither flag (batches of 512).
# battery-max=: a launch starts with the phone's battery at that many degrees C or less. It waits 15 minutes at most, then
# the row is left out and SKIPPED.txt has the reason (android/bench/run_campaign.py).""",
    "mac": """\
# llama.cpp allocates context-tokens= too (n_batch 2,048, n_ubatch 512, flash attention on its automatic setting).
# MLX (Swift package) grows its cache, reads the prompt in its own steps (512 tokens for most models) and only records the number.""",
}
PHONE = """\
# Every build is of the releases android/engine-pins.json pins. llama.cpp runs its release's Snapdragon file on the CPU too, with
# no layer and no device off it (-ngl 0 --device none).
"""
PHONE_17B = """\
# On LiteRT-LM v0.16.0 this GPU gave unreadable text for Qwen3 1.7B at 4 bits after a 2K prompt: its answer row asks again.
"""
PHONE_LAST = """\
# 16K and 32K have no sitting on this phone. Their speed rows stand at the end, excluded, each with its reason.
"""


def lists(d: dict, ml) -> dict[Path, str]:
    """{path: text} of the lists, for model_list.generated (`ml`: the module); none for a list without these models."""
    by_id = {m["id"]: m for m in d["models"]}
    if any(i not in by_id for i, _ in MODELS):
        return {}
    models = [(by_id[i], s) for i, s in MODELS]

    def text(platform, n, some, where, more="", last=False):
        body = []
        for m, s in some:
            name = f"{m['name']} {s}" if platform == "android" else m["name"]
            body += ["", f"# --- {name} ---", *rows(d, m, s, platform, n, ml)]
            for longer in LENGTHS[len(PHONE_LENGTHS):] if last else ():
                body += ["", f"# --- {name}, {longer.name}: no sitting ---",
                         *rows(d, m, s, platform, longer, ml, no_sitting=True)]
        head = HEAD.format(where=where, speed=asked(n.speed) - OUTPUT, context=n.context, text=TEXT_TOKENS[n.answers],
                           files=FILE_RULES[platform], engines=ENGINES[platform])
        return "\n".join([head + "\n".join(memory(d, some, platform, n, ml)), more + ml.ANCHORS[platform], *body]) + "\n"
    out = {}
    for n in PHONE_LENGTHS:
        for m, s in models:
            last = n is PHONE_LENGTHS[-1]
            more = PHONE + PHONE_17B * (m["id"] == "qwen3-1.7b") + PHONE_LAST * last
            out[list_path("android-s26", n, m["id"])] = text(
                "android", n, [(m, s)], f"Galaxy S26, {n.name}, {m['name']}", more, last)
    for n in LENGTHS:
        out[list_path("mac", n)] = text("mac", n, models, f"Mac, {n.name}")
    return out


# ---------------------------------------------------------------- what is due
def has_runs(job, key: str, dev: dict, path: Path) -> bool:
    """Whether a device has a row to measure in a list, beside the anchor: the job's own choice of rows (dashboard_job.cells_wanted).
    A list that is not there is left to the job, which says so."""
    return not path.is_file() or bool(job.cells_wanted([c for c in job.load_cells(path) if not c["anchor"]], job.PLATFORM_TOKEN[dev["platform"]], key))


def due(job, key: str, dev: dict, monday: datetime.datetime, records: list, admitted: dict, skip, session_cells: dict) -> list:
    """The entries of a device's "monthly" lists without an admitted sitting of their own file since the month's first
    Monday, in their order: what a free hour may still run (`job`: scripts/dashboard_job.py, whose test of a Mac part this is).
    A list in which the device has no row to run is none of them, as when its model left the weekly lists."""
    lists = [dict(e, every="month") for e in dev.get("monthly") or []]
    sessions = job.device_sessions({"devices": {key: dev}}, records, admitted, skip)[key]
    open_ = job.parts_pending(lists, job.part_sessions(lists, sessions, session_cells), monday)
    return [e for e in lists if e["tag"] in open_ and has_runs(job, key, dev, ROOT / e["cells"])]


def main() -> int:
    import dashboard_job as job
    import regression_watch
    schedule = json.loads((ROOT / "ops" / "dashboard-v1" / "schedule.json").read_text())
    known = (job.load_rows(), job.load_admission(), regression_watch.retake_sitting_dirs(str(ROOT)), job.load_session_cells())
    monday = job.week_start(datetime.datetime.now().astimezone())
    for key, dev in schedule["devices"].items():
        for e in due(job, key, dev, monday, *known):
            how = f"--part {e['tag']}" if dev.get("parts") else f"--cells {e['cells']} --suffix {e['tag']}"
            print(f"{key}\t{e['tag']}\t{e['expected_hours']} h\t./bench dashboard-job {key} --once {how}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

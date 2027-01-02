#!/usr/bin/env python3
"""Render LEADERBOARD.md from results/summary/*.csv (continuous-bench
condition 6: an always-current standings view over the accumulation layer).

  python3 scripts/render_leaderboard.py          # rewrite the generated block
  python3 scripts/render_leaderboard.py --check  # CI: fail if stale

Neutrality invariants (why cells look the way they do):
  - quantization and engine version sit NEXT TO every number
    (quant-per-arm-rule; the 2026-07-17 trophy audit).
  - structural exclusions render as "— (<reason>)" from matrices/*.cells
    (failed-runs-stay).
  - no trophy marks; rows sort by warm decode but the recipe is visible.
  - cold and warm are separate columns, never pooled (cold-warm-split);
    the headline is the SHORT-CHAT task; other tasks live in RESULTS.md.
  - a number whose launches lie further apart than two numbers of one file do
    on that kind of device carries ⚠ (spread-rule; runs_apart, widths.py).
  - a run that ended badly or was not the run the cell asks for (a flag of the
    summary's run_flags that ends the run: scripts/run_flags.py) pools into no
    number, like a firstEver run; the row says how many and why (run-ended-rule).
  - nor does a run whose decoded text failed the text check (summary
    text_check FAIL:…) (text-check-rule).
  - a run during which the phone capped the clock of a CPU the engine ran
    on (summary cpu_capped true) pools into no number when the ceiling fell
    by more than CPU_CAP_MAX_DROP_PCT (summary cpu_cap_drop_pct); a run whose
    ceiling fell by at most that much pools, counted (cpu-cap-rule). On an
    Android NPU or GPU arm (CPU_CAP_EXEMPT_ARMS) or an Android long-input
    task (a fixed input of LONG_INPUT_TOKENS or more), and where the launch
    started under a free ceiling (START_DROP), a capped run pools at any
    fall, counted and marked with the largest fall.
  - nor does a llama.cpp side-build run whose own device lines did not show
    the cell's npu / gpu device (summary backend_registered false).
  - GSM8K joins on (model_id, runtime); pre-v1 quality rows have no
    model_id and deliberately do not join (tag prose is not decoded).
"""
import argparse
import collections
import csv
import datetime
import fnmatch
import functools
import glob
import itertools
import json
import math
import os
from pathlib import Path
import re
import statistics
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "android", "bench"))
from device_probe import THERMAL_NAMES  # noqa: E402
import version_pins  # noqa: E402
from engine_settings import MLX_VARIABLE, mlx_variable  # noqa: E402,F401
from bench_common import (_alone, runtime_display, ADAPTIVE_WORDS, JAPANESE_TASK, HELPER_QUESTIONS, TEXT_KINDS, COUNTED_PASSES, DEVICE_DISPLAY, LATER_GAIN, MIDDLE, RISE_LIMIT, VERSION_NIGHT, in_cells, artifact_entry, atomic_write, engine_of,  # noqa: E402
                          bandwidth_utilization, corrected_quant, drafter_of, file_is, fmt_bw, in_order, helper_gave_up, launch_rows, logical_model, other_pass, several_passes,
                          KNOWN_WRONG, KNOWN_WRONG_HEAD, plain_arm, release_name, without_metal, without_short_launches,
                          cores_beside, load_read, LOAD_READ, engine_words, share_of_rows, SLOWED, slowed_down, TEXT_PROMPT, text_prompt)
from regression_rule import SPREAD_FLAG as SPREAD_FLAG  # noqa: E402
from reasons import reason_text  # noqa: E402
import cpu_weights  # noqa: E402
import fastest_forms  # noqa: E402
import widths  # noqa: E402
import form_answers  # noqa: E402
import right_answers  # noqa: E402
from fastest_forms import one_model as _one_model  # noqa: E402
import changed  # noqa: E402
import drafters  # noqa: E402
import measured_files  # noqa: E402
import model_bits  # noqa: E402
import prompt_clock  # noqa: E402
import record_conditions  # noqa: E402
import public_files  # noqa: E402
from row_colours import _wrong_itself, OTHER_RUNS, UNTIMED, RowMarks, colour_forms, note_words, painted, row_legend, row_marks, table_note  # noqa: E402,F401  (for every surface)
import run_flags  # noqa: E402
import stored_reply  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SUMMARY = os.path.join(ROOT, "results", "summary")
TARGET = os.path.join(ROOT, "LEADERBOARD.md")
BEGIN = "<!-- BEGIN GENERATED: scripts/render_leaderboard.py -->"
END = "<!-- END GENERATED: scripts/render_leaderboard.py -->"
HEADLINE_TASK = "short-chat"
# cpu-cap-rule line (2026-10-08, methodology/fairness-rules.md §13): a run
# flagged cpu-capped still pools, counted and marked, while the clock ceiling of the CPUs
# the engine ran on fell by at most this many percent (summary cpu_cap_drop_pct: the
# largest (1 - min / hw) x 100 over their cpufreq policies); a deeper cap keeps it out of
# every pool unless an exception applies. Material, the Galaxy S26 of 2026-10-08
# (results/raw/2026-10-08-dashboard-ortgenai-v1-s26-*-android): the largest fall of a run was 3-14 % in the LiteRT-LM GPU
# anchor's run 1 and the ONNX Runtime GenAI Qwen3 1.7B short-chat runs, 19 % in its 4B
# short-chat runs and 49-58 % in every 1K launch (the prime cluster, policy6, fell
# furthest in each).
CPU_CAP_MAX_DROP_PCT = 15
# cpu-cap-rule, the accelerator arms (2026-10-08, methodology/fairness-rules.md
# §13): the Android arms whose engine places the model on the NPU or the GPU. A run of theirs
# flagged cpu-capped pools, counted and marked with its fall, whatever the fall; the line above
# holds for other arms outside Android long-input tasks (the CPU arms llama.cpp,
# litert-lm-cpu, executorch-xnnpack, onnxruntime-genai-cpu, litert-cpu).
# On accelerator arms the capped CPUs carry the engine's host
# side. Material, the Galaxy S26
# (2026-10-07/08): five llama-bench tg256 repetitions under a cap that set in during the test
# spread 1.2 % with no trend on the NPU arm and fell 3.4 % from the first to the last on the
# GPU arm (the cap's direction; the cause not established); the cap follows the SoC's
# temperature, not the skin sensor or charging, so no phone setting removes it; with the line
# alone the Qwen3 1.7B 1K cells of both llama.cpp arms (28-44 %) and every protocol cell
# (53-63 %) had no valid run. Only the Android runner reads the caps: the same arm names on
# the Mac and the iPhone carry no flag. To revert the accelerator exemption, make
# CPU_CAP_EXEMPT_ARMS empty. To revert the Android long-input exemption, make
# is_android_long_input always return False (also used for the dashboard's marks).
# Either change is independent. Re-render the surfaces with the default options
# using the existing summary, which depends on neither exemption.
CPU_CAP_EXEMPT_ARMS = frozenset({
    "llama.cpp-npu",      # llama.cpp side build, Hexagon NPU (--device HTP0)
    "llama.cpp-gpu",      # llama.cpp side build, Adreno GPU through OpenCL (--device GPUOpenCL)
    "litert-lm-npu",      # LiteRT-LM, NPU through the Qualcomm dispatch
    "litert-lm-gpu",      # LiteRT-LM, GPU
    "executorch-vulkan",  # ExecuTorch, Vulkan delegate (GPU)
    "executorch-qnn",     # ExecuTorch, QNN delegate (Hexagon NPU)
})
# cpu-cap-rule, long inputs (methodology/fairness-rules.md §13). A long-input task is one
# whose fixed input is LONG_INPUT_TOKENS or more: the long-context-<P>-gen<D> prompts and
# the protocol's native-benchmark-<P>x<D> entries. On a Galaxy S26 such CPU runs fall past
# 15 % as a rule, even after cooling to the starting temperature (2026-12-20), so under the
# line those cells could never show a number: keep the measured rates and disclose the
# largest fall. Short chats keep the line.
LONG_INPUT_TOKENS = 1024
# The first release of each engine whose capped native-benchmark runs count so: the protocol task is measured seldom, and
# without a floor capped runs of an older release, slowed by the phone, would stand as the engine's number of today.
PROTOCOL_CAP_FLOOR = {"litert-lm": "v0.21.0", "llama.cpp": "b13368", "executorch": "v1.5.1", "onnxruntime-genai": "0.17.0"}
_RELEASE = re.compile(r"(v|b|)(\d+(?:\.\d+)*)(?:-snapdragon)?(?= |$)")
# the task names that state their input size, P the first group (a string, so that a reader
# outside Python can use the same pattern)
LONG_INPUT_TASK_PATTERN = r"^(?:long-context|native-benchmark)-([0-9]+)"
# long-context-rule (methodology/fairness-rules.md §17): a speed at an input of this many tokens or more (4K contexts
# and up: (N-1)K tokens in) needs a sound answer at that length
LONG_CONTEXT_TOKENS = 3072
# the long-context task family (compare.py asks a text check of its runs); not the cap
# rule's test, which is is_long_input_task
LONG_CONTEXT_TASK_PREFIX = "long-context-"
# cold-warm-split, the headline regime per platform (moved here from render_dashboard on
# 2026-11-06, so that arm_row reads prefill and TTFT by it as the surfaces read decode):
# the Apple harnesses and the Linux runner have in-process warm runs, the Android and Windows CLIs compare fresh-process cold
# runs — the column header says which
REGIME = {"ios": "warm", "mac": "warm", "android": "cold", "windows": "cold", "linux": "warm"}
# cold-warm-split and same-state-rule, 2026-12-23: the platforms whose text-task launches may do the task several times in one
# process and count a later pass (_later_pass_due). Windows: a launch of four passes or more, the middle of passes 2 to 4
# (bench_common.launch_rows). Android: a launch whose records name the pass that counts, the second of two. The first pass stays
# beside the number as the cold one. A cell of such launches with no valid later pass has no number: it never goes back to the
# first (second_pass_due in arm_row). Every other launch was measured the older way and its cell is read as it always was, by
# the first pass (REGIME). Empty this set to go back.
SECOND_PASS_PLATFORMS = frozenset({"windows", "android"})
# the protocol task family (native-benchmark-<P>x<D>: one launch of an engine's own benchmark
# entry; methodology/protocol-gemma4.md, docs/dashboard-cells-v1.md)
PROTOCOL_TASK_PREFIX = "native-benchmark-"


def headline_regime(plat, task, a):
    """The regime cell `task` on `plat` headlines from arm_row result `a` (cold-warm-split: one
    regime per number, never mixed). A text-task cell reads its platform's (REGIME). A protocol
    cell reads the protocol's regime, warm (methodology/protocol-gemma4.md: warm
    for the side-by-side, cold reported separately as first use), wherever its session has warm
    runs, on every platform and for every arm alike — LiteRT-LM benchmark() calls 2..N of a
    launch, Core AI trials 1..N (the trials llm-benchmark averages), llama-bench's in-process
    repeats — and its cold median only where the session has none (one call per launch, as the
    sittings before 2026-10-08 ran). A text task on a platform of SECOND_PASS_PLATFORMS reads
    warm, and never its cold median, where its launches count a later pass
    (a["second_pass_due"]); other launches keep the platform's. The one rule for this table
    and arm_row's prefill and TTFT. Reads only a["warm_n"]
    and a["second_pass_due"]."""
    if task.startswith(PROTOCOL_TASK_PREFIX):
        return "warm" if a["warm_n"] else "cold"
    if plat in SECOND_PASS_PLATFORMS:
        return "warm" if a.get("second_pass_due") else REGIME[plat]
    return REGIME[plat]


# same-state-rule (methodology/fairness-rules.md): what an engine has done in its process before the pass that
# counts, in the words the marks use. "" = not known from the summary.
FIRST_PASS = "first pass"                    # nothing
START_UP_RUN = "after a start-up run"        # the engine's own run at load, at most two tokens
FULL_PASS = "after a full pass"              # one pass of the task's length or more, on the same engine
NEW_ENGINE = prompt_clock.NEW_ENGINE         # passes before it, each on an engine object of its own


def pass_state(r):
    """What the engine had done before the pass the summary row r counts: the word of its record (summary pass_state, once a
    runner writes one), else read from the runners and the engines' source (the table and its sources:
    methodology/fairness-rules.md same-state-rule)."""
    if r.get("pass_state") in (FIRST_PASS, START_UP_RUN, FULL_PASS, NEW_ENGINE):
        return r["pass_state"]
    plat, rt, cold = r.get("platform"), r.get("runtime") or "", r.get("cold_run")
    if plat not in ("mac", "ios", "android", "windows", "linux") or cold not in ("True", "False"):
        return ""
    if cold == "False":
        # LiteRT-LM's benchmark() on the Mac and the iPhone loads the model again for every call; a launch with the stamp
        # ONE_ENGINE ran all its forced passes on one engine
        own = plat in ("mac", "ios") and rt.startswith("litert-lm") and prompt_clock.ONE_ENGINE not in (r.get("harness_stamp") or "")
        return NEW_ENGINE if own and (r.get("task") or "").startswith(PROTOCOL_TASK_PREFIX) else FULL_PASS
    if plat in ("mac", "ios"):
        # their first passes headline no number but those of LiteRT-LM's command-line tool; what the
        # other engines run at load there is not read
        return FIRST_PASS if rt.startswith("litert-lm") and rt != "litert-lm-npu" else ""
    # llama-cli's empty run (common.cpp; the Linux runner passes --no-warmup); LiteRT-LM's NPU executor runs each
    # signature once at load
    if rt == "litert-lm-npu" or (rt.startswith("llama.cpp") and plat != "linux"):
        return START_UP_RUN
    return FIRST_PASS if rt.startswith(("litert-lm", "llama.cpp", "executorch", "onnxruntime-genai")) else ""


def _later_pass_due(rows):
    """Do the launches of these summary rows count a pass after their first one, valid or not? On a phone those whose records name
    it; elsewhere those of four passes or more (launch_rows leaves the first pass with its counted_pass and names the middle
    one)."""
    return any(int(r.get("counted_pass") or 0) >= (1 if r.get("platform") == "android" else 4) or r.get("launch_pass") == "2-4"
               for r in rows)


def _reads_warm(plat, task, a):
    """Does the cell headline its warm runs? headline_regime; on a platform without one (Linux) yes."""
    return plat not in REGIME and not task.startswith(PROTOCOL_TASK_PREFIX) or headline_regime(plat, task, a) == "warm"


def first_full_pass(plat, task, a):
    """Is the number a cell headlines from arm_row result `a` the first full pass of a process? Such a pass never counts
    (same-state-rule). A sitting of the older form keeps its number, but nobody may read a change of a version from it."""
    return not {FIRST_PASS, START_UP_RUN}.isdisjoint(headline_state(plat, task, a).split(" / "))


def headline_state(plat, task, a):
    """pass_state of the runs behind the number a cell headlines from arm_row result `a`."""
    return a["warm_state" if _reads_warm(plat, task, a) else "cold_state"]


def headline_reply(plat, task, a, what="beside"):
    """What the replies behind the number a cell headlines say of it: "told", why it is in no order (run_flags.told_words),
    "stopped" (run_flags.stopped_words), "noted" (_noted), or all as every table shows them "beside" it."""
    side = "warm" if _reads_warm(plat, task, a) else "cold"
    return beside_words(a, side) if what == "beside" else a[f"{side}_{what}"]


# LiteRT-LM files the model pages name for the GPU (litert-community on Hugging Face, read on 2026-12-24).
# Mark the file choice on CPU independently of the speed.
FOR_THE_GPU = (
    "LFM3-1.7B_mixed_int4_gpu_ekv2048.litertlm", "LFM3-Omni-2B_int8_gpu.litertlm", "LFM3-VL-2B_int4_gpu_composite_v0210.litertlm",
    "MiniCPM-OCR-1.0-VL_int8_gpu_composite_v0200.litertlm", "MiniCPM-V-4.7-1B-VL_int8_gpu_composite_v0200.litertlm",
    "Qwen3.5-4B-3D-Coder_mixed_int4_ekv16384_gpu_composite_v0200.litertlm",
    "Qwen3.5-4B-3D-Coder_mixed_int4_ekv32768_gpu_composite_v0200.litertlm",
    "Xiaomi-OCR-0_int8_gpu_composite_litert-lm-0.20.1.litertlm", "granite-4.0-h-350m_int8_gpu.litertlm",
    "G9v3-3B_int4_gpu_composite_v0200.litertlm", "Qwen3.5-2B_int8_fp16_gpu_composite_v0200.litertlm",
    "Qwen3.5-4B_mixed_int4_fp16_gpu_composite_v0200.litertlm", "granite-4.2-3b_int4_gpu_composite_v0200.litertlm")
# "gpu" in the name too, and yet no wrong file on a CPU: the page names it for both, or it is an export of our own without a page
FOR_BOTH = ("Hy-MT3-1.8B_int8_gpu_composite_v0200.litertlm", "Qwen3-0.6B_dynamic_wi4b32_afp32.gpucomposites-e2.litertlm")


def file_words(rows):
    """What stands beside a number of LiteRT-LM on a CPU that ran a file made for the GPU (FOR_THE_GPU); "" = nothing. It is
    tied to the runs, so it goes away with the first number from another file. The number keeps its order."""
    wrong = [r for r in rows if r["runtime"].startswith("litert-lm-cpu") and file_is(r.get("model_file"), FOR_THE_GPU)]
    some = f"{len(wrong)} of {len(rows)} runs " if len(wrong) < len(rows) else ""
    return f"{some}ran with the file made for the GPU" if wrong else ""


FILE_PICK = "tokens drawn as the model file asks"
DRAW_NOTE = "Some replies were drawn at random, as the model file asks. The row details say which."
SAMPLER_COST = "after allowing for the extra time of the side that drew its tokens, the lead is too small"


def sampler_settings(rows):
    """How the file set the sampler of the counted runs. The app's temperature is what the task asked for.
    Only the sampler says what the file did. An older app without either a sampler or a stamp gets no note."""
    found = set()
    for r in rows:
        arm, stamp = r.get("runtime") or "", r.get("harness_stamp") or ""
        litert = arm.startswith("litert-lm")
        if run_flags.sampled_at(r) or litert and (place(r.get("platform"), arm) == "NPU" or "+litert-top1" in stamp):
            continue
        pick = next((part.removeprefix("sampler=") for part in (r.get("run_settings") or "").split("; ") if part.startswith("sampler=")), "")
        if not pick and "+litert-file-sampler" in stamp:
            pick = "model file"
        if litert and pick in ("engine-default", "model file"):
            found.add(pick)
        elif (pick.startswith("model file: ") and not re.search(r"greedy|top-?1\b|top-k 1\b", pick)
              and (temp := re.search(r"temperature ([\d.]+)", pick)) and (fnum(temp[1]) or 0) > 0):
            found.add(pick.removeprefix("model file: "))
    return sorted(found)


def _tags(node, out):
    """revision -> release tag, wherever environment.lock.json names both."""
    if isinstance(node, dict):
        if isinstance(node.get("tag"), str) and isinstance(node.get("revision"), str):
            out[node["revision"]] = node["tag"]
        for child in node.values():
            _tags(child, out)
    return out


RELEASE_TAGS = _tags(version_pins.on_disk(ROOT)[1], {})
NO_RELEASE = "a build that is in no numbered release"
BUILD_NOTE = "A * marks a build that is in no numbered release, or whose version is not on record. Its numbers keep their colours but have no order."


@functools.cache
def by_number(engine):
    """A release stamp, a release asset or a revision pinned to a release. Development packages and bare tags do not count."""
    for stamp in (engine or "").split(" / "):
        version = RELEASE_TAGS.get(stamp, stamp)
        if not (_release_numbers(version) or re.fullmatch(r"v\d+|litertlm-android:[\d.]+", version)
                or re.fullmatch(r"onnxruntime-genai [\d.]+(?: \(release [a-z ]+\))?(?: \+ onnxruntime[-a-z]* [\d.]+(?: \(Maven\))?)*", version)):
            return False
    return True


def release_mark(a):
    return "" if by_number(a.get("engine", "")) else "*"


def table_notes(rows):
    """One line per rule under a table. The settings belong to the row details."""
    rows = list(rows)
    return [DRAW_NOTE] * any(a.get("sampler") for a in rows) + [BUILD_NOTE] * any(release_mark(a) for a in rows)


def marked_value(a, value, text):
    """A build outside releases has a star only where there is a number."""
    return text + release_mark(a) if value is not None else text


def sampler_detail(a):
    return "<br>" + a["sampler"] if a.get("sampler") else ""


def _noted(rows):
    """Words beside a number that take no order away. Private comparisons give the cache rule under the table."""
    weekly = any((r.get("platform") == "linux" or "+package" in (r.get("harness_stamp") or ""))
                 and r.get("runtime") == "litert-lm-cpu" and cpu_weights.state_of_row(r) == "loaded" for r in rows)
    package = ""
    if rows and "+package" in (rows[0].get("harness_stamp") or "") and (mode := of_package(rows[0])):
        package = _package_name(rows[0]["engine_version"], mode, with_cache=not weekly)
    return "; ".join(filter(None, (run_flags.noted_words(rows), file_words(rows), package, cpu_weights.NOTE if weekly else "")))


def beside_words(a, side):
    """Every kind of words for the "warm" or the "cold" number of an arm_row result."""
    return "; ".join(filter(None, (a[f"{side}_told"], a[f"{side}_noted"], a[f"{side}_stopped"], a.get(f"{side}_build"), a.get("mlx_words"), a.get(f"{side}_programs"))))


def gpu_programs_words(rows):
    """What stands beside a LiteRT-LM number of a phone's GPU whose launches had their GPU programs from different places (summary
    mem_state): "GPU programs compiled in 3 launches, taken from the engine's cache in 4". "" where all had them from one place and
    where it is not known of two launches. It takes no order away."""
    known = collections.Counter(r.get("mem_state") or "" for r in rows)
    unknown = known.pop("", 0)
    if len(known) < 2:
        return ""
    said = [f"{words} in {known[state]}" for state, words in (("compiled", "compiled"), ("cache", "taken from the engine's cache"),
                                                               ("partly", "partly compiled")) if known[state]]
    said[0] += " launch" if said[0].endswith(" in 1") else " launches"
    return "GPU programs " + ", ".join(said) + (f", not known in {unknown}" if unknown else "")


# THE one place that says whether two numbers may be ranked and which one is ahead (same-state-rule): every table, page
# and report reads it. Both are numbers of one device, model and task, each given as (arm, its arm_row result).
START_DROP = 5    # %, how far below its maximum the clock ceiling of a phone's CPU may stand when a launch starts
HELD_WITHIN = 2   # %, how far apart lowered ceilings (a lab phone holds them down) may stand at the starts of two numbers
APART, APART_SITTINGS = 5, 10  # %, how far apart two medians have to be, in one set of runs and, at the least, in two
LLAMA_CONTEXT_STEP = 256  # tokens; llama.cpp makes its context a multiple of it (llama-context.cpp, GGML_PAD(cparams.n_ctx, 256): b8999 to b13642)
PROMPT_TOKENS_APART = 2, 1  # tokens, or % of the shorter one, whichever is more: a line break or a start mark of the chat template
REPLY_TOKENS_APART = 1  # tokens; some engines report the steps after the first token, 255 for 256
# A model file or a runtime may put more around the same question: 21 tokens in one, 63 in another. What that did at most to the side with the shorter
# prompt is part of its span (_text_effect). So many tokens apart, or beyond, two prompts are two texts and have no order.
FRAME_TOKENS = 100
# How much slower a reply gets after a longer text, in % for every 100 tokens more: the largest loss found between the short chat and the 1K text of one
# session, one runtime and one file in this repository (three counted passes a side or more; the context was the same or, with the longer
# text, larger or not on record, and then the loss holds that too). A place that is not in it has no figure: there the side with the shorter prompt never leads in the reply.
REPLY_LOSS = {("mac", "GPU"): 2.6, ("mac", "CPU"): 5.8, ("ios", "GPU"): 8.8, ("ios", "CPU"): 12.5, ("android", "GPU"): 2.3, ("android", "CPU"): 23.1}
OTHER_PROMPT, OTHER_WORDING = "the prompt had not the same number of tokens", "not the same wording of the text"
# the versions of a task's text that are one text: the 1K text got another last sentence on 19 October 2026, 17 tokens longer (prompts/text/versions.tsv)
ONE_TEXT = {"long-context-1024-gen256": {"", "noref-2026-10-19"}}
# Engines whose model files hold graphs for prompts of several fixed lengths, and take the next larger one for the rest of a prompt: LiteRT-LM by its source
# (GetOptimizedPrefillWorkGroups; v0.21.0 splits another way than the versions before it). Core AI: how it splits a prompt was not read.
PROMPT_GRAPHS = {"litert-lm", "core-ai"}
# How many times more than its prompt the first token of one runtime and file grew at most, between the short chat, the 1K and the 2K text of one session (700 pairs
# of lengths, 2026-12-23): llama.cpp on the Mac, by 1.04 with nearly the same context, 1.08 where the longer text also had the longer one. ONNX Runtime on a
# CPU grew by up to 14 times more, so for it no bound is used.
OVER_RATIO = 1.09
# How far two sittings of one row have been apart, by device, place and task. What is not in it has no order between sittings.
SITTINGS_DIFFER_JSON = os.path.join(ROOT, "devices", "sittings-differ.json")
# Repairs of this bench that can move a number: from which run on they hold, by platform, engine, task and model (patterns, with a comma between), the time (UTC)
# or a word that the record's harness stamp has or lacks. A set of runs from before one is held to `wide` in SITTINGS_DIFFER_JSON; `moved` = the repair moved the
# number itself by so much that there is no order with another set of runs at all (_sittings_apart)
REPAIRS_TSV = os.path.join(ROOT, "devices", "repairs.tsv")
# Sets of runs beside which something took the computer that their records do not show: campaign, place (CPU, GPU, integrated GPU, NPU) and why. The
# numbers of that place stay and have no order; the next set of runs of the row takes their place, and the line is without effect then
DISTURBED_RUNS_TSV = os.path.join(ROOT, "devices", "disturbed-runs.tsv")
ROW_NOTES_TSV = os.path.join(ROOT, "devices", "row-notes.tsv")   # what a reader has to know of one row and no column holds
# How far one row has moved between two of its sets of runs that were not measured alike (scripts/count_conditions.py writes it). An order of two rows
# that were not measured alike takes a lead larger than that by CONDITION_ROOM, and conditions that differed so in CONDITION_ROWS rows or more. With 1.2, two sets of
# one row would have been called faster and slower in about 1 of 10,000 pairs (9 of 67,343), in 3 of 1,502 rows at least
# once, each row held against the others (25 December 2026). A model of 12 GB or more, or of unknown size, not measured in turns, takes HEAVY_COST at least
CONDITIONS_TSV = os.path.join(ROOT, "devices", "conditions-differ.tsv")
CONDITION_ROOM, CONDITION_ROWS = 1.2, 2
# the sets of runs that this count leaves out, because they move a row further than anything else here: by hand with the reason, and the replies that collapsed
CONDITIONS_LEFT_OUT_TSV, COLLAPSED_TSV = (os.path.join(ROOT, "devices", name) for name in ("conditions-left-out.tsv", "collapsed-replies.tsv"))
# How far ahead the slowest launch of the faster side has to be of the fastest launch of the slower side, inside one session, for every device, place, task and
# number and by the launches a side has (1 to 4): counted so that two sides of ONE program get an order in at most 1 of 100 comparisons (_gap).
# Off: APART and ONE_LAUNCH_APART decide, between the medians. Two sessions are not in it: APART_SITTINGS and SITTINGS_DIFFER_JSON.
ORDER_LINES, ORDER_LINES_TSV = False, os.path.join(ROOT, "devices", "order-lines.tsv")
ORDER_LINES_OWN = os.path.join(ROOT, "results", "order-lines.tsv")     # of the results folder that is read; a program that reads another folder sets it
# On this prompt one launch a side gave false orders: two launches a side, or medians so many % apart
ONE_LAUNCH_VARIES, ONE_LAUNCH_APART = ("mac", "GPU", "long-context-1024-gen256", "prefill_tps"), 10
FIRST_TOKEN_APART = 10  # ms, how far apart two times to the first token have to be besides: 5 % of 20 ms is less than one row differs
IPHONE_17_PRO = "iPhone18,1"  # there and on a Mac's CPU one launch a side gave false orders
HEAVY = 12e9            # bytes of a model file that heats the machine
# How many times better a number with a file that large may be where the runs of two runtimes did not take turns. The one case that is written
# down: a 30B model on an M4 Max, one runtime right after the other, the reply "24-43 % below its own true value" (methodology/fairness-rules.md,
# interleave-arms), and 1 / 0.57 is 1.75. Its records are not in this repository. To be replaced by a count of runs in turns.
HEAVY_COST = 1.75
# {sha256 of a LiteRT-LM file: {"tokens", "fixed"}}, read from the headers of the files (scripts/litertlm_context.py)
LITERTLM_CONTEXT_JSON = os.path.join(ROOT, "models", "litertlm-context.json")
# does the speed of an engine depend on the context length it reserves, the work the same? Each line with its source
RESERVED_CONTEXT_JSON = os.path.join(ROOT, "devices", "reserved-context.json")
RESERVED_SAME = 1.02     # a speed within 2 % at both lengths does not depend on them
# How many times more than the ratio of the two lengths a longer context cost at most: LiteRT-LM v0.16.0 and v0.18.0 beside themselves, only the length
# differed (one session, three passes a side). On GPUs at most 0.7 of the ratio (84 pairs of one number each), on the CPUs of a Mac and an iPhone 0.9, on a Galaxy
# S26's CPU the reply of Qwen3 0.6B 2.20 times for twice the length. Four pairs on a Mac's CPU at 4,096 to 32,768 tokens lie higher, with launches that
# differ from each other by more than their own middle; no order hangs on those lengths. No release since has such a pair
LENGTH_COST, LENGTH_COST_CPU = 1.0, 1.4      # Galaxy S26's CPU, Qwen3 0.6B: 29.8, 12.5 and 5.5 tokens per second with 2,048, 4,096 and 8,192 tokens reserved
LENGTH_ROOM = 1.1       # times what a longer length was measured to cost: the pairs were of other models and releases too
SAME_BITS, AS_PUBLISHED = "same bits", "with each runtime's own file"  # the two kinds of an order (order)
RANK_AS_PUBLISHED = False  # does the second kind name a best number too?
# What has to stand above a table that names a best number by the second kind; the bits of each file stand in its row
# (bits_words). The best number is the fastest for that model with the files shown.
AS_PUBLISHED_NOTE = "With each runtime's own file."
SPEEDS = ("decode_tps", "prefill_tps", "ttft_ms")  # what is judged; memory is not
WRONG_CLOCK = "llama.cpp's clock in the test app was wrong until 5 December 2026"
# Another program on a Mac's GPU takes time from the engine there, and no launch on record says how much speed that costs. So from this share of the launch on (the
# summary's beside_gpu_pct) the number has no order, whatever the lead. macOS draws the screen with the GPU too: five minutes of an M4 Max without an engine read 0.01 to
# 0.19 %, middle 0.19 (2026-12-24). The line is about five times that, and a hundredth of the time is less than any order rests on
BESIDE_GPU_PCT = 1.0
GPU_SHARED = "another program used the GPU"

# the legend of the mark, above every table that carries it (unlike_marks)
APART_NOTE = ("⚠ runs A to B = the runs behind the number (its launches, or the passes of its one launch) lie that far apart, further than the numbers of one model file do on that kind of device "
              "(methodology/widths.tsv): information, not a verdict")
MARK_LEGEND = (
    "≠ = the numbers beside each other were not measured alike, and each names its own part. What its engine had done "
    f"before: `{FIRST_PASS}` (nothing in this process), `{START_UP_RUN}` (its own run of at most two tokens at load), "
    f"`{FULL_PASS}`, `{NEW_ENGINE}`, `state not recorded`. The work: `prompt of N tokens`, `reply of N tokens`, "
    "`context of N tokens`, `context length not recorded`, `more than one context length`, `reply from an empty context` "
    "or `reply after the prompt`, `the text's first wording` or `the text's wording of <day>`, `mean of repetitions`, `first repetition only` or `one repetition only` against `one counted pass`. On a "
    "phone also `a phone in a device lab` where only one of the two is one. On a phone's CPU also the day (`measured <day>`), "
    "`another set of runs` or, in a lab, `another job`, `one launch`, `not in turns`, and the clock limit "
    "(on an iPhone the heat state) at the start. `wrong clock`: llama.cpp in the Mac and iPhone app before 2026-12-05. "
    "On an iPhone also `battery at the start: N %`, where a run started with less than 20 %. `tokens drawn at temperature N`: the task asked for the most likely token. "
    "Read no order into a difference between them (same-state-rule). "
    "⚠ other programs ran beside a launch = while its counted passes ran, or, where the words say so, just before it (on Windows also just "
    "after it), they kept half a core or more busy (a CPU row, 2.5 cores for a reading of the whole Mac) "
    "or one core or more (a GPU or NPU row). On a GPU or NPU such a number is called the faster one only with a lead of more than 10 %. It is called the slower "
    "one only on a Mac's GPU or Neural Engine and beside at most four cores, where the other number leads by more than 10 %, or by more than "
    "16 % from two cores on (the prompt speed and the first token of a short chat: by more than 25 %); elsewhere never, because it could have been the faster one. Where a Mac's log has both "
    "numbers of a pair in one set of runs, the difference counts: what ran beside both asks for no larger lead. On a CPU only the slower one owes something: the most that so much other work "
    "was seen to cost on this machine, with this engine and its number of threads, on top of the usual distance (`devices/beside-cost.tsv`). Where a record has the load of the whole Mac, each pass is raised by the loss of its own load, and the middle of the launches has to have such a limit. "
    "For the list of programs, where fewer than half of a number's launches had other programs beside them, an order also stands if it holds with those launches taken as infinitely fast on the slower side, and as "
    "infinitely slow on the faster one. "
    f"⚠ {GPU_SHARED} beside a launch = a Mac's GPU worked for other programs for {BESIDE_GPU_PCT:g} % of the time or more. Nobody has measured what that costs, so the number is in no order. "
    "⚠ the phone was left to cool before the start = each launch waited until the phone was below a set temperature, which hardly any launch here does. Such a number may be higher "
    "than a usual one, so it has an order only with another one that waited. Where the other engines of its list did not wait, it stands only where no other runs of that release and file have one. "
    "⚠ not tried with a Q4_0 file = llama.cpp may run faster here with one, and nobody has measured how much; it takes no order away. "
    "⚠ a release that reads a long prompt too slowly, ⚠ more threads than cores = what is known to hold this number down. The number stays, and is "
    f"never called the slower one. {APART_NOTE}.")


@functools.cache
def _raw_file(source):
    """The records of one raw file by the summary's source_record ("" for a file of one record), None where this clone has no such file (compare.py
    keeps its own records elsewhere): then nobody knows what only they say."""
    path = os.path.join(ROOT, source)
    if not os.path.isfile(path):
        return None
    with open(path, encoding="utf-8") as fh:
        if not path.endswith((".jsonl", ".jsonl.attempt1")):
            return {"": json.load(fh)}
        found = [(n, json.loads(line)) for n, line in enumerate(fh, 1) if line.strip()]
    return {key: d for n, d in found for key in (d.get("id"), f"line:{n}")}


SAMPLE_CUT = 200  # characters: where some runners cut the reply they put into the record


@functools.cache
def _whole_reply(source, key):
    """The whole reply of a record as it is stored, None where this clone has no more than its first SAMPLE_CUT characters."""
    d = (_raw_file(source) or {}).get(key)
    if d is None:
        return None
    prov, sample, folder = d.get("provenance") or {}, d.get("outputSample") or "", os.path.join(ROOT, os.path.dirname(source))
    for name in ("decodedText", "stdoutLog"):
        # its path starts at the record's folder, on the Mac at the repository
        for path in {os.path.join(base, prov[name]) for base in (folder, ROOT)} if prov.get(name) else ():
            if os.path.isfile(path):
                with open(path, encoding="utf-8", errors="replace") as fh:
                    text = fh.read()
                if name == "decodedText":
                    return _not_the_prompt(text)
                at = text.find(sample[:40]) if sample else -1       # ExecuTorch's program prints its own lines around the reply
                return text[at:].split("PyTorchObserver")[0] if at >= 0 else None
    if len(sample) not in (0, SAMPLE_CUT):
        return sample
    return _not_the_prompt(stored_reply.stored(os.path.join(ROOT, source), {**d, "outputSample": None})[1])


def _not_the_prompt(text):
    """The reply cut out of an engine's log, None where the log's text task or the runner's own line stands in its place."""
    return None if re.match(r"\s*(\[1\] Lorem ipsum|harness=)", text or "") else text


@functools.cache
def _loops(records):
    """Does a counted reply go round in circles? By the one measure for every engine over the whole reply (stored_reply.repeats). None = no
    whole reply is stored, so nobody can say."""
    found = [stored_reply.repeats(text) for source, key in records if source and (text := _whole_reply(source, key))]
    return any(found) if found else None


def _records(a):
    """The raw records of the runs behind a number: what an order asks that the summary has no column for."""
    files = [(_raw_file(source), key) for source, key in a["records"] if source]
    return [found[key] for found, key in files if found and key in found]


def _lab_jobs(a):
    """The jobs of a device lab that the runs behind a number ran in; one job runs on one phone."""
    return {((d.get("conditions") or {}).get("ddp") or {}).get("jobId") for d in _records(a)}


@functools.cache
def _first_steps():
    return prompt_clock.FirstSteps(load("device-runs.csv"), pass_state, logical_model)


def prompt_speed(r):
    """The prompt speed of one run that an order is read from (order, ranks), a prompt_clock.Speed: every runtime by one clock,
    up to the first output token. DASHBOARD.md and the table for long inputs show it, the other tables of LEADERBOARD.md the rate each
    engine reports, so another clock for the order goes here and nowhere else. None for a run whose prompt clock stopped early (run_flags.PROMPT_CLOCK_EARLY): no table shows its rate,
    so no order is read from it."""
    return None if run_flags.PROMPT_CLOCK_EARLY in run_flags.row_flags(r) else prompt_clock.speed(r, _first_steps)


PLACES = ("GPU", "integrated GPU", "CPU", "NPU")      # what place() says, in the order of a table's rows


def place(plat, arm):
    """Where a number was computed: "CPU", "GPU", "integrated GPU" or "NPU". A bare arm runs on the CPU on Android, Windows and
    Linux and on the GPU on the Mac and the iPhone (render_dashboard.arm_of)."""
    words = set(arm.split(" ")[0].split("-"))
    if words & {"npu", "ane", "qnn"}:      # qnn: ExecuTorch on Qualcomm's NPU
        return "NPU"
    if "igpu" in words:
        return "integrated GPU"
    if words & {"gpu", "cuda", "vulkan", "webgpu", "mlx"}:
        return "GPU"
    return "CPU" if words & {"cpu", "xnnpack", "ynnpack"} or plat not in ("mac", "ios") else "GPU"


def with_place(plat, arm):
    """An arm as a table names it: "executorch-xnnpack (CPU)". Apple calls its NPU the Neural Engine."""
    where = place(plat, arm)
    return f"{runtime_display(arm)} ({'Neural Engine' if where == 'NPU' and plat in ('mac', 'ios') else where})"


# The 1K text with its question: how many tokens it had until 19 October 2026 (Gemma 4, Qwen3), and how many the version since then has more
OLDER_TEXT, NEWER_TEXT = {1107, 1338}, 17


def _wording(a):
    """Which wording of the task's text a number was timed with, for its row. A record names the version of a text that changed under the
    same task (prompts/text/versions.tsv: the 1K text on 19 October 2026); one that names none had the text the task was born with. So it
    is in every runtime and on every platform: no record of the 1K text without a version is later than that day, and none of them has the
    token count of the new text."""
    days = [re.sub(r"^.*?(\d{4}-\d\d-\d\d)$", r"wording of \1", v) or "first wording" for v in a["wordings"]]
    return "the text's " + " and ".join(days)


def _on_phone_cpu(plat, arm):
    """Did a number run on a phone's CPU?"""
    return plat in ("android", "ios") and place(plat, arm) == "CPU"


READ_HERE = {}      # sha256: the bits of a file that a comparison read itself and that models/file-bits.json does not name


@functools.cache
def _tracked_models():
    with open(os.path.join(ROOT, "models", "tracked-models.json"), encoding="utf-8") as fh:
        return json.load(fh)["models"]


@functools.cache
def _known_bits():
    """What models/file-bits.json read from the files, the bits of each group of weights, twice: by the sha256 of a file, and by
    (repo, file) in small letters. A folder of files (MLX) has the file name "". By name, the file the model list names wins
    over another version. `run_as`: the names under which records without a sha256 ran the file, where they are not its own."""
    with open(os.path.join(ROOT, "models", "file-bits.json"), encoding="utf-8") as fh:
        bits = json.load(fh)
    out = {}
    for entry in bits.values():
        for name in (entry["read_from"], *entry.get("run_as", ())):
            repo = "/".join(name.split("/")[:2])
            out[repo.lower(), os.path.basename(name.removeprefix(repo)).lower()] = entry
    out.update({(f["repo"].lower(), os.path.basename(f["file"]).lower()): bits[f["sha256"]]
                for m in _tracked_models() for f in m["files"] if f.get("sha256") in bits})
    return bits, out


def _file_name(a):
    """(repository, file) of a number's model file in small letters, for the tables that are read from the files. A folder of files (MLX)
    has the file name "": the test app names no file, MLX's Python package the folder of the snapshot, by its commit."""
    return _repository_and_file(a["model_id"], a["model_file"])


@functools.cache
def _repository_and_file(model_id, model_file):
    name = os.path.basename(model_file).removeprefix(model_id.replace("/", "_") + "_").lower()
    return "/".join(model_id.split("/")[:2]).lower(), "" if re.fullmatch("[0-9a-f]{40}", name) else name


@functools.cache
def _onnx_graph(model_id, label):
    """All folders call their configuration genai_config.json. Only a unique recipe identifies the phone's graph."""
    import ortgenai_recipe
    graphs = {r["model_onnx_sha256"] for r in ortgenai_recipe.load_registry()["recipes"]
              if r["model_id"] == model_id and r["label"] == label}
    return next(iter(graphs)) if len(graphs) == 1 else None


def _bits(a):
    """What is known of the bits of a number's model file, None = nothing. A name that says "4 bit" is not enough: it speaks
    of the model's body, and the embedding or the output often has other bits. Where the record has the sha256 of its file, that
    alone decides: a file is replaced under the same name."""
    by_sha, by_name = _known_bits()
    if a.get("model_sha256"):
        return by_sha.get(measured_files.model_sha256(a["model_sha256"])) or READ_HERE.get(a["model_sha256"])
    name = _file_name(a)
    if name[1] == "genai_config.json":
        return by_sha.get(_onnx_graph(a["model_id"], a.get("quant") or a.get("quantization")))
    return by_name.get(name)


def bits_words(a):
    """The bits of a number's model file for its row: "body 4, output 6, embedding 6 bits", or "bits not known"."""
    entry = _bits(a)
    groups = [(name.replace("head", "output"), model_bits.group_width(entry, name)) for name in ("body", "head", "embedding")
              ] if entry else []
    return ", ".join(f"{name} {width}" for name, width in groups if width) + " bits" if groups else "bits not known"


def bits_apart(a, b):
    """The groups of weights (body, output, embedding) in which two model files differ, [] = the same bits, None = not known.
    One file on both sides has the same bits, whether or not they were ever read."""
    one, other = (measured_files.model_sha256(x.get("model_sha256") or "") for x in (a, b))
    if re.fullmatch("[0-9a-f]{64}", one) and one == other:
        return []
    one, other = _bits(a), _bits(b)
    if not (one and other):
        return None
    if one is other:
        return []
    apart = [d.replace("head", "output") for d in model_bits.differences(one, other)]
    # "mixed" says only that no one width holds the group: of two mixed groups it is not known whether they differ
    return None if apart and all(d.endswith(" mixed vs mixed") for d in apart) else apart


_EXPERTS_NAME = re.compile(r"[-_]a\d+(\.\d+)?b(?![a-z0-9])|moe|inkling-2-mini", re.I)


@functools.cache
def _listed_experts():
    """The number of experts that models/tracked-models.json has of its models (0 = none), by (repository, file) and by repository, in small letters.
    A repository with files of several models has a number only where they agree."""
    files, repositories = {}, collections.defaultdict(set)
    for m in _tracked_models():
        for f in m["files"]:
            files[f["repo"].lower(), os.path.basename(f["file"]).lower()] = m.get("experts")
        for repo in (m["base"], *m.get("litert_repos", ()), *m.get("mlx_repos", ()), *m.get("same_weights", ()), *(f["repo"] for f in m["files"])):
            repositories[repo.lower()].add(m.get("experts"))
    return files, {repo: counts.pop() for repo, counts in repositories.items() if len(counts) == 1}


def mixture_of_experts(ref, experts=None, listed=True):
    """Is this model a mixture of experts? `ref`: its repository and its file, "owner/repository/file", or either alone; a comparison puts the model's
    own repository in front. The model list answers for the models in it, by their config.json. For another one `experts` does, the number that
    its own config has (experts_in_cache), and where nobody knows that the name does. Not `listed`: without the model list."""
    files, repositories = _listed_experts() if listed else ({}, {})
    parts = ref.lower().split("/")
    repos = ["/".join(pair) for pair in zip(parts, parts[1:])]
    known = [files.get((repo, parts[-1])) for repo in repos] + [repositories.get(repo) for repo in repos] + [experts]
    count = next((x for x in known if x is not None), None)
    return bool(_EXPERTS_NAME.search(ref)) if count is None else count > 1


def experts_in_cache(*places):
    """The number of experts by the config.json of one of these: a repository in this computer's Hub cache, or a model's own folder. None = no such file."""
    for place in places:
        folder = [place] if os.path.isabs(place) else sorted(glob.glob(os.path.join(glob.escape(measured_files.repo_dir(place)), "snapshots", "*")), key=os.path.getmtime, reverse=True)
        for path in (os.path.join(x, "config.json") for x in folder):
            try:
                with open(path, encoding="utf-8") as fh:
                    count = model_bits.expert_count(json.load(fh))
            except (OSError, ValueError, AttributeError):
                continue
            if count is not None:
                return count
    return None


# A step of a mixture of experts reads a few of its experts and all the rest: a small share of wider weights is then a large share of a step
EXPERTS_WIDTH = 0.999


def _step_bits(entry, listed=True):
    """Bits per weight that a step of the reply reads: the body and the output, not an embedding table that is only looked up. None = a
    mixture of experts with weights of more than one width."""
    groups = entry["groups"]
    read = [groups["body"], groups.get("head") or groups["embedding"]]
    if mixture_of_experts(entry["read_from"], entry.get("experts"), listed) and max(groups["body"]["widths"].values()) < EXPERTS_WIDTH:
        return None
    return sum(g["weights"] * g["bpw"] for g in read) / sum(g["weights"] for g in read)


_SAID_SIZE = re.compile(r"(?:UD-|QAT )?(?:INT|Q|w)?([48])(?:[-_ ]?bit|_|\b)", re.I)
_NAMED_SIZE = re.compile(r"(?:^|[-_.])(?:(?:mixed_?)?(?:int|q|wi?|mixed)([48])(?:bit|b\d+|8|(?![0-9a-z]))|([48])-?bit|8da([48])w)", re.I)


def size_class(a):
    """The size of a number's model file, 4 or 8 bits (model_bits.size_class): read from the file; for one that was never read, what its label says,
    then its name. None = neither says it."""
    entry = _bits(a)
    if entry:
        return model_bits.size_class(entry)
    found = _SAID_SIZE.match(a["quant"]) or _NAMED_SIZE.search((a["model_file"] or a["model_id"]).split("/")[-1])
    return int(next(filter(None, found.groups()))) if found else None


# Two files of one runtime for one model and one size: the orders of the second kind (AS_PUBLISHED) read the faster one, whichever runtime it is
REPLACED_AFTER = 7  # days without a run on this platform, beside a newer row with another file, after which a file is an earlier one


def file_of(a):
    """The model file of a number: (repository, name); the name is "" where the whole repository is the model (MLX)."""
    repo, name = "/".join(a["model_id"].split("/")[:2]), os.path.basename(a.get("model_file") or "")
    for before in (a["model_id"], repo):     # the Android runner puts it in front
        name = name.removeprefix(before.replace("/", "_") + "_")
    return repo, name


@functools.lru_cache(maxsize=4)
def _last_runs(summary):
    """{(platform, runtime, file_of): the last day it has a number of} in the summary."""
    out = {}
    for r in load("device-runs.csv"):
        if r["decode_tps"]:
            key = r["platform"], r["runtime"], file_of(r)
            out[key] = max(out.get(key, ""), r["timestamp"][:10])
    return out


ANSWERS_FROM = "2026-12-25"
NOT_COUNTED = "a lighter file of this model than MLX's, whose right answers are not counted yet"
TOO_FEW = "a lighter file of this model than MLX's, and MLX's file has too few right answers to judge it by"
NOT_ASKED = "a lighter file of this model than MLX's, and the model is not asked for right answers"
FEWER_RIGHT = "a lighter file of this model with fewer right answers than MLX's"


@functools.lru_cache(maxsize=4)
def _first_runs(summary):
    """First day with a number on any device. A known content can run under several names, and a name can change hands."""
    out = {}
    for r in load("device-runs.csv"):
        if r["decode_tps"]:
            name = file_of(r)
            for key in (name, r.get("model_sha256") or (name, None)):
                out[key] = min(out.get(key, "9"), r["timestamp"][:10])
    return out


@functools.cache
def _mlx_files():
    """The lightest MLX file of each tracked model and size, by bits a step. A shared repository needs the file's name too."""
    names, lightest = {}, {}
    bits = _known_bits()[0]
    for model in _tracked_models():
        name = _one_model(model["name"].split(" (")[0])
        for f in model["files"]:
            sha = f.get("sha256")
            repo = f["repo"].lower()
            names[repo] = name if names.get(repo, name) == name else None
            names[repo, os.path.basename(f["file"]).lower()] = name
            if sha:
                names[sha] = name
            if f["runtime"] == "mlx-swift" and sha in bits and (step := _step_bits(bits[sha])):
                key = name, model_bits.size_class(bits[sha])
                lightest[key] = min(lightest.get(key, (math.inf,)), (step, sha, f["repo"], f.get("revision") or ""))
    return names, lightest


def _answer_contents(a, runtime=""):
    """As on the page, the record's sha256 or the files that every run behind the number opened."""
    sha = a["model_sha256"]
    if sha and runtime != "onnxruntime-genai":
        return {sha}
    records = _records(a) if a.get("records") else []
    files = [(r.get("conditions") or {}).get("openedFiles") or [] for r in records]
    if sha:
        ran = {sha}
    elif records and len(records) == len(a["records"]):
        ran = set.intersection(*({f.get("sha256") for f in group if isinstance(f, dict)} for group in files))
    else:
        return set()
    if runtime != "onnxruntime-genai":
        return ran
    revisions = {rev for r in records for rev in (r.get("modelRevision"), (r.get("model") or {}).get("hfRevision"))}
    parts = [f for group in files for f in group]
    return {right_answers.folder_of(h, revisions, parts, a.get("model_file")) for h in ran}


def _listed_model(a):
    names = _mlx_files()[0]
    file = _file_name(a)
    return names.get(a["model_sha256"]) or names.get(file) or names.get(file[0]) or _one_model(_form_model(a))


def mlx_file(a, size):
    """(bits a step, sha256, repository, revision) of the MLX file that a file of this model is held against: the lightest one of its size, or of any
    size where MLX has none of this size. None without an MLX file."""
    files, name = _mlx_files()[1], _listed_model(a)
    return files.get((name, size)) or min((mlx for (model, _), mlx in files.items() if model == name), default=None)


def mlx_count(mlx):
    """The newest count of right answers of an MLX file as mlx_file() has it, or None."""
    return mlx and right_answers.newest(right_answers.of_folder(ROOT, mlx[2], mlx[1], mlx[3]))


def fewer_right(mine, theirs):
    """Why a file waits or has failed, "" for a pass, None if the shorter room alone could explain the gap."""
    if theirs and right_answers.is_full(theirs) and theirs["right"].count("1") < right_answers.FEW:
        return TOO_FEW      # nothing is left to count that could decide
    if not mine or not theirs or mine["path"] == theirs["path"] or not right_answers.comparable(mine, theirs):
        return NOT_COUNTED
    if right_answers.too_few(mine, theirs):
        return TOO_FEW

    def fails(right):
        one, two, p, _ = right_answers.gap(right, theirs["right"])
        return one < two and p < right_answers.RARE

    def shared_room(record):
        return int(record["room"].split()[0].replace(",", "")) if record.get("room") else math.inf

    if not fails(mine["right"]):
        return ""
    if mine.get("cut_replies") and shared_room(mine) < shared_room(theirs):
        cuts = set(mine["cut_replies"])
        pairs = zip(mine["right"], theirs["right"])
        if not fails("".join(other if i in cuts else bit for i, (bit, other) in enumerate(pairs))):
            return None
    room = right_answers.room_words(mine, theirs, ("this file", "MLX's"), right_answers.comparison_count(mine["right"], theirs["right"]))
    return FEWER_RIGHT + (f": {room}" if room else "")


def _lighter_file(arm, a, size):
    """Why a new lighter file has to wait for answers, or "" if the comparison may read it."""
    if a.get("own_run") or a["date"] < ANSWERS_FROM or not (entry := _bits(a)) or not (step := _step_bits(entry)):
        return ""
    sha, mlx = a["model_sha256"], mlx_file(a, size)
    if not mlx or step >= .99 * mlx[0] or size == 8 and not model_bits.differences(entry, _known_bits()[0][mlx[1]]):
        return ""
    first = _first_runs(SUMMARY)
    # Fall back to the name only where one of the two measurements lacks a hash.
    keys = (sha, (file_of(a), None)) if sha else (file_of(a),)
    if any(first.get(key, a["date"]) < ANSWERS_FROM for key in keys):
        return ""
    if right_answers.not_asked(ROOT, _listed_model(a)):
        return NOT_ASKED
    runtime = engine_of(arm)
    ran = _answer_contents(a, runtime)
    mine = right_answers.newest(c for c in right_answers.counted(ROOT).get(SECOND_FORMS.get(runtime, runtime), ()) if c["sha256"] in ran)
    return fewer_right(mine, mlx_count(mlx)) or ""


def _task_seconds(plat, task, rows):
    """({key: seconds of the whole task}, the words for what was left out) of numbers of one runtime and one task: the time to the first token, or the
    prompt at its speed, and the reply at its speed. A part that one of them lacks counts for none of them."""
    speed = {k: a["warm" if _reads_warm(plat, task, a) else "cold_median"] for k, a in rows.items()}
    prompt = max((a["prompt_tokens"] or 0 for a in rows.values()), default=0)
    reply = max((a["gen_tokens"] or 0 for a in rows.values()), default=0) or 1
    if all(a["ttft"] for a in rows.values()):
        first = {k: a["ttft"] / 1000 for k, a in rows.items()}
    elif all(a["prefill"] for a in rows.values()):
        first = {k: (prompt or 1) / a["prefill"] for k, a in rows.items()}
    else:
        first = None
    if all(speed.values()):
        return {k: (first[k] if first else 0) + reply / v for k, v in speed.items()}, "" if first else " by the reply alone"
    return (first, " by the prompt alone") if first else ({}, "")


def read_files(plat, task, line, failed=(), runs=None, tried=None):
    """line: {key: (arm, arm_row result)}, the numbers of one comparison (one device, task and model) -> the same, where each runtime has one file of a size and
    one form (_one_file, then _one_form)."""
    return _one_form(plat, task, _one_file(plat, task, line, failed, runs, tried))


def _file_reasons(plat, task, arm, rows, failed):
    """What keeps each file out of the choice, apart from age and the count of right answers."""
    return {k: "whose replies fail the text check" if a["text_fail_n"] or task.startswith(PROTOCOL_TASK_PREFIX) and (arm, file_of(a)) in failed or headline_reply(plat, task, a, "told") and not a.get("every_reply")
           else {public_files.TEST_FILE: "published only for testing", public_files.NOT_PUBLISHED: "that is not published", public_files.NOT_KNOWN: "that is not known to be published"}.get(_not_public(a), "") for k, a in rows.items()}


def _replaced(a):
    return public_files.replaced(a["model_id"], a["model_file"], a["model_sha256"], a["date"])


@functools.lru_cache(maxsize=None)
def version_key(engine):
    """Sortable form of a release name (v0.21.0, 0.33.0, b13368, b11469-snapdragon, b11721-win-cuda-13.4-x64); None for any other build."""
    numbers = _release_numbers(RELEASE_TAGS.get(engine, engine or ""))
    return tuple(numbers) if numbers else None


OLDER_RELEASE = .95     # of the sum of the best file of the newest release: the largest sum with which a number of an older release leads
RAN = "ran "            # begins the reason of a faster file that is held back by the release it ran with
RAN_ONLY = f"{RAN}only with "   # ... of one that waits for a run with the release in front


@functools.lru_cache(maxsize=None)
def release_key(engine):
    """version_key, also of a name that has more in it than the release: ONNX Runtime's (its GenAI number) and LiteRT-LM's Android package."""
    named = re.match(r"(?:onnxruntime-genai |litertlm-android:)(\d+(?:\.\d+)+)", engine or "")
    return version_key(engine) or named and version_key(named[1])


def older_release(one, other):
    """Is the first release older than the second? A name without a number of a release is older than any."""
    return (release_key(one) or ()) < (release_key(other) or ())


def only_tried(line):
    """Is the number of this line of a release that is only measured beside the pinned one (newer_than_pin, as latest_session asks)?"""
    engine = (line.get("stands") or line)["current"]["engine"]
    return engine in line["beside"] if "beside" in line else newer_than_pin({"engine_version": engine, "platform": line["platform"], "runtime": line["arm"]})


def waits_for_release(line, front):
    """Is this line's number of an older release than the one in front, or of one that is only tried beside it?"""
    tried, engines = [only_tried(x) for x in (line, front)], [(x.get("stands") or x)["current"]["engine"] for x in (line, front)]
    return tried[0] if tried[0] != tried[1] else older_release(*engines)


def why_it_waits(line, front, identity):
    """The words for such a file: with which releases it ran, or that it ran with the one in front and gave no number there. Then no run is missing."""
    shown, engine = line.get("stands") or line, (front.get("stands") or front)["current"]["engine"]
    mine, own = identity(shown), shown["current"]["engine"]
    without = {p["engine"] for p in line["every"] if not p["decode_tps"] and by_number(p["engine"]) and p["engine"] not in line.get("beside", ())
               and older_release(own, p["engine"]) and identity(dict(line, stands=None, current=p)) == mine}
    named = [RELEASE_TAGS.get(e, e).split(" + ")[0] for e in (own, *sorted(without, key=release_key))]
    if any(not older_release(e, engine) for e in without):
        return f"{RAN}with {named[-1]} and gave no number there"
    return RAN_ONLY + " and ".join(named)


def leading(seconds, engines, name, regular=False, tried=()):
    """The key of the number that leads for one runtime and one model: the smallest sum of times among those of the newest release ({key: engine};
    names without a number of a release count as one). One of an older release leads only where its sum is at least 5 % smaller, and never on a machine
    that is measured regularly: there it would hide that the new release is slower. name(key) decides a tie. tried: the keys whose release is
    only measured beside the pinned one; they count only where there is no other, as in latest_session."""
    engines = {k: e for k, e in engines.items() if k not in tried} or engines
    newest = max(release_key(e) or () for e in engines.values())
    now, older = (min((k for k, e in engines.items() if ((release_key(e) or ()) == newest) is new), key=lambda k: (seconds[k], name(k)), default=None)
                  for new in (True, False))
    return now if regular or older is None or seconds[older] > OLDER_RELEASE * seconds[now] else older


def newest_files(lines, identity, last):
    """One line per content. Choose the run before reading any speed."""
    newest = {}
    for line in sorted(lines, key=lambda x: (x["current"]["sitting"] in last, x["current"]["time"])):
        shown = line.get("stands") or line
        if not public_files.test_file(shown["current"]["model_id"]):
            newest[identity(shown)] = line
    return list(newest.values())


def front_seconds(points):
    """The sum that chooses a runtime's file, for the page, for the Mac's week and for the orders (_file_seconds): the whole task (the prompt and the reply, each at its speed) plus
    the wait for the first token. That wait already holds the prompt, so it counts twice, on purpose: a reader waits for it before any reply.
    The sum is no time that anybody measured."""
    # Use the same lengths and clocks for every file. Omit a missing part for all.
    good = {k: p["a"] for k, p in points.items()}
    prompt = max(a["prompt_tokens"] or 0 for a in good.values()) or 1
    reply = max(a["gen_tokens"] or 0 for a in good.values()) or 1
    read = all(a["prefill"] for a in good.values())
    wait = all(a["ttft"] for a in good.values())
    write = all(p["decode_tps"] for p in points.values())
    return {k: (prompt / a["prefill"] if read else 0) + (reply / points[k]["decode_tps"] if write else 0) +
               (a["ttft"] / 1000 if wait else 0) for k, a in good.items()}


def _file_seconds(plat, task, rows):
    """(front_seconds of the numbers of several files as the judge has them, the words for what was left out). ({}, "") where no part was measured for all."""
    points = {k: {"a": a, "decode_tps": a["warm" if _reads_warm(plat, task, a) else "cold_median"]} for k, a in rows.items()}
    write, prompt = all(p["decode_tps"] for p in points.values()), any(all(a[part] for a in rows.values()) for part in ("prefill", "ttft"))
    if not points or not write and not prompt:
        return {}, ""
    return front_seconds(points), "" if write and prompt else " by the reply alone" if write else " by the prompt alone"


WEEK_KEEPS = .95    # a file takes the place of the week's file when its sum is this part of the other's, or less


def takes_over(new, old):
    """Is a file so much shorter that a week changes a runtime's file for it (mac_times.week_after)?"""
    return new <= WEEK_KEEPS * old


def _choice(plat, task, lines, failed, identity, last):
    """What front_file chooses from -> (one line per content, the version of each that supplies its numbers, {key: its numbers} of the files that nothing keeps out,
    {key: why} of those among them that wait for right answers)."""
    lines = newest_files(lines, identity, last)
    shown = [line.get("stands") or line for line in lines]
    rows = {k: p["a"] for k, p in enumerate(x["current"] for x in shown) if p["decode_tps"] and by_number(p["engine"])}
    if not rows:
        return lines, shown, {}, {}
    # An earlier public file can still lead. When its repository has another content under its name, the number keeps its place with a mark
    # until that content has a number of its own here.
    arm = lines[0]["arm"]
    why = _file_reasons(plat, task, arm, rows, failed)
    now = {file_of(a) for k, a in rows.items() if not why[k] and not _replaced(a)}
    good = {k: a for k, a in rows.items() if not why[k] and not (file_of(a) in now and _replaced(a))}
    return lines, shown, good, {k: reason for k, a in good.items() if (reason := _lighter_file(arm, a, size_class(a)))}


def front_file(plat, task, lines, failed, identity, last=()):
    """One runtime column, across all sizes. Return one line and any faster files waiting for a count.
    Each line keeps its own history. Read the version that supplies its numbers in the table."""
    lines, shown, good, held = _choice(plat, task, lines, failed, identity, last)
    points = [line["current"] for line in shown]
    ready = {k: points[k]["engine"] for k in good if k not in held}
    if not ready:
        return None, []
    # A file that waits for its answers takes no part in the choice, and no speed that it lacks is left out for the others.
    seconds, beside = front_seconds({k: points[k] for k in ready}), front_seconds({k: points[k] for k in good})
    regular = measured_regularly(lines[0]["device"])
    first = leading(seconds, ready, lambda k: file_of(good[k]), regular, {k for k in ready if only_tried(lines[k])})
    sums = {k: (beside[k], beside[first]) for k in held}
    # The Mac's week runs a file again only where it is 5 % shorter (mac_times.week_after).
    late = {k: why_it_waits(lines[k], lines[first], identity) for k in ready if (regular or only_tried(lines[k])) and waits_for_release(lines[k], lines[first])
            and (plat != "mac" or takes_over(seconds[k], seconds[first]))}
    sums.update({k: (seconds[k], seconds[first]) for k in late})
    return lines[first], [(shown[k], *sums[k], {**held, **late}[k]) for k in sorted(sums, key=lambda k: (sums[k], file_of(good[k]))) if sums[k][0] < sums[k][1]]


def may_lead(plat, task, lines, failed, identity, last=()):
    """The files that front_file could put in front of a runtime's column, each in the version that supplies its numbers. What keeps a file out there keeps it out here, and a
    number of an older release has to pass the test of `leading` against the newest one."""
    lines, shown, good, held = _choice(plat, task, lines, failed, identity, last)
    ready = {k: shown[k]["current"]["engine"] for k in good if k not in held}
    if not ready:
        return []
    seconds, regular = front_seconds({k: shown[k]["current"] for k in ready}), measured_regularly(lines[0]["device"])
    engines = {k: e for k, e in ready.items() if not only_tried(lines[k])} or ready
    newest = max(release_key(e) or () for e in engines.values())
    now = {k: e for k, e in engines.items() if (release_key(e) or ()) == newest}
    found = [k for k, e in engines.items() if k in now or leading(seconds, {**now, k: e}, lambda x: file_of(good[x]), regular) == k]
    return [shown[k] for k in sorted(found, key=lambda k: file_of(good[k]))]


RowSet = collections.namedtuple("RowSet", "points apart why")


def one_set(plat, task, lines, since=""):
    """The numbers of one row, read from one set of runs where there is one, for two numbers of two days can differ by the days alone.
    lines: {column: (the point in front, all points of its file)}, after front_file has chosen the file. A point is one set of runs of one release (standings.make_point) and
    needs `sitting`, `engine`, `time`, `captured`, `arm`, `decode_tps`, `rows` and `a`. since: the first day of the window that the caller shows; an older set counts for no column but
    where its number is in front already.
    -> RowSet(points, apart, why). points: {column: the point that gives its numbers}, of the file and the release in front.
    All from the newest set that has every column of one processor. Where none has, the base is the newest set with LiteRT-LM and the runtime with the highest reply speed among the others
    (without LiteRT-LM: the two runtimes with the highest), else the one with the most columns. Such a set with the two is the base also where other programs ran beside the set with every
    column (_beside_others), none ran beside this one, and it is the newer of the two. An older quiet set never takes the place of a newer busy one. Every other column takes its newest set
    beside one of the base, and where there is none it keeps its number.
    A set counts for a column where the rules allow an order between its number and another one there (_may_have_order).
    apart: [(column, column, have they a set in common?)], the pairs of two runtimes whose numbers are still of two sets.
    why: {column: why the set of its number in front does not give the row its numbers}, of the columns that take another number. The columns' names stand in these words."""
    points, apart, why, places = {k: front for k, (front, _) in lines.items()}, [], {}, {}
    for k, front in points.items():
        if front["decode_tps"]:
            places.setdefault(place(plat, front["arm"]), []).append(k)
    for keys in places.values():
        if len({points[k]["sitting"] for k in keys}) > 1:
            found, common, said = _of_one_set(plat, task, {k: _stand_ins(*lines[k], since) for k in keys}, {k: points[k] for k in keys})
            points.update(found)
            why.update(said)
            apart += [(k, o, common(k, o)) for k, o in itertools.combinations(keys, 2)
                      if runtime_name(points[k]["arm"]) != runtime_name(points[o]["arm"]) and points[k]["sitting"] != points[o]["sitting"]]
    return RowSet(points, apart, why)


FileColours = collections.namedtuple("FileColours", "faster swaps before")


def file_colours(plat, task, front, others, metrics, number, colours, since=""):
    """Speeds and processors whose green numbers depend on the public files in front.
    front: {column: point}, with the numbers already chosen for the row. others: {column: [(newest point, all points)]} of eligible files.
    number(point, metric) reads the figure at printed precision. colours(metric, swaps) reads RowMarks with {column: (index in others, point)} in place.
    Each result gives the fastest alternatives, the smallest sets of swaps that change a green, and the front colours."""
    places = collections.defaultdict(list)
    for k, point in front.items():
        places[place(plat, point["arm"])].append(k)
    out = {}
    for processor, keys in places.items():
        if len(keys) < 2 or not any(others.get(k) for k in keys):
            continue
        alternatives = {}
        for k in keys:
            beside = {o: (front[o], [front[o]]) for o in keys if o != k and front[o]["decode_tps"]}
            alternatives[k] = [
                one_set(plat, task, {**beside, k: candidate}, since).points[k] for candidate in others.get(k, ())
            ]
        for metric in metrics:
            faster = {}
            direction = 1 if metric.endswith("_tps") else -1
            for k in keys:
                value = number(front[k], metric)
                if value is None:
                    continue
                best = direction * value
                for index, point in enumerate(alternatives[k]):
                    other = number(point, metric)
                    if other is not None and direction * other > best and not _wrong_itself(plat, task, (point["arm"], point["a"]), metric):
                        faster[k], best = (index, point), direction * other
            if not faster:
                continue
            def green_runtimes(marks):
                # One build carries the runtime's green (colour_forms).
                return {runtime_name(front[k]["arm"]) for k in keys if marks.get(k) == "best"}

            original = colours(metric, {}).marks
            before = {k: original[k] for k in keys if k in original}
            green = green_runtimes(before)
            changed = []
            for size in range(1, len(faster) + 1):
                for swap in itertools.combinations(faster, size):
                    after = colours(metric, {k: faster[k] for k in swap}).marks
                    if green != green_runtimes(after) and not any(set(smaller).issubset(swap) for smaller in changed):
                        changed.append(swap)
            if changed:
                out.setdefault(metric, {})[processor] = FileColours(faster, changed, before)
    return out


def _beside_others(plat, point):
    """Did other programs run beside a launch of this number, by the line from which the page says so (cores_beside, devices/other-programs.tsv)? A load that is not on record says nothing."""
    cores = point["a"].get("beside_cores")
    return cores is not None and cores >= cores_beside(plat, place(plat, point["arm"]), point["a"].get("beside_read"))


def _stand_ins(front, points, since):
    """({set of runs: point}, {set of runs: words}) of the points of a file: those that may give the numbers of its row, the one in front and the other full ones of its release that are still
    in use, and what keeps each of the others out ("LiteRT-LM" ...). A number that was measured again for a reason never comes back."""
    rows, capped = [r for p in points if p["engine"] == front["engine"] for r in p["rows"]], on_lab_phone(front["rows"][0])
    full, chosen = other_sets(front["rows"], rows, capped), program(front["rows"][0])
    replaced = {}
    used, sets, out = {s[0]["campaign"] for s in _sets_in_use(rows, capped, replaced) if program(s[0]) == chosen}, {front["sitting"]: front}, {}
    for p in points:
        folder = p["sitting"]
        if folder in sets:
            continue
        why = ("ran another release there" if p["engine"] != front["engine"] else
               "gave no number there" if not p["decode_tps"] else
               "ran there before the weeks that count" if p["captured"] < since else
               "ran another program there" if program(p["rows"][0]) != chosen else
               replaced.get(folder, "was measured again since") if folder not in used else
               "made fewer launches or passes there than a number takes" if not is_full_and_counted(p["rows"], capped) else
               "ran there with another file or another setting" if folder not in full else
               "ran there before a repair of its program" if p["a"].get("before_repair") and not front["a"].get("before_repair") else
               "ran two releases in turns there" if _of_two_versions(p["rows"]) and not _of_two_versions(front["rows"]) else "")
        if why:
            out.setdefault(folder, why)
        else:
            sets[folder] = p
    return sets, {folder: why for folder, why in out.items() if folder not in sets}


def _of_one_set(plat, task, stand_ins, front):
    """-> ({column: point}, the function that says whether two columns have a set in common, {column: why the set of its number in front gives none}). stand_ins: {column: _stand_ins}, all of
    one processor."""
    columns, kept_out = ({k: found[i] for k, found in stand_ins.items()} for i in (0, 1))
    names, seen = {k: runtime_name(p["arm"]) for k, p in front.items()}, {}

    def alike(k, o, folder):
        """Did both run in this set, and may their numbers there have an order? What the row shows today of one set stays together."""
        key = frozenset((k, o)), folder
        if key not in seen:
            pair = [columns[x].get(folder) for x in (k, o)]
            seen[key] = None not in pair and (pair[0] is front[k] and pair[1] is front[o] or _may_have_order(plat, task, *((p["arm"], p["a"]) for p in pair)))
        return seen[key]

    def when(folder):
        return max(found[folder]["time"] for found in columns.values() if folder in found)
    there = {folder: {k for k in columns if any(o != k and alike(k, o, folder) for o in columns)} for folder in {x for found in columns.values() for x in found}}
    there = {folder: found for folder, found in there.items() if found}
    quiet = {folder: not any(_beside_others(plat, found[folder]) for found in columns.values() if folder in found) for folder in {x for found in columns.values() for x in found}}
    first, *others = sorted(columns, key=lambda k: (names[k] != "LiteRT-LM", len(front[k]["arm"]) if names[k] == "LiteRT-LM" else 0, -front[k]["decode_tps"]))
    second = next((k for k in others if names[k] != names[first]), None)
    whole = [folder for folder, found in there.items() if len(found) == len(columns)]
    leaders = [folder for folder in there if second is not None and alike(first, second, folder)]
    base = max(whole or leaders, key=when, default=None) or max(there, key=lambda folder: (len(there[folder]), when(folder)), default=None)
    calmer = [folder for folder in leaders if quiet[folder] and when(folder) > when(base)
              and not any(unlike_loads(found[base]["a"], found[folder]["a"]) for found in columns.values() if folder in found)] if whole and not quiet[base] else []
    base = max(calmer, key=when, default=base)
    out = {}
    for k in columns:
        sets = [base] if k in there.get(base, ()) else [folder for folder in there if any(o != k and alike(k, o, folder) for o in there[base])]
        out[k] = columns[k][max(sets, key=when)] if sets else front[k]

    def why(k):
        """In words, by the tests above: which of the runtimes beside this number have none in the other set that counts, and what keeps it out."""
        left, shown = front[k]["sitting"], out[k]["sitting"]
        beside = [o for o in columns if o != k and alike(k, o, shown)]
        said = {}
        if calmer and shown == base and not quiet[left] and any(alike(k, o, left) for o in beside):
            return "other programs ran beside it"
        for o in beside:
            if not alike(k, o, left):
                said.setdefault("have no order with it there by the rules" if left in columns[o] else kept_out[o].get(left, "gave no number there with the file and the release of this row"), []).append(str(o))
        return "; ".join(f"{_and(who)} {what}" for what, who in said.items()) or "the set of this row has more of its runtimes"
    return out, lambda k, o: any(alike(k, o, folder) for folder in there), {k: why(k) for k in columns if out[k] is not front[k]}


def _and(names):
    return " and ".join(filter(None, (", ".join(names[:-1]), names[-1])))


def _may_have_order(plat, task, one, other):
    """Do the rules allow an order between two numbers of one set of runs, whichever is higher, in the speed of the reply or of the prompt? Whether the comparison reads this file or form of a runtime is another question."""
    pair = [(arm, {k: v for k, v in a.items() if k not in ("other_file", "replaced")}) for arm, a in (one, other)]

    def may(metric):
        passes, *apart = _needs(plat, task, *pair, metric)
        return (math.inf not in apart and all((a["ranges"][metric] or [0, 0, 0])[2] >= passes and not known_wrong(plat, task, arm, a, metric) for arm, a in pair)
                and not _blocked(plat, task, *pair, metric))
    return any(map(may, ("decode_tps", "prefill_tps")))


def far_apart(plat, task, one, other, metric="decode_tps"):
    """Do two numbers of one file, of two sets of runs, lie further apart than the line of a verdict here (set_line)?"""
    values = [ordered_number(plat, task, x, metric) for x in (one, other)]
    line = set_line(plat, place(plat, one[0]), metric, task, one[1].get("device", ""))
    return None not in values and line < math.inf and abs(values[0] - values[1]) > min(values) * line / 100


def _one_file(plat, task, line, failed=(), runs=None, tried=None):
    """line: {key: (arm, arm_row result)}, the numbers of one comparison (one device, task and model) -> the same, where one runtime has several files of one
    size at one place of compute (CPU, GPU, NPU). An order of the second kind reads one of them, the file with the smallest sum of front_seconds among those
    that anybody can get and whose replies passed the text check. Every other one carries `other_file`, the words for its row, and keeps only orders
    between equal bits. `replaced` keeps a file out of every order: a new lighter file waiting for answers (_lighter_file), or an earlier file that
    was not run on the platform for REPLACED_AFTER days before another one's newer number. failed: {(arm, file_of)} that failed the text check in a text task of this device; asked where the task forces the
    length of the reply, for such a reply is not checked. runs: the last days as _last_runs gives them, from the caller's own records. tried: the keys whose
    release is only measured beside the pinned one, where the caller knows them."""
    groups, runs = {}, runs if runs is not None else _last_runs(SUMMARY)
    tried = {k for k, (arm, a) in line.items() if newer_than_pin({"engine_version": a["engine"], "platform": plat, "runtime": arm})} if tried is None else tried
    for key, (arm, a) in line.items():
        size = size_class(a)
        if size:
            groups.setdefault((arm, a["lab_phone"], size), []).append(key)
    out = dict(line)
    for (arm, _, size), keys in groups.items():
        rows = {k: line[k][1] for k in keys}
        held = {k: words for k, a in rows.items() if (words := _lighter_file(arm, a, size))}
        for k, words in held.items():
            out[k] = arm, dict(rows[k], other_file=words, replaced=True)
        if len({file_of(a) for a in rows.values()}) < 2:
            continue
        why = _file_reasons(plat, task, arm, rows, failed)
        good = {k: a for k, a in rows.items() if k not in held and not why[k]}

        def last(a):
            return max(a["date"], runs.get((plat, arm, file_of(a)), ""))
        newest = max((a["date"] for a in good.values()), default="")
        old = {k for k, a in rows.items() if newest and _days(last(a), newest) > REPLACED_AFTER}
        ready = {k: a for k, a in good.items() if k not in old}
        # As _choice: a reply of a numbered release stands in front. Only where a runtime has none, an order reads what there is.
        front = {k: a for k, a in ready.items() if by_number(a["engine"]) and a["warm" if _reads_warm(plat, task, a) else "cold_median"]}
        seconds, words = _file_seconds(plat, task, front or ready)
        if not seconds:
            continue
        read = leading(seconds, {k: rows[k]["engine"] for k in seconds}, lambda k: file_of(rows[k]),      # as front_file: an order reads the file in front
                       measured_regularly(rows[keys[0]]["device"]), tried)
        weight = {k: entry and _step_bits(entry) for k, entry in ((k, _bits(a)) for k, a in rows.items())}
        for k, a in rows.items():
            if k not in held and file_of(a) == file_of(rows[read]):
                continue
            what = held.get(k) or ("an earlier file of this model" if k in old else f"a file of this model {why[k]}" if why[k] else
                    "a file of this model that ran with a build of no numbered release" if k not in seconds and not by_number(a["engine"]) else
                    "a file of this model without a reply speed" if k not in seconds else
                    "a file of this model that ran only with a release tried beside the pinned one" if seconds.get(k, math.inf) <= seconds[read] and k in tried and read not in tried else
                    "a file of this model with a number of an older release" if seconds.get(k, math.inf) <= seconds[read] and older_release(a["engine"], rows[read]["engine"]) else
                    "a heavier file of this model" if weight[k] and weight[read] and weight[k] > 1.05 * weight[read] else "a slower file of this model")
            out[k] = arm, dict(a, other_file=f"{what}; the comparison reads {file_of(rows[read])[1] or file_of(rows[read])[0].split('/')[-1]}{words}", replaced=k in old or k in held)
    return out


def files_note(one, other, names):
    """The sentence beside an order of two files whose bits differ or were never read, "" = the same bits. names: of the two runtimes."""
    if bits_apart(one[1], other[1]) == []:
        return ""

    def said(a):
        entry = _bits(a)
        body = entry and entry["groups"]["body"]
        return bits_words(a).replace("body mixed", f"body mixed ({body['bpw']:.1f} on average)") if body else "bits not known"
    return f"the two model files are not alike: {names[0]}'s has {said(one[1])}, {names[1]}'s {said(other[1])}"


HEAVIER_FILE = 1.25     # times the bits a weight that a reply step reads: from here on the words of an order between unlike files say it


# The arms that are a second form of a runtime, another public package of the same maker, and the arm of the first one. Both are one runtime.
SECOND_FORMS = {"mlx-lm": "mlx-swift", "litert-lm-python": "litert-lm"}
FORM_WORDS = {"litert-lm": ("its Swift package", "LiteRT-LM Swift"), "litert-lm-python": ("its Python package", "LiteRT-LM (Python)"),
              "mlx-swift": ("its Swift package", "MLX Swift"), "mlx-lm": ("its Python package", "MLX Python mlx-lm")}
SECOND_FORMS_TSV = os.path.join(ROOT, "methodology", "second-forms.tsv")


@functools.lru_cache(maxsize=4)
def _second_forms(path):
    """The lines of methodology/second-forms.tsv: for which models a second form counts beside the first one."""
    with open(path, encoding="utf-8", newline="") as fh:
        return list(csv.DictReader((x for x in fh if not x.startswith("#")), delimiter="\t"))


def _package_name(engine, mode, with_cache=True):
    """The weekly note already explains the cache when a launch loaded it."""
    name = f"Google's litert-lm-api {engine}"
    return name + (f" (weight cache {'kept' if mode == 'on' else 'none'})" if with_cache else "")


def form_name(arm, a):
    """The name of a number's form with its release, where its runtime has two ("MLX Swift 3.33.0", "MLX Python mlx-lm 0.32.2"), else ""."""
    if mode := a.get("package"):
        return _package_name(a["engine"], mode)
    base = arm.split(" ")[0]
    if base == "litert-lm" or base not in FORM_WORDS:
        return ""
    package = re.search(rf"\b{re.escape(base)} (\d[\w.]*)", a["artifact"])
    tag = package[1] if package else next((x["release"].partition("=")[0] for x in fastest_forms.table() if (commit := x["release"].partition("=")[2]) and (a["engine"] or "").startswith(commit)), (a["engine"] or "")[:12])
    return f"{FORM_WORDS[base][1]} {tag}".strip()


def _one_form(plat, task, line):
    """line as read_files has it -> the same, where a runtime with two public forms is one runtime: a second form that has no line for this model (SECOND_FORMS_TSV) is in no
    order, and of two that count the one with the slower whole task is in none. Its row says which one the comparison reads."""
    groups, out = {}, dict(line)
    for key, (arm, a) in line.items():
        base = arm.split(" ")[0]
        groups.setdefault((SECOND_FORMS.get(base, base), place(plat, arm), a["lab_phone"], size_class(a)), []).append((key, base))
    for (first, where, *_), found in groups.items():
        second = [(k, base) for k, base in found if base != first]
        if not second:
            continue
        name, counted = runtime_name(first), [k for k, base in found if base == first]
        for k, base in second:
            a = line[k][1]
            if any((x["platform"], x["processor"], x["arm"]) == (plat, where, base) and fastest_forms.one_model(x["model"]) == fastest_forms.one_model(_form_model(a)) for x in _second_forms(SECOND_FORMS_TSV)):
                counted.append(k)
            else:
                out[k] = line[k][0], dict(a, other_file=f"another form of {name} ({FORM_WORDS[base][0]}); for this model the comparison reads {FORM_WORDS[first][0]}", replaced=True)
        rows = {k: line[k][1] for k in counted if not line[k][1].get("other_file") and not _not_public(line[k][1])}
        bases = {k: line[k][0].split(" ")[0] for k in rows}
        seconds, words = _task_seconds(plat, task, rows) if len(set(bases.values())) > 1 else ({}, "")
        read = min(seconds, key=lambda k: (seconds[k], bases[k]), default=None)
        for k in rows if read is not None else ():
            if bases[k] != bases[read]:
                out[k] = line[k][0], dict(line[k][1], other_file=f"a slower form of {name} ({FORM_WORDS[bases[k]][0]}); the comparison reads {FORM_WORDS[bases[read]][0]}{words}", replaced=True)
    return out


def _heavier_file(one, other):
    """Which of two files with different bits is the much heavier one for a reply, "" = neither, or one was never read. It says what the files hold, not
    how much of the lead comes from it."""
    entries = [_bits(x[1]) for x in (one, other)]
    bits = [entry and _step_bits(entry) for entry in entries]
    if not all(bits) or max(bits) <= HEAVIER_FILE * min(bits):
        return ""
    name = (one, other)[bits.index(max(bits))][0].split(" ")[0]      # without the release that a line beside the pinned one has in its name: every table says the same words
    return f"the file of {name} is heavier: a reply step reads {max(bits):.1f} bits a weight against {min(bits):.1f}"


def _days(one, other):
    """From one day to another, both as 2026-12-23."""
    return (datetime.date.fromisoformat(other) - datetime.date.fromisoformat(one)).days


def _other_sizes(plat, task, one, other, metric):
    """Why two numbers have no order of the second kind: a file beside the one that the comparison reads (read_files), or two files of one runtime with two sizes.
    Between two runtimes a different size is no reason: the order says the bits of both files (files_note). [] = nothing."""
    a, b = one[1], other[1]
    out = [x["other_file"] for x in (a, b) if x.get("replaced")]
    if not out and _own_files(plat, task, one, other, metric):
        sizes = [size_class(x) for x in (a, b)]
        if None not in sizes and sizes[0] != sizes[1] and _engine(one[0]) == _engine(other[0]):
            out.append(f"the model files are of two sizes ({sizes[0]} bits / {sizes[1]} bits)")
        out += [x["other_file"] for x in (a, b) if x.get("other_file")]
    return list(dict.fromkeys(out))


def _in_turns(a, b):
    """Did the launches of two numbers of one sitting alternate, and the order change from round to round (A B, B A), so that
    neither always ran right after the other? Not one runtime's block and then the other's (interleave-arms). A row that was made
    twice in one night is asked by its first launches: the second time is one block behind them all (build_summary.made_again)."""
    sides = [side for _, side in sorted((t, side) for side, x in enumerate((a, b)) for t in x["launches"] if t not in x.get("launches_again", ()))]
    rounds = [tuple(sides[i:i + 2]) for i in range(0, len(sides), 2)]
    return {(0, 1), (1, 0)} <= set(rounds) and not {(0, 0), (1, 1)} & set(rounds)


# Android CPU threads follow the number the maker names for a phone, or the one a trial of ours chose there.
# ExecuTorch uses phone_settings.threads. With no number in the command ("default"), LiteRT-LM takes 4, ONNX Runtime half the cores.
THREADS = {"litert-lm": ("4", "default"), "llama.cpp": ("4",), "executorch": ("4",), "onnxruntime-genai": ("default",)}
UNSAID = "not recorded"  # build_summary.cpu_setup_of: missing in a record that should have it. "" = an older one, never held to it


def _cores_and_threads(one, other):
    """What an order on an Android phone's CPU needs of the bench itself: the same core mask on both sides, and the number of
    threads set for each engine on that phone. The cores an engine picks by itself are its maker's setting and take no order away: where
    its record shows that it did ("none, picked 4-8"), our mask did not count and is not compared, there or missing. An
    engine that never does and yet ran on others than its mask gives was bound by somebody else (build_summary.cpu_setup_of)."""
    sides = one[1], other[1]
    masks = [sorted({m.split(", ran on ")[0] for m in x["cpu_masks"] if ", picked " not in m}) for x in sides]
    if any(UNSAID in m for m in masks):
        yield "the cores were not recorded", *("cores not recorded" if UNSAID in m else "" for m in masks)
    elif len({m for side in masks for m in side if m}) > 1:
        yield "not started on the same cores", *(" and ".join(
            "no core mask" if m == "none" else f"core mask {m}" if m else "cores not recorded" for m in side) for side in masks)
    held = [[m.split(", ")[1] for m in x["cpu_masks"] if ", ran on " in m] for x in sides]
    if any(held):
        yield "an engine ran on other cores than the bench gave it", *(" and ".join(h) for h in held)
    if any(UNSAID in x["cpu_threads"] for x in sides):
        yield "the number of threads was not recorded", *("threads not recorded" if UNSAID in x["cpu_threads"] else "" for x in sides)
    wrong, chosen = [], False
    for arm, x in (one, other):
        if arm.startswith("executorch"):
            import phone_settings
            right = (str(phone_settings.threads("executorch", "cpu", x.get("device"))),)
            chosen |= x.get("device") in phone_settings.EXECUTORCH_CPU
        else:
            right = next((n for engine, n in THREADS.items() if arm.startswith(engine)), x["cpu_threads"])
        wrong.append(" and ".join("no number of threads" if n == "default" else "1 thread" if n == "1" else f"{n} threads" for n in x["cpu_threads"] if n not in ("", UNSAID, *right)))
    if any(wrong):
        yield ("not the number of threads its maker names for a phone or the one a trial of ours chose there" if chosen else
               "not the number of threads its maker names for a phone"), *wrong


def _phone_cpu_unlike(plat, a, b):
    """What an order on a phone's CPU needs besides the same state: one sitting in turns with two launches a side or more, and
    a nominal start. Android also needs a free clock, or on a lab phone, one held alike. A fall in the clock ceiling during
    a launch can count when the phone started free (cpu-cap-rule)."""
    if a["date"] != b["date"] and a["campaign"] != b["campaign"]:
        yield "measured on different days", f"measured {a['date']}", f"measured {b['date']}"
    elif a["campaign"] != b["campaign"]:
        yield "measured in different sessions", "another set of runs", "another set of runs"
    elif min(len(a["launches"]), len(b["launches"])) >= 2 and not _in_turns(a, b):
        yield "not measured in turns that change direction", "not in turns", "not in turns"
    if min(len(a["launches"]), len(b["launches"])) < 2:
        yield "one side has a single launch", *("one launch" if len(x["launches"]) < 2 else "" for x in (a, b))
    yield from _start_unlike(plat, a, b)


# Only these states are known to leave the processors free. Android starts throttling at status 3 (severe).
COOL = {"ios": {"nominal", "fair"}, "android": {name for status, name in THERMAL_NAMES.items() if status < 3}}
WARM_LAUNCH = "a launch did not start at the heat state nominal"
HOT_RUN = "the phone was already hot when a counted run began"


def _phone_heat(a, b):
    """What the heat takes away: a launch that started warm, a counted pass that began hot. Heat that comes during a launch is the engine's own work, and
    its user gets exactly that speed: order_notes names it."""
    heat = [x.get("start_heat", []) for x in (a, b)]
    warm = sorted({h for states in heat for h in states if h != "nominal"})
    if warm:
        yield (f"{WARM_LAUNCH} ({', '.join(warm)})",
               *(f"heat at the start: {', '.join(h)}" if h and h != ["nominal"] else "" for h in heat))
    if hot := sorted({h for x in (a, b) for h in x.get("hot_start", ())} - set(warm)):
        yield f"{HOT_RUN} ({', '.join(hot)})", "", ""


def _start_unlike(plat, a, b, one_job=True):
    """The start of each launch on a phone's CPU, as _phone_cpu_unlike asks for it."""
    yield from _phone_heat(a, b)
    if plat == "ios":
        return
    starts = [x["cpu_start_drops"] for x in (a, b)]
    if None in starts:
        yield ("the processor's clock at the start was not recorded",
               *("clock at the start not recorded" if s is None else "" for s in starts))
    elif one_job and a["lab_phone"] and b["lab_phone"] and not (len(_lab_jobs(a) | _lab_jobs(b)) == 1 and all(_lab_jobs(a) | _lab_jobs(b))):
        # the phones of one lab differ by up to 1.6 times on the CPU, and each job of a session may run on another one
        yield "not known to be measured inside one job on one phone of the lab", "another job", "another job"
    elif a["lab_phone"] and b["lab_phone"]:
        if max(high for _, high in starts) - min(low for low, _ in starts) > HELD_WITHIN:
            yield ("the lab phone did not hold the processor's clock alike",
                   *(f"clock held at {100 - high:.0f} to {100 - low:.0f} %" for low, high in starts))
    elif max(high for _, high in starts) > START_DROP:
        yield ("the processor's clock was already lowered at the start",
               *(f"clock {high:.0f} % down at the start" if high > START_DROP else "" for _, high in starts))


def unlike_states(plat, task, one, other):
    """The states of two numbers (headline_state) where they are not one and the same known state, else None."""
    states = [headline_state(plat, task, x[1]) for x in (one, other)]
    return None if states[0] == states[1] and states[0] else states


def state_line(plat, task, one, other, metric):
    """Of two numbers timed in two states: (0 or 1, the one in the earlier state; the line that the lead has to be past, in %; the largest effect of that
    difference on record there, in %). widths.state_line has them, from the runs of the program in the earlier state that were timed in both. None = one state, or
    no such runs: then the two have no order."""
    states = unlike_states(plat, task, one, other)
    if not states or not set(states) <= set(widths.STATES):
        return None
    early = min((0, 1), key=lambda n: widths.STATES.index(states[n]))
    arm, a = (one, other)[early]
    line = widths.state_line(plat, a["device"], arm, metric, task, states[early], states[1 - early], a.get("package", False))
    return line and (early, float(line["width_percent"]), float(line["largest_percent"]))


def _state_effect(plat, task, one, other, metric):
    """(least, most) times `one` might have been what it is, had it been timed in the state of `other`: by the line of state_line either way, whichever way the
    runs on record went; (1, 1) in one state, and for the side in the later one; None = not known."""
    if not unlike_states(plat, task, one, other):
        return 1, 1
    if not (line := state_line(plat, task, one, other, metric)):
        return None
    times = 1 + line[1] / 100
    return (1 / times, times) if line[0] == 0 else (1, 1)


@functools.cache
def _litertlm_lengths():
    """LITERTLM_CONTEXT_JSON by sha256, by name, and by name and commit. A name that two files with different answers had says nothing by
    itself; the table then has the commits of the repository at which the name was each of them."""
    if not os.path.exists(LITERTLM_CONTEXT_JSON):
        return {}, {}, {}
    with open(LITERTLM_CONTEXT_JSON, encoding="utf-8") as fh:
        by_sha, by_name, by_commit = json.load(fh), {}, {}
    for entry in by_sha.values():
        repo, name = entry["read_from"].lower().rsplit("/", 1)
        key, found = ("/".join(repo.split("/")[:2]), name), (entry["tokens"], entry["fixed"])
        by_name[key] = None if by_name.get(key, found) != found else found
        by_commit.update(((*key, commit), found) for commit in entry.get("commits", ()))
    return {sha: (e["tokens"], e["fixed"]) for sha, e in by_sha.items()}, by_name, by_commit


@functools.cache
def _revisions(records):
    """The commits of the model repository that the records behind a number name, None among them where one names none."""
    return {((_raw_file(source) or {}).get(key) or {}).get("modelRevision") if source else None for source, key in records} or {None}


def own_length(plat, one):
    """The context length (tokens) that a LiteRT-LM file was built for and runs with, whatever is asked; 0 = it takes the length that is
    asked, None = not on record: no table has the file. 0 for every other engine, and on an NPU, whose files are all built for one length."""
    arm, a = one
    if not arm.startswith("litert-lm") or place(plat, arm) == "NPU":
        return 0
    by_sha, by_name, by_commit = _litertlm_lengths()
    name = _file_name(a)
    found = by_sha.get(a["model_sha256"]) if a.get("model_sha256") else by_name.get(name)
    if not found and not a.get("model_sha256") and name in by_name:
        answers = {by_commit.get((*name, commit)) for commit in _revisions(tuple(a.get("records") or ()))}
        found = answers.pop() if len(answers) == 1 else None
    return found and (found[0] if found[1] else 0)


def _asked_length(a):
    """The one context length (tokens) that the runs of a number were started with, None = none on record, or more than one."""
    return int(float(a["contexts"][0])) if len(a["contexts"]) == 1 and a["contexts"][0] else None


def _runs_longer(plat, one):
    """The length of a LiteRT-LM file that was asked for another one, 0 = there is none, None = not on record (own_length)."""
    asked, own = _asked_length(one[1]), own_length(plat, one)
    return own if own is None or asked and own != asked else 0


def context_note(plat, one):
    """What a row says of its context length where the length asked for is not, or may not be, the one it ran with."""
    own, asked = _runs_longer(plat, one), _asked_length(one[1])
    if own:
        return f"asked for a context of {asked:,} tokens, runs with {own:,}: its file is built for that length"
    return "the file's own context length is not on record" if own is None else ""


def context_words(plat, task, one):
    """The context length of a number for its row, as the engine made it: the summary has the length that was asked for, a LiteRT-LM file
    built for one length runs with that one (own_length), and llama.cpp
    rounds it up (LLAMA_CONTEXT_STEP), 672 to 768. MLX's cache grows with the text, and so does Core AI's on the GPU: its engine there
    (coreai-pipelined) takes only a model file whose cache has no fixed length, starts at 256 tokens and doubles it, and is not told the length
    that was asked for. llama-bench makes its context from the token counts. They hold what the work needs, and have no length of
    their own to compare."""
    if _as_needed(plat, task, one[0]):
        return "context as the work needs it"
    tokens = reserved_tokens(plat, task, one)
    if tokens is None:
        return "context length not recorded" if not any(one[1]["contexts"]) else "more than one context length"
    return f"context of {tokens:,} tokens"


def cache_grows(arm):
    """Does this engine's cache grow with the text? Then the length that was asked for says nothing of its numbers."""
    return arm.startswith(("mlx-swift", "mlx-lm")) or arm.split(" ")[0] == "core-ai"


def _as_needed(plat, task, arm):
    return (cache_grows(arm)
            or arm.startswith("llama.cpp") and plat in ("android", "windows") and task.startswith(PROTOCOL_TASK_PREFIX))


def reserved_tokens(plat, task, one):
    """The length behind a number, None where the cache grows or the length is missing. For a file of unknown length only the request is known."""
    arm, a = one
    if _as_needed(plat, task, arm):
        if arm.startswith("llama.cpp") and (match := re.fullmatch(r"native-benchmark-(\d+)x(\d+)", task)):
            return _asked_length(a) or sum(map(int, match.groups()))      # llama-bench (§17) where the summary left context_tokens empty
        return None
    tokens = own_length(plat, one) or _asked_length(a)
    if tokens and arm.startswith("llama.cpp"):
        return math.ceil(tokens / LLAMA_CONTEXT_STEP) * LLAMA_CONTEXT_STEP
    return tokens


def _made_for_one_length(plat, arm):
    """Are the model files of an arm made for one context length, all of them? NPU files are, and ExecuTorch's .pte files."""
    return place(plat, arm) == "NPU" or arm.startswith("executorch")


def _file_fixes_context(plat, one):
    """Does the context length of a number come from its model file? Also where a LiteRT-LM file ran with another length than was asked for."""
    return _made_for_one_length(plat, one[0]) or bool(_runs_longer(plat, one))


@functools.cache
def _reserved_lines():
    with open(RESERVED_CONTEXT_JSON, encoding="utf-8") as fh:
        return json.load(fh)["lines"]


def _reserved_line(plat, one, metric):
    """The first line of RESERVED_CONTEXT_JSON for an engine on a platform, in a place and for a metric, None = nobody has measured or read it."""
    return next((x for x in _reserved_lines() if x["engine"] == _engine(one[0]) and plat in x["platforms"] and metric in x["metrics"]
                 and x.get("place") in (None, place(plat, one[0]))
                 and ("device" not in x or x["device"] == device_name(one[1].get("device", "")))), None)


def _length_effect(plat, task, one, other, metric):
    """(least, most) times `one` might have been what it is, had its engine reserved the context length of `other`, where one of the two
    is a LiteRT-LM file that ran with another length than was asked for, or may have: (1, 1) = nothing changes, None = nobody has
    measured it, and then neither runtime is called faster (_own_files). In every other pair (1, 1): unlike() compares the lengths."""
    longer = [_runs_longer(plat, x) for x in (one, other)]
    if longer == [0, 0] or longer[0] == longer[1] is not None:
        return 1, 1
    if 0 not in longer:       # two LiteRT-LM files: one file has one length, on record or not
        a, b = one[1], other[1]
        return (1, 1) if _file_name(a) == _file_name(b) and a.get("model_sha256") == b.get("model_sha256") else None
    if longer[0] != 0:        # the other one is what might move
        return (1, 1) if _length_effect(plat, task, other, one, metric) else None
    if longer[1] and context_words(plat, task, one) == context_words(plat, task, other):
        return 1, 1
    line = _reserved_line(plat, one, metric)
    least, most = line["times"] if line else (None, None)
    if not least or 1 / RESERVED_SAME <= least and most <= RESERVED_SAME:
        return (1, 1) if least else None
    words, its = context_words(plat, task, one), longer[1]
    mine = int(words.split()[2].replace(",", "")) if words.startswith("context of ") else 0
    if not mine or not its or max(mine, its) / min(mine, its) > line.get("longer", math.inf):      # a cost measured over less says nothing here
        return None
    return (min(1, least) / LENGTH_ROOM, most) if its > mine else (1 / max(1, most), LENGTH_ROOM / min(1, least))


def _asked_lengths(plat, task, one, other):
    """The context lengths (tokens) of two numbers whose engines were asked for different ones; (0, 0) = they are alike, or one is not on record,
    is what the work needs, or belongs to the model file (_own_files)."""
    words = [context_words(plat, task, x) for x in (one, other)]
    if words[0] == words[1] or not all(w.startswith("context of ") for w in words) or any(_file_fixes_context(plat, x) for x in (one, other)):
        return 0, 0
    return tuple(int(w.split()[2].replace(",", "")) for w in words)


def _any_length(plat, one, metric):
    """Is a number the same whatever context length its engine reserves (RESERVED_CONTEXT_JSON: measured, or read in its code)?"""
    line = _reserved_line(plat, one, metric)
    return bool(line) and 1 / RESERVED_SAME <= (line["times"][0] or 0) and line["times"][1] <= RESERVED_SAME


def _reserve_effect(plat, task, one, other, metric):
    """How many times worse a number might be beside `other`, had both engines reserved one context length; None = nobody knows. Either length will do, and what
    RESERVED_CONTEXT_JSON has of either engine: 1 where one of the two is as fast at any length. The longer one itself: 1 where a longer length was
    never seen to make one of the two faster, else as many times as it was. The shorter one: what a longer length was measured to cost, and a tenth (LENGTH_ROOM), or without a
    measurement at most as many times as the lengths differ, on a CPU 1.4 times that (LENGTH_COST): an engine that reads its whole reserved context at every step has so much more to read."""
    mine, its = _asked_lengths(plat, task, one, other)
    if mine == its or any(_any_length(plat, x, metric) for x in (one, other)):
        return 1
    lines = [x for x in (_reserved_line(plat, y, metric) for y in (one, other)) if x]
    if mine > its:
        gain = min((x["times"][1] for x in lines), default=None)
        return gain and (1 if gain <= RESERVED_SAME else gain)
    return min([its / mine * (LENGTH_COST_CPU if place(plat, one[0]) == "CPU" else LENGTH_COST),
                *(max(1, LENGTH_ROOM / x["times"][0]) for x in lines if x["times"][0] and x.get("longer", math.inf) >= its / mine)])


def _length_unknown(plat, task, one, other, metric):
    """Why two numbers have no order for their context lengths, "" = that is no reason: the better one had the longer length, and of neither engine it is known whether a longer one helps it."""
    values = [ordered_number(plat, task, x, metric) for x in (one, other)]
    if None in values or values[0] == values[1]:
        return ""
    ahead, behind = (one, other) if (values[0] > values[1]) == metric.endswith("_tps") else (other, one)
    if _reserve_effect(plat, task, ahead, behind, metric) is not None:
        return ""
    return _whys([("not the same context length", *(context_words(plat, task, x) for x in (one, other)))])[0] + (
        f", and nobody has measured whether the longer one makes {runtime_name(ahead[0])} faster: a run of it at both lengths would tell")


def _length_words(plat, task, one, other, metric, names):
    """What an order says of a LiteRT-LM file that ran with another length than was asked for: why the order holds all the same."""
    for who, x, y in ((0, one, other), (1, other, one)):
        own, line = _runs_longer(plat, x), _reserved_line(plat, y, metric)
        if own and line and own_length(plat, y) == 0 and context_words(plat, task, x) != context_words(plat, task, y):
            says = (line["says"] + " (" + line["how"] + ")").format(name=names[1 - who], own=f"{own:,}", asked=f"{_asked_length(y[1]) or _asked_length(x[1]):,}")
            return f"; the file of {names[who]} is built for {own:,} tokens and runs so; {says}"
    return ""


def same_start(plat, arm, a, b):
    """Did two numbers of one runtime start under the same clock ceiling? On a phone's CPU it decides a part of the speed: all
    starts within START_DROP points, on a lab phone, which holds it down, within HELD_WITHIN. Where a record does not say, a
    lab phone's numbers count as alike in one set of runs only; elsewhere nothing is said against them."""
    starts, lab = [x["cpu_start_drops"] for x in (a, b)], a["lab_phone"] or b["lab_phone"]
    if not _on_phone_cpu(plat, arm):
        return True
    if None in starts:
        return not lab or a["campaign"] == b["campaign"]
    apart = max(high for _, high in starts) - min(low for low, _ in starts)
    return apart <= (HELD_WITHIN if lab else START_DROP)


def slowed_start(plat, arm, a, b, one_job=True):
    """Why the starts of two numbers of one runtime keep a change of its version from being called, "" where they do not: on a
    phone's CPU every launch needs the start that an order of two runtimes needs there (_start_unlike). One version with one file
    gave 24.4, 18.4 and 19.2 tok/s there within 50 minutes. one_job=False: numbers of two days, which a lab measures in two jobs;
    what its phones do to a number is in the moves that changed.py has counted there."""
    return next((why for why, _, _ in _start_unlike(plat, a, b, one_job)), "") if _on_phone_cpu(plat, arm) else ""


def weekly_mac(a):
    return re.fullmatch(r"\d{4}-\d\d-\d\d-cloud-[^/]+-this-mac(?:-r\d+)?-mac", os.path.basename(a.get("campaign") or ""))


def rank_files(a, b):
    """The Mac week compares each runtime's own file within one set of runs."""
    return a.get("campaign") == b.get("campaign") and bool(weekly_mac(a))


def rankable_files(a, b):
    return rank_files(a, b) or same_bits(a, b)


def same_bits(a, b):
    """Do the model files of two numbers have the same bits, as an order reads them (bits_apart)? No where one is not known."""
    apart = bits_apart(a, b)
    return apart is not None and not apart


def reply_counted(rows):
    """Whether the reply's length of one of these device-runs.csv rows was counted afterwards from the stored reply, so that it can be
    a few tokens off. .get: older summaries."""
    return any((r.get("gen_tokens_from") or "").startswith("counted") for r in rows)


DRAFTER_WORDS = {"on": "with a helper model", "adaptive": ADAPTIVE_WORDS, "off": "without a helper model, the likeliest token each time", None: "without a helper model"}
def prompts_unlike(n, m):
    """Are two token counts of one prompt so far apart that the runtimes did not read the same text (PROMPT_TOKENS_APART)?"""
    tokens, percent = PROMPT_TOKENS_APART
    return abs(n - m) > max(tokens, min(n, m) * percent / 100)


def _text_effect(plat, one, beside, metric):
    """(how many times worse, how many times better) a number might be, had its runtime read the longer prompt of `beside`: the same question with
    more around it (FRAME_TOKENS). A prompt speed grows by at most the ratio of the lengths, for a part of the time is the same for every length, and falls
    by OVER_RATIO at most; a reply slows by REPLY_LOSS. A first token comes later by at most that ratio rounded up, and OVER_RATIO: an engine may read a prompt in steps of one length, and 33 tokens
    are two steps of 32. No bound is known where a file has prompt graphs of several lengths (PROMPT_GRAPHS). (1, 1) for the longer prompt itself: with less
    to read it would only be better in the first token and the reply, and no faster in the prompt."""
    (arm, a), (_, b) = one, beside
    mine, its = a["prompt_tokens"], b["prompt_tokens"]
    if not (mine and its and mine < its and prompts_unlike(mine, its)):
        return 1, 1
    open_end = _engine(arm) == "onnxruntime-genai" and place(plat, arm) == "CPU"
    if metric == "prefill_tps":
        return math.inf if open_end else OVER_RATIO, its / mine
    if metric == "ttft_ms":
        return math.inf if open_end or _engine(arm) in PROMPT_GRAPHS else math.ceil(its / mine) * OVER_RATIO, 1
    return 1 + REPLY_LOSS.get((plat, place(plat, arm)), math.inf) * (its - mine) / 1e4, 1


def _different_windows(plat, a, b):
    """Two Apple text records can name different intervals even in the same program."""
    return plat in ("mac", "ios") and a["ttft_clock"] and b["ttft_clock"] and a["ttft_clock"] != b["ttft_clock"]


def unlike(plat, task, one, other, metric="decode_tps"):
    """What was not alike when two numbers were timed: [(why, the words of one, the words of the other)], [] = all alike."""
    (arm, a), (other_arm, b) = one, other
    out, states = [], [headline_state(plat, task, x) for x in (a, b)]
    if a["lab_phone"] != b["lab_phone"]:
        out.append(("one of the two phones is in a device lab: another phone", *("a phone in a device lab" if x["lab_phone"] else "" for x in (a, b))))
    halves = [drafter_of(x) for x in (arm, other_arm)]
    if halves[0] != halves[1]:
        out.append(("the two sides differ in how they use a helper model that guesses the next tokens"
                    if any(half in ("on", "adaptive") for half in halves)
                    else "one side took the likeliest token each time (the half without a helper model of a pair), the other as its file says",
                    *(DRAFTER_WORDS[half] for half in halves)))
    told = ["" if x.get("every_reply") else headline_reply(plat, task, x, "told") for x in (a, b)]
    if any(told):
        out.append((run_flags.told_kind(told), *told))
    if states[0] != states[1] or not states[0]:
        out.append(("not timed in the same state", *(s or "state not recorded" for s in states)))
    if metric == "decode_tps" and a["empty_context"] != b["empty_context"]:
        out.append(("the reply did not start at the same place",
                    *("reply from an empty context" if x["empty_context"] else "reply after the prompt" for x in (a, b))))
    ended = [headline_reply(plat, task, x, "stopped") for x in (a, b)]
    for key, what in (("prompt_tokens", "prompt"), ("gen_tokens", "reply")):
        counts = a[key], b[key]
        words = [f"{what} of {n:.0f} tokens" + (" (counted)" if what == "reply" and x["reply_counted"] else "") if n else ""
                 for n, x in zip(counts, (a, b))]
        if key == "gen_tokens" and metric == "decode_tps" and any(ended):
            # a decode speed over a short reply, or one past its limit, is held against no other, not even one over a reply as long
            out.append(("a reply was longer than its task allows" if any("longer than" in e for e in ended) else "a reply ended before its token limit",
                        *(e or said for e, said in zip(ended, words))))
        elif all(counts) and (prompts_unlike(*counts) if what == "prompt" else max(counts) - min(counts) > REPLY_TOKENS_APART):
            out.append((OTHER_PROMPT if what == "prompt" else "the reply had not the same number of tokens", *words))
    if a["wordings"] != b["wordings"] or len(a["wordings"]) > 1:
        out.append((OTHER_WORDING, _wording(a), _wording(b)))
    # rows of before that day keep their orders among themselves
    old = [x["older_way"] and y["names_its_state"] for x, y in ((a, b), (b, a))]
    # Only MLX can still use the earlier method in a program that records its pass state.
    if any(old) and a["names_its_state"] and b["names_its_state"]:
        out.append(("one side read the prompt in a step that our program set, the usual rows read it in MLX's own steps",
                    *("prompt step set by our program" if x else "" for x in old)))
    elif any(old):
        out.append(("one side was measured by the Mac and iPhone program of before 23 December 2026, which ran it another way",
                    *("measured by the program of before 23 December 2026" if x else "" for x in old)))
    contexts = [context_words(plat, task, x) for x in (one, other)]
    # a length that a model file was made for belongs to the file (_own_files)
    of_file = place(plat, arm) == place(plat, other_arm) and any(_file_fixes_context(plat, x) for x in (one, other))
    if not of_file and "context as the work needs it" not in contexts and (
            contexts[0] != contexts[1] or not contexts[0].startswith("context of ")):
        if not all(c.startswith("context of ") for c in contexts):      # two lengths on record are part of the span (_reserve_effect)
            out.append(("the context length was not recorded", *contexts))
    # .get, here and below: arm_row names these two only once their own rules are in
    means = [x.get("bench_other") or "" for x in (a, b)]
    if means[0] != means[1]:
        out.append(("not the same kind of number", *(m or "one counted pass" for m in means)))
    if _on_phone_cpu(plat, arm) and _on_phone_cpu(plat, other_arm):
        out += _phone_cpu_unlike(plat, a, b)
        if plat == "android":
            out += _cores_and_threads(one, other)
    if plat == "ios" and any(x["start_battery"] is not None for x in (a, b)):
        out.append(("a run started with less than 20 % of the battery",
                    *("" if x["start_battery"] is None else f"battery at the start: {x['start_battery']} %" for x in (a, b))))
    if any(x["sampled"] for x in (a, b)):
        out.append(("tokens drawn at random",
                    *(f"tokens drawn at temperature {' and '.join(x['sampled'])}" if x["sampled"] else "" for x in (a, b))))
    early = [bool(x.get("prompt_clock_early_n")) for x in (a, b)]
    if early[0] != early[1]:
        out.append((WRONG_CLOCK, *("wrong clock" if e else "" for e in early)))
    clocks = [x["first_token_clock"] for x in (a, b)]
    if metric == "ttft_ms" and clocks[0] == clocks[1] and _different_windows(plat, a, b):
        clocks = [x["ttft_clock"] for x in (a, b)]
    if metric == "ttft_ms" and clocks[0] != clocks[1]:
        out.append(("the first token was not timed by the same clock", *(f"timed by {c}" for c in clocks)))
    return out


def _record_conditions(a, key="records"):
    """The conditions of the records behind a number, as far as this clone has them."""
    files = [(_raw_file(source) or {}).get(record) or {} for source, record in a.get(key, ()) if source]
    return [d.get("conditions") or {} for d in files]


def _commands(a):
    """The engine's command of every launch of a number, "" for a record that is not here or names none."""
    files = [(_raw_file(source) or {}).get(key) or {} for source, key in a["records"] if source]
    return [str((d.get("conditions") or {}).get("engineCommand") or "") for d in files]


def _asked(plat, task, arm, a, metric):
    """The open question about a number (with_questions), and beside it what the clock of a prompt speed leaves open: a number
    without a speed by that clock (the short chat's some 20 tokens are too few for one) is held against nothing; its time to the
    first token is what can be compared. A faster public form that was measured here is a question by default (form_answer); a line that says what
    llama.cpp's Q4_0 file was measured to give ("llama_file") is about the same work, so of those two the larger gain counts. What a form gives
    where nobody measured it is no question but a sentence beside the number (form_notes, _untried_file)."""
    asked = a.get("open", {}).get(metric) or {}
    if (form := form_answer(plat, task, (arm, a), metric)).factor > 1:
        # an order asks for 5 % on top of every size; over our own build, where the maker has a faster package, for PACKAGE_ROOM
        known, by = asked.get("times", 1), form.factor * (form_answers.PACKAGE_ROOM / (1 + APART / 100) if _by_package(form) else 1)
        asked = {**asked, "times": None if known is None else max(known, by) if asked.get("llama_file") else known * by,
                 "words": [*asked.get("words", []), f"another public form of {runtime_name(arm)} {_form_size(form)}"]}
    if metric == "prefill_tps" and a["prompt_words"]:
        asked = {**asked, "words": [*asked.get("words", []), *a["prompt_words"]], **({"times": None} if a["prefill_ordered"] is None else {})}
    if metric == "ttft_ms" and a["ttft_clock"] == prompt_clock.PACKAGE_PROMPT:
        return {**asked, "times": None, "words": [*asked.get("words", []), prompt_clock.NO_START]}
    if metric == "ttft_ms" and a["ttft_words"]:
        asked = {**asked, "words": [*asked.get("words", []), *a["ttft_words"]], **({"times": None} if a["ttft_ends"] is None else {})}
    return asked


# Something may be faster and nobody has measured by how much: that takes no order away, it is said beside the number and behind the order
UNTRIED_FILE = "llama.cpp may run faster here with a Q4_0 file; how much has not been measured"
UNTRIED_MARK = "⚠ not tried with a Q4_0 file"      # the same in a table's cell


def _untried_file(plat, arm, a):
    """UNTRIED_FILE for a number of llama.cpp on a phone's CPU with another model file, "" where it ran that file or a line of a questions file
    says what the file was measured to give ("llama_file")."""
    other = arm.startswith("llama.cpp") and _on_phone_cpu(plat, arm) and "q4_0" not in a["model_file"].lower()
    return UNTRIED_FILE if other and not any(q.get("llama_file") for q in a.get("open", {}).values()) else ""


def _whys(found):
    """What unlike() found as phrases a reader can see: "not timed in the same state (first pass / after a full pass)"."""
    return [why + (f" ({mine} / {others})" if mine and others and mine != others else "") for why, mine, others in found]


def _engine(arm):
    """The engine of an arm, whatever it runs on: "litert-lm" for litert-lm-gpu and litert-lm-cpu-xnnpack."""
    return re.sub(r"(-(cpu|gpu|igpu|npu|ane|cuda|vulkan|webgpu|metal|mlx|xnnpack|ynnpack))+$", "", arm.split(" ")[0])


def settled(plat, task, line):
    """line: {key: (arm, arm_row result)}, every number of one comparison -> the same, as its orders are read. A number whose
    reply repeats itself or is off the question is in none (unlike). Where several engines ran the model and the same reason
    stands beside every number, the model does it, so their order stands, and the rows say so."""
    told = {run_flags.reason_words(headline_reply(plat, task, a, "told")) for _, a in line.values()}
    if len(told) != 1 or not told < set(run_flags.SAID.values()) or len({engine_of(plain_arm(arm)) for arm, _ in line.values()}) < 2:
        return line     # "(2 of 4 runs)" is not every one
    return {key: (arm, dict(a, every_reply=True)) for key, (arm, a) in line.items()}


def unlike_marks(plat, task, line):
    """line: {key: (arm, arm_row result)}, the numbers of one comparison -> {key: mark}. A number that was not timed like
    every other one says its own part, "≠ first pass"; "" where nothing differs, or where there is one number."""
    out, line = {}, settled(plat, task, line)
    for key, one in line.items():
        words = dict.fromkeys(mine for k, other in line.items() if k != key for _, mine, _ in unlike(plat, task, one, other) if mine)
        out[key] = f"≠ {', '.join(words)}" if words else ""
    return out


def pair_mark(plat, task, one, other):
    """What follows a ratio of two numbers: " (≠ first pass / after a start-up run)", or "" where they were timed alike."""
    words = "; ".join(f"{mine} / {others}" if mine and others and mine != others else why
                      for why, mine, others in unlike(plat, task, one, other))
    return f" (≠ {words})" if words else ""


def ordered_number(plat, task, one, metric):
    """The number of a row that an order is read from, None = none. Where only an average reply step is known, that is the sure end."""
    if metric in one[1].get("average_step", {}):
        return one[1]["average_step"][metric]
    key = {"prefill_tps": "prefill_ordered", "ttft_ms": "ttft"}.get(metric) or ("warm" if _reads_warm(plat, task, one[1]) else "cold_median")
    return one[1][key]


def _of_each_launch(end, passes, metric):
    """An end of a number (_ends) where the device slowed down within the launches: with one pass of each launch, its last counted or its
    best one, for the number and its range. passes: their (middle, lowest, highest) as multiples of the number's speed (slowed_down)."""
    (value, runs), (middle, lowest, highest) = end, passes
    if metric == "ttft_ms":     # a speed turned round
        middle, lowest, highest = 1 / middle, 1 / highest, 1 / lowest
    return value * middle, runs and [value * lowest, value * highest, runs[2]]


WARM_START_C = 3    # °C: what less than that costs lies inside the line of an order
WARM_WORDS = "the slower side started warmer"


def _warmer_by(plat, one, beside):
    """How many °C warmer the launches of a number on an Android phone's CPU began than those of `beside`, by the middle one of each. 0: by less than WARM_START_C, not on
    record, or the launches of one side began as far apart from each other as the two sides did: then the middle ones say no more than which launch was the middle one."""
    if plat != "android" or not (_on_phone_cpu(plat, one[0]) and _on_phone_cpu(plat, beside[0])):
        return 0
    mine, its = (_start_temperatures(tuple(x[1]["records"])) for x in (one, beside))
    more = statistics.median(mine) - statistics.median(its) if mine and its else 0
    return more if more >= WARM_START_C and more > max(x[-1] - x[0] for x in (mine, its)) else 0


def _warm_start_effect(plat, one, beside, metric):
    """How many times better a number might have been, had its launches begun as cool as those of `beside`, by what a launch so much warmer was measured to
    lose (WARM_START_TSV); 1 = they did, None = nobody has measured it on this phone."""
    if not (more := _warmer_by(plat, one, beside)):
        return 1
    loss = [percent for start, percent in _warm_start_lines(WARM_START_TSV).get((shown_device(one[1]["device"]), metric), ()) if start <= more]
    return None if not loss else 1 + loss[-1] / 100 if metric == "ttft_ms" else 1 / (1 - loss[-1] / 100)


def _warm_start_words(plat, behind, ahead, metric, name=""):
    """How many °C the slower side started warmer and what that was measured to cost, "" = it did not."""
    if not (more := _warmer_by(plat, behind, ahead)):
        return ""
    cost = _warm_start_effect(plat, behind, ahead, metric)
    return f"{WARM_WORDS} ({name or runtime_name(behind[0])}, by {more:.0f} °C), and " + (
        "what that costs on this phone was not measured" if cost is None else f"9 of 10 rows measured here lost no more than {100 * (cost - 1 if metric == 'ttft_ms' else 1 - 1 / cost):.0f} % by that")


def _warm_start_unknown(plat, task, one, other, metric):
    """_warm_start_words where the side that is behind started warmer and no size of that is known on this phone, else ""."""
    values = [ordered_number(plat, task, x, metric) for x in (one, other)]
    if None in values or values[0] == values[1]:
        return ""
    behind, ahead = (one, other) if (values[0] < values[1]) == metric.endswith("_tps") else (other, one)
    return _warm_start_words(plat, behind, ahead, metric) if _warm_start_effect(plat, behind, ahead, metric) is None else ""


def _heat_effect(plat, one, other):
    """How many times better either of two numbers might be, had the machine not been hot from the other one's runs: 1 = the files are small or
    the runs took turns, None = not known. HEAVY_COST was seen on a Mac's GPU. A phone's CPU asks for turns itself (_phone_cpu_unlike)."""
    where = place(plat, one[0])
    if where != place(plat, other[0]) or _on_phone_cpu(plat, one[0]) or {_heavy(plat, one), _heavy(plat, other)} == {False}:
        return 1
    if one[1]["campaign"] == other[1]["campaign"] and _in_turns(one[1], other[1]):
        return 1
    return HEAVY_COST if (plat, where) == ("mac", "GPU") else None


def _heat_words(plat, one, other):
    return (("a model of 12 GB or more heats the machine" if True in (_heavy(plat, one), _heavy(plat, other)) else
             "the size of a model file is not known, and a large one heats the machine") + ", and these were not measured in turns that change direction")


# LiteRT-LM on the graphics card of a Windows laptop: rows of before the four passes a launch keep its second pass alone. How many times as fast the middle one of passes 2 to
# 4 replied, at most: three launches a model that found the engine's caches, 23 December 2026, 1,024 tokens in and 256 out. A model that is not here takes the largest.
SECOND_PASS_ALONE = {"Qwen3 0.6B": 1.044, "Qwen3 1.7B": 1.0, "Qwen3 4B": 1.0, "Gemma 4 E2B": 1.005, "Gemma 4 E4B": 1.005}


def _second_pass_effect(plat, one, metric):
    """How many times as fast a reply might have been, had the middle one of several passes counted and not the second pass alone (SECOND_PASS_ALONE); 1 = nothing known."""
    arm, a = one
    if (plat, place(plat, arm), _engine(arm), metric) != ("windows", "GPU", "litert-lm", "decode_tps") or a["names_pass"]:
        return 1
    return {_one_model(k): v for k, v in SECOND_PASS_ALONE.items()}.get(_one_model(logical_model(a["model_id"]).split(" (")[0]), max(SECOND_PASS_ALONE.values()))


def clock_ends(a, metric, shown, earlier=False):
    """The slow and fast ends of the clock alone, before allowances for other conditions.
    An earlier state can take the prompt up to the rate the engine reported."""
    if metric == "prefill_tps":
        low, high, engines = a["prompt_ends"]
        return low, engines if earlier else high
    if metric == "ttft_ms" and a["ttft_ends"]:
        return a["ttft_ends"]
    return shown, shown


PROMPT_COST = "LiteRT-LM read one repeated token here, and with a text its place could be another one"


def repeated_token_gain(plat, task, one, metric):
    """How many % faster LiteRT-LM may have read its repeated token than a text (widths.prompt_line). 0 for every other number, and where nobody measured it."""
    arm, a = one
    if (metric not in ("prefill_tps", "ttft_ms") or not task.startswith(PROTOCOL_TASK_PREFIX) or engine_of(arm) != "litert-lm"
            or a.get("ignore_prompt_cost") or reads_text(a) or one_token_prompt(task, arm, a, metric)):
        return 0
    return widths.prompt_line(plat, a["device"], arm, metric, task, a.get("package", False))


def prompt_allowance(plat, task, one, other, metric):
    """The gain to take off the slow end of a repeated-token number beside a text or random tokens. So a lead or a tie has to hold without it. A loss can only grow."""
    alike = engine_of(other[0]) == "litert-lm" and not reads_text(other[1])
    return 0 if alike else repeated_token_gain(plat, task, one, metric)


def _ends(plat, task, one, metric, beside=None, sized=False, few=False, in_lead=False):
    """One number as ((value, [lowest, highest, count] of its runs), the same at its worst, the same at its best), where
    worst and best are how far an open question (with_questions), the state of the number it stands `beside`
    (_state_effect), its longer prompt (_text_effect), a device that slowed down within the launches (_of_each_launch), and for a prompt speed or a first token its clock (prompt_clock.of_runs, first_token) let it truly be; None = no number, or one that is
    held against nothing. sized: only what has a size; an effect without one (0 or infinite) is left out. few: the launches with other programs beside them count as
    the worst and the best that a launch can be (arm_row, few_beside), in the place of what so much other work was seen to cost.
    in_lead: held_back already includes the middle's loss in the required lead. Apply it only once."""
    arm, a = one
    value, runs, asked = ordered_number(plat, task, one, metric), a["ranges"][metric], _asked(plat, task, arm, a, metric)
    if value is None or asked.get("times", 1) is None:
        return None
    if metric in a.get("average_step", {}):
        runs = clock_ends(a, metric, (value, runs))[1][1]
    least, most = beside and _state_effect(plat, task, one, beside, metric) or (1, 1)
    shorter, longer = beside and _length_effect(plat, task, one, beside, metric) or (1, 1)     # the context length of the other side

    def at(times, end):
        by, (middle, span) = times if metric.endswith("_tps") else 1 / times if times else math.inf, end
        return middle * by, span and [span[0] * by, span[1] * by, span[2]]
    shown = value, runs
    low, high = clock_ends(a, metric, shown, most > 1)
    if few:         # the middle one alone: its lowest and its highest launch stay those that were timed
        found = a["few_beside"][metric]["ends"]
        low, high = (found[0], low[1]), (found[2 if metric == "prefill_tps" and most > 1 else 1], high[1])
    if metric in a.get("pass_limits", {}) and (not beside or not unlike_loads(a, beside[1])):
        cost, fastest = a["pass_limits"][metric]
        middle, span = high
        if not in_lead:
            if cost is not None:
                middle = at(1 + cost / 100, high)[0]
            elif not sized:
                middle = 0 if metric == "ttft_ms" else math.inf
        if span and fastest:
            slow, fast, count = span
            span = [min(slow, fastest), fast, count] if metric == "ttft_ms" else [slow, max(fast, fastest), count]
        high = middle, span
    if early := _hidden_tag_ms(plat, task, one, beside, metric):
        middle, span = high
        high = middle - early, span and [span[0] - early, span[1] - early, span[2]]
    slower, faster = beside and _text_effect(plat, one, beside, metric) or (1, 1)     # the longer prompt of the other side
    heat, reserve = (_heat_effect(plat, one, beside) or 1, _reserve_effect(plat, task, one, beside, metric) or 1) if beside else (1, 1)
    warm = beside and _warm_start_effect(plat, one, beside, metric) or 1
    if beside and not few and high[1] and place(plat, arm) == "CPU" and a.get("beside_read") != LOAD_READ and not unlike_loads(a, beside[1]) and (cost := beside_cost(plat, one, metric)):
        middle, (slowest, fastest, count) = high
        high = middle, [slowest, fastest * (1 + cost / 100), count] if metric.endswith("_tps") else [slowest / (1 + cost / 100), fastest, count]
    alone = _second_pass_effect(plat, one, metric) if beside and _engine(beside[0]) != _engine(arm) else 1
    if beside and (percent := prompt_allowance(plat, task, one, beside, metric)):
        slower *= 1 + percent / 100
    # Drawing can only cost time. Allow for it only on the side that is behind.
    # With both sides drawing there is no difference of this kind.
    if beside and a.get("sampler") and not beside[1].get("sampler"):
        rival = ordered_number(plat, task, beside, metric)
        if rival is not None and (value < rival if metric.endswith("_tps") else value > rival):
            cost = widths.sampler_line(plat, a["device"], arm, metric, task) / 100
            if metric == "decode_tps":
                faster *= 1 + cost
            elif reply := ordered_number(plat, task, one, "decode_tps"):
                # The prompt and the wait for the first token include just one draw.
                middle, span = high

                def saved(v):
                    return _charged(v, a, metric, -cost / reply)
                high = saved(middle), span and [saved(span[0]), saved(span[1]), span[2]]
    if sized:
        least, most, shorter, longer, slower, faster, heat, reserve = (1 if x in (0, math.inf) else x for x in (least, most, shorter, longer, slower, faster, heat, reserve))
    if metric in a["slowed"]:
        _, best, last = a["slowed"][metric]
        low, high = _of_each_launch(low, last, metric), _of_each_launch(high, best, metric)
    return at(1, shown), at(min(least, 1) * min(shorter, 1) / asked.get("worse", 1) / slower / reserve, low), at(max(most, 1) * max(longer, 1) * asked.get("times", 1) * faster * heat * warm * alone, high)


@functools.cache
def _sittings_differ():
    return _other_sittings(SITTINGS_DIFFER_JSON)


def sets_apart(device, where, task, first, metric):
    """(the largest difference between two sets of runs of one row on this device, in % of the smaller number, how many pairs of sets
    were counted at least): devices/sittings-differ.json. None where nobody counted it. first: of the first pass of a process, or of a later one."""
    row = _sittings_for(device).get((device, where, task, "first" if first else "counted"), {})
    return (row[metric], row["pairs"]) if metric in row else None


@functools.cache
def _disturbed_runs(path):
    if not os.path.isfile(path):    # a small tree without the table
        return {}
    with open(path, encoding="utf-8", newline="") as fh:
        return {(r["campaign"], r["place"]): r["why"] for r in csv.DictReader(fh, delimiter="\t")}


# A look at the programs beside a run misses those that live only a moment: from then on up to 14 of a Mac's 16 cores were busy where it saw less than one
LOAD_SINCE = "2026-12-22T13:00"
LOAD_UNKNOWN = "how busy the computer was is not known"


def unlike_loads(a, b):
    """The list of programs and the whole machine cannot say which of two runs was busier."""
    return load_read(a.get("beside_read")) != load_read(b.get("beside_read"))


def _load_unread(r):
    """Does a run on a Mac's CPU, since LOAD_SINCE, say of the work beside it only what a look at the programs saw (beside_read)? A report of `./bench compare` stays as it is."""
    return (r.get("platform") == "mac" and place("mac", r["runtime"]) == "CPU" and (r.get("timestamp") or "") >= LOAD_SINCE
            and (r.get("beside_read") != LOAD_READ or fnum(r.get("beside_cores")) is None) and "-compare-" not in os.path.basename(r.get("campaign") or ""))


def _disturbed(plat, arm, a):
    """Why the numbers of a set of runs have no order: its line in DISTURBED_RUNS_TSV, or that nothing says how busy the whole computer was; "" = neither."""
    return (_disturbed_runs(DISTURBED_RUNS_TSV).get((os.path.basename(a["campaign"]), place(plat, arm)), "")
            or (LOAD_UNKNOWN if a.get("load_unread") else ""))


@functools.cache
def _row_words(path):
    if not os.path.isfile(path):    # a small tree without the table
        return {}
    with open(path, encoding="utf-8", newline="") as fh:
        return {(r["campaign"], r["runtime"], r["model_id"], r["task"]): r["said"].rstrip(".") for r in csv.DictReader(fh, delimiter="\t")}


@functools.cache
def _order_lines(path):
    """({(device, place, task, metric, state, launches a side, models): %}, what it lists: {(device, place, task), (device, place, task, metric)}) of a table
    of gaps. The device is its identifier, the
    platform where the table names none, and "phone" or "computer" for any other; models: "" for all, else a _size_class. "no order" = no gap is enough;
    "not known" = None, the table says nothing there."""
    out, words = {}, {"no order": math.inf, "not known": None}
    with open(path, encoding="utf-8", newline="") as fh:
        for r in csv.DictReader(fh, delimiter="\t"):
            device = r["device"].removeprefix("any ") if r["platform"] == "any" else r["device_id"] or r["platform"]
            out[device, r["processor"], r["task"], r["metric"], r["state"], int(r["launches_a_side"]), r.get("models") or ""] = words[r["gap_pct"]] if r["gap_pct"] in words else float(r["gap_pct"])
    return out, {k[:n] for k in out for n in (3, 4)}


def shared_devices():
    """Device identifiers and display names used to route comparison tables."""
    import memory_moves
    devices = {k[0] for k in _conditions(CONDITIONS_TSV)}
    devices.update(k[0] for k in _sittings_differ())
    devices.update(k[0] for k in changed.folder_moves(changed.MOVES)[0])
    devices.update(k[1] for k, (word, _) in memory_moves._kept(memory_moves.MOVES)[0].items() if word != memory_moves.FEW)
    devices.update(k[0] for k in widths.state_lines())
    devices.update(k[0] for k in widths.sampler_lines())
    devices.update(k[0] for k in widths.prompt_lines())
    for row in widths.lines().values():
        devices.update(row["measured_on"].split(", "))
    devices.add("SM-S938U1")     # a lab's phone in this repository's records; the count of conditions, its only lines, holds no lab any more
    return devices


def own_device(device, shared):
    return not {device, shown_device(device), widths.device_name(device)} & shared


def use_results(folder):
    """Select this folder's tables together. Changing folders in one process must not carry lines over."""
    global ORDER_LINES_OWN
    _mac_files.cache_clear()
    ORDER_LINES_OWN = os.path.join(folder, "order-lines.tsv")
    private = os.path.isfile(os.path.join(folder, "widths.tsv"))
    if not private and not changed.OWN_TABLES:
        return
    import memory_moves
    changed.OWN_TABLES.clear()
    for read in (_conditions, _lines_of, _other_sittings, _beside_costs, widths.lines, widths.sampler_lines, widths.prompt_lines,
                 widths.state_lines, memory_moves._kept, changed.folder_moves):
        read.cache_clear()
    summary = os.path.join(folder, "summary", "device-runs.csv")
    if private and os.path.isfile(summary):
        shared = shared_devices()
        with open(summary, encoding="utf-8", newline="") as f:
            for device in {r["device"] for r in csv.DictReader(f)}:
                if own_device(device, shared):
                    changed.OWN_TABLES[device] = folder


@functools.cache
def _other_sittings(path):
    with open(path, encoding="utf-8") as f:
        return {(r["device"], r["place"], r["task"], r["state"]): r for r in json.load(f)["rows"]}


def _sittings_for(device):
    return _other_sittings(changed.table_for(device, SITTINGS_DIFFER_JSON)) if device in changed.OWN_TABLES else _sittings_differ()


def _order_lines_files():
    """The tables of gaps, the first one first: the one that scripts/order_lines.py counted from the runs of the results folder itself, where there is
    one, then the repository's."""
    return [path for path in (ORDER_LINES_OWN, ORDER_LINES_TSV) if path == ORDER_LINES_TSV or os.path.isfile(path)]


def _size_class(model_id):
    """The two kinds of model that ORDER_LINES_TSV may keep apart: "below 4B" where the id names a size under 4B ("0.6B", "E2B", "350M"), else "4B class"."""
    sizes = [float(n) / (1000 if unit in "mM" else 1) for n, unit in re.findall(r"(?i)(?:^|[-_/])e?(\d+(?:\.\d+)?)([bm])(?=[-_/]|$)", model_id)]
    return "below 4B" if sizes and min(sizes) < 4 else "4B class"


def _gap(plat, task, one, other, metric):
    """How many % the slowest launch of the faster side has to be ahead of the fastest launch of the slower side, by ORDER_LINES_TSV: for the launches of
    the side that has fewer, and the wider gap of the two sides, each in its own state. Infinite where the table has none. A side with a single
    launch has the slowest and the fastest of its counted passes for its two ends (prompt_clock.middle). None = the table does not speak: it is switched
    off, the two numbers are of two sessions (it was counted inside one), or it says "not known"; then the rules without it hold."""
    if not ORDER_LINES or one[1]["campaign"] != other[1]["campaign"]:
        return None
    launches = min(4, *(len(x[1]["launches"]) for x in (one, other)))

    def of(arm, a):
        where = place(plat, arm)
        # a rented phone has a name of its own ("SM-S942Q (DDP ...)") and reads the rows of any phone, as a phone without rows does
        for path in _order_lines_files():
            gaps, listed = _order_lines(path)
            for device in (a["device"], plat, "phone" if plat in ("android", "ios") else "computer"):
                # a task that is listed without this number has no gap for it: "any" is for the tasks that are not listed. The folder's own
                # table speaks only for the numbers it counted
                text = next((t for t in (task, "any") if (device, where, t) in listed), None)
                if text and (path == ORDER_LINES_TSV or (device, where, text, metric) in listed):
                    return next((gaps[k] for state in (headline_state(plat, task, a), "any") for models in (_size_class(a["model_id"]), "")
                                 if (k := (device, where, text, metric, state, launches, models)) in gaps), math.inf)
        return math.inf
    both = of(*one), of(*other)
    return None if None in both else max(both)


def set_line(plat, where, metric, task="", device=""):
    """How many % two medians of one set of runs have to lie apart at the least: how far one program was from itself there (methodology/widths.tsv; the short chat has
    lines of its own). Infinite = the table compares no two numbers there: one program ran twice as fast in one launch as in the next."""
    line = widths.width(plat, where, metric, task, device)
    return math.inf if line is None else line


NO_LINE = "one program has read twice as fast in one launch as in another here, so no two numbers are compared"


def _needs(plat, task, one, other, metric):
    """(how many counted passes a side, how many % between the medians, how many % between the ends that face each other) an order
    between two numbers takes, infinite = no distance is enough. On a phone's CPU _phone_cpu_unlike asks for one session."""
    phone_cpu = _on_phone_cpu(plat, one[0]) and _on_phone_cpu(plat, other[0])
    if (gap := _gap(plat, task, one, other, metric)) is not None:
        return 2 if phone_cpu else 3, 0, gap
    where = place(plat, one[0])
    if phone_cpu:
        return 2, set_line(plat, where, metric, task, one[1].get("device", "")), 0
    if one[1]["campaign"] == other[1]["campaign"]:
        alone = min(len(x[1]["launches"]) for x in (one, other)) < 2
        return 3, max(set_line(plat, where, metric, task, one[1].get("device", "")), ONE_LAUNCH_APART if alone and (plat, where, task, metric) == ONE_LAUNCH_VARIES else 0), 0
    return 3, max(APART_SITTINGS, _sittings_apart(plat, task, one, other, metric)), 0


@functools.cache
def _repairs(path):
    if not os.path.isfile(path):    # a small tree without the table
        return []
    with open(path, encoding="utf-8", newline="") as fh:
        lines = [dict(r, **{k: r[k].lower().split(",") for k in ("platforms", "engines", "tasks", "models")}) for r in csv.DictReader(fh, delimiter="\t")]
    return sorted(lines, key=lambda x: x["moved"] != "yes")     # those first, so that a number is never named by a smaller one


def _repairs_named(platform, runtime, task, model_id):
    """The lines of REPAIRS_TSV whose forms fit a row of these four values, in the table's order."""
    named = (("platforms", platform), ("engines", runtime), ("tasks", task), ("models", model_id))
    return tuple(x for x in _repairs(REPAIRS_TSV) if all(any(fnmatch.fnmatchcase(value.lower(), form) for form in x[k]) for k, value in named))


def before_repair(r):
    """The name of the first repair in REPAIRS_TSV that a row of the summary is older than, "" = none."""
    stamp = r.get("harness_stamp") or ""
    return next((x["name"] for x in _repairs_named(*(r.get(field) or "" for field in ("platform", "runtime", "task", "model_id")))
                 if (not x["before"] or r["timestamp"] < x["before"]) and (not x["stamp_has"] or x["stamp_has"] in stamp)
                 and (not x["stamp_lacks"] or x["stamp_lacks"] not in stamp)), "")


def _sittings_apart(plat, task, one, other, metric):
    """How many % two sets of runs of one program have been apart here, each side by the state its own runs were in; infinite = not known.
    Where one side is from before a repair of this bench, the largest difference of all pairs counts, those from before it too (`wide`); none is enough for
    a repair that moved the number itself."""
    rows = [_sittings_for(x[1]["device"]).get((x[1]["device"], place(plat, one[0]), task, "counted" if _reads_warm(plat, task, x[1]) else "first"), {}) for x in (one, other)]
    old = {x[1].get("before_repair") or "" for x in (one, other)} - {""}
    if any(r["moved"] == "yes" and r["name"] in old for r in _repairs(REPAIRS_TSV)):
        return math.inf
    return max((r.get("wide", {}) if old else r).get(metric, math.inf) for r in rows)


def _apart(plat, task, one, other, metric):
    """unlike() without what has a largest effect that is known and part of the span (_ends): more around the same question, and two states where the runtime in the
    earlier one was timed in both (state_line)."""
    known, counts = _state_effect(plat, task, one, other, metric), [x[1]["prompt_tokens"] for x in (one, other)]
    return [u for u in unlike(plat, task, one, other, metric)
            if not (known and u[0] == "not timed in the same state") and not (u[0] == OTHER_PROMPT and abs(counts[0] - counts[1]) < FRAME_TOKENS)
            and not (u[0] == OTHER_WORDING and None not in counts and _versions_of_one_text(task, one[1], other[1]))]


def _versions_of_one_text(task, a, b):
    """Did the two sides read two versions of one text (ONE_TEXT), each of them one version alone? What the length does is then in the span."""
    return all(len(x["wordings"]) == 1 and set(x["wordings"]) <= ONE_TEXT.get(task, set()) for x in (a, b))


def _heavy(plat, one):
    """Is the model file of a number so large that running it heats the machine? By the weights read from the file, else by the
    size models/artifact-bytes.json has, else by what the record says of its file: the bytes (a column of a later summary) or the megabytes.
    A name with a number of weights that stays below it even at 4 bytes a weight says so too ("2.6B"; "E2B" is no such number). None = not known."""
    arm, a = one
    if entry := _bits(a):
        return sum(g["weights"] * g["bpw"] / 8 for g in entry["groups"].values()) >= HEAVY
    entry = artifact_entry(arm.split(" ")[0], a["model_id"], plat, a["model_file"], a["date"], **a.get("content", {}))
    size = entry and entry.get("bytes") or a.get("model_bytes") or (a.get("model_disk_mb") or 0) * 1e6
    if size:
        return size >= HEAVY
    named = [float(n) * (1e9 if unit in "bB" else 1e6) for n, unit in re.findall(r"(?<![A-Za-z0-9.])(\d+(?:\.\d+)?)([MB])(?![A-Za-z0-9])", a["model_id"], re.I)]
    return False if named and max(named) * 4 < HEAVY else None


def _counts_missing(a, b):
    """The token counts that a side does not have, in unlike()'s form. No mark beside a number says it: an order asks for it."""
    for key, what in (("prompt_tokens", "prompt"), ("gen_tokens", "reply")):
        if not (a[key] and b[key]):
            yield f"the number of the {what}'s tokens was not recorded", "", ""


# How a reply starts that thinks before it answers: with the tag of the model's template (llama.cpp's and LiteRT-LM's own programs print
# others), or, where the engine keeps the tag back (LiteRT-LM) or the prompt ends with it, with the words these models think in: every
# stored reply was looked through
_THINKS = re.compile(r"\s*(?:(?P<tag><think>|\[Start thinking\]|\[thought\])|(?:here's a )?thinking process\b|okay, (?:the user|let's|let me|so|i need)\b"
                     r"|hmm, the user\b|first, i need to\b|we need (?:to|answer|explain|parse|respond)\b|the user (?:wants|asks|is asking|provided)\b)", re.I)
TAG_STEPS = 4       # a tag kept back is at most so many tokens before the first text: one where it is a token of its own, else <, think, > and the line break


@functools.cache
def _reply_starts(records):
    """How the replies behind a number of a text task start, a word for each kind: "tag" = with the tag of a thought, "thought" = with a thought
    whose tag is not shown, "answer" = with the answer. Empty = no reply is stored."""
    out = set()
    for source, key in records:
        d = (_raw_file(source) or {}).get(key) if source else None
        text = d and (d.get("outputSample") or _whole_reply(source, key))
        if text and text.strip():
            at = _THINKS.match(text)
            out.add("answer" if not at else "tag" if at["tag"] else "thought")
    return out


def thinking_note(a):
    """The words beside a row whose replies all think first, "" otherwise and where no reply is stored. They take no order away: a speed
    counts tokens, and a thought is made of tokens like an answer."""
    starts = _reply_starts(tuple(a["records"]))
    return "this runtime's reply begins with its reasoning" if starts and "answer" not in starts else ""


def _hidden_tag_ms(plat, task, one, beside, metric):
    """How many ms earlier than its first text a side's first token may have come, because the engine keeps the tag of the thought back and
    the side `beside` it does not. A side whose replies cannot be read may be one that does. The test app (Mac, iPhone) times the first text."""
    if metric != "ttft_ms" or plat not in ("mac", "ios") or task.startswith(PROTOCOL_TASK_PREFIX) or not beside:
        return 0
    mine, its = (_reply_starts(tuple(x[1]["records"])) for x in (one, beside))
    speed = one[1]["warm" if _reads_warm(plat, task, one[1]) else "cold_median"]
    return TAG_STEPS * 1000 / speed if speed and ("thought" in mine or not mine) and "thought" not in its else 0


def _one_thinks(task, a, b):
    """("thinks first", "answers at once") or the other way round, where the stored replies of one number all begin with a thought and those of the other
    with the answer; else None. A token of a thought takes an engine as long as one of the answer, so an order stands and names it."""
    starts = [] if task.startswith(PROTOCOL_TASK_PREFIX) else [_reply_starts(tuple(x["records"])) for x in (a, b)]
    if all(starts) and {"answer"} in starts and any("answer" not in x for x in starts):
        return tuple("thinks first" if x != {"answer"} else "answers at once" for x in starts)
    return None


def _other_replies(task, a, b, metric="decode_tps"):
    """What was not alike in the replies of two numbers and is no mark beside a number (unlike), in unlike's form."""
    if metric == "ttft_ms" and a["prompt_tokens"] and b["prompt_tokens"] and prompts_unlike(a["prompt_tokens"], b["prompt_tokens"]) and (found := _one_thinks(task, a, b)):
        yield ("one side thinks before it answers", *found)      # and it read another prompt: what the order for the thought added is not known
    loops = [not task.startswith(PROTOCOL_TASK_PREFIX) and _loops(tuple(x["records"])) is True for x in (a, b)]
    if loops[0] != loops[1]:    # where both do, it is the model or the text
        yield ("one reply went round in circles", *("the reply went round in circles" if x else "" for x in loops))


CLOCKS_APART = 1.1  # times: the reply speed by the engine's clock and by the wall clock of the same run


CORE_AI_PAUSE = 0.05     # s: the test app lets the engine rest before each benchmark pass of Core AI, inside the pass's clock (CoreAIRuntime.swift, benchmarkTrial)


# Work outside both timers in Yardstick's native benchmarks on the Mac. MLX waits for the step still in flight,
# llama.cpp makes the prompt and allocates its batch. Bound each by seconds AND shares of prompt and reply.
# Of the positive remainders for each instrument through 24 December 2026, the lower 90th percentile of each
# (153 and 18 calls, rounded down). Only the two longest prompts left time over for llama.cpp.
CALL_COST = {
    ("mlx-swift", "mlx-swift MLXRuntime.nativeBenchmark via yardstick"): (.00625, .031, .00357),
    ("llama.cpp", "llama.cpp LlamaCppRuntime.nativeBenchmark via yardstick"): (.00526, .00047, .00198),
}
UNFIT = "the speeds of one side do not fit the time its runs took"
FIRST_TEXT = "the side with the higher prompt speed was not ahead with its first text"


def _call_times(task, records):
    """For each second clock, the record, prompt and reply seconds, and seconds left over (None for a first-text clock)."""
    for d in _records({"records": records}):
        m, runtime, timed = d.get("metrics") or {}, d.get("runtime") or "", (d.get("conditions") or {}).get("runSeconds")
        counts = [m.get(k) for k in ("promptTokenCount", "promptTokensPerSecond", "generatedTokenCount", "decodeTokensPerSecond")]
        if not all(counts) or counts[0] < prompt_clock.FEWEST_TOKENS:
            continue
        prompt, reply = counts[0] / counts[1], counts[2] / counts[3]
        native = task.startswith(PROTOCOL_TASK_PREFIX)
        older = runtime.startswith("litert-lm") and prompt_clock.ONE_ENGINE not in (m.get("harnessStamp") or "")
        if whole := timed or native and not older and m.get("wallSeconds"):
            before = m.get("wallSecondsBeforeRequest", CORE_AI_PAUSE if runtime.startswith("core-ai") else 0)
            yield d, prompt, reply, whole - before - prompt - reply
        if not native and m.get("promptTokensPerSecondWallClock"):
            yield d, prompt, reply, None


@functools.cache
def _left_over(task, records):
    """Seconds of the call outside the engine's times. A shorter call gives it no credit."""
    times = []
    for d, prompt, reply, rest in _call_times(task, records):
        if rest is None:
            continue
        runtime, conditions = d.get("runtime"), d.get("conditions") or {}
        cost = CALL_COST.get((runtime, conditions.get("instrument")))
        if cost and not conditions.get("runSeconds") and (runtime != "llama.cpp" or d["metrics"]["promptTokenCount"] in (15360, 31744)):
            rest -= min(cost[0], prompt * cost[1], reply * cost[2])
        times.append(max(0, rest))
    return statistics.median(times) if times else 0


@functools.cache
def _second_clock(task, records):
    """The engine's own speeds beside the clock of the program around it, for the runs behind a number: (the metrics whose number does not
    fit it, (prompt tokens, s until the first text) or None). A benchmark's record has the time of the whole call (the test app on a Mac and an
    iPhone: wallSeconds; ./bench compare on Linux and Windows: conditions.runSeconds): prompt and reply take that time, to a tenth of the one
    asked about. A text task's has the time to the first text: that is the prompt and what the first words take
    (prompt_clock.latest_first_text), never the prompt once more besides. The older program's LiteRT-LM call also made its engine, so nothing can be read from its time.
    What a call spent before its request (`wallSecondsBeforeRequest`; CORE_AI_PAUSE where a Core AI record does not say it) is no part of the speeds. No second clock in the record
    = nothing is said."""
    unfit, first = collections.defaultdict(list), []
    for d, prompt, reply, rest in _call_times(task, records):
        m = d["metrics"]
        if rest is not None:
            request = (d.get("conditions") or {}).get("runSeconds") and (d.get("provenance") or {}).get("instrument") == "llama-server"
            room = prompt_clock.REQUEST_ROOM if request and rest > 0 else prompt_clock.CLOCK_ROOM
            for metric, own in (("prefill_tps", prompt), ("ttft_ms", prompt), ("decode_tps", reply)):
                unfit[metric].append(abs(rest) > own / 10 + room)
        else:
            tokens = m["promptTokenCount"]
            first.append((tokens, tokens / m["promptTokensPerSecondWallClock"]))
            unfit["prefill_tps"].append(first[-1][1] > prompt_clock.latest_first_text(prompt, m["decodeTokensPerSecond"]))
    return {metric for metric, runs in unfit.items() if 2 * sum(runs) >= len(runs)}, first and tuple(map(statistics.median, zip(*first))) or None


def _clocks_differ(plat, task, one, other, metric):
    """What a second clock says against an order of two numbers, in a list: one side's speed does not fit it, or the side with the higher prompt
    speed was not ahead with its first text by what an order takes. An engine that keeps the tag of a thought back shows its first text later."""
    clocks = [_second_clock(task, tuple(x[1]["records"])) for x in (one, other)]
    if any(metric in unfit for unfit, _ in clocks):
        return [UNFIT]
    if metric != "prefill_tps":
        return []
    if task.startswith(PROTOCOL_TASK_PREFIX):
        # The first text checks a pair. It says nothing about either engine against a third one.
        a, b = [x[1].get("long_texts", {}) for x in (one, other)]
        return [f"{FIRST_TEXT} on the long text ({text})" for text in sorted(a.keys() & b.keys())
                if FIRST_TEXT in _clocks_differ(plat, text, (one[0], a[text]), (other[0], b[text]), metric)]
    speeds = [x[1]["prefill_ordered"] for x in (one, other)]
    if not all(speeds) or not all(first for _, first in clocks):
        return []
    first = [tokens / max(seconds - _hidden_tag_ms(plat, task, x, y, "ttft_ms") / 1000, 1e-9)
             for (_, (tokens, seconds)), x, y in zip(clocks, (one, other), (other, one))]
    fast = speeds.index(max(speeds))
    lead, early = (v[fast] / v[1 - fast] for v in (speeds, first))
    return [FIRST_TEXT] if lead > 1 + APART / 100 >= early else []


# from so many cores of other programs beside a launch on (cores_beside), its number was held back (build_summary.beside_of), and the lead in %
# that a pair with such a number needs. Beside other programs a launch on a Mac's GPU was slower than quiet ones of its row, with a prompt of 1K tokens
# or more: LiteRT-LM, MLX and llama.cpp by at most 1.1 % in the reply speed and once by 8.6 % in the prompt speed (79 launches, one to 2.3 cores
# beside them); ExecuTorch and ONNX Runtime by at most 4.1 % in the reply speed beside one to two cores (47 launches), and once by 10.6 % beside two to
# four (15). In a short chat (47 launches) the reply speed by at most 2.5 %, and a first token came up to 13.3 % later (17.0 ms against 15.0: MLX, Qwen3 0.6B). How much it can be on another
# computer than a Mac or beyond four cores is not known. They can keep a chip's clocks up too, so the faster side needs a lead as well.
BESIDE_APART = 10
BESIDE_MANY, BESIDE_MOST, BESIDE_MANY_APART = 2.0, 4.0, 16    # beside the slower side on a Mac's GPU or Neural Engine: from this many cores on, up to this many, the lead in %
BESIDE_FIRST_APART = 25     # the same for the prompt speed and the first token of a short chat, from one core on
# CPU losses depend on the machine, runtime and thread count. BESIDE_COST_TSV gives the largest loss for each range of loads.
# Only lines with at least BESIDE_LAUNCHES launches count.
BESIDE_COST_TSV, BESIDE_LAUNCHES = os.path.join(ROOT, "devices", "beside-cost.tsv"), 5

BESIDE_SEEN = {"before the start": ", seen just before it", "before and after": ", seen just before or after it"}     # by one look; "" = while it ran


COOLED_WORDS = "the phone was left to cool before the start"     # beside the number of a set of runs that waited for it (run_flags.COOLED)
COOLED_ONE_SIDE = "the phone was left to cool before the launches of one side only"      # why such a number stands in an order only with one that waited too


def known_low(plat, arm, a):
    """What is known to hold a phone's number down, in the words that stand at it, "" = nothing: a fault of the release, or a
    setting of the bench. No number here says how much faster a row would be, so an order cannot allow for it. It counts for all three
    speeds: a reply comes after its prompt, on a warmer phone. ONNX Runtime 1.30.0 works through a long prompt in the smallest steps where
    a phone does not say how large its L2 cache is: with 1,338 tokens of Qwen3 0.6B a Galaxy S26 reads 32.5 and 25.8 tok/s, and 425 and
    416 with the fix added to the same release (results/raw/2026-10-09-ortgenai-33202-rebench-s26-android)."""
    if plat != "android":
        return ""
    engine, where, s26, p8a = a["engine"] or "", place(plat, arm), a["device"].startswith("SM-S942"), a["device"].startswith("Pixel 8a")
    if (arm.startswith("onnxruntime-genai") and where == "CPU" and (a["prompt_tokens"] or 0) >= LONG_INPUT_TOKENS
            and re.search(r"\bonnxruntime-android 1\.30\.0(?![.\d])", engine)):
        phone = "this phone" if s26 else "a Galaxy S26 in the published comparison"
        return f"a release that reads a long prompt too slowly on {phone} (microsoft/onnxruntime#33196)"
    if arm.startswith("executorch") and where == "CPU" and p8a:
        for threads, mask in ((t, m.split(",")[0]) for t in a["cpu_threads"] for m in a["cpu_masks"]):
            cores = bin(int(mask, 16)).count("1") if re.fullmatch("[0-9a-f]+", mask) else 0
            if threads.isdigit() and 0 < cores < int(threads):
                return f"more threads than cores ({threads} on {cores})"
    return ""


ONE_TOKEN_PROMPT = "LiteRT-LM's own benchmark repeats one token as the prompt, which a mixture of experts reads faster than a text"


def reads_text(row):
    """Either a summary row or the number built from its passes."""
    return text_prompt(row) or any(TEXT_PROMPT in stamp for stamp in row.get("stamps", ()))


def _has_experts(row):
    here = READ_HERE.get(row.get("model_sha256") or "")
    return mixture_of_experts(here["read_from"], here.get("experts")) if here else mixture_of_experts("/".join(file_of(row)))


def expert_text_prompt(row):
    return reads_text(row) and _has_experts(row)


def one_token_prompt(task, arm, a, metric):
    """Why a prompt speed or a first token is not what a text would give, "" = nothing known. LiteRT-LM's own benchmark is asked for a length and fills its
    prompt up to it with one token (runtime/core/session_utils.cc, v0.21.0); the other programs get random token ids. A mixture of experts sends the same
    token to the same few experts. The reply is not touched, nor is a text task."""
    if metric not in ("prefill_tps", "ttft_ms") or engine_of(arm) != "litert-lm" or not task.startswith(PROTOCOL_TASK_PREFIX):
        return ""
    if reads_text(a):
        return ""
    return ONE_TOKEN_PROMPT if _has_experts(a) else ""


# The rows with more threads than cores that were run again with as many threads as cores, in turns with the old way: how the file's name begins, the tasks
RUN_AGAIN = "Qwen3-0.6B-ET", ("short-chat", "long-context-1024-gen256")


def average_step_note(a, metric):
    """What stands beside the sure end of a number for which only an average reply step is known."""
    if metric not in a.get("average_step", {}):
        return ""
    said = f"{a['ttft']:,.0f} ms" if metric == "ttft_ms" else f"{a['prefill_printed'] or a['prefill']:,.0f} tok/s"
    return f"Nobody timed the first reply step. With an average one it would be {said}. That is calculated, not measured."


def known_wrong(plat, task, arm, a, metric):
    """Why a number is known to be another one than its row says, in a few words, "" = it is not known: a table shows it in grey, and it takes no colour from
    the others. Known is what was measured the right way too, or what a record shows; a number that only may be wrong keeps its colour and has a mark
    (known_low, memory_note). bench_common.KNOWN_WRONG says by how much."""
    if metric == "mem_peak_mb":
        return "too high, the launch built its weight cache" if a["mem_apart"] == CACHE_BUILT and (plat, place(plat, arm)) == ("mac", "GPU") else ""
    if why := one_token_prompt(task, arm, a, metric):
        return f"{'too high' if metric == 'prefill_tps' else 'too short'}, {why}"
    low, (name, tasks) = known_low(plat, arm, a), RUN_AGAIN
    again = metric != "ttft_ms" and low.startswith("more threads") and task in tasks and file_of(a)[1].startswith(name)
    return f"too low, {low}" if again else ""


@functools.cache
def _beside_costs(path):
    """The lines of BESIDE_COST_TSV with enough launches behind them."""
    with open(path, encoding="utf-8", newline="") as fh:
        return [r for r in csv.DictReader((x for x in fh if not x.startswith("#")), delimiter="\t") if int(r["launches"]) >= BESIDE_LAUNCHES]


def beside_cost(plat, one, metric):
    """How many % other programs beside its launches have cost such a number on a processor at most (BESIDE_COST_TSV); 0 = too few of them ran, None = no such loss is on
    record for this machine, engine, number of threads and so many cores."""
    _, a = one
    if a["beside_cores"] is None or a["beside_cores"] < cores_beside(plat, "CPU", a.get("beside_read")):
        return 0
    if "pass_limits" in a:
        return a["pass_limits"][metric][0]
    return _load_cost(plat, one, metric, a["beside_cores"])


def _load_cost(plat, one, metric, cores):
    runtime, a = one
    asks = {"reading": load_read(a.get("beside_read")), "platform": plat, "machine": a["device"], "engine": _engine(runtime),
            "number": "reply" if metric == "decode_tps" else "prompt"}
    task = "1K and longer" if (a["prompt_tokens"] or 0) >= 1000 else "short chat"
    threads = set(a["cpu_threads"]) - {""} or {"default"}
    lines = _beside_costs(changed.table_for(a["device"], BESIDE_COST_TSV))
    return max((float(r["cost_pct"]) for r in lines if {r["threads"]} == threads and asks.items() <= r.items()
                and r["task"] in (task, "any") and float(r["cores_from"]) <= cores < float(r["cores_to"])), default=None)


def _pass_limits(one, launched, metric, number, quiet):
    """Loss in % of the middle and the fastest launch at its best. An open launch still counts as timed in the spread."""
    time = metric == "ttft_ms"

    def limits(r):
        if not (v := number(r)):
            return None
        cores = fnum(r.get("beside_cores"))
        cost = None if cores is None else 0 if cores < quiet else _load_cost("mac", one, metric, cores)
        if cost is None:
            return v, -math.inf if time else math.inf
        factor = 1 + cost / 100
        return v, v / factor if time else v * factor

    passes = _by_launch(launched, metric, limits)
    if not passes:
        return None, None
    launches = [tuple(map(statistics.median, zip(*group))) for group in passes]
    timed, best = map(statistics.median, zip(*launches))
    loss = 100 * ((timed / best if time else best / timed) - 1) if math.isfinite(best) else None
    # As in prompt_clock.middle, a single launch gives the spread of its passes.
    span = launches if len(launches) > 1 else passes[0]
    fastest = (min if time else max)(b if math.isfinite(b) else v for v, b in span)
    return loss, fastest


def held_back(plat, task, one, metric, beside=None, few=False):
    """What held a number back when it was timed: [(why, what a line says of its runtime, the lead in % that an order needs where this is the
    better number, the same where it is the worse one; None = no lead is enough, because it could have been the better one)], [] = nothing.
    Each number stands by itself: a prompt that was still getting faster says nothing of the reply. Other programs are beside
    the whole launch. On a Mac's GPU and Neural Engine, where a log has the counted passes of this number and of the one it stands `beside`, in one set of
    runs, the difference counts: what ran beside both held back both and asks for nothing. On a CPU, other programs beside the faster side add no margin.
    For the slower side, combine the usual margin with the largest recorded loss (beside_cost). few: fewer than half
    of its launches had other programs beside them, and _ends holds them at the worst and the best they can be, so they ask for no lead. A login beside a launch is work beside it as well: the number says it (login_note), and what was counted beside that launch decides here."""
    arm, a = one
    out = [(rising_reason(a, metric), "{} was still getting faster", 0, None)] if rising_reason(a, metric) else []
    cores, on_cpu, least = a["beside_cores"], place(plat, arm) == "CPU", cores_beside(plat, place(plat, arm), a.get("beside_read"))
    if low := known_low(plat, arm, a):
        out.append((low, "{} may read too low", 0, None))
    if cores is None or cores < least or beside and unlike_loads(a, beside[1]):
        return out      # a load that is not on record says nothing
    why, says, amount = "other programs ran beside a launch ({})", "other programs ran beside {}", f"{cores:.1f} cores{BESIDE_SEEN.get(a['beside_read'], '')}"
    short = task == HEADLINE_TASK and metric != "decode_tps"      # a short chat's prompt is over in a moment
    if few:
        found = a["few_beside"][metric]
        return out + [(why.format(amount), f"other programs ran beside {found['beside']} of the {found['launches']} launches of {{}}, and the order holds whatever they would have shown alone", 0, 0)]
    if on_cpu:
        cost, line = beside_cost(plat, one, metric), _needs(plat, task, one, beside, metric)[1] if beside else set_line(plat, "CPU", metric, task, one[1].get("device", ""))
        together = None if cost is None else (1 + (0 if line == math.inf else line) / 100) * (1 + cost / 100) - 1
        return out + [(why.format(amount), says, 0, together and math.ceil(1000 * together - 1e-6) / 10)]
    mine, its = a["beside_mean"], beside[1]["beside_mean"] if beside and plat == "mac" and beside[1]["campaign"] == a["campaign"] else None
    more = cores
    if None not in (mine, its):
        more, low, high = mine - its, *sorted((mine, its))
        amount, says = f"{high:.1f} cores, {low:.1f} beside the other side", says + f" ({mine:.1f} cores, {its:.1f} beside the other side)"
        if more < least:     # as much beside both, or more beside the other one
            return out + [(why.format(amount), says, 0, None if cores > BESIDE_MOST else 0)]
    behind = (None if plat != "mac" or cores > BESIDE_MOST
              else BESIDE_FIRST_APART if short else BESIDE_MANY_APART if more >= BESIDE_MANY else BESIDE_APART)
    return out + [(why.format(amount), says, BESIDE_APART, behind)]


def _beside_words(plat, arm, a):
    """From which lead on a number on a processor is called the slower one with other programs beside its launches: its reply, then its prompt speed and first token."""
    task = HEADLINE_TASK if a.get("beside_read") == LOAD_READ and (a["prompt_tokens"] or 0) < 1000 else ""
    def needed(metric):
        return next((behind for why, _, _, behind in held_back(plat, task, (arm, a), metric) if why.startswith("other programs")), 0)

    reply, prompt = needed("decode_tps"), needed("prefill_tps")
    first = needed("ttft_ms") if "pass_limits" in a and a["ttft"] else prompt
    if reply is None and prompt is None and first is None:
        return f"called the slower one only {words}" if (words := _few_words(a)) else "never called the slower one"
    than = lambda lead: "never" if lead is None else f"only where the other leads by more than {lead:g} %"  # noqa: E731
    both = f"and first token {than(prompt)}" if first == prompt else f"{than(prompt)}, its first token {than(first)}"
    return f"its reply is called the slower one {than(reply)}, its prompt speed {both}" + (f", or {words}" if (words := _few_words(a)) else "")


def _few_words(a):
    """When a number is called the slower one of which fewer than half of the launches had other programs beside them (arm_row, few_beside), "" = more had."""
    found = next(iter(a["few_beside"].values()), None)
    return f"where that would hold however fast {found['beside']} of its {found['launches']} launches had been alone" if found else ""


def beside_mark(plat, arm, a):
    """What a number says of other programs beside its launches, of what is known to hold it down and of a file that nobody tried, also where it stands alone in its row; "" =
    nothing. The rule and its words are held_back's; a launch that was still getting faster has a mark of its own (render_dashboard.rising_mark)."""
    if why := _disturbed(plat, arm, a) or gpu_shared(plat, arm, a):
        return f"⚠ {why}; no order until it is measured again"
    on_cpu = place(plat, arm) == "CPU"
    few = _few_words(a)
    return " ".join([*(f"⚠ {why}; " + (_beside_words(plat, arm, a) if on_cpu and why != known_low(plat, arm, a) else f"called the slower one only {few}" if behind is None and few and why != known_low(plat, arm, a) else "never called the slower one" if behind is None
                                    else f"called the slower one only where the other leads by more than {behind} %" + (f", or {few}" if few else ""))
                    for why, _, _, behind in held_back(plat, "", (arm, a), "decode_tps") if why != rising_reason(a, "decode_tps")),
                     *([f"⚠ {COOLED_WORDS}"] if a.get("cooled") else []), *([UNTRIED_MARK] if _untried_file(plat, arm, a) else [])])


# Programs that we built ourselves where the maker has a package of his own. One line each: the program's sum, the place, the models ("*" = every one, else
# with a comma between), what becomes of an order and the reason. order "none": the package was faster in a trial, so there is none until the row runs the
# package; "stays": nobody has measured the package there, and the reason only stands beside the number. A record names its program by the sum
# (engineArtifact; windows/engine-pins.json), so a number of the package, or of any other program, is free by itself
OUR_BUILDS_TSV = os.path.join(ROOT, "devices", "our-builds.tsv")
# A LiteRT-LM program for Windows that is not in it is taken for a build of ours too, whichever release it is, as long as windows/engine-pins.json does not
# name it as a part of the maker's own package ("litert-lm-package"): {place: (what becomes of an order, why)}
_NOT_TRIED = "our own build; Google's Windows package has not been measured on this GPU yet"
WINDOWS_BUILD = {"CPU": ("none", "our own build; in a trial with two Qwen3 models, Google's package for Windows replied faster than our own build of v0.21.0, and the package "
                                 "of this release has not been measured beside this build yet"),
                 "GPU": ("stays", _NOT_TRIED), "integrated GPU": ("stays", _NOT_TRIED)}


@functools.cache
def _phone_files(records):
    """Only the records behind this number can supply a missing iPhone checksum."""
    return {public_files.phone_file(os.path.join(ROOT, source), (_raw_file(source) or {}).get(key, {}))
            for source, key in records if source}


@functools.lru_cache(maxsize=1024)
def _mac_files(records):
    """The public addresses of the verified files behind this number, by checksum."""
    found = {}
    for source, key in records:
        if not source:
            continue
        path = os.path.join(ROOT, source)
        folder = os.path.dirname(path)
        if record_conditions.mac_session_files(folder):
            record = (_raw_file(source) or {}).get(key, {})
            if line := record_conditions.mac_model_file(record, folder):
                sha, why = line["sha256"], public_files.mac_access(line)
                if found.get(sha, public_files.NOT_KNOWN) == public_files.NOT_KNOWN or why == public_files.NOT_PUBLISHED:
                    found[sha] = why
    return found


def gpu_shared(plat, arm, a):
    """Why a number of a Mac's GPU is in no order: another program used the GPU beside one of its launches. "" = it did not, or its records do not say so (made before
    2026-12-24), or the number is of another processor."""
    share = a["beside_gpu"] if plat == "mac" and place(plat, arm) == "GPU" else None
    return f"{GPU_SHARED} beside a launch ({share:.0f} % of the time)" if share is not None and share >= BESIDE_GPU_PCT else ""


def _not_public(a):
    """public_files.not_public for a number of a stored record. A comparison on somebody's own machine (compare.py, own_run) has the files at hand."""
    if a.get("own_run") or not any(s for s, _ in a["records"]):
        return ""
    sha = a["model_sha256"]
    downloads = _phone_files(tuple(a["records"])) if a.get("lab_phone") else set()
    if not sha and downloads and None not in downloads:
        sha = " / ".join(sorted(downloads))
    return public_files.not_public(a["model_id"], a["model_file"], sha, a["date"], downloads,
                                   checked=_mac_files(tuple(a["records"])) if not a.get("lab_phone") else None)


def _out_of_reach(a):
    """Why the file of one side leaves two numbers without an order, "" = every reader can get it."""
    return {public_files.TEST_FILE: public_files.TEST_FILE,
            public_files.NOT_PUBLISHED: "the model file of one side is not published",
            public_files.NOT_KNOWN: "whether anybody can download the model file of one side is not known"}.get(_not_public(a), "")


def file_note(plat, arm, a):
    """The words beside the number of a row whose model file no reader can get, is an older export of the model, or is not the one of its runtime that the
    comparison reads (read_files, before this); "" for every other row."""
    return "; ".join(file_notes(plat, arm, a))


def file_notes(plat, arm, a):
    """Separate notes for the marks beneath the table. None of these marks decides an order."""
    replaced = _replaced(a)
    return [note for note in (_not_public(a), _older(plat, arm, a), a.get("other_file"), replaced) if note]


def _older(plat, arm, a):
    """"an older export of this model", where a questions file says so (with_questions) or a run in turns showed it (public_files.older_export); else ""."""
    return public_files.older_export(a["model_id"], a["model_file"], a["model_sha256"], a["date"], place(plat, arm)) or (
        "an older export of this model" if a.get("older_export") else "")


@functools.cache
def _our_builds(path):
    """{sum of the program: [(place, models or None for every one, order, reason)]}, the lines that name a model first"""
    out = collections.defaultdict(list)
    if os.path.isfile(path):    # a small tree has no table
        with open(path, encoding="utf-8", newline="") as fh:
            for r in sorted(csv.DictReader(fh, delimiter="\t"), key=lambda r: r["models"] == "*"):
                out[r["program"]].append((r["place"], None if r["models"] == "*" else {_one_model(m) for m in r["models"].split(",")}, r["order"], r["why"]))
    return dict(out)


@functools.cache
def _windows_packages(path):
    """The checksums that this engine-pins.json gives for LiteRT-LM's own packages for Windows: each wheel's and its library's."""
    if not os.path.isfile(path):
        return set()
    with open(path, encoding="utf-8") as fh:
        return {e[key] for e in (json.load(fh).get("litert-lm-package") or {}).values() for key in ("sha256", "library_sha256") if e.get(key)}


def _our_build(plat, one):
    """(what becomes of an order, why) for the program behind a number, for this model at this place: OUR_BUILDS_TSV, else WINDOWS_BUILD for a LiteRT-LM
    program on Windows; ("", "") = nothing known: another engine or machine, the maker's own package, no program on record."""
    arm, a = one
    model, where = _one_model(logical_model(a["model_id"]).split(" (")[0]), place(plat, arm)
    known = next(((then, why) for s in a["programs"] for its, models, then, why in _our_builds(OUR_BUILDS_TSV).get(s, ())
                  if where == its and (models is None or model in models)), None)
    if known or plat != "windows" or not arm.startswith("litert-lm"):
        return known or ("", "")
    packages = _windows_packages(os.path.join(ROOT, "windows", "engine-pins.json"))
    return WINDOWS_BUILD.get(where, ("", "")) if any(s and s not in packages for s in a["programs"]) else ("", "")


def _build_lacks(plat, one, metric):
    """Why the program behind a number keeps it from an order, "" = it does not. Where the package's gain was measured for this very number
    ("package" of its open question), the size decides (_asked), not this."""
    then, why = _our_build(plat, one)
    asked = one[1].get("open", {}).get(metric) or {}
    return why if then == "none" and not (asked.get("package") and asked.get("times")) else ""


def reply_clocks_apart(arm):
    """Do the engine and the wall clock disagree enough to withhold an order?"""
    return arm["reply_clocks"] and not 1 / CLOCKS_APART <= arm["reply_clocks"] <= CLOCKS_APART


REST_APART = "different rests before the counted answer"


def _rest_apart(one, other):
    """Use the actual rest of each counted pass, or the requested rest for a second pass."""
    times = []
    for _, arm in (one, other):
        rests = []
        for how in _record_conditions(arm):
            seconds = fnum(how.get("restBeforePassSeconds"))
            if seconds is None:
                seconds = fnum(how.get("restBeforeSecondPassSeconds"))
            if seconds is None or seconds < 0:
                return None
            rests.append(seconds)
        if not rests:
            return None
        times.append(statistics.median(rests))
    low, high = sorted(times)
    if high - low > max(5, low * .10):
        return f"{REST_APART} ({one[0]} {times[0]:g} s / {other[0]} {times[1]:g} s)"
    return None


def _blocked(plat, task, one, other, metric):
    """What keeps two numbers from having an order at all, whatever they are: phrases a reader can see, [] = nothing."""
    a, b, where = one[1], other[1], [place(plat, x[0]) for x in (one, other)]
    sides = (one,) if one is other else (one, other)       # what is said of a side is said once: a number asks this of itself too
    out = [f"not computed at the same place ({where[0]} / {where[1]})"] if where[0] != where[1] else []
    if plat == "mac" and where == ["CPU", "CPU"] and unlike_loads(a, b) and not (a.get("load_unread") or b.get("load_unread")):
        out.append(LOAD_UNKNOWN)
    if task in TEXT_KINDS or any(drafter_of(x[0]) for x in (one, other)):
        out.append("these runs belong to the table with and without a helper model")
    if plat == "android" and (why := _rest_apart(one, other)):
        out.append(why)
    if release_mark(a) or release_mark(b):
        out.append(NO_RELEASE)
    out += _whys([*_apart(plat, task, one, other, metric), *_counts_missing(a, b), *_other_replies(task, a, b, metric)])
    by_table = _gap(plat, task, one, other, metric) is not None      # it asks for more the fewer launches a side has
    out += [f"the reply fell in {x['reply_fell_n']} of {x['n']} runs of one side" for x in (a, b) if x["reply_fell_n"]]
    if not _on_phone_cpu(plat, one[0]) and where[0] == where[1]:    # there _phone_cpu_unlike asks for more
        heavy = {_heavy(plat, one), _heavy(plat, other)}
        if heavy != {False}:
            if _heat_effect(plat, one, other) is None:
                out.append(_heat_words(plat, one, other))
        elif not by_table and ((plat, where[0]) in (("mac", "CPU"), ("linux", "CPU")) or a["device"].split(" (DDP ")[0] == IPHONE_17_PRO) and min(len(a["launches"]), len(b["launches"])) < 2:
            out.append("one side has a single launch, and here one launch a side gave false orders")
        if plat in COOL:
            out += _whys(_phone_heat(a, b))
        if not by_table and plat in ("android", "windows") and min(len(a["launches"]), len(b["launches"])) < 3 <= min((x["ranges"][metric] or [0, 0, 0])[2] for x in (a, b)):
            out.append("one side has fewer than 3 launches")
    if metric == "decode_tps" and any(reply_clocks_apart(x) for x in (a, b)):
        out.append("the two clocks of one side's reply disagree: its engine's speed and its tokens by the wall clock are more than 10 % apart")
    out += _clocks_differ(plat, task, one, other, metric)
    out += filter(None, [_length_unknown(plat, task, one, other, metric), _warm_start_unknown(plat, task, one, other, metric)])
    if bool(a.get("cooled")) != bool(b.get("cooled")):
        out.append(COOLED_ONE_SIDE)
    if a.get("ceiling_fell") or b.get("ceiling_fell"):
        out += dict.fromkeys(x["ceiling_fell"].replace("these launches", "the launches of one side") for x in (a, b) if x.get("ceiling_fell"))
    if a.get("cache_launches") or b.get("cache_launches"):
        out.append(CACHE_NOTE.replace("these launches", "the launches of one side"))
    if max(a["builds"], b["builds"]) > 1:
        out.append("the launches of one side are not one build")
    out += dict.fromkeys(filter(None, (_build_lacks(plat, x, metric) for x in sides if not _package_size(plat, task, x, metric))))
    out += dict.fromkeys(filter(None, (why(plat, *x) for why in (_disturbed, gpu_shared) for x in sides)))
    out += dict.fromkeys(filter(None, (_out_of_reach(x[1]) for x in sides)))
    out += _other_sizes(plat, task, one, other, metric)
    prompts = [one_token_prompt(task, *x, metric) for x in sides]
    if (metric not in ("prefill_tps", "ttft_ms") and engine_of(one[0]) == engine_of(other[0]) == "litert-lm"
            and reads_text(a) != reads_text(b) and (expert_text_prompt(a) or expert_text_prompt(b))):
        out.append("LiteRT-LM read a text on one side and filled the prompt on the other")
    if any(prompts) and not all(prompts):
        out.append(ONE_TOKEN_PROMPT)
    if a["campaign"] != b["campaign"] and (a["systems"] != b["systems"] or len(a["systems"]) != 1 or not a["systems"][0]):
        out.append("measured in different sessions, not known to be on one version of the system")
    return out


def _ahead(one, other, metric, digits, needs):
    """Is (value, runs) `one` better than `other` beyond the spread: enough passes on both sides, the slowest pass of the
    better one above the fastest of the other, both the ends and the medians far enough apart (needs), not the same number at the decimals shown?"""
    (v, a), (w, b) = one, other
    passes, apart, gap = needs
    return (w not in (0, math.inf) and (v > w if metric.endswith("_tps") else v < w) and bool(a and b)
            and min(a[2], b[2]) >= passes and (a[0] > b[1] * (1 + gap / 100) if v > w else b[0] > a[1] * (1 + gap / 100)) and round(v, digits) != round(w, digits)
            and abs(v - w) > max(min(v, w) * apart / 100, FIRST_TOKEN_APART if metric == "ttft_ms" else 0))


def _clock_limits(task, a, b, metric):
    """Seconds to add on the faster side, the factor to give the slower one, and their reply ratio by the wall clock if known."""
    # For a llama-server prompt, prompt_clock.speed already includes the whole remainder at the slow end.
    rest = 0 if metric == "prefill_tps" and a.get("request_timed") else _left_over(task, tuple(a["records"]))
    # The same fall on both sides leaves the lead alone. The older check already gives the slower side its best pass after a sharp drop.
    fall = b.get("fall", {}).get(metric, 1) / a.get("fall", {}).get(metric, 1)
    if metric in b["slowed"]:
        fall /= b["slowed"][metric][1][0]
    wall = None
    if metric == "decode_tps" and not task.startswith(PROTOCOL_TASK_PREFIX) and a.get("wall_reply") and b.get("wall_reply"):
        wall = a["wall_reply"] / b["wall_reply"]
    return rest, max(1, fall), wall


def _charged(value, a, metric, seconds):
    """A speed or first token with seconds added to its time, or taken off for a draw."""
    if metric == "ttft_ms":
        return value + seconds * 1000
    tokens = a["prompt_tokens" if metric == "prefill_tps" else "gen_tokens"]
    if not (seconds and tokens and value):
        return value
    duration = tokens / value + seconds
    return tokens / duration if duration > 0 else math.inf


def _holds(task, sides, ends, who, metric, digits, needs, why=None):
    """Ask the clocks only about an order that would otherwise stand. Keep the words for not_ranked when it asks."""
    better, worse = ends[who][1], ends[1 - who][2]
    if not _ahead(better, worse, metric, digits, needs):
        return False
    a, b = sides[who][1], sides[1 - who][1]
    rest, fall, wall = _clock_limits(task, a, b, metric)
    if wall is not None and wall <= 1 + max(needs[1:]) / 100:
        if why is not None:
            why.append(f"by the wall clock the faster side replies at {a['wall_reply']:.2f} tokens a second against {b['wall_reply']:.2f}")
        return False
    if not rest and fall == 1:
        return True

    v, span = better
    w, runs = worse
    factor = 1 / fall if metric == "ttft_ms" else fall
    v, w = _charged(v, a, metric, rest), w * factor
    span = [_charged(x, a, metric, rest) for x in span[:2]] + [span[2]]
    runs = [runs[0] * factor, runs[1] * factor, runs[2]]
    if _ahead((v, span), (w, runs), metric, digits, needs):
        return True
    if why is not None:
        parts = []
        if rest and (fall == 1 or round(rest, 12)):     # subtracting seconds can leave a fraction of a picosecond
            parts.append(f"the faster side leaves {rest:.3g} s of each call out of its times")
        if fall > 1:
            parts.append(f"the slower side lost speed from pass to pass ({100 * (fall - 1):.1f} % to make up)")
        lead = w / v if metric == "ttft_ms" else v / w
        why.append(" and ".join(parts) + (f", leaving a lead of {100 * (lead - 1):.1f} %" if lead > 1 else ", leaving no lead"))
    return False


# What an order never looks past, however large the lead: a reply that failed or drew its tokens at random, another number of threads than the maker's, a number
# known to be timed another way, another context length, two states where nobody has timed one runtime in both (state_line)
NEVER_BEYOND = (public_files.TEST_FILE, REST_APART, WARM_LAUNCH, HOT_RUN, NO_RELEASE, "not timed in the same state", "a reply repeats itself", "a reply was longer", "a reply ended before its token limit", "tokens drawn at random", "not the number of threads", "the number of threads", "the reply did not start at the same place",
                "one side was measured by the Mac and iPhone program", "not the same kind of number", "the first token was not timed by the same clock", "not the same context length", WRONG_CLOCK, COOLED_ONE_SIDE)
HEAVY_WORDS = ("a model of 12 GB or more", "the size of a model file is not known")


WARM_START_TSV = os.path.join(ROOT, "devices", "warm-start.tsv")     # the loss in % that 9 of 10 rows stayed under when a launch on a phone's CPU began so many °C warmer
UNREAD_START = "the processor's clock at the start was not recorded", "a launch did not start at the heat state nominal"
UNREAD_HEAT = "how warm the phone was at the start was not recorded"


@functools.cache
def _warm_start_lines(path):
    """{(device as a page shows it, metric): [(from so many °C on, the loss in %)]}, the largest difference last."""
    found = collections.defaultdict(list)
    if os.path.isfile(path):    # a small tree without the table has none
        with open(path, encoding="utf-8", newline="") as fh:
            for r in csv.DictReader((line for line in fh if not line.startswith("#")), delimiter="\t"):
                found[shown_device(r["device"]), r["metric"]].append((float(r["from_c"]), float(r["loss_pct"])))
    return {k: sorted(v) for k, v in found.items()}


@functools.cache
def _start_temperatures(records):
    """The battery's °C at the start of each launch behind a number, the coolest first, [] where one record does not say it."""
    found = {}
    for source, key in records:
        said = ((source and _raw_file(source) or {}).get(key) or {}).get("conditions") or {}
        if not isinstance(said.get("batteryTemperatureInitialC"), (int, float)):
            return []
        found.setdefault(said.get("launchID") or len(found), said["batteryTemperatureInitialC"])
    return sorted(found.values())


def _unread_start(plat, one, other, metric, blocked):
    """(how many times faster a number on a phone's CPU might have been, words) where no record says how the launches of a side began, clock or heat: what the
    warmest starts were measured to cost on this phone (WARM_START_TSV). (1, "") = the records say it; None for the times = nobody has measured it here, and no lead is enough."""
    clock = any(w.startswith(UNREAD_START) and "not recorded" in w for w in blocked)
    heat = plat == "android" and _on_phone_cpu(plat, one[0]) and _on_phone_cpu(plat, other[0]) and not all(_start_temperatures(tuple(x[1].get("records") or ())) for x in (one, other))
    if not clock and not heat:
        return 1, ""
    loss = [percent for _, percent in _warm_start_lines(WARM_START_TSV).get((shown_device(one[1]["device"]), metric), ())]
    return None if not loss else 1 + max(loss) / 100 if metric == "ttft_ms" else 1 / (1 - max(loss) / 100), UNREAD_HEAT if heat else ""


def condition_name(words):
    """A reason of unlike() without what stands in brackets or behind a colon; the two states of "not timed in the same state" in one order."""
    if state := re.fullmatch(r"not timed in the same state \((.*?) / (.*)\)", words):
        return "not timed in the same state, " + " and ".join(sorted(state.groups()))
    return re.sub(r"( \(|: ).*$", "", words)


def shown_device(device):
    """Return the device display name without its DDP suffix."""
    return device_name(device).split(" (DDP")[0]


def kind_of_task(task):
    return "every chat task" if task.startswith(HEADLINE_TASK) else "every long task"


@functools.cache
def _conditions(path):
    """{(device, place, task or kind_of_task, metric): (times, the conditions that differed in CONDITION_ROWS rows or more)}."""
    if not os.path.isfile(path):    # a small tree without the table
        return {}
    with open(path, encoding="utf-8", newline="") as fh:
        return {(r["device"], r["place"], r["task"], r["number"]): (float(r["times"]), frozenset(
            name for name, rows in re.findall(r"(?:^| \| )(.*?) \(\d+ pairs, (\d+) rows\)", r["conditions"]) if int(rows) >= CONDITION_ROWS)) for r in csv.DictReader(fh, delimiter="\t")}


@functools.cache
def _lines_of(path, *fields):
    if not os.path.isfile(path):    # a small tree without the table
        return frozenset()
    with open(path, encoding="utf-8", newline="") as fh:
        return frozenset(tuple(r[k] for k in fields) for r in csv.DictReader(fh, delimiter="\t"))


def _out_of_the_count(task, arm, a, metric):
    """Is the set of runs behind a number one that CONDITIONS_TSV leaves out? Then the table cannot speak for it."""
    name, arm = os.path.basename(a["campaign"]), arm.split(" ")[0]
    return bool({(name, x, y) for x in (arm, "*") for y in ("all", metric)} & _lines_of(CONDITIONS_LEFT_OUT_TSV, "campaign", "runtime", "number")
                or (name, a["device"], arm, a["model_id"], a["model_file"], task) in _lines_of(changed.table_for(a["device"], COLLAPSED_TSV), "campaign", "device", "runtime", "model_id", "model_file", "task"))


def beyond_conditions(plat, task, one, other, metric="decode_tps", digits=2, why=None):
    """_beyond of the first of _ways_to_hold that gives an order."""
    if task in TEXT_KINDS or any(drafter_of(x[0]) for x in (one, other)):
        return None
    return next((got for way in _ways_to_hold(plat, task, one, other, metric) if (got := _beyond(plat, task, one, other, metric, digits, way, why))), None)


def _beyond(plat, task, one, other, metric, digits, way, why=None):
    """The order of two rows that were not measured alike, where nobody knows what that is worth: (0 or 1, its kind, the words for it, the largest change), None = none.
    The lead, each side at the far end of what is asked about it, is larger by CONDITION_ROOM than the largest change of one row between two of its
    sets of runs on this device, whatever was not alike between them, and all that is not alike here was not alike there either (CONDITIONS_TSV). None for a number
    from a lab's phone, also where only the number shown or only the one read in its place is one: the changes were counted on our own phones. way: one of _ways_to_hold."""
    if any(x[1].get("from_a_lab") for x in (one, other)):
        return None
    (ends, held), where = way, place(plat, one[0])
    blocked, (_, *asked) = _blocked(plat, task, one, other, metric), _needs(plat, task, one, other, metric)
    unknown, apart, gap = math.inf in asked, *(0 if x == math.inf else x for x in asked)
    names = {condition_name(w) for w in blocked if not w.startswith((*HEAVY_WORDS, WARM_WORDS))}
    table, device = _conditions(changed.table_for(one[1]["device"], CONDITIONS_TSV)), shown_device(one[1]["device"])
    times, seen = table.get((device, where, task, metric)) or table.get((device, where, kind_of_task(task), metric)) or (None, ())
    start, no_heat = _unread_start(plat, one, other, metric, blocked)
    if (None in ends or start is None or _warm_start_unknown(plat, task, one, other, metric) or where != place(plat, other[0]) or not times or not blocked and not unknown or not names <= set(seen) or any(n.startswith(NEVER_BEYOND) for n in names)
            or any(_out_of_the_count(task, *x, metric) for x in (one, other))
            or any(r["moved"] == "yes" and r["name"] in (one[1].get("before_repair"), other[1].get("before_repair")) for r in _repairs(REPAIRS_TSV))):
        return None
    heavy = any(w.startswith(HEAVY_WORDS) for w in blocked)
    for who in (0, 1):
        leads = [lead for _, _, lead, _ in held[who]] + [lead for *_, lead in held[1 - who]]
        if None in leads:
            continue
        # what a heavy model may cost stands in the ends already where it was measured (_heat_effect): the larger of the two counts, not both
        least = max(CONDITION_ROOM * times / (_heat_effect(plat, one, other) or 1), HEAVY_COST if heavy else 1, 1 + max([apart, *leads]) / 100, start * (1 + APART_SITTINGS / 100) if start > 1 else 1)
        if _holds(task, (one, other), ends, who, metric, digits, (1, 100 * (least - 1), gap), why):
            said = ", ".join([*blocked, *filter(None, [no_heat]), *(["two sets of runs, and nobody has counted how far two of them differ here"] if unknown else [])])
            return who, AS_PUBLISHED if _own_files(plat, task, one, other, metric) else SAME_BITS, (
                f"not measured alike ({said}); the lead is larger than {CONDITION_ROOM:g} times the largest change that such differences have made on this device's {where} "
                f"between two sets of runs of one program ({times:.2f} times)" + (f", and than {HEAVY_COST:g} times" if heavy else "") + (f", and by a tenth more than the {start:.2f} times that a warmer start was measured to cost here" if start > 1 else "")), times
    return None


def order(plat, task, one, other, metric="decode_tps", digits=2):
    """Which of two numbers is better whatever the open questions turn out to be, and what that says: (0 or 1, SAME_BITS) =
    the runtime is faster; (0 or 1, AS_PUBLISHED) = it is with the file each of them has: the bits of the two files differ or
    are not known, one is made for one context length, or one is an older export, and it stands in no sentence and no count about runtimes. None = no order; two
    numbers of different places (CPU, GPU, NPU) never have one. Where one was held back, it takes a larger lead or there is none (held_back).
    Two numbers of different sets of runs that nobody can compare yet have the order of the set where both ran (read_from), and else, like all that
    were not measured alike, one where the lead is larger than what such differences have made here (beyond_conditions). Two numbers timed in two states have one
    where the lead, made smaller by the line of that difference (state_line), still has one by all these rules; order_notes says so beside it."""
    one, other, _ = read_from(plat, task, one, other, metric, digits)
    if got := _lead(plat, task, one, other, metric, digits):
        return got
    far = beyond_conditions(plat, task, one, other, metric, digits)
    return far and far[:2]


def _in_set(a, campaign):
    """The row of arm_row result `a` as it stands in another of its sets of runs (other_sets), with the open questions of the number it shows."""
    if campaign not in a["set_rows"]:       # a set is read once, whatever the number of pairs
        rows, capped = a["other_sets"][campaign]
        a["set_rows"][campaign] = arm_row(rows, capped)
    there = a["set_rows"][campaign]
    return {**there, "from_a_lab": a["from_a_lab"] or there["from_a_lab"],
            **{k: a[k] for k in ("open", "older_export", "every_reply", "other_file", "replaced", "ignore_prompt_cost") if k in a}}


def read_from(plat, task, one, other, metric="decode_tps", digits=2):
    """(one, other, "") as they are, or the two as they stand in the set of runs that their order is read from, and its folder. Where two rows stand on
    different sets, because one side was measured again alone, and their own numbers show neither an order nor that they are about the same, the newest
    set in which both ran speaks: full on both sides, with the release, the model file and the context length that the rows show, on no side from
    before a repair of this bench. A set where an older program of ours measured one side another way speaks only where there is no other. It speaks only
    if the numbers shown point the same way as it does."""
    (arm, a), (its, b) = one, other
    if metric == "ttft_ms" and (prompt_clock.PACKAGE_PROMPT in (a["ttft_clock"], b["ttft_clock"]) or _different_windows(plat, a, b)):
        return one, other, ""
    if release_mark(a) or release_mark(b) or a["campaign"] == b["campaign"] or place(plat, arm) != place(plat, its) or own_order(plat, task, one, other, metric, digits):
        return one, other, ""
    there = [{x["campaign"], *x.get("other_sets", ())} for x in (a, b)]
    both = sorted(there[0] & there[1], key=lambda c: max((r["timestamp"] or "" for x in (a, b) for r in x.get("other_sets", {}).get(c, ((),))[0]), default=""))
    both = [c for c in both if not any(_ran_older_way(x.get("other_sets", {}).get(c, ((),))[0]) for x in (a, b))] or both
    shown = [ordered_number(plat, task, x, metric) for x in (one, other)]
    if not both or None in shown or about_the_same(plat, task, one, other, metric, digits):
        return one, other, ""
    pair = [(name, x if x["campaign"] == both[-1] else _in_set(x, both[-1])) for name, x in (one, other)]
    got = None if any(x.get("before_repair") for _, x in pair) else own_order(plat, task, *pair, metric, digits)
    now = 0 if (shown[0] > shown[1]) == metric.endswith("_tps") else 1
    return (*pair, both[-1]) if got and shown[0] != shown[1] and now == got[0] else (one, other, "")


def set_words(campaign):
    """What stands beside an order that read_from took from an older set of runs."""
    return f"from the set of runs of {os.path.basename(campaign)[:10]}, where both ran"


def _ways_to_hold(plat, task, one, other, metric):
    """[(the _ends of the two numbers, what held each of them back)] that an order may be read from; it stands where one of them gives it. The first takes other programs beside a launch
    at what they were seen to cost. Where fewer than half of a number's launches had them, the others take those launches at the worst and the best a launch can be: the middle
    one is then still one that ran alone, and nobody has to know what the programs cost."""
    pair = (one, other), (other, one)
    return [([_ends(plat, task, x, metric, y, few=f, in_lead=True) for (x, y), f in zip(pair, few)], [held_back(plat, task, x, metric, y, few=f) for (x, y), f in zip(pair, few)])
            for few in itertools.product(*((False, True) if metric in x[1]["few_beside"] else (False,) for x, _ in pair))]


def _winner(task, sides, ends, held, metric, digits, needs, why=None):
    """The side ahead after allowing for what held either back. Keep the same width when giving the reason."""
    passes, apart, gap = needs
    for who in (0, 1):
        leads = [lead for _, _, lead, _ in held[who]] + [lead for *_, lead in held[1 - who]]
        if None not in leads and _holds(task, sides, ends, who, metric, digits, (passes, max([apart, *leads]), gap), why):
            return who
    return None


def _way_of_the_order(plat, task, one, other, metric, digits):
    """The one of _ways_to_hold that gives the order of two numbers, the first where none does."""
    ways, needs = _ways_to_hold(plat, task, one, other, metric), _needs(plat, task, one, other, metric)
    if None in ways[0][0] or len(ways) == 1:
        return ways[0]
    if _blocked(plat, task, one, other, metric) or all(_winner(task, (one, other), *way, metric, digits, needs) is None for way in ways):
        return next((way for way in ways if _beyond(plat, task, one, other, metric, digits, way)), ways[0])
    return next(way for way in ways if _winner(task, (one, other), *way, metric, digits, needs) is not None)


def own_order(plat, task, one, other, metric="decode_tps", digits=2):
    """order() of the two numbers as they are, timed in one state: an order that needs no words beside it, for a mark in a table and for a page without a place for them."""
    return None if unlike_states(plat, task, one, other) else _lead(plat, task, one, other, metric, digits)


def _lead(plat, task, one, other, metric, digits):
    """The order of two numbers as they are, None = none: what differs between them and has a size is taken off the lead first (_ends)."""
    ways = _ways_to_hold(plat, task, one, other, metric)
    if None in ways[0][0] or _blocked(plat, task, one, other, metric):
        return None
    needs = _needs(plat, task, one, other, metric)
    who = next((w for way in ways if (w := _winner(task, (one, other), *way, metric, digits, needs)) is not None), None)
    return None if who is None else (who, AS_PUBLISHED if _own_files(plat, task, one, other, metric) else SAME_BITS)


def _speed_kept(a, metric):
    """(what the words call it, "the" or "a" counted pass) where a pass of each launch was slower than the one before it (arm_row, slowed): "slowed down" where the last counted
    pass is a slow one, "did not hold its speed" where the engine was as fast again by then."""
    fall, best, last = a["slowed"][metric]
    # A loss of a tenth or less qualifies only through the drop from the first pass to the last.
    return ("did not hold its speed", "a") if fall < SLOWED and last[0] >= SLOWED * best[0] else ("slowed down", "the")


def slowed_words(a, metric, plat=None):
    """How a report says that the device slowed down within the launches of a number (arm_row, slowed), "" = it did not."""
    if not (fall := a["slowed"].get(metric)):
        return ""
    by = 100 * (1 / fall[0] - 1) if metric == "ttft_ms" else 100 * (1 - fall[0])
    if plat in ("linux", "windows"):
        return f"one side slowed down during its runs: a counted pass is {by:.0f} % slower than an earlier pass"
    return (f"one side slowed down during its runs: the counted pass is {by:.0f} % slower than the pass before it" if _speed_kept(a, metric)[0] == "slowed down" else
            f"one side did not hold its speed during its runs: a counted pass is {by:.0f} % slower than the pass before it")


def about_the_same(plat, task, one, other, metric="decode_tps", digits=2, steady=True):
    """Two numbers that meet every condition of an order and are shown to lie near each other are a result, not an open question: "within 5 %" in one
    set of runs (or what set_line says there, up to 10), "within 10 %" in two, where one program alone may differ by _sittings_apart: there the distance and that number together have to
    stay inside. Every run of both sides lies as near to their common middle (steady=False: not asked). "" = they have an order, or nobody can say
    yet: something is in the way (not_ranked says what), a side has too few passes, or what widens the line of an order (other programs, a single
    launch, an open question, another state) leaves room for a real difference."""
    pair = (one, other), (other, one)
    ends = [_ends(plat, task, x, metric, y) for x, y in pair]
    (passes, apart, gap), leads = _needs(plat, task, one, other, metric), [lead for x, y in pair for _, _, *both in held_back(plat, task, x, metric, y) for lead in both]
    if None in ends or any(lead != 0 for lead in leads) or unlike_states(plat, task, one, other) or _blocked(plat, task, one, other, metric) or own_order(plat, task, one, other, metric, digits):
        return ""
    if min((shown[1] or [0, 0, 0])[2] for shown, _, _ in ends) < passes:
        return ""
    if one[1]["campaign"] == other[1]["campaign"]:
        line = set_line(plat, place(plat, one[0]), metric, task, one[1].get("device", ""))      # one program may lie that far from itself: past APART_SITTINGS nothing is "about the same"
        room = line if max(apart, gap) <= line <= APART_SITTINGS else -1
    else:
        line, room = APART_SITTINGS, APART_SITTINGS - _sittings_apart(plat, task, one, other, metric)
    # as they are shown, and with each at its best against the other at its worst
    (v, worst_v, best_v), (w, worst_w, best_w) = [[x[0] for x in side] for side in ends]
    near = room >= 0 and all(abs(x - y) <= min(x, y) * room / 100 for x, y in ((v, w), (best_v, worst_w), (worst_v, best_w)))
    still = not steady or all(abs(x - (v + w) / 2) <= (v + w) / 2 * line / 100 for shown, _, _ in ends for x in shown[1][:2])
    return f"within {line:g} %" if near and still else ""


def doubt(plat, task, one, other, metric="decode_tps"):
    """How many times nearer two numbers may truly lie than they are shown, by everything that has a size: how far each may be off (_ends), and what two sessions,
    a single launch or other programs beside a run are worth. None = something stands between them that has no size."""
    one, other, _ = read_from(plat, task, one, other, metric)
    pair = (one, other), (other, one)
    ends, held = _way_of_the_order(plat, task, one, other, metric, 2)
    leads = [lead for side in held for _, _, *both in side for lead in both]
    far = beyond_conditions(plat, task, one, other, metric)
    if None in ends or None in leads or _blocked(plat, task, one, other, metric) and not far:
        return None

    def speed(value):
        return value if metric != "ttft_ms" else 1 / value if value > 0 else math.inf

    values = [speed(side[0][0]) for side in ends]
    who = int(values[1] > values[0])
    (_, a), (_, b) = pair[who]
    rest, fall, wall = _clock_limits(task, a, b, metric)
    slowest = speed(_charged(ends[who][1][0], a, metric, rest))
    fastest = speed(ends[1 - who][2][0]) * fall
    loss = values[who] / slowest * fastest / values[1 - who] if slowest else math.inf
    if wall:
        loss = max(loss, values[who] / values[1 - who] / wall)
    size = loss * (max(CONDITION_ROOM * far[3], 1 + max([0, *leads]) / 100) if far else 1 + max(*_needs(plat, task, one, other, metric)[1:], *leads, 0) / 100)
    return round(size, 2) if size < math.inf else None


OVERLAP = "the runs of the two overlap, or they are too few: it takes more of them"
SCATTER = "the runs of one side lie too far apart to call the two about the same"
NEAR_FIRST = f"the first tokens are {FIRST_TOKEN_APART:g} ms or less apart"


def undecided(plat, task, one, other, metric="decode_tps", digits=2):
    """What a pair without an order is when not_ranked has nothing against it but the files."""
    if same := about_the_same(plat, task, one, other, metric, digits):
        return f"about the same ({same})"
    if about_the_same(plat, task, one, other, metric, digits, steady=False):
        return SCATTER
    values = [ordered_number(plat, task, x, metric) for x in (one, other)]
    if metric == "ttft_ms" and None not in values and abs(values[0] - values[1]) <= FIRST_TOKEN_APART:
        return NEAR_FIRST
    return _overlap(one, other, metric) or OVERLAP


def _overlap(one, other, metric):
    """That the runs behind two numbers overlap, and from where to where they go; "" = they do not, or a side has no range."""
    spans = [x[1]["ranges"][metric] for x in (one, other)]
    if None in spans or max(r[0] for r in spans) > min(r[1] for r in spans):
        return ""
    what = "starts" if all(r[2] <= len(x[1]["launches"]) for r, x in zip(spans, (one, other))) else "runs"
    return f"the {what} of the two overlap: " + " against ".join(" to ".join(f"{v:,.0f}" if v >= 100 else f"{v:.1f}" for v in r[:2]) for r in spans) + (" ms" if metric == "ttft_ms" else " tok/s")


def why_none(plat, task, one, other, metric="decode_tps", digits=2):
    """Why two numbers have no order, in phrases: what not_ranked finds, and where that is nothing but the files, what the numbers themselves say (undecided) before it.
    That the runs of the two overlap is said beside every other reason too: without it the reasons read as if they alone stood against an order."""
    why, files = not_ranked(plat, task, one, other, metric, digits), (_own_files(plat, task, one, other, metric), _heavier_file(one, other))
    if all(w in files for w in why):
        return [undecided(plat, task, one, other, metric, digits), *why]
    return [*why, *filter(None, [_overlap(one, other, metric)])]


# What stands between two numbers is one of two kinds. Here: they were not measured side by side, or something was not alike and nobody knows what that is worth. It takes
# the order away and says nothing against either number. Every other reason is something known that could turn what the two numbers say. A phrase of _blocked counts by its beginning.
NOT_SIDE_BY_SIDE = (
    "measured on different days", "measured in different sessions", "not measured in turns", "a model of 12 GB or more heats", "the size of a model file is not known",
    "one side has a single launch", "one side has fewer than", "one of the two phones is in a device lab", "not known to be measured inside one job",
    "not timed in the same state", "a launch did not start at the heat state", "a run started with less than", "the processor's clock", "the lab phone did not hold",
    "the first token was not timed by the same clock", "the context length was not recorded", "not the same context length", OTHER_PROMPT, OTHER_WORDING, "the number of", "the cores were not recorded",
    "the reply had not the same number of tokens", "a reply ended before", "a reply was longer", "tokens drawn at random", "not the same kind of number",
    "whether anybody can download")
ONE_SITTING = ("measured on different days", "measured in different sessions")    # what one more set of runs with both sides settles


def _without_unsized(a, metric):
    """arm_row result `a` without what is held against its number and has no size: a question of the kind "side" (read_questions)."""
    asked = a.get("open", {}).get(metric) or {}
    if asked.get("side") and asked["times"] is None:
        a = dict(a, open={**a["open"], metric: {**asked, "times": asked["sized"]}})
    return a


def _turning(plat, task, one, other, metric, who):
    """What is known to stand between two numbers and could turn them, `who` being ahead: the phrases of _blocked that are no NOT_SIDE_BY_SIDE, without those that can only have
    held the number back that is ahead all the same."""
    ahead, behind = (one, other)[who], (one, other)[1 - who]
    held = {_build_lacks(plat, ahead, metric), (ahead[1].get("ceiling_fell") or "").replace("these launches", "the launches of one side")}
    held -= {_build_lacks(plat, behind, metric), (behind[1].get("ceiling_fell") or "").replace("these launches", "the launches of one side"), ""}
    after_prompt = behind[1]["empty_context"] and not ahead[1]["empty_context"]     # a reply from an empty context is the faster one
    return [w for w in _blocked(plat, task, one, other, metric)
            if not w.startswith(NOT_SIDE_BY_SIDE) and w not in held and not (after_prompt and w.startswith("the reply did not start at the same place"))]


def _place_line(plat, task, one, other, metric):
    """How many % two sets of runs of one program lie apart at this place by themselves, the wider one of the two runtimes (scripts/changed.py, which holds two versions of a
    runtime against each other). None = nobody counts that number: a first token, or a runtime without a name there."""
    word = {"decode_tps": "decode", "prefill_tps": "prefill"}.get(metric)
    places = [(a["device"], changed.processor(plat, arm), changed.runtime(arm), task, word) for arm, a in (one, other)]
    return None if not word or None in [x[2] for x in places] else max(changed.place_limit(*x) for x in places)


def by_numbers(plat, task, one, other, metric="decode_tps", digits=2):
    """How a page may show two numbers: (step, the one that is ahead or None, would one more set of runs with both sides decide it?). The steps:
      order            the runtime is faster (order, same bits)
      own files        the order stands and says the bits of both files (order, with each runtime's own file)
      level            about the same (about_the_same)
      by the numbers   no order, but the numbers name one: it is ahead by more than the line of such a pair and than everything that has a size, and nothing known could turn it.
                       What is missing is a measurement under the same conditions, or the size of a condition. Never "faster"
      open             something known could turn it, or the two lie too near each other"""
    if release_mark(one[1]) or release_mark(other[1]):
        return "open", None, False
    if got := order(plat, task, one, other, metric, digits):
        return "order" if got[1] == SAME_BITS else "own files", got[0], False
    if about_the_same(plat, task, one, other, metric, digits):
        return "level", None, False
    if any(_out_of_the_count(task, *x, metric) for x in (one, other)):      # its reply collapsed, or its set is left out of every count: known to be wrong, not by how much
        return "open", None, False
    bare = [(x[0], _without_unsized(x[1], metric)) for x in (one, other)]
    values, needs = [ordered_number(plat, task, x, metric) for x in bare], _needs(plat, task, one, other, metric)
    if None in values:
        return "open", None, False
    shown = [(v, x[1]["ranges"][metric] or [v, v, 1]) for v, x in zip(values, bare)]
    who = next((w for w in (0, 1) if _ahead(shown[w], shown[1 - w], metric, digits, (1, APART, 0))), None)
    ends = [_ends(plat, task, x, metric, y, sized=True, in_lead=True) for x, y in (bare, bare[::-1])]
    if who is None or None in ends:
        return "open", None, False
    leads = [lead for *_, lead, _ in held_back(plat, task, bare[who], metric, bare[1 - who])] + [lead for *_, lead in held_back(plat, task, bare[1 - who], metric, bare[who])]
    if None in leads or _turning(plat, task, one, other, metric, who):
        return "open", None, False

    def holds(apart, gap):
        return _holds(task, bare, ends, who, metric, digits, (1, max(apart, *leads, 0), gap))
    lacking = [w for w in not_ranked(plat, task, one, other, metric, digits) if not w.startswith("the model files ")]
    if SAMPLER_COST in lacking or PROMPT_COST in lacking:
        return "open", None, False
    sitting = bool(lacking) and all(w.startswith(ONE_SITTING) for w in lacking) and min(r[2] for _, r in shown) >= needs[0] and holds(APART, 0)
    line = [_place_line(plat, task, one, other, metric) if n == math.inf else n for n in needs[1:]]     # where the order's own table does not know the line
    return ("by the numbers", who, sitting) if None not in line and holds(*line) else ("open", None, sitting)


def _own_files(plat, task, one, other, metric):
    """Why an order between two numbers says nothing about their runtimes, "" = it does."""
    (arm, a), (_, b) = one, other
    apart, contexts = bits_apart(a, b), [context_words(plat, task, x) for x in (one, other)]
    if apart is None:
        return "the model files are not known to have the same bits"
    if apart:
        return f"the model files have different bits ({', '.join(apart)})"
    if arm.split(" ")[0] == other[0].split(" ")[0] and contexts[0] == contexts[1]:
        return ""
    if any(_made_for_one_length(plat, x[0]) for x in (one, other)):
        return f"a model file made for one context length ({' / '.join(contexts)})"
    if not _length_effect(plat, task, one, other, metric):
        if any(_runs_longer(plat, x) for x in (one, other)):
            return f"a model file runs with the context length it was built for ({' / '.join(contexts)}), and nobody has measured what that length costs the other runtime"
        return "the context length that a model file runs with is not on record, and nobody has measured what a longer one costs the other runtime"
    return _older(plat, *one) or _older(plat, *other)


def not_ranked(plat, task, one, other, metric="decode_tps", digits=2, plain=False):
    """Why neither of two runtimes may be called faster: phrases a reader can see, [] = nothing but the numbers themselves
    decides; of an order that beyond_conditions gives, its words. Whatever _blocked() finds, too few passes, two sessions whose numbers lie near each other, files that are not
    alike (order may still name one, of the second kind), and the open questions that leave the order open: one
    side ahead now and not at the far end of what is asked. plain: against own_order() alone."""
    if not plain:
        one, other, _ = read_from(plat, task, one, other, metric, digits)
    clocks = []
    if far := None if plain else beyond_conditions(plat, task, one, other, metric, digits, clocks):
        return [far[2], *filter(None, [_state_note(plat, task, one, other, metric), _own_files(plat, task, one, other, metric)])]
    # Give the reason only where this allowance alone took away an order or a tie, including
    # an order between two sets of runs whose conditions differed.
    if any(prompt_allowance(plat, task, x, y, metric) for x, y in ((one, other), (other, one))) and not _lead(plat, task, one, other, metric, digits):
        without = [(arm, dict(a, ignore_prompt_cost=True)) for arm, a in (one, other)]
        # An older set where both ran may have supplied the lost order.
        if (own_order if plain else order)(plat, task, *without, metric, digits) or (
                about_the_same(plat, task, *without, metric, digits) and not about_the_same(plat, task, one, other, metric, digits)):
            return [PROMPT_COST, *filter(None, [_own_files(plat, task, one, other, metric)])]
    if bool(one[1].get("sampler")) != bool(other[1].get("sampler")) and not _lead(plat, task, one, other, metric, digits):
        without = [(arm, dict(a, sampler="")) for arm, a in (one, other)]
        if _lead(plat, task, *without, metric, digits) or not plain and beyond_conditions(plat, task, *without, metric, digits):
            return [SAMPLER_COST, *filter(None, [_own_files(plat, task, one, other, metric)])]
    reasons, needs = _blocked(plat, task, one, other, metric), _needs(plat, task, one, other, metric)
    reasons += dict.fromkeys(clocks)
    check_clocks = not reasons or reasons == [UNFIT]
    if (states := unlike_states(plat, task, one, other)) and state_line(plat, task, one, other, metric):
        reasons.append(_state_note(plat, task, one, other, metric) if not plain and _lead(plat, task, one, other, metric, digits) else _whys([("not timed in the same state", *states)])[0])
    asked = [_asked(plat, task, *x, metric) for x in (one, other)]
    shut = list(dict.fromkeys(w for q in asked if q.get("times", 1) is None for w in q["words"]))
    a, b = (_ends(plat, task, x, metric, y, in_lead=True) for x, y in ((one, other), (other, one)))
    if a and b:
        (v, runs), (w, others) = a[0], b[0]
        if needs[0] > 2 and min((r or [0, 0, 0])[2] for r in (runs, others)) < needs[0]:
            reasons.append(f"one side has fewer than {needs[0]} counted passes")
        fewest = min(len(x[1]["launches"]) for x in (one, other))
        launches = f"{fewest} launch{'es' * (fewest > 1)}"
        if needs[2] == math.inf:
            reasons.append(f"with {launches} on one side no lead is enough here: two runs of one program lie too far apart, or nobody knows how far")
        elif needs[2] > APART and not any(_ahead(x, y, metric, digits, needs) for x, y in ((a[0], b[0]), (b[0], a[0]))):
            reasons.append(f"measured with {launches} on one side, and the slowest launch of the faster side is not more than {needs[2]:g} % ahead of the fastest of the other")
        if needs[1] == math.inf and set_line(plat, place(plat, one[0]), metric, task, one[1].get("device", "")) == math.inf:
            reasons.append(NO_LINE)
        elif needs[1] == math.inf:
            reasons.append("measured in different sessions, and how far two of them differ here by themselves is not known")
        elif needs[1] > APART and abs(v - w) <= min(v, w) * needs[1] / 100:
            inside = one[1]["campaign"] == other[1]["campaign"]
            if inside and needs[1] == set_line(plat, place(plat, one[0]), metric, task, one[1].get("device", "")):
                reasons.append(f"no more than {needs[1]:g} % apart, and one program has been that far from itself here inside one set of runs")
            else:
                reasons.append(f"measured {'with a single launch on one side' if inside else 'in different sessions'} and no more than {needs[1]:g} % apart")
    ways = _ways_to_hold(plat, task, one, other, metric)
    held = ways[0][1]
    failed = []
    if a and b and (check_clocks or any(held)):
        if all(_winner(task, (one, other), *way, metric, digits, needs, failed) is None for way in ways):
            if check_clocks:
                reasons += dict.fromkeys(failed)
        else:
            held = ([], [])
    if any(held):
        said = [(why, None) for why, *leads in held[0] + held[1] if leads[1:] != [0, 0]]
        for who, x, y in ((0, a, b), (1, b, a)) if a and b else ():
            if _ahead(x[1], y[2], metric, digits, needs):       # one side would be ahead: only what keeps it from being called that
                leads = [(why, lead) for why, _, lead, _ in held[who]] + [(why, lead) for why, *_, lead in held[1 - who]]
                said = [(why, lead) for why, lead in leads if lead is None or not _ahead(x[1], y[2], metric, digits, (needs[0], max(needs[1], lead), needs[2]))]
        reasons += dict.fromkeys(why + (f", and a lead of {lead} % or less proves nothing then" if lead else "") for why, lead in said)
    if files := _own_files(plat, task, one, other, metric):
        reasons += filter(None, (files, metric == "decode_tps" and _heavier_file(one, other)))
    if shut or not (a and b) or any(_ahead(x[1], y[2], metric, digits, needs) for x, y in ((a, b), (b, a))):
        return reasons + shut
    could = any(x[2][0] in (0, math.inf) or _ahead(x[2], y[1], metric, digits, needs) for x, y in ((a, b), (b, a)))
    weight = []
    for x, y in ((one, other), (other, one)):
        if ms := _hidden_tag_ms(plat, task, x, y, metric):
            weight.append(("one engine keeps the tag of the thought back" if _reply_starts(tuple(x[1]["records"])) else
                           f"no reply of {x[0]} could be read, and that engine may keep the tag of a thought back")
                          + f": its first token may have come {ms:.0f} ms before its first text")
    weight += dict.fromkeys(w for x in (one, other) if (w := slowed_words(x[1], metric, plat)))
    if (_reserve_effect(plat, task, *((one, other) if (a[0][0] < b[0][0]) == (metric == "ttft_ms") else (other, one)), metric) or 1) > 1:      # only the better number owes it
        weight += _whys([("not the same context length", *(context_words(plat, task, x) for x in (one, other)))])
    slower = (one, other) if a and b and (a[0][0] < b[0][0]) == metric.endswith("_tps") else (other, one)
    if (_warm_start_effect(plat, *slower, metric) or 1) > 1:
        weight.append(_warm_start_words(plat, *slower, metric))
    if (_heat_effect(plat, one, other) or 1) > 1:
        weight.append(f"{_heat_words(plat, one, other)} (up to {HEAVY_COST} times)")
    weight += dict.fromkeys(f"{runtime_name(x[0])}'s reply is that of the second pass alone: the middle one of passes 2 to 4 was up to {by:g} times as fast"
                            for x, y in ((one, other), (other, one)) if _engine(x[0]) != _engine(y[0]) and (by := _second_pass_effect(plat, x, metric)) > 1)
    if metric == "ttft_ms" and not any("one side thinks" in r for r in reasons) and (found := _one_thinks(task, one[1], other[1])):
        weight += _whys([("one side thinks before it answers", *found)])
    return reasons + ([w for q in asked for w in q.get("words", [])] + weight
                      + _whys(u for u in unlike(plat, task, one, other, metric) if u[0] == OTHER_PROMPT and not any(OTHER_PROMPT in r for r in reasons))
                      if could else [])


UNLIKE_STATES = "taken in unlike states"       # how the words of an order between two numbers of two states begin


def _state_note(plat, task, one, other, metric, names=()):
    """The words that an order of two numbers timed in two states carries, with the ※ of a page (state_line), "" = they were timed in one, or no such line is known."""
    if not (line := state_line(plat, task, one, other, metric)):
        return ""
    how = {NEW_ENGINE: "with a new engine for each run", FULL_PASS: "after a full run on the same engine", FIRST_PASS: "in the first run of the program", START_UP_RUN: "after a short run at the start of the program"}
    said = ", ".join(f"{name} {how[state]}" for name, state in zip(names or [runtime_name(x[0]) for x in (one, other)], unlike_states(plat, task, one, other)))
    return f"{UNLIKE_STATES} ({said}); the lead is more than {widths.STATE_ROOM:g} times the largest effect of that difference on record here ({line[2]:g} %)"


def _launch_records(launched, metric, clock):
    """The passes behind this number, grouped as its median is read. A pass without this speed, or on another clock, gives it nothing."""
    def record(r):
        if not fnum(r.get(metric)) or metric == "ttft_ms" and prompt_clock.clock_of(r) != clock:
            return None
        if metric == "prefill_tps" and run_flags.PROMPT_CLOCK_EARLY in run_flags.row_flags(r):
            return None
        # On a computer llama-bench can put several counted repetitions in one record (_fall).
        times = len((r.get(f"{metric}_counted") or "").split()) or 1
        return [(r.get("source") or "", r.get("source_record") or "")] * times
    return [[key for run in runs for key in run] for runs in _by_launch(launched, metric, record)]


def pass_counts(a, metric):
    """How many passes gave each launch its number, independent of the order of the launches."""
    return sorted(map(len, a["launch_records"][metric]))


def _launch_words(counts):
    launches = f"{len(counts)} launch{'es' if len(counts) != 1 else ''}"
    if counts[0] == counts[-1]:
        return f"{launches} of {counts[0]} counted pass{'es' if counts[0] != 1 else ''}"
    return f"{launches} with {', '.join(map(str, counts[:-1]))} and {counts[-1]} counted passes"


def runs_said(counts, words):
    """One pass per launch: the row may give the number already, also as the denominator of its clock mark."""
    return counts[-1] == 1 and bool(re.search(rf"\b{len(counts)} launches\b|\bof {len(counts)} runs\)", words))


def before_launch(a, metric):
    """Most cores busy just before a launch behind this number. The summary may give the log of the counted passes instead.
    Without a reading for each launch we cannot say that one side was quiet."""
    from build_summary import beside_cores_of
    loads = []
    for launch in a["launch_records"][metric]:
        seen = [v for d in _records({"records": launch}) if (v := beside_cores_of(d, before=metric)) is not None]
        if not seen:
            return None
        loads.extend(seen)
    return max(loads, default=None)


def start_charge(a, metric):
    """Lowest battery level at the start of a counted pass on an iPhone. start_battery holds only levels below 20 %."""
    records = [key for launch in a["launch_records"][metric] for key in launch]
    levels = [run_flags.battery_at_start(d) for d in _records({"records": records})]
    return min(levels) if levels and len(levels) == len(records) and None not in levels else None


def starts_apart(loads):
    """At least one core on just one side, or a whole core between two busy starts."""
    return None not in loads and max(loads) >= 1 and (min(loads) < 1 or max(loads) >= min(loads) + 1)


def _launch_notes(plat, task, two, metric, names, notes, older=False):
    """older: the rows beside the order are of other runs, so they do not say what held these back."""
    counts = [pass_counts(a, metric) for _, a in two]
    if all(counts) and counts[0] != counts[1] and not any("one side has a single launch" in n for n in notes):
        if not all(c[-1] == 1 and runs_said(c, " ".join(row_notes(plat, task, x, two))) for c, x in zip(counts, two)):
            yield " and ".join(f"{name} had {_launch_words(c)}" for name, c in zip(names, counts))
    start = []
    if plat == "ios" and all(a["start_battery"] is None for _, a in two):
        charge = [start_charge(a, metric) for _, a in two]
        if None not in charge and charge[0] != charge[1]:
            start.append("the lowest battery level at the start of a counted pass was " +
                         " and ".join(f"{level} % for {name}" for level, name in zip(charge, names)))
    loads = [before_launch(a, metric) if a.get("beside_read") != LOAD_READ else None for _, a in two]
    if starts_apart(loads):
        high = loads.index(max(loads))
        if older or not any("other programs" in why for why, *_ in held_back(plat, task, two[high], metric, two[1 - high])):
            less = "less than one" if min(loads) < 1 else f"up to {min(loads):.1f}"
            start.append(f"other programs used up to {max(loads):.1f} cores just before a launch of {names[high]}, {less} before {names[1 - high]}'s")
    if start:
        yield ", and ".join(start)


def _bench_note(plat, task, two, names):
    """Two lengths of which the rows show only one: llama-bench set its own from the task."""
    for i, (arm, a) in enumerate(two):
        if _as_needed(plat, task, arm) and not _asked_length(a):
            length, other = (reserved_tokens(plat, task, two[j]) for j in (i, 1 - i))
            if length and other and length != other:
                how = "was asked for" if own_length(plat, two[1 - i]) is None else "reserved"
                return f"{names[i]} reserved a context of {length:,} tokens for this task and {names[1 - i]} {how} {other:,}"
    return ""


def order_notes(plat, task, one, other, metric, names=(), files=True):
    """What an order rests on, in sentences for a reader: the bits of two unlike files (files=False: the caller says them), the context length at which both are
    compared, what may have held the slower side back or helped the faster one and is smaller than the lead, and two prompts that were not of one length. names: of the two runtimes, default runtime_name. [] = nothing to say, or no order."""
    beside = one, other
    one, other, older = read_from(plat, task, one, other, metric)
    if not (got := order(plat, task, one, other, metric)):
        return []
    names, out, (ahead, behind) = names or [runtime_name(x[0]) for x in (one, other)], [set_words(older)] if older else [], (got[0], 1 - got[0])
    if percent := prompt_allowance(plat, task, (one, other)[ahead], (one, other)[behind], metric):
        out.append(f"LiteRT-LM read one repeated token here and up to {percent:g} % was taken off its lead for that")
    # the rows beside an order from an older set are of other runs: they do not say how that set chose its tokens
    out += [f"{name}: {a['sampler']}" for name, (_, a), (_, row) in zip(names, (one, other), beside) if older and a.get("sampler") and a["sampler"] != row.get("sampler")]
    if plat == "android":
        out += [f"{name}: {note}" for name, (arm, a) in zip(names, (one, other)) for note in android_marks(task, arm, a)]
    elif plat == "ios":
        out += [f"{name}: heat at the end: {', '.join(a['hot_end'])}" for name, (_, a) in zip(names, (one, other)) if a.get("hot_end")]
    if files and (said := files_note(one, other, names)):
        out.append(said)
    if far := beyond_conditions(plat, task, one, other, metric):
        out.append(far[2])
    out += filter(None, [_state_note(plat, task, one, other, metric, names)])
    # The launches and passes behind this metric, and the looks just before them, explain the order without deciding it.
    labels = names if names[0] != names[1] else ("the first row", "the second row")
    out += _launch_notes(plat, task, (one, other), metric, labels, out, older)
    if note := _bench_note(plat, task, (one, other), labels):
        out.append(note)
    prompts = [x[1]["prompt_tokens"] for x in (one, other)]
    if all(prompts) and prompts_unlike(*prompts):
        out.append(f"{labels[0]} read {prompts[0]:,.0f} prompt tokens and {labels[1]} read {prompts[1]:,.0f}: the lead is larger than that can be worth")
    if any(lengths := _asked_lengths(plat, task, one, other)):
        free = next((i for i in (1, 0) if _any_length(plat, (one, other)[i], metric)), None)
        against = f"({lengths[ahead]:,} against {lengths[behind]:,} tokens)"
        out.append(f"compared at a context of {lengths[1 - free]:,} tokens: {names[free]} is as fast whatever length it reserves" if free is not None else
                   f"{names[ahead]} reserved the longer context {against} and is ahead all the same" if lengths[ahead] > lengths[behind] else
                   f"{names[ahead]} reserved the shorter context {against}: the lead is larger than that can be worth")
    if (warm := _warm_start_words(plat, (one, other)[behind], (one, other)[ahead], metric, names[behind])) and not (far and WARM_WORDS in far[2]):
        out.append(f"{warm}: the lead is larger")
    if (_heat_effect(plat, one, other) or 1) > 1:
        large = "a model file of 12 GB or more" if True in [_heavy(plat, x) for x in (one, other)] else "a large model file (the size of one is not known)"
        out.append(f"the runs did not take turns, and with {large} that may cost up to {HEAVY_COST} times: the lead is larger")
    if ms := _hidden_tag_ms(plat, task, (one, other)[behind], (other, one)[behind], metric):
        out.append(f"{names[behind]}'s first token may have come {ms:.0f} ms before its first text: the lead is larger")
    slower = (one, other)[behind]
    if (form := form_answer(plat, task, slower, metric)).factor > 1 and any(x.get("package", "-") == "-" for x in form.used):     # a package has its own sentence
        extra = "" if form.foreign else ("; " if form.most else ": ") + "the lead is larger"
        out.append(f"another public form of {names[behind]} {_form_size(form)}{extra}")
    return out + form_notes(plat, task, slower, metric, names[ahead]) + list(filter(None, [_untried_file(plat, *slower)]))


def order_words(plat, task, one, other, metric="decode_tps", digits=2, names=()):
    """order() as a report says it, with the two names a reader knows (default: the arms): "LiteRT-LM is faster (same bits)";
    by the second kind only whose number is the better one and with which files, never that a runtime is faster; or
    "no order: " and why."""
    names, shown = names or (one[0], other[0]), (one, other)
    one, other, _ = read_from(plat, task, one, other, metric, digits)
    got = order(plat, task, one, other, metric, digits)
    counts = [x[1]["prompt_tokens"] for x in (one, other)]
    beside = ""
    if all(counts) and counts[0] != counts[1] and not prompts_unlike(*counts):       # order_notes says it of two lengths that are further apart
        beside = f"; {names[0]}'s prompt had {counts[0]:.0f} tokens, {names[1]}'s {counts[1]:.0f}"
    held = got and _way_of_the_order(plat, task, one, other, metric, digits)[1]
    all_the_same = got and "".join(
        f"; {says.format(names[who])}" + (f"; {what}" if leads != [0, 0] else "")
        for who, what in ((got[0], "it was faster all the same"), (1 - got[0], "the lead is larger than what they are known to cost"))
        for _, says, *leads in held[who])
    all_the_same = got and all_the_same + "".join(f"; {n} {_speed_kept(a, metric)[0]} during its runs, and the order holds for its fastest and its last pass too"
                                                  for n, (_, a) in zip(names, (one, other)) if a["slowed"].get(metric))
    if got and metric == "ttft_ms" and (found := _one_thinks(task, one[1], other[1])):
        beside += f"; {names[found.index('thinks first')]} thinks before it answers, {names[found.index('answers at once')]} answers at once"
    all_the_same = got and all_the_same + "".join(f"; {note}" for note in order_notes(plat, task, *shown, metric, names, files=got[1] == SAME_BITS))

    if got and got[1] == SAME_BITS:
        return f"{names[got[0]]} is faster ({SAME_BITS}){_length_words(plat, task, one, other, metric, names)}{all_the_same}{beside}"
    if got:
        files = "; ".join(f"{name}: {bits_words(a)}" + (f", {old}" if (old := _older(plat, arm, a)) else "")
                          for name, (arm, a) in zip(names, (one, other)))
        better = "lower" if metric == "ttft_ms" else "higher"
        return f"the {better} number is {names[got[0]]}'s, {AS_PUBLISHED} ({files}){all_the_same}{beside}"
    return "no order: " + "; ".join(why_none(plat, task, one, other, metric, digits))


def ranks(plat, task, line, metric="decode_tps", digits=2):
    """line: {key: (arm, arm_row result)}, the numbers of one comparison -> {key: "best"}: ahead of every other
    number of the same place (CPU, GPU, NPU). An order of the second kind can count when RANK_AS_PUBLISHED is set.
    A number that is in no order for its reply (settled) does not stand in the way of the
    others: they are ranked without it, and without a second file of one of them (read_files)."""
    line = {k: one for k, one in line.items() if not release_mark(one[1]) and _not_public(one[1]) != public_files.TEST_FILE}
    line = {k: one for k, one in read_files(plat, task, settled(plat, task, line)).items() if _ends(plat, task, one, metric) and not one[1].get("other_file")
            and (one[1].get("every_reply") or not headline_reply(plat, task, one[1], "told"))}

    def leads(k, o):
        got = own_order(plat, task, line[k], line[o], metric, digits)
        return bool(got) and got[0] == 0 and (got[1] == SAME_BITS or RANK_AS_PUBLISHED or rank_files(line[k][1], line[o][1]))
    out = {}
    for key in line:
        # a half of a pair with and without a helper model has no order with the others, and takes no rank from them
        rest = [k for k in line if k != key and place(plat, line[k][0]) == place(plat, line[key][0])
                and drafter_of(line[k][0]) == drafter_of(line[key][0])]
        if rest and all(leads(key, k) for k in rest):
            out[key] = "best"
    return out


def fastest(plat, task, line, metric="decode_tps", digits=2):
    """line: the numbers of one place, as ranks takes them -> (the key of its best one or None, {the key of a number that is shown as high
    or higher: [why it is in no order]}). ranks leaves a number that is in no order out and names the best of the others, which is right
    for a colour that says so. A sentence or a count calls that one the fastest only where the second part is empty. A number is compared as it is painted,
    and one of which nobody knows how long its first step took by the best that it may be. Where only such an estimate keeps the best of the
    others from being ahead of all, that one is named with the estimate beside it."""
    def leader(line):
        return next((k for k, rank in ranks(plat, task, line, metric, digits).items() if rank == "best"), None)

    clock, words_of = {"prefill_tps": ("prefill_open", "prompt_words"), "ttft_ms": ("ttft_open", "ttft_words")}.get(metric, ("", ""))
    guessed = {k for k, one in line.items() if one[1].get(clock)}
    best, line = leader(line), settled(plat, task, line)
    stands = best is not None
    if not stands and guessed:
        best = leader({k: one for k, one in line.items() if k not in guessed})
    if best is None:
        return None, {}

    def shown(one):
        a = one[1]
        value = next(v for v in a[clock] if v) if a.get(clock) else a["prefill"] if metric == "prefill_tps" and a["prefill_ordered"] is None else painted(plat, task, one, metric)
        return value and round(value, digits) * (1 if metric.endswith("_tps") else -1)

    def why(arm, a):
        asked, told = _asked(plat, task, arm, a, metric), "" if a.get("every_reply") else headline_reply(plat, task, a, "told")
        return [told] * bool(told) + (asked["words"] if asked.get("times", 1) is None else []) + (a[words_of] if a.get(clock) else [])
    found = {k: words for k, one in line.items() if k != best and shown(one) and shown(one) >= shown(line[best]) and (words := why(*one))}
    return (best, found) if stands or guessed & line.keys() <= found.keys() else (None, {})


# Open questions: what is not measured yet and could move a number. A caller can give a JSON file of them, with each cell in
# that file's own words (question_cell). One line of its "holds":
#   which   filters, all of which must match (QUESTION_FILTERS; from, before: releases, or builds of llama.cpp; measured_from,
#           measured_before: days; decode_from_empty; past_limit: the reply ran past the task's limit; except: filters of the same
#           kind for numbers the line leaves to another line; list + faults: a table beside the file, for a question about single numbers)
#   times   {metric: how many times better the number may truly be, as it was measured}; or compare false + metrics: the
#           number is held against nothing. A factor of 1 (with "always") only says something of a number: so does a line about
#           something that may be faster by nobody knows how much, which takes no order away
#   worse   {metric: how many times worse it may truly be}, for metrics that `times` names
#   words   what a reader sees
#   llama_file  true: times is what llama.cpp's Q4_0 file was measured to give, so _untried_file says nothing about it
#   older_export true, in place of times: the same weights are known, from a run in turns, to run more than 5 % faster in a
#           newer export for the same engine; an order of such a number says nothing about its runtime
#   lead    {metric: how many times better the number has to be}: only on a line that a rule here answers (ANSWERED_BY_A_RULE), as an order
#           does not read it
#   note    true: the line only says something of a number, so its factors are 1. A size that is no number ("any") makes a line a note, too
#   kind    of a line with compare false. "side": the number was only not measured beside the others; "turn" (the default): something known is
#           wrong with it (by_numbers)
#   name, who, why, always, once, second_pass, words_here, since, ends, reason: for whoever shows the numbers; no order reads them
QUESTION_FILTERS = {"runtimes": "runtime", "platforms": "platform", "devices": "device_display", "backends": "backend",
                    "tasks": "task", "models": "model", "regimes": "regime", "quants": "quant", "bits": "bits",
                    "sources": "source", "in_turn": "in_turn"}
_MORE_FILTERS = {"from", "before", "measured_from", "measured_before", "decode_from_empty", "past_limit", "except", "list", "faults"}
_FILTER_WORDS = {"platforms": {"mac", "ios", "android", "windows", "linux"}, "backends": {"CPU", "GPU", "NPU"},     # any other is a slip
                 "regimes": {"cold", "warm"}, "bits": {"4", "8"}, "in_turn": {"yes"}}
_LINE_KEYS = {"which", "times", "compare", "metrics", "worse", "words", "older_export", "llama_file",
              "name", "who", "why", "always", "once", "second_pass", "words_here", "since", "ends", "reason", "note", "lead", "kind"}
_LISTED = ("device_display", "model_id", "runtime", "backend", "task")
_PAGE_METRICS = {"start_s"}      # numbers of a page that have no order here
# Lines that ask what a rule of this file answers from the records themselves, by their name: (name, the metrics it answers, the
# rule). There the line has no say, or a question would be asked twice: what the rule allows, the line would take again.
ANSWERED_BY_A_RULE = (
    ("first-run(-.+)?", SPEEDS, "the state before the counted pass (pass_state, state_line)"),
    ("windows-same-run", SPEEDS, "the state before the counted pass (pass_state)"),
    ("first-step-.+", ("prefill_tps", "ttft_ms"), "one clock for the prompt and the first token, with the span of the first step (prompt_clock)"),
    ("mac-(npu-)?other-clock", ("prefill_tps",), "one clock for the prompt (prompt_clock)"),
    ("mac-(npu-)?other-clock", ("ttft_ms",), "the first token by one clock (unlike)"),
    ("short-prompt", ("prefill_tps",), "too few prompt tokens for a speed (prompt_clock)"),
    ("empty-context", ("decode_tps",), "the place where the reply started (unlike)"),
    ("reply-ended", ("decode_tps",), "a reply that ended before its token limit (unlike)"),
    ("phone-cpu-(same-bits|again)", SPEEDS, "launches in turns from a free clock on a phone's CPU (_phone_cpu_unlike), and the bits (order)"),
)
Q4_0_LINES = "llama-other-file(-.+)?"      # lines that say what llama.cpp's Q4_0 file was measured to give (llama_file)


def _check_filters(which, where, inner=False):
    """An error for a filter this file does not know, or one that could never match: none is skipped in silence."""
    good = (isinstance(which, dict) and which and not set(which) - set(QUESTION_FILTERS) - _MORE_FILTERS
            and all(isinstance(which[k], list) and which[k] and set(which[k]) <= _FILTER_WORDS.get(k, set(which[k])) for k in QUESTION_FILTERS if k in which)
            and all(isinstance(which[k], bool) for k in ("decode_from_empty", "past_limit") if k in which)
            and all(_release(which[k]) for k in ("from", "before") if k in which)
            and ("list" in which) == ("faults" in which) and not (inner and ("list" in which or "except" in which)))
    if not good:
        raise ValueError(where)
    for other in which.get("except", []):
        _check_filters(other, where, inner=True)


def read_questions(path, filters=True):
    """The open questions of a JSON file, as they stand there. A line that is not whole or has a key, a filter or a metric
    that is not known here is an error, never skipped. A line whose size is no number asks nothing that an order could be held to: it is read as a note, and
    stderr says so, as it does of a name in `once` that has no line. Each line comes back with `rule`: the rules here that answer it themselves
    (ANSWERED_BY_A_RULE), {metric: rule}; those metrics are no question any more. filters=False: the caller knows which line covers
    which number (with_questions, `asks`), and the filters, which can be a page's own, are not read."""
    with open(path, encoding="utf-8") as fh:
        lines = json.load(fh)["holds"]
    names, out = [line["name"] for line in lines if "name" in line], []
    for line in lines:
        where = f"{path}: {line}"
        shut, older, name = line.get("compare") is False, line.get("older_export") is True, line.get("name", "")
        times = dict.fromkeys(line.get("metrics", [])) if shut else line.get("times", {})
        worse = line.get("worse", {})
        if unsized := [] if shut else [m for sizes in (times, worse) for m, t in sizes.items() if not isinstance(t, (int, float)) or not math.isfinite(t)]:
            print(f"{path}: {name or line.get('words')}: no measured size for {', '.join(dict.fromkeys(unsized))}, read as a note", file=sys.stderr)
            times, worse = ({m: 1 if m in unsized else t for m, t in sizes.items()} for sizes in (times, worse))
        if lost := set(line.get("once", [])) - set(names):
            print(f"{path}: {name}: no line has the name {', '.join(sorted(lost))} (once)", file=sys.stderr)
        if filters:
            _check_filters(line.get("which"), where)
        if (set(line) - _LINE_KEYS or names.count(name) > 1 or not (times or older) or not set(worse) <= set(times) <= {*SPEEDS, *_PAGE_METRICS}
                or not line.get("words") or not all(w > 1 or m in unsized for m, w in worse.items()) or line.get("kind", "turn") not in (("side", "turn") if shut else ("turn",))
                or not all(shut or t > 1 or t == 1 and (line.get("always") is True or m in unsized) for m, t in times.items())):
            raise ValueError(where)
        rows, which = None, line["which"]
        if filters and "list" in which:
            with open(os.path.join(os.path.dirname(os.path.abspath(path)), which["list"]), encoding="utf-8", newline="") as fh:
                rows = [r for r in csv.DictReader(fh, delimiter="\t") if r["fault"] in which["faults"]]
        rule = {m: words for form, metrics, words in ANSWERED_BY_A_RULE if re.fullmatch(form, name) for m in metrics if m in times}
        if not set(line.get("lead", {})) <= set(rule) or line.get("note") and {*times.values(), *worse.values()} != {1}:
            raise ValueError(where)
        out.append({"name": name, "which": which, "rows": rows, "older": older, "words": line["words"], "rule": rule, "side": line.get("kind") == "side",
                    "times": {m: t for m, t in times.items() if m not in rule}, "worse": {m: w for m, w in worse.items() if m not in rule},
                    "llama_file": line.get("llama_file") is True or bool(re.fullmatch(Q4_0_LINES, name))})
    return out


def _release(version):
    """v0.20.2 -> (0, 20, 2), a build of llama.cpp, b13098 or b13098-snapdragon, -> (13098,); None for a build that has no such number."""
    got = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)", version or "") or re.fullmatch(r"b(\d+)(?:-.+)?", version or "")
    return got and tuple(map(int, got.groups()))


def _covers(which, cell):
    """Do all filters of a line match a cell? A cell without a field that a filter asks for is an error (KeyError)."""
    if any(cell[field] not in which[k] for k, field in QUESTION_FILTERS.items() if k in which and k != "models"):
        return False
    if "models" in which and _one_model(cell["model"]) not in map(_one_model, which["models"]):
        return False
    ends = {k: _release(which[k]) for k in ("from", "before") if k in which}
    if ends:
        # a build that is no release is in no range of releases, nor is a release in a range of builds
        found = [v for v in map(_release, (cell["engine"] or "").split(" / ")) if v and all(len(v) == len(end) for end in ends.values())]
        if not any(ends.get("from", v) <= v and ("before" not in ends or v < ends["before"]) for v in found):
            return False
    if (("measured_from" in which or "measured_before" in which)
            and not which.get("measured_from", "") <= cell["captured"] < which.get("measured_before", "9999")):
        return False
    if any(k in which and bool(cell[field]) != which[k] for k, field in (("decode_from_empty", "decode_from_empty"), ("past_limit", "reply_past_limit"))):
        return False
    return not any(_covers(other, cell) for other in which.get("except", []))


def _asks(line, cell, metric):
    """Does one open question cover a cell's number (metric None: any of its numbers)?"""
    if metric and metric not in line["times"] or not _covers(line["which"], cell):
        return False
    return line["rows"] is None or any(all(r[k] == cell[k] for k in _LISTED) and r["measured"] == cell["captured"]
                                       and (not metric or metric in r["metrics"].split(",")) for r in line["rows"])


@functools.cache
def _scheduled():
    with open(os.path.join(ROOT, "ops", "dashboard-v1", "schedule.json"), encoding="utf-8") as fh:
        return [d for d in json.load(fh)["devices"].values() if d.get("identifier")]


@functools.cache
def _shown_devices():
    """The name a page shows for a device: the schedule's."""
    return {d["identifier"]: d["display"] for d in _scheduled() if d.get("display")}


@functools.cache
def measured_regularly(device):
    """Does this bench measure a machine again and again? The schedule names it, and does not leave it to runs by hand ("auto": false), or says that it runs
    rounds of its own ("own_rounds": true)."""
    return any(d["identifier"] == device and (d.get("auto") is not False or d.get("own_rounds") is True) for d in _scheduled())


@functools.cache
def _budgets():
    """{task: how many tokens its reply may have}, of the text tasks."""
    with open(os.path.join(ROOT, "prompts", "text", "budgets.tsv"), encoding="utf-8") as fh:
        return {words[0]: int(words[1]) for words in map(str.split, fh) if len(words) == 2 and words[1].isdigit()}


MLX_VLM_NAME = "mlx-vlm (runs on MLX)"      # not MLX's own: it stands under its own name
ENGINES = {"litert-lm-python": runtime_display("litert-lm-python"),
           "mlx-vlm": MLX_VLM_NAME, "litert-lm": "LiteRT-LM", "llama.cpp": "llama.cpp", "mlx-swift": "MLX", "mlx-lm": "MLX", "core-ai": "Core AI", "executorch": "ExecuTorch",
           "onnxruntime-genai": "ONNX Runtime"}     # the word for a runtime in a caller's file of questions, by how its arms begin. "MLX" there is
#                                                     the Swift package, and a page says so (history_page/names.py, mlx_words); another word here finds no line of such a file


def runtime_name(arm):
    """The name a reader knows of the runtime of an arm, the arm itself where it has no other."""
    return next((name for start, name in ENGINES.items() if arm.startswith(start)), arm)


def question_cell(plat, task, arm, a):
    """The fields that the filters of an open question ask for, from one number (arm, arm_row result `a`). Most are the summary's. What
    stands for the others:
      source             "records": every row of the summary is one of this repository's own records
      bits               the width of the model's body by models/file-bits.json; where that is not one width, or nothing is known of
                         the file, by the label ("INT4", "Q4_K_M", "8-bit")
      in_turn            "yes" on a phone's CPU: only numbers measured in turns have an order there (_phone_cpu_unlike), so a question
                         about such numbers is about every one that could have an order. Elsewhere "": not known of one number alone
      reply_past_limit   a counted run wrote more tokens than the task's budget (prompts/text/budgets.tsv)
      regime             which passes the number is read from (headline_regime)"""
    entry, quant = _bits(a), a["quant"].removesuffix("†")
    label = _SAID_SIZE.match(quant)
    body = str(model_bits.group_width(entry, "body")) if entry else ""
    return {"runtime": runtime_name(arm), "platform": plat,
            "device_display": _shown_devices().get(a["device"], device_name(a["device"])), "backend": place(plat, arm).removeprefix("integrated "),
            "task": task, "model": logical_model(a["model_id"]).split(" (")[0], "model_id": a["model_id"], "engine": a["engine"], "captured": a["date"],
            "regime": "warm" if _reads_warm(plat, task, a) else "cold", "quant": quant,
            "bits": body if body in ("4", "8") else label[1] if label else "mixed", "source": "records",
            "in_turn": "yes" if _on_phone_cpu(plat, arm) else "", "decode_from_empty": a["empty_context"],
            "reply_past_limit": bool(a["gen_tokens_most"]) and a["gen_tokens_most"] > _budgets().get(task, math.inf)}


def form_model(model_id, file):
    """The model by its id, and where that names a collection of files (mlboydaisuke/edge-llm-bench-files) by the file."""
    whole = f"{model_id}/{file}"
    named = [logical_model(x) for x in (model_id, whole)]
    return (named[1] if named[0] == model_id and named[1] != whole else named[0]).split(" (")[0]


def _form_model(a):
    """The model of a number."""
    return form_model(a["model_id"], a["model_file"])


def _engine_build(a):
    """The build of a number's release by name: a newer release beside the pinned one is stamped with the release alone (b13642), and the
    records' engineBuild says which of the maker's files ran (b13642-snapdragon)."""
    builds = {str(c.get("engineBuild") or "") for c in _record_conditions(a)}
    return next(iter(builds)) if len(builds) == 1 and any(b.startswith((a["engine"] or "-") + "-") for b in builds) else a["engine"]


def form_row(plat, task, arm, a):
    """A number (arm, arm_row result `a`) as fastest_forms reads it, and the lines of its place. What a column of the table's `shows` is
    called here: the summary's names, and "engine_command" for the command in the records, where every launch has to have it."""
    where = plat, place(plat, arm), fastest_forms.engine(arm)
    lines = fastest_forms.lines_at(where)
    row = {"place": where, "platform": plat, "runtime": arm, "task": task, "day": a["date"] or "", "model_id": a["model_id"], "model_file": a["model_file"],
           "model": _form_model(a), "shown": _shown_devices().get(a["device"], device_name(a["device"])),
           "quantization": a["quant"], "engine_version": _engine_build(a), "harness_stamp": " ".join(a["stamps"]), "engine_artifact": a["artifact"]}
    asked = [text for x in lines for group in x["shows"] for column, _, text in group if column == "engine_command"]
    if asked:
        commands = [c.lower() for c in _commands(a)]
        row["engine_command"] = " ".join(text for text in asked if commands and all(text in c for c in commands))
    return row, lines


_FORM_ANSWERS = {}      # what form_answer said: every order, size and note asks again about the same number


def form_answer(plat, task, one, metric):
    """What methodology/fastest-forms.tsv knows above one number (form_answers.Answer): how many times faster another public form of its runtime was measured to
    be with this very model and task, on this device and against this release, and the forms whose size nobody measured here."""
    row, lines = form_row(plat, task, *one)
    key = metric, tuple(row.items()), tuple(map(id, lines))
    if key not in _FORM_ANSWERS:
        _FORM_ANSWERS[key] = form_answers.answer(row, lines, metric), lines     # with its lines, so that no other line gets the id of one of them
    return _FORM_ANSWERS[key][0]


def _by_package(form):
    """Does the size of an Answer come from the package that the maker ships, measured beside our own build?"""
    return any(x.get("package") == "faster" for x in form.used)


def _package_size(plat, task, one, metric):
    """How many times as fast the maker's package was as our own build behind this number, None = nobody measured it here. Where it was measured, the size decides an
    order, and not that the program is our own (_build_lacks)."""
    form = form_answer(plat, task, one, metric)
    return form.factor if form.factor < math.inf and _by_package(form) else None


def _form_size(form):
    """How the words go on after "another public form of X": the size of an Answer, infinity where it is faster and by how much is not said. most, foreign: the form did not run
    in this task or with this model. Its size is a calculation then, and the words name none."""
    names = ", ".join((x.get("name") or x["form"]) for x in form.used)
    if form.foreign:
        return "is a lighter file that has not been run here"
    if form.most:
        return f"may be faster here too ({names}): it was measured in another task"
    return f"was measured here, up to {form.factor:g} times as fast ({names})" if form.factor < math.inf else f"was measured to be faster here ({names})"


def form_notes(plat, task, one, metric, ahead=""):
    """The faster or newer public forms of a number's runtime that nobody measured here, and the maker's own package beside our build, in sentences for a reader. They take
    no order away. The Q4_0 file has its own sentence (_untried_file). ahead: the name of the runtime that is ahead of this number in an order; there a form whose size
    comes from another task has its sentence already (_form_size)."""
    name, untried, out, form = runtime_name(one[0]), _untried_file(plat, *one), [], form_answer(plat, task, one, metric)
    said = {x["id"] for x in form.used} if ahead and form.most else ()
    for note in form.notes:
        if untried and "Q4_0" in note.name or note.line["id"] in said:
            continue
        if form.foreign and note.line in form.used:
            out.append(f"another public form of {name} {_form_size(form)}")
            continue
        if says := getattr(note, "says", ""):
            out.append(says + (f"; {ahead} is ahead even so" if ahead and note.size else ""))
            continue
        size, newer = note.size and note.by != "bound" and f"up to {note.size:g} times as fast", note.name == note.line["release"].partition("=")[0]
        out.append((f"a newer public version of {name} exists ({note.name})" if newer else f"another public form of {name} may be faster ({note.name})") + (
            "; not measured here yet" if not size else f"; its maker says {size}; not measured here yet" if note.by == "maker" else
            f"; with another model, text, phone or release it was {size}; not measured here yet"))
    return list(dict.fromkeys(out))


def faster_form(plat, task, arm, a):
    """The faster public form of its runtime that a number was not measured in, None where none is known (fastest_forms.known)."""
    return fastest_forms.known(*form_row(plat, task, arm, a))


def with_questions(a, cell, questions, asks=_asks):
    """arm_row result `a` with the open questions that cover it: `open` = {metric: {"times": how many times better it may
    truly be (None: held against nothing), "worse": how many times worse, "words": [...]}}. cell: the fields the file's filters name
    (question_cell); asks(question, cell, metric): does it cover the number? Two questions about one number may both turn out true, so
    their factors multiply."""
    found = {}
    for metric in SPEEDS:
        # a factor of 1 on both sides says something of the number and leaves no order open
        mine = [q for q in questions if asks(q, cell, metric) and (q["times"][metric] != 1 or metric in q["worse"])]
        if mine:
            times, worse = [q["times"][metric] for q in mine], math.prod(q["worse"].get(metric, 1) for q in mine)
            found[metric] = {"times": None if None in times else math.prod(times), "words": [q["words"] for q in mine],
                             **({"side": True, "sized": math.prod(t for t in times if t)} if None in times and all(q["side"] for q, t in zip(mine, times) if t is None) else {}),
                             **({"worse": worse} if worse > 1 else {}), **({"llama_file": True} if any(q["llama_file"] for q in mine) else {})}
    return dict(a, open=found, older_export=any(q["older"] and asks(q, cell, None) for q in questions))


def load(name):
    path = os.path.join(SUMMARY, name)
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as fh:
        return in_cells(csv.DictReader(fh))


def fnum(v):
    try:
        n = float(v)
    except (TypeError, ValueError):
        return None
    return n if math.isfinite(n) else None


def device_name(model_identifier):
    # modelIdentifier ("iPhone18,1") is the join key; DEVICE_DISPLAY keys are
    # filename labels — show the identifier as-is when no mapping applies.
    return DEVICE_DISPLAY.get(model_identifier, model_identifier)


# a version number alone; a caller can read it by this name and take the numbers apart itself
_VERSION_TAG = re.compile(r"^v?\d+(\.\d+)+$")


def _mlx_swift_lm(version):
    """The numbers of a release of mlx-swift-lm among those of mlx-swift, None for any other name. The MLX program that a tree pins is named after
    its mlx-swift-lm, and one with a newer mlx-swift beside it after that package. 3.33.0 is built on mlx-swift 0.33.0, so it comes
    after 0.33.0 and before 0.33.1."""
    m = re.fullmatch(r"3\.(\d+)\.(\d+)", version or "")
    return m and [0, int(m[1]), int(m[2]), 3]


def _release_numbers(version):
    """The numbers of a release from its name (v0.21.0, b13368, b11469-snapdragon, b11721-win-cuda-13.4-x64), None for a label or a hash."""
    m = release_name(version)
    return _mlx_swift_lm(version) or [int(n) for n in (m[1] or m[2]).split(".")] if m else None


def newer_release(one, other):
    """Is the release ONE newer than OTHER? No where either is not a release name, or one is a build number (b13368) and the other is not."""
    a, b = _release_numbers(one), _release_numbers(other)
    if not a or not b or (len(a) == 1) != (len(b) == 1):
        return False
    long = max(len(a), len(b))      # v0.21 is v0.21.0
    return a + [0] * (long - len(a)) > b + [0] * (long - len(b))


@functools.lru_cache(maxsize=None)
def _pin(platform, runtime):
    """The version that this tree pins for an engine on a platform, None without one (version_pins.registry_pin)."""
    return version_pins.registry_pin(platform, runtime, *version_pins.on_disk(ROOT))[0]


def newer_than_pin(r):
    """Is a run (a row of device-runs.csv) of a newer release than the one pinned for its engine on its platform? The pin is the one in
    this tree, not the one of the run's day: a pin that moves, or goes back, changes the answer for every run by itself."""
    pin = _pin(r.get("platform"), plain_arm(r.get("runtime")))
    return newer_release(r.get("engine_version"), RELEASE_TAGS.get(pin, pin))       # a pin that is a revision goes by its release


def _without_newer(rows):
    """Runs without those of a newer release than the pinned one (newer_than_pin), or all where there are no others."""
    return [r for r in rows if not newer_than_pin(r)] or rows


# The prompt step of MLX's forced benchmark in the usual rows of the Mac and the iPhone since 23 December 2026, as the stamp names it.
MLX_STEP = "+mlx-default-step"
# What a stamp names of an MLX run of these programs: a prompt step (--mlx-native-step), the package's class for text (MLX_TEXT_CLASS),
# the length from which MLX takes its other attention kernel (MLX_SDPA_D512_MIN_KL).
_MLX_ASKED = re.compile(r"\+mlx-(?:default-step|step-\d+|text-class|sdpa-d512-min-kl-[^+]*)")


def _mlx_way(r):
    """Which way a run went, the lowest first: (0, "") the usual one, (1, "") the usual one without its model's variable, (2, "") MLX's
    forced benchmark in a step that our program set, whose stamp names none, (3, what was asked for) a trial."""
    words = _MLX_ASKED.findall(r.get("harness_stamp") or "")
    takes_it = _mlx_app(r) or engine_of(r["runtime"]) in ("mlx-lm", "mlx-vlm")      # MLX's Python package, which mlx-vlm runs on, reads the same variable
    variable = mlx_variable(r["model_id"]) if takes_it else None
    if asked := "".join(w for w in words if w not in (MLX_STEP, variable)):
        return 3, asked
    if _mlx_forced(r) and MLX_STEP not in words:
        return (3, variable) if variable in words else (2, "")
    return int(bool(variable) and variable not in words), ""


def _mlx_words(r):
    """What the stamp of an MLX run says of the way it went, as every table shows it beside the number."""
    stamp = r.get("harness_stamp") or ""
    step = re.search(r"\+mlx-step-(\d+)", stamp)
    kernel = re.search(r"\+mlx-sdpa-d512-min-kl-([^+]*)", stamp)
    return "; ".join(filter(None, (
        _mlx_forced(r) and ("prompt in MLX's own steps" if MLX_STEP in stamp else f"prompt in steps of {step[1]}" if step
                            else "prompt in steps set by the test app"),
        kernel and f"MLX_SDPA_D512_MIN_KL={kernel[1]}")))


def _mlx_app(r):
    return r.get("platform") in ("mac", "ios") and r["runtime"].startswith("mlx-swift")


def _mlx_forced(r):
    return _mlx_app(r) and (r.get("task") or "").startswith(PROTOCOL_TASK_PREFIX)


def _older_way(r):
    """Is this a Mac or iPhone row of a kind that the programs run another way since 23 December 2026 (the table in
    methodology/fairness-rules.md, section 1), from before that day, and nothing else here tells it apart? LiteRT-LM's text
    tasks had another sampler, llama.cpp's Gemma rows a longer cache; every record of a newer program names its pass_state.
    MLX's forced benchmark can still read the prompt in the earlier step with a newer program."""
    if _mlx_forced(r):
        return _mlx_way(r)[0] == 2
    if r.get("platform") not in ("mac", "ios") or r.get("pass_state"):
        return False
    if r["runtime"].startswith("litert-lm"):
        return not (r.get("task") or "").startswith(PROTOCOL_TASK_PREFIX)
    return r["runtime"].startswith("llama.cpp") and "gemma" in r["model_id"].lower()


_MLX_CHUNK = re.compile(r"\+mlx-chunk-\d+")     # of build_summary.device_row, on prompts of more than 1,024 tokens


def _one_chunk(sitting):
    """Of a sitting whose MLX runs read one prompt in different chunks, those that read it as the newest does."""
    chunk = {id(r): found.group() for r in sitting if (found := _MLX_CHUNK.search(r.get("harness_stamp") or ""))}
    if len(set(chunk.values())) < 2:
        return sitting
    newest = chunk[id(max((r for r in sitting if id(r) in chunk), key=lambda r: r["timestamp"] or ""))]
    return [r for r in sitting if chunk.get(id(r), newest) == newest]


def _counts(r, include_cpu_capped=False):
    """Does a run pool into a number at all? The rules arm_row goes through one by one to say why a run was left out."""
    return (r.get("first_ever") != "True" and not _prepared_cpu_weights(r) and not run_flags.ended(r) and not text_fail_flags(r) and not is_backend_off(r)
            and (r.get("cpu_capped") != "true" or shallow_cap(r, include_cpu_capped=include_cpu_capped)))


def _few_beside(launched, metric, ends, least):
    """Of a number of which fewer than half of the launches had other programs beside them, `least` cores or more: {"ends": (at least, at most, by the engine's clock) as the
    middle one of its launches, with those at the worst and at the best that a launch can be, "beside": how many, "launches": of how many}. A launch without a reading counts with
    them. None = half of them or more, or none. ends(row) -> the same three of one pass."""
    found = [(any((cores := fnum(r.get("beside_cores"))) is None or cores >= least for r in x.get(COUNTED_PASSES) or [x]), values)
             for x in launched if fnum(x.get(metric)) and (values := [e for r in x.get(COUNTED_PASSES) or [x] if (e := ends(r))])]
    beside = sum(held for held, _ in found)
    if not 0 < beside < len(found) / 2:
        return None
    worst, best = (0, math.inf) if metric.endswith("_tps") else (math.inf, 0)
    middles = [(worst, best, best) if held else [statistics.median(v) for v in zip(*values)] for held, values in found]
    return {"ends": tuple(map(statistics.median, zip(*middles))), "beside": beside, "launches": len(found)}


def _by_launch(launched, metric, value):
    """[[value(r)] of the counted passes of each launch], of rows of bench_common.launch_rows, values without one left out. A launch whose
    row has no such metric gives none."""
    out = [[v for r in x.get(COUNTED_PASSES) or [x] if (v := value(r))] for x in launched if fnum(x.get(metric))]
    return [v for v in out if v]


def _reply_bounds(launched):
    """The summary's converted reply interval, separately from the point rate an order reads.
    As for the rate itself, take the median within launches first. A missing upper bound stays open."""
    def bound(r):
        if r.get("reply_least_tps"):
            return fnum(r["reply_least_tps"]), fnum(r.get("reply_most_tps"))
        return (fnum(r.get("reply_tps")) or fnum(r["decode_tps"]),) * 2

    runs = _by_launch(launched, "decode_tps", bound)
    if not runs or any(None in ends for launch in runs for ends in launch):
        return None
    return tuple(prompt_clock.middle([[ends[i] for ends in launch] for launch in runs])[0] for i in (0, 1))


def _lengths(sess):
    """The runs of a session by the context length that was asked for: each length has a number of its own, and none of them lends its passes to another."""
    out = {}
    for r in sess:
        out.setdefault(r.get("context_tokens") or "", []).append(r)
    return out


def _as_planned(sess):
    """The runs of a session as its list planned them: by context length, and each of the two times of a row that was made twice in one night by itself. All its launches
    make the number, but having been made again, because its launches lay apart, does not set it before a newer session that ran as planned."""
    out = {}
    for r in sess:
        out.setdefault((r.get("context_tokens") or "", r.get("made_again") or ""), []).append(r)
    return list(out.values())


# The launches that the lists plan for a row at each place (_grade)
PLANNED_LAUNCHES = {"android": 3, "ios": 3, "linux": 3, "mac": 2, "windows": 3}
# One round of the week's lists lies inside so many hours, two nights
ROUND_HOURS = 36


def _is_full(sess, counts):
    """Has a session, at one of its context lengths, the passes that a number takes (_has_its_passes, _as_planned)?"""
    return any(_has_its_passes(runs, counts) for runs in _as_planned(sess))


def _behind_number(sess, counts):
    """The rows that the number of a session at one context length is made of: the later passes of its launches, or the first ones. Of the passes, those for
    which counts(row) holds."""
    plat, task = (sess[0].get(k) or "" for k in ("platform", "task"))
    sess = launch_rows(sess)
    launched = launch_rows(sess, [r for r in sess if counts(r)])
    later = [r for r in launched if r["cold_run"] == "False"]
    return later if _reads_warm(plat, task, {"warm_n": len(later), "second_pass_due": _later_pass_due(sess)}) else [r for r in launched if r["cold_run"] == "True"]


def _has_its_passes(sess, counts):
    """Three passes, on a phone's CPU two launches with one, on Windows three? Of the passes, those for which counts(row) holds."""
    plat, arm = (sess[0].get(k) or "" for k in ("platform", "runtime"))
    launched = _behind_number(sess, counts)
    launches = len({r["timestamp"] for r in launched})
    if _on_phone_cpu(plat, arm):
        return launches >= 2
    return sum(len(r.get(COUNTED_PASSES) or [r]) for r in launched) >= 3 and (plat != "windows" or launches >= 3)


def is_full_and_counted(sess, include_cpu_capped=False):
    """Is a sitting full with its counted runs alone? What an earlier sitting must be to stand in for a check run, or to be the
    number that a new one is held against."""
    return _is_full(sess, lambda r: _counts(r, include_cpu_capped) and fnum(r.get("decode_tps")))


# a text that some models answer too briefly, and the task whose text took its place
NEWER_TEXT_TASK = {"long-context-2048-gen256": "long-context-2048-gen256-noref"}
NEWER_TEXT_LINE = "{models}: the 2K text with a newer last paragraph. With the older one the answers were too short to time."


def text_shown(rows, include_cpu_capped=False):
    """Which of two texts of one length a page shows for one model on one processor of one device: (its task, the line under the table for the reader, "" =
    the usual text). rows: the summary's rows there on both tasks (NEWER_TEXT_TASK). The newer text stands, in place of the older one, as soon as one set of runs
    has a full number with it for every runtime that has one with the older text; a run whose reply failed its check counts for none. Never some rows of the one and some of the other."""
    cells, full = collections.defaultdict(list), collections.defaultdict(set)
    for r in rows:
        cells[r["task"], r["campaign"], r["runtime"], r["model_id"], r.get("model_file") or "", r.get("context_tokens") or ""].append(r)
    for (task, campaign, runtime, *_), runs in cells.items():
        if is_full_and_counted(runs, include_cpu_capped):
            full[task, campaign].add(runtime_name(runtime))
    [older] = {task for task, newer in NEWER_TEXT_TASK.items() if {r["task"] for r in rows} <= {task, newer}}
    newer = NEWER_TEXT_TASK[older]
    due = {name for (task, _), names in full.items() if task == older for name in names}
    return (newer, NEWER_TEXT_LINE) if any(task == newer and due <= names for (task, _), names in full.items()) else (older, "")


def _reads_later(sess, include_cpu_capped=False):
    """Is a sitting's number one of passes after a first one?"""
    later = any(r["cold_run"] == "False" and _counts(r, include_cpu_capped) and fnum(r.get("decode_tps")) for r in sess)
    return later and _reads_warm(sess[0].get("platform") or "", sess[0].get("task") or "", {"warm_n": 1, "second_pass_due": _later_pass_due(sess)})


def of_package(r):
    """Group Windows package rows by cache mode. Either mode takes precedence over a local build."""
    return cpu_weights.windows_package(r)


def program(r):
    """What makes two runs of one release and file two programs: whose build it is, and where llama.cpp's attention keeps its data."""
    return of_package(r), "onchip-attention" in (r.get("harness_stamp") or "").split("+")


def _same_engine_and_file(sess, other):
    """Did two sets of runs use the same release, build and attention setting on one device, with the same model file by SHA-256 or, if missing, repository and name?"""
    ran = [{(r["engine_version"] or "", program(r)) for r in s} for s in (sess, other)]
    names = [{(r.get("model_id"), os.path.basename(r.get("model_file") or "")) for r in s} for s in (sess, other)]
    sha = [{measured_files.model_sha256(r.get("model_sha256") or "") for r in s} - {""} for s in (sess, other)]
    return ran[0] == ran[1] and {r.get("device") for r in sess} == {r.get("device") for r in other} and (sha[0] == sha[1] if all(sha) else names[0] == names[1])


def _of_two_versions(sess):
    """Is a sitting one of the nights that hold two versions of one runtime against each other (bench_common.VERSION_NIGHT)?"""
    return bool(VERSION_NIGHT.search(sess[0]["campaign"] or ""))


def _prompt_that_stands(text, fill, include_cpu_capped=False):
    """Where LiteRT-LM read a text in some sets of runs and its repeated token in others: the sets that stand. Those with the text, unless only the others are
    whole, or only they give a number."""
    def worth(sets):
        return (any(is_full_and_counted(s, include_cpu_capped) for s in sets),
                any(_counts(r, include_cpu_capped) and fnum(r.get("decode_tps")) is not None for s in sets for r in s))
    return text if text and worth(text) >= worth(fill) else fill


def one_prompt(rows, include_cpu_capped=False):
    """The runs of one set that share a prompt. Two prompts never share a median (_prompt_that_stands)."""
    text, fill = [r for r in rows if text_prompt(r)], [r for r in rows if not text_prompt(r)]
    return _prompt_that_stands([text], [fill], include_cpu_capped)[0] if text and fill else rows


def _sets(rows, include_cpu_capped=False):
    """The sets of runs of one cell, the newest first, each with the runs that can share a number at one context length. A list that ran Google's
    package and our build splits by program and cache mode. On-chip attention also has its own runs. Of one set with both prompts one stands (one_prompt)."""
    sittings = {}
    for r in rows:
        sittings.setdefault((r["campaign"] or (r["timestamp"] or "")[:10], program(r)), []).append(r)
    sittings = {key: one_prompt(s, include_cpu_capped) for key, s in sittings.items()}

    def one_way(s):
        # The top-1 control measures the cost of the file sampler. It must not enter that sampler's median.
        s = [r for r in s if "+litert-top1" not in (r.get("harness_stamp") or "")] or s
        s = _one_chunk([r for r in s if prompt_clock.ONE_ENGINE in (r.get("harness_stamp") or "")] or s)
        # launches that count a later pass never share a median with shorter ones (two jobs of one day on Windows, two forms on a
        # phone, the anchor row on a Mac and an iPhone)
        return without_short_launches([r for r in s if _later_pass_due([r])] or s)
    sittings = [[r for runs in _lengths(s).values() for r in one_way(runs)] for s in sittings.values()]
    sittings.sort(key=lambda s: max(r["timestamp"] or "" for r in s), reverse=True)
    return sittings


def _run_way(r):
    """The settings that must agree before one set of runs can stand for another."""
    stamp = r.get("harness_stamp") or ""
    return _mlx_way(r), tuple(_MLX_CHUNK.findall(stamp))


def other_sets(shown, rows, include_cpu_capped=False):
    """{folder: (its runs, include_cpu_capped)} of the other full sets of a row that shows the runs `shown`: its release, its model file, its context length
    (any length for an engine that is as fast at every one, _any_length), and MLX run in the same way. rows: of the row's other sets, or of all. {} where `shown`
    holds several lengths or ways of reading the prompt. A newer release that ran beside the pinned one is part of neither (_without_newer)."""
    shown = _without_newer(shown)
    lengths, way, found = list(_lengths(shown)), {_run_way(r) for r in shown}, {}
    if len(lengths) != 1 or len(way) != 1 or all(r["campaign"] in ("", shown[0]["campaign"]) for r in rows):
        return {}

    def file(r):
        return r.get("model_id"), os.path.basename(r.get("model_file") or "")

    def digest(r):
        return measured_files.model_sha256(r.get("model_sha256") or "")

    files, hashes = set(map(file, shown)), set(map(digest, shown)) - {""}

    def same_file(r):
        sha = digest(r)
        return sha in hashes if sha and hashes else file(r) in files

    row = shown[0]["runtime"], {"device": shown[0].get("device", "")}

    def at_any_length():        # asked only where a set has another length: the table of lengths is not in every small copy of the repository
        return os.path.isfile(RESERVED_CONTEXT_JSON) and all(_any_length(shown[0].get("platform", ""), row, metric) for metric in SPEEDS)

    for s in _sets([r for r in rows if same_file(r)
                    and _run_way(r) in way and text_prompt(r) == text_prompt(shown[0])]):
        its = _lengths(_without_newer(s))
        runs = its.get(lengths[0]) or (next(iter(its.values())) if len(its) == 1 and at_any_length() else None)
        if runs and runs[0]["campaign"] not in ("", shown[0]["campaign"]) and _same_engine_and_file(runs, shown) and is_full_and_counted(runs, include_cpu_capped):
            found[runs[0]["campaign"]] = runs, include_cpu_capped
    return found


def _grade(sess):
    """How much a session ran for its number, at the context length that has the most, whether they failed or not: 2 = the launches that the lists plan there, each with its passes; 1 = fewer,
    but three answers, launches or passes; 0 = fewer answers. The launch that built the engine's cache is none of them."""
    grades = [0]
    for runs in _as_planned(sess):
        passes, firsts = collections.Counter(), sum(r["cold_run"] == "True" for r in launch_rows(runs))
        for r in _behind_number(runs, lambda r: r.get("first_ever") != "True" and not _prepared_cpu_weights(r)):
            passes[r["timestamp"]] += len(r.get(COUNTED_PASSES) or [r])
        if sum(passes.values()) >= 3:
            whole = sum(n == max(passes.values()) for n in passes.values())     # old records give each pass of a launch its own time: no more launches than first passes
            grades.append(2 if min(whole, firsts or whole) >= PLANNED_LAUNCHES.get(runs[0].get("platform") or "", 3) else 1)
    return max(grades)


@functools.cache
def _launches_of_sets():
    """Launch times by folder and program. Each release and model file must take its own turns."""
    found = collections.defaultdict(lambda: collections.defaultdict(set))
    for r in load("device-runs.csv"):
        if r.get("made_again") != "again":
            mid, file = r["model_id"], r.get("model_file") or ""
            sitting = r["campaign"], r["device"], r["task"], form_model(mid, file)
            key = r["runtime"], program(r), mid, file, r.get("engine_version") or ""
            found[sitting][key].add(r["timestamp"])
    return found


def _ran_in_turns(sess):
    """Did another runtime, no other build of the same one, run the model and the task of a session there, in turns with its launches (_in_turns)?
    Where one side has more launches, its first ones may stand before the turns, as one that built a cache does."""
    r = sess[0]
    mine = sorted({r["timestamp"] for r in sess if r.get("made_again") != "again"})
    beside = _launches_of_sets().get((r["campaign"], r.get("device") or "", r.get("task") or "", form_model(r["model_id"], r.get("model_file") or "")), {})
    for (arm, *_), times in beside.items():
        if runtime_name(arm) != runtime_name(r["runtime"]):
            theirs, n = sorted(times), min(len(mine), len(times))
            if any(_in_turns({"launches": mine[-k:]}, {"launches": theirs[-k:]}) for k in (0, n)):
                return True
    return False


def _in_one_round(sess, other):
    """Do at most ROUND_HOURS lie between the end of one session and the beginning of the other?"""
    spans = [[r["timestamp"] or "" for r in s] for s in (sess, other)]
    if not all(map(all, spans)):
        return False
    first, second = sorted([datetime.datetime.fromisoformat(end(s).replace("Z", "+00:00")) for end in (min, max)] for s in spans)
    return second[0] - first[1] <= datetime.timedelta(hours=ROUND_HOURS)


def _has_an_answer(sess):
    """Did a session make a pass of the kind that the number of its place is read from, valid or not? One launch after an install makes a first pass alone."""
    plat, task = (sess[0].get(k) or "" for k in ("platform", "task"))
    return not _reads_warm(plat, task, {"warm_n": 0, "second_pass_due": _later_pass_due(sess)}) or any(r["cold_run"] == "False" for r in sess)


def _with_an_answer(rows):
    """The rows of a cell without the sessions that have no such pass (_has_an_answer): they can give it no number, and as the newest version they would empty it. All rows, where none has one."""
    sittings = {}
    for r in rows:
        sittings.setdefault((r["campaign"] or (r["timestamp"] or "")[:10], program(r), text_prompt(r)), []).append(r)
    return [r for s in sittings.values() if _has_an_answer(s) for r in s] or rows


def newer_set(rows, shown, include_cpu_capped=False):
    """What the details of a number say of the newest set of runs of its cell where that is not the one that gives it: its day, and why it does not. "" = it does, or it ran
    another release or file and has passes of its own, which is no question of this number."""
    def last(s):
        return max(r["timestamp"] or "" for r in s)

    def answers(r):
        return _counts(r, include_cpu_capped) and fnum(r.get("decode_tps"))
    newest = next((s for s in _sets(rows) if s[0]["campaign"] != shown[0]["campaign"] and last(s) > last(shown) and (_same_engine_and_file(s, shown) or not _has_an_answer(s))), None)
    if not newest:
        return ""
    out, count = [r for r in newest if not answers(r)], len(newest) - sum(not answers(r) for r in newest)
    why = ("its launches waited until the phone was cool" if _cooled_alone(newest) and not _left_to_cool(shown) else
           f"the clock's ceiling fell by more than {CPU_CAP_MAX_DROP_PCT:g} % during its launches" if _ceiling_fell(newest, include_cpu_capped) and _ceiling_fell(shown, include_cpu_capped) is False else
           "it made first passes only, and this number is one of later passes" if not _has_an_answer(newest) else
           cache_words(newest[0].get("platform") or "", newest[0]["runtime"]) if all(r.get("first_ever") == "True" for r in newest) else
           f"{count} of its {len(newest)} passes count ({'; '.join(sorted({why_not_counted(r, include_cpu_capped) or 'no speed on record' for r in out}))})" if out else
           "it has fewer launches or passes" if _grade(newest) < _grade(shown) else "it was run in another way or not in turns with another runtime")
    version = newest[0]["engine_version"]
    return f"a newer set of runs, of {last(newest)[:10]}{'' if version == shown[0]['engine_version'] else f' with {version[:12]}'}, does not give this number: {why}"


def _strongest(sess, others, include_cpu_capped=False):
    """The session that gives the number, of `sess` and the others of its release and file that ran in the same way (others: the newest first). None takes the row from one of
    a higher _grade, whenever that ran; of one grade, inside one round of the lists, the one that took turns with another runtime stands, then the newer one. A session
    whose launches were made and failed stays, for the row says so."""
    def way(s):
        return {(r.get("harness_stamp") or "", r.get("context_tokens") or "") for r in s}, _reads_later(s, include_cpu_capped)      # first passes and later ones never stand in for each other
    alike = [s for s in others if s is not sess and _same_engine_and_file(s, sess) and is_full_and_counted(s, include_cpu_capped) and way(s) == way(sess)]
    if not alike:
        return sess
    grades = [_grade(s) for s in (sess, *alike)]
    best = [s for s, g in zip((sess, *alike), grades) if g == max(grades)]
    round_ = [best[0], *(s for s in best[1:] if _in_one_round(s, best[0]))]
    return best[0] if len(round_) == 1 else next(filter(_ran_in_turns, round_), best[0])


def _left_to_cool(sess):
    """Did a launch of a session wait until the phone was below a set temperature (run_flags.COOLED)?"""
    return any(run_flags.COOLED in run_flags.row_flags(r) for r in sess)


@functools.cache
def _cooled_lists():
    """{(folder, device, task, model)} of the summary where two runtimes or more ran on a phone's CPU and every launch of each waited until the phone was cool."""
    found = collections.defaultdict(lambda: collections.defaultdict(set))
    for r in load("device-runs.csv"):
        if _on_phone_cpu(r["platform"], r["runtime"]):
            found[r["campaign"], r["device"], r["task"], form_model(r["model_id"], r.get("model_file") or "")][runtime_name(r["runtime"])].add(run_flags.COOLED in run_flags.row_flags(r))
    return {key for key, arms in found.items() if len(arms) > 1 and all(waited == {True} for waited in arms.values())}


def _cooled_alone(sess):
    """Did a session wait until the phone was cool while the other engines of its list did not, or without one beside it? Where all of them did, the numbers of the list are alike
    among themselves: they take their rows like any other, and stand in an order with each other only (COOLED_ONE_SIDE)."""
    r = sess[0]
    return _left_to_cool(sess) and (r["campaign"], r.get("device") or "", r.get("task") or "", form_model(r["model_id"], r.get("model_file") or "")) not in _cooled_lists()


def _without_cooled(sittings, include_cpu_capped=False):
    """The sessions of a cell, the newest first, without those that alone waited until the phone was cool (_cooled_alone), where another one of the same release and file has a number
    of that kind: nobody waits like that before he uses a phone, and no row that such a number stands beside did."""
    plain = [s for s in sittings if not _cooled_alone(s) and any(_counts(r, include_cpu_capped) and fnum(r.get("decode_tps")) for r in s)]
    return [s for s in sittings if not _cooled_alone(s) or not any(_same_engine_and_file(s, p) and _reads_later(s, include_cpu_capped) <= _reads_later(p, include_cpu_capped) for p in plain)]


def _ran_older_way(runs):
    """Did an older program of ours measure one of these runs another way: _older_way, or LiteRT-LM with an engine for each forced pass?"""
    return any(_older_way(r) or pass_state(r) == NEW_ENGINE for r in runs)


def _without_older_way(sittings, include_cpu_capped=False):
    """The sessions of a cell, the newest first, without those that an older program of ours measured another way (_ran_older_way),
    where a whole one of the same release and file ran the way that the programs do now. An old program can still be at work. MLX's ways: _mlx_way."""
    usual = [s for s in sittings if not _ran_older_way(s) and is_full_and_counted(s, include_cpu_capped)]
    return [s for s in sittings if not _ran_older_way(s) or not any(_same_engine_and_file(s, u) and _reads_later(s, include_cpu_capped) <= _reads_later(u, include_cpu_capped) for u in usual)]


def _without_built(sittings, include_cpu_capped=False):
    """The sessions of a cell, the newest first, without those of which every launch built the engine's caches, where another one of the same release and file has a launch that counts:
    such a number stands only where there is no other (cell_row, history_row)."""
    def values(s, **as_if):
        return any(_counts(dict(r, **as_if), include_cpu_capped) and fnum(r.get("decode_tps")) for r in s)
    plain = [s for s in sittings if values(s)]
    return [s for s in sittings if any(s is p for p in plain) or not values(s, first_ever="") or not any(_same_engine_and_file(s, p) for p in plain)
            or any(r.get("first_ever") != "True" for r in s)]


def _ceiling_fell(sess, include_cpu_capped=False):
    """Did the clock's ceiling of a phone's CPU fall by more than CPU_CAP_MAX_DROP_PCT, from where it stood at the start, in a launch that the number of a set of
    runs is made of? None = the set has no such launch."""
    def fell(r):
        drop, start = fnum(r.get("cpu_cap_drop_pct")), fnum(r.get("cpu_cap_start_drop_pct"))
        return r.get("cpu_capped") == "true" and plain_arm(r.get("runtime")) not in CPU_CAP_EXEMPT_ARMS and (drop is None or drop - (start or 0) > CPU_CAP_MAX_DROP_PCT)
    launched = next((made for held in (include_cpu_capped, True) if (made := [r for r in sess if _counts(r, held) and fnum(r.get("decode_tps"))])), None)
    return launched and any(map(fell, launched))


def _without_fallen(sittings, include_cpu_capped=False):
    """The sets of runs of a cell, the newest first, without those during whose launches the clock's ceiling fell (_ceiling_fell), where it held in another one of the
    same release and file with a number of that kind: however many launches the first one has, its number is that of a phone held back."""
    held = [s for s in sittings if _ceiling_fell(s, include_cpu_capped) is False]
    return [s for s in sittings if not _ceiling_fell(s, include_cpu_capped)
            or not any(_same_engine_and_file(s, h) and _reads_later(s, include_cpu_capped) <= _reads_later(h, include_cpu_capped) for h in held)]


OLDER_WAY = "ran there in an older way than today's programs do"


def _sets_in_use(rows, include_cpu_capped=False, out=None):
    """The sets of runs of a cell that may give its number, the newest first: those that latest_session chooses from. Out are the ones that another set has replaced: of
    an older release, run in an older way, held back by the phone's clock, or cooled down or prepared like no other. out: a dict that takes {folder of a set that is out: what
    its runtime did there, in words}."""
    out = {} if out is None else out

    def told(before, after, words):
        left = {r["campaign"] for r in after}
        for r in before:
            if r["campaign"] not in left:
                out.setdefault(r["campaign"], words)
        return after

    def kept(before, after, words):
        told(itertools.chain(*before), list(itertools.chain(*after)), words)
        return after
    rows = told(rows, _with_an_answer(rows), "gave no number there")
    way = min(map(_mlx_way, rows))
    rows = told(rows, [r for r in rows if _mlx_way(r) == way], OLDER_WAY)
    rows = _without_newer(rows)
    releases = {e: n for e in {r["engine_version"] for r in rows} if (n := _release_numbers(e))}
    if releases:
        newest = max(releases.values())
        rows = [r for r in rows if releases.get(r["engine_version"]) == newest]

    sets = _sets(rows, include_cpu_capped)
    if any(map(expert_text_prompt, rows)):      # of one release a mixture of experts shows its text prompt, from an older set too; the other models keep the usual rules
        sets = kept(sets, _prompt_that_stands([s for s in sets if text_prompt(s[0])], [s for s in sets if not text_prompt(s[0])], include_cpu_capped), "read another kind of prompt there")
    # The first reply of an Android launch never replaces a later reply of the same release.
    # An opaque version has no release number, so its name has to match.
    due = [s for s in sets if s[0].get("platform") == "android" and _later_pass_due(s)]
    if due:
        ran = {r["engine_version"] for s in due for r in s}
        sets = kept(sets, [s for s in sets if _reads_warm("android", s[0]["task"] or "", {"warm_n": sum(r["cold_run"] == "False" for r in s),
                                                                                          "second_pass_due": _later_pass_due(s)})
                           or not releases and ran.isdisjoint(r["engine_version"] for r in s)], "made only the first pass after each start there")
    if len(sets) < 2:      # each rule below leaves a set out only where another one stands for it
        return sets
    for without, words in ((_without_older_way, OLDER_WAY), (_without_cooled, "waited there until the phone was cool"), (_without_built, "built its file cache at every start there"),
                           (_without_fallen, "ran there while the phone lowered its clock")):
        sets = kept(sets, without(sets, include_cpu_capped), words)
    if any(of_package(s[0]) for s in sets):
        full = {of_package(s[0]) for s in sets if of_package(s[0]) and is_full_and_counted(s, include_cpu_capped)}
        preferred = next((mode for mode in ("on", "off") if mode in full), "")
        sets = kept(sets, [s for s in sets if of_package(s[0]) == preferred] or sets, "ran there from another package")
    return sets


def latest_session(rows, include_cpu_capped=False):
    """Rows of the capture SESSION that stands behind one (device, runtime, model) cell: the newest full one (_is_full) among those
    with the newest one's engine version and model file, else the newest. So a shorter check run never replaces a full
    session, and an older engine or file never comes back. The launch that built the engine's cache enters no number, so it does not make
    a session full either. Passes that failed do: the row says so, and an older number would hide it. Of a session that ran LiteRT-LM's forced passes both ways, only
    those on one engine (prompt_clock.ONE_ENGINE): two ways never share a median. Between two sessions of one release
    the one that ran the way of today's programs stands (_without_older_way), the one that did not wait alone until the phone was cool (_without_cooled), the one that has a launch that did not build the engine's caches (_without_built), and
    the one in which the clock's ceiling held (_without_fallen), then how much stands behind each decides, then the turns (_strongest); one without a pass of the kind that its place reads stands for none (_has_an_answer). An MLX run of another way than the
    usual one stands here only where the cell has none that is nearer to it (_mlx_way). Nor do two ways of cutting a long
    prompt (_one_chunk).
    Cross-session pooling is invalid. A session is a
    campaign dir (one sitting), not a calendar date: two sittings on one day
    must not pool (2026-08-24, a fair-thermal morning + a nominal evening
    retake of MiniCPM produced a fictitious pooled warm median under the old
    date key). Date remains the key for legacy flat rows with no campaign.

    A newer release than the pinned one (newer_than_pin) stands here only where ROWS hold no other, as those of its own line do: it
    is measured beside the pin, or it was the pin and the pin went back, and its runs stay in the results.

    Engine first, then time: a regression pair re-measures the OLD engine
    after the new one (the v0.15.0 baseline rehearsal ran after the v0.16.0
    capture), so pure timestamp order would crown the baseline. Among release
    names (_release_numbers) the newest release wins before the newest session;
    hash/opaque engines keep timestamp order.
    A cell that mixes releases and labels keeps its release rows first: a build
    registered under a label (`bench matrix --ddp --engine-build`) never crowns
    a standing cell; its rows stay in the summary.

    Within a Windows release prefer a full set from Google's package with the weight cache kept, then a full
    set with caching off. A shorter package set never replaces our build."""
    if len(rows) == 1 and not (rows[0].get("platform") == "android" and _later_pass_due(rows)):
        return list(rows), (rows[0]["timestamp"] or "")[:10]       # nothing to choose from. Of an Android launch the first pass alone can still be out
    sess, *older = _sets_in_use(rows, include_cpu_capped)
    if older and _of_two_versions(sess):
        week = next((s for s in older if not _of_two_versions(s) and _same_engine_and_file(s, sess)), None)
        if week and _is_full(week, lambda r: _counts(r, include_cpu_capped) and fnum(r.get("decode_tps"))):
            sess = week
            older = [s for s in older if not _of_two_versions(s)]
    if older and not _is_full(sess, lambda r: r.get("first_ever") != "True"):     # a check run, or short of a launch that counts
        later = _reads_later(sess, include_cpu_capped)      # first passes never stand in for later ones
        same = [s for s in older if _same_engine_and_file(s, sess)]     # one that counts, else one that only the clock's line holds out: its row says so
        sess = next((s for held in (include_cpu_capped, True) for s in same if is_full_and_counted(s, held)
                     and (not later or _reads_later(s, held))), sess)
    sess = _strongest(sess, older, include_cpu_capped)
    return sess, max((r["timestamp"] or "")[:10] for r in sess)


def program_rows(rows, include_cpu_capped=False):
    """The settings and individual runs must belong to the program and prompt that gave the number."""
    def key(r):
        return program(r), text_prompt(r)
    if len({key(r) for r in rows}) > 1:
        chosen = key(latest_session(rows, include_cpu_capped)[0][0])
        return [r for r in rows if key(r) == chosen]
    return rows


def one_sitting(rows, include_cpu_capped=False):
    """{context length: runs} of the ONE session that the numbers of a model file are read from. rows: every run of the file on one device, at one place and for
    one task, whatever the wording of the text and whatever the context length (latest_session picks). Two numbers of one file from sessions months apart would
    both stand in orders, and the older one says nothing of today: MLX's context grows with the text, so a text with another last sentence gave its old
    session a row of its own. Several lengths inside the session stay apart, for they were run on purpose. The first one is the length that counts: the
    smallest that holds the question and the answer."""
    newest = latest_session(rows, include_cpu_capped)[0]
    campaign, day, chosen = newest[0]["campaign"], (newest[0]["timestamp"] or "")[:10], program(newest[0])
    found = _lengths(r for r in rows if r["campaign"] == campaign and program(r) == chosen and text_prompt(r) == text_prompt(newest[0]) and (campaign or (r["timestamp"] or "")[:10] == day))
    return _by_length({length: runs for length, runs in found.items() if length in _lengths(newest)})


def _by_length(found):
    """The smallest context that holds the question and answer comes first."""
    def holds(length):
        tokens, need = fnum(length), [(fnum(r.get("prompt_tokens")) or 0) + (fnum(r.get("gen_tokens")) or 0) for r in found[length]]
        return (tokens is None or tokens < max(need), tokens or 0)
    return {length: found[length] for length in sorted(found, key=holds)}


def is_long_input_task(task):
    m = re.match(LONG_INPUT_TASK_PATTERN, task or "")
    return bool(m) and int(m.group(1)) >= LONG_INPUT_TOKENS


def is_android_long_input(r):
    return r.get("platform") == "android" and is_long_input_task(r.get("task"))


def reaches_protocol_floor(r):
    """Did a row run a release at or above its engine's entry in PROTOCOL_CAP_FLOOR? A build from a branch says no release and
    did not. ONNX Runtime GenAI writes its version as "<engine> <release> (...)"."""
    runtime, version = r.get("runtime") or "", r.get("engine_version") or ""
    for engine, floor in PROTOCOL_CAP_FLOOR.items():
        if runtime.startswith(engine):
            ran, least = (_RELEASE.match(v) for v in (version.removeprefix(f"{engine} "), floor))
            return bool(ran) and ran[1] == least[1] and [int(n) for n in ran[2].split(".")] >= [int(n) for n in least[2].split(".")]
    return False


def counts_at_any_fall(r):
    """Does the long-input exception of cpu-cap-rule hold for a row? For the long-context prompts with every version, for the
    protocol task from PROTOCOL_CAP_FLOOR on."""
    return is_android_long_input(r) and (r["task"].startswith(LONG_CONTEXT_TASK_PREFIX) or reaches_protocol_floor(r))


# an older name of is_android_long_input, kept for code that still imports it
is_android_long_context = is_android_long_input


def on_lab_phone(r):
    """Recognize the "(DDP <unit>)" marker used by callers to enable include_cpu_capped:
    arm_row(rows, include_cpu_capped=on_lab_phone(rows[0]))."""
    return " (DDP " in (r.get("device") or "")


UNMARKED_LAB_SETS = ("2026-09-10-ddp-m1q-36",)     # the lab's first runs, whose device column does not name the unit


def from_a_lab(r):
    """Identify a device-lab run by its DDP marker or the first unmarked lab folder, for the count of conditions and its orders."""
    return on_lab_phone(r) or os.path.basename((r.get("campaign") or "").rstrip("/")) in UNMARKED_LAB_SETS


def shallow_cap(r, arm=None, include_cpu_capped=False):
    """A row flagged cpu-capped that pools, counted (cpu-cap-rule): on an arm of
    CPU_CAP_EXEMPT_ARMS or an Android long-input task (counts_at_any_fall) whatever its fall, otherwise when
    its engine CPUs' clock ceiling fell by at most CPU_CAP_MAX_DROP_PCT (summary cpu_cap_drop_pct, read as the
    column shows it), or when the launch started under a free ceiling (summary cpu_cap_start_drop_pct, at most START_DROP): how far it
    falls after that is the engine's own work, and its user gets exactly that speed; or when include_cpu_capped=True (opt-in for shared lab phones whose
    CPUs start capped >15 %, marked explicitly on the surfaces). arm = the row's arm, by
    default its runtime column. A CPU arm's flagged row without the column (a summary built
    before 2026-10-08) stays out unless an exception applies."""
    if r.get("cpu_capped") != "true":
        return False
    if include_cpu_capped:
        return True
    if plain_arm((r.get("runtime") if arm is None else arm) or "") in CPU_CAP_EXEMPT_ARMS:
        return True
    if counts_at_any_fall(r):
        return True
    start = fnum(r.get("cpu_cap_start_drop_pct"))
    if start is not None and start <= START_DROP:
        return True
    drop = fnum(r.get("cpu_cap_drop_pct"))
    return drop is not None and drop <= CPU_CAP_MAX_DROP_PCT


def text_fail_flags(r):
    """What the text check says of a run that failed it ([""] = no reason given), [] when it passed or was not checked."""
    check, flags = r.get("text_check") or "", run_flags.ended(r, run_flags.TEXT)
    if check.startswith("FAIL"):
        return list(dict.fromkeys(check[len("FAIL:"):].split(",") + flags))
    return [] if check else flags


def is_backend_off(r):
    """A run that did not run on the cell's device, by its device lines or by its flags."""
    return r.get("backend_registered") == "false" or bool(run_flags.ended(r, run_flags.BACKEND))


def run_ended_flags(r):
    """The flags that say a run ended badly or ran on another device; a failed reply has its own (text_fail_flags)."""
    return run_flags.ended(r) + (["backend-not-registered"] if is_backend_off(r) else [])


def would_pool(a):
    """The session's runs that would have pooled (arm_row result `a`), cache-build runs aside: the N of every
    "k of N runs"."""
    return (a["n"] + a["run_ended_n"] + a["text_fail_n"] + a["cpu_capped_n"] + a["backend_off_n"]
            + a["bench_left_out_n"])


def run_ended_reason(a):
    """The flags that left runs of arm_row result `a` out (run-ended-rule and the device check) and how many, "" when
    none did."""
    k = a["run_ended_n"] + a["backend_off_n"]
    flags = [a["run_ended_flags"]] if a["run_ended_n"] else []
    flags += ["backend-not-registered"] if a["backend_off_n"] else []
    return f"{', '.join(flags)} ({k} of {would_pool(a)} runs)" if k else ""


RISING_NAMES = (("prefill_tps", "prompt"), ("decode_tps", "reply"), ("ttft_ms", "first token"))


def rising_reason(a, metric=None):
    """What of arm_row result `a` was still getting faster after the counted passes, "" when nothing was; with a metric, only what says
    something of that number: the prompt and the first token, which is mostly the prompt, or the reply. The number stays, and is never
    called the slower one (cold-warm-split, held_back)."""
    parts = [f"{name} {a['rising'][m]:.0f} %" for m, name in RISING_NAMES
             if m in a["rising"] and (not metric or (m == "decode_tps") == (metric == "decode_tps"))]
    return f"still rising: pass 5 over the middle of passes 2 to 4, {', '.join(parts)}" if parts else ""


def text_fail_reason(a):
    """The flags of the runs the text check left out of arm_row result `a` and how many, "" when it left none out."""
    return f"{a['text_fail_flags'] or 'text check failed'} ({a['text_fail_n']} of {would_pool(a)} runs)" if a["text_fail_n"] else ""


def _other_commit(a):
    """The words for a model folder that ran at another commit than the one its weights are on record from: its bits are read there."""
    ran = a["model_file"] if not public_files.named_file(a["model_file"]) else ""
    line = ran and public_files.find(a["model_id"], a["model_file"], a["model_sha256"], a["date"] or "9")
    return f"the model folder ran at commit {ran[:8]}, and its weights are on record from commit {line['revision'][:8]}" if line and line["revision"] not in ("-", ran) else ""


def left_out_note(a):
    """Both reasons as the leaderboard's date column carries them, with the note of a number no order is read from (cell_row)."""
    why = "; ".join(filter(None, (run_ended_reason(a), text_fail_reason(a))))
    return (f" ✕ left out: {why}" if why else "") + "".join(
        f" ⚠ {note}, no order" for note in (a.get("ceiling_fell"), a.get("cache_launches") and CACHE_NOTE) if note) + (f" ⚠ {login_note(a)}" if login_note(a) else "")


def range_text(low, high):
    """'5,660–8,607' or '584.9–753.0'; one number where both read alike; '5,660 or more' and '753.0 or less' where nobody knows the other end."""
    low, high = (v and v != math.inf and f"{v:,.{0 if (low or high) >= 1000 else 1}f}" for v in (low, high))
    return f"{low} or more" if not high else f"{high} or less" if not low else low if low == high else f"{low}–{high}"


def prompt_fields(a, first=False):
    """Bounds by the common clock, alongside prefill_tps (the engine's rate). A first pass keeps its own clock (§16.4)."""
    ends, words = a["prompt_ends"], a["prompt_words"]
    low = high = None
    note = ""
    if a["prefill"] and prompt_clock.TOO_FEW not in words:
        if first:
            note = "the engine's own, first pass"
        elif not ends:
            note = ", ".join(["the engine's own", *words])
        else:
            low, high = (end[0] for end in ends[:2])
            if a["first_step"] == prompt_clock.ONE_CLOCK:
                low = high = a["prefill_printed"]
            if not low:     # nobody knows how slow it may be
                low, note = None, "first token not timed"
            elif low != high or fmt(high) != fmt(a["prefill"]):
                note = f"engine reports {fmt(a['prefill'])}"
    return {"prefill_low": low, "prefill_high": high, "prefill_note": note}


def prompt_text(c, unit=""):
    """The prompt speed of a dashboard cell (its "prefill_tps" and prompt_fields) as its tables write it."""
    low, high = c.get("prefill_low"), c.get("prefill_high")
    value = (fmt(high) if low == high or not low else range_text(low, high)) if high else fmt(c["prefill_tps"])
    return value + unit + " or less" * bool(high and not low) + note_beside(c.get("prefill_note") or "") + prompt_note(c.get("prefill_apart"))


def note_beside(words, mark=""):
    """What the replies say of a number (headline_reply) as it stands behind it, without what its mark (unlike_marks) says."""
    words = "; ".join(w for w in words.split("; ") if w and w not in mark)
    return f" ({words})" if words else ""


def not_again(rows, a):
    """Why the dashboard's list no longer measures the row of a number on its device, in words, "" where it does. The number (arm_row result
    `a` of these rows) stays, with these words beside it; no order reads them."""
    from render_dashboard import left_out    # here: render_dashboard imports this module
    whys = {left_out(r) for r in rows if a["model_file"] in ("", r.get("model_file") or "")}
    return reason_text(whys.pop()) if len(whys) == 1 and all(whys) else ""


def prompt_apart(speeds, width):
    """The two ends of the shown prompt speed where the gap exceeds this task's width."""
    return f"{min(speeds):.1f} to {max(speeds):.1f}" if speeds and max(speeds) - min(speeds) > min(speeds) * width / 100 else ""


def prompt_note(apart):
    """Behind a prompt speed: how far its runs lie apart (arm_row "prefill_apart")."""
    return f" (runs {apart})" if apart else ""


def android_marks(task, arm, a):
    """The page's clock mark and the heat states the phone reported."""
    notes = []
    if a.get("cpu_capped_counted_n"):
        from render_dashboard import cap_fields, cap_mark
        notes.append(cap_mark(dict(cap_fields(a), platform="android", task=task, arm=arm, engine=a["engine"])))
    initial = sorted(set(a.get("start_heat", ())) | set(a.get("thermal_initial", ())))
    for when, states in (("at the start", initial), ("at the end", a.get("end_heat", []))):
        if warm := [state for state in states if state and state != "nominal"]:
            notes.append(f"heat {when}: {', '.join(warm)}")
    return notes


def row_notes(plat, task, one, line=()):
    """What a reader has to know of the runs behind a row, in sentences that need nothing beside them, [] = nothing. one: (arm, its cell_row result);
    line: the numbers it is compared with. A note gives no order and takes none away: of a pair, order and not_ranked say that. The words that
    a table has beside the number itself (headline_reply, beside_mark, left_out_note) are in it too, so a page asks for the notes here alone."""
    arm, a = one
    where, notes = place(plat, arm), [NO_RELEASE if release_mark(a) else "", a.get("sampler"), thinking_note(a), _our_build(plat, one)[1]]
    cores, least = a["beside_cores"], cores_beside(plat, where, a["beside_read"])
    if cores is not None and cores >= least:
        when = {"before the start": "just before one of its runs", "before and after": "just before or after one of its runs"}.get(a["beside_read"], "while it was timed")
        means = [(x["beside_mean"], x["campaign"]) for other_arm, x in line if x is not a and place(plat, other_arm) == where]
        alike = means and a["beside_mean"] is not None and all(m is not None and day == a["campaign"] and abs(m - a["beside_mean"]) < least for m, day in means)
        notes.append(f"other programs kept up to {cores:.1f} CPU cores busy {when}" + (", and about as many beside every number it is compared with" if alike else ""))
    for why in filter(None, (_disturbed(plat, arm, a), gpu_shared(plat, arm, a))):
        notes.append(f"{why}, so it is in no order until it is measured again")
    if low := known_low(plat, arm, a):
        notes.append(f"this number may read too low: {low}")
    for metric, what in (("decode_tps", "reply"), ("prefill_tps", "prompt")):
        if metric in a["slowed"]:
            kept, which = _speed_kept(a, metric)
            notes.append(f"the device {kept} during its runs: {which} counted {what} is {100 * (1 - a['slowed'][metric][0]):.0f} % slower than the one before it")
    if task in ONE_TEXT and a["wordings"] == [""]:
        notes.append("its runs read the older version of the text" + (f" ({NEWER_TEXT} tokens fewer)" if a["prompt_tokens"] in OLDER_TEXT else ""))
    if reach := _not_public(a):
        notes.append(reach + (", so nobody else can measure it" if reach == public_files.NOT_PUBLISHED else "") + ", and it is in no order")
    notes += [_older(plat, arm, a), a.get("other_file"), _other_commit(a),
              _row_words(ROW_NOTES_TSV).get((os.path.basename(a["campaign"]), arm.split(" ")[0], a["model_id"], task))]
    if a.get("cooled"):
        notes.append(COOLED_WORDS)
    if a["start_battery"] is not None:
        notes.append(f"a run started with {a['start_battery']} % of the battery")
    if plat == "android":
        notes += android_marks(task, arm, a)
    if warm := [h for h in a["start_heat"] if h != "nominal"] if plat == "ios" else []:
        notes.append(f"a run started when the phone was warm already (heat state {', '.join(warm)})")
    notes += [f"{why}, so it is in no order" for why in (a.get("ceiling_fell"), a.get("cache_launches") and CACHE_NOTE) if why]
    notes.append(login_note(a))
    if not a.get("ceiling_fell") and _on_phone_cpu(plat, arm) and a["cpu_start_drops"] and a["cpu_start_drops"][1] > START_DROP:
        notes.append(f"the clock ceiling of the processor stood at {100 - a['cpu_start_drops'][1]:.0f} % of its maximum when a run started")
    notes += [f"left out: {why}" for why in (run_ended_reason(a), text_fail_reason(a)) if why]
    if (again := len(a["launches_again"])) and (made := len(a["launches"])):
        notes.append(f"{made} launches, {again} of them repeated the same night" if again < made else
                     f"{'its launch was' if made == 1 else f'its {made} launches were'} made when the row was repeated the same night, and none of the first ones counts")
    if untried := _untried_file(plat, arm, a):
        notes.append(f"{untried}, so it takes no order away")
    notes += headline_reply(plat, task, dict(a, warm_build="", cold_build="")).split("; ")      # the program is named above
    forms = collections.defaultdict(list)
    for metric, said in notes_beside(plat, task, one).items():
        for note in said:
            forms[note].append(fastest_forms.AT[metric])
    notes += [note + (f" ({' and '.join(at)})" if "times as fast" in note else "") for note, at in forms.items()]
    return [n[0].upper() + n[1:] + "." for n in dict.fromkeys(notes) if n]


def notes_beside(plat, task, one):
    """{metric: [sentence]}: what belongs right below one number of a row and not beside the row (form_notes)."""
    numbers = {"prefill_tps": one[1]["prefill"], "ttft_ms": one[1]["ttft"], "decode_tps": one[1]["cold_median"]}
    return {metric: said for metric, value in numbers.items() if value and (said := form_notes(plat, task, one, metric))}


def ttft_note(cell):
    """Behind a time to first token, from an arm_row result or a dashboard cell: why it is empty ("ttft_left_out"), else what it is
    ("ttft_about") and that nobody timed it ("ttft_estimate")."""
    words = [w for w in (cell.get("ttft_left_out"), cell.get("ttft_about"), cell.get("ttft_estimate")) if w]
    return f" ({'; '.join(words)})" if words else ""


def mem_note(why):
    """Behind a memory number: why it is empty or compared with nothing (arm_row "mem_left_out", "mem_peak_left_out", "mem_apart")."""
    return f" ({why})" if why else ""


def ttft_about(rows):
    """What a reader has to know of the time to the first token of a number's runs: that it is the first answer in a new process, which holds
    the engine's one-time set-up, for every runtime alike; a copy of the model's state in it (prompt_clock.state_copy_words); and what of it
    an app can do earlier (generator_words)."""
    runs = [r for r in rows if fnum(r["ttft_ms"])]
    first = "first answer in a new process" if runs and all(pass_state(r) == FIRST_PASS for r in runs) else ""
    return "; ".join(filter(None, (first, prompt_clock.state_copy_words(runs), prompt_clock.generator_words(runs))))


# the memory numbers that are held against no other, between versions of one runtime either, and why (arm_row "mem_apart";
# methodology/memory.md). Both go away by themselves: with one engine for all runs, and with a record that says the cache was there
NEW_ENGINE_MEMORY = "new engine in each run"
CACHE_BUILT = "weight cache built in this launch"
MEM_APART = {
    NEW_ENGINE_MEMORY: "In the tests of a set length (1,024 / 256 and longer) on the iPhones and the Mac, LiteRT-LM opened a new engine for each "
                       "run, and the later ones often use less memory than the first; MLX and llama.cpp load once. LiteRT-LM's memory there "
                       "can therefore be lower than in an app that opens one engine, and it is not compared, with another version of it either.",
    CACHE_BUILT: "This launch built the engine's weight cache while it loaded, and that can stay in its memory: 14 to 38 % more in the three "
                 "models measured both ways on the Mac's GPU. From 19 December 2026 on, our runner deleted LiteRT-LM's cache there "
                 "after every launch. A program that finds the cache can use less, so this memory is not compared, with another version of the "
                 "same runtime either.",
}
MEM_APART_NOTE = " ".join(f'"{word}": {why}' for word, why in MEM_APART.items())
CACHE_DELETED_SINCE = "2026-12-19T10:22"  # UTC, commit 4c7bf9c74; scripts/bench_matrix_mac.sh drop_big_caches
# the sessions before it whose text launches built them. Their records show it, as all of the Mac since 2026-11-25: the file pages
# mapped into the process (mem_external_median_mb) are more than a third of the file after a build and at most 27 % of it with the cache. In
# the first of the two, LFM3 1.7B's file for GPUs found one
CACHES_NEW_IN = ("2026-12-19-dashboard-v1-m4max-updates-mac", "2026-12-03-m4max-protocol-mac")
HAD_ITS_CACHE = "mixed_int4_gpu_ekv2048"


MEMORY_WORDS = {NEW_ENGINE_MEMORY: "a new engine for each run", CACHE_BUILT: "built its weight cache too"}
CACHE_READ_SINCE = "2026-11-25"
CACHE_NOT_READ = ("weight cache built or not: unknown", "The records of the Mac before 25 November 2026 do not show whether a launch of LiteRT-LM on the GPU found "
                  "its weight cache or built it, and building it takes more memory")


def memory_note(plat, arm, a):
    """(a few words, the whole reason) beside a memory number that is not known to be wrong (known_wrong) and is held against no other: MEM_APART, or a
    launch of which nobody knows whether it built its weight cache. None = nothing to say."""
    if a["mem_apart"]:
        return MEMORY_WORDS[a["mem_apart"]], MEM_APART[a["mem_apart"]]
    return CACHE_NOT_READ if (plat, place(plat, arm)) == ("mac", "GPU") and _weight_cache(arm) and a["date"] < CACHE_READ_SINCE else None


def _weight_cache(runtime):
    """Does this runtime keep the prepared weights in a file, so that a first launch builds it? What the others build at a first launch (llama.cpp
    on a phone's GPU: compiled programs) is another thing, and nobody measured what it does to their memory."""
    return runtime.startswith("litert-lm") and runtime != "litert-lm-npu"


def memory_apart(r):
    """Why the memory of the summary row r is held against no other number: a word of MEM_APART, or ''. A record can say whether its
    launch built the cache (first_ever). Where it does not, a launch on the Mac's GPU since CACHE_DELETED_SINCE did, and those of
    CACHES_NEW_IN; launches before 2026-11-25 have no reading that tells it."""
    if pass_state(r) == NEW_ENGINE:
        return NEW_ENGINE_MEMORY
    if not _weight_cache(r.get("runtime") or ""):
        return ""
    if r.get("first_ever") in ("True", "False"):
        return CACHE_BUILT if r["first_ever"] == "True" else ""
    if r.get("platform") != "mac" or without_metal(r.get("runtime") or "") != "litert-lm":
        return ""
    new = os.path.basename(r.get("campaign") or "") in CACHES_NEW_IN and HAD_ITS_CACHE not in (r.get("model_id") or "")
    return CACHE_BUILT if new or (r.get("timestamp") or "") >= CACHE_DELETED_SINCE else ""


def peaks_since_start(sess, counted):
    """[the most memory (MiB) each launch of a session held since it started, loading included] for the launches that a counted
    run comes from and whose records hold it. On a Mac and an iPhone a first pass begins a launch, but a Mac program
    that is started for every run (_alone); elsewhere all passes of a launch carry its start time."""
    launches, began = [], None
    for r in sorted(sess, key=in_order):
        apple = r.get("platform") in ("mac", "ios") and not _alone({**r, "compare_start": ""})     # a process each, also within a comparison's start
        if began is None or (r.get("cold_run") == "True" if apple else r.get("timestamp") != began):
            began = r.get("timestamp")
            launches.append([])
        launches[-1].append(r)
    counted = {id(r) for r in counted}
    launches = [x for x in launches if any(id(r) in counted for r in x)]
    return [max(v) for x in launches if (v := [p for r in x if (p := fnum(r.get("mem_peak_since_start_mb")))])]


def memory_number(a):
    """(the memory in MB that a change of a row is judged by, how it is read) of an arm_row or a cell_row: the steady value, MIDDLE, else the
    peak, "". The one place that chooses. A table that shows one number shows the peak, and says so. Two numbers are held against each other
    only where this word and `mem_state` are the same and `mem_apart` is empty on both sides; memory_moves.line_for() says from which
    difference on it is a change."""
    return (a["mem"], a["mem_way"]) if a["mem"] else (a["mem_peak"], "")


def _rested(passes):
    """A rest between passes, as the summary or the records give it. A rest before the launch does not count."""
    first = passes[0]
    if first.get("platform") == "android" and _on_phone_cpu("android", first["runtime"]) and not first["task"].startswith(PROTOCOL_TASK_PREFIX):
        return True
    if any(re.search(r"(?:^|; )rest=[1-9]", p.get("run_settings") or "") for p in passes):
        return True
    records = [(p.get("source"), p.get("source_record") or "") for p in passes]
    return any(c.get(k) for c in _record_conditions({"records": records})
               for k in ("restBeforeSeconds", "restBeforeSecondPassSeconds", "pauseBetweenRunsSeconds"))


def _fall(launches, metric):
    """Fastest pass over the counted number, where more than half the launches fell from pass to pass. Read a time as a speed."""
    ratios, falls = [], 0
    for row in launches:
        passes = row.get(COUNTED_PASSES) or [row]
        values = [fnum(p.get(metric)) for p in passes]
        first = row.get("first_pass")
        cold = fnum(first.get(metric)) if first and not run_flags.ended(first) and not text_fail_flags(first) else None
        if repeated := row.get(f"{metric}_counted"):
            values = list(map(float, repeated.split()))
            cold = fnum(row.get(f"{metric}_before"))
        if len(values) < 2 or not all(values) or len({p.get("launch_index") for p in passes}) > 1 or _rested(passes):
            ratios.append(1)
            continue
        middle = statistics.median(values)
        if metric == "ttft_ms":
            values, middle, cold = [1 / v for v in values], 1 / middle, cold and 1 / cold
        if cold and cold > max(values):
            values.insert(0, cold)
        falls += all(x > y for x, y in zip(values, values[1:]))
        ratios.append(max(values) / middle)
    return statistics.median(ratios) if 2 * falls > len(ratios) else 1


def arm_row(rows, include_cpu_capped=False, later=False, first=False):
    """One leaderboard line from the set of runs that gives the cell its number. `later` reads the later passes alone, and
    `first` reads the first passes alone. The reply speeds of the Mac and the iPhones are by one clock for every runtime (prompt_clock.one_clock)."""
    rows = [prompt_clock.one_clock(r) for r in rows]
    sess, date = latest_session([r for r in rows if r["cold_run"] == "False"] if later else rows, include_cpu_capped)
    others = {} if later or first else other_sets(sess, rows, include_cpu_capped)
    # same-state-rule: a phone's records that name the pass that counts are never pooled with records of the form before, not
    # even inside one session; .get: a summary built without the counted_pass column
    every_pass = [r for r in sess if r.get("platform") == "android" and r.get("counted_pass")] or sess
    sess = launch_rows([r for r in every_pass if r["cold_run"] == "True"] if first else every_pass)
    # firstEver rows are the engine-cache build (cold-warm-split: reported
    # separately, never as the engine's speed) — they stay in the session for
    # quant/engine identity but contribute to no metric pool
    meas = [r for r in sess if r.get("first_ever") != "True"]
    # run-ended-rule: a run that ended badly (a wrong exit, a timeout, other token counts than
    # the cell's) is not a measurement, whatever rates it printed; first, so that such a run gives
    # this reason and not the empty reply it left behind; .get: summaries built before
    # 2026-12-23 have no run_flags column
    run_ended = [r for r in meas if run_flags.ended(r)]
    meas = [r for r in meas if not run_flags.ended(r)]
    # text-check-rule: a run whose decoded text failed the text check is not a
    # measurement either — same treatment, counted so the surfaces can say why
    # a pool shrank or emptied; .get: summaries built before 2026-10-06 have no
    # text_check column
    text_fail = [r for r in meas if text_fail_flags(r)]
    text_checked = sum(1 for r in meas if r.get("text_check") or text_fail_flags(r))
    meas = [r for r in meas if not text_fail_flags(r)]
    # Check caps after text so a run failing both counts as a text failure.
    # shallow_cap accepts shallow drops, free starts and qualifying long inputs
    # or accelerator arms. include_cpu_capped also admits deeper drops.
    # Summaries before 2026-10-07 have no cpu_capped field.
    cpu_capped = [r for r in meas
                  if r.get("cpu_capped") == "true"
                  and not shallow_cap(r, include_cpu_capped=include_cpu_capped)]
    cpu_read = sum(1 for r in meas if r.get("cpu_capped"))
    meas = [r for r in meas
            if r.get("cpu_capped") != "true"
            or shallow_cap(r, include_cpu_capped=include_cpu_capped)]
    # a run whose own device lines did not show the cell's device measured another
    # device — same treatment, last; .get: summaries built before 2026-10-07 have no
    # backend_registered column
    backend_off = [r for r in meas if is_backend_off(r)]
    meas = [r for r in meas if not is_backend_off(r)]
    # same-pass-rule: a llama-bench run whose rates are not the repetitions that count (the mean where no log has
    # them, or the only one it ran) never pools with one whose rates are: it leaves the pool where the session has
    # a counted run. Where it has none the number stands, and the surfaces say what it is (bench_other)
    bench_other = sorted({other_pass(r.get("bench_pass")) for r in meas})
    bench_left_out = [r for r in meas if other_pass(r.get("bench_pass"))] if "" in bench_other else []
    if bench_left_out:
        meas = [r for r in meas if not other_pass(r.get("bench_pass"))]
    # one row for the counted passes of a launch, on every platform (bench_common.launch_rows). A pass after the fourth is in none:
    # it only says whether the launch was still getting faster (rising, below)
    launched = launch_rows([r for r in sess if not _prepared_cpu_weights(r)], meas)
    behind = {id(p) for r in launched for p in (r, *r.get(COUNTED_PASSES, ()))}
    meas = [r for r in meas if id(r) in behind]
    # the pool's runs that ran under a cap and passed shallow_cap: the surfaces mark the
    # number with how many there were and the largest fall among them
    capped_counted = [r for r in meas if shallow_cap(r, include_cpu_capped=include_cpu_capped)]
    counted_drops = [fnum(r.get("cpu_cap_drop_pct")) for r in capped_counted]
    counted_start_drops = [fnum(r.get("cpu_cap_start_drop_pct")) for r in capped_counted]
    # A static cap is a property of each run. Two group maxima may come from
    # different runs, and missing launch samples cannot establish a static cap.
    starts_complete = bool(capped_counted) and None not in counted_start_drops
    # the number of a launch is the middle one of its counted passes, the number of a cell the middle one of its launches
    warm_launches = _by_launch([r for r in launched if r["cold_run"] == "False"], "decode_tps", lambda r: fnum(r["decode_tps"]))
    warm = [v for r in meas if r["cold_run"] == "False" and (v := fnum(r["decode_tps"]))]
    cold = [fnum(r["decode_tps"]) for r in meas if r["cold_run"] == "True"]
    cold = [v for v in cold if v]
    # what ran before the counted pass, per pool; two states in one pool are both named (same-state-rule)
    states = {flag: " / ".join(sorted({pass_state(r) for r in meas if r["cold_run"] == flag and fnum(r["decode_tps"])}))
              for flag in ("False", "True")}
    wmed, warm_ends = prompt_clock.middle(warm_launches) if warm else (None, None)
    spread = ((max(warm) - min(warm)) / wmed * 100) if wmed and len(warm) > 1 else 0.0
    # Cold median + spread, for the regimes that have no warm runs (Android
    # v1: every run is a fresh process) and for the cold column beside a warm
    # one (no-cherry-pick: the median of the session's runs, with its spread,
    # never a single trial). Until 2026-12-23 the leaderboard and the charts
    # printed the session's last cold run.
    cmed = statistics.median(cold) if cold else None
    cspread = ((max(cold) - min(cold)) / cmed * 100) if cmed and len(cold) > 1 else 0.0
    # Select prefill and TTFT from the same regime as decode. For text tasks
    # headline_regime uses the later pass that counts where a launch has one
    # (pass 2 on a phone, the middle of passes 2 to 4 on a Windows PC) and the
    # platform default otherwise. Protocol cells use warm runs when available.
    # A shift in the share of warm runs alone could trigger prefill-drop if we mixed passes. A session
    # whose platform or task is not one value, or a text task on a platform REGIME does not
    # name, keeps the pool of all its runs (prefill_regime "").
    plats = {r.get("platform") or "" for r in sess}
    tasks = {r.get("task") or "" for r in sess}
    p_regime = ""
    # a text cell whose launches count a later pass, valid or not (_later_pass_due)
    second_pass_due = False
    if len(plats) == 1 and len(tasks) == 1:
        plat, task = next(iter(plats)), next(iter(tasks))
        second_pass_due = (plat in SECOND_PASS_PLATFORMS and not task.startswith(PROTOCOL_TASK_PREFIX)
                           and _later_pass_due(sess))
        if first:
            p_regime = "cold"
        elif task.startswith(PROTOCOL_TASK_PREFIX) or plat in REGIME:
            p_regime = "warm" if later else headline_regime(plat, task, {"warm_n": len(warm), "second_pass_due": second_pass_due})
        elif warm:      # Linux: a first pass enters none of the three numbers (_reads_warm)
            p_regime = "warm"
    p_runs = ([r for r in meas if r["cold_run"] == ("False" if p_regime == "warm" else "True")]
              if p_regime else meas)
    if second_pass_due:
        # prompt, reply and first token of the same passes: one without a reply speed gives none of the three
        p_runs = [r for r in p_runs if fnum(r["decode_tps"])]
    p_launched = [r for r in launched if (not p_regime or r["cold_run"] == ("False" if p_regime == "warm" else "True"))
                  and (not second_pass_due or fnum(r["decode_tps"]))]
    # A middle value can stand for several runs. Any of them could have been hot.
    heat_runs = [p for r in p_runs for p in r.get(COUNTED_PASSES, [r])]
    cool = COOL.get(next(iter(plats)), set()) if len(plats) == 1 else set()
    launch_starts = [r for r in sess if r["cold_run"] == "True" and run_flags.BEGAN_HOT not in run_flags.row_flags(r)] or p_runs
    # the prompt rate of a run whose prompt clock stopped early is in no number (run_flags.PROMPT_CLOCK_EARLY)
    clock_early = [run_flags.PROMPT_CLOCK_EARLY in run_flags.row_flags(r) for r in p_runs]
    prefill = [fnum(r["prefill_tps"]) for r, early in zip(p_runs, clock_early) if not early]
    prefill = [v for v in prefill if v]
    prompt, prompt_shown = prompt_clock.middle(_by_launch(p_launched, "prefill_tps", lambda r: fnum(r["prefill_tps"]) if run_flags.PROMPT_CLOCK_EARLY
                                                          not in run_flags.row_flags(r) else None)) if prefill else (None, None)
    ordered = prompt_clock.of_runs(_by_launch(p_launched, "prefill_tps", prompt_speed))
    # the prompt speed as a table prints and colours it (row_colours.painted): up to the first text where every runtime's was timed the same way, and
    # LiteRT-LM's with its first step anywhere else; every other runtime's own clock ends at the first token
    def shown_prompt(r):
        if not fnum(r["prefill_tps"]) or run_flags.PROMPT_CLOCK_EARLY in run_flags.row_flags(r):
            return None
        reading = prompt_clock.up_to_first_token(r, _first_steps)
        average = reading[1] == prompt_clock.ONE_STEP and not prompt_clock._step(r)
        return reading, average

    shown_prompts = _by_launch(p_launched, "prefill_tps", shown_prompt) if prefill else []
    printed, first_step = prompt_clock.up_to_first_token_of_runs(
        [[reading for reading, _ in launch] for launch in shown_prompts])
    average_step = {}
    by_sums = any(r.get(prompt_clock.BY_ITS_SUM) for r in p_runs)       # a count of how far runs lie apart takes them as the engine reported them
    if printed is not None and not by_sums and any(average for launch in shown_prompts for _, average in launch):
        average_step["prefill_tps"] = prompt
    shared_counts = {fnum(r.get("prompt_tokens")) for r in p_runs} if first_step == prompt_clock.ONE_CLOCK else set()
    shared_tokens = int(next(iter(shared_counts))) if len(shared_counts) == 1 and None not in shared_counts else None
    # first tokens of two clocks never share a median: the clock of the newest run counts (2026-12-23)
    timed = [r for r in p_runs if fnum(r["ttft_ms"])]
    clock = prompt_clock.clock_of(max(timed, key=lambda r: r.get("timestamp") or "")) if timed else ""

    def first_text(r):
        return fnum(r["ttft_ms"]) if prompt_clock.clock_of(r) == clock else None
    # in a tuple of its own: "timed by a clock" (None) is a finding too, not a missing value
    first_token = prompt_clock.first_token_of_runs([[t for t, in found] for found in _by_launch(
        p_launched, "ttft_ms", lambda r: first_text(r) and (prompt_clock.first_token(r, prompt_speed(r)),))], p_runs)
    ttft_launches = _by_launch(p_launched, "ttft_ms", first_text)
    # one value for each counted row, like warm, cold and prefill: a caller can read these four by their names at arm_row's return
    ttft = [v for r in p_runs if (v := first_text(r))]
    ttft_number, ttft_ends = prompt_clock.middle(ttft_launches) if ttft_launches else (None, None)
    def time_source(r):
        if not first_text(r):
            return None
        kind = prompt_clock.first_token_kind(r, _first_steps)
        lower = (prompt_clock.prompt_time(r) if kind == prompt_clock.ONE_STEP else
                 fnum(r["ttft_ms"]) if kind == prompt_clock.THIS_PASS else fnum(r.get("ttft_least_ms")) or 0)
        return kind, lower

    first_steps = _by_launch(p_launched, "ttft_ms", time_source)
    if not by_sums and any(kind == prompt_clock.ONE_STEP for launch in first_steps for kind, _ in launch):
        average_step["ttft_ms"] = prompt_clock.middle([[lower for _, lower in launch] for launch in first_steps])[0]
    timed_launches = _by_launch(p_launched, "ttft_ms", lambda r: first_text(r) and r)
    estimated = prompt_clock.estimate_range(timed_launches)
    ttft_open = estimated if estimated and estimated[1] is None else None
    prefill_open = (None, prompt) if prompt and ttft_open and first_step in (
        prompt_clock.ALIKE, prompt_clock.SAME_FILE, prompt_clock.USUAL, prompt_clock.ONE_STEP) else None
    # what each number is where fewer than half of its launches had other programs beside them, and those are taken at the worst and the best they can be
    def reply_most(r):
        return (v := fnum(r["decode_tps"])) and (v,) * 3

    def prompt_most(r):
        s = prompt_speed(r)
        return s and s.value is not None and (s.least, s.most, s.engines)

    def first_most(r):
        shown, found = first_text(r), first_token["ends"] and prompt_clock.first_token(r, prompt_speed(r))
        return shown and ((*found[::-1], found[0]) if found else (shown,) * 3)

    few = {}
    # A launch may stand for several passes. Use the highest load of the counted passes, and its own reading.
    loads = heat_runs if plats == {"mac"} else p_runs
    cores, read = max(((v, r.get("beside_read") or "") for r in loads if (v := fnum(r.get("beside_cores"))) is not None), default=(None, ""))
    # Without a single reading every launch counts as busy, so the limit cannot change the answer.
    if read != LOAD_READ and p_runs and any(fnum(r.get("beside_cores")) is not None for r in heat_runs):
        platform = p_runs[0].get("platform") or ""
        least = cores_beside(platform, place(platform, p_runs[0]["runtime"]), read)
        few = {metric: found for metric, ends in (("decode_tps", reply_most), ("prefill_tps", prompt_most), ("ttft_ms", first_most))
               if (found := _few_beside(p_launched, metric, ends, least))}
    # why no time to first token is left, though runs were made (build_summary.first_text_late); .get: older summaries
    late = [r["ttft_left_out"] for r in p_runs if r.get("ttft_left_out")] if not ttft_launches else []
    # how much faster the passes after the counted ones were (bench_common.LATER_GAIN), the middle one of the same launches:
    # past the limit the launches were still getting faster, and the number is one of a rising row
    gains = {}
    for r in p_launched:
        for metric, factor in (r.get(LATER_GAIN) or {}).items():
            gains.setdefault(metric, []).append(factor)
    rising = {m: (statistics.median(v) - 1) * 100 for m, v in gains.items() if statistics.median(v) > RISE_LIMIT}
    # the first passes' prefill and TTFT, as cold_median is their decode: what stands beside a cell that reads its
    # later passes, and what says how far the two are apart
    first_passes = [r for r in meas if r["cold_run"] == "True"]
    cold_prefill = [v for v in (fnum(r["prefill_tps"]) for r in first_passes) if v]
    cold_ttft = [v for v in (fnum(r["ttft_ms"]) for r in first_passes) if v]
    first_word = [v for v in (fnum(r.get("start_to_first_word_ms")) for r in first_passes) if v]
    # iOS rows carry phys_footprint; android rows only RSS (no Android
    # equivalent of footprint — never fabricated). Same column, semantics
    # disclosed in the header note.
    # The steady value and the peak are read in one list of runs: those of the headline numbers (p_runs) that hold both. A first
    # pass can hold another amount than the later ones, and over two lists a peak can lie below the steady value. A run that
    # lacks one of the two is out of both, and the cell says so. Where no counted run holds both, the steady value stands
    # alone, else the peak; no other run stands in for them.
    # A median with the load in it (mem_way "") is no steady value; a summary of before 2026-12-24 does not say it.
    def memory(r, kind):
        if kind == "median" and r.get("mem_way", MIDDLE) != MIDDLE:
            return None
        footprint = fnum(r.get(f"mem_footprint_{kind}_mb"))
        if r.get("platform") == "mac" and (drafter_of(r["runtime"]) or r["task"] in TEXT_KINDS):
            return footprint
        return footprint or fnum(r.get(f"mem_resident_{kind}_mb"))

    held = {id(r): [memory(r, "median"), memory(r, "peak")] for r in meas}
    counted = [held[id(r)] for r in p_runs]
    both = [v for v in counted if all(v)]
    mem = [v[0] for v in both or counted if v[0]]
    mem_peak = [v[1] for v in both or counted if v[1] and (both or not mem)]
    mem_left_out, mem_peak_left_out = (
        f"none in the counted runs{' with a steady value' if i and mem else ''}, only in {n} other" if not found and (n := sum(bool(v[i]) for v in held.values())) else ""
        for i, found in enumerate((mem, mem_peak)))
    if both and (lack := sum(any(v) and not all(v) for v in counted)):
        mem_left_out = f"{lack} of {len(counted)} counted runs left out: no peak or no steady value"
    mem_apart = next((why for r in p_runs if any(held[id(r)]) and (why := memory_apart(r))), "") if mem or mem_peak else ""
    since_start = peaks_since_start(sess, p_runs)
    quants, qcorr = set(), False
    for r in sess:
        # corrected_quant also restores an audited label for rows recorded
        # without one (the Android Qwen3-4B LiteRT case), so it runs on every row
        q, c = corrected_quant(r["runtime"], r["model_id"], r["quantization"] or "", r)
        if q:
            quants.add(q)
            qcorr = qcorr or c
    quants = sorted(quants)
    engines = sorted({r["engine_version"] for r in sess if r["engine_version"]})
    files = sorted({os.path.basename(r.get("model_file") or "") for r in sess} - {""})
    starts = [fnum(r.get("cpu_cap_start_drop_pct")) for r in p_runs]
    older = set(map(before_repair, p_runs))
    apple = plats <= {"mac", "ios"}
    programs = sorted({(r.get("engine_artifact") or "").rpartition("sha256:")[2] for r in p_runs})
    reply_ends = ([min(cold), max(cold), len(cold)] if cold else None) if p_regime == "cold" else warm_ends
    result = {
        "package": of_package(sess[0]) if sess else "",
        # of the runs of the headline numbers: when each launch began, how far below its maximum the CPU's clock ceiling stood
        # then, least and most (None: not recorded for every run), and whether llama-bench timed the reply from an empty context, as
        # its records without the depth stamp did (methodology/android.md)
        "times": sorted({r["timestamp"] for r in p_runs}),
        "launches": sorted({r["timestamp"] for r in p_launched}),
        # during how many of them somebody logged into the PC, of how many (login_note)
        "login_launches": tuple(len({r["timestamp"] for r in found}) for found in ([r for r in p_launched if run_flags.LOGIN in run_flags.row_flags(r)], p_launched)),
        # those of them that were made when the row was made a second time that night (build_summary.made_again); .get: older summaries
        "launches_again": sorted({r["timestamp"] for r in p_launched if r.get("made_again") == "again"}),
        # of the launches that count the one with the most, and what says it (build_summary.beside_of)
        "beside_cores": cores, "beside_read": read,
        # the largest share of the time of one of them that a Mac's GPU worked for other programs (build_summary.beside_gpu_of); None = no record says it
        "beside_gpu": max((v for r in p_runs if (v := fnum(r.get("beside_gpu_pct"))) is not None), default=None),
        # on average over them, where a log has the counted passes of every one; None = it has not
        "beside_mean": statistics.mean(fnum(r["beside_cores"]) for r in p_runs) if p_runs and all(r.get("beside_read") == "counted passes" for r in p_runs) else None,
        "load_unread": any(map(_load_unread, heat_runs)),
        "few_beside": few,      # {metric: _few_beside}
        # each pass records the heat it started at, and a launch started at that of its first pass; where none is marked as the
        # first, that of the runs behind the number
        "start_heat": sorted({r.get("thermal_initial") or ("not recorded" if r.get("platform") == "ios" else "") for r in launch_starts} - {""}),
        "end_heat": sorted({r.get("thermal_final") or "" for r in heat_runs} - {""}),
        "hot_start": sorted({r.get("thermal_initial") for r in heat_runs} - cool - {"", None}),
        "hot_end": sorted({r.get("thermal_final") for r in heat_runs} - cool - {"", None}),
        "sampler_settings": (settings := sampler_settings(p_runs)),
        "sampler": FILE_PICK + ": " + " / ".join(settings) if settings else "",
        "sampled": sorted({run_flags.sampled_at(r) for r in p_runs} - {""}),
        # the lowest battery level that a run behind the number started at, where one was too low (None: none was)
        "cooled": any(run_flags.COOLED in run_flags.row_flags(r) for r in p_runs),
        "start_battery": min((level for r in p_runs if (level := run_flags.battery_low(r)) is not None), default=None),
        "device": sess[0].get("device") or "" if sess else "",
        **{key: statistics.median(n) if (n := [v for r in p_runs if (v := fnum(r.get(key)))]) else None
           for key in ("prompt_tokens", "gen_tokens")},
        "gen_tokens_most": max((v for r in p_runs if (v := fnum(r.get("gen_tokens")))), default=None),
        "reply_counted": reply_counted(p_runs),
        "ttft_clock": clock,
        "reply_converted": any(r.get(prompt_clock.ENGINE_REPLY) for r in p_runs),
        "has_reply_rate": any(r.get("reply_tps") for r in p_runs),
        "reply_bounds": _reply_bounds(p_launched),
        "first_token_clock": " and ".join(sorted({
            "the test app" if prompt_clock.as_the_test_app(r) else
            re.match(r"litert-lm|onnxruntime-genai|[^-]+", r["runtime"])[0] + "'s own program"
            for r in (timed or p_runs) if not timed or prompt_clock.clock_of(r) == clock})),
        "cpu_start_drops": [min(starts), max(starts)] if starts and None not in starts else None,
        "launch_records": {m: _launch_records(p_launched, m, clock) for m in SPEEDS},
        "records": sorted({(p.get("source") or "", p.get("source_record") or "") for r in p_launched for p in r.get(COUNTED_PASSES) or [r]}),
        # A run that had to guess can be held out of the speeds and still say that its helper made no guesses.
        "helper_rejected": [(r.get("source"), r.get("source_record")) for r in run_ended if "drafter-did-not-run" in run_flags.ended(r)],
        "helper_passes": [(p.get("source") or "", p.get("source_record") or "", fnum(p.get("gen_tokens")))
                          for r in p_launched if fnum(r.get("decode_tps")) for p in r.get(COUNTED_PASSES) or [r]
                          if fnum(p.get("decode_tps"))]
                         if sess and (drafter_of(sess[0]["runtime"]) or sess[0]["task"] in TEXT_KINDS) else [],
        "lab_phone": any(map(on_lab_phone, p_runs)),
        "from_a_lab": any(map(from_a_lab, p_runs)),
        # how the bench started them on a phone's cores (build_summary.cpu_setup_of); .get: summaries built before 2026-12-23
        "cpu_masks": sorted({r.get("cpu_mask") or "" for r in p_runs}),
        "cpu_threads": sorted({r.get("cpu_threads") or "" for r in p_runs}),
        "empty_context": any(r.get("platform") in ("android", "windows") and r["runtime"].startswith("llama.cpp")
                             and (r.get("task") or "").startswith(PROTOCOL_TASK_PREFIX)
                             and not re.search(r"\+llama-(bench-d|server)", r.get("harness_stamp") or "") for r in p_runs),
        "task": next(iter(tasks)) if len(tasks) == 1 else "",
        "contexts": sorted({r.get("context_tokens") or "" for r in p_runs}),
        "before_repair": next((x["name"] for x in _repairs(REPAIRS_TSV) if x["name"] in older), ""),
        "older_way": any(map(_older_way, p_runs)),
        "mlx_words": next((w for r in p_runs if (w := _mlx_words(r))), ""),     # one way a session (latest_session)
        "names_its_state": any(r.get("pass_state") for r in p_runs),
        "wordings": sorted({r.get("prompt_version") or "" for r in p_runs}),
        "model_id": sess[0]["model_id"] if sess else "",
        **{key: max((v for r in p_runs if (v := fnum(r.get(key)))), default=None) for key in ("model_bytes", "model_disk_mb")},
        # two files behind one number: found in no list
        "model_sha256": " / ".join(sorted({r.get("model_sha256") or "" for r in p_runs} - {""})),
        # the one content the counted runs name, for artifact_entry; nothing where one of them names none, or another
        "content": (lambda one: {"sha256": one[0][0], "file_bytes": one[0][1]} if len(one) == 1 else {})(
            sorted({(r.get("model_sha256") or "", int(fnum(r.get("model_bytes")) or 0)) for r in p_runs})),
        "warm": wmed, "warm_n": len(warm), "spread": spread,
        "cold_median": cmed, "cold_n": len(cold), "cold_spread": cspread,
        "warm_state": states["False"], "cold_state": states["True"],
        # what the replies behind the two say of them: why they are in no order, and an end before the token budget
        **{f"{side}_{what}": words([r for r in meas if r["cold_run"] == flag and fnum(r["decode_tps"])])
           for side, flag in (("warm", "False"), ("cold", "True"))
           for what, words in (("told", run_flags.told_words), ("noted", _noted), ("stopped", run_flags.stopped_words),
                                 ("programs", gpu_programs_words))},
        # and of the program behind the one that the row headlines (OUR_BUILDS_TSV)
        **{f"{side}_build": _our_build(p_runs[0].get("platform"), (p_runs[0]["runtime"], {"model_id": p_runs[0]["model_id"], "programs": programs}))[1] if value and (p_regime or ("warm" if wmed else "cold")) == side else ""
           for side, value in (("warm", wmed), ("cold", cmed))},
        # [lowest, highest, count] of the runs behind each number an order is read from, None without a run
        "ranges": {"decode_tps": reply_ends, "ttft_ms": ttft_ends, "prefill_tps": ordered["runs"]},
        # and behind each number that a table shows: an order reads a prompt speed by another clock than the engine's own (prompt_speed)
        "shown_ranges": {"decode_tps": reply_ends, "ttft_ms": ttft_ends, "prefill_tps": prompt_shown},
        "cold_prefill": statistics.median(cold_prefill) if cold_prefill else None,
        "cold_ttft": statistics.median(cold_ttft) if cold_ttft else None,
        # the wall clock from the start of the program to the first word of the first pass, loading inside
        "first_word": statistics.median(first_word) if first_word else None,
        "campaign": sess[0]["campaign"] if sess else "",
        # the row's other full sets of runs, where the caller gave them, and what became of them (read_from)
        "other_sets": others, "set_rows": {},
        # what the details say of a newer set of runs that does not give the number
        "newer_set": "" if later or first else newer_set(rows, every_pass, include_cpu_capped),
        # the engine's reply speed as a multiple of the one by the wall clock, the middle one of the runs that have both; None: none has
        "reply_clocks": statistics.median(n) if (n := [v / w for r in p_runs if (v := fnum(r["decode_tps"])) and (w := fnum(r.get("decode_tps_wall")))]) else None,
        "builds": len({(r["engine_version"], r.get("engine_artifact")) for r in p_runs}),
        "programs": programs,
        "artifact": next((r["engine_artifact"] for r in sess if r.get("engine_artifact")), ""),
        "systems": sorted({r.get("os_version") or "" for r in p_runs}),
        "stamps": sorted({r.get("harness_stamp") or "" for r in p_runs}),
        "thermal_initial": sorted({r.get("thermal_initial") or "" for r in meas}),
        "prefill": prompt,
        # of the same runs as prefill, as "spread" is of the warm decode
        "prefill_spread": ((max(prefill) - min(prefill)) / prompt * 100) if len(prefill) > 1 else 0.0,
        "prefill_apart": prompt_apart(prompt_shown[:2], widths.width(p_runs[0].get("platform") or "", p_runs[0]["runtime"],
                                                                     "prefill_tps", next(iter(tasks)) if len(tasks) == 1 else "", p_runs[0].get("device", "")))
                         if prompt_shown and prompt_shown[2] > 1 else "",
        # what an order is read from (prompt_speed), how far it may truly be another, and what a reader is told about it
        "shared_first_token_tokens": shared_tokens,
        "prefill_printed": printed, "first_step": first_step,       # ... and how the first step in it is known
        "prefill_ordered": ordered["value"], "prompt_ends": ordered["ends"], "prompt_words": ordered["words"],
        "prefill_open": prefill_open, "average_step": average_step,
        "ttft": ttft_number,
        # the same for a time to the first token that no clock timed: its longest and its shortest (prompt_clock.first_token)
        "ttft_ends": first_token["ends"], "ttft_words": first_token["words"], "ttft_open": ttft_open,
        "ttft_left_out": f"{'; '.join(sorted(set(late)))}; {len(late)} of {len(p_runs)} runs" if late else "",
        "ttft_about": ttft_about(p_runs),
        "ttft_estimate": prompt_clock.estimate_words(timed_launches),     # that nobody timed it, and between which ends it lies
        # the regime prefill and ttft were read in ("cold" / "warm"; "" = all runs, see above)
        "prefill_regime": p_regime,
        # of those runs, the ones whose prompt clock stopped early: their prompt rate is left out, their decode rate is
        # a few percent too low
        "prompt_clock_early_n": sum(clock_early),
        "second_pass_due": second_pass_due,
        "names_pass": any(r.get("counted_pass") or r.get("launch_pass") == "2-4" for r in sess),     # the form of 2026-12-23
        # {metric: %} by which a later pass was still faster than the counted ones; {} = steady, or no later pass was made
        "rising": rising,
        # of the pool's runs, the ones whose reply fell (run_flags reply-fell-<percent>): they count, _blocked reads no order
        "reply_fell_n": sum(any(f.startswith("reply-fell-") for f in run_flags.row_flags(r)) for r in meas),
        # A request already included at the slow end of the prompt estimate (build_summary.request_beyond).
        "request_timed": bool(p_runs) and all(r["runtime"].startswith("llama.cpp") and fnum(r.get("first_step_max_ms")) for r in p_runs),
        "fall": {m: _fall(p_launched, m) for m in SPEEDS},
        "wall_reply": prompt_clock.middle(wall)[0] if (wall := _by_launch(p_launched, "decode_tps", lambda r: fnum(r.get("decode_tps_wall")))) else None,
        # The older check on a single sharp drop still asks for the last and the best pass.
        "slowed": {m: found for m in SPEEDS if (found := slowed_down([r for r in every_pass if not run_flags.ended(r)], p_launched, m, FIRST_TOKEN_APART))},
        "mem": statistics.median(mem) if mem else None, "mem_n": len(mem),
        # how the memory of the counted runs is read, and in which state of the GPU's programs ("mixed" = more than one): memory_number
        "mem_way": MIDDLE if mem else "", "mem_state": states.pop() if len(states := {r.get("mem_state") or "" for r in p_runs}) == 1 else "mixed" if states else "",
        "mem_left_out": mem_left_out,
        # the passes of an ExecuTorch launch on the Mac hold one reading, so a launch with more counted passes would weigh more
        "mem_peak": statistics.median(since_start if since_start and not mem and all(several_passes(r) for r in p_runs) else mem_peak) if mem_peak else None,
        "mem_peak_n": len(mem_peak), "mem_peak_left_out": mem_peak_left_out,
        "mem_peak_since_start": statistics.median(since_start) if since_start else None,
        "mem_apart": mem_apart,  # why this memory is compared with nothing (a word of MEM_APART), or ""
        "quant": (" / ".join(quants) or "unrecorded") + ("†" if qcorr else ""),
        "engine": " / ".join(engines) or "pre-stamp",
        "date": date, "n": len(meas),
        # the session's model file when it ran one file (bench_common.artifact_entry's dated entries)
        "model_file": files[0] if len(files) == 1 else "",
        # runs that ended badly, kept out of the pool, and the flags that say so
        "run_ended_n": len(run_ended),
        "run_ended_flags": ", ".join(sorted({f for r in run_ended for f in run_flags.ended(r)})),
        # runs the text check kept out of the pool, the flags they raised, and
        # how many of the would-be pool were checked at all (0 = no text check)
        "text_fail_n": len(text_fail),
        "text_fail_flags": ", ".join(sorted({run_flags.said(f) for r in text_fail for f in text_fail_flags(r) if f})),
        "text_checked_n": text_checked,
        # runs the CPU cap kept out of the pool (a fall past CPU_CAP_MAX_DROP_PCT), the
        # pool's counted capped runs with the largest fall among them (None: none, or no fall
        # recorded), and the runs past the
        # text check whose caps were read, capped or not (0 = not read: no cpu-cap-rule
        # verdict)
        "cache_built_n": sum(r.get("first_ever") == "True" for r in sess),
        "cpu_capped_n": len(cpu_capped),
        "cpu_capped_counted_n": len(capped_counted),
        "cpu_capped_counted_max_drop": max((v for v in counted_drops if v is not None), default=None),
        "cpu_capped_counted_start_drop": max(counted_start_drops) if starts_complete else None,
        "cpu_capped_counted_static": starts_complete and counted_start_drops == counted_drops,
        "cpu_read_n": cpu_read,
        # what the pool's llama-bench rates are when none is a repetition that counts ("" = they are, or no
        # llama-bench row), and the runs left out beside counted ones (same-pass-rule, summary bench_pass)
        "bench_other": "" if "" in bench_other else ", ".join(bench_other),
        "bench_left_out_n": len(bench_left_out),
        # runs their device lines kept out of the pool (backend-not-registered)
        "backend_off_n": len(backend_off),
    }
    if read == LOAD_READ and cores >= (quiet := cores_beside("mac", "CPU", read)):
        def prompt_value(r):
            speed = prompt_speed(r)
            return speed and (speed.value or speed.engines)

        one = p_runs[0]["runtime"], result
        numbers = {"decode_tps": lambda r: fnum(r["decode_tps"]), "prefill_tps": prompt_value, "ttft_ms": first_text}
        result["pass_limits"] = {m: _pass_limits(one, p_launched, m, value, quiet) for m, value in numbers.items()}
    return result


def long_answers(rows):
    """{tokens: [the summary rows of the replies to a real text of that length]}, for long_answer."""
    out = {}
    for r in rows:
        if m := re.match(rf"{LONG_CONTEXT_TASK_PREFIX}(\d+)-gen256$", r["task"] or ""):
            out.setdefault(int(m[1]), []).append(r)
    return out


def long_answer(rows, answers):
    """long_context_answer for the runs of one number, None where they are no benchmark at a long input. The leaderboard, `bench page`
    and `bench compare` ask this and put its "open" into the arm_row result. answers: long_answers of everything that the place has read."""
    m = re.match(r"native-benchmark-(\d+)x\d+$", rows[0]["task"] or "") if rows else None
    if not m or int(m[1]) < LONG_CONTEXT_TOKENS:
        return None
    # (N-1)K tokens in: the text has as many, or fills the N K of the same context
    return long_context_answer(rows, answers.get(int(m[1]), []) + answers.get(int(m[1]) + 1024, []))


def long_context_answer(speed_rows, answer_rows):
    """What is open about the answer behind a speed at a long input (long-context-rule), nothing about who is faster.
    `speed_rows`: the summary rows of one native-benchmark cell; `answer_rows`: rows of a long-context text task at that
    length. An answer speaks for a speed of the same device, arm, model file, engine version and context only.
    -> {"shown": False when the answer failed (the speed is not shown), "failed": the flags of its text check then, "answer": what a
    reader sees, "open": {} after a sound answer, else {metric: {"times": None, "words": [...]}}: the speed may be held against
    nothing}. "open" has the form in which the one function that orders reads an open question (same-state-rule: the key "open"
    of an arm_row result)."""
    if not speed_rows:
        return {"shown": False, "failed": [], "answer": "not measured", "open": {}}
    r = latest_session(speed_rows)[0][-1]
    same = [a for a in answer_rows
            if all((a.get(k) or "") == (r.get(k) or "") for k in ("platform", "device", "runtime", "model_id"))]
    fixed = re.match(r"native-benchmark-(\d+)x(\d+)$", r["task"])
    context = r.get("context_tokens") or ""
    if fixed and r["runtime"].startswith("llama.cpp") and context in ("", str(int(fixed[1]) + int(fixed[2]))):
        # llama-bench sizes its own context to the test; the other runtimes of the row have (N-1)K + 1K
        context = str(int(fixed[1]) + 1024)
    flags, shown, words = [], True, "no answer at this length"
    for key, want, other in (("model_file", r.get("model_file") or "", "another model file"),
                             ("context_tokens", context, "a context of {} tokens"),
                             ("engine_version", r.get("engine_version") or "", "another version ({})")):
        left = [a for a in same if (a.get(key) or "") == want]
        if key == "model_file" and r.get("model_sha256"):
            left = [a for a in left if not a.get("model_sha256") or a["model_sha256"] == r["model_sha256"]]
        if same and not left:
            words = "the only answer is from " + other.format(", ".join(sorted({a.get(key) or "?" for a in same})))
        same = left
    if same:
        # of a row that was made again the check reads the replies of the second try: the first try's, unread, ask for nothing then
        read = {(a.get("source") or "") + ".attempt1" for a in same if a.get("text_check")}
        same = [a for a in same if a.get("text_check") or (a.get("source") or "") not in read]
        # every run's text counts here, the first ever too: it says what was answered, not how fast
        same = latest_session([dict(a, first_ever="") for a in same])[0]
        verdicts = [a.get("text_check") or "" for a in same]
        failed = [v for v in verdicts if v.startswith("FAIL")]
        if failed:
            flags = sorted({f for v in failed for f in v[len("FAIL:"):].split(",") if f})
            shown, words = False, f"answer failed: {', '.join(map(run_flags.said, flags))} ({len(failed)} of {len(verdicts)} runs)"
        elif ended := sorted({f for a in same for f in run_ended_flags(a)}):     # run-ended-rule, or on another device
            words = f"its answer run ended badly: {', '.join(ended)}"
        elif told := run_flags.told_words(same):
            words = f"its answer: {told}"
        elif all(verdicts):
            return {"shown": True, "failed": [], "answer": "answer passed" + note_beside(run_flags.noted_words(same)), "open": {}}
        else:
            words = "its answer was not checked"
    return {"shown": shown, "failed": flags, "answer": words,
            "open": {metric: {"times": None, "words": [words]} for metric in ("decode_tps", "prefill_tps", "ttft_ms")}}


def quality_lookup(quality_rows):
    out = {}
    for r in quality_rows:
        if r.get("model_id") and r.get("runtime"):
            key = (r["model_id"], r["runtime"])
            out.setdefault(key, []).append(r)
    return out


def structural_exclusions():
    """exclude= cells from matrices/*.cells, grouped by platform."""
    out = {}
    for path in sorted(glob.glob(os.path.join(ROOT, "matrices", "*.cells"))):
        for raw in open(path):
            line = raw.split("#", 1)[0].strip()
            if not line:
                continue
            parts = line.split()
            if len(parts) < 4 or parts[3] in TEXT_KINDS:
                continue
            reason = next((p.split("=", 1)[1] for p in parts[4:]
                           if p.startswith("exclude=")), None)
            if reason:
                runtime = parts[1]
                if runtime == "litert-lm":
                    if "ynnpack=0" in parts[4:]:
                        runtime = "litert-lm-cpu-xnnpack"
                    elif "ynnpack=1" in parts[4:]:
                        runtime = "litert-lm-cpu-ynnpack"
                out.setdefault(parts[0], set()).add(
                    (runtime, parts[2], parts[3], reason))
    return out


def run_values(rows, regime):
    """{decode_tps, prefill_tps, mem_peak_mb: [the number of every run that counts]} behind arm_row's medians for these rows, the
    speeds of `regime`. arm_row is given each run alone, of a launch of several passes the row that stands for it (launch_rows), so no
    second selection is written here."""
    out = {"decode_tps": [], "prefill_tps": [], "mem_peak_mb": []}
    for r in launch_rows(without_short_launches(program_rows(rows))):
        a = arm_row([r])
        if r["cold_run"] == ("False" if regime == "warm" else "True"):
            out["decode_tps"].append(a["warm" if regime == "warm" else "cold_median"])
            out["prefill_tps"].append(a["prefill"])
        out["mem_peak_mb"].append(a["mem_peak"])
    return {metric: [v for v in values if v] for metric, values in out.items()}


def beside_label(r, plat, beside):
    """The line a record goes to: "<runtime> <tag>" when a beside= cell claims its release on the record's device,
    else its runtime. beside = (claims, device keys) from beside_tags()."""
    from validate_cells import is_release
    if plat == "ios":
        import beside_failures
        tag = beside_failures.beside_of(r)
        if tag and tag == r.get("engine_version"):
            return f"{r['runtime']} {tag}"
    claims, keys_of = beside
    keys = keys_of.get(r["device"], ())
    # the same rule as the dashboard (render_dashboard.exclusion): a beside line excluded on this device claims nothing
    on = [t for t, eo in claims.get((plat, r["runtime"], r["model_id"]), ())
          if is_release(r.get("engine_version"), t) and not any(k in eo for k in keys)]
    return f"{r['runtime']} {on[0]}" if on else r["runtime"]


def beside_tags():
    """The releases beside= cells claim, per (platform, arm, model id), for this page's headline task only, each with
    its exclude-on= map; and the schedule's device keys per device identifier. Their records form their own line
    "<arm> <tag>", so a newer release never takes the pinned line's place. The arms come from render_dashboard.arm_of
    and the exclusion rule is the dashboard's, so both surfaces claim the same records."""
    # here, not at the top: render_dashboard imports this module
    from render_dashboard import arm_of, device_keys, load_schedule, DEFAULT_SCHEDULE
    from validate_cells import parse_exclude_on, parse_line
    out = {}
    for path in sorted(glob.glob(os.path.join(ROOT, "matrices", "*.cells"))):
        for raw in open(path):
            line = raw.split("#", 1)[0].strip()
            if "beside=" not in line:
                continue  # only beside lines are parsed: a malformed other line never stops this page
            try:
                plat, rt, mid, task, opts = parse_line(line)
                eo = parse_exclude_on(opts["exclude-on"]) if opts.get("exclude-on") else {}
            except ValueError:
                continue
            if (not opts.get("beside") or task != HEADLINE_TASK or opts.get("manual") == "1"
                    or opts.get("exclude")):
                continue
            out.setdefault((plat, arm_of(plat, rt, opts), mid), []).append((opts["beside"], eo))
    if not out:
        return out, {}
    try:
        keys_of = device_keys(load_schedule(os.path.join(ROOT, DEFAULT_SCHEDULE)))
    except (OSError, ValueError):
        keys_of = {}
    return out, keys_of


# beside a number of launches that only the line of CPU_CAP_MAX_DROP_PCT holds out (cell_row)
CEILING_NOTE = f"the clock's ceiling fell by more than {CPU_CAP_MAX_DROP_PCT:g} % during these launches"


def ceiling_note(a):
    """What stands beside a number of launches that only the clock's line holds out: a lab's phone held its ceiling down from the start."""
    if a["lab_phone"] and a["cpu_start_drops"] and a["cpu_start_drops"][0] > CPU_CAP_MAX_DROP_PCT:
        high, low = (f"{100 - drop:.0f}" for drop in a["cpu_start_drops"])
        return f"the lab's phone started with its big cores' clock ceiling at {low if low == high else f'{low} to {high}'} % of the maximum"
    return CEILING_NOTE


# beside a number of launches that all built the engine's file cache, or were the first after an install (cell_row)
CACHE_NOTE = "each of these launches also built the engine's file cache"


def cache_words(plat, arm):
    """The same beside a number in a history (history_row), by what the launches of this engine build there."""
    return ("every launch compiled its GPU programs first" if plat == "android" and place(plat, arm) == "GPU" else
            "every launch prepared the model's weights first" if _weight_cache(arm) else "every launch built the engine's file cache first")


def login_note(a):
    """What stands beside a number when somebody logged into the PC during a launch of it, "" = nobody did. The launch counts, and the order stays: a login
    starts programs of its own for some seconds, and how much ran beside the launch decides like any other work (held_back)."""
    n, of = a.get("login_launches") or (0, 0)
    which = "this launch" if of == 1 else "each of these launches" if n == of else f"{n} of these {of} launches"
    return f"somebody logged into the PC during {which}" if n else ""


def _prepared_cpu_weights(row):
    return cpu_weights.excluded(row)


def _allow_cache_builds(rows):
    # A fallback for other programs never admits a CPU package launch that lacked a load.
    return [r if _prepared_cpu_weights(r) else dict(r, first_ever="") for r in rows]


def cell_row(rows, include_cpu_capped=False):
    """arm_row for the cell of a table, which has a number wherever launches of it exist. Where none of them counts, it is the middle of those
    that only the line of CPU_CAP_MAX_DROP_PCT holds out (a["ceiling_fell"] = the words, ceiling_note), and where there is none of them either, of those
    that built the engine's file cache (a["cache_launches"], CACHE_NOTE), but not where another launch failed: the cell says that instead.
    The note stands beside the number, and it has no order; LiteRT-LM's memory says it too (CACHE_BUILT). arm_row itself keeps both out: readers that take the launches one by one ask it
    which of them count."""
    a = arm_row(rows, include_cpu_capped)
    if _headline(rows[0], a) is not None:
        return a
    unmarked = _allow_cache_builds(rows)
    for these, capped, why in ((rows, True, {"ceiling_fell": True}), (unmarked, include_cpu_capped, {"cache_launches": True}),
                               (unmarked, True, {"cache_launches": True, "ceiling_fell": True})):
        if these is unmarked and would_pool(a) > a["cpu_capped_n"]:
            break
        b = arm_row(these, capped)
        if _headline(rows[0], b) is not None:
            built = ("cache_launches" in why and _weight_cache(rows[0].get("runtime") or "") and (b["mem"] or b["mem_peak"])
                     and not b["mem_apart"])
            return {**b, **why, **({"mem_apart": CACHE_BUILT} if built else {}), **({"ceiling_fell": ceiling_note(b)} if "ceiling_fell" in why else {})}
    return a


def history_row(rows, include_cpu_capped=False, later=False):
    """arm_row for the point of a history, one set of runs: it has a number wherever launches of it exist. Where none counts because every one built the engine's caches, it is the middle
    of those, with a["cache_launches"] and the words of cache_words. Such a number is held against no other (regression_watch.compares, _blocked). arm_row leaves it out."""
    a = arm_row(rows, include_cpu_capped, later)

    def shown(x):
        return x["warm"] if later else _headline(rows[0], x)
    if shown(a) is not None or would_pool(a) > a["cpu_capped_n"]:       # a number, or a launch that failed: the point says that instead
        return a
    b = arm_row(_allow_cache_builds(rows), include_cpu_capped, later)
    if shown(b) is None:
        return a
    built = _weight_cache(rows[0].get("runtime") or "") and (b["mem"] or b["mem_peak"]) and not b["mem_apart"]
    return {**b, "cache_launches": True, **({"mem_apart": CACHE_BUILT} if built else {})}


def _headline(r, a):
    """The reply speed that a row shows, None = none. r: one of its runs."""
    return a["warm" if _reads_warm(r.get("platform") or "", r.get("task") or "", a) else "cold_median"]


def has_number(rows, include_cpu_capped=False):
    """Does a table show a number for these runs of one cell, a reply speed or a prompt speed alone?"""
    a = cell_row(rows, include_cpu_capped)
    return _headline(rows[0], a) is not None or a["prefill"] is not None


def why_not_counted(r, include_cpu_capped=False):
    """Why the summary row r pools into no number, in words, or "" when it pools: arm_row, asked for this run alone."""
    a = arm_row([r], include_cpu_capped=include_cpu_capped)
    if a["n"]:
        return ""
    if a.get("run_ended_n"):
        return f"it did not end as it should ({a['run_ended_flags']})"
    if a["text_fail_n"]:
        return f"its text check failed ({a['text_fail_flags']})" if a["text_fail_flags"] else "its text check failed"
    if a["cpu_capped_n"]:
        return "the CPU's clock limit was too low"
    if a["backend_off_n"]:
        return "it ran on another device than asked for"
    return "it was the first run after an install"


# repeated runs that lie further apart than this say nothing about a difference between two sets
REPEATS_APART_PCT = 15.0


def runs_apart(plat, arm, a, metric="decode_tps"):
    """(lowest, highest) of the launches behind a number that is shown, or of the passes of its one launch, where they lie further apart than the numbers of
    one file do at this place in this task from launch to launch (widths.width); a first token by more than FIRST_TOKEN_APART besides. () = they do not.
    Every table and page that says so of a number asks here."""
    low, high, n = a["shown_ranges"].get(metric) or (0, 0, 0)
    width = widths.width(plat, arm, metric, a["task"], a.get("device", ""))
    far = width is not None and n > 1 and low > 0 and high - low > low * width / 100 and (metric != "ttft_ms" or high - low > FIRST_TOKEN_APART)
    return (low, high) if far else ()


def apart_mark(plat, arm, a, metric="decode_tps"):
    """The mark of such a number in a table, " ⚠ runs 21.4 to 53.0"; "" = none."""
    return " ⚠ runs " + " to ".join(f"{v:,.0f}" if v >= 100 else f"{v:.1f}" if v >= 10 else f"{v:.2f}" for v in ends) if (ends := runs_apart(plat, arm, a, metric)) else ""


def agreement(other, own, low, high, within=SPREAD_FLAG, max_spread=REPEATS_APART_PCT):
    """Whether two measurements of one number say the same: "agree" when `own` lies within `within` percent of `other`,
    "close" when it does not but `other` lies between low and high, the lowest and the highest of the repeated runs of `own`,
    which lie at most `max_spread` percent apart, else "differ"."""
    if abs(own / other - 1) * 100 <= within + 1e-9:
        return "agree"
    return "close" if low <= other <= high and (high - low) / own * 100 <= max_spread else "differ"


def ceilings_alike(a, b, same_job=False):
    """May two numbers of a phone's CPU stand side by side, by the clock ceilings they started under? a, b: how far below its
    maximum the ceiling stood at the starts of the launches, [least, most] in percent, or None when it was not recorded. A
    number read under a lowered ceiling goes with one of the same job on a lab phone, or with one whose ceiling is known and
    stands within HELD_WITHIN of its own. How far a ceiling falls during a launch is the engine's own work and no condition.
    None = not known."""
    if a is None or b is None:
        return None
    least, most = min(a[0], b[0]), max(a[1], b[1])
    return most <= START_DROP or same_job or most - least <= HELD_WITHIN


def fmt(v, unit=""):
    if v is None:
        return "—"
    return f"{v:.1f}{unit}"


def mlx_words(arms):
    """What a table says of MLX, which has two packages: [] where it has no row of either."""
    both = {"mlx-swift", "mlx-lm"} & {arm.split(" ")[0] for arm in arms}
    if len(both) > 1:
        return ["`mlx-swift` is MLX's Swift package, `mlx-lm` its Python package: two forms of one runtime. The comparison reads the faster of the two for the models that "
                "[methodology/second-forms.tsv](methodology/second-forms.tsv) names, else the Swift package; the other row says so and is in no order.", ""]
    return ["`mlx-swift` is MLX's Swift package. The tables below show no measurements from its Python package (mlx-lm).", ""] if both == {"mlx-swift"} else []


def _with_file_note(plat, arm, a, warm_txt, cold_txt):
    """The two reply speeds of a row of LEADERBOARD.md, the one that the table compares with the words about its model file (file_note)."""
    words = note_beside(file_note(plat, arm, a))
    if a["warm"] and (plat != "android" or not a["cold_median"]):
        return warm_txt + words, cold_txt
    return warm_txt, cold_txt + (words if a["cold_median"] else "")


# At the head of LEADERBOARD.md and DASHBOARD.md
HELPER_OFF = ("Speculative decoding, where a small helper model guesses the next tokens and the large model checks them, "
              "is off except in the “With and without a helper model” table. "
              "That holds also for a model file that brings such a helper, as some Gemma 4 files for LiteRT-LM do (MTP).")


def drafter_reports(a):
    return _guesses(_record_conditions(a))


def _guesses(conditions):
    return [d for c in conditions if isinstance(d := c.get("drafter"), dict)
            and d.get("guessedTokens") and not helper_gave_up(d)]


def drafter_names(reports):
    names = set()
    for d in reports:
        if d.get("where") == "inside":
            names.add(HELPER_INSIDE)
        elif d.get("repo") or d.get("file"):
            names.add("/".join(filter(None, (d.get("repo"), d.get("file")))))
    return ", ".join(sorted(names))


def drafter_file(model, file):
    """A cache snapshot names the repository by its revision."""
    return file if public_files.named_file(os.path.basename(file).lower()) else model


HELPER_INSIDE = "helper inside"


def drafter_artifact(model, file, helper, mark=""):
    """The model file and its helper, each between marks: a file of its own, or a part of the model file."""
    name = f"{mark}{drafter_file(model, file)}{mark}"
    if helper == HELPER_INSIDE:
        return f"{name}, {helper}"
    return f"{name} + {mark}{helper}{mark}" if helper else name


HELPER_COLUMNS = ("device", "model", "question", "program", "without tok/s", "with tok/s", "with ÷ without",
                  "guesses accepted", "tokens a round", "tokens written (without / with)", "same text",
                  "first token (ms) (without / with)", "peak memory (MiB) (without / with)", "file (+ helper)", "day")
HELPER = ("A small helper model guesses the next tokens and the main model checks them. Both runs take the likeliest token each time. "
          "The replies can still differ, and how much the helper does depends on the question.")
HELPER_TEXT_NOTE = 'A “no” in “same text” means that the two speeds are for different replies.'
HELPER_MEMORY = ("On a Mac the peak memory is the process’s phys_footprint in MiB, from the prompt to the end of the reply. MLX and mlx-vlm keep the "
                 "weights in memory of their own, so the weights are in their numbers. LiteRT-LM and llama.cpp give the GPU the weights in a "
                 "mapped file, so they are not in theirs.")
HELPER_UNTIMED, HELPER_HELD = "first token not timed", "first text held back"
HELPER_LEFT_OUT = "What this table leaves out, and why"
HELPER_AVAILABILITY = "Which models have a helper model"
HELPER_AVAILABILITY_COLUMNS = ("model", *drafters.HELPER_PROGRAMS.values())


def helper_settings(programs, litert_modes=()):
    """What the programs of a table were told in the runs with a helper. The numbers that a helper's page asks for stand in models/drafters.json."""
    table = drafters.load_table()

    def limits(program, key, words):
        asked = collections.defaultdict(set)
        for mid, _, repo, _, entry in drafters.registrations({program: table.get(program, {})}):
            if entry.get(key):
                named = drafters.tracked_models().get(entry.get("model") or mid)
                name = (named["name"] if named else logical_model(repo)).split(" (")[0]
                if "/" in name:
                    name = name.split("/")[-1].removesuffix("-GGUF").replace("-", " ")
                asked[entry[key], entry.get("where") == "inside"].add(name)
        def count(size):
            if key == "blockSize":
                return f"{size - 1} {'guess' if size == 2 else 'guesses'} with --draft-block-size {size}"
            return str(size)

        sizes = "; ".join(f"{count(size)} for {', '.join(sorted(models))}" + (" with the helper in the model file" if inside else "")
                          for (size, inside), models in sorted(asked.items()))
        return f", {words} ({sizes})." if sizes else "."

    litert = "on, as its guide recommends for every task on a GPU"
    if "adaptive" in litert_modes:
        litert = "on or adaptive, as shown beside each speed" if "on" in litert_modes else "set to adaptive"
    lines = {"litert-lm": f"LiteRT-LM has speculative decoding {litert}.",
             "mlx-swift": "MLX makes as many guesses a round as the helper was made for.",
             "mlx-vlm": "mlx-vlm sets the number of guesses a round itself"
                        + limits("mlx-vlm", "blockSize", "up to what the helper’s page asks for"),
             "llama.cpp": "llama.cpp makes at most 3 guesses a round by default"
                          + limits("llama.cpp", "draftMax", "or as many as the helper’s page asks for with --spec-draft-n-max")}
    start = "Settings vary by row." if len(litert_modes) > 1 else "All questions ran with the same settings."
    return " ".join([start, *(line for program, line in lines.items() if program in programs)])


def helper_program(arm):
    name = engine_of(arm)
    return "litert-lm" if name == "litert-lm-python" else name


def helper_mode(arm, mode):
    if helper_program(arm) == "litert-lm":
        return {"on": "with a helper model, set to on", "adaptive": ADAPTIVE_WORDS}.get(mode)


def card_notes(models):
    if not any(task == JAPANESE_TASK for task, _ in models):
        return
    cards = drafters.load_languages()
    names = collections.defaultdict(set)
    for _, mid in models:
        if mid in cards:
            names[cards[mid]].add(drafters.tracked_models()[mid]["name"])
    for kind, one, more in (("no", "lists languages but not Japanese", "list languages but not Japanese"),
                            ("no list", "does not name the languages it writes", "do not name the languages they write")):
        if group := sorted(names[kind]):
            yield f"The model card for {group[0]} {one}." if len(group) == 1 else f"The model cards for {_and(group)} {more}."


def helper_notes(programs, mac_server=False, models=(), litert_modes=()):
    prompt_file = "prompts/text-kinds.md"
    prompt_notes = Path(ROOT, prompt_file).read_text(encoding="utf-8").splitlines()
    fixed = next(line for line in prompt_notes if line.startswith("The words of the four questions were fixed on "))
    return [
        HELPER_TEXT_NOTE,
        *card_notes(models),
        HELPER_MEMORY,
        helper_settings(programs, litert_modes),
        *(["On a Mac these llama.cpp pairs run in llama-server, outside the app. Its first token is its own time until the token is "
           "picked. For the other programs it is the time until the first text arrives."] if mac_server else []),
        "“Without” is the same model file with the helper switched off or its separate file left out.",
        *(["LiteRT-LM itself reports the speed with the helper. It counts the first step too, which moves the number by about 1 % at most."] if "litert-lm" in programs else []),
        *([] if "llama.cpp" in programs else ["llama.cpp can use a helper model too. It has not been measured with one here yet."]),
        f"{fixed.rstrip('.')} ({prompt_file}).",
    ]


def helper_left_out():
    """The questions and the tools that the table leaves out, each with its reason."""
    lines = Path(ROOT, "prompts/text-kinds.md").read_text(encoding="utf-8").splitlines()
    lines = itertools.takewhile(lambda line: not line.startswith("## "), lines[lines.index("## Questions that are left out") + 1:])
    return [*(line.removeprefix("- ") for line in lines if line.startswith("- ")),
            *(f"{tool}: {reason}." for _, (tool, _, _, reason) in
              drafters.tsv_rows(drafters.OMITTED_FILE, ("tool", "day", "source", "reason")))]


def helper_clock_note(a):
    if a["ttft_estimate"] or any("estimate" in word for word in a["ttft_words"]):
        return " (estimate)"
    if a["ttft_left_out"].startswith(HELPER_HELD):
        return f" ({HELPER_HELD})"
    if a["ttft_left_out"] or a["ttft_words"] or (a["ttft"] is None and a["n"]):
        return f" ({HELPER_UNTIMED})"
    return ""


def no_helper_guesses(conditions):
    """A record explicitly says the enabled helper made no guesses."""
    return any(isinstance(d := c.get("drafter"), dict) and (d.get("guessedTokens") == 0 or helper_gave_up(d))
               for c in conditions)


def drafter_numbers(without, with_helper, speeds, first_tokens, peaks, on_rows):
    """The columns shared by the two pages, read from the passes behind the printed speeds."""
    counts, texts, revisions, conditions = [], [], set(), []
    missing = False
    for side in (without, with_helper):
        passes = side["helper_passes"] if side else ()
        tokens = [n for _, _, n in passes if n is not None]
        counts.append(f"{statistics.median(tokens):g}" if tokens else "—")
        records = [(source, (_raw_file(source) or {}).get(key) if source else None) for source, key, _ in passes]
        if side is with_helper:
            missing = any(r is None for _, r in records)
            conditions = [r.get("conditions") or {} for _, r in records if r]
        revisions.update(r["modelRevision"] for _, r in records if r and r.get("modelRevision"))
        texts.append([stored_reply.whole_reply(os.path.join(ROOT, source), r) if r else None for source, r in records])
    ratio = "—"
    if all(speeds):
        ratio = (f"{speeds[1] / speeds[0]:.2f}" if without["campaign"] and without["campaign"] == with_helper["campaign"]
                 else "not one session")
        if len(revisions) > 1:
            ratio = "not one revision"
    did = _guesses(conditions)
    guessed = sum(d["guessedTokens"] for d in did)
    per_round = [d["tokensPerRound"] for d in did if d.get("tokensPerRound") is not None]
    stats = f"{100 * sum(d['acceptedTokens'] for d in did) / guessed:.0f} %" if guessed and all(d.get("acceptedTokens") is not None for d in did) else "—"
    if not guessed and with_helper and no_helper_guesses(conditions + _record_conditions(with_helper, "helper_rejected")):
        stats = "none used"
    rounds = f"{statistics.median(per_round):.1f}" if per_round else "—"
    if missing:
        stats = rounds = "—"
    date = max(a["date"] for a in (without, with_helper) if a)
    inside = guessed and on_rows and helper_program(on_rows[0]["runtime"]) == "litert-lm"
    helper = drafter_names(did) or (HELPER_INSIDE if inside else "")
    if on_rows and speeds[1] is None and not helper:
        # A failed run can name the helper even though none of its passes count.
        records = [(r.get("source"), r.get("source_record") or "") for r in on_rows]
        helper = drafter_names(d for c in _record_conditions({"records": records}) if isinstance(d := c.get("drafter"), dict))
    return helper, (ratio, stats, rounds, " / ".join(counts), stored_reply.same_text(*texts),
                    " / ".join(first_tokens), " / ".join(peaks)), date


def drafter_key(r):
    """What two halves of one file must share before their speeds can be compared."""
    return (r["campaign"], r["engine_version"], r.get("model_sha256") or "", r.get("context_tokens") or "",
            r.get("prompt_version") or "", text_prompt(r), program(r))


def drafter_pairs(halves):
    """For each mode choose among whole pairs first. A lone half gets a line of its own."""
    def choose(points, other=None):
        def strength(rows):
            return _grade(rows), is_full_and_counted(rows, on_lab_phone(rows[0])), sum(r.get("first_ever") != "True" for r in rows)

        # Let the weaker half stand for each pair, then fit both replies.
        runs = {key: min(point["rows"], other[key]["rows"], key=strength) if other else point["rows"]
                for key, point in points.items()}
        # A check run of a new release must not displace a whole pair.
        full = {key[0] for key, group in runs.items() if other and _grade(group)}
        rows = [r for key, group in runs.items() if not full or key[0] in full for r in group]
        session, _ = latest_session(rows, on_lab_phone(rows[0]))
        if other:
            keys = dict.fromkeys(map(drafter_key, session))
            session = [r for key in keys for half in (points, other) for r in half[key]["rows"]]
        runs = next(iter(_by_length(_lengths(session)).values()))
        return drafter_key(max(runs, key=lambda r: r["timestamp"]))

    if None in halves:      # an ordinary run of a question only in this table
        yield None, halves[None][None], None
        return
    off = halves.get("off", {})
    paired = False
    for mode in ("on", "adaptive"):
        if enabled := halves.get(mode):
            both = {key: point for key, point in off.items() if key[0] and key[0] not in ("flat", "raw") and key in enabled}
            if both:
                key = choose(both, enabled)
                yield mode, off[key], enabled[key]
                paired = True
            else:
                yield mode, None, enabled[choose(enabled)]
    if off and not paired:
        yield None, off[choose(off)], None


def helper_file(row):
    """The same file with or without the Android runner's repository prefix (history_page.names.file_name)."""
    mid = row["model_id"]
    name = os.path.basename(row.get("model_file") or "")
    prefix = mid.replace("/", "_") + "_"
    return (name.removeprefix(prefix) or name) if name else "/".join(mid.split("/")[2:])


def has_pair(rows):
    """Did one campaign measure a file with and without its helper model?"""
    seen = collections.defaultdict(set)
    for r in rows:
        if (half := drafter_of(r["runtime"])) and r["model_id"] and r["device"] and (key := drafter_key(r))[0] and key[0] not in ("flat", "raw"):
            seen[r.get("platform") or "?", r["device"], plain_arm(r["runtime"]), r["model_id"], helper_file(r), r["task"], key].add(half)
    return any("off" in halves and len(halves) > 1 for halves in seen.values())


def drafter_lines(device_rows, mac_models=None):
    """The rows with drafter= in their list, on every text task: each model with its helper model beside the same row without it, in no
    other table. A ratio stands there only for two halves of one campaign."""
    from render_dashboard import fmt as dashboard_fmt

    cells, models = {}, set()
    for r in device_rows:
        half = drafter_of(r["runtime"])
        if (half or r["task"] in TEXT_KINDS) and r["model_id"] and r["device"]:
            mid, file = r["model_id"], helper_file(r)
            tracked = drafters.tracked_id(mid, file)
            models.add((r["task"], tracked))
            model = drafters.tracked_models()[tracked]["name"] if tracked else logical_model(mid)
            if mac_models is not None and half and r.get("platform") == "mac":
                mac_models.add((model, mid, file))
            key = (r["device"], model, r["task"], plain_arm(r["runtime"]), mid, file, half is None, r.get("platform") or "?")
            points = cells.setdefault(key, {}).setdefault(half, {})
            points.setdefault(drafter_key(r) if half else None, {"rows": []})["rows"].append(r)
    if not cells:
        return []
    out = ["## With and without a helper model", "", HELPER, "",
           "| " + " | ".join(HELPER_COLUMNS) + " |",
           "|" + "---|" * len(HELPER_COLUMNS)]
    details = []

    def measure(point):
        if not point:
            return None, None, "—"
        a = cell_row(point["rows"])
        value = _headline(point["rows"][0], a)
        if value:
            details.append(a)
        return a, value, marked_value(a, value, fmt(value)) + left_out_note(a)

    litert_modes = set()
    for (device, model, task, arm, mid, file, plain, _), halves in sorted(cells.items()):
        for mode, off, on in drafter_pairs(halves):
            left, before, without = measure(off)
            right, after, enabled = measure(on)
            if plain:
                enabled = drafters.helper_word(drafters.tracked_id(mid, file, model), helper_program(arm))
            if words := helper_mode(arm, mode):
                litert_modes.add(mode)
                enabled += f" ({words})"
            first_tokens = [marked_value(a, a["ttft"], fmt(a["ttft"])) + helper_clock_note(a) if a else "—" for a in (left, right)]
            peaks = [marked_value(a, a["mem_peak"], dashboard_fmt(a["mem_peak"], 0)) if a else "—" for a in (left, right)]
            helper, numbers, date = drafter_numbers(left, right, (before, after), first_tokens, peaks, on and on["rows"])
            artifact = drafter_artifact(mid, file, helper, "`")
            row = (device_name(device), model, HELPER_QUESTIONS.get(task, task), MLX_VLM_NAME if arm == "mlx-vlm" else arm,
                   without, enabled, *numbers, artifact, date)
            out.append("| " + " | ".join(row) + " |")
    programs = {helper_program(key[3]) for key, halves in cells.items() if {"on", "adaptive"} & halves.keys()}
    mac_server = any(arm == "llama.cpp" and not plain and platform == "mac" for *_, arm, mid, file, plain, platform in cells)
    return out + ["", *(line for note in helper_notes(programs, mac_server, models, litert_modes) for line in (note, "")), f"{HELPER_LEFT_OUT}:", "",
                  *(f"- {line}" for line in helper_left_out()), "", *table_notes(details)]


def helper_availability_lines(models):
    rows = drafters.availability_rows(models)
    if not rows:
        return []
    return ["", f"## {HELPER_AVAILABILITY}", "", "| " + " | ".join(HELPER_AVAILABILITY_COLUMNS) + " |",
            "|" + "---|" * len(HELPER_AVAILABILITY_COLUMNS),
            *("| " + " | ".join(row) + " |" for row in rows), ""]


def long_input_rows(device_rows):
    """The speeds at inputs of LONG_CONTEXT_TOKENS and more, for every page that shows them (long-context-rule): one dict a device, model,
    length, runtime and artifact. A number is None where the answer at that length failed; `answer` is long_context_answer's word on it.
    Prompt speed and first token are the ones the order is read from: up to the first output token for every runtime (prompt_clock), not the
    rate and the time LiteRT-LM reports, which leave its first step out. None too where nobody timed that step: then `between` has
    {metric: (low, high)}, the bounds used by the order. `why` {metric: words} says why a number is None or
    has fewer runs. `rank` is {metric: "best"} by the one function that orders (ranks), `mark` what stands beside the row's
    numbers, `note` what beside its reply speed, as in the other tables. `number` is (runtime, arm_row result with the open questions), as
    order() and order_words() take it."""
    from render_dashboard import cap_fields, cap_mark, is_beside_capture    # here: render_dashboard imports this module
    lines, answers = {}, long_answers(device_rows)
    for r in device_rows:
        plat = r.get("platform") or "?"
        if not r["model_id"] or not r["device"] or drafter_of(r["runtime"]):
            continue
        if (m := re.match(r"native-benchmark-(\d+)x\d+$", r["task"])) and int(m[1]) >= LONG_CONTEXT_TOKENS:
            if not is_beside_capture(plat, r["runtime"], r["model_id"], r["task"], r.get("source")):
                key = plat, r["device"], logical_model(r["model_id"]), int(m[1]), r["task"]
                lines.setdefault(key, {}).setdefault((r["runtime"], r["model_id"]), []).append(r)
    out = []
    for (plat, device, model, tokens, task), cells in sorted(lines.items()):
        said, line = {}, {}
        for key, rows in cells.items():
            said[key] = long_answer(rows, answers)
            line[key] = key[0], dict(cell_row(rows, on_lab_phone(rows[0])), open=said[key]["open"])
        seen = {k: one for k, one in line.items() if said[k]["shown"] and _headline(cells[k][0], one[1])}
        marks = unlike_marks(plat, task, seen)
        rank = {metric: ranks(plat, task, seen, metric, digits=1) for metric in SPEEDS}      # one decimal, as fmt() shows
        for key, (runtime, a) in sorted(line.items()):
            shown, between = said[key]["shown"], {}
            why = {} if shown else dict.fromkeys(SPEEDS, "answer failed")
            timed = {"prefill_tps": a["prefill_ordered"], "ttft_ms": a["ttft_ends"][0][0] if a["ttft_ends"] else a["ttft"]}
            for metric, ends, words in (("prefill_tps", "prompt_ends", "prompt_words"), ("ttft_ms", "ttft_ends", "ttft_words")):
                if shown and a[words] and a[ends]:
                    low, high = sorted(end[0] for end in a[ends][:2])
                    between[metric] = low or None, None if high == math.inf else high       # None = nobody knows that end
                elif shown and a[words]:
                    why[metric] = "; ".join(a[words])
                elif shown and timed[metric] is None:
                    why[metric] = a["ttft_left_out"] if metric == "ttft_ms" and a["ttft_left_out"] else "no clock reading on record"
            untimed, warm = {*between, *why}, _reads_warm(plat, task, a)
            if shown and a["ttft_left_out"]:      # some of its runs have no first token: the number of the others stands
                why.setdefault("ttft_ms", a["ttft_left_out"])
            # A clock may give a speed without establishing a lead. Keep the order's own reason beside it.
            if key in seen and "prefill_tps" not in untimed and key not in rank["prefill_tps"] and not said[key]["open"]:
                reasons = []
                for other, rival in seen.items():
                    if other != key and place(plat, runtime) == place(plat, rival[0]) and not said[other]["open"] and rival[1]["prefill_ordered"]:
                        if not order(plat, task, line[key], rival, "prefill_tps", digits=1):
                            reasons.extend(not_ranked(plat, task, line[key], rival, "prefill_tps", digits=1))
                if reasons:
                    why["prefill_tps"] = "no order because " + "; ".join(dict.fromkeys(reasons))
            cap = cap_mark(dict(cap_fields(a), arm=runtime, platform=plat, task=task, engine=a["engine"],
                                include_cpu_capped=on_lab_phone(cells[key][0])))
            mark = " ".join(filter(None, (marks.get(key), cap, beside_mark(plat, runtime, a)))) if key in seen else ""
            wide = f" ⚠spread {a['spread']:.0f}%" if warm and a["warm"] and a["spread"] > SPREAD_FLAG else ""
            out.append({
                "platform": plat, "device": device, "model": model, "tokens_in": tokens, "task": task, "runtime": runtime, "model_id": key[1],
                "context": context_words(plat, task, (runtime, a)), "quant": a["quant"], "engine": a["engine"], "captured": a["date"],
                **{metric: v if shown and metric not in untimed else None for metric, v in timed.items()}, "between": between, "why": why,
                "decode_tps": _headline(cells[key][0], a) if shown else None, "answer": said[key]["answer"],
                "rank": {metric: r[key] for metric, r in rank.items() if key in r},
                "mark": mark, "note": wide + note_beside(beside_words(a, "warm" if warm else "cold"), mark) if key in seen else "",
                "left_out": left_out_note(a).strip(), "number": (runtime, a)})
    return out


def long_input_lines(device_rows, *, prepared=None):
    """The table of long_input_rows, [] where nothing was measured."""
    rows = long_input_rows(device_rows) if prepared is None else prepared
    if not rows:
        return []
    out = ["## Long inputs", "",
           f"Prompts of {LONG_CONTEXT_TOKENS:,} tokens and more, with 256 tokens of reply. Such a run forces its token counts and prints no text, so "
           "each speed stands with what the same file, engine and context answered to a real text of that length (long-context-rule). Where the answer "
           "failed, no speed is shown; where it says anything but \"answer passed\", the speed is held against nothing. `fastest` stands "
           "only where the difference is certain and the model files have the same bits (same-state-rule); the rows are in alphabetical order. "
           "Prompt speed and first token count up to the first output token for every runtime, as the order does, so LiteRT-LM's prompt speed is lower here than the "
           "rate it reports. A range gives the two bounds the order has to hold over, and \"or more\" or \"or less\" the one that is known.", "",
           "| device | model | tokens in | runtime | artifact | quant | engine | context | prompt tok/s | reply tok/s | first token ms | answer at this length | captured |",
           "|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in rows:
        prompt, reply, first = ((range_text(*r["between"][k])
                                 if k in r["between"] else fmt(r[k])) + (" fastest" if r["rank"].get(k) == "best" else "")
                                + (", first token not timed" if k in r["between"] else "") + note_beside(r["why"].get(k, ""))
                                for k in ("prefill_tps", "decode_tps", "ttft_ms"))
        engine = r["number"][1]["prefill"]
        if engine and ("prefill_tps" in r["between"] or r["prefill_tps"] and fmt(r["prefill_tps"]) != fmt(engine)):
            prompt += f" (engine reports {fmt(engine)})"
        out.append(f"| {device_name(r['device'])} | {r['model']} | {r['tokens_in']:,} | {with_place(r['platform'], r['runtime'])} | `{r['model_id']}` | {r['quant']} | {r['engine']} | "
                   f"{r['context'].removeprefix('context ').removeprefix('of ')} | {prompt} | {reply}{r['note']}{r['mark'] and ' ' + r['mark']} | {first} | "
                   f"{r['answer']} | {r['captured']}{r['left_out'] and ' ' + r['left_out']} |")
    return out + [""]


def generate():
    device_rows = load("device-runs.csv")
    qlook = quality_lookup(load("quality.csv"))
    excl = structural_exclusions()
    beside = beside_tags()
    from render_dashboard import is_beside_capture    # here: render_dashboard imports this module

    # (platform, device) -> logical model -> (runtime, model_id, file) -> rows
    tree = {}
    latest_stamp = ""
    for r in device_rows:
        if drafter_of(r["runtime"]) or r["runtime"] == "mlx-vlm":
            continue    # drafter_lines: a table of their own
        if r["task"] != HEADLINE_TASK or not r["model_id"] or not r["device"]:
            continue
        latest_stamp = max(latest_stamp, (r["timestamp"] or "")[:10])
        plat = r.get("platform") or "?"
        marked = is_beside_capture(plat, r["runtime"], r["model_id"], r["task"], r.get("source"))
        # on the Mac the capture's name says it: the pin can move to a release that a beside= line still names
        label = r["runtime"] if plat == "mac" and not marked else beside_label(r, plat, beside)
        if label == r["runtime"] and (marked or newer_than_pin(r)):
            continue    # measured beside the pinned release by a line that is gone, or left out on this device; or the pin went back
        mid, file = r["model_id"], r.get("model_file") or ""
        # In a collection each file has its own row. A model named by its id keeps its history of replacement files.
        slot = label, mid, file if logical_model(mid) == mid else ""
        tree.setdefault((plat, r["device"]), {}).setdefault(form_model(mid, file), {}).setdefault(slot, []).append(r)

    lines = [
        BEGIN,
        "",
        f"Generated from `results/summary/*.csv` (latest capture {latest_stamp or 'n/a'}) "
        "by `scripts/render_leaderboard.py` — do not edit inside the markers.",
        "",
        f"Headline task: **{HEADLINE_TASK}**, warm = median of same-session warm runs, "
        "cold = median of the session's cold runs, each the first pass of a new process (cold-warm-split); other tasks and full history: RESULTS.md. Behind each "
        "runtime stands the place that computed the number (CPU, GPU, integrated GPU, NPU or Neural Engine). In a model's table the rows of one place stand together, sorted by warm "
        "decode; numbers of two places are in no order. The recipe (quantization, engine build) is part of every row — a faster "
        "number under a different recipe is a different deployment profile, not a win.",
        "",
        "Each row names the engine version (`engine`) and the day of its run (`captured`); a newer version of that engine may exist. "
        + HELPER_OFF,
        "",
        "† = quantization label carries the audited in-place correction "
        "(the Gemma 4 E2B / E4B `.litertlm` is the wNa8o8 mobile schema; early rows recorded "
        "\"INT4 (QAT)\" — quant-label-rule). mem MB = the median over the runs behind the headline decode (warm on "
        "Apple, cold on Android): phys_footprint on Apple rows "
        "(ExecuTorch on the Mac: the process's resident peak, load included), "
        "RSS after the load on Android rows (no footprint equivalent; methodology/android.md): "
        "another counter from row to row, so no order between runtimes. "
        f"{MEM_APART_NOTE} "
        "bw util = the headline decode (warm on Apple, cold median on Android) × "
        "bytes per token (the artifact minus per-token-gathered tables such as Gemma 4's "
        "per-layer embeddings; `models/artifact-bytes.json`) ÷ the device's memory-bandwidth "
        "ceiling (`devices/memory-bandwidth.json`, cited per device; `~` = derived or "
        "estimated ceiling, not a vendor figure; — = no citable ceiling, or the size of the file "
        "that ran is not known). A recipe-normalized estimate, never a ranking. "
        "✕ left out: <flags> (k of N runs) = k of the session's N runs ended badly or were not the "
        "run the cell asks for, and no number counts them (scripts/run_flags.py).",
        "",
        MARK_LEGEND,
        "",
        *mlx_words(r["runtime"] for r in device_rows),
        KNOWN_WRONG_HEAD,
        "",
        *(f"- {line}" for line in KNOWN_WRONG),
        "",
    ]
    forms, states, head = fastest_forms.Notes(), {}, len(lines)

    def form_of(plat, arm, a):
        """faster_form for a row with a number, counted for the sentence at the head."""
        row, known = form_row(plat, HEADLINE_TASK, arm, a)
        found = fastest_forms.state(row, known)
        states[found] = states.get(found, 0) + 1
        return fastest_forms.known(row, known)

    for plat in ("mac", "ios", "android"):
        keys = sorted(k for k in tree if k[0] == plat)
        if not keys and plat not in excl:
            continue
        lines.append(f"## {plat}")
        lines.append("")
        if plat == "android":
            lines.append(
                "Android decode spans of runs before LiteRT-LM v0.21.0 are not budget-matched: llama-cli "
                "capped at the 128-token task budget, while `litert_lm_main` ran to "
                "the model's own stop (441–1037 generated tokens per run in the raw "
                "records) — up to v0.19.0 that binary had no working output cap; from v0.21.0 on "
                "its short chats stop at 128 tokens too. LiteRT "
                "decode rates reproduce within ~1% across sessions, so the longer "
                "span is not visibly depressing them, but the asymmetry is real and "
                "per-run token counts are in `results/raw/` "
                "(budget-mode-rule; methodology/android.md).")
            lines.append("")
        for key in keys:
            _, dev = key
            models = tree[key]
            # comparison first: models with >=2 arms, then single-arm cells compactly
            multi = {m: arms for m, arms in models.items() if len(arms) >= 2}
            single = {m: arms for m, arms in models.items() if len(arms) < 2}
            lines.append(f"### {device_name(dev)}")
            lines.append("")
            for model in sorted(multi):
                arms = multi[model]
                lines.append(f"**{model}**")
                lines.append("")
                lines.append("| runtime | artifact | quant | engine | warm tok/s | cold tok/s | bw util | prefill tok/s | TTFT ms | mem MB | GSM8K | captured |")
                lines.append("|---|---|---|---|---|---|---|---|---|---|---|---|")
                entries = []
                for slot, rows in arms.items():
                    rt, mid, _ = slot
                    a = cell_row(rows)
                    q = qlook.get((mid, rt.split(" ")[0]))
                    if q:
                        qbest = q[-1]
                        thinking = qbest.get("thinking") or "off"
                        qtxt = f"{float(qbest['acc'])*100:.1f}% (n={qbest['n']}, thinking {thinking})"
                    else:
                        qtxt = "—"
                    entries.append((a["warm"] or 0, slot, a, qtxt))
                line = {slot: (slot[0], a) for _, slot, a, _ in entries if a["warm" if plat != "android" else "cold_median"]}
                line = read_files(plat, HEADLINE_TASK, line)
                marks = unlike_marks(plat, HEADLINE_TASK, line)
                # a number that is in no order for its reply stands below the others
                last = {key for key, (_, a) in settled(plat, HEADLINE_TASK, line).items()
                        if headline_reply(plat, HEADLINE_TASK, a, "told") and not a.get("every_reply")}
                entries.sort(key=lambda e: (e[1] not in last, e[:2]), reverse=True)
                for _, slot, a, qtxt in sorted(entries, key=lambda e: PLACES.index(place(plat, e[1][0]))):
                    rt, mid, _ = slot
                    warm_txt, cold_txt = (marked_value(a, a[k], fmt(a[k])) for k in ("warm", "cold_median"))
                    headline = a["warm"] if plat != "android" else a["cold_median"]
                    if headline and plat != "android":
                        warm_txt += apart_mark(plat, rt, a)
                    elif headline:
                        cold_txt += apart_mark(plat, rt, a)
                    mark = " ".join(filter(None, (marks.get(slot), headline and beside_mark(plat, rt, a))))
                    warm_txt += note_beside(beside_words(a, "warm"), mark if plat != "android" else "")
                    cold_txt += note_beside(beside_words(a, "cold"), mark if plat == "android" else "")
                    if mark:
                        if plat != "android":
                            warm_txt += f" {mark}"
                        else:
                            cold_txt += f" {mark}"
                    form, by = form_of(plat, rt, a) if headline else None, runtime_name(rt)
                    at = {m: forms.mark(form, by, m) for m, number in (("decode_tps", headline), ("prefill_tps", a["prefill"]), ("ttft_ms", a["ttft"])) if number}
                    at["ttft_ms"] = apart_mark(plat, rt, a, "ttft_ms") + at.get("ttft_ms", "")
                    if plat != "android":
                        warm_txt += at.get("decode_tps", "")
                    else:
                        cold_txt += at.get("decode_tps", "")
                    bw = fmt_bw(share_of_rows(headline, rt.split(" ")[0], mid, dev, plat, a["model_file"], a["date"], **a["content"]))
                    warm_txt, cold_txt = _with_file_note(plat, rt, line.get(slot, (rt, a))[1], warm_txt, cold_txt)
                    lines.append(
                        f"| {with_place(plat, rt)} | `{mid}`{sampler_detail(a)} | {a['quant']} | {engine_words(rt, a['engine'])} | {warm_txt} | "
                        f"{cold_txt} | {bw} | {marked_value(a, a['prefill'], fmt(a['prefill']))}{prompt_note(a['prefill_apart'])}{at.get('prefill_tps', '')} | "
                        f"{marked_value(a, a['ttft'], fmt(a['ttft']))}{ttft_note(a)}{at.get('ttft_ms', '')} | "
                        f"{marked_value(a, a['mem'], fmt(a['mem']))}{mem_note(a['mem_left_out'])}{mem_note(a['mem_apart'])} | {qtxt} | {a['date']}{note_beside(not_again(arms[slot], a))}{left_out_note(a)} |")
                lines.append("")
                for note in table_notes(a for _, _, a, _ in entries):
                    lines.extend([note, ""])
            if single:
                details = []
                lines.append("<details><summary>single-arm cells (no cross-runtime comparison)</summary>")
                lines.append("")
                lines.append("| model | runtime | artifact | quant | engine | warm tok/s | cold tok/s | captured |")
                lines.append("|---|---|---|---|---|---|---|---|")
                for model in sorted(single):
                    for (rt, mid, _), rows in single[model].items():
                        a = cell_row(rows)
                        details.append(a)
                        # same ⚠ as the comparison branch — a wide cell is no
                        # less wide for lacking a rival (audited 2026-08-27:
                        # three >5% cells published unmarked through this gap)
                        warm_txt = marked_value(a, a["warm"], fmt(a["warm"]))
                        cold_txt = marked_value(a, a["cold_median"], fmt(a["cold_median"]))
                        if a["warm"] and plat != "android":
                            warm_txt += apart_mark(plat, rt, a)
                        if a["cold_median"] and plat == "android":
                            cold_txt += apart_mark(plat, rt, a)
                        if a["warm"] and beside_mark(plat, rt, a):
                            warm_txt += f" {beside_mark(plat, rt, a)}"
                        # this table has no column for the prompt: the mark stands at the reply whatever the form is faster at, and its note says what
                        headline = a["warm"] if plat != "android" else a["cold_median"]
                        at = forms.mark(form_of(plat, rt, a), runtime_name(rt)) if headline else ""
                        warm_txt, cold_txt = _with_file_note(plat, rt, a, warm_txt + note_beside(beside_words(a, "warm")),
                                                             cold_txt + note_beside(beside_words(a, "cold")))
                        lines.append(f"| {model} | {with_place(plat, rt)} | `{mid}`{sampler_detail(a)} | {a['quant']} | {engine_words(rt, a['engine'])} | "
                                     f"{warm_txt}{at if plat != 'android' else ''} | {cold_txt}{at if plat == 'android' else ''} | {a['date']}{note_beside(not_again(rows, a))}{left_out_note(a)} |")
                lines.append("")
                for note in table_notes(details):
                    lines.extend([note, ""])
                lines.append("</details>")
                lines.append("")
        if plat in excl:
            lines.append("**Structural exclusions** (failed-runs-stay — the row exists, the reason is the datum):")
            lines.append("")
            for rt, mid, task, reason in sorted(excl[plat]):
                lines.append(f"- `{rt} {mid} {task}` — {reason_text(reason)}")
            lines.append("")
    lines += forms.lines()
    if said := fastest_forms.count_words(states):
        lines[head:head] = [said, ""]
    long_rows = long_input_rows(device_rows)
    lines += long_input_lines(device_rows, prepared=long_rows)
    mac_models = {(model, slot[1], r.get("model_file") or "") for (plat, _), models in tree.items() if plat == "mac"
                  for model, arms in models.items() for slot, rows in arms.items() for r in rows}
    mac_models.update((r["model"], r["model_id"], r["number"][1]["model_file"]) for r in long_rows if r["platform"] == "mac")
    lines += drafter_lines(device_rows, mac_models)
    lines += helper_availability_lines(mac_models) if has_pair(device_rows) else []
    lines.append(END)
    return "\n".join(lines) + "\n"


HEADER = """# Leaderboard — current standings per platform

Neutral, reproducible standings for local LLM runtimes on-device. Every number
carries its recipe (quantization + engine build), because a comparison is only
fair when the recipe is visible.
Method and rules: `methodology/fairness-rules.md`. Raw records: `results/`.
Regenerate: `python3 scripts/build_summary.py && python3 scripts/render_leaderboard.py`.

"""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    args = ap.parse_args()
    block = generate()
    if os.path.exists(TARGET):
        current = open(TARGET).read()
        if BEGIN in current and END in current:
            head, _, rest = current.partition(BEGIN)
            # a page that an earlier version began keeps its head, and that one said of every row what does not hold for every row
            head = head.replace(": arms run at their own best\navailable build, which is only a fair comparison when the recipe is visible.",
                                ", because a comparison is only\nfair when the recipe is visible.")
            _, _, tail = rest.partition(END)
            new = head + block.rstrip("\n").replace(BEGIN + "\n", BEGIN + "\n", 1) + tail
            new = head + block + tail.lstrip("\n")
        else:
            new = current.rstrip("\n") + "\n\n" + block
    else:
        new = HEADER + block
    if args.check:
        if not os.path.exists(TARGET) or open(TARGET).read() != new:
            print("LEADERBOARD.md is stale — run scripts/render_leaderboard.py", file=sys.stderr)
            return 1
        print("LEADERBOARD.md is up to date.")
        return 0
    with atomic_write(TARGET) as fh:
        fh.write(new)
    print(f"wrote {os.path.relpath(TARGET, ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""Run one Android benchmark cell: N fresh-process runs -> schema-v1 JSON each.

  python3 android/bench/run_cell.py --runtime litert-lm --backend gpu \\
      --model-id litert-community/Qwen3-0.6B --task short-chat --runs 3 \\
      --out results/raw/<campaign>/app-path-android

Design decisions (methodology/android.md):
  - one engine process per run = COLD by the repo's definition, except the text
    tasks of LiteRT-LM and llama.cpp: there one process makes two passes of the
    text and the second counts (counts_second_pass). The very first
    run per (model, backend) builds engine caches and is labelled firstEver
    (metrics.firstEver true; false on every other run).
    Detection is a marker file on the DEVICE ({DEV_DIR}/markers/): the caches
    live there, so host-side state cannot know whether this device already
    compiled this (model, backend). litert-lm (its NPU arm too, by the same
    marker: whether an AOT bundle builds anything on its first launch is for a
    device run to show), and the chat launches of a llama.cpp side build on the
    GPU (its OpenCL program cache); the pinned CPU llama.cpp build and llama.cpp
    on the NPU keep no persistent compile cache, so their first run is an
    ordinary cold run. The marker can outlive the cache it speaks of (a cache
    deleted to make room): a LiteRT-LM CPU launch whose own log says that it
    builds the weight cache is firstEver whatever the marker says
    (parsers.builds_weight_cache).
  - metrics use BenchmarkResult field names (what build_summary.py reads);
    absent metrics stay absent. The sampler is each maker's own setting
    (SAMPLER_TOP_1; conditions.sampler names what was passed, "engine-default"
    = nothing).
  - the recorded runtime is litert-lm-<backend> / llama.cpp — backend is part
    of arm identity (the join key has no backend column; same convention as
    core-ai's -ane/-gpu model ids). llama.cpp with --backend npu|gpu is
    llama.cpp-npu / llama.cpp-gpu: a side build (--engine-build <tag>, the
    official Snapdragon asset in {DEV_DIR}/engines/<tag>/{bin,lib}) run on the
    Hexagon HTP or the Adreno GPU (OpenCL); the bare llama.cpp arm is the
    pinned CPU build in the flat {DEV_DIR}, as before. litert-lm with
    --backend npu is a side build too (--engine-build <tag>: a LiteRT-LM
    runtime build with the Qualcomm dispatch and QNN libraries, flat in
    {DEV_DIR}/engines/<tag>/), arm litert-lm-npu. litert-lm --backend cpu|gpu
    with --engine-build <tag> runs a LiteRT-LM build other than the flat pin
    (its two tools and its seven prebuilt libraries, flat in
    {DEV_DIR}/engines/<tag>/) by absolute path with LD_LIBRARY_PATH=<that
    dir>: the flat pinned build the weekly rows run is never touched. On a CPU
    side build --ynnpack / --no-ynnpack set --enable_ynnpack=true / false
    (arms litert-lm-cpu-ynnpack / -xnnpack). Neither flag leaves the choice
    to the engine (arm litert-lm-cpu). Endurance uses the flat pinned driver
    and accepts neither flag.
  - side-build witness and device lines: the tool's sha AND every shared lib
    its pin lists (engine-pins.json so_files) must match, else the stamp is
    'unknown'; the engine's own device lines (llama.cpp: registry, `using
    device`, offloaded N/M, model buffer; LiteRT-LM: the chosen backend, the
    NPU accelerator's registration, the dispatch delegate's subgraphs) go to
    conditions.backendRegistered, and a launch whose lines do not show the
    cell's device is flagged backend-not-registered — kept, and out of every
    pool (render_leaderboard.arm_row).
  - executorch (docs/executorch-arm-v1.md): the tag's own runner of the model's
    family (llama_main for Qwen 3, gemma4_e2e_runner for Gemma 4) from
    {DEV_DIR}/executorch-<tag>[-<backend>]/, arm executorch-<backend>, an own
    export staged on the host under ET_MODEL_DIR (parsers.executorch_inputs:
    .pte, recipe.json, tokenizer, the prompt the runner reads). Its stderr goes
    to a file of its own, read after the launch: one stream would put a log
    line into the text (llama_main logs right after the first token).
  - CPU affinity: BENCH_CPU_MASK (empty = no taskset); not set, the mask this bench
    sets on this phone, none on a phone it does not know. Recorded per run in
    conditions; see CPU_MASK below and devices/*.md. It goes in
    front of every engine that does not set its own cores (phone_settings.py,
    with the thread counts and the wait before a CPU launch).
  - RSS is sampled from /proc/<pid>/status by an on-device loop (RSS_BASIS):
    VmRSS -> memoryMedianResidentMB, VmHWM -> memoryPeakResidentMB; iOS
    phys_footprint has no Android equivalent and is never fabricated.
  - conditions.screen is read from the phone right before every launch
    (device_probe.screen_conditions: "on-usb" / "off-usb (mWakefulness=…)",
    conditions.screenSource "measured" or "env"); on and off are both
    admissible, the record says which it was.
  - CPU frequency cap (cpu-cap-rule): a CPU launch waits up to 20 minutes for
    every cpufreq policy's scaling_max_freq to be back at 95 % of
    cpuinfo_max_freq (phone_settings.CLOCK_WAIT, CLOCK_BACK), a GPU or NPU
    launch up to CPUCAP_WAIT s for all of it; the
    on-device sampler reads each policy's scaling_max_freq with the RSS, and a
    run during which a policy of the engine's CPUs sat below its hardware
    maximum carries protocolFlags cpu-capped (conditions.cpuMaxFreqMHz). The
    run stays a record; which numbers pool it is render_leaderboard.arm_row's
    (cpu-cap-rule).
  - llama.cpp native-benchmark-<P>x<D> (llama-bench): one run = two launches, the
    prefill launch (-p P -n 0) and, --launch-cooldown s later, the decode launch at
    depth P (-p 0 -n D -d P: llama-bench fills a P-token context before its timer
    and times D tokens on top of it), each stopped after the repetition that counts
    (-r, parsers.LLAMA_BENCH_COUNTED_PASS: same-pass-rule). Each launch waits for the CPU cap and has its
    caps read, as any launch. One record per run: the prefill rate from the first
    launch's JSON, the decode rate from the second's, both launches' commands and
    reads in conditions.launches, both consoles in its log (LLAMA_BENCH_PHASES).
  - engine sockets (onnxruntime-genai launches): the sampler lists the engine's
    socket fds every tick and classifies each new one once against the engine's
    /proc/<pid>/net tables (conditions.engineSockets = {"unix": n, "inet": m},
    distinct sockets over the launch; "other" = in neither table) — the official
    ORT GenAI build ships a telemetry SDK (docs/ortgenai-arm-v1.md). The other
    arms' launch shell and record layout are unchanged.
  - onnxruntime-genai (docs/ortgenai-arm-v1.md): --backend cpu, file= the GenAI
    folder in the HF repo at --revision (or a local folder), pushed file by file
    to {DEV_DIR}/models/<repo>_<folder name>/, where it stays; in the nightly job
    run_campaign.py removes it at the end of the campaign
    (BENCH_ORTGENAI_KEEP_MODEL=1 keeps it there too). The engine is ortgenai_run in
    ORTGENAI_DIR beside the release AAR's libraries; its ORTGENAI report
    line is parsed by parsers.parse_ortgenai and kept whole in
    conditions.engineReport; model.quantization is the folder's entry in
    models/ortgenai-recipes.json (an unregistered folder is refused).
"""
import argparse
import atexit
import collections
import datetime
import functools
import glob
import hashlib
import json
import os
import re
import shlex
import statistics
import subprocess
import sys
import tempfile
import time
import uuid

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from device_probe import NO_ADB, adb, battery, battery_wait, device_info, screen_conditions, thermal_status  # noqa: E402
import endurance_cell  # noqa: E402
import gpu_memory  # noqa: E402  (a GPU launch's own GPU memory)
import parsers  # noqa: E402
import phone_settings  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
from engine_settings import settings  # noqa: E402
import beside_failures  # noqa: E402  (what a newer release's failed row ends with)
import beside_guard  # noqa: E402  (what a newer release beside the pinned row may cost)
import which_unit  # noqa: E402
import bench_common  # noqa: E402  (what an engine takes where nothing gives it a number of threads)
import measured_files  # noqa: E402  (which model file a row measures, and where this host has it)
import ortgenai_recipe  # noqa: E402  (stdlib lookup of the recipe registry)
from bench_common import plain_arm  # noqa: E402
from phone_host_gate import MIN_TRANSFER, WAIT_TOOL, host_stage, report  # noqa: E402
import validate_cells  # noqa: E402
from validate_cells import beside_builds, settings_of, drafter_build, named_on_phone, size_exceptions, stamped_release  # noqa: E402

DEV_DIR = "/data/local/tmp/llmbench"
# ONNX Runtime GenAI: ortgenai_run + model_benchmark + the AAR's libonnxruntime-genai.so
# and libmat.so + Maven onnxruntime-android's libonnxruntime.so (android/README.md), in a folder of this name in
# android/bin and on the phone. No file of a folder on a phone is written over (push_side_build), so programs that change get a
# new name and the evening step sends them: -p2 = the ortgenai_run that knows --passes (/ortgenai held the
# one before); -ort1.32.0 = that ONNX Runtime (without it 1.30.0).
ORTGENAI_FOLDER = "ortgenai-0.17.0-p2-ort1.32.0"
ORTGENAI_DIR = f"{DEV_DIR}/{ORTGENAI_FOLDER}"
ORTGENAI_LIBS = ("libonnxruntime-genai.so", "libmat.so", "libonnxruntime.so")
ORTGENAI_CHAT_MODE = "single-turn, model chat_template.jinja default (Qwen3 thinking on)"
ORTGENAI_TELEMETRY = "off: ORT_DISABLE_TELEMETRY=1 before init + OgaSetTelemetryEnabled(false)"
ORTGENAI_METRICS = (
    "prefill tok/s = promptTokenCount / prefill_ms, the wall clock of ortgenai_run's "
    "AppendTokenSequences(prompt) (prompt forward pass + logits); TTFT = ttft_ms = "
    "AppendTokenSequences + the first GenerateNextToken (greedy pick from the prefill logits); "
    "decode tok/s = decode_tps = (gen_tokens - 1) / decode_ms_total, the summed wall clock of "
    "GenerateNextToken calls 2..N (each = one forward pass + greedy pick); gen_tokens counts "
    "every GenerateNextToken call, the one that samples EOS included; stop = EOS (IsDone) or "
    "the output budget (-g), no min_length; memory = the runner's VmRSS / VmHWM sampler of the "
    "engine process (rssBasis); past_present_share_buffer true allocates and zero-fills the KV "
    "cache for max_length = contextTokens (-ml) when the generator is created, so the memory "
    "numbers include it")
# a native-benchmark-<P>x<D> row (model_benchmark, upstream benchmark/c v0.17.0 unchanged, -r 1 -w 0)
ORTGENAI_MB_METRICS = (
    "model_benchmark's own cut points, one measured iteration in a fresh process (no warmup): "
    "prefill tok/s = its 'Prompt processing' tokens/s = P / the wall clock of the one "
    "AppendTokenSequences call of the P token ids (prompt forward pass + logits); TTFT = that call "
    "+ the first GenerateNextToken ('Token sampling': a pick from the prefill logits, no forward "
    "pass); decode tok/s = its 'Token generation' tokens/s = (D - 1) / the summed wall clock of "
    "GenerateNextToken calls 2..D (each = one forward pass + a pick); generatedTokenCount = the "
    "sampling call + the generation calls (D); min_length = P + D, so EOS cannot end the decode; "
    "the pick is the folder's genai_config.json search (model_benchmark sets only max_length = -ml "
    "and min_length); memory = the runner's VmRSS / VmHWM sampler of the engine process (rssBasis); "
    "past_present_share_buffer true allocates the KV cache for max_length = contextTokens when the "
    "generator is created")
HARNESS_STAMP = "2026-08-android-cli-v1"
# CPU affinity mask for the engine process. "f0" (the upstream recommendation,
# tuned on Pixel 8a's 4 contiguous mid cores) is NOT device-neutral: on the
# Galaxy S26 (6 perf + 2 prime, no little cores) f0 spans the cluster boundary
# and collapses ggml's thread sync — 15 tok/s vs 105.6 unmasked on the same
# binary/model (probes: results/raw/2026-08-25-s26-llama-affinity-probes/).
# So without BENCH_CPU_MASK (None) each phone gets its own: phone_settings.cpu_mask.
# Empty string = no taskset. The actual value is recorded per run in
# conditions.cpuAffinity either way; devices/*.md states each device's choice.
CPU_MASK = os.environ.get("BENCH_CPU_MASK")
STRICT_SMOKE = os.environ.get("BENCH_STRICT_SMOKE") == "1"
# llama.cpp side builds (cells engine-build=<tag>): the release asset unpacked on the device as
# {ENGINES_DIR}/<tag>/{bin,lib} (android/README.md), never into the flat DEV_DIR, where the
# pinned CPU build's shared libs live — a second build's libggml*.so / libllama*.so there
# would replace them under the weekly job's llama.cpp rows.
ENGINES_DIR = f"{DEV_DIR}/engines"
# backend= of an Android llama.cpp row -> the ggml device its layers run on (--device, with
# -ngl 99): Hexagon HTP session 0, or the Adreno GPU through OpenCL
LLAMA_DEVICES = {"npu": "HTP0", "gpu": "GPUOpenCL"}
# A side build runs with the official Snapdragon wrapper's defaults (its own release's
# scripts/snapdragon/run.py — the vendor's intended settings), not the binaries' bare ones:
# the chat tool -ngl 99 -fa on -ub 1024; llama-bench -ub 1024 on an HTP device only (no -fa:
# llama-bench's own default, flash attention auto); an HTP run GGML_HEXAGON_DEVICES=<device>.
# These are the same from b11469 to b13642. The threads (-t) and GGML_HEXAGON_OPPOLL are not: they
# stand beside each build in the registry (script_settings). Added here: llama-bench's
# -ngl 99 (every layer on the device, as the arm says) and a per-build OpenCL program cache.
# The CPU arm keeps its -t 4.
SIDE_UBATCH = 1024
# the model buffer each device's weights land in (llama's "<name> model buffer size" line)
LLAMA_DEVICE_BUFFERS = {"HTP0": "HTP0", "GPUOpenCL": "OpenCL"}
# The side build's chat tool and its extra flags, in one place. The 2026-10-07 S26 smoke of
# b11469-snapdragon ran the b8999 form (llama-cli … -f … -st) and printed the same
# "[ Prompt: … | Generation: … ]" line; a later build that needs another tool or flags
# changes these two lines (the witness reads the tool's sha as <tool>_sha256 from the pin,
# so a new tool also needs that field in engine-pins.json).
SNAPDRAGON_CHAT_TOOL = "llama-cli"
SNAPDRAGON_CHAT_FLAGS = ""
# llama.cpp's Snapdragon release file on the CPU: it holds the GPU's and the NPU's backends and takes them by itself. No layer
# goes there and no device is named ("none = don't offload", common/arg.cpp; llama-bench reads the same two flags)
SNAPDRAGON_CPU_FLAGS = " -ngl 0 --device none"
# and the chat tools write the log that says where the buffers lie (parsers.llama_cpu_only), before --device as in a GPU row
SNAPDRAGON_CPU_LOG = " -lv 4"
# same-state-rule (methodology/fairness-rules.md): a text task runs twice in one engine process, nothing of the first pass
# reused, and the second pass counts; both stay as records. LiteRT-LM: advanced_main --num_iterations=2. llama.cpp:
# llama_two_pass.sh with the release's llama-server (llama-cli reads a second turn from its prompt cache and has no switch
# for it). BENCH_TWO_PASS=0 runs the form before that: llama-cli and LiteRT-LM's short chat with one pass a launch.
TWO_PASS = os.environ.get("BENCH_TWO_PASS", "1") == "1"
TWO_PASS_SCRIPT = "llama_two_pass.sh"
# How many passes such a launch makes: two. A trial may ask for more, to see whether the pass after the counted one is as fast; the
# second still counts, the rest comes before each, and a later pass stays as a record that no number reads.
PASSES = int(os.environ.get("BENCH_PASSES", "2"))
if PASSES < 2:
    raise SystemExit(f"BENCH_PASSES={PASSES}: 2 or more (one pass a launch is BENCH_TWO_PASS=0)")
# Seconds of rest between the two passes: on a phone's CPU the clock ceiling falls while an engine works, and a pass that
# starts right after another one runs lower. One number for every runtime's CPU arm; the GPU and NPU arms do not rest.
SECOND_PASS_REST = int(os.environ.get("BENCH_SECOND_PASS_REST", "120"))
PASS_LIMIT = 1800  # llama_two_pass.sh's longest wait, for the start and for each pass: what one launch was given before
REST_TOLERANCE = 5  # seconds a measured rest may differ from the one asked for
# The sampler is each maker's own setting: LiteRT-LM takes the model file's (no flag: "engine-default"), llama.cpp the flags the
# text tasks have always had and the model file's for the rest. BENCH_SAMPLER_TOP_1=1 makes both take the single most likely
# token and do no other work for it, to measure what the difference is worth.
SAMPLER_TOP_1 = os.environ.get("BENCH_SAMPLER_TOP_1", "0") == "1"
LITERT_GREEDY_FLAG = "--sampler_top_k=1"
LITERT_GREEDY = f"greedy ({LITERT_GREEDY_FLAG})"
LLAMA_GREEDY = f"greedy ({parsers.LLAMA_GREEDY_FLAGS})"
LLAMA_SAMPLER = f"temperature 0 ({parsers.LLAMA_SAMPLER_FLAGS}), the rest from the model file"
# The short chat's context in the two-pass form, for every engine: LiteRT-LM makes one of 4,096 tokens when none is asked for,
# and llama.cpp had DEFAULT_LLAMA_CTX. A row that names its context (context-tokens=) keeps it.
SHORT_CHAT_CONTEXT = 2048
# A side build's layout under {ENGINES_DIR}/<tag>: (the tool's subdir, the libs' subdir).
# llama.cpp's release asset keeps bin/ and lib/; the LiteRT-LM NPU build sits flat, its
# Hexagon skel in dsp/ (the pin's so_files names it dsp/<file>), and so does a LiteRT-LM
# cpu / gpu build (its two tools beside its seven libraries). ONNX Runtime GenAI's is {DEV_DIR}/ortgenai, one for all
# its rows: tools and libraries in one folder.
SIDE_DIRS = {"llama.cpp": ("bin", "lib"), "litert-lm": ("", ""), "onnxruntime-genai": ("", "")}
# LiteRT-LM on the NPU (cells backend=npu engine-build=<tag>; arm litert-lm-npu): the
# build's advanced_main, which takes the NPU switches and prints BenchmarkInfo with
# --benchmark. A prompt task keeps the hardware KV-cache update off: with it on, the
# 2026-08-21 build decodes garbage from that day's own Qwen3 0.6B export on the S26
# (google-ai-edge/litert-torch#1290). A native-benchmark task (the v0.19.1 build and a
# bundle exported with a 1,024-token prefill) keeps it on, the build's default
# (engine_command).
LITERT_NPU_TOOL = "litert_lm_advanced_main"
# Own NPU ahead-of-time exports the runner can name, keyed by the file's sha256:
# npu_export names every output model_qualcomm_<SoC>.litertlm whatever the model and
# recipe, so the name says nothing (quant-label-rule). "cacheTokens" = the KV cache the
# export fixed: an AOT bundle takes no --max_num_tokens, and the engine prints its length
# only when a request differs from it. docs/dashboard-cells-v1.md "LiteRT-LM on the NPU".
OWN_NPU_BUNDLES = {
    # Qwen3 0.6B for SM8850, model_qualcomm_SM8850.litertlm (783,864,161 bytes): Stage 4 of
    # the 2026-08-21 day-1 static-range build (its LlmMetadata section is that build's, byte
    # for byte); the export logs give the recipe, the calibration and the cache
    "f8909326639011c6123126c06c4f7d205857b1915c8b49de6844522fe5d211f2": {
        "quantization": ("own export, NPU AOT for SM8850: int8 weights (dynamic_wi8_afp32) with "
                         "static-range int16 activations, calibration 3 prompts x 8 decode steps; "
                         "prefill 128, cache 1024 (litert-torch npu_export, 2026-08-21)"),
        "cacheTokens": 1024},
    # Qwen3 0.6B for SM8850, Qwen3-0.6B_qualcomm_sm8850_p1024_ekv2048_chatcal.litertlm (810,650,799 bytes):
    # the 2026-11-09 build for native-benchmark-1024x256 (one prefill_1024 signature; its metadata
    # section is litert-community/Qwen3-0.6B's with max_num_tokens 2048); docs/dashboard-cells-v1.md
    # "Forced counts on the NPU" gives the recipe. The file written again, sha256
    # 89b441f8526cae115a3df25929ccb29bd290229160554e116ff5347411adc7f0, has the same five sections
    # and is looked up under this one (measured_files.SAME_SECTIONS)
    "868a11d5cf85629305a8e310e5acbd1bf8024d7a8c963770e97cfbf442cca246": {
        "quantization": ("own export, NPU AOT for SM8850: int8 weights (dynamic_wi8_afp32) with "
                         "static-range int16 activations, calibration 25 chat-template items x 32 decode steps, "
                         "rotary position range widened to the cache; prefill 1024, cache 2048 "
                         "(litert-torch npu_export 6d4c622 + prefill mask broadcast, QAIRT 2.47, "
                         "2026-11-09)"),
        "cacheTokens": 2048},
}
# provenance.rssBasis of every record (schema: memoryPeakResidentMB). Until
# 2026-10-06 VmHWM was read only under BENCH_STRICT_SMOKE, so earlier records
# from any other sitting carry no peak.
RSS_BASIS = ("VmRSS and VmHWM from /proc/<engine pid>/status, read every 0.5 s from 1 s "
             "after launch until the engine process exits (load, prefill and decode inside "
             "the window); memoryMedianResidentMB = median of the VmRSS reads, "
             "memoryPeakResidentMB = the largest VmHWM read (the kernel's resident "
             "high-water mark since process start); kB / 1024")
# appended to a side build's rssBasis: on the S26 the NPU chat launch's VmHWM was 217 MiB with
# 406 MiB of weights and 448 MiB of KV in the HTP0 buffers (2026-10-07 smoke)
SIDE_RSS_NOTE = ("; the host process only: the device's buffers (HTP0 / OpenCL: weights, KV "
                 "cache, compute) are not in VmRSS / VmHWM")
# the same for the LiteRT-LM NPU build (its own deploy script's note: DSP-side allocation is
# not counted in VmHWM)
LITERT_NPU_RSS_NOTE = ("; the host process only: the NPU's buffers (Hexagon, through the Qualcomm "
                       "dispatch and QNN) are not in VmRSS / VmHWM")
# and for LiteRT-LM on a phone's GPU: a Mali driver adds its pool to VmRSS, Adreno's and PowerVR's do not or only in part
LITERT_GPU_RSS_NOTE = ("; the engine process only: how much of the GPU's buffers (weights, KV cache, compute) is in "
                       "VmRSS / VmHWM depends on the GPU (methodology/android.md, GPU memory and VmRSS)")
# A CPU clock can be capped even at thermal nominal. Wait, then run
# anyway, flagged. CPUCAP_WAIT: the longest wait of a GPU or NPU launch and of a lab phone
# (android/ddp/run_ddp.py), in seconds; set in the environment it holds for every launch.
CPUFREQ = "/sys/devices/system/cpu/cpufreq"
CPUCAP_WAIT = int(os.environ.get("CPUCAP_WAIT", "300"))
# start-temperature gate, off unless BENCH_COOL_START_C is set (in degrees C of the battery): how long a phone holds its CPU
# clock depends on how warm it is when a launch begins, so CPU rows that are compared start at the same temperature. Every
# engine's CPU launch waits up to BENCH_COOL_WAIT s for the battery to read that much or less, then runs anyway, flagged
# warm-start. The dashboard job's estimate of a sitting's end (scripts/hold_eta.py) does not count this wait.
# BENCH_COOL_REGIME (cold or warm): only rows of that regime wait; a row that runs for its answer alone needs no cool phone.
COOL_START_C = float(os.environ.get("BENCH_COOL_START_C") or 0)
COOL_REGIME = os.environ.get("BENCH_COOL_REGIME")
COOL_WAIT = int(os.environ.get("BENCH_COOL_WAIT", "1200"))
# --backend of a CPU row: LiteRT-LM's and ONNX Runtime GenAI's, ExecuTorch's, and none, which is llama.cpp's CPU arm
CPU_BACKENDS = ("cpu", "xnnpack", None)
# every policy's name, hardware maximum, current cap and CPUs, one line each
CPU_POLICY_PROBE = ("for p in " + CPUFREQ + "/policy*; do h=; m=; r=; read h <$p/cpuinfo_max_freq; "
                    "read m <$p/scaling_max_freq; read r <$p/related_cpus; "
                    "echo \"CPUFREQ ${p##*/} ${h:--} ${m:--} $r\"; done")
# executorch arm (docs/executorch-arm-v1.md): the tag's runners, one build directory per
# backend, android/bin/executorch-<tag>[-<backend>]/ on the host
# (android/scripts/build_executorch_llama_main.sh; the XNNPACK build has no suffix), pushed by
# hand to the same directory under DEV_DIR (the builds share their file names). A model's
# inputs are staged on the host under ET_MODEL_DIR and pushed beside its .pte.
EXECUTORCH_TAG = os.environ.get("BENCH_EXECUTORCH_TAG", "v1.6.0")
EXECUTORCH_BACKENDS = ("xnnpack", "vulkan", "qnn")
EXECUTORCH_MODEL_DIR = os.environ.get("ET_MODEL_DIR", os.path.join(ROOT, "models", "executorch"))
ANDROID_BIN_DIR = os.environ.get("BENCH_ANDROID_BIN_DIR", os.path.join(ROOT, "android", "bin"))
# the runner's stderr, read and removed after each launch (run_once)
EXECUTORCH_STDERR = f"{DEV_DIR}/run_err.txt"
# harnessStamp suffix: run_cell's launch protocol, the runner's own stats read by parsers
EXECUTORCH_STAMP = "+executorch-runner-stats"
# conditions.cpuSetupForm: a record with it was written by a runner that names the core mask and the command, and with the command the
# number of threads. A record without it may lack them and is not held to them (scripts/build_summary.py cpu_setup_of).
CPU_SETUP_FORM = 1


def executorch_stamp(backend, phone=None):
    """The stamp says the thread count too: a rate is compared within one stamp only (scripts/regression_watch.py), and the
    CPU rows without one ran a thread on every core."""
    count = phone_settings.threads("executorch", backend, phone)
    return EXECUTORCH_STAMP + (f"+threads-{count}" if count else "")


# harnessStamp suffix of a llama.cpp native-benchmark-<P>x<D> run (two launches, main): its decode
# rate is timed at depth P, after the row's prefill (in one process, -p P -n D, it was timed at depth 0)
LLAMA_BENCH_STAMP = "+llama-bench-d{depth}"
# harnessStamp suffix of a text launch of two passes (same-state-rule): a series is cut where the counted pass changed
TWO_PASS_STAMP = "+two-pass"
FIRST_PASS_STAMP = "+first-pass"    # a launch of the same program that ends after its first pass (first_pass_only): it names no counted pass
# appended to rssBasis: the runner's own peak beside the sampler's VmHWM reads
EXECUTORCH_RSS_NOTE = {
    "llama_main": ("; executorch: memoryPeakResidentMB = the larger of that and the runner's own "
                   "peak (memoryPeakEngineReportedMB: getrusage ru_maxrss at the end of generation, "
                   "its stderr line 'RSS after finishing text generation', MiB) — a launch can end "
                   "between two 0.5 s reads above the last one"),
    "et_native_bench": ("; executorch: memoryPeakResidentMB = the larger of that and the harness's "
                        "own peak (memoryPeakEngineReportedMB: getrusage ru_maxrss at the end of the "
                        "decode, its stderr line 'RSS after finishing text generation', MiB, as "
                        "llama_main logs it)"),
    "gemma4_e2e_runner": ("; executorch: memoryPeakResidentMB = the larger of that and the runner's "
                          "own peak (memoryPeakEngineReportedMB: the largest VmRSS it read at each "
                          "decode step, its report's 'Memory (peak)', MB = MiB)"),
}


def load_pins(serial=None):
    """android/engine-pins.json. BENCH_TEST_PINS names a fixture registry instead, for the
    FAKESELF selftest only: a side build whose sha256 the device round registers is
    witnessed in the selftest without an entry in the real registry.

    BENCH_EXTRA_PINS names a second registry (same layout) whose entries are added to the
    engine sections: builds of your own, kept out of this repo's file. It may
    only add labels: one already in the registry, or an android_pins / top-level key, refuses."""
    p = os.environ.get("BENCH_TEST_PINS")
    if p and serial != "FAKESELF":
        raise SystemExit("BENCH_TEST_PINS is only for the FAKESELF selftest fixture")
    p = p or os.path.join(ROOT, "android", "engine-pins.json")
    if not os.path.exists(p):
        return {}
    with open(p) as fh:
        pins = json.load(fh)
    extra = os.environ.get("BENCH_EXTRA_PINS")
    if extra:
        with open(extra) as fh:
            more = json.load(fh)
        for section, entries in more.items():
            if section.startswith("_"):
                continue
            if section == "android_pins" or not isinstance(entries, dict) \
                    or not isinstance(pins.get(section, {}), dict):
                raise SystemExit(f"BENCH_EXTRA_PINS {extra}: {section!r} is not an engine section "
                                 "(the extra registry only adds build labels)")
            for label, entry in entries.items():
                if label in pins.get(section, {}):
                    raise SystemExit(f"BENCH_EXTRA_PINS {extra}: {section} {label!r} is already in "
                                     f"{p} (the extra registry only adds labels)")
                pins.setdefault(section, {})[label] = entry
    return pins


# Qualcomm's own prompt kernels for the Adreno GPU, a file of llama.cpp's Snapdragon releases from b13400 on. When the engine
# cannot load it, it runs its built-in kernels, and at the settings of our rows its log does not say which. So the sampler looks
# into the engine's memory map (sampler_shell), at most four times, 1.0 to 2.5 s after the start: the library is loaded within
# the first second and no pass is timed before 3.4 s (Galaxy S26, 19 launches of b13642 on 2026-12-23).
KERNEL_LIBRARY = "libadreno-opencl-kernels.so"
KERNEL_LOOKS = 4


def kernel_library(engine_dir, backend):
    """The kernel library a launch of this build is looked at for: one that its entry in the registry pins, on the GPU; else None."""
    if not engine_dir or backend != "gpu":
        return None
    entry = load_pins("FAKESELF" if os.environ.get("BENCH_TEST_PINS") else None).get("llama.cpp", {}).get(os.path.basename(engine_dir), {})
    return KERNEL_LIBRARY if KERNEL_LIBRARY in entry.get("so_files", {}) else None


def kernel_library_seen(console, launches=1):
    """(conditions, flags) of a run from the sampler's lines, one a launch. No line, no field: nobody looked to the end."""
    looks = re.findall(r"^GPUKERNELS (\S+)$", console, re.M)
    if len(looks) < launches:
        return {}, []
    loaded = all(name == KERNEL_LIBRARY for name in looks)
    flags = [] if loaded else ["gpu-kernel-library-not-loaded"]
    return {"gpuKernelLibrary": "loaded" if loaded else "not loaded"}, flags


class NoScriptSettings(SystemExit):
    """A Snapdragon build of llama.cpp for which the registry does not say what its own start script passes."""


def script_settings(engine_dir):
    """What llama.cpp's own start script of this Snapdragon release (scripts/snapdragon/run.py at its tag) passes on every run, on
    the GPU and on the NPU, to the chat tools and to llama-bench: {"threads": n, "GGML_HEXAGON_OPPOLL": "1", or None where the
    script sets no value and the engine takes its own}. It stands in the build's entry in the registry; a build without it is not
    launched, because another release's values are not its maker's."""
    label = os.path.basename(engine_dir)
    pins = load_pins("FAKESELF" if os.environ.get("BENCH_TEST_PINS") else None)
    settings = pins.get("llama.cpp", {}).get(label, {}).get("script_settings") or {}
    if not {"threads", "GGML_HEXAGON_OPPOLL"} <= set(settings):
        raise NoScriptSettings(f"llama.cpp {label} is not launched: its entry in android/engine-pins.json (or in BENCH_EXTRA_PINS) has no "
                               'script_settings, {"threads": n, "GGML_HEXAGON_OPPOLL": "1" or null}. Read both in '
                               "scripts/snapdragon/run.py of that release.")
    return settings


def script_conditions(command):
    """The same two values for the record, read from the command that ran (its environment in front): a lab job can be written
    into records long after it was planned, when the registry may say something else."""
    poll = re.search(r"(?:^| )GGML_HEXAGON_OPPOLL=(\d+) ", command)
    return {"threads": int(re.search(r" -t (\d+) ", command)[1]), "hexagonOpPoll": int(poll[1]) if poll else "engine default"}


def snapdragon_cpu(console, binname, tests):
    """(conditions, flags) of a CPU row's launch of a Snapdragon build: no device was named, and what the engine says of it. An
    engine that names another place than the CPU gets the flag. One that says nothing does not: the record then says "not known"
    (backendNotKnown) and has no backendRegistered."""
    lines, stayed = parsers.llama_cpu_only(console, binname, tests)
    said = {"ggmlDevice": "none", "nGpuLayers": 0}
    if stayed is None:
        return {**said, "backendNotKnown": "the engine's log does not say where its weights and its graphs lie"}, []
    return {**said, "backendRegistered": lines}, [] if stayed else ["backend-not-registered"]


# the launched tool -> (engine, the pins field of its sha256); any other tool is a llama.cpp one
KEY_BY_BIN = {"litert_lm_main": ("litert-lm", "litert_lm_main_sha256"),
              "litert_lm_advanced_main": ("litert-lm", "litert_lm_advanced_main_sha256"),
              "litert_lm_endurance_main": ("litert-lm", "litert_lm_endurance_main_sha256"),
              "llama-cli": ("llama.cpp", "llama_cli_sha256"),
              "llama-bench": ("llama.cpp", "llama_bench_sha256"),
              "llama-server": ("llama.cpp", "llama_server_sha256"),
              f"{ORTGENAI_FOLDER}/ortgenai_run": ("onnxruntime-genai", "ortgenai_run_sha256"),
              f"{ORTGENAI_FOLDER}/model_benchmark": ("onnxruntime-genai", "model_benchmark_sha256")}


def pin_key(binname):
    """(engine, pins field) of the tool a launch runs (KEY_BY_BIN)."""
    return KEY_BY_BIN.get(binname) or ("llama.cpp", binname.replace("-", "_") + "_sha256")


def observed_engine(binname, pins, serial, engine_dir=None):
    """Stamp the OBSERVED on-device binary, matched by sha256 against the pins
    registry — never 'the newest pin' (registry/witness rule: the binary that
    is on the device is the one that measured the row; during an A/B rehearsal
    two tags alternate on the same device).

    A side build (engine_dir = {ENGINES_DIR}/<tag>, laid out as SIDE_DIRS says) must
    match its pin's so_files as well: there the engine is the shared libs (llama.cpp's
    tool is a 7 KB launcher; LiteRT-LM's NPU path runs in the Qualcomm dispatch and QNN
    libraries), so a lib that differs from the pin stamps 'unknown' whatever the tool
    says. A side build that is not on the device stops the cell before any launch.

    llama.cpp's flat build is read the same way since 2026-10-19: from b10903 on the
    release's CPU asset ships the tools as 7 KB launchers too, and b11721's are
    byte-identical to b10903's, so a pin's so_files (beside the tools in {DEV_DIR}) tell
    the builds apart. Every entry whose tool sha matches is tried, its libs hashed in one
    pass; the first whose libs all match is the stamp, none -> 'unknown' naming each
    candidate's unmatched libs. An entry without so_files matches on the tool alone (b8999:
    the tools carry the engine)."""
    engine, field = pin_key(binname)
    if binname.startswith("executorch-"):
        out = executorch_binary_on_device(binname, serial)
    elif not engine_dir:
        out = adb(["shell", f"sha256sum {DEV_DIR}/{binname}"], serial)
    else:
        path = side_path(engine_dir, SIDE_DIRS[engine][0], binname)
        out = adb(["shell", f"sha256sum {path} 2>&1 || true"], serial)
        if not out.split() or len(out.split()[0]) != 64:
            raise SystemExit(f"{path} is not on the device ({out.strip()!r}) — push the side "
                             "build first (android/README.md, 'Side builds')")
    sha = out.split()[0]
    if binname.split("/")[0].startswith("executorch-"):
        # executorch: the tag's pin holds one sha per runner and build, <runner>_sha256 for
        # the XNNPACK build and <runner>_<backend>_sha256 for executorch-<tag>-<backend>/
        build_dir, runner = binname.split("/", 1)
        backend = next((b for b in EXECUTORCH_BACKENDS if build_dir.endswith("-" + b)), "")
        field = f"{runner}_{backend}_sha256" if backend else f"{runner}_sha256"
        for tag, entry in pins.get("executorch", {}).items():
            if entry.get(field) == sha:
                return tag, sha
        return f"unknown (on-device {binname} sha unmatched in android/engine-pins.json)", sha
    matched = [(tag, entry) for tag, entry in pins.get(engine, {}).items() if entry.get(field) == sha]
    with_libs = bool(engine_dir) or engine in ("onnxruntime-genai", "llama.cpp")
    paths = {}
    for tag, entry in matched:
        for name in (entry.get("so_files") or {}) if with_libs else ():
            # a side build's pinned libs sit where SIDE_DIRS says; the ORT GenAI runtime
            # dir holds them beside ortgenai_run, llama.cpp's flat build beside its tools
            # (the engine is the libraries there too)
            paths[(tag, name)] = (side_path(engine_dir, SIDE_DIRS[engine][1], name) if engine_dir
                                  else f"{DEV_DIR}/{name}" if engine == "llama.cpp"
                                  else f"{DEV_DIR}/{os.path.dirname(binname)}/{name}")
    on_device = {}
    if paths:
        got = adb(["shell", "sha256sum " + " ".join(sorted(set(paths.values()))) + " 2>&1 || true"], serial)
        on_device = {parts[1]: parts[0] for parts in
                     (line.split() for line in got.splitlines()) if len(parts) == 2}
    misses = []
    for tag, entry in matched:
        libs = (entry.get("so_files") or {}) if with_libs else {}
        bad = [name for name in sorted(libs) if on_device.get(paths[(tag, name)]) != libs[name]]
        if not bad:
            return tag, sha
        misses.append(f"on-device {tag} {binname} with lib {', '.join(bad)}")
    if misses:
        return f"unknown ({'; '.join(misses)} unmatched in android/engine-pins.json)", sha
    return f"unknown (on-device {binname} sha unmatched in android/engine-pins.json)", sha


def prompt_model_path(model, native_prompt):
    """Use a second link to the same bytes. LiteRT-LM keys its weights on the path (side_model_path)."""
    return model + "_prompt-text.litertlm" if native_prompt == "text" else model


def side_model_path(engine_dir, model_dev):
    """The path a LiteRT-LM cpu / gpu side build reads the model through: a link in the build's
    own dir to the pushed copy in {DEV_DIR}/models. LiteRT-LM names its caches after the model
    path (<path>_<mtime>_<size>_mldrift_program_cache.bin and the GPU weight cache, or
    <path>_<mtime>_<size>.xnnpack_cache, beside it: ExecutorSettingsBase::GetProgramCacheFile /
    GetWeightCacheFile, v0.19.0). In the v0.19.0 source
    the GPU delegate's serialized programs are keyed by the file's basename, mtime and size and
    the delegate options' fingerprint, nothing that names the accelerator build (ML Drift
    delegate_kernel.cc ComputeOptionsFingerprint; the prebuilt accelerator's own key is not
    readable). Read through the flat path, a side build would load and overwrite the flat
    build's caches of the same file (2026-11-03: the v0.19.0-pregpu build beside the flat
    v0.19.0 one, same commit, another GPU accelerator); through the link, each build keeps its
    own caches beside its link, and the model bytes are the same file."""
    return f"{engine_dir}/models/{os.path.basename(model_dev)}"


def side_path(engine_dir, sub, name):
    """A file of a side build on the device: <engine_dir>/<sub>/<name>, or flat."""
    return f"{engine_dir}/{sub}/{name}" if sub else f"{engine_dir}/{name}"


def own_npu_bundle(sha):
    """An own NPU export's facts by the file's sha256 (OWN_NPU_BUNDLES) ->
    (model.quantization label or None, conditions.contextTokens): "aot-fixed-<n>" = the KV
    cache the export fixed. An unknown export gets no label here (guess_quant then says
    'unrecorded') and a cache length marked unrecorded."""
    entry = OWN_NPU_BUNDLES.get(measured_files.model_sha256(sha))
    if not entry:
        return None, "aot-fixed (cache length unrecorded)"
    return entry["quantization"], f"aot-fixed-{entry['cacheTokens']}"


KNOWN_HASHES = os.path.join(ROOT, "logs", "file-hashes")


def sha256_file(path):
    """The sha256 of a file of this host. A large file is read once: every launch asks for the hash of its model file, and a
    read of that size waits until no measurement of this computer runs (host_stage), while the phone lies idle. The hash is
    kept under the file's identity: its device and inode, its size and both of its times to the nanosecond. So a file that
    was written again, replaced or touched in any way is read again. A hash that cannot be kept only costs the next read."""
    info = os.stat(path)
    if info.st_size < MIN_TRANSFER:
        return _read_sha256(path, info.st_size)
    name = "-".join(str(n) for n in (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns))
    note = os.path.join(KNOWN_HASHES, name)
    try:
        with open(note, encoding="utf-8") as fh:
            known = fh.read().split()
        if known and is_sha256(known[0]):
            return known[0]
    except (OSError, ValueError):
        pass
    digest, after = _read_sha256(path, info.st_size), os.stat(path)
    same = all(getattr(after, k) == getattr(info, k) for k in ("st_dev", "st_ino", "st_size", "st_mtime_ns", "st_ctime_ns"))
    if same and is_sha256(digest):
        part = f"{note}.{os.getpid()}"
        try:
            os.makedirs(KNOWN_HASHES, exist_ok=True)
            with open(part, "w", encoding="utf-8") as fh:
                fh.write(f"{digest} {os.path.basename(path)}\n")
            os.replace(part, note)
        except OSError as e:
            report(f"phone host hash {os.path.basename(path)}: not kept for the next launch ({e.strerror})")
    return digest


def _read_sha256(path, size):
    with host_stage(f"hash {os.path.basename(path)}", size):
        return ortgenai_recipe.sha256(path)


def hub_files(model_id, revision=None):
    """Best-effort source sizes for download marks and the cache size check."""
    try:
        from huggingface_hub import HfApi
        return HfApi().model_info(model_id, revision=revision, files_metadata=True).siblings
    except Exception:
        return []  # Offline use of cached files is supported.


def hub_copy(model_id, entry):
    """This host's whole copy of the content the Hub names now for a file (its entry in hub_files), whatever snapshot of
    the cache holds it; None when it is not here or the Hub gives no sha256."""
    sha = getattr(getattr(entry, "lfs", None), "sha256", None)
    found = measured_files.find(model_id, entry.rfilename, sha256=sha, size=entry.size) if sha else None
    return found.path if found and found.state == measured_files.HERE else None   # never one whose hash is not known


def bytes_to_fetch(model_id, entry):
    """What a download of this Hub file moves: 0 when the host cache holds the blob the Hub names
    now (same sha256, whole), else its size; None when the Hub gives no size."""
    return 0 if hub_copy(model_id, entry) else entry.size


def download_model_file(model_id, name, size, **kwargs):
    """size: the bytes the download is expected to move, None = unknown."""
    from huggingface_hub import hf_hub_download
    if size is None and os.environ.get(WAIT_TOOL):
        report(f"phone host download {name}: source size unavailable")
    with host_stage(f"download {name}", size):
        return hf_hub_download(model_id, name, **kwargs)


def measured_model(model_id, name, revision, window):
    """The copy of a file whose content is known before the Hub is asked: the one models/measured-files.json names, the one
    of `revision`, or, inside the no-send window, the one this host has -> (its path, its sha256). Outside the window a
    copy this host lacks is downloaded at the commit that has it. SystemExit when there is none, or when its bytes are
    not the measured ones."""
    found = measured_files.find(model_id, name, revision)
    if found.path is None and window:
        raise SystemExit(f"no-send window {window}: {model_id} {name} is not in this host's Hub cache: "
                         f"neither downloaded nor sent ({measured_files.public(found.why)})")
    if found.path is None:
        at = revision or found.want["revision"]
        download_model_file(model_id, measured_files.hub_name(name, revision), found.want and found.want["bytes"], revision=at,
                            **({"force_download": True} if found.state == measured_files.CUT else {}))
        found = measured_files.find(model_id, name, revision)
        if found.path is None:
            raise SystemExit(f"{model_id} {name}, fetched at {at}: {measured_files.public(found.why)}")
    if found.why:
        print(f"{model_id} {name}: {found.why}", file=sys.stderr)
    try:
        return found.path, measured_files.check_sha256(found, sha256_file)
    except ValueError as e:
        raise SystemExit(str(e))


def ensure_model(model_id, file_hint, runtime, serial, revision=None):
    """HF-download (host cache) then adb-push once; returns (device_path, local_path).

    file= is REQUIRED when the repo holds more than one artifact: the quant
    variant is part of arm identity, and the Android arm must run the same
    file the iOS catalog pins (ModelCatalog primaryFile) — picking one by
    sort order would silently measure a different recipe.
    """
    # file= may be a LOCAL PATH (side-loaded artifact — e.g. a conversion that
    # is not published on HF, like the litert-local LFM/MiniCPM bundles): push
    # it directly, no download. Everything else resolves through the HF hub.
    if file_hint and os.path.exists(os.path.expanduser(file_hint)):
        local = os.path.expanduser(file_hint)
        dev_path = f"{DEV_DIR}/models/{device_name(model_id, runtime, file_hint)}"
        push_verified(local, dev_path, serial)
        return dev_path, local
    from huggingface_hub import list_repo_files
    if file_hint:
        fname = file_hint
    else:
        files = list_repo_files(model_id)
        ext = ".litertlm" if runtime.startswith("litert-lm") else ".gguf"
        cands = [f for f in files if f.endswith(ext)]
        if len(cands) != 1:
            raise SystemExit(
                f"{model_id} holds {len(cands)} {ext} artifacts — pass file= in the "
                f"cell (match the iOS ModelCatalog primaryFile):\n  " + "\n  ".join(sorted(cands)))
        fname = cands[0]
    dev_path = f"{DEV_DIR}/models/{device_name(model_id, runtime, fname)}"
    window = no_send_window()
    if window or revision or measured_files.recorded(model_id, fname):
        # The Hub is not asked for a newer file. The record or the row says which content is measured, and a file
        # replaced on the Hub under the same name must not change it. In the window nothing can be sent either: the run
        # measures the version this host sent (cell_copies names the same one).
        local, sha = measured_model(model_id, fname, revision, window)
        push_verified(local, dev_path, serial, want_sha=sha)
        return dev_path, local
    if os.environ.get(WAIT_TOOL):
        entry = next((f for f in hub_files(model_id) if f.rfilename == fname), None)
        declared = entry.size if entry else None
        local = (hub_copy(model_id, entry) if entry else None) or download_model_file(model_id, fname, declared)
    else:
        local = download_model_file(model_id, fname, None)
        declared = next((f.size for f in hub_files(model_id) if f.rfilename == fname), None)
    # Guard against cache poisoning: a DIFFERENT downloader's interrupted
    # attempt can leave a truncated blob that hf_hub_download then trusts
    # (measured: 188 MB of a 1833 MB .litertlm, planted by the Mac app's
    # HubBridge — both platforms then failed on 'bad magic' / engine-create,
    # which read as an engine incompatibility until the size was checked).
    if declared and os.path.getsize(local) != declared:
        print(f"cached {fname} is {os.path.getsize(local)} bytes, HF declares "
              f"{declared} — re-downloading (poisoned cache)", file=sys.stderr)
        local = download_model_file(model_id, fname, declared, force_download=True)
        if os.path.getsize(local) != declared:
            raise SystemExit(f"{fname}: size still mismatched after re-download")
    push_verified(local, dev_path, serial)
    return dev_path, local


def device_name(model_id, runtime, file_hint):
    """The name one cells row's model has under {DEV_DIR}/models/: <repo>_<file>, or for a file= that is a host path its
    base name (an ExecuTorch .pte always is one), for an ONNX Runtime GenAI folder the folder's last name."""
    tail = file_hint.rstrip("/")
    if runtime in ("onnxruntime-genai", "executorch") or os.path.exists(os.path.expanduser(file_hint)):
        tail = os.path.basename(tail)
    return f"{model_id.replace('/', '_')}_{tail}"


def device_prefix(model_id, runtime, file_hint):
    """What everything of one cells row's model on the phone begins with, under models/ (its first path part): the file
    with its .sha256 marker and engine caches beside it, an ONNX Runtime GenAI folder, an ExecuTorch export with its
    tokenizer and prompts. The storage steps of the dashboard job keep and delete by it."""
    name = device_name(model_id, runtime, file_hint).split("/", 1)[0]
    return name[:-len(".pte")] if runtime == "executorch" and name.endswith(".pte") else name


def host_copy(repo, name, revision=None):
    """The path of this host's copy of the file a row measures (measured_files.find: by content, whatever snapshot of
    the Hub cache holds it), None when this host has none. No network."""
    return measured_files.find(repo, name, revision).path


# one model file a cells row needs on the phone: its path there, its device_prefix, this host's copy of it (None: none),
# that copy's sha256 (None: not known without reading the file) and, with no copy, why not
Copy = collections.namedtuple("Copy", "path prefix local sha why", defaults=("",))


def cell_copies(model_id, runtime, file_hint, revision=None, repo=None):
    """Every model file one cells row needs on the phone, named, found and checked as this runner does it before a launch
    -> [Copy]: ensure_model's one file; an ExecuTorch export's .pte (parsers.executorch_inputs, under ET_MODEL_DIR); each
    file of an ONNX Runtime GenAI folder (its registered member list: this runner runs no unregistered folder). What is
    on this host only: no network, no file read whole. `repo`: the Hub repo when it is not the model id. A row whose
    files cannot be told here gives a Copy with no local file."""
    if not file_hint:
        name = f"{model_id.replace('/', '_')}_?"   # the Hub's file list would name it
        return [Copy(f"{DEV_DIR}/models/{name}", name, None, None)]
    path = f"{DEV_DIR}/models/{device_name(model_id, runtime, file_hint)}"
    prefix = device_prefix(model_id, runtime, file_hint)
    if runtime == "onnxruntime-genai":
        return _ortgenai_copies(path, prefix, model_id, file_hint, revision, repo or model_id)
    if runtime == "executorch":
        return _executorch_copies(path, prefix, file_hint)
    local = os.path.expanduser(file_hint)
    if not os.path.exists(local):
        local = host_copy(repo or model_id, file_hint, revision)
    if local is None:
        return [Copy(path, prefix, None, None, measured_files.find(repo or model_id, file_hint, revision).why)]
    return [Copy(path, prefix, local, hub_blob_sha(local))]


def lacks(model_id, runtime, file, revision=None, repo=None):
    """What a row lacks on this computer, in the words of a CELL_NO_FILE line of SKIPPED.txt, "<repo> <file>[@<commit>][ (<why>)]"; None
    when its files are here, or cannot be told without the Hub (cell_copies). The line is published: measured_files.public."""
    why = next((c.why for c in cell_copies(model_id, runtime, file, revision, repo) if not c.local and c.why), None)
    if why is None:
        return None
    at = revision or (measured_files.recorded(repo or model_id, file) or {}).get("revision")
    return (f"{repo or model_id} {file}" + ("/*" if runtime == "onnxruntime-genai" else "") + (f"@{at}" if at else "")
            + (f" ({measured_files.public(why)})" if why != measured_files.ABSENT else ""))


def over_limit(model_id, runtime, file, revision, key, backend=None, repo=None, night=False, checked_sha=None):
    """Why the phone `key` (its name in the schedule) does not get a row's model file, in words, or "" (validate_cells.over_limit:
    the phone can go down with it). The size is that of the file on this host, a folder's files together, else the one on record
    (validate_cells.phone_sizes); a size nobody knows yet is asked for again when the file is here (main). A phone without a
    limit in models/tracked-models.json takes every file, one that is not in the schedule too. A file above the limit goes on
    when the week's table or this host's names it for this phone, engine and processor. The host can keep it to the day
    (phone_settings.let_through; `night`: for a run at night, not for now)."""
    limits = validate_cells.phone_limits()
    if key not in limits or not file:
        return ""
    copies = cell_copies(model_id, runtime, file, revision, repo)
    size = (sum(os.path.getsize(c.local) for c in copies) if all(c.local for c in copies)
            else validate_cells.file_bytes(model_id, file, validate_cells.phone_sizes()))
    why = validate_cells.over_limit(file, size, key, limits) if size else ""
    if why and len(copies) == 1:
        copy = copies[0]
        sha = checked_sha or copy.sha
        if copy.local:
            go, words = phone_settings.let_through(key, runtime, backend or "cpu", os.path.basename(copy.path), size, sha, night)
            if go or words:
                return "" if go else why + words
        # Before the download only the size may be known. At launch push_verified has checked the copy on the phone.
        if validate_cells.let_through(size_exceptions(), key, runtime, backend, f"{model_id}/{file}", size, sha):
            return ""
    return why


def ortgenai_folder_here(model_id, folder, revision, repo=None):
    """(the folder of this host's Hub cache an ONNX row uses, {name: registered entry} of its files). The folder is the
    commit's own, or, when that lacks a registered file, another commit's that has them all with the same bytes. The
    plan and the launch both ask here, so a folder the plan has seen is the one the launch opens."""
    entry = next((e for e in ortgenai_recipe.load_registry().get("recipes", [])
                  if (e.get("model_id"), e.get("folder"), e.get("revision")) == (model_id, folder, revision)), None)
    files = (entry or {}).get("files") or {}
    own = os.path.join(measured_files.repo_dir(repo or model_id), "snapshots", revision or "-", folder)
    if files and not all(os.path.isfile(os.path.join(own, n)) for n in files):
        for top in measured_files.snapshots(repo or model_id):
            if all(measured_files.holds(os.path.join(top, folder), n, want) for n, want in files.items()):
                return os.path.join(top, folder), files
    return own, files


def _ortgenai_copies(path, prefix, model_id, folder, revision, repo):
    local, files = ortgenai_folder_here(model_id, folder, revision, repo)
    if folder.startswith(("/", "~")):
        local = os.path.expanduser(folder)
    elif not revision:
        local = None
    names = {n: f.get("sha256") for n, f in files.items()}
    if not names and local and os.path.isdir(local):
        names = {n: None for n in sorted(os.listdir(local))}
    if not names:
        return [Copy(path, prefix, None, None)]
    out = []
    for n, sha in sorted(names.items()):
        entry = os.path.join(local, n) if local else None
        real = os.path.realpath(entry) if entry and os.path.isfile(entry) else None
        out.append(Copy(f"{path}/{n}", prefix, real, sha or (hub_blob_sha(entry) if real else None),
                        "" if real else measured_files.ABSENT))
    return out


def _executorch_copies(path, prefix, pte_file):
    pte = os.path.expanduser(pte_file)
    if not os.path.isabs(pte):
        pte = os.path.join(EXECUTORCH_MODEL_DIR, pte)
    recipe = {}
    try:
        with open((pte[:-len(".pte")] if pte.endswith(".pte") else pte) + ".recipe.json", encoding="utf-8") as fh:
            recipe = json.load(fh)
    except (OSError, ValueError):
        pass
    sha = recipe.get("pte_sha256") if isinstance(recipe, dict) else None
    return [Copy(path, prefix, pte if os.path.isfile(pte) and sha else None, sha,
                 "" if os.path.isfile(pte) else measured_files.ABSENT)]


# dev_path -> the sha256 push_verified checked the phone holds there (this process): the
# record's model.sha256 (main)
DEVICE_SHA = {}


is_sha256 = measured_files.is_sha256


def hub_blob_sha(local):
    """The sha256 a Hugging Face hub-cache LFS blob is named by (models--*/blobs/<sha256>), read from
    the links to it (measured_files.blob_sha256); None for any other file (a side-loaded artifact, a
    small file whose blob is named by its git sha1, a file of the store all repos share when no blob
    of a repo names it).
    Hashing on every launch can stall a slow host disk. The phone still verifies pushed bytes."""
    return measured_files.blob_sha256(local)


def device_file_state(dev_path, serial):
    """One shell: the file's (size, mtime) on the phone, None when it is absent, and its
    sha256 marker <dev_path>.sha256 ("<size> <mtime> <sha256>", written by push_verified
    only) as (size, mtime, sha256), None when absent or unreadable."""
    return parse_file_state(adb(
        ["shell", f"stat -c '%s %Y' {dev_path} 2>/dev/null; cat {dev_path}.sha256 2>/dev/null; true"],
        serial).splitlines())


def parse_file_state(lines):
    """device_file_state's (stat, marker) from what its two commands print."""
    stat = marker = None
    for line in lines:
        parts = line.split()
        if len(parts) == 2 and stat is None and all(p.isdigit() for p in parts):
            stat = (int(parts[0]), int(parts[1]))
        elif len(parts) == 3 and parts[0].isdigit() and parts[1].isdigit() and is_sha256(parts[2]):
            marker = (int(parts[0]), int(parts[1]), parts[2])
    return stat, marker


def device_sha256(dev_path, serial):
    """The phone's sha256sum of one file (the whole file is read), None when it prints none."""
    out = adb(["shell", f"sha256sum {dev_path} 2>/dev/null; true"], serial, timeout=900).split()
    return out[0] if out and is_sha256(out[0]) else None


def device_bytes(dev_path, serial):
    """The phone's byte count of one file (the record's model.bytes), None when stat prints
    no number."""
    out = adb(["shell", f"stat -c %s {dev_path}"], serial).strip()
    return int(out) if out.isdigit() else None


RESERVATION_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


def parse_reservation(value):
    """BENCH_RESERVATION "<startedAt>/<endedAt>", each like 2026-12-11T14:00:00Z, ->
    {"startedAt", "endedAt"} (conditions.deviceReservation); None when value is None (the
    variable is unset). ValueError for anything else, an end not after its start included."""
    if value is None:
        return None
    parts = value.split("/")
    try:
        times = [datetime.datetime.strptime(part, RESERVATION_FORMAT) for part in parts]
        valid = (len(times) == 2 and times[0] < times[1]
                 and [t.strftime(RESERVATION_FORMAT) for t in times] == parts)
    except ValueError:
        valid = False
    if not valid:
        raise ValueError(f"BENCH_RESERVATION {value!r}: expected <startedAt>/<endedAt> in UTC, like "
                         "2026-12-11T14:00:00Z/2026-12-11T16:00:00Z, the end after the start")
    return {"startedAt": parts[0], "endedAt": parts[1]}


def load_accuracy_witness(path):
    """BENCH_ACCURACY_WITNESS: the JSON file {"reference_model_sha256": <64 hex>, "scores":
    {<model sha256>: {"yardstick": str, "score": int, "n": int}}} -> that object. ValueError
    when it cannot be read or is not of this form (n > 0, 0 <= score <= n)."""
    def check(test, why):
        if not test:
            raise ValueError(f"BENCH_ACCURACY_WITNESS {path!r}: {why}")

    try:
        with open(path) as fh:
            witness = json.load(fh)
    except (OSError, ValueError) as e:
        check(False, f"{type(e).__name__}: {e}")
    check(isinstance(witness, dict), "not a JSON object")
    reference = witness.get("reference_model_sha256")
    check(isinstance(reference, str) and is_sha256(reference),
          "reference_model_sha256 is not 64 lowercase hex digits")
    scores = witness.get("scores")
    check(isinstance(scores, dict), "scores is not an object")
    for sha, entry in scores.items():
        check(is_sha256(sha), f"scores key {sha!r} is not 64 lowercase hex digits")
        check(isinstance(entry, dict), f"scores[{sha}] is not an object")
        yardstick, score, n = (entry.get(k) for k in ("yardstick", "score", "n"))
        check(isinstance(yardstick, str) and yardstick.strip(), f"scores[{sha}].yardstick is not a name")
        check(type(score) is int and type(n) is int and n > 0 and 0 <= score <= n,
              f"scores[{sha}]: score and n must be integers with n > 0 and 0 <= score <= n")
    return witness


def record_accuracy(witness, model_sha):
    """The record's accuracy block for the model of this sha256, None when no witness file was
    given or it holds no score for that model."""
    entry = witness["scores"].get(model_sha) if witness else None
    if entry is None:
        return None
    return {"reference_model_sha256": witness["reference_model_sha256"],
            **{k: entry[k] for k in ("yardstick", "score", "n")}}


def no_send_window(now=None):
    """BENCH_NO_SEND_WINDOW ("HH:MM-HH:MM", a window past midnight wraps) -> that text while `now` is inside it, else
    None (unset or malformed: None)."""
    w = os.environ.get("BENCH_NO_SEND_WINDOW", "")
    m = re.fullmatch(r"(\d\d):(\d\d)-(\d\d):(\d\d)", w.strip())
    if not m:
        return None
    now = now or datetime.datetime.now()
    a, b, t = int(m[1]) * 60 + int(m[2]), int(m[3]) * 60 + int(m[4]), now.hour * 60 + now.minute
    inside = (a <= t < b) if a <= b else (t >= a or t < b)
    return w.strip() if inside else None


def send_until(now=None):
    """(epoch seconds, words) by which a copy sent to the phone must have arrived, (None, "") when nothing bounds it: the
    next start of the no-send window, and BENCH_SEND_BY (epoch seconds: the end of the evening step's own time)."""
    now = now or datetime.datetime.now()
    out = (None, "")
    m = re.fullmatch(r"(\d\d):(\d\d)-(\d\d):(\d\d)", os.environ.get("BENCH_NO_SEND_WINDOW", "").strip())
    if m:
        start = now.replace(hour=int(m[1]), minute=int(m[2]), second=0, microsecond=0)
        if start <= now:
            start += datetime.timedelta(days=1)
        out = (start.timestamp(), f"no-send window {m[0]}")
    try:
        by = float(os.environ.get("BENCH_SEND_BY") or "nan")
    except ValueError:
        by = float("nan")
    if by == by and (out[0] is None or by < out[0]):
        out = (by, f"the send's time is up at {datetime.datetime.fromtimestamp(by):%H:%M}")
    return out


# what the phone holds of a copy this host would send (copy_state)
HELD, ABSENT, OTHER, UNHASHED, NO_HOST = "held", "absent", "another version", "not checked", "no copy on this host"


def copy_state(stat, marker, want_sha):
    """device_file_state's answer against the sha256 this host's copy has: HELD (the marker describes this very file and
    names that sha), OTHER (it names another), UNHASHED (the file is there, no marker describes it: only the phone's own
    sha256sum tells), ABSENT."""
    if stat is None:
        return ABSENT
    if marker is None or marker[:2] != stat:
        return UNHASHED
    return HELD if marker[2] == want_sha else OTHER


def settle_copy(dev_path, serial, want_sha, stat, marker):
    """copy_state, an UNHASHED file hashed on the phone, once: its marker is written with the hash that was found, so a
    copy with other bytes reads as another version from then on, also where nothing is hashed (phone_states)."""
    state = copy_state(stat, marker, want_sha)
    if state == UNHASHED:
        found = device_sha256(dev_path, serial)
        if found is None:
            return OTHER
        adb(["shell", f"echo '{stat[0]} {stat[1]} {found}' > {dev_path}.sha256"], serial)
        return HELD if found == want_sha else OTHER
    return state


def read_files_command(paths):
    """One shell that says of each file its size and mtime and its sha256 marker. Every part of it is a file tool with the
    file's name behind it (no loop, no variable): an `adb` in front of the real one that guards a shared phone reads a part
    that names a model file in any other way as an engine start, and refuses it."""
    return "; ".join([f"echo {shlex.quote('@ ' + p)}; stat -c '%s %Y' {shlex.quote(p)} 2>/dev/null; "
                      f"cat {shlex.quote(p + '.sha256')} 2>/dev/null" for p in paths] + ["echo '@ end'"])


def phone_states(copies, serial, settle=False):
    """[(Copy, state)] for cell_copies' files, by the rule push_verified follows: a copy that is HELD is not sent, any
    other is. NO_HOST: this host has no copy, so the runner can neither check nor send one without a download. The files
    are read in one shell. `settle`: hash what no marker describes (the whole file is read on the phone, as the first
    launch would: only while the phone is the caller's)."""
    paths = list(dict.fromkeys(c.path for c in copies))
    out = adb(["shell", read_files_command(paths)], serial, retries=1) if paths else "@ end"
    files, name = {}, None
    for line in out.splitlines():
        if line.startswith("@ "):
            name = line[2:].strip()
            files[name] = []
        elif name is not None:
            files[name].append(line)
    if "end" not in files or any(p not in files for p in paths):
        raise RuntimeError("the phone's model files could not be read")
    states = []
    for c in copies:
        if c.local is None:
            states.append((c, NO_HOST))
            continue
        stat, marker = parse_file_state(files[c.path])
        if stat is not None and stat[0] != os.path.getsize(c.local):
            states.append((c, OTHER))   # another version, or the part of a send that was stopped
        elif settle and stat is not None:
            states.append((c, settle_copy(c.path, serial, c.sha or sha256_file(c.local), stat, marker)))
        else:
            states.append((c, copy_state(stat, marker, c.sha) if c.sha or stat is None else UNHASHED))
    return states


def refuse_in_window(local, dev_path):
    """SystemExit while the dashboard job's no-send window is open (BENCH_NO_SEND_WINDOW, docs/dashboard-recurring-job-v1.md
    §13), or past BENCH_SEND_BY: no model file goes from this host to a phone; the copy on the phone stays as it is."""
    window, (by, words) = no_send_window(), send_until()
    if window or (by is not None and by <= time.time()):
        why = f"no-send window {window}" if window else words
        raise SystemExit(f"{why}: {os.path.basename(local)} is not on the phone as this host holds it "
                         f"({dev_path}); not sent")


def push_by(local, dev_path, serial, timeout):
    """`adb push` of a model file, over by send_until(): a push still running then is stopped and not tried again, and
    its part of a file leaves the phone (SystemExit). `timeout` seconds bound it besides, except under BENCH_SEND_BY: the job
    that set it watches the send itself, and does not count the time it holds the send back (dashboard_job.SendTime)."""
    by, words = send_until()
    if by is None:
        adb(["push", local, dev_path], serial, timeout=timeout)
        return
    try:
        adb(["push", local, dev_path], serial, until=by,
            timeout=max(by - time.time(), 1) if os.environ.get("BENCH_SEND_BY") else timeout)
    except subprocess.TimeoutExpired:
        if time.time() < by - 1:
            raise
        adb(["shell", f"rm -f {dev_path}"], serial, retries=1)
        raise SystemExit(f"{words}: the push of {os.path.basename(local)} was not over and was stopped; its part of the "
                         f"file is off the phone ({dev_path})")


def phone_unit(serial):
    """Which single phone (scripts/which_unit.py). The weekly run on one's own phone (BENCH_WEEK_FILES) shows no digest of its serial number."""
    return which_unit.of_number(serial) if os.environ.get("BENCH_WEEK_FILES") else which_unit.of_lab_phone(serial)


def push_verified(local, dev_path, serial, want_sha=None):
    """Push unless the phone already holds the LOCAL BYTES (sha256); returns that sha256,
    the one checked on the phone, and keeps it in DEVICE_SHA for the record.

    The phone's sha256 is cached in <dev_path>.sha256 ("<size> <mtime> <sha256>") and
    trusted while stat still reads that size and mtime; otherwise the phone hashes the file
    once. A size check alone misses changed bytes in a same-size file, such as a
    new chat template. A bare existence check can reuse a partial file after a USB
    drop. want_sha = the host file's sha256 when the caller holds it already. A hub-cache
    blob's is its name (hub_blob_sha), so its bytes are read only to push them."""
    want_sha = want_sha or hub_blob_sha(local) or sha256_file(local)
    if STRICT_SMOKE:
        want = os.path.getsize(local)
        have = subprocess.run(["adb"] + (["-s", serial] if serial else []) +
                              ["shell", f"stat -c %s {dev_path}"],
                              capture_output=True, text=True, errors="replace",
                              **({"timeout": 30} if os.environ.get("BENCH_SITTING") == "1" else {}))
        if have.returncode or have.stdout.strip() != str(want):
            raise SystemExit(f"strict smoke requires pre-staged matching model: {dev_path}")
        if adb(["shell", f"sha256sum {dev_path}"], serial).split()[0] != want_sha:
            raise SystemExit(f"strict smoke model hash mismatch: {dev_path}")
        DEVICE_SHA[dev_path] = want_sha
        return want_sha
    if settle_copy(dev_path, serial, want_sha, *device_file_state(dev_path, serial)) == HELD:
        DEVICE_SHA[dev_path] = want_sha
        return want_sha
    refuse_in_window(local, dev_path)
    size = os.path.getsize(local)
    print(f"pushing {os.path.basename(local)} ({size >> 20} MB) …", file=sys.stderr)
    with host_stage(f"push {os.path.basename(local)}", size):
        # read again here: the stage before it can wait for hours for this host's measurement window
        refuse_in_window(local, dev_path)
        adb(["shell", "mkdir", "-p", os.path.dirname(dev_path)], serial)
        # A real (re)push means the engine caches that lived beside the old copy
        # are gone or stale, so this artifact's firstEver markers must go too —
        # otherwise the next run 1 rebuilds the cache with the marker still saying
        # "built" and pools as speed. The old copy's engine caches
        # (<file>_<mtime>_<size>…, what dashboard_job.android_drop deletes too) and its
        # sha256 marker go with them.
        adb(["shell", f"rm -f {dev_path}.sha256 {dev_path}_* "
                      f"{DEV_DIR}/markers/{os.path.basename(dev_path)}.*.cachebuilt"], serial)
        push_by(local, dev_path, serial, 1800)
    have = device_sha256(dev_path, serial)
    stat, _ = device_file_state(dev_path, serial)
    if have != want_sha or not stat:
        raise SystemExit(f"push verification failed: device sha256 {have}, local {want_sha} "
                         f"({dev_path}) — check the USB connection")
    adb(["shell", f"echo '{stat[0]} {stat[1]} {want_sha}' > {dev_path}.sha256"], serial)
    DEVICE_SHA[dev_path] = want_sha
    return want_sha


# one engine build in a folder of its own on the phone (a row's engine-build=, or an ExecuTorch tag and backend): its engine
# and its label in the registry (android/engine-pins.json), its folder on the phone, and the folder this host keeps it in
SideBuild = collections.namedtuple("SideBuild", "engine label path local")


def side_build(tool):
    """The SideBuild a tool on the phone belongs to, from the tool's path there."""
    folder, rest = tool[len(DEV_DIR) + 1:].split("/", 1)
    if folder == ORTGENAI_FOLDER:
        label = load_pins().get("android_pins", {}).get("onnxruntime-genai", "")
        return SideBuild("onnxruntime-genai", label, f"{DEV_DIR}/{folder}", os.path.join(ANDROID_BIN_DIR, folder))
    if folder != "engines":     # executorch-<tag>[-<backend>]/<runner> (executorch_binname)
        label = folder.removeprefix("executorch-")
        label = next((label[:-len(b) - 1] for b in EXECUTORCH_BACKENDS if label.endswith("-" + b)), label)
        return SideBuild("executorch", label, f"{DEV_DIR}/{folder}", os.path.join(ANDROID_BIN_DIR, folder))
    engine, label = pin_key(os.path.basename(rest))[0], rest.split("/")[0]
    return SideBuild(engine, label, f"{ENGINES_DIR}/{label}",
                     os.path.join(ANDROID_BIN_DIR, ("llama-" if engine == "llama.cpp" else "") + label))


def side_build_pins(build, pins):
    """{name in the build's folder on the phone: sha256} of the files its registry entry names, laid out as SIDE_DIRS says;
    {} when it has none. The endurance driver is left out: its rows run the flat build only."""
    entry = pins.get(build.engine, {}).get(build.label, {})
    if build.engine == "executorch":
        backend = os.path.basename(build.path)[len(f"executorch-{build.label}"):].replace("-", "_")
        return {r: entry[f"{r}{backend}_sha256"] for r in (*EXECUTORCH_RSS_NOTE, *parsers.EXECUTORCH_PASS_PROGRAMS.values())
                if f"{r}{backend}_sha256" in entry}
    tools, libs = SIDE_DIRS[build.engine]
    return {**{os.path.join(tools, os.path.basename(t)): entry[field] for t, (engine, field) in KEY_BY_BIN.items()
               if engine == build.engine and field in entry and t != "litert_lm_endurance_main"},
            **{os.path.join(libs, name): sha for name, sha in (entry.get("so_files") or {}).items()}}


def side_build_files(build, pins):
    """Every file the build's folder on the phone gets -> [Copy]: its path there, this host's file (None: it has none) and
    the registry's sha256 (None: not in its entry). Those are the files of its entry and, for llama.cpp, every other library
    of the release: its tools need them too, and the entry lists only the ones the witness reads. A release that comes in
    one flat folder gets SIDE_DIRS' folders here."""
    names = dict(side_build_pins(build, pins))
    if names and build.engine == "llama.cpp":
        libs = SIDE_DIRS[build.engine][1]
        for so in sorted(glob.glob(os.path.join(glob.escape(build.local), libs, "*.so"))
                         or glob.glob(os.path.join(glob.escape(build.local), "*.so"))):
            names.setdefault(os.path.join(libs, os.path.basename(so)), None)

    def here(name):
        paths = (os.path.join(build.local, name), os.path.join(build.local, os.path.basename(name)))
        return next((p for p in paths if os.path.isfile(p)), None)
    return [Copy(f"{build.path}/{name}", None, here(name), sha) for name, sha in sorted(names.items())]


def missing_programs(build, pins):
    """Paths on the phone of pinned programs absent from this host. Libraries are needed by the whole build."""
    return {c.path for c in side_build_files(build, pins) if not c.local and not c.path.endswith(".so")}


def side_build_problem(build, pins, required=None):
    """Why this host's folder is not that build, in words; None when it has every file of the registry's entry, each with
    the entry's sha256. With required, only those program paths need to be present. Check every file that is here."""
    files = [c for c in side_build_files(build, pins) if c.sha]
    if not files:
        return "android/engine-pins.json has no entry for it"
    if required is not None:
        missing = missing_programs(build, pins)
        files = [c for c in files if c.path not in missing or c.path in required]
    bad = [os.path.basename(c.path) + (" is missing" if c.local is None else " differs from android/engine-pins.json")
           for c in files if c.local is None or sha256_file(c.local) != c.sha]
    return ", ".join(bad) or None


def side_build_witness(tool, serial):
    """What the phone has in place of the build this tool belongs to, as the runner reads it before a launch
    (observed_engine: the tool and the libraries, by sha256), in words; None when it is that build. The tool is on the
    phone."""
    build = side_build(tool)
    in_engines = build.path.startswith(ENGINES_DIR + "/")
    try:
        tag, _ = observed_engine(os.path.basename(tool) if in_engines else tool[len(DEV_DIR) + 1:], load_pins(serial), serial,
                                 build.path if in_engines else None)
    except (SystemExit, OSError, subprocess.SubprocessError) as e:
        return f"could not be read: {e}"
    return None if tag == build.label else tag if tag.startswith("unknown") else f"these are the files of {tag}"


def push_side_build(build, serial):
    """Put the available part of a checked side build on the phone: its files go into a new folder beside the
    final one, the phone's sha256 of each is read back, and one rename gives the folder its name. No file of a folder that
    is there under that name is written over: it gets the files it lacks, the tools last (a build laid before its rows began
    to start another of its tools), and none when one of its pinned files has other bytes. The caller has checked this
    host's copy (side_build_problem) and has the phone. SystemExit when it is not there at the end; the new folder is taken
    away then, or by the next send of the build."""
    part = f"{build.path}.part"
    files = [(c, part + c.path[len(build.path):], c.sha or sha256_file(c.local))
             for c in side_build_files(build, load_pins(serial))]
    # Still check any pinned file already on the phone, even if this host lacks it.

    def there():
        return adb(["shell", f"ls -d {build.path} {part} 2>/dev/null; true"], serial).split()
    laid = build.path in there()
    if laid:
        read = adb(["shell", "sha256sum " + " ".join(c.path for c, _, _ in files) + " 2>/dev/null; true"], serial, timeout=900)
        got = {p[1]: p[0] for p in (line.split() for line in read.splitlines()) if len(p) == 2}
        other = [os.path.basename(c.path) for c, _, _ in files if c.sha and got.get(c.path, c.sha) != c.sha]
        files = [f for f in files if f[0].path not in got]
        if other or not any(c.local for c, _, _ in files):
            raise SystemExit(f"{build.path} is on the phone already" + (f" with other bytes in {', '.join(other)}" if other
                                                                        else "") + ": not written over")
    files = [f for f in files if f[0].local]
    if not files:
        raise SystemExit(f"{build.path} has no files to send")
    try:
        adb(["shell", f"rm -rf {part}"], serial)
        adb(["shell", "mkdir -p " + " ".join(sorted({os.path.dirname(at) for _, at, _ in files}))], serial)
        for c, at, _ in files:
            refuse_in_window(c.local, at)
            push_by(c.local, at, serial, 1800)
        adb(["shell", "chmod 755 " + " ".join(at for _, at, _ in files if not at.endswith(".so"))], serial)
        read = adb(["shell", "sha256sum " + " ".join(at for _, at, _ in files)], serial, timeout=900)
        got = {p[1]: p[0] for p in (line.split() for line in read.splitlines()) if len(p) == 2}
        bad = [os.path.basename(at) for _, at, sha in files if got.get(at) != sha]
        if bad:
            raise SystemExit(f"push verification failed: other bytes on the phone than here: {', '.join(bad)} ({part})")
        if laid:
            moves = [f"mv {at} {c.path}" for c, at, _ in sorted(files, key=lambda f: not f[0].path.endswith(".so"))]
            adb(["shell", " && ".join(["mkdir -p " + " ".join(sorted({os.path.dirname(c.path) for c, _, _ in files})),
                                       *moves, f"rm -rf {part}"])], serial, retries=1)
        else:
            # a folder that was deleted leaves its firstEver markers behind (litert_marker): the caches they speak of are
            # gone, and the first run on this copy builds them again
            adb(["shell", f"rm -f {DEV_DIR}/markers/*.{build.label}.sidecache*.cachebuilt"], serial)
            if build.path not in there():
                adb(["shell", f"mv {part} {build.path}"], serial, retries=1)
        if there() != [build.path]:
            raise SystemExit(f"{build.path} did not get its name")
    except BaseException:
        try:
            adb(["shell", f"rm -rf {part}"], serial, retries=1)
        except (OSError, subprocess.SubprocessError) as e:
            print(f"{part} is still on the phone ({e}); the next send of the build deletes it first", file=sys.stderr)
        raise


def ortgenai_dev_dir(model_id, folder):
    """The device folder one ORT GenAI model folder is pushed to (run_campaign.py removes it
    when the campaign ends): {DEV_DIR}/models/<repo>_<folder name>."""
    return f"{DEV_DIR}/models/{device_name(model_id, 'onnxruntime-genai', folder)}"


def resolve_ortgenai_folder(model_id, folder, revision):
    """onnxruntime-genai file= -> (host folder, {name: {bytes, sha256}}). A path that
    starts with / or ~ is a local (side-loaded) folder; anything else is the folder's
    path inside the HF repo, fetched at `revision` with snapshot_download (that folder
    only, into the host's HF cache)."""
    if folder.startswith(("/", "~")):
        local = os.path.expanduser(folder)
    else:
        if not revision:
            raise SystemExit("onnxruntime-genai: --revision <HF commit> is required for a folder in "
                             "an HF repo (cells revision=)")
        # in the no-send window the folder of this host's cache, as ensure_model: the one the plan named
        cached, declared = bool(no_send_window()), None
        if os.environ.get(WAIT_TOOL) and not cached:
            sizes = [bytes_to_fetch(model_id, f) for f in hub_files(model_id, revision)
                     if f.rfilename.startswith(folder + "/")]
            if sizes and all(isinstance(n, int) for n in sizes):
                declared = sum(sizes)
            else:
                report(f"phone host download {folder}: source size unavailable")
        with host_stage(f"download {folder}", 0 if cached else declared):
            if cached:
                local = ortgenai_folder_here(model_id, folder, revision)[0]
            else:
                from huggingface_hub import snapshot_download
                local = os.path.join(snapshot_download(model_id, revision=revision,
                                                       allow_patterns=[f"{glob.escape(folder)}/*"]), folder)
    if not (os.path.isfile(os.path.join(local, "genai_config.json"))
            and os.path.isfile(os.path.join(local, "model.onnx"))):
        raise SystemExit(f"{local}: not a GenAI folder (genai_config.json and model.onnx expected)")
    return local, ortgenai_recipe.folder_files(local, digest=sha256_file)


def push_ortgenai_folder(local, files, dev_dir, serial):
    """Push every file of the folder on its own, from its resolved path: an HF cache
    snapshot holds symlinks into blobs/, and a directory push carries the links, not the
    bytes (adb walks a pushed directory with lstat; not verified on a device).
    push_verified skips a file the device already holds with the same sha256 and checks the
    sha256 after a push, model.onnx and model.onnx.data included."""
    adb(["shell", "mkdir", "-p", dev_dir], serial)
    for name in files:
        push_verified(os.path.realpath(os.path.join(local, name)), f"{dev_dir}/{name}", serial,
                      want_sha=files[name]["sha256"])


def ortgenai_folder_stays():
    """Whether the folder stays on the phone when the run ends, as other model files do: the operator or the campaign
    keeps it, or a person started the run. The evening may have sent it ahead for the night, and only a run that the
    nightly job's timers started (BENCH_JOB_BY) frees the phone's storage."""
    return os.environ.get("BENCH_ORTGENAI_KEEP_MODEL") == "1" or os.environ.get("BENCH_JOB_BY") not in ("schedule", "by day")


def remove_ortgenai_folder(dev_dir, serial):
    """Free the phone's storage once the folder's runs are done (the 4B folder is 2.9 GB):
    one try, no device-loss retries (a phone that is gone keeps the folder, and the exit is
    not held up by it). run_cell.py calls it when it exits, run_campaign.py when the
    campaign ends."""
    if not dev_dir.startswith(f"{DEV_DIR}/models/") or "/.." in dev_dir:
        raise ValueError(f"refusing to remove {dev_dir}")
    try:
        adb(["shell", "rm", "-rf", dev_dir], serial, retries=1)
        print(f"removed {dev_dir}", file=sys.stderr)
    except Exception as exc:  # noqa: BLE001
        print(f"could not remove {dev_dir}: {exc}", file=sys.stderr)


def ortgenai_folder_threads(folder):
    """The intra-op threads the folder's genai_config.json names, None when it names none."""
    try:
        with open(os.path.join(folder, "genai_config.json")) as fh:
            return json.load(fh)["model"]["decoder"]["session_options"]["intra_op_num_threads"]
    except (OSError, ValueError, KeyError, TypeError):
        return None


def ortgenai_search(folder):
    """The folder's genai_config.json "search" block (the pick model_benchmark leaves to the
    folder), or {"unreadable": <why>}."""
    try:
        with open(os.path.join(folder, "genai_config.json")) as fh:
            return json.load(fh).get("search", {})
    except (OSError, ValueError, AttributeError) as e:
        return {"unreadable": f"{type(e).__name__}: {e}"}


def ortgenai_present(serial, tool="ortgenai_run"):
    out = adb(["shell", f"ls {ORTGENAI_DIR}/{tool} >/dev/null 2>&1 && echo present || echo absent"],
              serial)
    return "present" in out


def engine_sockets(console):
    """{"unix": n, "inet": m[, "other": k]}: the distinct socket fds the sampler saw on the
    engine process, by the /proc/<pid>/net table that lists each one; None when the
    sampler never ticked (the engine exited within its first second)."""
    head = console.split("===ENGINE_OUTPUT===", 1)[0]
    if not any(line.startswith("VmRSS") for line in head.splitlines()):
        return None
    kinds = {}
    for line in head.splitlines():
        parts = line.split()
        if parts[:1] == ["SOCKET"] and len(parts) == 3:
            kinds[parts[1]] = parts[2]
    counts = {"unix": 0, "inet": 0}
    for kind in kinds.values():
        counts[kind] = counts.get(kind, 0) + 1
    return counts


def prompt_file(task, native_prompt=None):
    if native_prompt != "text":
        return os.path.join(ROOT, "prompts", "text", f"{task}.txt")
    from gen_task_prompts import native_text
    data = native_text(int(task.split("-")[-1].split("x")[0])).encode()
    local = os.path.join(tempfile.gettempdir(), f"litert-prompt-{hashlib.sha256(data).hexdigest()}.txt")
    if not os.path.isfile(local) or sha256_file(local) != hashlib.sha256(data).hexdigest():
        with tempfile.NamedTemporaryFile(dir=tempfile.gettempdir(), delete=False) as part:
            part.write(data)
        os.replace(part.name, local)
    return local


def push_prompt(task, serial, native_prompt=None):
    local = prompt_file(task, native_prompt)
    if not os.path.exists(local):
        raise SystemExit(f"no canonical prompt for task {task!r} "
                         "(scripts/gen_task_prompts.py; same-budget rule)")
    dev_path = f"{DEV_DIR}/prompts/{task}.txt"
    # A prompt already on the phone with the same bytes is not pushed again. Where adb
    # transfers wait while another job on the host is measuring, a 48-byte push waited
    # past adb()'s timeout and cost a session its anchor rows (2026-12-20, S26).
    # The hash check is a read-only shell and does not wait.
    present = False
    found = adb(["shell", f"if [ -e {dev_path} ]; then sha256sum {dev_path}; else echo MISSING; fi"], serial)
    if found.strip() != "MISSING":
        if found.split()[:1] == [sha256_file(local)]:
            present = True
        elif STRICT_SMOKE:
            raise SystemExit(f"strict smoke refuses to overwrite prompt: {dev_path}")
    if not present:
        adb(["shell", "mkdir", "-p", f"{DEV_DIR}/prompts"], serial)
        with host_stage(f"push {os.path.basename(local)}", os.path.getsize(local)):
            adb(["push", local, dev_path], serial)
    budget = None
    for line in open(os.path.join(ROOT, "prompts", "text", "budgets.tsv")):
        t, b = line.split("\t")
        if t == task:
            budget = int(b)
    return dev_path, budget


def two_pass_files(task, model, record=None, pair=False):
    """The two files a llama.cpp launch of two passes reads beside the prompt -> {"script": (local, device path),
    "request": (local, device path)}: TWO_PASS_SCRIPT, and the HTTP request made from the task's prompt, kept in the
    host's temporary folder under its sha256."""
    with open(os.path.join(ROOT, "prompts", "text", f"{task}.txt"), encoding="utf-8") as fh:
        body = settings("request", "matrix", fh.read(), thinking=thinking(model, pair), top_1=SAMPLER_TOP_1)
        if record is not None:
            record.update(body.record)
        request = parsers.llama_server_http(body.options)
    local = os.path.join(tempfile.gettempdir(), f"llama-request-{hashlib.sha256(request).hexdigest()}.http")
    if not os.path.isfile(local) or os.path.getsize(local) != len(request):
        part = f"{local}.{os.getpid()}"
        with open(part, "wb") as fh:
            fh.write(request)
        os.replace(part, local)
    return {"script": (os.path.join(ROOT, "android", "bench", TWO_PASS_SCRIPT), f"{DEV_DIR}/{TWO_PASS_SCRIPT}"),
            "request": (local, llama_request_path(f"{DEV_DIR}/prompts/{task}.txt", model, pair))}


def push_two_pass(task, model, serial, record=None, pair=False):
    """two_pass_files on the phone. -> their sha256 for the record's provenance."""
    files = two_pass_files(task, model, record, pair)
    for local, device in files.values():
        push_exact(local, device, serial)
    return {f"{name}Sha256": sha256_file(local) for name, (local, _) in
            (("twoPassScript", files["script"]), ("request", files["request"]))}


def prompt_version(task):
    """The version of a task's prompt text (prompts/text/versions.tsv = scripts/gen_task_prompts.py
    VERSIONS = the Swift task's promptVersion) for the record's conditions.promptVersion; None for a
    task that keeps the text it was born with. The 1K task's text changed under its id on 2026-10-19:
    the summary's prompt_version marks the break (docs/dashboard-cells-v1.md "1K task tail")."""
    for line in open(os.path.join(ROOT, "prompts", "text", "versions.tsv")):
        t, v = line.rstrip("\n").split("\t")
        if t == task:
            return v
    return None


DEFAULT_LLAMA_CTX = 4096  # llama-cli otherwise defaults to the model's TRAINING
# context (Qwen3: 40960) — measured 4.8 GB RSS for a 0.6B Q4 before this pin.

# What every runner tells a model's chat template about thinking, the first match in the model id or file name (any case):
# the way the maker's own template takes when nothing is said (methodology/fairness-rules.md section 1). It is said
# aloud because the runtimes differ when nothing is said: llama-cli and llama-server turn thinking on, a .litertlm file and
# a GGUF can carry a changed template. No match = nothing is said, and all runtimes then send the same text (Qwen3, LFM3).
# Qwen3.5-4B-3D-Coder thinks by itself, but its .litertlm files are closed to it: they always write the empty thought.
THINKING = (("gemma-4", False), ("qwen3.5-0.8b", False), ("qwen3.5-2b", False), ("qwen3.5-4b-3d-coder", False), ("qwen3.5", True),
            ("ornith-1.5", True), ("minicpm5", True))
LITERT_SAYS_NOTHING = ("gemma-4",)  # their files answer at once by themselves; the command stays as it was


def thinking(model, pair=False):
    """True / False = the enable_thinking the chat template of this model gets, None = nothing is said (THINKING). `model` =
    a model id, a file name, or a path on the device, of which only the file name counts. No row with drafter= (`pair`) thinks."""
    if pair:
        return False
    name = (os.path.basename(model) if model.startswith("/") else model).lower()
    return next((value for key, value in THINKING if key in name), None)


def llama_thinking_flags(value):
    """llama-cli's words for it, one word for the phone's shell; "" where nothing is said."""
    return "" if value is None else "--chat-template-kwargs " + shlex.quote('{"enable_thinking":%s}' % str(value).lower())


def litert_thinking_flag(model, pair=False):
    """advanced_main's word for it (LiteRT-LM 0.21 on: litert_thinking_flag_ok); "" where nothing is said."""
    value = thinking(model, pair)
    if value is None or any(key in os.path.basename(model).lower() for key in LITERT_SAYS_NOTHING):
        return ""
    return f"--enable_thinking={str(value).lower()}"


def litert_thinking_flag_ok(engine_build):
    """advanced_main takes --enable_thinking from LiteRT-LM 0.21 on: the flat build (no
    engine-build) is the pinned v0.21.0; a side build passes when its tag's first X.Y is 0.21 or
    later, and a tag with no version in it gets no flag (an older build refuses unknown flags)."""
    return litert_at_least(engine_build, 0, 21)


def litert_at_least(engine_build, major, minor):
    """Whether a LiteRT-LM build is of release major.minor or later: the flat build (None) is the pinned v0.21.0, a side
    build is what its tag's first X.Y says, and a tag without one is taken for an older build."""
    if not engine_build:
        return True
    m = re.search(r"(\d+)\.(\d+)", engine_build)
    return bool(m) and (int(m.group(1)), int(m.group(2))) >= (major, minor)


def litert_chat_conditions(cmd):
    """conditions.thinking of a LiteRT-LM prompt row, read from the command that ran: what
    --enable_thinking said, else nothing (as before)."""
    m = re.search(r"--enable_thinking=(true|false)\b", cmd)
    return {"thinking": m.group(1) == "true"} if m else {}


LLAMA_LOG_SINCE = 10903     # b8999 also logs every token at this level, in the middle of the reply; b10903 and later do not


def llama_log_flag(engine_dir=None):
    """" -lv 4" for a llama-cli prompt row on the CPU with BENCH_LLAMA_LENGTHS=1, else "". With the flag the log says how many
    tokens the prompt and the reply had (parsers.parse_llama_cli); without it llama-cli prints two rates and no count. Off
    unless asked for: the program writes its log while it is timed, and what that costs on a phone is not measured. Always
    "" for a side build (the folder's name is its tag) before LLAMA_LOG_SINCE."""
    if os.environ.get("BENCH_LLAMA_LENGTHS") != "1":
        return ""
    build = re.match(r"b(\d+)", os.path.basename(engine_dir or ""))
    return "" if build and int(build[1]) < LLAMA_LOG_SINCE else " -lv 4"


def llama_chat_conditions(model, two_pass=False, pair=False):
    """conditions.chatMode / thinking of a llama.cpp prompt row: llama-cli's flags, or two_pass's request body."""
    value = thinking(model, pair)
    if value is None:
        return {"chatMode": "one user turn, GGUF template default (llama-server)" if two_pass else
                            "single-turn template default (-st)", "thinking": "template-default"}
    said = f"GGUF template, enable_thinking={str(value).lower()}"
    return {"chatMode": f"one user turn, {said} (llama-server, chat_template_kwargs)" if two_pass else
                        f"single-turn, {said} (-st --chat-template-kwargs)", "thinking": value}


def context_prompt(runtime, task, context_tokens):
    return (runtime == "litert-lm" and context_tokens is not None
            and not task.startswith(("native-", "endurance-")))


def long_answer(task):
    """A real text of about 3,000 tokens or more: the answer that a speed at a long input stands on (long-context-rule)."""
    n = re.match(r"long-context-(\d+)-", task)
    return bool(n) and int(n.group(1)) >= 3072


def counts_second_pass(runtime, task, *, two_pass=None):
    """A text task whose launch makes two passes and counts the second (same-state-rule, TWO_PASS)."""
    return ((TWO_PASS if two_pass is None else two_pass) and runtime in ("litert-lm", "llama.cpp", *OWN_PASS_RUNTIMES)
            and not task.startswith(("native-", "endurance-")))


def first_pass_only(cell, rows, *, two_pass=None):
    """Whether llama.cpp's anchor row ends its launches after the first pass: in a list with other rows (`rows`: the list's on this
    phone). The list is judged by that pass (scripts/dashboard_job.py, session_stats), and the row's own number comes from the
    anchor sitting before the list, which makes both. Both here too where a newer release of the row stands beside it: the two
    are compared in this list."""
    def same(row):
        return (row["runtime"], row["model_id"], row["task"]) == (cell["runtime"], cell["model_id"], cell["task"])
    return bool(cell["opts"].get("anchor") and cell["runtime"] == "llama.cpp" and counts_second_pass(cell["runtime"], cell["task"], two_pass=two_pass)
                and any(not r["opts"].get("anchor") for r in rows) and not any(r["opts"].get("beside") and same(r) for r in rows))


def second_pass_rest(runtime, backend, engine_build=None):
    """Seconds between the two passes: SECOND_PASS_REST on a CPU arm, 0 on a GPU or NPU arm and on a LiteRT-LM build
    before 0.21, whose advanced_main has no --sleep_between_iterations."""
    if backend in ("gpu", "npu") or (runtime == "litert-lm" and not litert_at_least(engine_build, 0, 21)):
        return 0
    return SECOND_PASS_REST


# The runtimes whose passes a program of the bench's makes over the engine's own library, because the maker's program makes one:
# ortgenai_run (android/ortgenai/), et_llama_passes and et_gemma4_passes (android/executorch/; XNNPACK build only).
OWN_PASS_RUNTIMES = ("onnxruntime-genai", "executorch")


def own_pass_flags(runtime, backend):
    """--passes and --rest of those programs, with the space before them."""
    between = "=" if runtime == "executorch" else " "
    return f" --passes{between}{PASSES} --rest{between}{second_pass_rest(runtime, backend)}"


def own_pass_results(console, runtime, context_tokens, budget, count, et=None):
    """The passes of a launch of those programs -> (iterations, checks, passes, launch), as parsers.llama_two_pass_results.
    et = parsers.executorch_inputs', for an executorch launch."""
    if runtime == "executorch":
        return parsers.executorch_two_pass_results(*executorch_streams(console), et["runner"], et["promptText"],
                                                   context_tokens, budget, count)
    return parsers.ortgenai_two_pass_results(console, context_tokens, budget, count)


def executorch_pass_fields(passes, et, budget, declared_context, cpu_threads=None):
    """executorch_fields of a launch of several passes (two_pass_launch): the counted pass's, with the flags of every pass.
    A pass's metrics get what the record fields add to them (the runner's own peak memory)."""
    fields = []
    for one in passes:
        parsed = one["read"].get("parsed") or (  # a pass that did not come: an empty report
            parsers.parse_executorch("", "", et["promptText"]) if et["runner"] == "llama_main" else parsers.parse_gemma4_runner(""))
        fields.append(parsers.executorch_record_fields(parsed, et, budget, declared_context, cpu_threads))
        one["metrics"].update({k: v for k, v in fields[-1]["metrics"].items() if one["metrics"] and k not in one["metrics"]})
        # the parser's own flags of a pass stand in the launch's checks already (parsers.executorch_two_pass_results)
        fields[-1]["flags"] = [flag for flag in fields[-1]["flags"] if flag not in parsed["flags"]] if one["read"] else []
    counted = fields[1]
    counted["conditions"]["passProgram"] = parsers.EXECUTORCH_PASS_PROGRAMS[et["runner"]]
    counted["provenance"]["definitions"] = parsers.EXECUTORCH_DEFINITIONS[counted["conditions"]["passProgram"]]
    counted["flags"] = list(dict.fromkeys(flag for one in fields for flag in one["flags"]))
    return counted


def llama_request_path(prompt_dev, model, pair=False):
    """The HTTP request of a prompt on the phone, beside the prompt: <task>.http, <task>.nothink.http or
    <task>.think.http, after what the model's template is told (thinking; push_two_pass)."""
    return prompt_dev[:-len(".txt")] + {None: "", False: ".nothink", True: ".think"}[thinking(model, pair)] + ".http"


def longest_launch(timeout, two_pass, rest, passes=None):
    """Seconds a launch may take when a reply may take `timeout`: a launch of two passes has the time of each and the rest
    between them."""
    passes = passes or PASSES
    return passes * timeout + (passes - 1) * rest if two_pass else timeout


def llama_two_pass_command(tool_dir, flags, prompt_dev, model_dev, backend, passes=None, pair=False):
    """llama-server through TWO_PASS_SCRIPT: the arm's llama-cli flags, and those that make a second pass a full one."""
    passes = passes or PASSES
    return (f"sh {DEV_DIR}/{TWO_PASS_SCRIPT} " + (f"--passes={passes} " if passes != 2 else "")
            + f"{llama_request_path(prompt_dev, model_dev, pair)} "
            f"{second_pass_rest('llama.cpp', backend)} {PASS_LIMIT} {tool_dir} {flags} {parsers.LLAMA_SERVER_FLAGS}")


def arm_name(runtime, backend, ynnpack=None, drafter=None, native_prompt=None):
    """The recorded runtime = arm identity: litert-lm-<backend> (suffix -ynnpack or -xnnpack
    for explicit CPU requests), llama.cpp-<backend> for a llama.cpp side build on the npu / gpu device,
    the bare runtime otherwise (the CPU llama.cpp arm stays `llama.cpp`). A row with drafter= ends in -drafter-on, -drafter-adaptive or
    -drafter-off: neither half of such a pair is the row without the word (bench_common.plain_arm)."""
    half = f"-drafter-{drafter}" if drafter else ""
    if runtime == "litert-lm":
        prompt = "-prompt-text" if native_prompt == "text" else ""
        return f"litert-lm-{backend}" + {None: "", True: "-ynnpack", False: "-xnnpack"}[ynnpack] + half + prompt
    return (f"{runtime}-{backend}" if backend else runtime) + half


def drafter_file_conditions(path, repo=None, file=None, shas=None):
    """Where the helper model is, in a record's conditions.drafter: a file beside the model's, with the sha256 that the phone read, or inside
    the model's own."""
    if not path:
        return {"where": "inside"}
    sha = (DEVICE_SHA if shas is None else shas).get(path)
    if file and os.path.exists(os.path.expanduser(file)):       # a file of this computer: it has no repository, and a record names no folder
        repo, file = None, os.path.basename(file)
    return {"where": "beside", **({"repo": repo} if repo else {}), "file": file, **({"sha256": sha} if sha else {})}


def litert_marker(model_dev, arm, side_build):
    build_key = f".{side_build}.sidecache" if side_build else ""
    return f"{DEV_DIR}/markers/{os.path.basename(model_dev)}.{arm.removeprefix('litert-lm-')}{build_key}.cachebuilt"


def capture_stem(runtime, backend, model_id, task, file_hint=None,
                 context_tokens=None, round_mode=False, ynnpack=None, regime="cold", beside=None, drafter=None, settings=None,
                 native_prompt=None):
    arm = arm_name(runtime, backend, ynnpack, drafter, native_prompt)
    stem = f"{arm}_{model_id.replace('/', '_')}_{task}"
    # Preserve legacy filenames, including native/endurance captures. The new
    # round path keys both allocation and the exact explicit artifact choice.
    if round_mode or (context_tokens is not None and not task.startswith(("native-", "endurance-"))):
        artifact = hashlib.sha256((file_hint or "auto").encode()).hexdigest()
        stem += f"__ctx{context_tokens or 'default'}_file{artifact}"
    # a beside=<tag> row (a newer release beside the pinned row, docs/dashboard-cells-v1.md) is the same
    # cell on another build: a name of its own, so its captures never mix with the pinned row's
    if beside:
        stem += f"__beside{beside}"
    if settings:      # a set= row: the same cell with other settings of the engine
        stem += f"__set-{settings.replace(':', '')}"
    # A warm row's captures keep a name of their own, so run_campaign.cell_records (and the gate's
    # quarantine) never mix them with the cold captures of the same cell; cold names are unchanged.
    if regime == "warm":
        stem += "__warm"
    return stem


# A llama.cpp native-benchmark-<P>x<D> run on this runner = two llama-bench launches, in this
# order (main): the prefill launch times P prompt tokens (-p P -n 0); the decode launch times D
# generated tokens at depth P (-p 0 -n D -d P: llama-bench fills a P-token context before each
# repetition's timer starts — tools/llama-bench, b10015 source; the b11721 build carries the same
# depth-run strings), so the decode it times runs on a P-token context: a decode after the row's
# prefill. In one process (-p P -n D, engine_command's default) the decode test runs on an empty
# context (n_depth 0). The default stays for the caller that runs one command
# per run: run_campaign.planned_command, what a --dry-run prints. A DDP job (android/ddp/run_ddp.py) and the Windows
# runner (scripts/run_windows_matrix.py) run the two launches.
LLAMA_BENCH_PHASES = ("prefill", "decode")
TOO_WARM = 6    # exit code: --battery-max kept the second launch of a llama-bench run back, so the run has no record
# seconds between a run's two launches when the caller names none (--launch-cooldown): the
# campaign runner's COOLDOWN, its env and its default (run_campaign.py passes the row's own)
LAUNCH_COOLDOWN = int(os.environ.get("COOLDOWN", "120"))


def llama_bench_two_launch(runtime, task):
    """A run of this row = the two llama-bench launches of LLAMA_BENCH_PHASES."""
    return runtime == "llama.cpp" and task.startswith("native-benchmark-")


def llama_bench_counts(task, phase=None):
    """llama-bench's count flags for a native-benchmark-<P>x<D> task: phase None = both tests in
    one process (-p P -n D), "prefill" = -p P -n 0, "decode" = -p 0 -n D -d P; then -r, the
    repetition that counts (parsers.LLAMA_BENCH_COUNTED_PASS), so that nothing runs after it."""
    p, d = task[len("native-benchmark-"):].split("x")
    counted = parsers.LLAMA_BENCH_COUNTED_PASS
    last = [counted[one] for one in (LLAMA_BENCH_PHASES if phase is None else (phase,)) if counted.get(one)]
    reps = f" -r {max(last)}" if last else ""
    if phase is None:
        return f"-p {p} -n {d}{reps}"
    if phase == "prefill":
        return f"-p {p} -n 0{reps}"
    if phase == "decode":
        return f"-p 0 -n {d} -d {p}{reps}"
    raise ValueError(f"llama-bench launch {phase!r}: one of {LLAMA_BENCH_PHASES}")


# the string lives in parsers.py, where scripts/pair.py reads it too (its llama-bench context rule)
LLAMA_BENCH_CONTEXT_BASIS = parsers.LLAMA_BENCH_CONTEXT_BASIS


def llama_bench_context(task, phase=None):
    """The context llama-bench sizes for llama_bench_counts(task, phase): n_prompt + n_gen +
    n_depth of its largest test."""
    p, d = (int(n) for n in task[len("native-benchmark-"):].split("x"))
    if phase is None:
        return max(p, d)
    if phase == "prefill":
        return p
    if phase == "decode":
        return p + d
    raise ValueError(f"llama-bench launch {phase!r}: one of {LLAMA_BENCH_PHASES}")


def warm_capable(runtime, backend, task):
    """Native rows with one same-length warmup. llama-bench already repeats by itself."""
    return (task.startswith("native-benchmark-")
            and (runtime == "litert-lm" and backend in ("cpu", "gpu") or runtime == "onnxruntime-genai"
                 or runtime == "executorch" and backend == "xnnpack"))


WARM_ITERATIONS = 2  # --regime warm: iteration 1 is the warmup, iteration 2 the measured one
# seconds of rest between the two passes (--sleep_between_iterations), 0 = none: without a rest the second pass starts on a
# phone the first one has just warmed, and a slower arm loses more of its clock
WARM_REST = int(os.environ.get("BENCH_WARM_REST") or 0)


def warm_rest(runtime, regime, backend):
    """Seconds a launch of a row rests between the two iterations of --regime warm: WARM_REST for LiteRT-LM on the CPU, 0 for any other."""
    return WARM_REST if (runtime, regime, backend) == ("litert-lm", "warm", "cpu") else 0


def warm_launch(console, native):
    """A --regime warm launch's console -> (metrics, flags, conditions). native = the cell's
    (prefill, decode) counts. Read by main() and by scripts/run_windows_matrix.py.

    advanced_main's iterations run in one process, one BenchmarkInfo each
    (parsers.parse_litert_iterations; v0.18.0's Aggregated block after the last one is cut,
    it is a median, not an iteration). Iteration 1 is the warmup: its rates and counts stay
    in conditions.warmupIteration, never as this record's metrics. Iteration 2 is the
    measured one, and with the Aggregated block cut it is the console's last BenchmarkInfo,
    the block parsers.litert_native_counts reads for the count check (one prefill turn of P,
    one decode turn of D). A launch with any other number of iterations keeps its record and
    log (failed-runs-stay), flagged benchmark-iteration-count-<n>-expected-2, with no rate:
    which iteration was measured is then unknown, and no pool may read one."""
    iterations = parsers.parse_litert_iterations(console)
    counts = parsers.litert_native_counts(console, *native)
    flags = list(counts["flags"])
    if len(iterations) != WARM_ITERATIONS:
        flags.insert(0, f"benchmark-iteration-count-{len(iterations)}-expected-{WARM_ITERATIONS}")
        metrics = {}
    else:
        metrics = dict(iterations[-1])
    warmup = ({k: iterations[0][k] for k in ("promptTokensPerSecond", "decodeTokensPerSecond",
                                             "promptTokenCount", "generatedTokenCount",
                                             "firstTokenLatencyMS", "firstStepMS") if k in iterations[0]}
              if iterations else None)
    return metrics, flags, {
        "regime": "warm",
        "warmupIteration": warmup,
        "nativeBenchmark": {
            "iterationsRequested": WARM_ITERATIONS, "iterationsParsed": len(iterations),
            "measuredIteration": WARM_ITERATIONS if len(iterations) == WARM_ITERATIONS else None,
            "requestedPrefillTokens": native[0], "requestedDecodeTokens": native[1],
            # the measured iteration's BenchmarkInfo turns (the last block, Aggregated cut)
            "prefillTurns": counts["prefillTurns"], "loggedPrefillTokens": counts["prefillTokens"],
            "decodeTurns": counts["decodeTurns"], "loggedDecodeTokens": counts["decodeTokens"],
            "countsMatch": not counts["flags"]},
    }


def llama_bench_rates(launches, native, middle=False):
    """A llama-bench run's launches ({"phase", "console"} each, LLAMA_BENCH_PHASES) -> (metrics, flags);
    sets each launch's "tests". Read by main() and by scripts/run_windows_matrix.py.

    The prefill rate comes from the prefill launch's own JSON, the decode rate from the decode
    launch's, each the repetition that counts (parsers.llama_bench_rate); a launch whose JSON is
    not the one test it was started for (P prompt tokens; D generated at depth P) gives no rate
    and flags the run (parsers.llama_bench_launch_test). middle: on a computer, the middle one of three."""
    metrics, run_flags = {}, []
    for launch in launches:
        try:
            launch["tests"] = parsers.parse_llama_bench_json(launch["console"])
        except ValueError:      # it ended before its result: no rate, and the flags below say so
            launch["tests"] = []
        test, flags = parsers.llama_bench_launch_test(launch["tests"], launch["phase"], *native)
        run_flags += flags
        if test and launch["phase"] == "prefill":
            metrics["promptTokensPerSecond"] = parsers.llama_bench_rate(test, middle)[0]
            metrics["promptTokenCount"] = test["n_prompt"]
        elif test:
            metrics["decodeTokensPerSecond"] = parsers.llama_bench_rate(test, middle)[0]
            metrics["generatedTokenCount"] = test["n_gen"]
    return metrics, run_flags


def llama_bench_tests(launch):
    """conditions.launches[].llamaBenchTests of one launch llama_bench_rates has read: samples_ts
    (every repetition's rate) says which of them the record's rate is."""
    return [{f: t.get(f) for f in ("n_prompt", "n_gen", "n_depth", "avg_ts", "stddev_ts", "samples_ts")}
            for t in launch["tests"]]


# llama.cpp takes from the GGUF file what no flag names. LFM3 1.7B's names a repeat penalty of 1.1, so its rows do not
# simply take the most likely token. A part of the file's name -> what it adds
LLAMA_FILE_SAMPLING = {"LFM3-1.7B-": "repeat penalty 1.1 from the model file"}


def llama_sampler(model):
    """conditions.sampler of a llama-cli row: greedy (temperature 0), and what the model file adds."""
    name = os.path.basename(model)
    return ", ".join(["greedy", *(says for part, says in LLAMA_FILE_SAMPLING.items() if part in name)])


def ubatch_problem(runtime, backend, engine_build):
    """Why a row takes no ubatch= (llama.cpp's -ub, the prompt tokens of one step), in words; None when it does. It is for the plain
    Android file, which reads a prompt faster in small steps on some phones; the Snapdragon file is slower with them."""
    if runtime != "llama.cpp" or backend:
        return "ubatch= is for a llama.cpp row on the CPU"
    if (engine_build or "").endswith("-snapdragon"):
        return "ubatch= is for llama.cpp's plain Android file: the Snapdragon file is slower with it"
    return None


# Only drafter=on or adaptive in the “With and without a helper model” table enables speculative decoding.
# GUESSING_OFF gives the flag, first supporting release and version pattern for each tool.
# A row with drafter= in its list (matrices/README.md) is one half of a pair: the same command twice, with a different mode. Both halves take the likeliest token each time (llama.cpp's rows always do).
GUESSING_OFF = {"litert_lm_advanced_main": ("--speculative_decoding=off", (0, 19), r"(\d+)\.(\d+)"),
                **dict.fromkeys(("llama-cli", "llama-server"), ("--spec-type none", (11469,), r"\bb(\d+)"))}
DRAFTER_ON = {"litert_lm_advanced_main": "--speculative_decoding=on",
              **dict.fromkeys(("llama-cli", "llama-server"), "--spec-type draft-mtp")}


DRAFTER_ADAPTIVE = "--speculative_decoding=adaptive"


def guessing_conditions(cmd):
    """conditions.speculativeDecoding, read from the command that ran: true or false where it says it, else nothing."""
    if any(f" {flag}" in (cmd or "") for flag in (*DRAFTER_ON.values(), DRAFTER_ADAPTIVE)):
        return {"speculativeDecoding": True}
    return {"speculativeDecoding": False} if any(f" {flag}" in (cmd or "") for flag, *_ in GUESSING_OFF.values()) else {}


def engine_command(*args, **kwargs):
    """The command, program, sampler and context for a dry run or launch."""
    return settings("android", sys.modules[__name__], *args, **kwargs).command


def executorch_threads_flag(backend, phone=None):
    """The thread count every ExecuTorch runner gets on the CPU of this phone (phone_settings.threads), with the space before it."""
    count = phone_settings.threads("executorch", backend, phone)
    return f" --cpu_threads={count}" if count else ""


def executorch_binname(backend, runner, tag=None):
    """executorch-<tag>[-<backend>]/<runner>, relative to DEV_DIR (and to ANDROID_BIN_DIR).
    tag: a build label (cells engine-build= / --engine-build), else EXECUTORCH_TAG."""
    return f"executorch-{tag or EXECUTORCH_TAG}{'' if backend == 'xnnpack' else '-' + backend}/{runner}"


def tool_in_own_folder(runtime, model_id, task, opts):
    """The path on the phone of the tool that a cells row launches from a folder laid there for it: a side build's
    (engine-build=), an ExecuTorch runner, ONNX Runtime GenAI's. None for a row of the flat build in DEV_DIR, and for one
    that engine_command refuses before any launch."""
    native, tag = task.startswith("native-benchmark-"), opts.get("engine-build")
    if runtime == "executorch":
        runner = parsers.executorch_runner_for(opts.get("file") or model_id)
        if native:      # forced counts run et_native_bench over llama_main's parts, Qwen 3 only
            runner = parsers.native_program(opts.get("regime")) if runner == "llama_main" else None
        elif runner and counts_second_pass(runtime, task):
            runner = parsers.EXECUTORCH_PASS_PROGRAMS[runner]
        return f"{DEV_DIR}/{executorch_binname(opts.get('backend', 'xnnpack'), runner, tag)}" if runner else None
    if runtime == "onnxruntime-genai":
        return f"{ORTGENAI_DIR}/{'model_benchmark' if native else 'ortgenai_run'}"
    if not tag:
        return None
    if runtime == "litert-lm":
        return f"{ENGINES_DIR}/{tag}/{LITERT_NPU_TOOL}"
    # a text task's two passes run in llama-server (counts_second_pass)
    tool = "llama-bench" if native else "llama-server" if counts_second_pass(runtime, task) else "llama-cli"
    return f"{ENGINES_DIR}/{tag}/{SIDE_DIRS['llama.cpp'][0]}/{tool}"


def executorch_device_paths(model_dev, task):
    """The tokenizer and the rendered prompt pushed beside a .pte on the device."""
    stem = model_dev[:-len(".pte")] if model_dev.endswith(".pte") else model_dev
    return f"{stem}.tokenizer.json", f"{stem}.{task}.prompt.txt"


def push_exact(local, dev_path, serial):
    """Push a small input unless the device holds the same bytes (sha256), then verify.
    Strict smoke refuses to push, as push_verified does."""
    want = sha256_file(local)
    have = adb(["shell", f"sha256sum {dev_path} 2>&1 || true"], serial).split()
    if have[:1] == [want]:
        return
    if STRICT_SMOKE:
        raise SystemExit(f"strict smoke requires pre-staged matching input: {dev_path}")
    adb(["shell", "mkdir", "-p", os.path.dirname(dev_path)], serial)
    with host_stage(f"push {os.path.basename(local)}", os.path.getsize(local)):
        adb(["push", local, dev_path], serial, timeout=600)
    have = adb(["shell", f"sha256sum {dev_path} 2>&1 || true"], serial).split()
    if have[:1] != [want]:
        raise SystemExit(f"push verification failed: {dev_path} (device {have[:1]}, local {want})")


def executorch_binary_on_device(binname, serial):
    """Stop before any launch when the runner is not on the device (pushed by hand, as the
    other engines are)."""
    out = adb(["shell", f"sha256sum {DEV_DIR}/{binname} 2>&1 || true"], serial)
    if not out.split() or len(out.split()[0]) != 64:
        build_dir = binname.split("/")[0]
        raise SystemExit(f"{DEV_DIR}/{binname} is not on the device — adb push "
                         f"{os.path.relpath(os.path.join(ANDROID_BIN_DIR, build_dir), ROOT)} {DEV_DIR}/ "
                         "(android/scripts/build_executorch_llama_main.sh builds it)")
    return out


def executorch_streams(console):
    """The runner's (stdout, stderr) out of a launch's console (executorch_fields)."""
    engine = console.split("===ENGINE_OUTPUT===\n", 1)[-1]
    stdout, _, stderr = engine.partition("\n===ENGINE_STDERR===\n")
    return stdout[:stdout.rfind("EXIT_CODE=")] if "EXIT_CODE=" in stdout else stdout, stderr


def executorch_fields(console, et, budget, declared_context, cpu_threads=None, warm=False):
    """One executorch launch's console (run_once's, with the runner's stderr appended after
    ===ENGINE_STDERR===) -> parsers.executorch_record_fields. cpu_threads = the count its command asked for."""
    stdout, stderr = executorch_streams(console)
    if et["runner"] == parsers.EXECUTORCH_NATIVE_RUNNER:
        parsed = parsers.parse_et_native_bench(stdout, stderr, *et["native"], warm=warm)
    elif et["runner"] == "llama_main":
        parsed = parsers.parse_executorch(stdout, stderr, et["promptText"])
    else:
        parsed = parsers.parse_gemma4_runner(stdout, stderr)
    fields = parsers.executorch_record_fields(parsed, et, budget, declared_context, cpu_threads)
    if et["runner"] == "llama_main":
        first_word = start_to_first_word(console, "executorch")
        fields["metrics"].update({k: v for k, v in first_word.items() if k == "startToFirstWordMS"})
        fields["conditions"].update({k: v for k, v in first_word.items() if k == "startToFirstWordBasis"})
    return fields


def cpu_thread_conditions(runtime, commands, console, engine_version, processors, folder_threads, logged):
    """conditions.threads (a number) and conditions.threadsChosenBy of a launch on the CPU: "bench" = its command gives the
    number, "engine" = the engine took it by itself, "model" = the model's own folder names it. {} where nothing says the
    number. commands: the launch's, or a llama-bench run's two; logged: the number an ExecuTorch runner printed."""
    given = {int(n) for c in commands for n in re.findall(r"(?:^|\s)(?:-t|--num_cpu_threads|--cpu_threads)[ =](-?\d+)", c)}
    if given - {-1}:    # -1 = ExecuTorch's own choice
        return {"threads": given.pop(), "threadsChosenBy": "bench"} if len(given) == 1 and min(given) > 0 else {}
    if runtime == "onnxruntime-genai" and folder_threads:
        return {"threads": folder_threads, "threadsChosenBy": "model"}
    count = None
    if runtime.startswith("litert-lm"):     # the settings the engine prints, else what its version sets
        # Only the main executor's own settings, before conversation output.
        setup = console.partition(parsers.LINE_RUNNING)[0]
        said = re.search(r"(?m)^" + parsers.GLOG_PREFIX + r"executor_settings: backend: CPU\r?\n"
                         r"(?:[a-z_]+:[^\n]*\n)*?number_of_threads: (\d{1,6})\r?$", setup)
        count = int(said[1]) if said else bench_common.LITERT_CPU_THREADS.get(engine_version)
    elif runtime == "executorch":
        count = logged
    elif runtime == "onnxruntime-genai" and processors:
        count = bench_common.ortgenai_threads(processors)
    return {"threads": count, "threadsChosenBy": "engine"} if count else {}


def drafter_path(args):
    """Where llama.cpp's helper model lies on the phone, for a row that runs with one that is a file of its own."""
    return f"{DEV_DIR}/models/{device_name(args.model_id, args.runtime, args.drafter_file)}" if args.drafter == "on" and args.drafter_file else None


def opencl_fa_gmem(consoles, onchip):
    """The OpenCL program names from each launch, and a flag if a launch lacks the requested evidence."""
    pattern = (rf"^{parsers.OPENCL_PROGRESS}ggml_opencl: (?:compiling |fa_cache (?:HIT|MISS) ms=\d+ ok=([01]) tag=)"
               r"(kernel_flash_attn_\w*gmem\w*)[ \t]*\r?$")

    def seen(console):
        by_status = {"": set(), "0": set(), "1": set()}
        for status, name in re.findall(pattern, console, re.M):
            by_status[status].add(name)
        return by_status["1"] | (by_status[""] - by_status["0"])

    programs = [seen(console) for console in consoles]
    names = sorted(set().union(*programs))
    if onchip == "1" and (not programs or not all(programs)):
        return {"openclFaGmem": names}, ["opencl-fa-gmem-not-seen"]
    if onchip == "0" and names:
        return {"openclFaGmem": names}, ["opencl-fa-gmem-unexpected"]
    return ({"openclFaGmem": names} if names else {}), []


def dry_run(args, arm, engine_dir):
    """--dry-run: the launch this invocation would make, with no device call — one JSON line
    with the on-device command as run_once starts it (a llama-bench row: each run's two in
    launches, with the cooldown between them; command = the first), the engine binary and,
    for executorch, the inputs it would push (checked as for a launch)."""
    with open(os.path.join(ROOT, "prompts", "text", "budgets.tsv")) as fh:
        budgets = dict(line.strip().split("\t") for line in fh if line.strip())
    budget = int(budgets[args.task]) if args.task in budgets else None
    plan = {"runtime": arm, "modelId": args.model_id, "task": args.task}
    local = args.file
    if args.runtime == "executorch":
        try:
            et = parsers.executorch_inputs(EXECUTORCH_MODEL_DIR, args.file, args.task, args.recipe, ROOT)
        except ValueError as e:
            raise SystemExit(f"executorch: {e}")
        local = et["pte"]
    if not local:
        raise SystemExit("--dry-run needs --file (no network resolution)")
    name = os.path.basename(local) if os.path.isabs(local) or local.startswith(("~", "./", "../")) else local
    model_dev = f"{DEV_DIR}/models/{args.model_id.replace('/', '_')}_{name}"
    if args.runtime == "onnxruntime-genai":  # a GenAI folder, pushed as <repo>_<folder name>/
        model_dev = ortgenai_dev_dir(args.model_id, args.file)
    prompt_dev = f"{DEV_DIR}/prompts/{args.task}.txt"
    model_cmd = (side_model_path(engine_dir, model_dev)
                 if args.runtime == "litert-lm" and engine_dir and args.backend in ("cpu", "gpu") else model_dev)
    model_cmd = prompt_model_path(model_cmd, args.native_prompt)
    phone = phone_settings.phone_of(args.serial)
    plan_command = settings("android", sys.modules[__name__],
                            args.runtime, args.backend, model_cmd, args.task, prompt_dev,
                            budget, args.max_tokens, args.context_tokens, engine_dir=engine_dir, ynnpack=args.ynnpack,
                            engine_build=args.engine_build, regime=args.regime, native_prompt=args.native_prompt,
                            drafter=args.drafter, drafter_dev=drafter_path(args),
                            two_pass=counts_second_pass(args.runtime, args.task), settings=args.set, ubatch=args.ubatch,
                            phone=phone, passes=passes_asked(args))
    cmd, binname, sampler, _ = plan_command.command
    mask = phone_settings.cpu_mask(args.runtime, phone, CPU_MASK)
    affinity = f"taskset {mask} " if mask else ""
    env = launch_env(engine_dir, args.backend, args.runtime, phone, extra=plan_command.env)

    def shell(command):
        return f"cd {start_dir(env)} && {env} {affinity}{command} >{DEV_DIR}/run_out.txt 2>&1 </dev/null"

    launches = []
    if llama_bench_two_launch(args.runtime, args.task):
        # a run's two launches (LLAMA_BENCH_PHASES); command = the first one run_once starts
        launches = [{"phase": phase, "command": shell(engine_command(
            args.runtime, args.backend, model_cmd, args.task, prompt_dev, budget, args.max_tokens,
            args.context_tokens, engine_dir=engine_dir, ynnpack=args.ynnpack, engine_build=args.engine_build,
            bench_phase=phase, settings=args.set, ubatch=args.ubatch, phone=phone)[0])} for phase in LLAMA_BENCH_PHASES]
    plan.update(command=launches[0]["command"] if launches else shell(cmd),
                binary=(side_path(engine_dir, SIDE_DIRS[args.runtime][0], binname) if engine_dir
                        else f"{DEV_DIR}/{binname}"), sampler=sampler)
    if args.regime == "warm":
        # main() records iteration WARM_ITERATIONS of the one launch, iteration 1 as its warmup
        plan.update(regime="warm", iterations=WARM_ITERATIONS)
    if counts_second_pass(args.runtime, args.task):
        plan.update(passes=passes_asked(args), restBetweenPassesSeconds=second_pass_rest(args.runtime, args.backend, args.engine_build))
    if launches:
        plan.update(launches=launches, launchCooldownSeconds=args.launch_cooldown)
    if args.runtime == "executorch":
        tokenizer_dev, rendered_dev = executorch_device_paths(model_dev, args.task)
        host_bin = os.path.join(ANDROID_BIN_DIR, binname)
        pushes = [(et["pte"], model_dev, et["pteSha256"]), (et["tokenizer"], tokenizer_dev, et["tokenizerSha256"])]
        if et["prompt"]:  # a native-benchmark row reads no prompt
            pushes.append((et["prompt"], rendered_dev if et["runner"] == "llama_main" else prompt_dev,
                           et["promptSha256"]))
        plan.update(pushes=[{"local": a, "device": b, "sha256": c} for a, b, c in pushes],
                    hostBinary=host_bin,
                    hostBinarySha256=sha256_file(host_bin) if os.path.isfile(host_bin) else "missing",
                    quantization=et["label"], executorchRunner=et["runner"],
                    contextTokens=et["contextTokens"], promptSha256=et["promptSha256"],
                    stderrFile=EXECUTORCH_STDERR)
    print(json.dumps(plan, ensure_ascii=False))
    return 0


def launch_env(engine_dir=None, backend=None, runtime="llama.cpp", phone=None, *, extra=None):
    return settings("android-env", sys.modules[__name__], engine_dir, backend, runtime, phone, extra=extra).command


def start_dir(env):
    """The folder an engine is started from: the flat build's, but a llama.cpp side build's own. llama.cpp takes its
    compute parts (libggml-<backend>-*.so) from the tool's folder and from the current one, never from LD_LIBRARY_PATH:
    started from {DEV_DIR}, a side build ran the flat build's CPU part under its own name (S26, 2026-12-23). A plain
    release has them in lib/. The Snapdragon file has its backends linked in; it is started from bin/, which holds none."""
    own = re.match(rf"LD_LIBRARY_PATH=({re.escape(ENGINES_DIR)}/[^/\s]+)/lib(?=[:\s]|$)", env)
    if not own:
        return DEV_DIR
    return own[1] + ("/bin" if own[1].endswith("-snapdragon") else "/lib")


# same-state-rule: a cell whose counted pass reads below 0.9 of the pass before it in the same launch, prompt or reply, says
# "The phone slowed down during this run: the counted pass is more than 10 % slower than the pass before it."
# That alone takes no order away; the order must also hold with the faster earlier pass. What follows is the record of why
# it slowed: where a phone shows its GPU's clock to an ordinary user (Adreno; Mali; a devfreq device).
GPU_NODES = "/sys/class/kgsl/kgsl-3d0 /sys/class/misc/mali0/device /sys/class/devfreq/*gpu*"
# One read right before the engine starts and one right after it ended, none between. The files that count
# (gpu_clock_stats, time_in_state, trans_stat) hold the time the GPU spent at each clock since the phone started, so
# their difference over the launch says at which clocks it ran without a read during it. A file the phone does not
# have or does not show is left out. A phone without
# Adreno's files is asked for the GPU's temperature and the level heat holds its clock at through the thermal service instead,
# in its block of current values (the block of cached ones before it can be hours old). Otherwise builtins only, no process.
# The space after each < and > stays: a tool that looks for the program in a launch command takes "<$d/$f" for one.
GPU_READ = ("gpu_state() { for d in " + GPU_NODES + "; do for f in max_clock_mhz thermal_pwrlevel temp freq_table_mhz "
            "gpu_clock_stats time_in_state trans_stat; do [ -r $d/$f ] && while read -r l; do "
            "echo \"GPUSTATE $1 $f $l\"; done < $d/$f; done; done 2> /dev/null; "
            "[ -d /sys/class/kgsl/kgsl-3d0 ] || dumpsys -t 2 thermalservice 2> /dev/null | { hal=; while read -r l; do case $l in "
            "Current*) hal=1;; *static*) hal=;; Temperature*mType=1,*|CoolingDevice*mType=3,*) "
            "[ -z \"$hal\" ] || echo \"GPUSTATE $1 heat $l\";; esac; done; }; }; ")


# same-state-rule: what other programs took of the phone's cores beside a launch, all in 1/100 s.
# beside_tick, before the engine starts and on each tick of the sampler, builtins only: how long the phone's cores have worked
# since it started, together and one by one (/proc/stat), the engine's own time and its major page faults (/proc/<pid>/stat), and
# the time of the GPU driver's kernel threads, which work for the engine (31 s of kgsl_hwsched in one GPU launch on a Galaxy S26).
# beside_mark: which programs took 1 % of a core or more since the last list of all processes (about 0.1 s on a Galaxy S26, one ps
# and the comparison), the core each last ran on, "bench" for a helper of this launch, and what those took together. The log is public, and what
# is installed on a phone does not belong there: the list itself is not printed, and a process of an app, whoever made it, is
# "another app" (Android gives apps user ids from 10000 on). Compare lists only across the launch. An idle engine
# can still be in a timed pass, and a process that ends before the second list contributes only to the totals.
# beside_engine: names the process the sampler watches when it is one of this launch (its session). The sampler takes the newest
# process with the tool's name in its command line, and one that somebody else runs can carry that name too.
# Nothing here may end a launch: a value that is missing counts as 0, and the list is worked through in a shell of its own.
BESIDE_READ = (
    "beside_list() { ps -A -o PID,UID,PSR,TIME+,NAME 2> /dev/null; }; "
    # The ps header has no digits. Even a list with no changes must have a process at each end.
    "beside_rows() { case $1 in *[0-9]*) return 0;; *) return 1;; esac; }; "
    "beside_start() { local l p x; read -r l < /proc/$$/stat; set -- ${l##*\\) }; sid=$4; lt=$EPOCHREALTIME; list=$(beside_list) || list=; "
    "gpu_stats=; for p in $(echo \"$list\" | grep -E \"[[](kgsl|gmu|mali|pvr)\" | while read -r p x; do echo $p; done); do "
    "gpu_stats=\"$gpu_stats /proc/$p/stat\"; done; }; "
    "beside_mark() { local now t w own b y p u c m n h v d o; t=$EPOCHREALTIME; now=$(beside_list) || now=; "
    "beside_rows \"$list\" && beside_rows \"$now\" || { list=$now; lt=$t; return 0; }; "
    "own=\" $(echo $(ps -s $sid -o PID 2> /dev/null)) \"; echo \"BESIDE from $lt to $t\"; "
    "{ echo \"$list\" | grep -vxF -e \"$now\"; echo =; echo \"$now\" | grep -vxF -e \"$list\"; } | { b=; y=0; w=${t%.*}; o=${lt%.*}; w=$((${w:-0} - ${o:-0})); "
    "[ $w -ge 10 ] || w=10; while read -r p u c m n; do "
    "case $p in =) b=1; continue;; *[!0-9]*|\"\") continue;; esac; case $n in \"[kgsl\"*|\"[gmu\"*|\"[mali\"*|\"[pvr\"*) continue;; esac; "
    "h=00; case $m in *.*) h=${m#*.}; m=${m%.*};; esac; v=$((${m%:*} * 6000 + 1${m#*:}$h - 10000)); "
    "[ -n \"$b\" ] || { eval \"T$p=$v\"; continue; }; [ \"$p\" = \"$epid\" ] && continue; "
    "eval \"d=\\${T$p:-0}\"; [ $d -le $v ] || d=0; d=$((v - d)); o=-; case $own in *\" $p \"*) o=bench; y=$((y + d));; esac; "
    "[ $d -lt $w ] && continue; [ $((u % 100000)) -lt 10000 ] || n=\"another app\"; "
    "echo \"BESIDE $d $c $o $p $n\"; done; echo \"BESIDE bench $y\"; }; list=$now; lt=$t; }; "
    "beside_engine() { local x; read -r x < /proc/$epid/stat || return; set -- ${x##*\\) }; x=${x%%\\)*}; "
    "[ $4 = $sid ] && echo \"BESIDEOF $epid ${x#*\\(}\"; } 2> /dev/null; "
    "beside_tick() { local x u n s w q r t o g p l c k f; c=; o=-; g=0; f=0; { read -r x u n s w w q r t w; while read -r k l; do "
    "case $k in cpu*) set -- $l 0 0 0 0 0 0 0 0; c=\"$c ${k#cpu}:$(($1 + $2 + $3 + $6 + $7 + $8))\";; *) break;; esac; done; } < /proc/stat; "
    "[ -n \"$epid\" ] && read -r l < /proc/$epid/stat && { set -- ${l##*\\) } 0 0 0 0 0 0 0 0 0 0 0 0 0; o=$((${12} + ${13})); f=${10}; }; "
    "for p in $gpu_stats; do read -r l < $p && { set -- ${l##*\\) } 0 0 0 0 0 0 0 0 0 0 0 0 0; g=$((g + ${12} + ${13})); }; done; "
    "echo \"BUSY $EPOCHREALTIME $u $n $s $q $r $t $o $g $f$c\"; } 2> /dev/null; ")
BESIDE_START = "epid=; beside_start; beside_tick; "
BESIDE_ENGINE = "beside_engine; "


def sampler_shell(cmd, binname, output_file, env="LD_LIBRARY_PATH=.", taskset_prefix="",
                  timeout_prefix="", sockets=False, kernels=None):
    """The on-device shell of one launch: the engine in the background with its output in
    output_file, the RSS / CPU (/ socket) sampler around it, then ===ENGINE_OUTPUT===, the
    output and EXIT_CODE=. run_once sends it over adb; android/ddp/ddp_cell.sh builds the
    same string from its job args on a DDP unit (its selftest checks the two byte for byte).

    $! is the backgrounded subshell, not the engine (measured: sampling it
    reads ~1.7 MB forever) — resolve the real pid with pgrep -n on the binary
    name and sample that. kernels = a library to look for in the engine's memory map (kernel_library)."""
    # Engine output goes to an on-device file, cat'ed AFTER wait: a backgrounded
    # engine's stdout is block-buffered and its exit-time flush races the adb
    # pty teardown — a 7-minute gemma GPU run lost its entire BenchmarkInfo
    # that way (EXIT_CODE=0, zero engine lines) while short runs got lucky.
    # Absolute paths only: `cd X && engine & rest` backgrounds the WHOLE
    # `cd && engine` list in mksh, so `rest` never inherits the cd (measured:
    # cat looked for run_out.txt in the wrong cwd while the engine ran fine).
    # VmHWM is the kernel's high-water mark, so a peak between two 0.5 s
    # VmRSS reads is not lost; Cpus_allowed_list is where the engine may run
    # (LiteRT-LM sets its own affinity); RssAnon, RssFile and
    # RssShmem are the three parts of VmRSS (memory_parts), and the tick's BUSY line is their time
    rss_command = "grep -E 'VmRSS|VmHWM|RssAnon|RssFile|RssShmem|Cpus_allowed_list'"
    # cpu-cap-rule: each policy's hardware maximum and CPUs once, then every
    # policy's scaling_max_freq at launch and on each tick, printed with its time
    # when it changes (read is a builtin: no process per tick)
    cpu_head = ("for p in " + CPUFREQ + "/policy*; do h=; r=; read h <$p/cpuinfo_max_freq; "
                "read r <$p/related_cpus; echo \"CPUPOLICY ${p##*/} ${h:--} $r\"; done; ")
    cpu_tick = ("c=CPUMAX; for f in " + CPUFREQ + "/policy*/scaling_max_freq; do m=; read m <$f; "
                "c=\"$c ${m:--}\"; done; [ \"$c\" = \"$pc\" ] || { echo \"$c\"; echo \"CPUTIME $EPOCHREALTIME\"; }; pc=$c; ")
    # engine sockets: every socket fd of the engine, classified once when first seen
    # against the engine's own /proc/<pid>/net tables (unix, else inet, else other);
    # one ls per tick, the rest are builtins until a new socket appears
    sock_tick = ("for l in $(ls -l /proc/$epid/fd 2>/dev/null); do case $l in socket:\\[*) "
                 "i=${l#socket:\\[}; i=${i%\\]}; case \" $sk \" in *\" $i \"*) ;; *) sk=\"$sk $i\"; k=other; "
                 "if grep -qE \" $i( |\\$)\" /proc/$epid/net/unix 2>/dev/null; then k=unix; "
                 "elif cat /proc/$epid/net/tcp /proc/$epid/net/tcp6 /proc/$epid/net/udp /proc/$epid/net/udp6 "
                 "2>/dev/null | grep -qE \" $i( |\\$)\"; then k=inet; fi; echo \"SOCKET $i $k\";; esac;; esac; done; ")
    # llama.cpp only: which CPU part the process has loaded (parsers.llama_launch_parts), looked up in its memory map
    # until two looks agree, since llama.cpp tries several files first; llama-cli prints no such line
    part_head = part_tick = ""
    if binname.startswith("llama-"):
        part_head = "bk=; pk=; "
        part_tick = ("[ -n \"$bk\" ] && [ \"$bk\" = \"$pk\" ] || { pk=$bk; bk=; "
                     "for l in $(grep -o '/[^ ]*libggml-cpu[^ ]*' /proc/$epid/maps 2>/dev/null); do "
                     "case \" $bk\" in *\" $l \"*) ;; *) bk=\"$bk$l \";; esac; done; "
                     "[ -z \"$bk\" ] || [ \"$bk\" = \"$pk\" ] || echo \"CPUPART $bk\"; }; ")
    # one line a launch: the library's name once it is mapped, "-" when the last look did not find it; nothing when the engine's
    # own process was not found ($epid is then the subshell) or the launch was over before the last look
    kernel_tick = (f"[ $kn -ge {KERNEL_LOOKS} ] || [ $epid = $pid ] || {{ kn=$((kn+1)); if grep -q {kernels} /proc/$epid/maps 2>/dev/null; "
                   f"then echo 'GPUKERNELS {kernels}'; kn={KERNEL_LOOKS}; elif [ $kn = {KERNEL_LOOKS} ] && kill -0 $epid 2>/dev/null; "
                   "then echo 'GPUKERNELS -'; fi; }; ") if kernels else ""
    kernel_head = "kn=0; " if kernels else ""
    return (GPU_READ + BESIDE_READ + "gpu_state start; " + BESIDE_START + f"cd {start_dir(env)} && {env} {taskset_prefix}{timeout_prefix}{cmd} "
            f">{output_file} 2>&1 </dev/null & pid=$!; " + cpu_head + cpu_tick +
            f"sleep 1; epid=$(pgrep -n -f {binname}); [ -z \"$epid\" ] && epid=$pid; "
            + BESIDE_ENGINE + f"sk=; {part_head}{kernel_head}while kill -0 $pid 2>/dev/null; do {part_tick}{kernel_tick}"
            f"{rss_command} /proc/$epid/status 2>/dev/null; " + (sock_tick if sockets else "") + cpu_tick
            + "beside_tick; sleep 0.5; done; "
            f"wait $pid; ec=$?; gpu_state end; beside_mark; echo ===ENGINE_OUTPUT===; cat {output_file}; echo EXIT_CODE=$ec")


def run_once(cmd, binname, serial, timeout, env="LD_LIBRARY_PATH=.", sockets=False, mask=None, kernels=None):
    """One engine process with an RSS sampler wrapped around it on-device (sampler_shell). mask = this launch's CPU mask
    ("" = none), CPU_MASK when not given."""
    mask = CPU_MASK if mask is None else mask
    taskset_prefix = f"taskset {mask} " if mask else ""
    output_file = f"{DEV_DIR}/run_out_{uuid.uuid4().hex}.txt" if STRICT_SMOKE else f"{DEV_DIR}/run_out.txt"
    timeout_prefix = ""
    if os.environ.get("BENCH_SESSION_DEADLINE"):
        remaining = float(os.environ["BENCH_SESSION_DEADLINE"]) - time.time()
        # Native timeout bounds only this launch's child, including USB loss.
        timeout_prefix = f"timeout -k 2 {max(1, int(min(timeout, remaining - 8)))} "
        timeout = min(timeout, max(1, remaining - 2))
    shell = sampler_shell(cmd, binname, output_file, env, taskset_prefix, timeout_prefix, sockets, kernels)
    if binname.startswith("executorch-"):
        # Keep the streams separate, as in the lab, without a second trip to the phone.
        shell += f"; echo ===ENGINE_STDERR===; cat {EXECUTORCH_STDERR} 2>/dev/null; rm -f {EXECUTORCH_STDERR}"
    shell = gpu_memory.with_reads(shell)
    if STRICT_SMOKE:
        shell = "set -C; " + shell  # refuse even an accidental output-path collision
    try:
        # retries=1: a launch that loses the phone fails here (no record; the
        # campaign lists it in FAILURES.txt) and is never replayed after
        # wait-for-device — a replay runs on whatever the phone became (a reboot
        # on 2026-10-07) and its record would read as this launch
        out = adb(["shell", shell], serial, timeout=timeout, retries=1)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        if isinstance(exc, subprocess.TimeoutExpired):
            # ending adb leaves the engine on the phone: on 2026-12-19 four hung launches stayed there,
            # their memory taken, under the launches after them. [x]... : not this pkill's own shell.
            end = f"pkill -9 -f '[{binname[0]}]{binname[1:]} '"
            if binname == "llama-server":   # the script around it may be asleep between the passes: it stops its server and tidies up
                end = f"pkill -TERM -f '[{TWO_PASS_SCRIPT[0]}]{TWO_PASS_SCRIPT[1:]} '; {end}"
            try:
                adb(["shell", end], serial, timeout=30, retries=1)
            except (subprocess.SubprocessError, OSError):
                pass  # nothing matched, or the phone is gone
        if not STRICT_SMOKE:
            raise
        out = exc.output or ""
        if isinstance(out, bytes):
            out = out.decode(errors="replace")
        out += f"\nHOST_ADB_FAILURE: {exc}\nEXIT_CODE={getattr(exc, 'returncode', 124)}\n"
    if STRICT_SMOKE:
        out += f"\nON_DEVICE_RAW_LOG={output_file}\n"
    rss_kb = [int(x) for x in
              (line.split()[1] for line in out.splitlines() if line.startswith("VmRSS"))]
    exit_code = 1
    for line in out.partition("\n===ENGINE_STDERR===\n")[0].splitlines():
        if line.startswith("EXIT_CODE="):
            exit_code = int(line.split("=", 1)[1])
    return out, exit_code, (statistics.median(rss_kb) / 1024 if rss_kb else None)


def night_cuts(begun, limit):
    """Does the campaign's deadline end a launch that began at BEGUN before its own LIMIT (run_once)?"""
    return float(os.environ.get("BENCH_SESSION_DEADLINE", "inf")) - begun - 8 < limit


def end_of_cut(serial, begun, limit):
    """What a newer release's launch that was cut ends with, once the phone shows no engine any more (beside_guard.end_engine). When the
    night's end came before its own LIMIT, that says nothing about the release."""
    left = beside_guard.end_engine(lambda command: adb(["shell", command], serial, timeout=30, retries=1))
    return 1 if left == beside_guard.CUT and night_cuts(begun, limit) else left


def khz(text):
    return int(text) if text.isdigit() else None


def mhz(value_khz):
    return value_khz // 1000 if value_khz % 1000 == 0 else round(value_khz / 1000, 1)


def cpu_set(text):
    """A kernel CPU list ("4-8", "0-3,8", "0 1 2 3") -> {4, 5, 6, 7, 8}."""
    cpus = set()
    for part in text.replace(" ", ",").split(","):
        first, _, last = part.partition("-")
        if first.isdigit() and (not last or last.isdigit()):
            cpus.update(range(int(first), int(last or first) + 1))
    return cpus


def cpu_list(cpus):
    """{4, 5, 6, 7} -> "4-7" (the kernel's list form)."""
    runs = []
    for c in sorted(cpus):
        if runs and c == runs[-1][1] + 1:
            runs[-1][1] = c
        else:
            runs.append([c, c])
    return ",".join(f"{a}-{b}" if b > a else f"{a}" for a, b in runs)


def cpu_policies(serial):
    """{policy: {"hw": kHz, "max": kHz, "cpus": {cpu, …}}} as the phone reads now
    (cpuinfo_max_freq, scaling_max_freq, related_cpus); {} without cpufreq."""
    out = adb(["shell", CPU_POLICY_PROBE], serial)
    policies = {}
    for line in out.splitlines():
        parts = line.split()
        if len(parts) < 4 or parts[0] != "CPUFREQ" or khz(parts[2]) is None:
            continue
        policies[parts[1]] = {"hw": khz(parts[2]), "max": khz(parts[3]),
                              "cpus": cpu_set(" ".join(parts[4:]))}
    return policies


def clock_limits(backend, asked=None):
    """(the longest wait before a launch in seconds, the share of its maximum at which a clock ceiling counts as back) for
    wait_cpu_uncapped. A CPU arm: phone_settings.CLOCK_WAIT, or `asked` (--clock-wait), and CLOCK_BACK; a GPU or NPU arm:
    CPUCAP_WAIT and the whole of it. CPUCAP_WAIT in the environment is the longest wait of both."""
    if not phone_settings.on_cpu(backend):
        return CPUCAP_WAIT, 1.0
    limit = phone_settings.CLOCK_WAIT if asked is None else asked
    return CPUCAP_WAIT if "CPUCAP_WAIT" in os.environ else limit, phone_settings.CLOCK_BACK


def wait_cpu_uncapped(serial, out_dir, limit=CPUCAP_WAIT, back=1.0):
    """cpu-cap-rule, before a launch: wait up to `limit` s (10 s polls) until every
    policy's scaling_max_freq is back at the share `back` of its cpuinfo_max_freq. -> True when the
    wait ran out: the launch runs anyway, flagged cpu-capped-at-start, with one line in
    THERMAL_GATE.txt beside the thermal gate's (the job's SESSION.json lists that file)."""
    t0 = time.time()
    deadline = min(t0 + limit, float(os.environ.get("BENCH_SESSION_DEADLINE", "inf")))
    while True:
        capped = {name: p for name, p in cpu_policies(serial).items()
                  if p["max"] is not None and p["max"] < back * p["hw"]}
        if not capped:
            return False
        caps = ", ".join(f"{name} {mhz(p['max'])}/{mhz(p['hw'])} MHz" for name, p in sorted(capped.items()))
        if time.time() >= deadline:
            with open(os.path.join(out_dir, "THERMAL_GATE.txt"), "a") as fh:
                fh.write(f"cpu cap gate timeout after {time.time() - t0:.0f}s at "
                         f"{time.strftime('%F %T')}; ran anyway: {caps}\n")
            return True
        print(f"cpu cap gate: {caps} — waiting…", flush=True)
        time.sleep(min(10, max(0.1, deadline - time.time())))


def wait_cool(serial, out_dir):
    """The start-temperature gate, before a CPU launch: wait up to COOL_WAIT s (15 s polls) until the battery reads
    COOL_START_C or less -> conditions.startTemperature. A wait that runs out leaves one line in THERMAL_GATE.txt.
    It ends at BENCH_SESSION_DEADLINE and at BENCH_GATE_DEADLINE, the dashboard job's, whichever comes first."""
    t0 = time.time()
    deadline = min(t0 + COOL_WAIT, *(float(os.environ.get(name) or "inf")
                                     for name in ("BENCH_SESSION_DEADLINE", "BENCH_GATE_DEADLINE")))
    while True:
        temp = battery(serial).get("temperatureC")
        over = temp is not None and temp > COOL_START_C
        if not over or time.time() >= deadline:
            if over:
                with open(os.path.join(out_dir, "THERMAL_GATE.txt"), "a") as fh:
                    fh.write(f"start temperature gate timeout after {time.time() - t0:.0f}s at "
                             f"{time.strftime('%F %T')}; ran anyway: battery {temp} C, over {COOL_START_C}\n")
            return {"gateC": COOL_START_C, "startC": temp, "waitedSeconds": round(time.time() - t0, 1), "warmStart": over}
        print(f"start temperature gate: battery {temp} C, over {COOL_START_C} — waiting…", flush=True)
        time.sleep(min(15, max(0.1, deadline - time.time())))


def start_temperature(cools):
    """conditions.startTemperature of a run from its launches' wait_cool results (None = no gate): a run of one launch has
    that launch's; a run of two has the warmer start, both waits together, and each launch's own under "launches"."""
    cools = [c for c in cools if c]
    if len(cools) < 2:
        return cools[0] if cools else None
    temps = [c["startC"] for c in cools]
    return {"gateC": cools[0]["gateC"], "startC": None if None in temps else max(temps),
            "waitedSeconds": round(sum(c["waitedSeconds"] for c in cools), 1),
            "warmStart": any(c["warmStart"] for c in cools), "launches": cools}


def cpu_reads(console):
    """The sampler's CPU lines of one launch (run_once), before the engine output ->
    ({policy: {"hw": kHz or None, "cpus": {cpu, …}}}, {policy: [scaling_max_freq kHz, …]},
    [Cpus_allowed_list reads])."""
    order, policies, maxes, allowed = [], {}, {}, []
    for line in console.split("===ENGINE_OUTPUT===", 1)[0].splitlines():
        parts = line.split()
        if parts[:1] == ["CPUPOLICY"] and len(parts) >= 3:
            order.append(parts[1])
            policies[parts[1]] = {"hw": khz(parts[2]), "cpus": cpu_set(" ".join(parts[3:]))}
        elif parts[:1] == ["CPUMAX"] and len(parts) == len(order) + 1:
            for name, value in zip(order, parts[1:]):
                if khz(value) is not None:
                    maxes.setdefault(name, []).append(khz(value))
        elif parts[:1] == ["Cpus_allowed_list:"] and len(parts) == 2:
            allowed.append(parts[1])
    return policies, maxes, allowed


def cpu_timeline(console):
    """[(epoch seconds, {policy: scaling_max_freq kHz})] of one launch, a step at every change the sampler saw (its
    CPUMAX lines and the CPUTIME after each); [] for a console without the times."""
    order, steps, now = [], [], None
    for line in console.split("===ENGINE_OUTPUT===", 1)[0].splitlines():
        parts = line.split()
        if parts[:1] == ["CPUPOLICY"] and len(parts) >= 3:
            order.append(parts[1])
        elif parts[:1] == ["CPUMAX"] and len(parts) == len(order) + 1:
            now = {name: khz(value) for name, value in zip(order, parts[1:]) if khz(value) is not None}
        elif parts[:1] == ["CPUTIME"] and len(parts) == 2 and now:
            steps.append((float(parts[1]), now))
    return steps


def pass_cpu_conditions(console, start, end, mask=None, require_start=False):
    """cpu-cap-rule for one pass of a launch -> (conditions, capped), as cpu_conditions gives them for the launch, from the
    ceilings in force between start and end (cpu_timeline); conditions.cpuMaxFreqPassMHz has cpuMaxFreqMHz's fields and
    "mean", the mean over the pass's time. ({}, None) when the pass's times or the steps' are missing."""
    steps = cpu_timeline(console)
    if not steps or start is None or end is None or end <= start:
        return {}, None
    before = [now for t, now in steps if t <= start]
    if require_start and not before:
        return {}, None
    first = (before or [steps[0][1]])[-1]
    course = [(start, first)] + [(t, now) for t, now in steps if start < t < end]
    policies, _, allowed = cpu_reads(console)
    maxes = {name: [now[name] for _, now in course if name in now]
             for name in policies if not require_start or name in first}
    conditions, capped = cpu_caps(policies, maxes, allowed, mask)
    freq = conditions.get("cpuMaxFreqMHz", {})
    until = [t for t, _ in course[1:]] + [end]
    for name in freq:
        freq[name]["mean"] = mhz(sum((b - a) * now.get(name, maxes[name][0]) for (a, now), b in zip(course, until))
                                 / (end - start))
    return ({"cpuMaxFreqPassMHz": freq} if freq else {}), capped


def start_to_first_word(console, runtime):
    """"Start to first word" of one launch, loading inside -> {"startToFirstWordMS", "startToFirstWordBasis"}, by the phone's
    wall clock from the start of the engine's program; {} where the log does not say it. llama.cpp in two passes: the first
    visible text of pass 1 at the client. LiteRT-LM (from v0.21.0), ExecuTorch and ONNX Runtime GenAI in two passes: the engine's
    first token, which is one or two reply steps earlier where a reply opens with a thinking tag."""
    if runtime == "llama.cpp":
        launch = parsers.parse_llama_two_pass(console)[1]
        start, first, basis = launch["startedAt"], launch["firstWordAt"], "first visible text at the client"
    else:
        steps = cpu_timeline(console)  # the launch sampler's first line, written as the engine's program starts
        start, basis = (steps[0][0] if steps else None), "the engine's first token"
        if runtime == "litert-lm":
            first = parsers.litert_first_token_at(console)
        else:
            ms = re.search(r'"first_token_ms":\s*(\d{13})\b', console) if runtime == "executorch" else None
            first = int(ms[1]) / 1000 if ms else parsers.own_pass_first_token_at(console)
    if start is None or first is None or first < start:
        return {}
    return {"startToFirstWordMS": round((first - start) * 1000, 1), "startToFirstWordBasis": basis}


def passes_asked(args):
    """How many passes the launches of this command make, where they make any but one (counts_second_pass)."""
    return 1 if getattr(args, "first_pass_only", False) else PASSES


def two_pass_launch(console, runtime, context_tokens, budget, rest, mask=None, count=None, et=None, sent=None):
    """A text launch of two passes (counts_second_pass) -> (passes, checks): passes = {"metrics", "conditions", "reply",
    "capped", "flags"} of each, in order, count (PASSES) at least; checks = the launch's flags. context_tokens = the context the command asked
    for, None where it asked for none (the NPU). Read by main() and by android/ddp/record.py.

    conditions of a pass: countedPass (2: the pass of the launch a number reads), restBeforeSecondPassSeconds (asked) and,
    on every later pass, restBeforePassSeconds (from the engine's own times), loadSeconds, passStartedAt and
    pass_cpu_conditions'. A pass that did not come keeps an empty place: its record says what is missing, and nothing is
    filled from the other. A pass after the counted one (a trial's) carries a flag that keeps it out of every number.
    sent = the computer's time when it sent the launch: passStartedAt is then by its clock, as the record's timestamp is. A phone's own
    can be months off.
    et = parsers.executorch_inputs' of an executorch launch. "read" of a pass = what the reader of the bench's own programs
    gives beside that (own_pass_results), {} for the other engines."""
    count, read = count or PASSES, []
    if not isinstance(context_tokens, int):     # a word (bundle-default, export-fixed): the command named no length
        context_tokens = None
    if runtime == "llama.cpp" or runtime in OWN_PASS_RUNTIMES:
        metrics, checks, read, launch = (
            parsers.llama_two_pass_results(console, context_tokens, budget, count) if runtime == "llama.cpp"
            else own_pass_results(console, runtime, context_tokens, budget, count, et))
        times, replies = [(p["startedAt"], p["endedAt"]) for p in read], [p["reply"] for p in read]
        load = (launch["readyAt"] - launch["startedAt"]
                if None not in (launch["readyAt"], launch["startedAt"]) else None)
    else:
        metrics, checks = parsers.context_prompt_results(console, context_tokens, budget, passes=count)
        times, load = parsers.litert_pass_times(console), parsers.litert_load_seconds(console)
        replies = parsers.litert_replies(console)
    written = [m["generatedTokenCount"] for m in metrics[:2] if m.get("generatedTokenCount") is not None]
    if written and max(written) - min(written) > 1:     # one more or less: some engines count the steps after the first token
        checks["protocolFlags"].append("reply-tokens-differ-between-passes")
    memory = memory_parts(console, [(start, metrics[n].get("timeToFirstTokenMS") if n < len(metrics) else None, end)
                                    for n, (start, end) in enumerate(times)])
    began = cpu_timeline(console) if sent is not None else []       # the sampler's first line: the launch, by the phone's clock
    ahead = began[0][0] - sent if began else 0
    passes = []
    for n in range(max(count, len(metrics))):
        start, end = times[n] if n < len(times) else (None, None)
        one = {"countedPass": 2, "restBeforeSecondPassSeconds": rest} if count > 1 else {}
        if load is not None:
            one["loadSeconds"] = round(load, 3)
        if start is not None:
            one["passStartedAt"] = (datetime.datetime.fromtimestamp(start - ahead, datetime.timezone.utc)
                                    .strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z")
        if n and start is not None and times[n - 1][1] is not None:
            one["restBeforePassSeconds"] = round(start - times[n - 1][1], 1)
            if abs(start - times[n - 1][1] - rest) > REST_TOLERANCE:
                checks["protocolFlags"].append("rest-between-passes-not-kept")
        cpu, capped = pass_cpu_conditions(console, start, end, mask)
        own = read[n] if n < len(read) and runtime in OWN_PASS_RUNTIMES else {}
        if "report" in own:  # every value of the pass's ORTGENAI line
            one["engineReport"] = own["report"]
        if own.get("questionToFirstTokenMS") is not None and n < len(metrics) and metrics[n]:
            metrics[n]["questionToFirstTokenMS"] = own["questionToFirstTokenMS"]    # with what the engine does before its own clock starts
        passes.append({"metrics": metrics[n] if n < len(metrics) else {},
                       "conditions": {**one, **cpu, **beside_cores(console, start, end), **memory}, "read": own,
                       "reply": replies[n] if n < len(replies) else "", "capped": capped,
                       "flags": [f"pass-{n + 1}-not-counted"] if n > 1 else []})
    if passes[0]["metrics"]:
        first_word = start_to_first_word(console, runtime)
        passes[0]["metrics"].update({k: v for k, v in first_word.items() if k == "startToFirstWordMS"})
        passes[0]["conditions"].update({k: v for k, v in first_word.items() if k == "startToFirstWordBasis"})
    return passes, checks


def apply_pass_conditions(conditions, one, first_ever):
    """Keep the launch's readings only where the pass has no span of its own."""
    if "besideCores" in one:
        for key in ("besideEngineCores", "besideOnEngineCores", "coreBusyPercent",
                    "besideNames", "besideNamesSeconds", "besideBenchPercent"):
            conditions.pop(key, None)
    conditions.update(one, launchFirstEver=first_ever)


def pass_cpu_flags(one, launch_flags):
    """cpu-cap-rule's flags of one pass (two_pass_launch): cpu-capped by the ceilings of that pass, the launch's where they
    were not read; the start gate's flag is the launch's."""
    if one["capped"] is None:
        return launch_flags
    return (["cpu-capped"] if one["capped"] else []) + [flag for flag in launch_flags if flag != "cpu-capped"]


def cpu_conditions(console, mask=None):
    """cpu-cap-rule for one launch -> (conditions, capped). mask = the launch's CPU mask
    (hex, "" = none; CPU_MASK when not given: a DDP job names its own, android/ddp/record.py).

    conditions.cpusAllowedList = the engine's last Cpus_allowed_list read: where it was
    allowed to run, which conditions.cpuAffinity (the launch mask) is not when the engine
    sets its own affinity, as LiteRT-LM does.
    conditions.cpuMaxFreqMHz = {policy: {"min": the lowest scaling_max_freq the sampler
    read, "start": the first scaling_max_freq read at launch, "hw": cpuinfo_max_freq,
    "cpus": the policy's CPUs}} in MHz. capped = the
    policies of the engine's CPUs whose min sat below hw: the engine's CPUs are every
    Cpus_allowed_list it was read with (LiteRT-LM widens its own affinity mid-launch),
    else the launch mask, else every CPU. conditions.gpuState = gpu_state's."""
    conditions, capped = cpu_caps(*cpu_reads(console), mask)
    gpu = gpu_state(console)
    if gpu:
        conditions["gpuState"] = gpu
    return {**conditions, **beside_cores(console), **memory_parts(console)}, capped


def memory_reads(console):
    """The sampler's reads of the engine's memory in one launch -> (reads, began). reads = [{"VmHWM", "VmRSS", "RssAnon", "RssFile",
    "RssShmem": kB, "at": epoch seconds}] in order, a value that the kernel or the log does not give left out; began = the time of
    the sampler's first line, just before the engine's program starts, None in a log without the times."""
    reads, now, began = [], {}, None
    for line in console.split("===ENGINE_OUTPUT===", 1)[0].splitlines():
        words = line.split()
        name = words[0][:-1] if len(words) == 3 and words[2] == "kB" and words[1].isdigit() else None
        if name in ("VmHWM", "VmRSS", "RssAnon", "RssFile", "RssShmem"):
            if name in now:     # the next read, and no time between the two
                reads.append(now)
                now = {}
            now[name] = int(words[1])
        elif words[:1] == ["BUSY"] and len(words) > 1 and re.fullmatch(r"\d+\.\d+", words[1]):
            began = float(words[1]) if began is None else began
            if now:
                reads.append({**now, "at": float(words[1])})
                now = {}
    return [r for r in reads + [now] if "VmRSS" in r and "VmHWM" in r], began


def memory_parts(console, passes=()):
    """What the engine's resident memory was made of, and when it was highest -> {"memoryParts": {...}}, {} for a launch without
    a read:
      atPeak       the first read within 1 % of the highest VmRSS read: residentMB (VmRSS) = anonMB (RssAnon: the program's own
                   memory) + fileMB (RssFile: pages of files, and on some GPUs the driver's buffers, methodology/android.md) +
                   shmemMB (RssShmem: shared memory); null where the kernel does not give a part. atSeconds = its time since the
                   launch. The kernel's own peak (memoryPeakResidentMB) can be higher: a hill between two reads
      steady       the same of the middle one, by size, of the reads from the end of the load to the last token, the higher of two
                   middle ones: the window of the page's memory number. null where the log does not say when they were
      peakSeconds  [from, to] since the launch: between these two reads VmHWM came within 1 % of its last value
      peakDuring   what the engine did between them, in the order of time: "load", "prompt" and "reply" ("pass 2 prompt" from
                   the second pass on), "rest", "exit"; left out where the log does not have the passes' times
    MiB. passes = [(start, ms to the first token, end)] of the launch's passes, epoch seconds; without them LiteRT-LM's own log lines
    give start and end, and for llama-bench, which has no time of its load, the last seconds of the launch are the window, as many
    as its timed samples took."""
    reads, began = memory_reads(console)
    if not reads:
        return {}

    def one(read):
        parts = {field: round(read[name] / 1024, 1) if name in read else None for field, name in (
            ("residentMB", "VmRSS"), ("anonMB", "RssAnon"), ("fileMB", "RssFile"), ("shmemMB", "RssShmem"))}
        return {**parts, "atSeconds": round(read["at"] - began, 1) if "at" in read else None}

    passes = passes or [(start, None, end) for start, end in parsers.litert_pass_times(console)]
    known = passes and all(start is not None and end is not None for start, _, end in passes)
    timed = [r for r in reads if "at" in r]
    try:
        worked = sum(sum(json.loads(x)) for x in re.findall(r'"samples_ns": (\[[^\]]*\])', console)) / 1e9
    except (ValueError, TypeError):     # a log line fell between the numbers: no window, and the launch keeps its record
        worked = 0
    window = None
    if known:
        window = passes[0][0], passes[-1][2]
    elif timed and worked:
        window = timed[-1]["at"] - worked, timed[-1]["at"]
    steady = None
    if window and timed:
        inside = sorted((r for r in timed if window[0] <= r["at"] <= window[1]), key=lambda r: r["VmRSS"])
        steady = one(inside[len(inside) // 2] if inside else min(timed, key=lambda r: abs(r["at"] - sum(window) / 2)))
    highest, mark = max(r["VmRSS"] for r in reads), max(r["VmHWM"] for r in reads)
    seen = next(n for n, r in enumerate(reads) if r["VmHWM"] >= 0.99 * mark)
    out = {"atPeak": one(next(r for r in reads if r["VmRSS"] >= 0.99 * highest)),
           "steady": steady, "peakSeconds": None}
    since, to = began if seen == 0 else reads[seen - 1].get("at"), reads[seen].get("at")
    if since is None or to is None:
        return {"memoryParts": out}
    out["peakSeconds"] = [round(since - began, 1), round(to - began, 1)]
    if known:
        spans, last = [], began
        for n, (start, first, end) in enumerate(passes, 1):
            name = f"pass {n} " if n > 1 else ""
            spans.append(("rest" if n > 1 else "load", last, start))
            if first is None:
                spans.append((f"pass {n}", start, end))
            else:
                spans += [(name + "prompt", start, start + first / 1000), (name + "reply", start + first / 1000, end)]
            last = end
        out["peakDuring"] = [name for name, a, b in spans + [("exit", last, float("inf"))] if a < to and b > since]
    return {"memoryParts": out}


def beside_reads(console):
    """BESIDE_READ's lines of one launch -> (ticks, lists, engine). ticks = {"at", "busy": seconds the cores had worked, without
    the engine's and the GPU driver's, "engine", "faults", "allowed": the mask read with this tick or None,
    "cores": {core: seconds it had worked, the engine's included}} in order;
    lists = {"from", "to": the time between two lists of the processes, "used": [(seconds, name, core it last ran on, a helper of
    this launch?, pid)], "bench": seconds of all those helpers}; engine = (pid, name), None where another process or only the shell or
    the time limit around it was found."""
    ticks, lists, engine = [], [], None
    pending = None  # The BUSY line after a status read gives its time.
    for line in console.split("===ENGINE_OUTPUT===", 1)[0].splitlines():
        words = line.split()
        try:
            if words[:1] == ["Cpus_allowed_list:"] and len(words) == 2:
                pending = cpu_set(words[1])
            elif words[:1] == ["BUSY"]:
                allowed, pending = pending, None
                if len(words) < 11:
                    continue
                if words[8] == "-":     # not started yet: it has used nothing; later: it is gone
                    if ticks:
                        continue
                    words[8] = "0"
                now = [float(w) for w in words[1:11]]
                ticks.append({"at": now[0], "busy": (sum(now[1:7]) - now[7] - now[8]) / 100, "engine": now[7] / 100,
                              "faults": int(now[9]), "allowed": allowed,
                              "cores": {int(k): int(v) / 100 for k, v in (w.split(":") for w in words[11:])}})
            elif words[:2] == ["BESIDE", "from"] and len(words) == 5:
                lists.append({"from": float(words[2]), "to": float(words[4]), "used": [], "bench": 0.0})
            elif words[:2] == ["BESIDE", "bench"] and lists:
                lists[-1]["bench"] = int(words[2]) / 100
            elif words[:1] == ["BESIDE"] and len(words) >= 6 and lists:
                name = ("bench " if words[3] == "bench" else "") + " ".join(words[5:])
                lists[-1]["used"].append((int(words[1]) / 100, name, int(words[2]), words[3] == "bench", words[4]))
            elif words[:1] == ["BESIDEOF"] and len(words) >= 3:
                engine = (words[1], " ".join(words[2:]))
        except (ValueError, IndexError):    # another program's line fell into this one
            continue
    if engine and engine[1] in ("sh", "mksh", "timeout", "taskset"):
        engine = None
    return ticks, lists, engine


def beside_cores(console, start=None, end=None):
    """same-state-rule for one launch, or for its pass between start and end (epoch seconds); {} where it was not read:
      besideCores         how many of the phone's cores other programs kept busy, on average. Other programs may run even on an idle phone.
      besideEngineCores   the same on the cores the engine was allowed on during this span: there each of its threads
                          waits for the slowest one, so one busy program can hold up all of them. 1.0 = one whole core
      besideOver          "launch", "pass" when reads bracket the pass, or [from, to] in seconds since the pass began
                          for the part covered. Reads just outside the pass count at either end.
      coreBusyPercent     {core: % of the time it worked}, the engine's own work included
      besideNames         the three programs that took most, of those with 1 % of a core or more, "name:N%" of one core as in a
                          Mac's busyOthers; "bench " before a name = a helper of this launch, not another app
      besideOnEngineCores the program that took most among those that last ran on one of the engine's cores: name, percent of
                          one core, bench (a helper of this launch) and lastCore; left out where there is none
      besideBenchPercent  what all helpers of this launch took together, the sampler's shell and a script around the engine: % of
                          one core, in besideCores too
      besideNamesSeconds  the time the names and besideBenchPercent run over: between the process lists around the pass, so longer
                          than the pass
      engineCores         how many cores the engine itself kept busy, on average
      engineMajorFaults   how often it had to wait for a page of a file or of swap
    Other programs = everything but the engine and the GPU driver; the sampler and adb count with them. How much of one of the
    engine's cores was the engine's own is not in the phone's files, only the sum over its cores is. A process that started
    and ended between two lists is in the numbers and has no name."""
    ticks, lists, engine = beside_reads(console)
    if engine is None or len(ticks) < 2:
        return {}
    first, last, over = ticks[0], ticks[-1], "launch"
    if start is not None or end is not None:
        if start is None or end is None or end <= start:
            return {}
        first = next((t for t in reversed(ticks) if t["at"] <= start), first)
        last = next((t for t in ticks if t["at"] >= end), last)
        since, to = max(start, first["at"]), min(end, last["at"])
        if since >= to:
            return {}
        over = "pass" if since == start and to == end else [round(since - start, 1), round(to - start, 1)]
        lists = [one for one in lists if one["from"] < end and one["to"] > start]
    seconds = last["at"] - first["at"]
    if seconds <= 0:
        return {}
    others = max(0.0, last["busy"] - first["busy"]) / seconds
    out = {"besideCores": round(others, 2), "besideOver": over,
           "engineCores": round((last["engine"] - first["engine"]) / seconds, 2),
           "engineMajorFaults": last["faults"] - first["faults"]}
    busy = {c: (last["cores"][c] - first["cores"][c]) / seconds for c in sorted(first["cores"]) if c in last["cores"]}
    if start is None:
        allowed = set().union(*(cpu_set(a) for a in cpu_reads(console)[2]))
    else:
        allowed = set()
        for tick in ticks:
            if tick["allowed"] and tick["at"] < end:
                if tick["at"] <= start:  # only the last mask at the start still applies
                    allowed.clear()
                allowed.update(tick["allowed"])
    if busy and allowed and allowed <= busy.keys():
        on_them = sum(busy[c] for c in allowed) - (last["engine"] - first["engine"]) / seconds
        out["besideEngineCores"] = round(min(max(0.0, on_them), others), 2)
    if busy:
        out["coreBusyPercent"] = {str(c): min(100, round(100 * b)) for c, b in busy.items()}
    window = sum(one["to"] - one["from"] for one in lists)
    if window > 0:
        used = {}
        for one in lists:
            for t, name, core, bench, pid in one["used"]:
                used[pid] = (used.get(pid, (0,))[0] + t, name, core, bench)
        top = sorted(used.values(), reverse=True)
        percent = lambda t: round(100 * t / window)
        out["besideNames"] = [f"{name}:{percent(t)}%" for t, name, _, _ in top[:3]]
        out["besideBenchPercent"] = percent(sum(one["bench"] for one in lists))
        out["besideNamesSeconds"] = round(window, 1)
        for t, name, core, bench in top:
            if core in allowed:
                out["besideOnEngineCores"] = {"name": name, "percent": percent(t), "bench": bench, "lastCore": core}
                break
    return out


def gpu_state(console):
    """same-state-rule for one launch, from GPU_READ's two reads -> conditions.gpuState, {} where the phone shows nothing:
      maxClockMHz, thermalLevel  the GPU's clock ceiling and the level heat holds it at (0 = none), before the launch. After
                                 it they are not kept: the Galaxy S26 lowers both for seconds when any GPU work ends
      startTempC, endTempC       the GPU's temperature before and after (the warmest of its sensors) when available
      msAtClockMHz               {clock: ms the GPU worked at it during the launch}, the difference of the two reads (Mali and
                                 devfreq: ms it was powered at it), clocks with no time left out, highest first
      meanClockMHz, topClockMHz  the mean clock over that time, and the highest the GPU has
      clockTimeIncludesRest      true where the counter runs on while the GPU rests (devfreq's trans_stat).
                                 This includes idle time, so no mean is given.
    A counter that went down between the two reads (the phone started again) leaves the last three out. A llama-bench run of
    two launches holds it per launch, in conditions.launches[].gpuState."""
    reads = {"start": {}, "end": {}}
    for line in console.split("===ENGINE_OUTPUT===", 1)[0].splitlines():
        parts = line.split(None, 3)
        if parts[:1] == ["GPUSTATE"] and len(parts) == 4 and parts[1] in reads:
            reads[parts[1]].setdefault(parts[2], []).append(parts[3].strip())
    start, end = reads["start"], reads["end"]
    out = {}
    for field, key in (("maxClockMHz", "max_clock_mhz"), ("thermalLevel", "thermal_pwrlevel")):
        if start.get(key, [""])[0].isdigit():
            out[field] = int(start[key][0])
    for field, read in (("startTempC", start), ("endTempC", end)):
        if read.get("temp", [""])[0].isdigit():
            value = int(read["temp"][0])
            out[field] = round(value / 1000, 1) if value >= 1000 else value
    for field, read, kind in (("thermalLevel", start, "CoolingDevice"), ("startTempC", start, "Temperature"),
                              ("endTempC", end, "Temperature")):  # the thermal service's lines
        values = [float(m[1]) for m in (re.match(kind + r"\{mValue=(-?[0-9.]+),", line) for line in read.get("heat", [])) if m]
        if kind == "CoolingDevice":     # a level counts steps. Some drivers report a frequency instead.
            values = [v for v in values if v < 100]
        if values and field not in out:
            out[field] = int(max(values)) if kind == "CoolingDevice" else round(max(values), 1)
    after = gpu_clock_times(end)
    for counter, was in gpu_clock_times(start).items():
        now = after.get(counter)
        if not now or was.keys() != now.keys():
            continue
        if any(now[c] < was[c] for c in now):
            break
        spent = {c: now[c] - was[c] for c in sorted(now, reverse=True)}
        total = sum(spent.values())
        out["topClockMHz"] = mhz(max(spent) // 1000)
        if round(total):
            out["msAtClockMHz"] = {str(mhz(c // 1000)): round(ms) for c, ms in spent.items() if round(ms)}
            if counter != "trans_stat":
                out["meanClockMHz"] = round(sum(c * ms for c, ms in spent.items()) / total / 1e6)
            else:
                out["clockTimeIncludesRest"] = True
        break
    return out


def gpu_clock_times(read):
    """Each counter read by GPU_READ, in order of choice, with {clock in Hz: ms at it since boot}."""
    counters = {}
    times = read.get("gpu_clock_stats", [""])[0].split()  # Adreno: microseconds at each clock of freq_table_mhz
    clocks = read.get("freq_table_mhz", [""])[0].split()
    if times and len(times) == len(clocks) and all(x.isdigit() for x in times + clocks):
        counters["gpu_clock_stats"] = {int(c) * 10**6: int(t) / 1000 for c, t in zip(clocks, times)}
    rows = [m.groups() for m in (re.match(r"(\d+)\s+(\d+)$", line) for line in read.get("time_in_state", [])) if m]
    if rows:  # Mali: "<kHz> <ms>"
        counters["time_in_state"] = {int(c) * 1000: int(t) for c, t in rows}
    # devfreq: "* <Hz>: <changes to each clock> <ms>", the star on the clock of now
    rows = [m.groups() for m in (re.match(r"\*?\s*(\d+):.*\s(\d+)$", line) for line in read.get("trans_stat", [])) if m]
    if rows:
        counters["trans_stat"] = {int(c): int(t) for c, t in rows}
    return counters


def cpu_caps(policies, maxes, allowed, mask=None):
    """cpu_conditions of cpu_reads' three."""
    freq = {name: {"min": mhz(min(maxes[name])), "start": mhz(maxes[name][0]),
                   "hw": mhz(p["hw"]), "cpus": cpu_list(p["cpus"])}
            for name, p in policies.items() if p["hw"] is not None and maxes.get(name)}
    conditions = {"cpusAllowedList": allowed[-1]} if allowed else {}
    if freq:
        conditions["cpuMaxFreqMHz"] = freq
    engine_cpus = set().union(*(cpu_set(a) for a in allowed))
    mask = CPU_MASK if mask is None else mask
    if not engine_cpus and mask:
        try:
            mask = int(mask, 16)
            engine_cpus = {c for c in range(mask.bit_length()) if mask >> c & 1}
        except ValueError:
            pass
    capped = [f"{name} min {freq[name]['min']}/{freq[name]['hw']} MHz (cpus {freq[name]['cpus']})"
              for name, p in policies.items() if name in freq
              and (not engine_cpus or not p["cpus"] or p["cpus"] & engine_cpus)
              and min(maxes[name]) < p["hw"]]
    return conditions, capped


def two_launch_run(launches):
    """A llama-bench run's reads from its launches (main: the prefill launch, then the decode
    launch), for its one record:
      console    both consoles in order, each under a "===LAUNCH k/n <phase>===" line (the log);
      exitCode   the first launch's exit code that is not 0, else 0;
      rssMB      the median of every VmRSS read of both launches (run_once's rule over both);
      elapsed    from the first launch's start to the last one's end, the cooldown between
                 included (the record's timestamp less elapsedSeconds stays the run's start);
      thermal    the start state of the first launch that started off nominal, else the first
                 launch's (scripts/cell_gate.py reads initialThermalState: a decode launch that
                 starts hot makes the run HOT);
      cpu-cap-rule over both launches: startCapped = either launch's wait ran out; cpuCond =
      per policy the lowest cap either launch read, and every CPU either engine was allowed on
      (cpusAllowedList); cpuCapped = each launch's capped policies under its phase. Each
      launch's own reads stay in the record's conditions.launches."""
    rss = [int(line.split()[1]) for launch in launches for line in launch["console"].splitlines()
           if line.startswith("VmRSS")]
    freq, allowed = {}, set()
    for launch in launches:
        for name, value in launch["cpuCond"].get("cpuMaxFreqMHz", {}).items():
            if name not in freq:
                freq[name] = dict(value)
            else:
                if value["min"] < freq[name]["min"]:
                    freq[name]["min"] = value["min"]
                if "start" in value and ("start" not in freq[name] or value["start"] < freq[name]["start"]):
                    freq[name]["start"] = value["start"]
        allowed |= cpu_set(launch["cpuCond"].get("cpusAllowedList") or "")
    cond = {"cpusAllowedList": cpu_list(allowed)} if allowed else {}
    if freq:
        cond["cpuMaxFreqMHz"] = freq
    beside = [launch["cpuCond"] for launch in launches if "besideCores" in launch["cpuCond"]]
    if len(beside) == len(launches):  # same-state-rule: the launch with more beside it speaks for the run
        most = max(beside, key=lambda c: (c.get("besideEngineCores", c["besideCores"]), c["besideCores"]))
        cond.update({k: v for k, v in most.items() if k.startswith(("beside", "engine")) or k == "coreBusyPercent"})
    held = [launch for launch in launches if "memoryParts" in launch["cpuCond"]]
    if len(held) == len(launches):  # the launch with the higher peak, as memoryPeakResidentMB
        most = max(held, key=lambda launch: max(r["VmHWM"] for r in memory_reads(launch["console"])[0]))
        cond["memoryParts"] = most["cpuCond"]["memoryParts"]
    first, last = launches[0], launches[-1]
    return {
        "console": "\n".join(f"===LAUNCH {k}/{len(launches)} {launch['phase']}===\n{launch['console']}"
                             for k, launch in enumerate(launches, 1)),
        "exitCode": next((launch["exitCode"] for launch in launches if launch["exitCode"] != 0), 0),
        "rssMB": statistics.median(rss) / 1024 if rss else None,
        "elapsed": last["started"] + last["elapsed"] - first["started"],
        "thermal": next((launch["thermal"] for launch in launches if launch["thermal"][0] != 0), first["thermal"]),
        "startCapped": any(launch["startCapped"] for launch in launches),
        "cpuCond": cond,
        "cpuCapped": [f"{launch['phase']}: {c}" for launch in launches for c in launch["cpuCapped"]],
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--runtime", required=True, choices=["litert-lm", "llama.cpp", "onnxruntime-genai"])
    ap.add_argument("--backend", default=None, choices=["cpu", "gpu", "npu"],
                    help="litert-lm: cpu|gpu, npu on a side build (--engine-build); llama.cpp: "
                         "npu|gpu on a side build, none = the CPU arm; onnxruntime-genai: cpu")
    ap.add_argument("--beside", default=None,
                    help="a cells line's beside=<tag>: the newer release beside the pinned row; needs "
                         "--engine-build <tag> (the same label; or <tag>-pregpu for litert-lm on the GPU), and its "
                         "captures get a name of their own")
    ap.add_argument("--set", default=None, metavar="NAME:NUMBER[+...]",
                    help="a cells line's set=: settings of the engine for a trial of them (validate_cells.SETTINGS); the record "
                         "names them (conditions.settings) and stands in no table")
    ap.add_argument("--engine-build", default=None,
                    help=f"side build on the device, {ENGINES_DIR}/<tag> (an android/engine-pins.json "
                         "key): llama.cpp's {bin,lib}, a LiteRT-LM build flat (the NPU build, or a "
                         "cpu / gpu build other than the pin); without it the flat pinned build")
    ynn = ap.add_mutually_exclusive_group()
    ynn.add_argument("--ynnpack", action="store_true", default=None,
                     help="litert-lm cpu side build: --enable_ynnpack=true, arm litert-lm-cpu-ynnpack "
                          "(ynnpack=1). Omit both flags for the engine default (litert-lm-cpu)")
    ynn.add_argument("--no-ynnpack", dest="ynnpack", action="store_false",
                     help="litert-lm cpu side build: --enable_ynnpack=false, arm litert-lm-cpu-xnnpack "
                          "(ynnpack=0)")
    ap.add_argument("--drafter", default=None, choices=bench_common.DRAFTER_MODES,
                    help="a text task with (on) or without (off) the helper model that guesses the next tokens, the likeliest token "
                         "each time in both (cells drafter=); without the flag no helper model and the engine's own choice of tokens")
    ap.add_argument("--drafter-file", default=None,
                    help="llama.cpp: the helper model's file in the model's repository, where it is a file of its own")
    ap.add_argument("--model-id", required=True)
    ap.add_argument("--file", default=None, help="artifact filename inside the HF repo "
                                                 "(onnxruntime-genai: the GenAI folder's path in it)")
    ap.add_argument("--revision", default=None,
                    help="HF commit to take --file at (cells revision=); onnxruntime-genai needs it, any other Hub "
                         "file is measured as models/measured-files.json names it, else as the Hub has it now")
    ap.add_argument("--task", required=True)
    ap.add_argument("--native-prompt", choices=("text", "fill"))
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--max-tokens", type=int, default=None)
    ap.add_argument("--context-tokens", type=int, default=None)
    ap.add_argument("--ubatch", type=int, default=None,
                    help="llama.cpp on the CPU, the plain Android file: -ub, the prompt tokens of one step (cells ubatch=); "
                         "without it the engine's own 512")
    ap.add_argument("--out", required=True)
    ap.add_argument("--serial", default=None)
    ap.add_argument("--first-ever", action="store_true",
                    help="force-mark run 1 as firstEver (the on-device marker "
                         "detects it automatically for litert-lm)")
    ap.add_argument("--cooldown", type=int, default=0,
                    help="seconds to sleep between runs 2..N (the campaign "
                         "runner passes COOLDOWN; bare CLI smoke runs default 0)")
    ap.add_argument("--launch-cooldown", type=int, default=LAUNCH_COOLDOWN,
                    help="llama.cpp native-benchmark-<P>x<D>: seconds between a run's prefill launch "
                         "and its decode launch (the campaign runner passes the row's own cooldown; "
                         f"default COOLDOWN from the env, else 120: {LAUNCH_COOLDOWN})")
    ap.add_argument("--battery-max", type=int,
                    help="the second launch of a llama-bench run starts with the phone's battery at this many degrees C or "
                         "less (device_probe.battery_wait), else the run ends without a record (exit 6); the campaign "
                         "runner, which passes it, looks before the first")
    ap.add_argument("--clock-wait", type=int, default=None,
                    help="a CPU arm: the longest wait before a launch for the clock ceilings to come back, in seconds "
                         f"(default {phone_settings.CLOCK_WAIT}; the campaign runner passes less for an anchor row)")
    ap.add_argument("--timeout", type=int, default=1800)
    ap.add_argument("--first-pass-only", action="store_true",
                    help="end a text task's launch after its first pass: the anchor row of a list with other rows (first_pass_only)")
    ap.add_argument("--round-index", type=int)
    ap.add_argument("--launch-index", type=int)
    ap.add_argument("--gate-timed-out", action="store_true")
    ap.add_argument("--recipe", default=None,
                    help="executorch: the cells' recipe= alias (parsers.EXECUTORCH_RECIPES)")
    ap.add_argument("--dry-run", action="store_true",
                    help="print the launch (on-device command, binary, inputs) without any device call")
    ap.add_argument("--regime", default="cold", choices=["cold", "warm"],
                    help="native benchmark: cold (default) or one full warmup before measurement "
                         "(LiteRT-LM cpu/gpu, ONNX Runtime GenAI or ExecuTorch xnnpack)")
    # the executorch arm's runtime and backends (docs/executorch-arm-v1.md)
    for action in ap._actions:
        if action.dest == "runtime":
            action.choices = [*action.choices, "executorch"]
        elif action.dest == "backend":
            action.choices = [*action.choices, *EXECUTORCH_BACKENDS]
    args = ap.parse_args()

    if args.runtime == "litert-lm" and not args.backend:
        ap.error("litert-lm needs --backend cpu|gpu|npu (arm identity)")
    if args.runtime == "litert-lm" and args.backend == "npu" and not args.engine_build:
        ap.error("litert-lm on the NPU is a side build: pass --backend npu and --engine-build together "
                 "(the Qualcomm dispatch runs in a LiteRT-LM build with its libraries, "
                 f"{ENGINES_DIR}/<tag>)")
    if args.ynnpack is not None and endurance_cell.ENDURANCE_TASK.match(args.task):
        ap.error("endurance-chat takes neither --ynnpack nor --no-ynnpack")
    if args.native_prompt and (args.runtime != "litert-lm" or not args.task.startswith("native-benchmark-")):
        ap.error("--native-prompt requires a LiteRT-LM native benchmark")
    if args.drafter and (args.runtime not in ("litert-lm", "llama.cpp") or args.task.startswith(("native-", "endurance-"))):
        ap.error("--drafter is for a text task of litert-lm or llama.cpp")
    if args.drafter == "adaptive" and args.runtime != "litert-lm":
        ap.error("--drafter adaptive is for LiteRT-LM only")
    if args.task in bench_common.TEXT_KINDS and args.max_tokens not in (None, 256):
        ap.error(f"{args.task} has a fixed reply budget of 256 tokens")
    if args.drafter_file and not (args.drafter and args.runtime == "llama.cpp"):
        ap.error("--drafter-file names llama.cpp's helper model for --drafter")
    if args.beside and args.task.startswith("endurance-"):
        ap.error("--beside takes no endurance task: its driver runs the flat pinned build")
    if args.set:
        try:
            options = settings_of("android", args.runtime, args.task, args.set, args.backend)
        except ValueError as e:
            ap.error(str(e))
        if problem := phone_settings.onchip_problem(options, args.engine_build, args.beside):
            ap.error(problem)
    if args.beside and args.engine_build not in beside_builds(args.runtime, args.backend, args.beside):
        ap.error("--beside <tag> runs a side build of that release: pass --engine-build <tag> with the same "
                 "label, <tag>-pregpu for litert-lm on the GPU or <tag>-snapdragon for llama.cpp on the CPU (its android/engine-pins.json entry; the session's "
                 "pin check reads it)")
    if args.ynnpack is not None and not (args.runtime == "litert-lm" and args.backend == "cpu" and args.engine_build):
        flag = "--ynnpack" if args.ynnpack else "--no-ynnpack"
        ap.error(f"{flag} is a litert-lm --backend cpu row on a side build (--engine-build <tag>)")
    if args.runtime == "litert-lm" and args.engine_build and args.backend == "npu" and (
            args.context_tokens is not None or args.task.startswith("endurance-")):
        ap.error("litert-lm on the NPU runs on the bundle's own KV cache: no --context-tokens (an "
                 "AOT bundle's cache is fixed at export), no endurance- task (not wired)")
    if args.runtime == "llama.cpp" and args.backend == "cpu":
        ap.error("llama.cpp without --backend is the CPU arm (`llama.cpp`); --backend takes npu|gpu")
    if args.runtime == "llama.cpp" and args.backend and not args.engine_build:
        ap.error("llama.cpp on npu|gpu is a side build: pass --backend and --engine-build together "
                 "(--engine-build alone is a CPU side build of the `llama.cpp` arm)")
    if args.runtime == "llama.cpp" and not args.backend:
        # started without the list's runner, a row gets the same build and step on this phone (phone_settings.row_options)
        phone = None if os.environ.get("BENCH_WEEK_FILES") else phone_settings.phone_of(args.serial)
        if not phone and not args.dry_run:
            phone = device_info(args.serial)["modelIdentifier"]
        own = phone_settings.row_options(args.runtime, {"engine-build": args.engine_build, "beside": args.beside, "ubatch": args.ubatch}, phone)
        args.engine_build, args.ubatch = own.get("engine-build"), int(own["ubatch"]) if own.get("ubatch") else None
    if args.launch_cooldown < 0:
        ap.error("--launch-cooldown takes seconds >= 0")
    if args.regime == "warm" and not warm_capable(args.runtime, args.backend, args.task):
        # before any device call, the dry run included: no other row has an in-process warmup here
        ap.error("--regime warm is a litert-lm native-benchmark-<P>x<D> row on --backend cpu|gpu, onnxruntime-genai or executorch xnnpack "
                 f"(got --runtime {args.runtime} --backend {args.backend} --task {args.task}): the LiteRT-LM "
                 "NPU build runs its own tool, llama-bench is warm by itself, and the other runtimes have no "
                 "warm form in this runner")
    ort = args.runtime == "onnxruntime-genai"
    if ort and (args.backend != "cpu" or args.engine_build):
        ap.error("onnxruntime-genai on Android takes --backend cpu (the official AAR is CPU-only) "
                 "and no --engine-build (its runtime dir is " + ORTGENAI_DIR + ")")
    if ort and not args.file:
        ap.error("onnxruntime-genai needs --file <the GenAI folder in the HF repo, or a local folder>")
    # (prefill, decode) of a native-benchmark-<P>x<D> row: the counts its engine is told to force
    # and its log is checked against (onnxruntime-genai: model_benchmark's own lines)
    native = (tuple(int(n) for n in args.task[len("native-benchmark-"):].split("x"))
              if args.task.startswith("native-benchmark-") else None)
    arm = arm_name(args.runtime, args.backend, args.ynnpack, args.drafter, args.native_prompt)
    # an executorch build label names its runner dirs (executorch-<label>[-<backend>]/ under
    # DEV_DIR, as EXECUTORCH_TAG does), not an {ENGINES_DIR} side build
    engine_dir = (f"{ENGINES_DIR}/{args.engine_build}"
                  if args.engine_build and args.runtime != "executorch" else None)
    if args.runtime == "executorch":
        if args.backend not in EXECUTORCH_BACKENDS:
            ap.error("executorch needs --backend xnnpack|vulkan|qnn (arm identity)")
        if not args.file or not args.recipe:
            ap.error("executorch needs --file <the .pte, under ET_MODEL_DIR> and --recipe <alias>")
    elif args.backend in EXECUTORCH_BACKENDS or args.recipe:
        ap.error("--backend xnnpack|vulkan|qnn and --recipe belong to --runtime executorch")
    # the witnesses the operator supplies for a pair comparison (pairs/README.md): a bad value
    # stops here, before any device call
    try:
        reservation = parse_reservation(os.environ.get("BENCH_RESERVATION"))
        witness_path = os.environ.get("BENCH_ACCURACY_WITNESS")
        accuracy_witness = None if witness_path is None else load_accuracy_witness(witness_path)
    except ValueError as e:
        raise SystemExit(str(e))
    if args.dry_run:
        return dry_run(args, arm, engine_dir)

    if endurance_cell.ENDURANCE_TASK.match(args.task):
        if args.runtime != "litert-lm":
            ap.error("endurance-chat is litert-lm-only (needs the persistent-"
                     "conversation driver; methodology/endurance.md)")
        if args.runs > 1:
            print(f"WARNING --runs {args.runs} ignored for endurance — one "
                  "session per invocation; sessions are never pooled",
                  file=sys.stderr)
        return endurance_cell.run(args)

    pins = load_pins(args.serial)

    listed = None
    if manifest := os.environ.get("BENCH_WEEK_FILES"):
        with open(manifest) as fh:
            listed = json.load(fh)[args.model_id][args.file]
    et = cell_file = None
    if args.runtime == "executorch":
        try:
            if listed:
                et = parsers.executorch_listed(listed, args.file, args.task, args.recipe)
                et.update(pte=listed["local"], tokenizer=listed["tokenizer"]["local"])
            else:
                et = parsers.executorch_inputs(EXECUTORCH_MODEL_DIR, args.file, args.task, args.recipe, ROOT)
        except ValueError as e:
            raise SystemExit(f"executorch: {e}")
        # ensure_model pushes the staged .pte from its local path; capture_stem keys the
        # records on the cells' file=, as run_campaign does
        cell_file, args.file = args.file, et["pte"]
    ort_model = ort_threads = None
    if ort:
        tool = "model_benchmark" if native else "ortgenai_run"
        if not ortgenai_present(args.serial, tool):
            raise SystemExit(f"{ORTGENAI_DIR}/{tool} is not on the device: push android/bin/{ORTGENAI_FOLDER}/ "
                             f"to {ORTGENAI_DIR}/ (android/README.md)")
        local, files = resolve_ortgenai_folder(args.model_id, args.file, args.revision)
        recipe = ortgenai_recipe.lookup(args.model_id, args.file, files["model.onnx"]["sha256"])
        if not recipe:
            raise SystemExit(f"{args.model_id} {args.file} (model.onnx sha256 {files['model.onnx']['sha256'][:12]}) "
                             "has no recipe label in models/ortgenai-recipes.json (quant-label-rule); register it: "
                             + ortgenai_recipe.register_command(local, args.model_id, args.file, args.revision))
        model_dev, model_local = ortgenai_dev_dir(args.model_id, args.file), os.path.join(local, "model.onnx")
        ort_search = ortgenai_search(local) if native else None
        ort_threads = ortgenai_folder_threads(local)
        push_ortgenai_folder(local, files, model_dev, args.serial)
        if not ortgenai_folder_stays():
            # the folder leaves the phone when this invocation ends (run_campaign.py sets
            # BENCH_ORTGENAI_KEEP_MODEL=1 and removes it when the campaign ends)
            atexit.register(remove_ortgenai_folder, model_dev, args.serial)
        ort_model = {"id": args.model_id, **({"hfRevision": args.revision} if args.revision else {}),
                     "quantization": recipe["label"], "file": args.file,
                     "sha256": files["model.onnx"]["sha256"],
                     # the weights the engine loads: model.onnx and its external data file
                     "bytes": sum(files[n]["bytes"] for n in ("model.onnx", "model.onnx.data") if n in files),
                     "files": files}
    elif listed:
        model_local = listed["local"]
        model_dev = f"{DEV_DIR}/models/{device_name(args.model_id, args.runtime, cell_file or args.file)}"
        push_verified(model_local, model_dev, args.serial, want_sha=listed["sha256"])
    else:
        model_dev, model_local = ensure_model(args.model_id, args.file, args.runtime, args.serial, args.revision)
    if drafter_path(args):
        ensure_model(args.model_id, args.drafter_file, args.runtime, args.serial)
    if et:
        args.file = cell_file
    large = over_limit(args.model_id, args.runtime, args.file, args.revision, None if listed else phone_settings.key_of(args.serial), args.backend,
                       checked_sha=DEVICE_SHA.get(model_dev))
    if large:
        raise SystemExit(large)
    # model.sha256 = the sha256 push_verified checked on the phone (since 2026-10-15; before,
    # the host file's, which a same-size copy on the phone need not match). Only a caller that
    # stubs ensure_model (test_longctx.py) leaves none: the host file's, named as such.
    model_sha = DEVICE_SHA.get(f"{model_dev}/model.onnx" if ort else model_dev)
    model_sha_source = "device"
    if model_sha is None:
        model_sha, model_sha_source = (ort_model["sha256"] if ort else sha256_file(model_local)), "host"
    # model.bytes = the size of the copy on the phone, read once, where its sha256 was checked
    # there (an ORT folder's record has its own, ort_model)
    model_bytes = device_bytes(model_dev, args.serial) if not ort and model_sha_source == "device" else None
    prompt_dev = budget = prompt_text = prompt_ver = None
    if args.native_prompt == "text":
        prompt_dev, _ = push_prompt(args.task, args.serial, args.native_prompt)
    elif not args.task.startswith("native-benchmark-"):
        prompt_dev, budget = push_prompt(args.task, args.serial)
        prompt_ver = prompt_version(args.task)
        if engine_dir and args.backend:  # the text the chat tool echoes before its reply (llama_cli_reply)
            with open(os.path.join(ROOT, "prompts", "text", f"{args.task}.txt"), encoding="utf-8") as fh:
                prompt_text = fh.read()
    # a LiteRT-LM cpu / gpu build other than the flat pin: the flat build's commands and
    # records, plus the build's tag, its env + command, its lines and YNNPACK's; it reads the
    # model through a link in its own dir, so its caches stay apart from the flat build's
    # (side_model_path)
    litert_side = args.runtime == "litert-lm" and bool(engine_dir) and args.backend in ("cpu", "gpu")
    model_cmd = model_dev
    two_pass = counts_second_pass(args.runtime, args.task)  # same-state-rule
    pass_stamp = "" if not two_pass else FIRST_PASS_STAMP if args.first_pass_only else TWO_PASS_STAMP
    if litert_side:
        model_cmd = side_model_path(engine_dir, model_dev)
    model_cmd = prompt_model_path(model_cmd, args.native_prompt)
    dev = device_info(args.serial)
    plan = settings("android", sys.modules[__name__],
        args.runtime, args.backend, model_cmd, args.task,
        prompt_dev, budget, args.max_tokens, args.context_tokens, engine_dir=engine_dir,
        ynnpack=args.ynnpack, engine_build=args.engine_build, regime=args.regime, native_prompt=args.native_prompt,
        drafter=args.drafter, drafter_dev=drafter_path(args), two_pass=two_pass, settings=args.set, ubatch=args.ubatch,
        phone=dev.get("modelIdentifier"), passes=passes_asked(args))
    cmd, binname, sampler, ctx_note = plan.command
    launch_extra = plan.env
    if model_bytes is not None:     # a file above this phone's limit that runs by name: only the content its line names
        try:
            line = named_on_phone(size_exceptions(), dev.get("modelIdentifier"), args.runtime, args.backend, f"{args.model_id}/{args.file}", model_bytes, model_sha)
        except ValueError as e:
            raise SystemExit(f"not started: {e}")
        if line:
            print(line)
    mask = phone_settings.cpu_mask(args.runtime, dev.get("modelIdentifier"), CPU_MASK)
    if CPU_MASK is None:
        print(phone_settings.mask_words(args.runtime, dev.get("modelIdentifier")))
    cpu_threads = phone_settings.threads(args.runtime, args.backend, dev.get("modelIdentifier"))
    clock_limit, clock_back = clock_limits(args.backend, args.clock_wait)
    pass_files = push_two_pass(args.task, model_dev, args.serial, plan.record, bool(args.drafter)) if two_pass and args.runtime == "llama.cpp" else {}
    rest = second_pass_rest(args.runtime, args.backend, args.engine_build) if two_pass else 0
    # --regime warm (warm_capable, checked above): one launch of WARM_ITERATIONS iterations, one record
    # per run from the last one (the parse below)
    warm = args.regime == "warm"
    # the launches of one run: one, or a llama-bench row's two (LLAMA_BENCH_PHASES)
    two_launch = llama_bench_two_launch(args.runtime, args.task)
    phase_cmds = [(None, cmd)]
    if two_launch:
        phases = [settings("android", sys.modules[__name__], args.runtime, args.backend, model_cmd, args.task,
                           prompt_dev, budget, args.max_tokens, args.context_tokens, engine_dir=engine_dir,
                           ynnpack=args.ynnpack, engine_build=args.engine_build, bench_phase=phase, settings=args.set, ubatch=args.ubatch,
                           phone=dev.get("modelIdentifier"))
                  for phase in LLAMA_BENCH_PHASES]
        phase_cmds = [(name, part.command[0]) for name, part in zip(LLAMA_BENCH_PHASES, phases)]
        plan = settings("phases", phases)
    if binname == "llama-bench":
        # one record per run: the largest context any of its launches sizes
        ctx_note = max(llama_bench_context(args.task, phase) for phase, _ in phase_cmds)
    litert_npu = args.runtime == "litert-lm" and bool(engine_dir) and args.backend == "npu"
    quantization = None
    if litert_npu:  # the label and the KV cache of an own NPU export, by its sha256
        quantization, ctx_note = own_npu_bundle(model_sha)
    environment = settings("android-env", sys.modules[__name__], engine_dir, args.backend, args.runtime,
                           dev.get("modelIdentifier"), extra=launch_extra)
    env = environment.command
    plan.record.update(environment.record)
    if mask:
        plan.record["taskset"] = mask
    # conditions.engineCommand of a run: its launches' commands in order, "; " between them
    shown_cmd = " ; ".join(f"{env} {c}" for _, c in phase_cmds)
    shown_bare = " ; ".join(c for _, c in phase_cmds)
    if et:
        tokenizer_dev, rendered_dev = executorch_device_paths(model_dev, args.task)
        push_exact(et["tokenizer"], tokenizer_dev, args.serial)
        if et["runner"] == "llama_main":
            push_exact(et["prompt"], rendered_dev, args.serial)
    engine_version, engine_artifact = observed_engine(binname, pins, args.serial, engine_dir)
    kernels = kernel_library(engine_dir, args.backend) if args.runtime == "llama.cpp" else None
    engine_tag = engine_version
    if not engine_tag.startswith("unknown"):
        # a pins entry may name its build for the record (ORT GenAI: the release AAR's
        # libraries + Maven's onnxruntime-android); the witness stays the tag's shas
        engine_version = pins.get(args.runtime, {}).get(engine_tag, {}).get("engine_version", engine_tag)
    elif binname == "llama-server":
        # no build on record. An own build is one with its llama-cli; a llama-server that another release left beside a
        # llama-cli that is on record is not what this row measures
        try:
            beside_it = observed_engine("llama-cli", pins, args.serial, engine_dir)[0]
        except (SystemExit, OSError, subprocess.SubprocessError):
            beside_it = "unknown"
        if not beside_it.startswith("unknown"):
            print(f"WRONG FILE, not started: llama-server ({engine_artifact}) is not the one of {beside_it}, whose llama-cli lies "
                  "beside it — push that release's llama-server and libraries (android/README.md, 'Push runtime to the device')",
                  flush=True)
            return 5
    if args.beside:
        engine_version = stamped_release(engine_version, args.beside)
    if args.beside and (engine_tag != args.engine_build or engine_version != args.beside):
        # a beside= row stamps its own release or nothing, in a sitting or not: any other build's
        # record would land in the pinned row's cell on the page. The build it ran is conditions.engineBuild
        print(f"PIN MISMATCH before launch: beside={args.beside} on {args.engine_build} but {binname} is {engine_tag} "
              f"({engine_artifact}) — push that release's side build (android/README.md, 'Side builds')", flush=True)
        return 5
    if os.environ.get("BENCH_SITTING") == "1":
        # the expected build: the cell's side build, else the engine's current Android pin
        # (engine-pins.json android_pins: one place, bumped by hand); the field follows the
        # launched tool as observed_engine reads it (a llama-bench cell compared llama-bench's
        # sha with llama_cli_sha256 and always stopped here before 2026-10-07; a litert_lm_main
        # short-chat cell compared it with litert_lm_advanced_main_sha256, and the tag was a
        # literal v0.16.0, before 2026-10-15); a build the registry does not hold stops too.
        # executorch (no --engine-build): the tag's pin, one sha per runner and build —
        # <runner>_sha256 for the XNNPACK build, <runner>_<backend>_sha256 for
        # executorch-<tag>-<backend>/ (every executorch cell stopped here before 2026-10-08)
        expected_version = args.engine_build or pins.get("android_pins", {}).get(args.runtime)
        expected_field = pin_key(binname)[1]
        if et:
            runner = binname.split("/", 1)[1]
            expected_field = (f"{runner}_sha256" if args.backend == "xnnpack"
                              else f"{runner}_{args.backend}_sha256")
        pinned = pins.get(args.runtime, {}).get(expected_version, {}).get(expected_field)
        if not expected_version or engine_tag != expected_version or engine_artifact != pinned:
            print(f"PIN MISMATCH before launch: {binname} {engine_version} {engine_artifact} "
                  f"(expected {expected_version or 'no android_pins entry for ' + args.runtime} "
                  f"{expected_field} {pinned})", flush=True)
            return 5
    if model_cmd != model_dev:     # after the witness: a folder made for a build that is not there would keep the build from being sent
        adb(["shell", f"mkdir -p {os.path.dirname(model_cmd)} && ln -sf {model_dev} {model_cmd}"], args.serial)
    paired = two_pass or context_prompt(args.runtime, args.task, args.context_tokens)
    litert_chat = args.runtime == "litert-lm" and not (paired or native or litert_npu)
    extended = paired or litert_chat or args.round_index is not None or (
        args.context_tokens is not None and not args.task.startswith(("native-", "endurance-")))

    # firstEver detection: marker beside the on-device caches (see module doc).
    cache_built = True
    marker = None
    if args.runtime == "litert-lm":
        # a side build's caches are its own, beside its link to the model (side_model_path): its
        # marker names the build and that cache place (".sidecache": a marker written while the
        # side builds still read the flat path describes caches they no longer read), and
        # each CPU arm keeps its own. A GPU side build's marker counts only while its
        # program cache is there (a removed side dir leaves the markers behind).
        marker = litert_marker(model_dev, arm, args.engine_build if litert_side else None)
        if paired and not litert_npu:  # the caches of a launch that names its context
            marker = marker.replace(".cachebuilt", f".{engine_artifact}.ctx{ctx_note}.cachebuilt")
        cache_there = (f" && ls {model_cmd}_*_mldrift_program_cache.bin >/dev/null 2>&1"
                       if model_cmd != model_dev and args.backend == "gpu" else "")
        out = adb(["shell", f"ls {marker} >/dev/null 2>&1{cache_there} && echo present || echo absent"],
                  args.serial)
        cache_built = "present" in out
    elif engine_dir and args.backend == "gpu" and binname != "llama-bench":
        # The side build's OpenCL program cache (launch_env): the first chat launch compiles
        # the programs into it (17.7 s at load on the S26, 2026-10-07; 40 ms from the cache
        # after). litert's marker scheme, one marker per model, build and attention setting, and a cache
        # dir without a program reads as not built whatever the markers say (a re-pushed
        # build). llama-bench compiles at load too, but times after its warmup run.
        attention = ".onchip" if launch_extra.get("GGML_OPENCL_FA_GMEM") == "1" else ""
        marker = (f"{DEV_DIR}/markers/"
                  f"{os.path.basename(model_dev)}.{arm}.{engine_artifact}{attention}.cachebuilt")
        out = adb(["shell", f"ls {marker} >/dev/null 2>&1 && ls {engine_dir}/clcache/*.clbin "
                            ">/dev/null 2>&1 && echo present || echo absent"], args.serial)
        cache_built = "present" in out

    os.makedirs(args.out, exist_ok=True)
    unit = phone_unit(args.serial)
    day = bench_common.build_day(engine_version, pins.get(args.runtime, {}).get(engine_tag, {}).get("built"))
    gpu_memory.start(args.backend)
    ok, ends = 0, []
    # same-state-rule: the launch that builds the engine's caches is no run of the cell, and one more takes its place. Not in
    # round mode, whose rounds hold one launch of every cell
    runs = args.runs + (1 if two_pass and args.round_index is None and (args.first_ever or not cache_built) else 0)
    i = 0
    while i < runs:
        i += 1
        if i > 1 and args.cooldown:
            time.sleep(args.cooldown)
        launches = []
        for k, (phase, launch_cmd) in enumerate(phase_cmds):
            pause = 0
            if k:
                # between a llama-bench run's two launches: the row's cooldown (run_campaign.py
                # passes it), within the sitting's deadline
                pause = max(0, min(args.launch_cooldown,
                                   float(os.environ.get("BENCH_SESSION_DEADLINE", "inf")) - time.time()))
                time.sleep(pause)
                why = args.battery_max and battery_wait(args.battery_max, args.serial, until=float(
                    os.environ.get("BENCH_GATE_DEADLINE") or "inf") - launches[0]["elapsed"])
                if why:
                    print(f"battery gate: no {phase} launch, the run has no record: {why}")
                    return TOO_WARM
            cool = (wait_cool(args.serial, args.out) if COOL_START_C and args.backend in CPU_BACKENDS
                    and COOL_REGIME in (None, "", args.regime) else None)
            waited = time.time()
            start_capped = wait_cpu_uncapped(args.serial, args.out, clock_limit, clock_back)
            clock_wait = ({"waitedSeconds": round(time.time() - waited, 1), "limitSeconds": clock_limit, "timedOut": start_capped}
                          if phone_settings.on_cpu(args.backend) else None)
            raw_status, thermal_name = thermal_status(args.serial)
            batt = battery(args.serial)
            screen = screen_conditions(args.serial)
            t0 = time.time()
            limit = longest_launch(args.timeout, two_pass, rest, passes_asked(args))
            hung, console = "", None
            try:
                console, exit_code, rss_mb = run_once(launch_cmd, binname, args.serial, limit, env, sockets=ort, mask=mask, kernels=kernels)
                if args.beside and binname == "llama-server":   # its script has a limit too (PASS_LIMIT), which may come first
                    hung = parsers.llama_two_pass_gave_up(console)
            except subprocess.TimeoutExpired:
                if not args.beside:
                    raise
                hung = f"the launch did not end within {limit} s"
            if hung:
                # a newer release beside the pinned row reached the limit its caller gave it (run_campaign.beside_limit):
                # no record, and no return before the phone's process list shows the engine gone (scripts/beside_guard.py)
                print(f"CUT {arm} {args.model_id} {args.task} beside={args.beside}: {hung}", flush=True)
                # a script that gave up had all its time: only a launch that its caller cut can have met the night's end
                return end_of_cut(args.serial, t0, limit if console is None else time.time() - t0)
            elapsed = time.time() - t0
            cpu_cond, cpu_capped = cpu_conditions(console, mask)
            launches.append({"phase": phase, "command": launch_cmd, "pauseBefore": pause,
                             "cool": cool, "startCapped": start_capped, "clockWait": clock_wait, "thermal": (raw_status, thermal_name),
                             "battery": batt, "screen": screen, "started": t0, "elapsed": elapsed,
                             "console": console, "exitCode": exit_code, "cpuCond": cpu_cond,
                             "cpuCapped": cpu_capped})
        if two_launch:
            # the run's reads from both launches (two_launch_run); battery and screen = the first's
            run = two_launch_run(launches)
            console, exit_code, rss_mb, elapsed = run["console"], run["exitCode"], run["rssMB"], run["elapsed"]
            (raw_status, thermal_name), start_capped = run["thermal"], run["startCapped"]
            cpu_cond, cpu_capped = run["cpuCond"], run["cpuCapped"]
            batt, screen = launches[0]["battery"], launches[0]["screen"]
        # a measurement condition, not an engine failure: kept out of launch_checks, so
        # the run's OK / exit code / firstEver marker stay what the engine made them
        cpu_flags = (["cpu-capped"] if cpu_capped else []) + (["cpu-capped-at-start"] if start_capped else [])
        cool = start_temperature([launch["cool"] for launch in launches])
        if cool:
            cpu_flags += ["warm-start"] if cool["warmStart"] else []
            cpu_flags += ["start-temperature-unread"] if cool["startC"] is None else []
        launch_id = str(uuid.uuid4()) if extended else None
        launch_checks = {}
        tests = None
        bench_flags, bench_cond = [], {}
        warm_flags, warm_cond = [], {}  # --regime warm: its flags and conditions (the parse below)

        if paired or litert_chat:
            if two_pass:
                passes, launch_checks = two_pass_launch(console, args.runtime, None if litert_npu else ctx_note,
                                                        args.max_tokens or budget, rest, mask, passes_asked(args), et=et,
                                                        sent=launches[0]["started"])
                iteration_metrics = [one["metrics"] for one in passes]
                if et:
                    et_fields = executorch_pass_fields(passes, et, args.max_tokens or budget, args.context_tokens, cpu_threads)
                elif ort:
                    ort_report, ort_loaded = (passes[1]["read"].get(k) for k in ("report", "libraries"))
                    ort_text = passes[1]["reply"]
            else:
                iteration_metrics, launch_checks = parsers.context_prompt_results(
                    console, args.context_tokens, args.max_tokens or budget)
            if STRICT_SMOKE and args.task == "long-context-2048-gen256" and any(
                    m.get("promptTokenCount", 0) < 1000 for m in iteration_metrics):
                launch_checks["protocolFlags"].append("real-long-prompt-not-prefilled")
            # Missing iterations still leave failed records and the whole log.
            iteration_metrics += [{} for _ in range(max(0, (passes_asked(args) if two_pass else 2 if paired else 1) - len(iteration_metrics)))]
            cold = True
            metrics = iteration_metrics[0]
        elif two_launch:
            metrics, bench_flags = llama_bench_rates(launches, native)
            tests = [t for launch in launches for t in launch["tests"]]
            bench_cond = {"launches": [{
                "phase": launch["phase"],
                "engineCommand": f"{env} {launch['command']}" if engine_dir else launch["command"],
                **({"cooldownBeforeSeconds": round(launch["pauseBefore"], 1)} if n else {}),
                "startedAt": datetime.datetime.fromtimestamp(launch["started"], datetime.timezone.utc)
                .strftime("%Y-%m-%dT%H:%M:%SZ"),
                "elapsedSeconds": round(launch["elapsed"], 1), "exitCode": launch["exitCode"],
                "thermalRawStatus": launch["thermal"][0], "initialThermalState": launch["thermal"][1],
                **launch["screen"], "batteryLevel": launch["battery"]["batteryLevel"],
                "batteryTemperatureInitialC": launch["battery"].get("temperatureC"),
                **({"clockWait": launch["clockWait"]} if launch["clockWait"] else {}),
                "cpuCappedAtStart": launch["startCapped"], **launch["cpuCond"], "cpuCapped": launch["cpuCapped"],
                "llamaBenchTests": llama_bench_tests(launch),
            } for n, launch in enumerate(launches)]}
            cold = False  # llama-bench repeats in-process (warm-ish regime)
        elif args.runtime == "llama.cpp":
            metrics = parsers.parse_llama_cli(console)
            cold = True
        elif et:
            et_fields = executorch_fields(console, et, args.max_tokens or budget, args.context_tokens, cpu_threads, warm)
            metrics = dict(et_fields["metrics"])
            cold = not warm
        elif ort and native:
            # model_benchmark's own counts are the check: a run whose logged prefill or decode
            # count is not the cell's keeps its record and log, flagged, out of every pool
            metrics, ort_report, native_flags = parsers.parse_ortgenai_model_benchmark(console, *native, warmups=int(warm))
            ort_loaded, ort_text = [], None
            if native_flags:
                launch_checks.setdefault("protocolFlags", []).extend(native_flags)
            cold = not warm
        elif ort:
            metrics, ort_report, ort_loaded, ort_text = parsers.parse_ortgenai(console)
            cold = True
        elif litert_npu and native:
            # the engine's own BenchmarkInfo counts are the check (one prefill turn of P tokens,
            # one decode turn of D): a run whose counts differ keeps its record and log, flagged
            # in conditions.protocolFlags, is not an OK run here (no cache marker either) and is in
            # no number (scripts/run_flags.py)
            metrics = parsers.parse_litert(console)
            npu_counts = parsers.litert_native_counts(console, *native)
            if npu_counts["flags"]:
                launch_checks.setdefault("protocolFlags", []).extend(npu_counts["flags"])
            cold = True
        elif warm:
            metrics, warm_flags, warm_cond = warm_launch(console, native)
            cold = False
            if args.backend == "cpu" and os.environ.get("BENCH_WARM_REST"):
                warm_cond["restBeforeSecondPassSeconds"] = WARM_REST
                times = parsers.litert_pass_times(console)
                if metrics and len(times) == WARM_ITERATIONS:
                    clock, _ = pass_cpu_conditions(console, *times[-1], mask, require_start=True)
                    warm_cond.update(clock)
        else:
            metrics = parsers.parse_litert(console)
            cold = True
        # side build: the engine's own device lines (parsers.llama_backend_lines /
        # litert_npu_lines) say which device this launch registered and used; one that does
        # not show the cell's device measured another one — kept, flagged, out of every pool
        # and not an OK run
        side_cond, backend_flags = {}, []
        if litert_npu:
            lines = parsers.litert_npu_lines(console)
            # the engine's own echo of the setting (its executor_settings dump), absent = null
            echo = next((ln.split(": ", 1)[1] for ln in lines
                         if ln.startswith("use_hw_cache_update_for_npu: ")), None)
            side_cond = {"engineBuild": args.engine_build,
                         "hwCacheUpdateForNpu": {"true": True, "false": False}.get(echo),
                         "engineCommand": f"{env} {cmd}", "backendRegistered": lines}
            if not parsers.litert_npu_registered(lines):
                backend_flags = ["backend-not-registered"]
        elif litert_side or plain_arm(arm) == "litert-lm-cpu":
            side_cond = parsers.litert_backend_conditions(console, args.backend, args.ynnpack, litert_side)
            # the command of the pinned build too: it says that no thread count was given
            side_cond["engineCommand"] = f"{env} {cmd}" if litert_side else cmd
            if litert_side:
                side_cond["engineBuild"] = args.engine_build
            if "backendOffReason" in side_cond:
                backend_flags = ["backend-not-registered"]
        elif et and args.engine_build:
            # an ExecuTorch build other than the pinned tag (its runner dirs carry the label)
            side_cond = {"engineBuild": args.engine_build}
        elif engine_dir and not args.backend:
            # a llama.cpp CPU side build: the build and the exact command(s); it runs on the CPU
            # as the flat build does, so there is no device to witness; a Snapdragon build could leave the CPU
            side_cond = {"engineBuild": args.engine_build, "engineCommand": shown_cmd}
            if engine_dir.endswith("-snapdragon"):
                stayed, backend_flags = snapdragon_cpu(console, binname, tests)
                side_cond.update(stayed)
        elif engine_dir:
            device = LLAMA_DEVICES[args.backend]
            bench = binname == "llama-bench"
            lines = (parsers.llama_bench_device_lines(tests) if bench
                     else parsers.llama_backend_lines(console))
            side_cond = {"engineBuild": args.engine_build, "ggmlDevice": device, "nGpuLayers": 99,
                         **script_conditions(shown_cmd),
                         "flashAttn": "auto (llama-bench default)" if bench else "on",
                         **({"ubatch": "512 (llama-bench default)"} if "-ub" not in plan.record else {}),
                         "engineCommand": shown_cmd,
                         "backendRegistered": lines}
            if not parsers.llama_backend_registered(lines, device, LLAMA_DEVICE_BUFFERS[device],
                                                    binname, tests):
                backend_flags = ["backend-not-registered"]
            if kernels:
                kernel_cond, kernel_flags = kernel_library_seen(console, len(phase_cmds))
                side_cond.update(kernel_cond)
                backend_flags += kernel_flags
            if args.backend == "gpu":
                fa_cond, fa_flags = opencl_fa_gmem([launch["console"] for launch in launches],
                                                  launch_extra.get("GGML_OPENCL_FA_GMEM"))
                side_cond.update(fa_cond)
                backend_flags += fa_flags
        # every LiteRT-LM GPU launch, flat or side build: where its GPU accelerator came from, with
        # the engine's line (parsers.litert_gpu_accelerator); scripts/session_check.py holds a GPU
        # row that is not prebuilt-dynamic (gpu-accelerator-static, docs/session-check-v1.md)
        accel_cond = {}
        if plain_arm(arm) == "litert-lm-gpu":
            accel_value, accel_line = parsers.litert_gpu_accelerator(console)
            accel_cond = {"gpuAccelerator": accel_value, "gpuAcceleratorLine": accel_line,
                          "gpuPrograms": parsers.litert_gpu_programs(console)}

        drafts = parsers.drafted(console)
        drafter_flags = parsers.drafter_flags(drafts, args.drafter)
        if extended and not (paired or litert_chat):
            invalid = console.lower().count("invalid decode")
            launch_checks = {"invalidDecodeCount": invalid,
                             "protocolFlags": ["invalid-decode"] if invalid else []}
        if extended and exit_code != 0:
            launch_checks["protocolFlags"].append(f"engine-exit-{exit_code}")
        if extended and "HOST_ADB_FAILURE:" in console:
            launch_checks["protocolFlags"].append("host-adb-failure")
        if et and et_fields["flags"]:
            launch_checks.setdefault("protocolFlags", []).extend(et_fields["flags"])
        part_cond, part_flags = {}, []
        if args.runtime == "llama.cpp":
            part_cond = {"engineParts": parsers.llama_engine_parts(console)}
            part_flags, part_why = parsers.llama_part_flags(console, exit_code, args.engine_build if engine_dir else None,
                                                            engine_version, beside=bool(args.beside))
        if args.native_prompt == "text" and not warm and not litert_npu:
            launch_checks.setdefault("protocolFlags", []).extend(parsers.litert_native_counts(console, *native)["flags"])
        if warm_flags:
            # after the round-mode block above, which starts launch_checks afresh: a warm launch's
            # iteration count and counts stay flagged in either mode, the run is not OK and writes no
            # cache marker (below)
            launch_checks.setdefault("protocolFlags", []).extend(warm_flags)
        try:
            end_status, end_name = thermal_status(args.serial)
            end_batt = battery(args.serial)
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
            if not STRICT_SMOKE:
                raise
            end_status, end_name, end_batt = None, "unavailable", {}
            launch_checks.setdefault("protocolFlags", []).append("end-state-unavailable")
        metrics.update({
            "coldRun": cold,
            "harnessStamp": HARNESS_STAMP + (LLAMA_BENCH_STAMP.format(depth=native[0]) if two_launch
                                             else pass_stamp),
            "initialThermalState": thermal_name,
            "finalThermalState": end_name,
        })
        # the sampler also runs through a BENCH_WARM_REST pause, so the median would be the idle state: not written then
        if rss_mb is not None and not (WARM_REST and args.regime == "warm" and args.backend == "cpu"):
            metrics["memoryMedianResidentMB"] = rss_mb
        high_water = [int(line.split()[1]) for line in console.splitlines() if line.startswith("VmHWM:")]
        if high_water:
            metrics["memoryPeakResidentMB"] = max(high_water) / 1024
        if et:
            metrics["harnessStamp"] = HARNESS_STAMP + executorch_stamp(args.backend, dev.get("modelIdentifier")) + pass_stamp
            engine_peak = metrics.get("memoryPeakEngineReportedMB")
            if engine_peak and engine_peak > metrics.get("memoryPeakResidentMB", 0):
                metrics["memoryPeakResidentMB"] = engine_peak
        # every run until the first clean exit is (or may be finishing) the
        # cache build; the first run that exits 0 writes the marker. A marker without its cache
        # (deleted to make room) does not hide the build: the launch's own log has the last word
        wrote = parsers.builds_weight_cache(arm, console)
        rebuilt = cache_built and wrote
        metrics["firstEver"] = bool((args.first_ever and i == 1) or not cache_built or rebuilt)
        # as for a cache that was not there (above). A forced-count row on the CPU goes by the log alone, as the summary does
        # when it leaves the launch out (build_summary.wrote_cache)
        if args.round_index is None and runs == args.runs and (rebuilt and two_pass
                                                               or wrote and native and arm.startswith("litert-lm-cpu")):
            runs += 1
        if warm:
            # the measured iteration runs after the warmup iteration in the same process: whatever the
            # first launch builds (the GPU program cache, the XNNPACK cache) iteration 1 has built, so
            # the record is never firstEver; the marker below still follows the first clean launch
            metrics["firstEver"] = False
        if (exit_code == 0 and not cache_built and not launch_checks.get("protocolFlags")
                and not backend_flags and not drafter_flags):
            adb(["shell", f"mkdir -p {DEV_DIR}/markers && touch {marker}"], args.serial)
            cache_built = True

        now = datetime.datetime.now(datetime.timezone.utc)
        iso = now.strftime("%Y-%m-%dT%H:%M:%SZ")
        # filename stamp carries microseconds: two 1-run invocations of the
        # same cell inside one second silently OVERWROTE each other's record
        # and log (stored-report-rule) — caught by selftest.py on a fast CI
        # runner, where two payload rounds landed in the same second
        stamp = now.strftime("%Y-%m-%dT%H-%M-%S.%f")
        stem = capture_stem(args.runtime, args.backend, args.model_id, args.task,
                            args.file, args.context_tokens, args.round_index is not None,
                            ynnpack=args.ynnpack, regime=args.regime, beside=args.beside, drafter=args.drafter,
                            settings=args.set, native_prompt=args.native_prompt)
        console_name = f"{stem}_{stamp}_run{i}.log"
        with open(os.path.join(args.out, console_name), "w", encoding="utf-8") as fh:
            fh.write(console)

        rec = {
            "schemaVersion": 1,
            "id": str(uuid.uuid4()),
            "runtime": arm,
            "engineVersion": engine_version,
            "engineArtifact": engine_artifact,
            "model": ort_model or {"id": args.model_id, "quantization": quantization or guess_quant(model_dev),
                                   "file": os.path.basename(model_dev), "sha256": model_sha,
                                   **({"bytes": model_bytes} if model_bytes is not None else {})},
            "task": args.task,
            "timestamp": iso,
            # the serial as its sha256 only: a raw serial never goes into a record
            "device": {**dev, "batteryLevel": batt["batteryLevel"],
                       "batteryState": batt["batteryState"],
                       **({"serialSha256": hashlib.sha256(args.serial.encode()).hexdigest()}
                          if args.serial and not listed else {})},
            **({"unit": unit} if unit else {}),
            **({"release_day": day} if day else {}),
            "conditions": {"sampler": sampler,
                           "cpuAffinity": f"taskset {mask}" if mask else "none",
                           "cpuSetupForm": CPU_SETUP_FORM,
                           # the number of threads stands in it, which an order on the CPU asks for; a run of two launches
                           # names its commands per launch
                           **({} if two_launch else {"engineCommand": shown_cmd if engine_dir else shown_bare}),
                           **cpu_cond,
                           **({"ubatch": int(plan.record["-ub"])} if "-ub" in plan.record else {}),
                           "contextTokens": ctx_note,
                           **({"contextTokensBasis": LLAMA_BENCH_CONTEXT_BASIS}
                              if binname == "llama-bench" else {}),
                           **({"deviceReservation": reservation} if reservation else {}),
                           **({"settings": args.set} if args.set else {}),
                           **({"promptVersion": prompt_ver} if prompt_ver else {}),
                           **(llama_chat_conditions(model_dev, two_pass, bool(args.drafter))
                              if args.runtime == "llama.cpp"
                              and not args.task.startswith("native-") else {}),
                           **(litert_chat_conditions(cmd)
                              if args.runtime.startswith("litert-lm") else {}),
                           "thermalRawStatus": raw_status,
                           "thermalRawStatusFinal": end_status,
                           "batteryTemperatureInitialC": batt.get("temperatureC"),
                           "batteryTemperatureFinalC": end_batt.get("temperatureC"),
                           **({"clockWait": launches[0]["clockWait"]} if launches[0]["clockWait"] and not two_launch else {}),
                           **screen, "elapsedSeconds": round(elapsed, 1),
                           **guessing_conditions(cmd), "exitCode": exit_code, **side_cond, **part_cond, **accel_cond, **bench_cond},
            "metrics": metrics,
            "provenance": {"rawLog": console_name, "harness": "android/bench/run_cell.py",
                           "rssBasis": RSS_BASIS + (LITERT_NPU_RSS_NOTE if litert_npu
                                                    else SIDE_RSS_NOTE if engine_dir and args.backend
                                                    and not litert_side
                                                    else LITERT_GPU_RSS_NOTE if plain_arm(arm) == "litert-lm-gpu"
                                                    else ""),
                           "modelShaSource": model_sha_source, **pass_files},
        }
        if args.native_prompt == "text":
            rec["conditions"]["nativePrompt"] = "text"
            if launch_checks.get("protocolFlags"):
                rec["conditions"]["protocolFlags"] = list(launch_checks["protocolFlags"])
            metrics["harnessStamp"] += "+text-prompt"
        gpu_memory.into_record(rec, console)
        if et:
            rec["model"].update(et_fields["model"])
            rec["conditions"].update(et_fields["conditions"], warm=warm)
            rec["provenance"].update(et_fields["provenance"])
            rec["provenance"]["rssBasis"] += EXECUTORCH_RSS_NOTE[et["runner"]]
            rec["outputSample"] = (et_fields["text"] or "")[:200]
            if launch_checks.get("protocolFlags"):
                rec["conditions"]["protocolFlags"] = list(launch_checks["protocolFlags"])
        accuracy = record_accuracy(accuracy_witness, rec["model"]["sha256"])
        if accuracy:
            rec["accuracy"] = accuracy
        if ort and native:
            sockets = engine_sockets(console)
            if sockets is not None:
                rec["conditions"]["engineSockets"] = sockets
            rec["conditions"].update({
                "telemetry": ORTGENAI_TELEMETRY, "metricDefinitions": ORTGENAI_MB_METRICS,
                "threads": "engine default", "engineCommand": f"{env} {cmd}",
                # every value model_benchmark printed (its stats blocks, latencies, peak
                # working set) and the counts read from them
                "engineReport": ort_report,
                "nativeBenchmark": {
                    "tool": "model_benchmark (onnxruntime-genai benchmark/c v0.17.0, unchanged)",
                    "requestedPrefillTokens": native[0], "requestedDecodeTokens": native[1],
                    "loggedPromptTokens": ort_report.get("prompt_tokens"),
                    "prefillCalls": ort_report.get("prefill_calls"),
                    "prefillTokensPerCall": ort_report.get("prefill_tokens_per_call"),
                    "sampledFromPrefill": ort_report.get("sampled_from_prefill"),
                    "decodeForwardSteps": ort_report.get("decode_forward_steps"),
                    "generatedTokens": ort_report.get("generated_tokens"),
                    "promptSource": "random token ids in [0, 99] (--use_random_tokens), no text",
                    "decodeStop": "min_length = prompt + decode: EOS cannot end it",
                    "countsMatch": not native_flags},
                # the pick model_benchmark leaves to the folder (genai_config.json "search")
                "searchConfig": ort_search,
                **({"regime": "warm", "warmup": "model_benchmark -w 1: one iteration of the same ids and the same number of "
                                                "tokens before the measured one; the tool prints of it the prompt's time only"}
                   if warm else {}),
            })
            if launch_checks.get("protocolFlags"):
                rec["conditions"]["protocolFlags"] = list(launch_checks["protocolFlags"])
        elif litert_npu and native:
            rec["conditions"]["nativeBenchmark"] = {
                "tool": f"{LITERT_NPU_TOOL} --benchmark (the side build's, unchanged)",
                "requestedPrefillTokens": native[0], "requestedDecodeTokens": native[1],
                # BenchmarkInfo's turns (the last block): one prefill turn = one Prefill call,
                # which the NPU executor splits over the bundle's prefill signatures
                "prefillTurns": npu_counts["prefillTurns"], "loggedPrefillTokens": npu_counts["prefillTokens"],
                "decodeTurns": npu_counts["decodeTurns"], "loggedDecodeTokens": npu_counts["decodeTokens"],
                "promptSource": ("long-context text truncated to the prefill count" if args.native_prompt == "text" else
                                 "the engine's default prompt text tokenized without a template, its "
                                 "ids resized to the prefill count (zeros after them), no prompt file"),
                "decodeStop": "the benchmark decode count: stop tokens are not read while it is set",
                "countsMatch": not npu_counts["flags"]}
            if launch_checks.get("protocolFlags"):
                rec["conditions"]["protocolFlags"] = list(launch_checks["protocolFlags"])
        elif warm:
            # conditions.regime "warm", conditions.warmupIteration (iteration 1's rates and counts, or
            # null when no iteration was parsed) and the iteration / count witness; the flags of a
            # launch with another iteration count or other counts (failed-runs-stay)
            rec["conditions"].update(warm_cond)
            if launch_checks.get("protocolFlags"):
                rec["conditions"]["protocolFlags"] = list(launch_checks["protocolFlags"])
        elif ort:
            sockets = engine_sockets(console)
            if sockets is not None:
                rec["conditions"]["engineSockets"] = sockets
            rec["conditions"].update({
                "chatMode": ORTGENAI_CHAT_MODE, "telemetry": ORTGENAI_TELEMETRY,
                "metricDefinitions": ORTGENAI_METRICS, "threads": "engine default",
                # every key=value of ortgenai_run's ORTGENAI line, unknown ones included
                "engineReport": ort_report,
                # the libraries the engine process mapped (ORTGENAI_LIBS); their shas are the
                # witness's (observed_engine checks them against the pins entry)
                "engineLibraries": ort_loaded,
            })
            ort_text_name = f"{stem}_{stamp}_run{i}.decoded.txt"
            with open(os.path.join(args.out, ort_text_name), "w") as fh:
                fh.write(ort_text or "")
            rec["provenance"]["decodedText"] = ort_text_name
            rec["provenance"]["recipe"] = "models/ortgenai-recipes.json (scripts/ortgenai_recipe.py)"
        if args.backend in (None, "", "cpu", "xnnpack"):
            policies = cpu_reads(console)[0]
            thread_info = cpu_thread_conditions(
                args.runtime,
                [x["command"] for x in launches] if two_launch else [shown_cmd if engine_dir else shown_bare],
                console, engine_version, len(set().union(*(p["cpus"] for p in policies.values()))), ort_threads,
                rec["conditions"].get("cpuThreads"))
            if ort and "threads" in thread_info:
                # Preserve the existing policy field for both ORT record forms.
                thread_info["intraOpThreads"] = thread_info.pop("threads")
            rec["conditions"].update(thread_info)
        if cool:
            rec["conditions"]["startTemperature"] = cool
        if os.environ.get("BENCH_ROUND_PLACE"):  # run_campaign's normal mode: which launch of which round this is
            rec["conditions"]["roundPlace"] = json.loads(os.environ["BENCH_ROUND_PLACE"])
        if os.environ.get("BENCH_REST_BEFORE"):  # the rest it asked for before this launch, and whose cooldown= that was
            rec["conditions"]["restBeforeLaunch"] = (json.loads(os.environ["BENCH_REST_BEFORE"]) if i == 1
                                                     else {"seconds": args.cooldown, "from": "own"})
        if extended:
            rec["conditions"].update({
                "roundIndex": args.round_index, "launchIndex": args.launch_index,
                "launchID": launch_id,
                "elapsedScope": "both-launches-and-the-cooldown-between" if two_launch else "whole-launch",
                "stateAndMemoryScope": "both-launches" if two_launch else "whole-launch",
                "batteryLevelFinal": end_batt.get("batteryLevel"),
                "thermalGateTimedOut": args.gate_timed_out,
                "thermalGateTimeoutNonNominal": args.gate_timed_out and thermal_name != "nominal",
                "initialThermalNonNominal": thermal_name != "nominal",
                "outputTokenBudget": args.max_tokens or budget,
                "engineCommand": shown_cmd if engine_dir else shown_bare, **launch_checks,
            })
        if args.battery_max:
            # what the row's battery stop let through, launch by launch
            rec["conditions"].update({"batteryMaxC": args.battery_max,
                                      "batteryTemperatureInitialC": batt.get("temperatureC"),
                                      "batteryTemperatureFinalC": end_batt.get("temperatureC")})
            for shown, launch in zip(rec["conditions"].get("launches", ()), launches):
                shown["batteryTemperatureC"] = launch["battery"].get("temperatureC")
        rec["conditions"]["engineSettings"] = plan.record
        # Legacy paths retain their one-record shape. Context prompt iterations
        # share a launch/log/state sample, but never share token counters.
        samples = iteration_metrics if paired else [metrics]
        # text-check-rule: a context-prompt launch's decoded text is checked by
        # default (BENCH_TEXT_CHECK=0 turns it off; before 2026-10-06 it ran only
        # under BENCH_TEXT_CHECK=1, so the weekly job's 1024 cells went unchecked).
        # A FAIL keeps its records, text and log (failed-runs-stay), flags them,
        # and the summary's text_check column keeps them out of every number.
        # Single-turn LiteRT-LM prints the thought channel and reply before BenchmarkInfo.
        checking = os.environ.get("BENCH_TEXT_CHECK", "1") == "1"
        if two_pass and checking:
            printed_texts = [one["reply"] for one in passes]
        elif paired and checking:
            printed_texts = parsers.context_prompt_texts(console)
        elif (litert_chat or litert_npu) and checking:
            printed_texts = None if native else [parsers.litert_reply(console)]
        elif engine_dir and args.backend and not litert_side and binname != "llama-bench" and checking:
            printed_texts = [parsers.llama_cli_reply(console, prompt_text)]
        elif binname == "llama-cli" and long_answer(args.task) and checking:
            # the CPU's too: without a verdict its speed at that length is held against nothing
            printed_texts = [parsers.llama_cli_reply(console, prompt_text)]
        elif et and checking and et["runner"] != parsers.EXECUTORCH_NATIVE_RUNNER:
            # (a native-benchmark row prints no text: token ids in, its count line is the check)
            printed_texts = [et_fields["text"] or ""]
        else:
            printed_texts = None
        any_text_failure = text_failed = False
        for iteration, sample in enumerate(samples, 1):
            row = {**rec, "id": str(uuid.uuid4()) if paired else rec["id"],
                   "metrics": {**metrics, **sample}, "conditions": dict(rec["conditions"]),
                   "provenance": dict(rec["provenance"])}
            if paired:
                # Do not let iteration 1's token counters fill a missing run 2.
                row["metrics"] = {k: v for k, v in metrics.items() if k in (
                    "harnessStamp", "initialThermalState", "finalThermalState",
                    "memoryMedianResidentMB", "memoryPeakResidentMB", *gpu_memory.METRICS, "firstEver")}
                row["metrics"].update(sample)
                row["metrics"]["coldRun"] = iteration == 1
                if et:
                    row["conditions"]["warm"] = iteration > 1
                if iteration > 1 and not two_pass:
                    row["metrics"]["firstEver"] = False
            if two_pass:
                # this launch built the engine's caches, so neither of its passes is a run of the cell: both records say it,
                # here and in metrics.firstEver
                apply_pass_conditions(row["conditions"], passes[iteration - 1]["conditions"], metrics["firstEver"])
            if extended:
                row["conditions"]["iterationIndex"] = iteration
                row["conditions"]["regime"] = (("cold" if iteration == 1 else "warm") if paired
                                               else "warm" if warm else "cold-process")
            if printed_texts is not None:
                value = printed_texts[iteration - 1] if iteration <= len(printed_texts) else ""
                verdict = parsers.text_integrity(value, check_topic=args.task not in bench_common.TEXT_KINDS,
                                                 japanese=args.task == bench_common.JAPANESE_TASK)
                row["conditions"]["protocolFlags"] = list(row["conditions"].get("protocolFlags", [])) + verdict["flags"]
                expected_prompt = os.environ.get("BENCH_EXPECT_PROMPT_TOKENS")
                if expected_prompt and sample.get("promptTokenCount") != int(expected_prompt):
                    row["conditions"]["protocolFlags"].append("prompt-token-count-mismatch")
                row["conditions"]["textCheck"] = verdict
                row["conditions"]["textOutputSHA256"] = hashlib.sha256(value.encode()).hexdigest()
                text_name = f"{stem}_{stamp}_run{i}_iter{iteration}.decoded.txt"
                with open(os.path.join(args.out, text_name), "w", encoding="utf-8") as fh:
                    fh.write(value)
                row["provenance"]["decodedText"] = text_name
                any_text_failure |= bool(row["conditions"]["protocolFlags"])
                text_failed |= bool(verdict["flags"])
            if ort and args.task.startswith("long-context-") and not two_pass:  # two passes: checked above, each by its own text
                # text-check-rule: the screen the LiteRT-LM context-prompt launches carry,
                # unchanged (the same bar for every arm)
                verdict = parsers.text_integrity(ort_text or "")
                row["conditions"]["protocolFlags"] = list(row["conditions"].get("protocolFlags", [])) + verdict["flags"]
                row["conditions"]["textCheck"] = verdict
                row["conditions"]["textOutputSHA256"] = hashlib.sha256((ort_text or "").encode()).hexdigest()
                any_text_failure |= bool(verdict["flags"])
                text_failed |= bool(verdict["flags"])
            if drafter_path(args) or any(drafts):
                row["conditions"]["drafter"] = {**drafter_file_conditions(drafter_path(args), args.model_id, args.drafter_file),
                                                **((drafts[iteration - 1] if iteration <= len(drafts) else None) or {})}
            row_cpu_flags = (pass_cpu_flags(passes[iteration - 1], cpu_flags) + passes[iteration - 1]["flags"]
                             if two_pass else cpu_flags)
            if row_cpu_flags or backend_flags or bench_flags or part_flags or drafter_flags:
                # cpu-cap-rule / a side build off its device: the record stays, arm_row
                # keeps it out of every pool; a llama-bench launch off its counts: the
                # record stays without that launch's rate
                row["conditions"]["protocolFlags"] = (list(row["conditions"].get("protocolFlags", []))
                                                      + row_cpu_flags + backend_flags + bench_flags + part_flags + drafter_flags)
            name = f"{stem}_{stamp}_run{i}{'_iter' + str(iteration) if paired else ''}.json"
            with open(os.path.join(args.out, name), "w") as fh:
                json.dump(row, fh, indent=2)
        d = (iteration_metrics[min(1, passes_asked(args) - 1)] if two_pass else metrics).get("decodeTokensPerSecond")
        clean = (exit_code == 0 and d and not launch_checks.get("protocolFlags") and not any_text_failure
                 and not backend_flags and not bench_flags and not drafter_flags)
        status = "OK" if clean else f"FAIL(exit={exit_code})"
        print(f"run {i}/{runs} {status} decode={d} thermal={thermal_name}->{end_name}"
              + (f" passes={passes_asked(args)}" if two_pass else  # scripts/hold_eta.py tells by it how long such a list takes
                 f" passes={WARM_ITERATIONS}" if warm_rest(args.runtime, args.regime, args.backend) else ""))
        if rebuilt and not warm:
            print(f"weight-cache-rebuilt {stem}_{stamp}_run{i}: the phone's marker says the cache is there, the "
                  "engine built it again — labelled firstEver, no cold number pools it")
        if launch_checks.get("protocolFlags"):
            print("protocol flags: " + ", ".join(launch_checks["protocolFlags"]))
        if drafter_flags:
            print(f"{drafter_flags[0]} {stem}_{stamp}_run{i}: the engine's lines on a helper model are not what the row asks for — "
                  "the record stays, no number pools it")
        if bench_flags:
            print(f"llama-bench counts {stem}_{stamp}_run{i}: " + ", ".join(bench_flags)
                  + " — the record stays, without that launch's rate")
        if "backendNotKnown" in side_cond:
            print(f"not known {stem}_{stamp}_run{i}: {side_cond['backendNotKnown']} — the run counts, --device none was asked for")
        if part_flags:
            print(f"{part_flags[0]} {stem}_{stamp}_run{i}: {part_why} — the number stands with that reason, in no comparison")
        if backend_flags:
            shown = ("the NPU dispatch" if litert_npu
                     else f"the {arm} launch it asked for ({side_cond.get('backendOffReason')})" if litert_side
                     else LLAMA_DEVICES.get(args.backend, "that everything stayed on the CPU")
                     if "backend-not-registered" in backend_flags
                     else f"{kernels}, the GPU's own prompt kernels, in the engine's memory"
                     if "gpu-kernel-library-not-loaded" in backend_flags
                     else "the requested OpenCL attention setting in each launch")
            print(f"{', '.join(backend_flags)} {stem}_{stamp}_run{i}: the launch checks did not confirm "
                  f"{shown} — the record stays, no number pools it")
        if cpu_capped:
            line = f"cpu-capped {stem}_{stamp}_run{i}: " + "; ".join(cpu_capped)
            print(line + " — the record stays; cpu-cap-rule says which numbers pool it")
            with open(os.path.join(args.out, "THERMAL_GATE.txt"), "a") as fh:
                fh.write(line + "\n")
        if clean:
            ok += 1
        else:
            cut = [launch for launch in launches if launch["exitCode"] in (124, 137)]     # `timeout -k` ends with one of these
            ends.append(beside_failures.end_code(
                exit_code, text_failed, d, over=any(launch["elapsed"] >= limit - 1 for launch in cut),
                ours=any("HOST_ADB_FAILURE" in launch["console"] for launch in launches)
                or any(night_cuts(launch["started"], limit) for launch in cut)))
    if ok == runs:
        return 0
    known = collections.Counter(end for end in ends if end != 1) if args.beside else None
    return known.most_common(1)[0][0] if known else 1


# Exact labels for known artifacts — same strings as the iOS ModelCatalog, so
# the same artifact never carries two labels across platforms (quant-label-rule:
# a bare "int4" is not a spec). Adding a model to android cells => add its
# label here (docs/OPERATIONS.md, add-a-model).
ANDROID_QUANT_LABELS = {
    "qwen3_0_6b_mixed_int4.litertlm": "INT4 (mixed, blockwise gs32)",
    # the same TorchAO mixed-INT4 recipe as the 0.6B file (the Mac catalog labels
    # litert-community/Qwen3-4B's primaryFile identically); until 2026-10-06 this
    # file was missing here, so every Android Qwen3-4B LiteRT record carried
    # "unrecorded" (bench_common.corrected_quant restores the label for those rows)
    "qwen3_4b_mixed_int4.litertlm": "INT4 (mixed, blockwise gs32)",
    # litert-community/Qwen3-{0.6B,1.7B} recipe files — the Mac catalog strings
    # (ModelCatalog liteRTLM) for the wi4b32 builds; the 1.7B INT8 file's label
    # is the repo manifest's recipe name (dynamic_wi8_afp32)
    "Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm": "INT4 (dynamic, block-32 weights, activations FP32, FP16 on a GPU; GPU-graph build 2026-08-04)",
    # 2026-10-19, side-loaded by a file= path (not on the Hub): the 2026-08-05 revision of the
    # file above (Hub 8414150f) with the current file's LlmMetadata (Hub a3c5d805) — the Mac catalog string of
    # litert-community/Qwen3-0.6B/dynamic_wi4b32_afp32_r0805meta018
    "Qwen3-0.6B_dynamic_wi4b32_afp32.r0805meta018.litertlm": "INT4 (dynamic, block-32 weights, activations FP32, FP16 on a GPU; 2026-08-05 graph, 0.18.0 metadata, not on the Hub)",
    # 2026-10-20 local export, side-loaded by a file= path (not on the Hub): litert-torch 0a81bf6f
    # export_hf --apply_gpu_composites=True (its GPU flag set: fused qkv / gate_up, qkv_norm_rope,
    # sdpa, swiglu, bool mask, dynamic cache), dynamic_wi4b32_afp32, prefill 128 + 1024, the official
    # Qwen3 LlmMetadata (sha256 fbbf0657…5b79, 343,466,928 B; export E2, named for its recipe)
    "Qwen3-0.6B_dynamic_wi4b32_afp32.gpucomposites-e2.litertlm": "INT4 (dynamic, block-32 weights, activations FP32, FP16 on a GPU; GPU-composite export 2026-10-13, prefill 128 + 1024, not on the Hub)",
    # the Hub file of that export (litert-community/Qwen3-0.6B commit e6bb3e4a, 2026-10-27 22:56 UTC; 343,466,928 B,
    # lfs 691ad7b8…):
    # the same graph with Qwen/Qwen3-0.6B's tokenizer.json as its tokenizer section; its card: the GPU path needs a
    # LiteRT-LM newer than 0.18.1
    "Qwen3-0.6B_dynamic_wi4b32_afp32_gpu_composites.litertlm": "INT4 (dynamic, block-32 weights, activations FP32, FP16 on a GPU; GPU-composite export 2026-10-13, prefill 128 + 1024)",
    "Qwen3-0.6B.litertlm": "INT8 (dynamic weights, float KV; metadata for 0.18.0, 2026-10-12)",  # the iOS ModelCatalog string of litert-community/Qwen3-0.6B/dynamic_int8, the same Hub file (ios/BenchmarkApp/Sources/Models/ModelCatalog.swift); side-loaded by the oct20 YNNPACK control cells (2026-10-21)
    "Qwen3-1.7B_dynamic_wi4b32_afp32.litertlm": "INT4 (dynamic, block-32 weights, activations FP32, FP16 on a GPU; GPU-graph build)",
    "Qwen3.5-0.8B_wi4b32_afp32_gpu_cpu.litertlm": "INT4 (dynamic_wi4b32_afp32: block-32 weights, activations FP32, FP16 on a GPU; GPU+CPU composite export, cache 32768)",
    # litert-community/Qwen3.5-0.8B's text file: the iOS ModelCatalog string of that id, the same Hub file
    # (ios/BenchmarkApp/Sources/Models/ModelCatalog.swift; its card's File / Recipe table: int8, the 36
    # GatedDeltaNet decay/gate projections float since 2026-10-12)
    "Qwen3.5-0.8B_int8.litertlm": "int8 dynamic on linears + embedding (convs, delta rule, GatedDeltaNet decay/gate projections float)",
    # the same repo's mixed 4/8-bit file (Hub commit 544ffe2c, 2026-11-20): the iOS ModelCatalog string of
    # litert-community/Qwen3.5-0.8B/mixed48_h1024, the weight types read from the file
    "Qwen3.5-0.8B_mixed48_h1024.litertlm": "mixed int4 / int8, Hadamard 1024 (qwen3_5_mixed48_h1024 + dynamic_wi8_afp32): int4 channelwise on the embedding / lm_head, in_proj, gate_up and qkv weights; int8 channelwise on down_proj, out_proj, o_proj and the 1024 x 1024 Hadamard matrices",
    "Qwen3.8-27B_wi4b32_32k.litertlm": "INT4 (block-32 weights with FP16 scales, activations FP32, FP16 on a GPU) on every fully connected weight, the embedding and lm_head included; norms, the GatedDeltaNet short-conv weights and the gated-delta constants FP32",
    "gemma-4-26B-A4B-it.litertlm": "QAT INT4 (blockwise weights, model card)",
    "qwen4-35b-a3b.litertlm": "Q4 (model card: about 4.1 bits per weight on average; dense layers 8-bit, MoE experts lower)",
    "LFM3-1.7B_mixed_int4_gpu_ekv2048.litertlm": "mixed: MLP gate/up INT4 block-32, other fully connected and embedding weights INT8 per channel",
    "LFM3-1.7B_mixed_int4_ekv2048.litertlm": "mixed: MLP gate/up INT4 block-32, other fully connected and embedding weights INT8 per channel",
    "LFM3-1.7B_int4_gpu_ekv2048.litertlm": "INT4 block-32 on every fully connected weight and on the shared embedding / output table",
    # the file tables of the two cards on 2026-12-23
    "granite-4.0-micro_int4.litertlm": "int4 blockwise-32 + OCTAV on linears, int8 embedding",
    "G9v3-3B_int4_gpu_composite_v0200.litertlm": "GPTQ-calibrated int4 blockwise-128 on linears, int8 lm_head + embedding; GPU-composite graph",
    # 2026-11-05 local exports, side-loaded by a file= path (not on the Hub): public litert-torch export_hf
    # --apply_gpu_composites=True. b0 / b1 / b2 = main 54b7962, cache 4096, the Hub file's prefill lengths, the same TFLite section
    # (b2 carries the Hub file's metadata and tokenizer sections and fp32 declared; b1 the metadata the exporter writes by itself, type
    # qwen3, no declaration, so the runtime's fp16 default; b0 LiteRT-LM's own Qwen3.5 metadata, generic, no declaration). b6 / b7 = the
    # same forms of b2 / b1 from 65aafa4 (gated_delta_update with 6 inputs, for the v0.19.0 GPU parser). c1 / c0 = main 54b7962, cache
    # 32768, prefill 128 + 1024, the forms of b1 / b0. a1 = the Hub file with llm_model_type qwen3 in its metadata, its TFLite bytes unchanged.
    "Qwen3.5-0.8B_int8_composites_b2.litertlm": "INT8 (dynamic_wi8_afp32: int8 weights, activations FP32; GPU-composite export 2026-11-05 main 54b7962, Hub file's metadata, fp32 declared, not on the Hub)",
    "Qwen3.5-0.8B_int8_composites_b1.litertlm": "INT8 (dynamic_wi8_afp32: int8 weights, activations FP32, FP16 on a GPU; GPU-composite export 2026-11-05 main 54b7962, exporter's metadata, no activation declared, not on the Hub)",
    "Qwen3.5-0.8B_int8_composites_b0.litertlm": "INT8 (dynamic_wi8_afp32: int8 weights, activations FP32, FP16 on a GPU; GPU-composite export 2026-11-05 main 54b7962, official metadata, no activation declared, not on the Hub)",
    "Qwen3.5-0.8B_int8_composites_b6.litertlm": "INT8 (dynamic_wi8_afp32: int8 weights, activations FP32; GPU-composite export 2026-11-05 65aafa4, Hub file's metadata, fp32 declared, not on the Hub)",
    "Qwen3.5-0.8B_int8_composites_b7.litertlm": "INT8 (dynamic_wi8_afp32: int8 weights, activations FP32, FP16 on a GPU; GPU-composite export 2026-11-05 65aafa4, exporter's metadata, no activation declared, not on the Hub)",
    "Qwen3.5-0.8B_int8_composites_b8.litertlm": "INT8 (dynamic_wi8_afp32: int8 weights, activations FP32; GPU-composite export 2026-11-05 65aafa4, Hub file's metadata, fp32 declared, not on the Hub)",
    "Qwen3.5-0.8B_wi4b32_composites_c1.litertlm": "INT4 (dynamic_wi4b32_afp32: block-32 weights, activations FP32, FP16 on a GPU; GPU-composite export 2026-11-05 main 54b7962, cache 32768, prefill 128 + 1024, exporter's metadata, no activation declared, not on the Hub)",
    "Qwen3.5-0.8B_wi4b32_composites_c0.litertlm": "INT4 (dynamic_wi4b32_afp32: block-32 weights, activations FP32, FP16 on a GPU; GPU-composite export 2026-11-05 main 54b7962, cache 32768, prefill 128 + 1024, official metadata, no activation declared, not on the Hub)",
    "Qwen3.5-0.8B_wi4b32_composites_c6.litertlm": "INT4 (dynamic_wi4b32_afp32: block-32 weights, activations FP32, FP16 on a GPU; GPU-composite export 2026-11-05 65aafa4, cache 32768, prefill 128 + 1024, exporter's metadata, no activation declared, not on the Hub)",
    "Qwen3.5-0.8B_int8_nocomposites_d6.litertlm": "INT8 (dynamic_wi8_afp32; export 2026-11-05 65aafa4 with the GPU composites off, cache 4096, Hub metadata and tokenizer, fp32 declared, not on the Hub)",
    "Qwen3.5-0.8B_int8_hub_typed_a1.litertlm": "int8 dynamic on linears + embedding (convs, delta rule, GatedDeltaNet decay/gate projections float); the Hub file's weights with llm_model_type qwen3; this file is not on the Hub",
    "Qwen3_1.7B.litertlm": "INT8 (dynamic_wi8_afp32: int8 weights, activations FP32, FP16 on a GPU; CPU-recipe file)",
    # 2026-09-14 dtype-only pair: one litert-torch main (6d4c622) GPU-graph export of
    # Qwen3-1.7B per recipe (fused qkv/gate_up, odml.rope + cache composites, bool mask,
    # prefill 1024, cache 4096); the two files differ in the quantization recipe only
    "Qwen3-1.7B_wi8_gpuflags.litertlm": "INT8 (dynamic_wi8_afp32: int8 weights, activations FP32, FP16 on a GPU; GPU-graph export 2026-09-14, dtype-only twin of the wi4b32 file)",
    "Qwen3-1.7B_wi4b32_gpuflags.litertlm": "INT4 (dynamic_wi4b32_afp32: block-32 weights, activations FP32, FP16 on a GPU; GPU-graph export 2026-09-14, dtype-only twin of the INT8 file)",
    # second pair of the same day: the same export with use_rope_composite off in both files (the
    # odml.rope composite broke the int8 file on the v0.16.0 Android GPU path; rope inlined)
    "Qwen3-1.7B_wi8_gpuflags_norope.litertlm": "INT8 (dynamic_wi8_afp32: int8 weights, activations FP32, FP16 on a GPU; GPU-graph export 2026-09-14, rope inlined, dtype-only twin of the wi4b32 file)",
    "Qwen3-1.7B_wi4b32_gpuflags_norope.litertlm": "INT4 (dynamic_wi4b32_afp32: block-32 weights, activations FP32, FP16 on a GPU; GPU-graph export 2026-09-14, rope inlined, dtype-only twin of the INT8 file)",
    "gemma-4-E2B-it.litertlm": "wNa8o8 (int2/int4/int8 + int8 activations, QAT)",
    "gemma-4-E4B-it.litertlm": "wNa8o8 (int2/int4/int8 + int8 activations, QAT)",
    # the repo's NPU bundle for Intel Panther Lake (Google's LiteRT-LM NPU page: context 4096); the repo states no
    # quantization recipe for it, and its compiled graphs are not the wNa8o8 file's
    "gemma-4-E2B-it_intel_PTL.litertlm": "Intel PTL NPU bundle, AOT, context 4096 (recipe not stated by the repo)",
    # same artifact + label as the Mac endurance baseline row (thinking bundle,
    # disclosed there; ModelCatalog "Granite 4.2 3B (.litertlm, thinking)")
    "granite-4.2-3b_int4.litertlm": "int4 BOCTAV4 (block32, int8 embedder)",
    "DeepSeek-R1-Distill-Qwen-1.5B_multi-prefill-seq_q8_ekv4096.litertlm": "INT8",
    # litert-community filename recipe descriptors, kept verbatim (a bare
    # "int4" is not a spec; the descriptor is exactly what the repo states)
    "minicpm_wi4b32_wi8_afp32.litertlm": "wi4b32_wi8_afp32",
    "minicpm_wi4b32_wi8_afp32_gpu_opt.litertlm": "wi4b32_wi8_afp32 (gpu-opt)",
    "LFM2.5-1.2B-Instruct_int4.litertlm": "int4 (litert-community descriptor)",
    "LFM2.5-1.2B-Instruct_int4_gpu.litertlm": "int4_gpu (litert-community descriptor)",
    # litert-community LFM2.5-350M / LFM2-700M / LFM2-2.6B / LFM2-2.6B-Exp (2026-11-20): each card's file-table
    # recipe words at Hub e693f9e6 / 4643b338 / 9d26a1b4 / 55c4a709 (the int4 strings are the iOS ModelCatalog's); a
    # _gpu_composite_v0190 file is "the int4 recipe on an export with GPU composites" (the same cards)
    "LFM2.5-350M_int4.litertlm": "int4 blockwise-32 + OCTAV on linears, int8 lm_head + embedding",
    "LFM2.5-350M_int8.litertlm": "int8 dynamic on linears + int8 embedding, convs float",
    "LFM2.5-350M_int4_gpu_composite_v0190.litertlm": "int4 + GPU composites (int4 blockwise-32 + OCTAV on linears, int8 lm_head + embedding)",
    "LFM2-700M_int4.litertlm": "int4 blockwise-32 + OCTAV on linears, int8 lm_head + embedding, convs float",
    "LFM2-700M_int8.litertlm": "int8 weights on linears, the 10 convolutions and the embedding (litert-torch's default export recipe dynamic_wi8_afp32), float activations",
    "LFM2-700M_int4_gpu_composite_v0190.litertlm": "int4 + GPU composites (int4 blockwise-32 + OCTAV on linears, int8 lm_head + embedding, convs float)",
    "LFM2-2.6B_int4.litertlm": "int4 blockwise-32 + OCTAV on linears, int8 lm_head + embedding",
    "LFM2-2.6B_int8.litertlm": "int8 dynamic on linears + int8 embedding, convs float",
    "LFM2-2.6B_int4_gpu_composite_v0190.litertlm": "int4 + GPU composites (int4 blockwise-32 + OCTAV on linears, int8 lm_head + embedding)",
    "LFM2-2.6B-Exp_int4.litertlm": "int4 blockwise-32 + OCTAV on linears, int8 lm_head + embedding",
    "LFM2-2.6B-Exp_int8.litertlm": "int8 dynamic on linears + int8 embedding, convs float",
    "LFM2-2.6B-Exp_int4_gpu_composite_v0190.litertlm": "int4 + GPU composites (int4 blockwise-32 + OCTAV on linears, int8 lm_head + embedding)",
    # the _int4_v0200 files of the same four repos and litert-community/LFM2.5-1.2B-Instruct (2026-11-30): the files
    # for LiteRT-LM 0.20.0; each card's file-table words at Hub 74b2cb2c / bd527c8c / ed4c80e4 / f661c17e ("the int4
    # recipe on an export with GPU composites, ShortConv state channels-last"), with each repo's int4 recipe words; at
    # 7e144c0d "the int4 recipe above, on a separate export at the same litert-torch commit" as its _int8_v0200 file
    # (an export with GPU composites): the file holds the odml composites the other four hold (cache_update,
    # sdpa_transposed, short_conv_step, swiglu, rms_norm, qkv_norm_rope); the card names no state layout for it
    "LFM2.5-350M_int4_v0200.litertlm": "int4 + GPU composites (ShortConv state channels-last; int4 blockwise-32 + OCTAV on linears, int8 lm_head + embedding)",
    "LFM2-700M_int4_v0200.litertlm": "int4 + GPU composites (ShortConv state channels-last; int4 blockwise-32 + OCTAV on linears, int8 lm_head + embedding, convs float)",
    "LFM2-2.6B_int4_v0200.litertlm": "int4 + GPU composites (ShortConv state channels-last; int4 blockwise-32 + OCTAV on linears, int8 lm_head + embedding)",
    "LFM2-2.6B-Exp_int4_v0200.litertlm": "int4 + GPU composites (ShortConv state channels-last; int4 blockwise-32 + OCTAV on linears, int8 lm_head + embedding)",
    "LFM2.5-1.2B-Instruct_int4_v0200.litertlm": "int4 + GPU composites (int4 blockwise-32 + OCTAV linears, int8 embedding, convs float)",
    # litert-community/Qwen3.5-0.8B's GPU-composite file, the card's file-table words at Hub 8eb8a842
    "Qwen3.5-0.8B_int8_gpu_composite_v0190.litertlm": "int8 + GPU composites (int8 dynamic on every fully connected weight, the 36 decay/gate projections included)",
    # litert-community/MiniCPM5-2B — labels are the repo manifest's recipe text,
    # the same strings as the Mac catalog entries (ModelCatalog liteRTLM).
    "MiniCPM5-2B_int8.litertlm": "INT8 (dynamic, linears + embedding; fp32 GPU activations declared)",
    "MiniCPM5-2B_int4.litertlm": "INT4 (blockwise-32 + OCTAV linears, int8 embedding; GPU activations fp16 default)",
    "MiniCPM5-2B_int8_v0200.litertlm": "INT8 (dynamic channelwise, linears + embedding + lm_head)",
    "MiniCPM5-2B_int4_v0200.litertlm": "INT4 (blockwise-32 + OCTAV linears, int8 embedding)",
    "MiniCPM5-2B_int4_gptq_v0200.litertlm": "INT4 (blockwise-32 linears fitted with GPTQ, int8 embedding)",
}


def guess_quant(dev_path):
    """Exact label for known artifacts; otherwise only what the filename
    states (GGUF quant suffixes ARE specs), else 'unrecorded'."""
    base = os.path.basename(dev_path)
    for known, label in ANDROID_QUANT_LABELS.items():
        if base.endswith(known):
            return label
    low = base.lower()
    for pat in ("q4_k_m", "q4_0", "q8_0", "f16", "fp16"):
        if pat in low:
            return pat.upper() if pat.startswith("q") else pat
    return "unrecorded (artifact name carries no quant label)"


if __name__ == "__main__":
    try:
        sys.exit(main())
    except FileNotFoundError as e:
        if e.filename != "adb":
            raise
        print(NO_ADB, file=sys.stderr)
        sys.exit(2)

#!/usr/bin/env bash
# Generic Mac matrix runner — loops `yardstick run` over the mac cells of a
# cells file (matrices/README.md grammar).
#
#   scripts/bench_matrix_mac.sh run matrices/release-regression-litert.cells
#
# Round mode (2026-09-18): ROUNDS=N runs the whole cell list N times (one
# launch of RUNS runs per cell per round, order reversed on even rounds) —
# the paired A/B shape for cells that differ only in context-tokens= or
# backend=; capture files are keyed on both. Gate off in round mode.
#   ROUNDS=8 RUNS=2 BASE_COOLDOWN=10 scripts/bench_matrix_mac.sh run <cells>
#
# Binary resolution (scripts/mac_program.py): $YS_BIN -> $DD_MAC/Build/Products/Release/yardstick
# (scripts/build_yardstick_mac.sh) -> the release `./bench setup mac` unpacked
# (.build/downloaded/) -> error. The runner REFUSES the spm-lite
# flavor (SwiftPM build; four runtimes compiled out — silently wrong matrix)
# unless YS_ALLOW_SPM=1.
#
# core-ai cells: prompt tasks (short-chat, long-context-*) run through the
# yardstick's CoreAIRuntime like every other arm — same protocol, same record
# (since 2026-09-08; the bundle is side-loaded under BENCH_COREAI_MODELS_DIR,
# a missing one logs SKIPPED with its reason). native-benchmark-* cells of an own
# export still dispatch to scripts/coreai_mac_wrapper.sh (external Apple
# llm-benchmark binary; own timing, no --context-tokens — documented comparability
# caveat). The Core AI stock arm (2026-10-08, docs/coreai-arm-v1.md: Apple's exports,
# ids core-ai/<model>-stock-ctx<N>, folders stock_*) takes backend=ane as arm identity
# only (records stamp core-ai-ane; nothing is passed), and its native-benchmark-* rows
# run the same measurement in-process: yardstick --coreai-native-benchmark <P>x<D>
# --runs N (N timed trials after the warmup trial), the lines appended to the cell's
# .jsonl as console lines; native_import lifts them into app-path-native/ records after the
# cell (scripts/import_native_benchmark.py --schema-v1, docs/coreai-arm-v1.md; since 2026-12-20).
# An export of Apple's tool that its catalog entry names (ModelInfo.coreAIAppleExport) takes the same way, without
# backend=: --runs N is N passes there, the first right after the load, each a whole record in the cell's .jsonl.
# mlx-swift native-benchmark-* rows run yardstick --mlx-native-benchmark <P>x<D> --runs N
# (MLXRuntime.nativeBenchmark: forced counts, token ids, one model load, run 1 cold), the
# same line shape with runtime=mlx-swift, appended to the cell's .jsonl.
# --dry-run prints each yardstick row's resolved command and whether a Core AI bundle
# is staged, and writes nothing.
#
# executorch cells (docs/executorch-arm-v1.md): scripts/executorch_mac.py runs the
# ExecuTorch tag's own runner of the model's family on an own export staged under
# ET_MODEL_DIR (python: ET_PYTHON), run 1 cold and the rest warm; backend=
# picks the runner build (.build/executorch-<tag>[-<backend>]/). A cell whose inputs
# are not staged is SKIPPED with its reason; the post-capture gate applies as for
# yardstick cells. A line with beside=<tag> runs that release instead of the pin
# (BENCH_EXECUTORCH_TAG=<tag>: .build/executorch-<tag>[-<backend>]/; its binaries' sha256
# stamped through ops/beside-pins.json as BENCH_EXTRA_PINS) into its own capture file.
#
# beside=<tag> on a litert-lm, llama.cpp or mlx-swift line (docs/dashboard-cells-v1.md, "Two Mac programs in one
# session"): a second yardstick that holds that version (`./bench setup mac --beside <tag>`; MLX Swift and llama.cpp:
# scripts/build_mac_beside.py) runs right after the pinned line above it, in the order old new new old (LiteRT-LM on the
# GPU with a long prompt: old new new old old new), and scripts/mac_beside.py decides whether the pair counts.
# The pinned line runs and is judged as if the beside line were not there; whatever stops the pair is a line of
# BESIDE.txt, never of FAILURES.txt. All pairs of one run together take at most BENCH_BESIDE_MINUTES (default 51).
# A beside= line of any other runtime is SKIPPED (reason beside-not-supported).
#
# onnxruntime-genai cells (docs/ortgenai-arm-v1.md): scripts/ortgenai_mac.py in
# its own venv ($ORTGENAI_PYTHON, default ~/.venvs/ortgenai-0.17.1/bin/python; a
# missing venv logs SKIPPED with its reason), one engine process per cell running
# the cell's runs= generations back to back (ORTGENAI_PAUSE s between them, default
# 0) like `yardstick run --runs N` — run 1 cold, runs 2..N warm — the runs appended
# to <slug>.jsonl like a yardstick cell, and the same
# post-capture gate. backend= (cpu | webgpu), file= (the GenAI folder in the
# repo), revision= (the HF commit) and context-tokens= come from the row; the
# folder, the revision and both options are capture identity. ORTGENAI_SMOKE=<note>
# stamps the records as a smoke (conditions.capturePurpose smoke) instead of a
# measurement; ORTGENAI_QUIET_LABEL names the quiet window the session runs in.
#
# litert-lm backend=npu cells use the pinned CoreAI dispatch in LITERTLM_NPU_PYTHON.
# Both instruments append schema-v1 records directly (docs/coreai-arm-v1.md).
#
# mlx-lm cells (docs/dashboard-cells-v1.md, "MLX in two versions in one session"): Python MLX
# through scripts/mlxlm_mac.py in the interpreter the registry names: the pinned release's venv
# (environment.lock.json arms.mlx-lm.mac) or, on a beside=<version> line, that release's venv
# (ops/beside-pins.json mlx-lm; MLXLM_PYTHON / MLXLM_PYTHON_<version> name others). One model
# load, one warm-up, runs= timed generations of the task budget; file= (a local MLX folder) or
# revision= (the HF cache snapshot) is the model, and both are capture identity. Before the
# cooldown the instrument checks the interpreter's versions and engine library sha256 against
# the entry and that the folder is staged: otherwise SKIPPED with the reason, nothing runs.
# A file of only these, uzu, mlx-lm and onnxruntime-genai cells needs no yardstick.
set -uo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
# A relative BENCH_EXTRA_CATALOG (the schedule's env: models/extra-catalog.json) is the repo's file, whatever the
# caller's working folder; the yardstick resolves the path against its own.
case "${BENCH_EXTRA_CATALOG:-}" in
  ""|/*|"~"*) ;;
  *) export BENCH_EXTRA_CATALOG="$REPO/$BENCH_EXTRA_CATALOG" ;;
esac
. "$REPO/scripts/lib/matrix_common.sh"
command -v gtimeout >/dev/null || PATH="$PATH:$REPO/scripts/lib/stand-in"

# Repo-local build dir: an out-of-repo default (~/bench-dd-mac) let a fresh
# clone silently run whatever stale yardstick another checkout had built —
# an unpinned harness under this clone's protocol (2026-08-26 rehearsal).
DD_MAC="${DD_MAC:-$REPO/.build/dd-mac}"
# Which program runs, and the engine-pins.json of that same program: scripts/mac_program.py.
YS="" YS_PINS=""
{ read -r YS; read -r YS_PINS; } < <(DD_MAC="$DD_MAC" python3 "$REPO/scripts/mac_program.py" 2>/dev/null)
YS="${YS:-${YS_BIN:-$DD_MAC/Build/Products/Release/yardstick}}"   # none: check_binary names this path
# Engine-pin witness: without this the CLI stamps nothing and rows read
# "pre-stamp" (found 2026-08-27 — the convention lived in the lockfile but
# no runner wired it). Empty when no file belongs to the program: never this checkout's versions for another build.
export BENCH_ENGINE_PINS_FILE="${BENCH_ENGINE_PINS_FILE:-$YS_PINS}"
DEFAULT_RUNS="${RUNS:-4}"
BASE_COOLDOWN="${BASE_COOLDOWN:-30}"
CAMPAIGN="${CAMPAIGN:-$(date +%F)-mac-matrix}"
# BENCH_OUT_DIR names the campaign folder itself: the weekly run keeps its results outside this checkout's results/.
OUT="${BENCH_OUT_DIR:-${BENCH_RAW_ROOT:-$REPO/results/raw}/$CAMPAIGN}"
UZU_PYTHON="${UZU_PYTHON:-python3}"
UZU_MODEL_DIR="${UZU_MODEL_DIR:-$REPO/models/uzu}"
ET_PYTHON="${ET_PYTHON:-python3}"
# Seconds the beside pairs of this run may still take. The default holds every pair of one newer release in the page's text
# parts (matrices/dashboard-text-v1-mac-{t,u,a,b}.cells: 46.6 minutes at most) and 10 % more. The lists with prompts up to
# 31,744 tokens or cooldowns of 300 s would take hours: there the pairs run that fit. The sitting's place in the queue has the
# same number (dashboard_job.py BESIDE_MINUTES).
BESIDE_LEFT="${BENCH_BESIDE_SECONDS:-$(( ${BENCH_BESIDE_MINUTES:-51} * 60 ))}"
LAST_SLUG="" LAST_SECS=0   # the yardstick line that ran last in this run and passed, and how long its launch took
ORTGENAI_PYTHON="${ORTGENAI_PYTHON:-$HOME/.venvs/ortgenai-0.17.1/bin/python}"
LITERTLM_NPU_PYTHON="${LITERTLM_NPU_PYTHON:-/Volumes/NVWORK/work/lm021-npu/bin/python}"
DRY_RUN=0
# Core AI bundles are side-loaded, one folder per catalog id (CoreAIRuntime.bundleSpec):
# <BENCH_COREAI_MODELS_DIR>/<folder>/{metadata.json, <name>.aimodel | .aimodelc, tokenizer/}.
# Default = a local, non-iCloud directory (same <folder> layout as the app's
# Documents/CoreAIModels on the phone). Until 2026-09-25 the default was
# ~/Documents/CoreAIModels; that folder is iCloud Drive-synced, and once the files
# were evicted (2026-09-19 disk cleanup) the 02:00 job read them as dataless —
# open() failed with errno 11 EDEADLK ("malformed metadata.json") on 09-21 and
# 09-22, so the three Core AI cells produced no records. Staging recipe:
# docs/dashboard-cells-v1.md "Core AI arm".
export BENCH_COREAI_MODELS_DIR="${BENCH_COREAI_MODELS_DIR:-$HOME/.cache/edge-llm-bench/CoreAIModels}"
# BenchmarkRunner records keep the whole retained reply (up to its 4,000 characters) in outputSample (BENCH_FULL_OUTPUT_SAMPLE), so the
# text screen (scripts/session_check.py) reads on the Mac what the Android phones' check reads: the whole reply,
# not its first 200 characters (2026-12-20: LFM3's replies named the question's subject words only after
# character 200 and failed here while passing on Android). The run itself is the same.
export BENCH_FULL_OUTPUT_SAMPLE="${BENCH_FULL_OUTPUT_SAMPLE:-1}"

log(){ printf '\n=== %s ===\n' "$*"; }

litert_library(){ # the LiteRT-LM this program holds, as a cells file names it: v0.21.0, or v0.21.0-metal
  python3 "$REPO/scripts/mac_program.py" --litert-build "$BENCH_ENGINE_PINS_FILE"
}

metal_build_ready(){
  # A row with engine-build=<release>-metal (run_cell local `build`) measures LiteRT-LM's library built from that release's source with the
  # Metal backend, so it runs only in a program whose engine-pins.json names that build: never the released library under its name.
  local has
  [ -n "$build" ] || return 0
  has="$(litert_library)"
  [ "$has" = "$build" ] && return 0
  echo "SKIPPED $rt $mid $task$identity reason=not-this-programs-litert-lm (${has:-unnamed})"
  return 1
}

coreai_folder(){ # <model-id> -> bundle folder, mirroring CoreAIRuntime.bundleSpec for the dashboard ids
  case "$1" in
    core-ai/qwen3-0.6b-gpu) echo qwen3_0_6b_gpu ;;
    core-ai/qwen3-0.6b-4bit-gpu) echo qwen3_0_6b_4bit_gpu ;;
    core-ai/qwen3-1.7b-gpu) echo qwen3_1_7b_gpu ;;
    core-ai/qwen3-4b-gpu)   echo qwen3_4b_gpu ;;
    core-ai/gemma4-e2b-gpu) echo gemma4_e2b_gpu ;;
    core-ai/gemma4-e4b-gpu) echo gemma4_e4b_gpu ;;
    # Apple's own exports on the stock path (folder prefix stock_, CoreAIRuntime.bundleSpec)
    core-ai/gemma4-e2b-stock-ctx2048) echo stock_gemma4_e2b_ctx2048 ;;
    core-ai/gemma4-e2b-stock-ctxdefault) echo stock_gemma4_e2b_ctxdefault ;;
    core-ai/gemma4-e4b-stock-ctx2048) echo stock_gemma4_e4b_ctx2048 ;;
    core-ai/qwen3-0.6b-stock-ctx2048) echo stock_qwen3_0_6b_ctx2048 ;;
    core-ai/qwen3-1.7b-stock-ctx2048) echo stock_qwen3_1_7b_ctx2048 ;;
    core-ai/qwen3-4b-stock-ctx2048)   echo stock_qwen3_4b_ctx2048 ;;
    *) coreai_export_folder "$1" ;;   # "" = no preflight here; yardstick reports the miss itself
  esac
}

coreai_export_folder(){ # <model-id> -> the folder its catalog entry names (ModelInfo.coreAIAppleExport), or ""
  sed -n "s|.*ModelInfo(id: \"$1\",.*coreAIAppleExport: \"\([^\"]*\)\".*|\1|p" "$REPO/ios/BenchmarkApp/Sources/Models/ModelCatalog.swift"
}

capture_kind(){ # what the loop cell's launch writes: "records" for a Core AI export its catalog entry names (each forced pass is a
  # whole record, as MLX's), else <runtime>:<task>; core-ai:native-benchmark-* = the stock arm's console lines, for native_import
  if [ "$rt" = "core-ai" ] && [ -n "$(coreai_export_folder "$mid")" ]; then echo records; else echo "$rt:$task"; fi
}

coreai_is_stock(){ # <model-id> -> 0 for the Core AI stock arm's ids (Apple's exports, folder stock_*)
  case "$(coreai_folder "$1")" in stock_*) return 0 ;; esac
  return 1
}

coreai_has_forced_task(){ # <model-id> -> 0 when yardstick measures native-benchmark-* itself: the stock arm and the exports the catalog names
  coreai_is_stock "$1" || [ -n "$(coreai_export_folder "$1")" ]
}

coreai_stock_provenance(){ # <model-id> -> one session_provenance.txt line for a staged stock bundle
  # Apple's exports carry auxiliary assets beside the main .aimodel (Gemma 4's per-layer
  # embeddings, metadata.json auxiliary_assets since apple/coreai-models #332), and each
  # export folder has a recipe.json beside it on the export volume
  # (models/coreai/<folder>.recipe.json: exporter commit, command, checkpoint revision,
  # yaml, every file's sha256): the whole bundle's bytes, its auxiliary assets and that
  # recipe's sha256 go next to the session (stored-report-rule).
  local folder dir
  folder="$(coreai_folder "$1")"
  dir="$BENCH_COREAI_MODELS_DIR/$folder"
  python3 - "$dir" "$1" "$REPO/models/coreai/$folder.recipe.json" >> "$OUT/session_provenance.txt" <<'PY'
import hashlib, json, os, sys
d, mid, recipe = sys.argv[1], sys.argv[2], sys.argv[3]
meta = json.load(open(os.path.join(d, "metadata.json")))
total = sum(os.path.getsize(os.path.realpath(os.path.join(r, f)))
            for r, _, fs in os.walk(d) for f in fs)
aux = meta.get("auxiliary_assets") or {}
aux_txt = ",".join(f"{k}:{v}:{os.path.getsize(os.path.join(d, v))}" for k, v in sorted(aux.items())
                   if os.path.exists(os.path.join(d, v))) or "none"
if os.path.exists(recipe):
    r = json.load(open(recipe))
    sha = hashlib.sha256(open(recipe, "rb").read()).hexdigest()
    rec = f"recipe={recipe} sha256={sha} recipe_bundle_bytes={r.get('bundle_bytes')}"
else:
    rec = f"recipe=not-found ({recipe})"
print(f"core-ai stock bundle {mid}: compression={meta.get('compression')} "
      f"max_context={(meta.get('language') or {}).get('max_context_length')} "
      f"bundle_bytes={total} auxiliary={aux_txt} {rec}")
PY
}

coreai_bundle_ready(){ # <model-id> -> 0 when staged (or an id this preflight does not know); else a SKIPPED line, 1
  local folder dir
  folder="$(coreai_folder "$1")"
  [ -z "$folder" ] && return 0
  dir="$BENCH_COREAI_MODELS_DIR/$folder"
  if [ ! -f "$dir/metadata.json" ]; then
    echo "SKIPPED core-ai $1 $task reason=coreai-bundle-not-staged ($dir)" | tee -a "$OUT/SKIPPED.txt"
    return 1
  fi
  # Bundle identity next to the session (stored-report-rule): the record carries
  # the catalog's quant label, not the artifact — so the asset the engine loaded,
  # its content hash and byte size go to session_provenance.txt.
  python3 - "$dir" "$1" >> "$OUT/session_provenance.txt" <<'PY'
import json, os, sys
d, mid = sys.argv[1], sys.argv[2]
meta = json.load(open(os.path.join(d, "metadata.json")))
main = meta.get("assets", {}).get("main", "")
asset = os.path.join(d, main)
hp = os.path.join(asset, "main.hash")
h = open(hp, "rb").read().hex() if os.path.exists(hp) else "n/a"
total = sum(os.path.getsize(os.path.realpath(os.path.join(r, f)))
            for r, _, fs in os.walk(asset) for f in fs)
print(f"core-ai bundle {mid}: {d} main={main} main.hash={h} asset_bytes={total} "
      f"compiled={meta.get('compilation', {}).get('date', '?')}")
PY
  return 0
}

coreai_cache(){ python3 "$REPO/scripts/coreai_cache.py" "$@"; }

coreai_first_load(){
  # A comparison makes its own first load before its first start, with the home from model_launch_env.
  local folder info state=unknown sha why="the runner cannot identify the compiled copy" action="first load"
  local failed rc reason scratch started aside="" limit="${COREAI_FIRST_LOAD_TIMEOUT:-1200}"
  local -a launch_env=()
  for failed in ${coreai_failed[@]+"${coreai_failed[@]}"}; do
    if [ "${failed%% *}" = "$mid" ]; then
      echo "FAIL core-ai $mid $task ${failed#* } (not tried again)" >> "$OUT/FAILURES.txt"
      return 1
    fi
  done
  # The later starts of a comparison find the copy that the load before its first start made.
  [ -z "${BENCH_MODEL_HOME:-}" ] || [ "${start:-1}" = 1 ] || return 0
  folder="$(coreai_folder "$mid")"
  if [ -n "${BENCH_MODEL_HOME:-}" ]; then
    why="a comparison loads the model once before measuring"
  elif [ -z "$folder" ]; then
    # A locally staged export can be known only to the installed program.
    [ "$is_local" = 1 ] || return 0
  else
    if info="$(coreai_cache check "$YS" "$BENCH_COREAI_MODELS_DIR/$folder" "$(sw_vers -buildVersion)")"; then
      IFS=$'\t' read -r state coreai_copy sha why <<<"$info"
      case "$state" in
        trusted) action="no first load" ;;
        skip) action="no first load"; coreai_copy="" ;;
      esac
    fi
  fi
  if [ "$DRY_RUN" = 1 ]; then
    printf 'DRY-RUN   %s for %s: %s\n' "$action" "$mid" "$why"
    return
  fi
  [ "$action" = "first load" ] || return 0

  model_launch_env
  scratch="$(mktemp -d)" || return 1
  log "$mid: $why"
  while :; do
    log "first load of $mid, which compiles the model for this Mac (not counted, $(date +%H:%M:%S))"
    started=$SECONDS
    gtimeout --kill-after=30 "$limit" ${launch_env[@]+"${launch_env[@]}"} "$YS" run --runtime core-ai --model-id "$mid" \
      --task short-chat --runs 1 --output "$scratch/first-load${aside:+-retry}.jsonl" ${ctx:+--context-tokens "$ctx"} 2>&1 | tee "$scratch/log"
    rc=${PIPESTATUS[0]}
    [ "$rc" = 0 ] && break
    if [ "$rc" = 124 ] || { [ "$rc" = 137 ] && [ $((SECONDS - started)) -ge "$limit" ]; }; then
      reason="the load took longer than $limit s"
    elif [ "$rc" = 137 ]; then
      reason="the load was killed"
    elif grep -Fq '[warmup] nilError' "$scratch/log"; then
      if [ "$state" = present ] && [ -z "$aside" ] && aside="$(coreai_cache aside "$coreai_copy")"; then
        log "set aside the compiled copy of $mid as $aside"
        continue
      fi
      reason="Core AI could not load the model ([warmup] nilError)${aside:+, also after the compiled copy was set aside}"
    else
      reason="$(coreai_cache error "$scratch/log")"
    fi
    break
  done
  rm -rf "${scratch:?}"
  if [ "$rc" != 0 ]; then
    reason="(first load, exit $rc): $reason"
    coreai_failed+=("$mid $reason")
    echo "FAIL core-ai $mid $task $reason" >> "$OUT/FAILURES.txt"
    log "first load of $mid failed (exit $rc)"
    return 1
  fi
  if [ -n "$coreai_copy" ]; then
    coreai_cache note "$coreai_copy" "$sha" || log "could not save the first load of $mid"
  fi
  log "cooldown ${cool}s"
  sleep "$cool"
}

run_ys_cpu_cell(){
  # One log per launch (all --runs share the engine log). Keep earlier launches
  # across rounds, resumes and gate retries, and annotate only the new records.
  local output="$OUT/${slug}.jsonl" console="$OUT/${slug}.log" launch=1 offset=0
  while [ -e "$console" ]; do
    launch=$((launch + 1))
    console="$OUT/${slug}.${launch}.log"
  done
  if [ -f "$output" ]; then
    offset=$(wc -c < "$output") || return 1
  fi
  "$@" 2> "$console"
  local rc=$?
  cat "$console"  # Replay stderr through the runner's existing console filter.
  # A failed annotation is reported but never replaces the launch's own status; it fails a
  # clean launch only, so a record without its CPU-kernel fields is not taken as complete.
  if ! python3 "$REPO/scripts/litertlm_cpu_mac.py" "$output" "$console" "$offset"; then
    echo "error: CPU-kernel annotation failed for $output (launch rc=$rc)" >&2
    [ "$rc" = 0 ] && rc=1
  fi
  return "$rc"
}

comparison_write_target(){
  # The comparison runner supplies an absolute raw root. Recheck destinations
  # at the shell's write boundary, including on a gate retry.
  [ -z "${BENCH_RAW_ROOT:-}" ] && return 0
  python3 - "$REPO/scripts" "$CAMPAIGN" "$@" <<'PYTHON'
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from run_mac_matrix import private_root, write_target
try:
    root = private_root(sys.argv[2])
    for path in sys.argv[3:]:
        write_target(Path(path), root)
except (ValueError, OSError) as exc:
    sys.exit(str(exc))
PYTHON
}

mlx_mac_setting(){ # one NAME=VALUE for this Mac launch, or none
  python3 - "$REPO/scripts" "$mid" <<'PYTHON'
import sys
sys.path.insert(0, sys.argv[1])
from engine_settings import mlx_mac
for key, value in mlx_mac(sys.argv[2]).env.items():
    print(f"{key}={value}")
PYTHON
}

model_launch_env(){
  # Foundation's Documents lookup and HubClient's home-based cache paths
  # may be used even by builds that ignore the explicit model/cache variables.
  # Only yardstick gets this home, including on gate retries.
  launch_env=()
  if [ -n "$mlx_setting" ] || [ -n "${BENCH_MODEL_HOME:-}" ]; then
    launch_env=(env ${mlx_setting:+"$mlx_setting"})
  fi
  [ -n "${BENCH_MODEL_HOME:-}" ] || return 0
  local home="$BENCH_MODEL_HOME" hf_home="$HF_HOME" hub="$HF_HUB_CACHE"
  # The staged cache layout links existing non-Hub caches to the real home.
  # All MLX arms (including local overrides and the anchor) share its pinned Hub view.
  launch_env+=("HOME=$home" "CFFIXED_USER_HOME=$home" "XDG_CACHE_HOME=$home/.cache"
              "HF_HOME=$hf_home" "HF_HUB_CACHE=$hub" "HUGGINGFACE_HUB_CACHE=$hub" "HF_HUB_OFFLINE=1")
}

run_ys_cell(){
  # One capture attempt for the current loop cell (bash dynamic scope: rt/mid/
  # task_arg/runs/extra/slug are run_cell locals). Wrapped in gtimeout, or its
  # stand-in where coreutils is not installed (CELL_TIMEOUT, default 1800 s): a litert
  # cell can hang at teardown after its records are on disk (CLAUDE.md), and a hung
  # launch must not stall the session — the records already appended stand.
  local -a to=()
  local -a launch_env=()
  model_launch_env
  # --foreground: the engine stays in this runner's process group. In a group of its own it would go on measuring, up to
  # CELL_TIMEOUT, when the runner is stopped or the job's own time limit ends it. One that ignores its end is killed.
  command -v gtimeout >/dev/null && to=(gtimeout --foreground --kill-after=10 "${CELL_TIMEOUT:-1800}")
  if [ "$rt" = "litert-lm" ] && [ "$backend" = "cpu" ]; then
    to=(run_ys_cpu_cell ${to[@]+"${to[@]}"})
  fi
  local output="$OUT/${slug}.jsonl" offset=0 look="" started=""
  comparison_write_target "$output" || exit 2
  case "$(capture_kind)" in
    core-ai:native-benchmark-*) ;;  # This output contains console lines for the native importer.
    *)
      if [ -f "$output" ]; then
        offset=$(wc -c < "$output") || offset=""
      fi
      if [ -n "$offset" ]; then
        # The runner and its descendants include the launch wrappers and engine tree.
        look=$(python3 "$REPO/scripts/mac_host_busy.py" snapshot "$$" --log "$OUT/other-programs.local.txt") || look=""
      fi ;;
  esac
  local nil=""
  [ -z "$coreai_copy" ] || nil="$(mktemp)"
  weight_cache_ours && started="$(mktemp "${TMPDIR:-/tmp}/bench-launch.XXXXXX")"
  ${to[@]+"${to[@]}"} ${launch_env[@]+"${launch_env[@]}"} "$YS" run --runtime "$rt" --model-id "$mid" --task "$task_arg" --runs "$runs" \
    ${extra[@]+"${extra[@]}"} --output "$OUT/${slug}.jsonl" 2>&1 \
    | LC_ALL=C awk -v nil="$nil" 'nil && /nilError/ { print "nilError" > nil }
           { l[NR] = $0; if (/^error|[Ee]rror:|^yardstick: run=/) keep[NR]; if (!((NR - 4) in keep)) delete l[NR - 4] }
           END { for (i = 1; i <= NR; i++) if (i in l) print l[i] }'   # errors, run lines and the last four lines
  local rc=$?
  if [ "$rc" != 0 ]; then echo "the program ended with code $rc" >&2; fi
  if [ "${release_list:-0}" = 1 ] && [ "$rt" = "litert-lm" ]; then drop_weight_caches; fi
  if [ -n "$nil" ]; then
    if [ "$rc" != 0 ] && [ -s "$nil" ]; then coreai_cache forget "$coreai_copy"; fi
    rm -f "$nil"
  fi
  # The merge reads the GPU once more: what other programs used of it since the look.
  if [ -n "$look" ] && ! python3 "$REPO/scripts/mac_host_busy.py" merge "$output" "$look" --offset "$offset" --exclude "$$"; then
    echo "error: busyOthers annotation failed for $output (launch rc=$rc)" >&2
    [ "$rc" = 0 ] && rc=1
  fi
  if [ -n "$started" ]; then
    # metrics.firstEver, as on the phones: true = this launch wrote the weight cache, so its memory is not the row's
    local built=false
    [ -n "$(weight_caches -size +1024k -newer "$started")" ] && built=true
    rm -f "$started"
    [ "$built" = true ] && echo "this launch wrote the weight cache itself: firstEver"
    if [ -f "$output" ] && ! python3 "$REPO/scripts/mac_host_busy.py" first-ever "$output" "$built" --offset "${offset:-0}"; then
      echo "error: firstEver annotation failed for $output (launch rc=$rc)" >&2
      [ "$rc" = 0 ] && rc=1
    fi
  fi
  # What the program does not write of the conditions a comparison needs: which run of the launch a record is, the CPU
  # threads, the sha256 of the model file, looked up where the program looks (its own home, model_launch_env).
  case "$rt:$task" in core-ai:native-benchmark-*) offset="" ;; esac
  if [ -n "$offset" ] && ! ${launch_env[@]+"${launch_env[@]}"} python3 "$REPO/scripts/record_conditions.py" launch "$output" \
      --offset "$offset" --runs "$runs"; then
    echo "error: the conditions were not added to $output (launch rc=$rc)" >&2
    [ "$rc" = 0 ] && rc=1
  fi
  return $rc
}

# LiteRT-LM keeps a weight cache per model file beside its other caches, as large as the weights: three models left 90 GB on
# 2026-12-19, and the CPU path's XNNPACK cache of one 27B file 25.7 GB on 2026-12-22. Keep one row or one group in turns at a time.
#   - one launch of one pass, not recorded, writes it before the row's first counted launch (build_weight_cache). A launch that
#     writes it has the weights in memory twice: LFM3 1.7B read 988 to 996 MB with the cache dropped after every launch
#     (2026-12-20 to 12-23), 715 to 718 MB with the cache there.
#   - a group in turns keeps its caches until the reverse pass ends. Otherwise a cache stays while the next LiteRT-LM
#     launch is of the same row. The runner also drops the caches when the
#     runner ends or is stopped (drop_weight_caches). Only files written since this runner began, and open in no process.
#   - a runner that is killed outright cannot do that. So two files beside the caches say when it began and which model files it
#     launched; the next runner takes away what those name (drop_left_over_caches), and nothing else.
# BENCH_LITERT_CACHE_KEEP=1: a caller that starts this runner once per launch does both itself.
CACHES_SINCE=""     # a file as old as this run of the runner, in the folder of the caches: edge-llm-bench-runner.<pid>
CACHE_LINE=""       # the row whose cache is on the disk

weight_cache_ours(){ # run_cell's row is a LiteRT-LM row of the yardstick, and the caches are this runner's to keep
  # A release comparison has its own cache folders and a fixed sequence of launches.
  [ "${release_list:-0}" = 0 ] || return 1
  [ "$rt" = "litert-lm" ] && [ "${BENCH_LITERT_CACHE_KEEP:-0}" != 1 ] || return 1
  case "$task" in asr-rtf-*|vl-*|tts-rtf-*) return 1 ;; esac
}

weight_cache_folder(){
  # Without BENCH_LITERT_CACHE_DIR the program takes macOS's own folder for this user, whatever TMPDIR says. Under another TMPDIR
  # the caches stayed there, and a launch with another context size doubled them (2026-12-23: 298 MB, then 596).
  local folder="${BENCH_LITERT_CACHE_DIR:-}"
  [ -n "$folder" ] || folder="$(getconf DARWIN_USER_TEMP_DIR 2>/dev/null)" || folder="${TMPDIR:-/tmp}"
  printf '%s' "$folder"
}

weight_caches(){ # [find's tests] -> the weight caches of LiteRT-LM that fit them, one path a line
  find "$(weight_cache_folder)" -maxdepth 1 -type f \( -name '*_mldrift_weight_cache.bin' -o -name '*.xnnpack_cache' \) "$@" 2>/dev/null || true
}

row_model_files(){ # [find's action] -> the .litertlm files of the row's repo in the Hub cache
  local hub="${HF_HUB_CACHE:-${HF_HOME:-$HOME/.cache/huggingface}/hub}"
  find -L "$hub/models--$(cut -d/ -f1-2 <<<"$mid" | sed 's,/,--,')/snapshots" -name '*.litertlm' -type f "$@" 2>/dev/null || true
}

weight_cache_room(){ # 0 = the row's cache fits and BENCH_DISK_FLOOR_GB stay free
  # 4 = less than the 5 GB that compare.py and cloud_week/this_mac.py leave free: a list that they let start loses no row here.
  # The row's weights: the largest .litertlm of its repo, at most too much.
  local need free
  need="$(row_model_files -exec du -kL {} + | sort -rn | awk 'NR == 1 { print $1 }')" || need=""
  free="$(df -Pk "$(weight_cache_folder)" 2>/dev/null | awk 'NR == 2 { print $4 }')" || free=""
  [ -n "$free" ] || return 0
  [ $((free - ${need:-0})) -ge $((${BENCH_DISK_FLOOR_GB:-4} * 1000000)) ]
}

build_weight_cache(){ # before the row's cooldown -> 1 when the row cannot run
  weight_cache_ours || return 0
  local built
  if [ -n "$turn_group" ]; then
    for built in ${group_caches[@]+"${group_caches[@]}"}; do
      [ "$built" != "$line" ] || return 0
    done
  else
    [ "$CACHE_LINE" != "$line" ] || return 0
    drop_weight_caches
  fi
  if ! weight_cache_room; then
    echo "SKIPPED $rt $mid $task$identity${backend:+ backend=$backend} reason=no-room-for-the-weight-cache (BENCH_DISK_FLOOR_GB=${BENCH_DISK_FLOOR_GB:-4})" \
      | tee -a "$OUT/SKIPPED.txt"
    return 1
  fi
  if [ -n "$turn_group" ]; then group_caches+=("$line"); else CACHE_LINE="$line"; fi
  row_model_files | sed 's,.*/,,' >> "$CACHES_SINCE.files"      # before the engine writes: it may be killed while it does
  local -a to=() launch_env=()
  local folder rc=0 t0=$SECONDS
  model_launch_env
  command -v gtimeout >/dev/null && to=(gtimeout "${CELL_TIMEOUT:-1800}")
  folder="$(mktemp -d "${TMPDIR:-/tmp}/bench-build.XXXXXX")"
  : > "$folder/start"
  ${to[@]+"${to[@]}"} ${launch_env[@]+"${launch_env[@]}"} "$YS" run --runtime "$rt" --model-id "$mid" --task "$task_arg" --runs 1 \
    ${extra[@]+"${extra[@]}"} --output "$folder/build.jsonl" > "$folder/build.log" 2>&1 || rc=$?
  [ "$rc" = 0 ] || tail -4 "$folder/build.log"
  log "weight cache of $mid${backend:+ ($backend)}: one pass, not recorded, $((SECONDS - t0))s, exit $rc"
  # without a record the pass did not end, and the cache may be cut off
  [ -s "$folder/build.jsonl" ] || weight_caches -newer "$folder/start" | drop_unless_open || true
  rm -rf "$folder"
  first=0       # the first row of a session has no cooldown before it, unless a model has just run
  return 0
}

drop_unless_open(){ # paths on stdin
  local f r o
  while IFS= read -r f; do
    # lsof with status 1 and nothing printed = nobody has the file open; anything else keeps the file
    r=0; o=$(lsof -t "$f" 2>&1) || r=$?
    if [ "$r" = 1 ] && [ -z "$o" ]; then rm -f "$f" && echo "dropped a weight cache: $f"; else echo "kept a weight cache that is open: $f"; fi
  done
}

drop_weight_caches(){
  [ -n "$CACHES_SINCE" ] && [ "${BENCH_LITERT_CACHE_KEEP:-0}" != 1 ] || return 0
  CACHE_LINE=""
  weight_caches -newer "$CACHES_SINCE" | drop_unless_open || true
  return 0
}

left_over_caches(){ # <note file of a runner> -> the caches written since, of the model files it launched
  local f name
  weight_caches -newer "$1" | while IFS= read -r f; do
    name="$(basename "$f")"
    # <model file>_<time>_<size>_mldrift_weight_cache.bin or <model file>_....xnnpack_cache
    if grep -qxF "${name%%.litertlm*}.litertlm" "$1.files" 2>/dev/null; then printf '%s\n' "$f"; fi
  done
}

drop_left_over_caches(){ # of runners that were killed outright (kill -9, a crash of the machine)
  [ "${BENCH_LITERT_CACHE_KEEP:-0}" != 1 ] || return 0
  local since pid
  for since in "$(weight_cache_folder)"/edge-llm-bench-runner.*; do
    pid="${since##*.}"
    case "$pid" in *[!0-9]*) continue ;; esac                   # the list of files beside it
    [ -f "$since" ] && ! kill -0 "$pid" 2>/dev/null || continue
    echo "a runner (pid $pid) was killed before it could take its weight cache away"
    left_over_caches "$since" | drop_unless_open || true
    # its engine may still run and hold the cache: then the notes stay, for the runner after this one
    [ -n "$(left_over_caches "$since")" ] || rm -f "$since" "$since.files"
  done
  return 0
}

ys_args(){
  # run_cell's options as the yardstick's arguments: extra and task_arg (run_cell / dry_run_ys_cell locals). 1 = backend= is not for this runtime.
  extra=() task_arg="$task"
  [ -n "$ctx" ] && extra+=(--context-tokens "$ctx")
  [ -n "$maxtok" ] && extra+=(--max-tokens "$maxtok")
  # backend= on a mac litert-lm row selects the engine's compute backend
  # (cpu rows stamp runtime litert-lm-cpu — a separate arm, as on Android).
  if [ -n "$backend" ]; then
    if [ "$rt" = "litert-lm" ]; then
      extra+=(--litert-backend "$backend")
      # ynnpack=1 on a litert-lm cpu row: YNNPACK kernels instead of XNNPACK's
      # (yardstick --litert-ynnpack on; the iOS app's flag, Android's ynnpack=1).
      [ "$ynnpack" = "1" ] && extra+=(--litert-ynnpack on)
    elif [ "$rt" = "llama.cpp" ]; then
      extra+=(--llama-backend "$backend")
    elif [ "$rt" != "core-ai" ] || [ "$backend" != "ane" ]; then
      return 1  # the Core AI stock arm's ane is arm identity only (core-ai-ane); the engine picks the Neural Engine
    fi
  fi
  # output-cap= on a mac litert-lm row (engine | drain), with or without backend= (a GPU row names none)
  [ -n "$outcap" ] && [ "$rt" = "litert-lm" ] && extra+=(--litert-output-cap "$outcap")
  [ -n "$sampler" ] && extra+=(--litert-sampler "$sampler")
  if [ -n "$drafter" ] && [ "$rt" = mlx-swift ]; then
    extra+=(--mlx-drafter "$drafter" --mlx-drafter-model "$drafter_file")
  elif [ -n "$drafter" ]; then
    extra+=(--litert-drafter "$drafter")
  fi
  case "$task" in native-benchmark-*)
    # The native benchmark runs INSTEAD of a task (yardstick resolves --task
    # before the native branch, so it must still name a real task id): LiteRT-LM's
    # benchmark(), MLXRuntime.nativeBenchmark, LlamaCppRuntime.nativeBenchmark, or for
    # the Core AI stock arm Apple's llm-benchmark measurement.
    if [ "$rt" = "core-ai" ]; then
      extra+=(--coreai-native-benchmark "${task#native-benchmark-}")
    elif [ "$rt" = "mlx-swift" ]; then
      extra+=(--mlx-native-benchmark "${task#native-benchmark-}")
      # A program built before the option existed stops at a word it does not know. Its row keeps the program's own step, and the record shows it.
      local step; step="$(cell_opt mlx-native-step "" ${opts[@]+"${opts[@]}"})"
      if [ -n "$step" ] || [ ! -f "$YS" ] || LC_ALL=C grep -q -a -- --mlx-native-step "$YS"; then
        extra+=(--mlx-native-step "${step:-package}")
      fi
    elif [ "$rt" = "llama.cpp" ]; then
      extra+=(--llama-native-benchmark "${task#native-benchmark-}")
    else
      extra+=(--litert-native-benchmark "${task#native-benchmark-}")
      [ -z "$native_prompt" ] || extra+=(--native-prompt "$native_prompt")
    fi
    task_arg="short-chat" ;;
  esac
  return 0
}

dry_run_ys_cell(){
  # --dry-run for a row the yardstick (or a task driver) runs: its resolved command, read
  # only — no cooldown, no capture file, no SKIPPED.txt / session_provenance.txt line.
  # bash dynamic scope: rt/mid/task/runs/ctx/maxtok/backend/slug are run_cell locals. The
  # arguments are the capture path's (ys_args).
  local extra=() task_arg="$task" dir
  if [ "$rt" = "core-ai" ]; then
    case "$task" in native-benchmark-*)
      if ! coreai_has_forced_task "$mid"; then
        printf 'DRY-RUN %s -> %s %s %s %s %s\n' "$rt" "$REPO/scripts/coreai_mac_wrapper.sh" "$mid" "$task" "$runs" "$OUT"
        return
      fi ;;
    esac
    if [ -n "$(coreai_folder "$mid")" ]; then
      dir="$BENCH_COREAI_MODELS_DIR/$(coreai_folder "$mid")"
      if [ ! -f "$dir/metadata.json" ]; then
        printf 'DRY-RUN SKIPPED %s %s %s reason=coreai-bundle-not-staged (%s)\n' "$rt" "$mid" "$task" "$dir"
        return
      fi
      printf 'DRY-RUN   bundle staged: %s\n' "$dir"
    fi
    if captured; then printf 'DRY-RUN   no first load for %s: already captured\n' "$mid"; else coreai_first_load; fi
  fi
  if [ "$rt" = "cactus" ]; then
    printf 'DRY-RUN SKIPPED %s %s %s reason=no-mac-arm\n' "$rt" "$mid" "$task"
    return
  fi
  local why; why="$(metal_build_ready)" || { printf 'DRY-RUN %s\n' "$why"; return; }
  case "$task" in asr-rtf-*|vl-*|tts-rtf-*)
    printf 'DRY-RUN %s %s %s -> its task driver (scripts/{asr_rtf,vl_response,tts_rtf}_mac.py), no dry run of its own\n' "$rt" "$mid" "$task"
    return ;;
  esac
  if ! ys_args; then
    printf 'DRY-RUN SKIPPED %s %s %s reason=backend-option-is-litert-lm-only\n' "$rt" "$mid" "$task$identity"
    return
  fi
  local xs=""
  [ ${#extra[@]} -gt 0 ] && xs=" ${extra[*]}"   # bash 3.2 + set -u: an empty "${extra[@]}" is unbound
  local -a launch_env=()
  model_launch_env
  printf 'DRY-RUN '
  if [ ${#launch_env[@]} -gt 0 ]; then printf '%q ' "${launch_env[@]}"; fi
  printf '%s run --runtime %s --model-id %s --task %s --runs %s%s --output %s\n' \
    "$YS" "$rt" "$mid" "$task_arg" "$runs" "$xs" "$OUT/${slug}.jsonl"
}

run_et_cell(){
  # One capture attempt of the current executorch cell (bash dynamic scope: et_args/slug
  # are run_cell locals): one runner process per run, records appended to the cell's JSONL.
  # Exit 75 = the cell's inputs or runner are not staged (nothing ran).
  comparison_write_target "$OUT/${slug}.jsonl" || exit 2
  BENCH_BUSY_COOL="$cool" marked_once et_env "$ET_PYTHON" "$REPO/scripts/executorch_mac.py" "${et_args[@]}" --pause "${ET_PAUSE:-30}" \
    --timeout "${CELL_TIMEOUT:-1800}" --output "$OUT/${slug}.jsonl" --campaign-dir "$OUT"
}

et_env(){
  # The pinned release, or a beside= line's (run_cell local `beside`): that release's runner
  # build and its sha256 registry (ops/beside-pins.json, unless BENCH_EXTRA_PINS names one).
  if [ -n "${beside:-}" ]; then
    BENCH_EXECUTORCH_TAG="$beside" BENCH_EXECUTORCH_BESIDE="$beside" \
      BENCH_EXTRA_PINS="${BENCH_EXTRA_PINS:-$REPO/ops/beside-pins.json}" "$@"
  else
    "$@"
  fi
}

run_ort_cell(){
  # One capture attempt of an onnxruntime-genai cell: ort_args is a run_cell local.
  # The driver bounds each run itself (--timeout: the load with run 1, then each later
  # run); its exit is 1 when a run failed (crash, missing metric, text check, telemetry
  # or GPU witness) or was not attempted (the engine process ended before it).
  "$ORTGENAI_PYTHON" "$REPO/scripts/ortgenai_mac.py" "${ort_args[@]}" \
    --output "$OUT/${slug}.jsonl" --campaign-dir "$OUT"
}

mac_cells(){
  # Use the side arm's own name for binary selection, capture and FAILURES.txt
  # (session_check never counts its records towards the yardstick's litert-lm).
  # A beside= line of a runtime that has no second version here is dropped, before the yardstick
  # check, the dry run and the round list read the cells (its reason on stderr = SKIPPED.txt).
  # So is a line whose model files are not here: BENCH_CELLS_LEFT_OUT names a file with "<line><tab><what it lacks>"
  # each (scripts/prefetch_models.py --left-out). It is no failure: scripts/not_run.py.
  cells_for mac "$1" | LEFT_OUT="${BENCH_CELLS_LEFT_OUT:-}" awk '
    BEGIN { out = ENVIRON["LEFT_OUT"]; if (out != "") while ((getline l < out) > 0) { i = index(l, "\t"); lacks[substr(l, 1, i - 1)] = substr(l, i + 1) } }
    { sub(/\r$/, "") }
    $0 in lacks { print "CELL_NO_FILE mac " $0 " | " lacks[$0] > "/dev/stderr"; next }
    $1 !~ /^(executorch|mlx-lm|litert-lm|llama\.cpp|mlx-swift)$/ && / beside=[^ ]+/ {
      b = $0; sub(/.* beside=/, "", b); sub(/ .*/, "", b)
      print "SKIPPED " $1 " " $2 " " $3 " beside=" b " reason=beside-not-supported (no second version of this runtime on the Mac)" > "/dev/stderr"
      next }
    $1 == "litert-lm" && / backend=npu( |$)/ { $1 = "litert-lm-npu" }
    { print }'
}

run_npu_cell(){
  if [ ! -x "$LITERTLM_NPU_PYTHON" ]; then
    [ "$DRY_RUN" = 1 ] && printf 'DRY-RUN '
    echo "SKIPPED $rt $mid $task reason=litertlm-npu-venv-missing ($LITERTLM_NPU_PYTHON)"
    return 75
  fi
  USE_OS_COREAI=1 "$LITERTLM_NPU_PYTHON" "$REPO/scripts/litertlm_npu_mac.py" "${npu_args[@]}" \
    --output "$OUT/${slug}.jsonl" "$@"
}

# Capture marks (optional, 2026-12-20): when a host-side lock helper (LEG_MARK) offers cell-open / cell-close, this
# runner declares that it marks every capture and holds a mark over each one, so the host can let light work through
# between captures (cooldowns, checks) instead of only after the whole run. Without the helper nothing changes.
LEG_MARK="${LEG_MARK:-}"   # the helper's path, from the host environment
LEG_MARK_ON=0
leg_setup(){ # once, in cmd_run: declare when a window is open and the cell form exists
  [ "${BENCH_LEG_MARK:-1}" = 1 ] && [ -f "$LEG_MARK" ] || return 0
  python3 "$LEG_MARK" cell-open --help >/dev/null 2>&1 || return 0
  if python3 "$LEG_MARK" declare --pid $$ >/dev/null 2>&1; then
    LEG_MARK_ON=1; echo "leg marks: declared for pid $$"
  fi
}
leg_open(){ # -> a handle on stdout (empty when off); the mark lives while this runner lives
  [ "$LEG_MARK_ON" = 1 ] || return 0
  local h; h=$(python3 "$LEG_MARK" cell-open --label "${CAMPAIGN:-$(basename "$OUT")}" --leg "${slug##*/}" --pid $$ 2>/dev/null) || true
  echo "leg mark open: $slug handle=${h:-none} $(date +%T)" >&2
  printf '%s' "$h"
}
leg_close(){ # <handle>
  [ -n "${1:-}" ] || return 0
  python3 "$LEG_MARK" cell-close "$1" >/dev/null 2>&1; echo "leg mark close: $1 rc=$? $(date +%T)"
}
busy_checked(){ # <command...>: one launch. One that other programs disturbed is set aside and made once more (mac_host_busy.py judge) -> its exit code
  local file="$OUT/$slug.jsonl" offset=0 repeat rc began
  if [ -f "$file" ]; then offset=$(wc -c < "$file") || { "$@"; return; }; fi
  for repeat in 1 0; do
    began=$SECONDS; "$@"; rc=$?
    python3 "$REPO/scripts/mac_host_busy.py" judge "$file" "$offset" "$OUT" "$repeat" "$((SECONDS - began + ${cool%.*}))"
    [ "$?" = 75 ] || return "$rc"
    log "cooldown ${cool}s"; sleep "$cool"; took=$SECONDS
  done
}
marked(){ busy_checked marked_once "$@"; }

# A program beside yardstick writes its own conditions. What it appended gets the machine, and the day of a build without a number.
other_program(){
  local file="$OUT/$slug.jsonl" offset=0 rc=0
  if [ -f "$file" ]; then offset=$(wc -c < "$file") || offset=""; fi
  "$@" || rc=$?
  if [ -n "$offset" ] && [ -s "$file" ]; then
    python3 "$REPO/scripts/record_conditions.py" launch "$file" --offset "$offset" ||
      echo "warning: ${file##*/}: its new records do not say which machine ran them" >&2
  fi
  return "$rc"
}

marked_once(){ # <command...>: one capture that run_capture does not start, under a mark of its own -> the command's exit code
  local leg="" rc=0
  leg="$(leg_open)"
  other_program "$@" || rc=$?
  leg_close "$leg"
  return "$rc"
}

beside_step(){ # turns|plan|close|refuse <arguments>: one step of a pair (scripts/mac_beside.py); 0 = go on, 75 = refused there
  # A step that ends in any other way leaves its line here: no pair disappears without a word (bash dynamic scope: run_cell).
  local step="$1" rc=0; shift
  python3 "$REPO/scripts/mac_beside.py" "$step" --out "$OUT" --runtime "$rt" --tag "$beside" --model "$mid" --task "$task" \
    --backend "$backend" --slug "${slug%_beside*}" "$@" || rc=$?
  case "$rc" in
    0|75) ;;
    *) echo "REFUSED $rt $mid $task beside=$beside reason=check-failed (mac_beside.py $step ended with exit $rc)" \
         | tee -a "$OUT/BESIDE.txt" >&2 ;;
  esac
  return "$rc"
}

beside_leg(){ # <capture name> <CELL_TIMEOUT> [NAME=VALUE ...]: one launch of the pair, in a shell of its own
  # Its program, versions file, cache folder and capture name end with this shell, so no later line can meet them.
  ( slug="$1"; export CELL_TIMEOUT="$2"; shift 2
    for setting in ${@+"$@"}; do
      case "$setting" in YS=*) YS="${setting#YS=}" ;; *) export "${setting?}" ;; esac
    done
    run_capture )
}

beside_cache_home(){ # -> where the new version's own cache folders lie: on the disk the pinned program's caches are on
  local home=""
  [ ! -f "$(dirname "$YS")/BUNDLE.sha256" ] || home="${BENCH_LITERT_CACHE_DIR:-}"
  [ -n "$home" ] || home="$(getconf DARWIN_USER_TEMP_DIR 2>/dev/null)" || home="${TMPDIR:-/tmp}"
  printf '%s' "${home%/}"
}

drop_left_beside_caches(){ # a runner that was killed left its folder, as large as a model: its name has the runner's pid
  local folder pid
  for folder in "$(beside_cache_home)"/beside-caches.*; do
    pid="${folder##*/beside-caches.}" pid="${pid%%.*}"
    if [ -d "$folder" ] && [ -n "$pid" ] && ! kill -0 "$pid" 2>/dev/null; then find "$folder" -depth -delete; fi
  done
  return 0
}

# A look on this Mac waits for quiet before every launch. The parent takes a reading at each end.
look_reading(){
  local reply
  printf '%s' "$1" >&"$BENCH_LOOK_FD" && read -r reply && [ "$reply" = go ]
}

run_beside_pair(){
  # The beside= line of a runtime of the yardstick, right after its pinned line: old (that line) new new old, and for some
  # lines old new once more (mac_beside.py turns).
  # bash dynamic scope: rt/mid/task/task_arg/runs/extra/cool/slug/beside are run_cell locals.
  local pinned="${slug%_beside*}" name="beside/$slug" program="" stamp="" caches="" began=$SECONDS rc=0 leg bound turns need
  local -a legs
  if [ "${rounds:-1}" -gt 1 ]; then
    beside_step refuse --why round-mode --text "a round-mode run has its own order"; return
  elif [ "$LAST_SLUG" != "$pinned" ]; then
    beside_step refuse --why pinned-line --text "its pinned line did not run and pass right before it in this run"; return
  fi
  turns="$(beside_step turns)" || return
  legs=($turns)   # plain words; a here-string would need room on the disk
  need=$(( ${#legs[@]} * (cool + LAST_SECS) ))
  if [ "$need" -gt "$BESIDE_LEFT" ]; then
    beside_step refuse --why no-time \
      --text "${#legs[@]} more launches take about $need s and the pairs of this run have $BESIDE_LEFT s left"; return
  fi
  local -a programs=(--runs "$runs" --program "$YS" --pins "$BENCH_ENGINE_PINS_FILE")
  if stamp="$(beside_step plan "${programs[@]}")"; then
    program="${stamp%%$'\n'*}" stamp="${stamp#*$'\n'}"   # its two lines: the second program, the versions file it stamps from
    if [ -n "$native_prompt" ] && ! LC_ALL=C grep -qa -- --native-prompt "$program"; then
      beside_step refuse --why native-prompt --text "Update the second yardstick to a build supporting --native-prompt."
      return
    fi
    # The new version builds its own caches, in a folder of its own: neither version reads the other's.
    caches="$(mktemp -d "$(beside_cache_home)/beside-caches.$$.XXXXXX")" || {
      beside_step refuse --why no-folder --text "no folder for the new version's caches"; return; }
    for leg in "${legs[@]}"; do
      if [ -n "${BENCH_LOOK_FD:-}" ]; then
        look_reading B || break
      else
        log "cooldown ${cool}s"; sleep "$cool"
      fi
      bound=$(( BESIDE_LEFT - (SECONDS - began) ))
      [ "$bound" -gt 0 ] || { rc=1; break; }   # `close` says which launch is missing
      # A program that hangs costs its own pair: without this it would take the time of every other runtime's pairs too.
      [ "$bound" -lt "$(( 3 * LAST_SECS + 60 ))" ] || bound=$(( 3 * LAST_SECS + 60 ))
      [ "$bound" -lt "${CELL_TIMEOUT:-1800}" ] || bound="${CELL_TIMEOUT:-1800}"
      log "BESIDE $rt $beside / $mid / $task: $leg of old ${legs[*]//[0-9]/} ($(date +%H:%M:%S))"
      case "$leg" in
        old*) beside_leg "$name.$leg" "$bound" || rc=1 ;;
        *) beside_leg "$name.$leg" "$bound" "YS=$program" "BENCH_ENGINE_PINS_FILE=$stamp" \
             "BENCH_LITERT_CACHE_DIR=$caches" || rc=1 ;;
      esac
      if [ -n "${BENCH_LOOK_FD:-}" ]; then look_reading E || break; fi
      [ "$rc" = 0 ] || break
    done
    beside_step close "${programs[@]}"
    find "$caches" -depth -delete
  fi
  BESIDE_LEFT=$(( BESIDE_LEFT - (SECONDS - began) ))
}

beside_programs(){ # <cells file>: the second programs its beside lines name, fetched before the first line runs
  local tags got
  tags="$(mac_cells "$1" 2>/dev/null | awk '$1 ~ /^(litert-lm|llama\.cpp|mlx-swift)$/ && match($0, / beside=[^ ]+/) {
                                           print substr($0, RSTART + 8, RLENGTH - 8) }')"
  [ -n "$tags" ] || return 0
  got="$(python3 "$REPO/scripts/mac_beside.py" fetch --out "$OUT" $tags)" || return 0
  [ "${got:-0}" = 0 ] || first=0   # a download and a first start just ran: the first line gets its cooldown
}

run_python_cell(){
  # One capture attempt of an MLX or llama-server cell. One process:
  # the model loads once, one warm-up generation, then the cell's runs. Exit 75 = not the
  # registered environment or the folder is not staged (nothing ran); 1 = a run failed.
  # Allow the driver to reap a slow server before gtimeout kills it.
  local -a launch=(gtimeout --foreground --kill-after=15 "${CELL_TIMEOUT:-1800}"
                   env ${mlx_setting:+"$mlx_setting"} "$driver_py" "$driver" "${driver_args[@]}" --pause "$driver_pause"
                   --output "$OUT/${slug}.jsonl" --campaign-dir "$OUT")
  # A signal to just this shell must reach the runner while it waits for the server.
  local rc=0 pid
  "${launch[@]}" &
  pid=$!
  trap 'trap "" HUP INT TERM; kill -TERM "$pid" 2>/dev/null; wait "$pid"; exit 143' HUP INT TERM
  wait "$pid" || rc=$?
  trap 'exit 129' HUP; trap 'exit 130' INT; trap 'exit 143' TERM
  return "$rc"
}

run_capture(){ busy_checked capture_once; }

capture_once(){
  # A Core AI stock native-benchmark cell prints YARDSTICK_NATIVE_OK console lines, not records:
  # each launch that printed one gets its UTC start in app-path-native/<slug>.launch_times, which
  # native_import passes to scripts/import_native_benchmark.py (--launch-times counts launches).
  local native_t0="" ok0=0 ok1=0 rc=0
  case "$(capture_kind)" in core-ai:native-benchmark-*)
    native_t0="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
    ok0="$(grep -c '^YARDSTICK_NATIVE_OK' "$OUT/${slug}.jsonl" 2>/dev/null)" || true
    # a fresh capture file (none before, or the gate moved it to .attempt1) starts a fresh list
    if [ ! -f "$OUT/${slug}.jsonl" ]; then
      mkdir -p "$OUT/app-path-native"; : > "$OUT/app-path-native/${slug}.launch_times"
    fi ;;
  esac
  local leg=""
  leg="$(leg_open)"
  case "$rt" in
    onnxruntime-genai) other_program run_ort_cell || rc=$? ;;
    litert-lm-npu) other_program run_npu_cell || rc=$? ;;
    *) if [ -n "$driver" ]; then other_program run_python_cell || rc=$?; else run_ys_cell || rc=$?; fi ;;
  esac
  leg_close "$leg"
  if [ -n "$native_t0" ]; then
    ok1="$(grep -c '^YARDSTICK_NATIVE_OK' "$OUT/${slug}.jsonl" 2>/dev/null)" || true
    if [ "${ok1:-0}" -gt "${ok0:-0}" ]; then
      mkdir -p "$OUT/app-path-native"
      echo "$native_t0" >> "$OUT/app-path-native/${slug}.launch_times"
    fi
  fi
  return "$rc"
}

native_like(){ # <model-id> -> this campaign folder's Core AI task record (not native) of the model, for --like
  python3 - "$OUT" "$1" <<'PY'
import glob, json, os, sys
out, mid = sys.argv[1], sys.argv[2]
best = None
for f in sorted(glob.glob(os.path.join(out, "*.jsonl"))):
    try:
        with open(f, encoding="utf-8") as fh:
            r = json.loads(fh.readline())
    except (OSError, ValueError):
        continue
    if not isinstance(r, dict):
        continue
    task, device, model = r.get("task"), r.get("device"), r.get("model")
    dev = device.get("modelIdentifier") if isinstance(device, dict) else None
    # the stock arm's runtime exactly (records stamp core-ai-ane), as the iPhone runner's native_like;
    # a record of another shape is no --like
    if (r.get("runtime") != "core-ai-ane" or not isinstance(model, dict) or model.get("id") != mid
            or not isinstance(task, str) or task.startswith("native-benchmark-")
            or not isinstance(dev, str) or not dev):
        continue
    key = (task == "long-context-1024-gen256", str(r.get("timestamp") or ""))
    if best is None or key > best[0]:
        best = (key, f, dev)
if best:
    print(best[1] + "\t" + best[2])
PY
}

native_import(){ # the Core AI native cell's console lines -> schema-v1 records in app-path-native/, or NATIVE_IMPORT_PENDING
  local logf="$OUT/${slug}.jsonl" times="$OUT/app-path-native/${slug}.launch_times" found like dev rc=0
  # the import numbers the console's lines 1..N: earlier imports of this cell (a capture the gate moved to
  # .attempt1, an earlier round) go first, on every path, so no record of a line no longer in the file stays
  # (a line number follows the slug: another cell's slug that extends this one ends in _ctx..., not a digit)
  rm -f "$OUT/app-path-native/native_${slug}_"[0-9]*.json
  if [ ! -s "$times" ]; then
    echo "NATIVE_IMPORT_PENDING ${slug}.jsonl (no launch printed a YARDSTICK_NATIVE_OK line)" \
      | tee -a "$OUT/NATIVE_IMPORT_PENDING.txt"
    return 0
  fi
  found="$(native_like "$mid")" || found=""
  like="${found%%	*}"; dev="${found#*	}"
  if [ -z "$found" ] || [ -z "$dev" ]; then
    echo "NATIVE_IMPORT_PENDING ${slug}.jsonl (no Core AI task record of $mid with a device in this campaign folder for --like)" \
      | tee -a "$OUT/NATIVE_IMPORT_PENDING.txt"
    return 0
  fi
  python3 "$REPO/scripts/import_native_benchmark.py" --schema-v1 "$logf" --out "$OUT/app-path-native" \
    --like "$like" --launch-times "$(paste -sd, "$times")" --device "$dev" \
    --instrument "core-ai llm-benchmark measurement (CoreAIRuntime.nativeBenchmarkStock) via yardstick --coreai-native-benchmark" \
    2>> "$OUT/native_import.log" || rc=$?
  python3 "$REPO/scripts/record_conditions.py" folder "$OUT/app-path-native" --mac 2>> "$OUT/native_import.log" || rc=$?
  if [ "$rc" = 0 ]; then
    echo "NATIVE_IMPORTED ${slug}.jsonl -> app-path-native/ (--like $(basename "$like"))"
    # an earlier round's or launch's pending line for this cell no longer holds
    if [ -f "$OUT/NATIVE_IMPORT_PENDING.txt" ]; then
      grep -vF "NATIVE_IMPORT_PENDING ${slug}.jsonl " "$OUT/NATIVE_IMPORT_PENDING.txt" > "$OUT/NATIVE_IMPORT_PENDING.txt.tmp" || true
      if [ -s "$OUT/NATIVE_IMPORT_PENDING.txt.tmp" ]; then
        mv "$OUT/NATIVE_IMPORT_PENDING.txt.tmp" "$OUT/NATIVE_IMPORT_PENDING.txt"
      else
        rm -f "$OUT/NATIVE_IMPORT_PENDING.txt.tmp" "$OUT/NATIVE_IMPORT_PENDING.txt"
      fi
    fi
  else
    echo "NATIVE_IMPORT_PENDING ${slug}.jsonl (importer exit $rc; native_import.log)" \
      | tee -a "$OUT/NATIVE_IMPORT_PENDING.txt"
  fi
}

guard(){
  # Unified memory: a heavy CPU/GPU pipeline moves these numbers (spread-rule).
  # NB: pattern must not match the repo name "ios-llm-benchmark" in task paths.
  # The named-script list kept going stale (2026-08-27: export_gemma4_pf_pipelined
  # ran at 100% CPU/7 GB straight past it, and that morning's mac session came
  # out ~11% low) — so also match the coreai export venv and any scratchpad
  # export_*.py wholesale; refusing too eagerly costs a cooldown, missing costs
  # a session.
  # Every pattern is anchored at the program the process runs: its argv[0] (the
  # coreai venv's python, llm-benchmark, coreai-build), or the module / script a
  # python argv[0] runs. Unanchored, a name anywhere in an argv would match:
  # a prompt text in an agent CLI's argv that names
  # coreai-models/.venv/bin/python would make an idle Mac busy.
  # A process that is stopped (state T: a timing window pauses the other jobs) uses no CPU or GPU and does not
  # count (2026-12-19); a live one gets 3 minutes to end, and the refusal names it.
  # python's own flags only before the module or script (a python wrapper whose later
  # operands name scripts/convert.py is not the export)
  local py='^[^ ]*[Pp]ython[0-9.]*( -[A-Za-z]*[IBEsSuOqbdRv][A-Za-z]*| -[XW] [^ ]+)* ' pat found t=0
  pat='^[^ ]*coreai-models/\.venv/bin/python|^[^ ]*release/llm-benchmark( |$)|^[^ ]*coreai-build compile'
  pat="$pat|$py"'(-m coreai\.llm\.export|[^ ]*export_simple_template\.py|[^ ]*scratchpad/export_[A-Za-z0-9_]*\.py|[^ ]*scripts/(convert|verify_lock)\.py)'
  # ExecuTorch exports (export_llm, export_gemma4.py; scripts/executorch/) load the same
  # unified memory for minutes
  pat="$pat|$py"'(-m executorch\.extension\.llm\.export|[^ ]*export_gemma4\.py|[^ ]*scripts/executorch/(export_|run_gemma4_export))'
  while found="$(running "$pat")"; [ -n "$found" ]; do
    if [ "$t" -ge "${GUARD_WAIT:-180}" ]; then
      # the command line stays out of the message: the output of a run is kept with its records
      echo "refusing to start: heavy pipeline running (unified-memory contention): a Core AI or ExecuTorch build, export or"\
        "benchmark (\`ps -Awwo pid=,command=\` shows it)" >&2; exit 1
    fi
    local nap=$(( ${GUARD_WAIT:-180} - t )); [ "$nap" -le 10 ] || nap=10
    sleep "$nap"; t=$((t + nap))
  done
}

running(){ # <ERE> -> the first process whose command line (argv joined by spaces) matches it and that is not stopped
  # awk reads every line: a reader that closes early made ps exit 141 (SIGPIPE) under `set -o pipefail` and a
  # heavy job was missed (2026-10-08 06:21, a Core AI export at 518 %)
  # an unreadable list is named too: a heavy job cannot be ruled out
  local list; list="$(ps -Awwo stat=,command=)" && [ -n "$list" ] || { echo "(ps gave no process list)"; return 0; }
  awk '$1 !~ /^T/ { sub(/^ *[^ ]+ +/, ""); print }' <<<"$list" | grep -E "$1" | awk 'NR == 1'
  return 0
}

check_binary(){
  [ -x "$YS" ] || { echo "no yardstick at $YS: run ./bench setup mac (or build one: docs/setup.md)" >&2; exit 1; }
  local ver flavor
  ver="$("$YS" version 2>/dev/null || true)"
  flavor="$(sed -n 's/.*flavor=\([a-z-]*\).*/\1/p' <<<"$ver")"
  if [ -z "$flavor" ]; then
    echo "WARNING: $YS predates 'yardstick version' — cannot verify build flavor" >&2
  elif [ "$flavor" = "spm-lite" ] && [ "${YS_ALLOW_SPM:-0}" != "1" ]; then
    echo "refusing spm-lite yardstick ($YS): llama-cpp/coreml/executorch/anemll are" >&2
    echo "compiled out of the SwiftPM build. Use scripts/build_yardstick_mac.sh" >&2
    echo "(or YS_ALLOW_SPM=1 if every mac cell is mlx/litert/apple-fm)." >&2
    exit 1
  fi
  echo "yardstick: $YS ${ver:+($ver)}"
  [ -n "$BENCH_ENGINE_PINS_FILE" ] ||
    echo "No engine-pins.json belongs to this program, so the records will name no engine version (docs/setup.md)."
}

run_cell(){
  # One cell (one line of the cells file) in round $1. bash dynamic scope:
  # `first` and OUT/YS come from cmd_run; rt/mid/task/task_arg/runs/extra/slug
  # are read by run_ys_cell.
  local round="$1" line="$2" pair=0 took
  local rt mid task rest coreai_copy="" mlx_setting=""
  read -r rt mid task rest <<<"$line"
  case "$rt" in
    mlx-swift|mlx-lm|mlx-vlm) mlx_setting="$(mlx_mac_setting)" || return 1 ;;
  esac
  # A program built before its records named this variable runs without it, or its rows would pass for the usual ones.
  if [ "$rt" = mlx-swift ] && [ -z "${MLX_SDPA_D512_MIN_KL:-}" ] && [ -f "$YS" ] && ! LC_ALL=C grep -q -a mlx-sdpa-d512-min-kl "$YS"; then
    mlx_setting=""
  fi
  read -r -a opts <<<"${rest:-}"
  local runs cool ctx maxtok backend ynnpack outcap drafter drafter_file sampler slug beside is_local build
  # a row in turns (turns=, cmd_run) has two launches in one capture file: no gate that would move the file away
  [ -z "$(cell_opt turns "" ${opts[@]+"${opts[@]}"})" ] || local GATE_RETRY=0
  runs="$(cell_opt runs "$DEFAULT_RUNS" ${opts[@]+"${opts[@]}"})"
  is_local="$(cell_opt local 0 ${opts[@]+"${opts[@]}"})"
  beside="$(cell_opt beside "" ${opts[@]+"${opts[@]}"})"
  cool="$(cell_opt cooldown "$BASE_COOLDOWN" ${opts[@]+"${opts[@]}"})"
  ctx="$(cell_opt context-tokens "" ${opts[@]+"${opts[@]}"})"
  maxtok="$(cell_opt max-tokens "" ${opts[@]+"${opts[@]}"})"
  backend="$(cell_opt backend "" ${opts[@]+"${opts[@]}"})"
  ynnpack="$(cell_opt ynnpack "" ${opts[@]+"${opts[@]}"})"
  outcap="$(cell_opt output-cap "" ${opts[@]+"${opts[@]}"})"
  local native_prompt
  native_prompt="$(cell_opt native-prompt "" ${opts[@]+"${opts[@]}"})"
  sampler="$(cell_opt sampler "" ${opts[@]+"${opts[@]}"})"
  drafter="$(cell_opt drafter "" ${opts[@]+"${opts[@]}"})"   # with or without the helper model that guesses the next tokens
  drafter_file="$(cell_opt drafter-file "" ${opts[@]+"${opts[@]}"})"
  local reason="" needed="" server=""
  if [ "$rt" = llama.cpp ] && [ -n "$drafter" ]; then
    server=1
    reason="${BENCH_LLAMA_SERVER_ERROR:-}"
  fi
  case "$task" in short-chat-*-gen256) needed=short-chat-japanese-gen256 ;; esac
  # The Japanese question marks a build that has all four questions and adaptive mode.
  [ "$drafter" != adaptive ] || needed=short-chat-japanese-gen256
  if [ -z "$server" ] && [ "$rt" != mlx-vlm ] && [ "$rt" != litert-lm-python ] && { [ -f "$YS" ] || [ "$DRY_RUN" != 1 ]; }; then
    if [ -n "$needed" ] && ! LC_ALL=C grep -qFa -- "$needed" "$YS"; then
      reason="program-too-old (update yardstick to a build supporting ${task}${drafter:+ with the helper set to $drafter})"
    elif [ "$rt" = mlx-swift ] && [ -n "$drafter" ] && ! LC_ALL=C grep -qa -- --mlx-drafter-model "$YS"; then
      reason="program-without-mlx-drafter (update yardstick to a build supporting --mlx-drafter and --mlx-drafter-model)"
    fi
  fi
  build="$(cell_opt engine-build "" ${opts[@]+"${opts[@]}"})"
  # Capture file = cell identity. backend= and context-tokens= are part of it
  # (2026-09-18): the long-context column runs one (arm, model, task) at several
  # KV allocations, and the litert cpu/gpu arms never pool — without the suffix
  # the second such cell appended into the first one's file and was then
  # "already captured".
  slug="$(echo "${rt}_${mid}_${task}" | tr '/.' '__')"
  [ -n "$backend" ] && slug="${slug}_${backend}"
  [ "$ynnpack" = "1" ] && slug="${slug}_ynnpack"
  [ -n "$sampler" ] && slug="${slug}_sampler-$sampler"
  [ "$native_prompt" = text ] && slug="${slug}_prompt-text"
  [ -n "$drafter" ] && slug="${slug}_drafter-${drafter}"
  [ -n "$ctx" ] && slug="${slug}_ctx${ctx}"
  local start
  start="$(cell_opt start "" ${opts[@]+"${opts[@]}"})"
  if [ -n "$start" ]; then
    slug="${slug}_start${start}"
    round="$start"
    # The cache belongs to the file, across its starts.
    line="${line% start=*}"
  fi
  # a beside= line is another release of the same cell: its own capture file
  [ -n "$beside" ] && slug="${slug}_beside$(echo "$beside" | tr '.' '_')"
  case "$rt:$beside" in *:) ;; litert-lm:*|llama.cpp:*|mlx-swift:*) pair=1 ;; esac
  [ "$pair" = 1 ] || LAST_SLUG=""
  # A row without engine-build= that the Metal build's program runs is that build's row: it gets the build's file, and the released
  # library's program finds its own cell still to do. Under one name the second program would call the row captured and leave it empty.
  # The speech and image tasks run in LiteRT-LM's own command line, whatever library this program holds.
  case "$rt:$build:$task" in
    litert-lm::asr-rtf-*|litert-lm::vl-*) ;;
    litert-lm::*)
      build="$(litert_library)"
      case "$build" in *-metal) ;; *) build="" ;; esac ;;
  esac
  local identity="${drafter:+ drafter=$drafter}${build:+ engine-build=$build}"
  if [ -n "$reason" ]; then
    local said="SKIPPED $rt $mid $task$identity reason=$reason"
    echo "$said" >&2
    [ "$DRY_RUN" = 1 ] || echo "$said" >> "$OUT/SKIPPED.txt"
    return 0
  fi
  [ -n "$build" ] && slug="${slug}_$(echo "$build" | tr '.' '_')"

  if [ "$rt" = "uzu" ]; then
    local uzu_file recipe thinking
    local -a uzu_args=()
    uzu_file="$(cell_opt file "" ${opts[@]+"${opts[@]}"})"
    recipe="$(cell_opt recipe "" ${opts[@]+"${opts[@]}"})"
    thinking="$(cell_opt thinking model-default ${opts[@]+"${opts[@]}"})"
    # File, recipe and thinking mode are distinct capture identities.
    slug="${slug}_$(printf '%s' "$uzu_file|$recipe|$thinking" | shasum -a 256 | cut -c1-12)"
    uzu_args+=(--thinking "$thinking")
    if [ -n "$uzu_file" ]; then
      case "$uzu_file" in /*) ;; *) uzu_file="$UZU_MODEL_DIR/$uzu_file" ;; esac
      uzu_args+=(--model-path "$uzu_file" --record-model-id "$mid")
    else
      uzu_args+=(--model-id "$mid")
    fi
    [ -n "$ctx" ] && uzu_args+=(--context-tokens "$ctx")
    if [ "$DRY_RUN" = 1 ]; then
      "$UZU_PYTHON" "$REPO/scripts/uzu_mac.py" "${uzu_args[@]}" --recipe "$recipe" \
        --task "$task" --runs "$runs" --pause "${UZU_PAUSE:-5}" --output "$OUT/${slug}.jsonl" --dry-run
      return
    fi
  fi
  if [ "$rt" = "executorch" ]; then
    local et_file et_recipe et_threads
    local -a et_args=()
    et_file="$(cell_opt file "" ${opts[@]+"${opts[@]}"})"
    et_recipe="$(cell_opt recipe "" ${opts[@]+"${opts[@]}"})"
    et_threads="$(cell_opt threads "" ${opts[@]+"${opts[@]}"})"
    # file and recipe are capture identity, as for uzu
    slug="${slug}_$(printf '%s' "$et_file|$et_recipe" | shasum -a 256 | cut -c1-12)"
    et_args=(--model-id "$mid" --file "$et_file" --recipe "$et_recipe" --backend "$backend" \
      --task "$task" --runs "$runs")
    [ -n "$ctx" ] && et_args+=(--context-tokens "$ctx")
    [ -n "$et_threads" ] && et_args+=(--cpu-threads "$et_threads")
    if [ "$DRY_RUN" = 1 ]; then
      et_env "$ET_PYTHON" "$REPO/scripts/executorch_mac.py" "${et_args[@]}" --output "$OUT/${slug}.jsonl" --dry-run \
        || echo "DRY-RUN executorch $mid $task: not runnable as staged (above)"
      return 0
    fi
  fi
  if [[ "$rt" = litert-lm* && "$task" = native-benchmark-* ]]; then
    if [ "$rt" = litert-lm ] && [ -n "$native_prompt" ] && { [ -f "$YS" ] || [ "$DRY_RUN" != 1 ]; } &&
        ! LC_ALL=C grep -qa -- --native-prompt "$YS"; then
      skip_text "update yardstick to a build supporting --native-prompt"
      return 0
    fi
  fi
  if [ "$rt" = "litert-lm-npu" ]; then
    local npu_file npu_rev check rc
    local -a npu_args
    npu_file="$(cell_opt file "" "${opts[@]}")"
    npu_rev="$(cell_opt revision "" "${opts[@]}")"
    slug="${slug}_$(printf '%s' "$npu_file|$npu_rev" | shasum -a 256 | cut -c1-12)"
    npu_args=(--model-id "$mid" --file "$npu_file" --revision "$npu_rev" --backend "$backend"
              --task "$task" --context-tokens "$ctx" --runs "$runs" --pause "${LITERTLM_NPU_PAUSE:-0}")
    if [ -n "$native_prompt" ]; then
      if ! LC_ALL=C grep -qa -- --native-prompt "$REPO/scripts/litertlm_npu_mac.py"; then
        skip_text "update litertlm_npu_mac.py for --native-prompt"
        return 0
      fi
      npu_args+=(--native-prompt "$native_prompt")
    fi
    if [ "$DRY_RUN" = 1 ]; then
      run_npu_cell --dry-run
      rc=$?
      [ "$rc" = 75 ] && return 0
      return "$rc"
    fi
    # Missing inputs cost no cooldown.
    check="$(run_npu_cell --check)"
    rc=$?
    case "$rc" in
      0) ;;
      75) echo "$check" | tee -a "$OUT/SKIPPED.txt"; return ;;
      *) echo "FAIL $rt $mid $task preflight (exit $rc)" | tee -a "$OUT/FAILURES.txt"; return ;;
    esac
  fi
  local -a ort_args=()
  if [ "$rt" = "onnxruntime-genai" ]; then
    local ort_file ort_rev
    ort_file="$(cell_opt file "" ${opts[@]+"${opts[@]}"})"
    ort_rev="$(cell_opt revision "" ${opts[@]+"${opts[@]}"})"
    # The folder and its HF revision are capture identity beside backend= and ctx.
    slug="${slug}_$(printf '%s' "$ort_file|$ort_rev" | shasum -a 256 | cut -c1-12)"
    ort_args=(--model-id "$mid" --file "$ort_file" --revision "$ort_rev" --backend "$backend"
              --task "$task" --context-tokens "$ctx" --runs "$runs"
              --pause "${ORTGENAI_PAUSE:-0}" --timeout "${ORTGENAI_RUN_TIMEOUT:-900}")
    [ -n "${ORTGENAI_SMOKE:-}" ] && ort_args+=(--smoke "$ORTGENAI_SMOKE")
    [ -n "${ORTGENAI_QUIET_LABEL:-}" ] && ort_args+=(--quiet-label "$ORTGENAI_QUIET_LABEL")
    if [ ! -x "$ORTGENAI_PYTHON" ]; then
      # before the cooldown: a cell that cannot run takes no session time
      if [ "$DRY_RUN" = 1 ]; then
        echo "DRY-RUN SKIPPED $rt $mid $task backend=$backend reason=ortgenai-venv-missing ($ORTGENAI_PYTHON)"
      else
        echo "SKIPPED $rt $mid $task backend=$backend reason=ortgenai-venv-missing ($ORTGENAI_PYTHON)" | tee -a "$OUT/SKIPPED.txt"
      fi
      return
    fi
    if [ "$DRY_RUN" = 1 ]; then
      printf 'DRY-RUN %s -> %s.jsonl\n' "$rt" "$slug"
      "$ORTGENAI_PYTHON" "$REPO/scripts/ortgenai_mac.py" "${ort_args[@]}" --output "$OUT/${slug}.jsonl" --dry-run
      return
    fi
  fi
  local -a driver_args=()
  local driver_pause="${MLXLM_PAUSE:-0}"
  local driver_py="" driver=""
  if [[ "$rt" = mlx-lm || "$rt" = mlx-vlm || "$rt" = litert-lm-python || -n "$server" ]]; then
    driver="$REPO/scripts/mlxlm_mac.py"
    local mlx_file mlx_rev driver_check driver_rc
    mlx_file="$(cell_opt file "" ${opts[@]+"${opts[@]}"})"
    mlx_rev="$(cell_opt revision "" ${opts[@]+"${opts[@]}"})"
    # The folder and its HF revision are capture identity beside the version (the beside suffix above).
    local mlx_identity="$mlx_file|$mlx_rev"
    driver_args=(--model-id "$mid" --task "$task" --runs "$runs")
    if [ "$rt" = litert-lm-python ]; then
      driver="$REPO/scripts/litertlm_mac.py"
      driver_pause=0
      [ -z "$ctx" ] || driver_args+=(--context-tokens "$ctx")
      [ -z "$drafter" ] || driver_args+=(--drafter "$drafter")
    elif [ "$rt" = mlx-vlm ]; then
      mlx_identity+="|$drafter_file"
      driver_args+=(--package "$rt" --drafter "$drafter" --drafter-file "$drafter_file")
    fi
    if [ -n "$server" ]; then
      driver="$REPO/scripts/llama_server_mac.py"
      driver_args+=(--drafter "$drafter" --context-tokens "${ctx:-4096}")
      [ -z "$drafter_file" ] || driver_args+=(--drafter-file "$drafter_file")
    else
      slug="${slug}_$(printf '%s' "$mlx_identity" | shasum -a 256 | cut -c1-12)"
    fi
    identity+="${beside:+ beside=$beside} capture=${slug}.jsonl"
    [ -n "$mlx_file" ] && driver_args+=(--file "$mlx_file")
    [ -n "$mlx_rev" ] && driver_args+=(--revision "$mlx_rev")
    [ -n "$beside" ] && driver_args+=(--beside "$beside")
    # before the cooldown: the registered interpreter, its versions and engine libraries, and a staged
    # folder (the instrument's --dry-run), or the cell takes no session time
    if [ -n "$server" ]; then
      driver_py="$(command -v python3)"
    else
      driver_py="$(python3 "$driver" --package "$rt" --print-python ${beside:+--beside "$beside"} 2>&1)"
    fi
    driver_rc=$?
    if [ "$driver_rc" = 0 ] && [ -x "$driver_py" ]; then
      driver_check="$(env ${mlx_setting:+"$mlx_setting"} "$driver_py" "$driver" "${driver_args[@]}" --output "$OUT/${slug}.jsonl" --dry-run 2>&1)"
      driver_rc=$?
    else
      driver_check="$rt venv missing (${driver_py})"
      driver_rc=75
    fi
    if [ "$DRY_RUN" = 1 ]; then
      printf 'DRY-RUN %s%s%s -> %s.jsonl\n' "$rt" "${beside:+ beside=$beside}" "${mlx_setting:+ $mlx_setting}" "$slug"
      [ "$driver_rc" = 0 ] && echo "$driver_check" \
        || echo "DRY-RUN SKIPPED $rt $mid $task$identity reason=$rt-not-staged ($driver_check)"
      return
    fi
    case "$driver_rc" in
      0) ;;
      75) echo "SKIPPED $rt $mid $task$identity reason=$rt-not-staged ($driver_check)" \
            | tee -a "$OUT/SKIPPED.txt"; return ;;
      *) echo "FAIL $rt $mid $task$identity preflight (exit $driver_rc): $driver_check" \
            | tee -a "$OUT/FAILURES.txt"; return ;;
    esac
    comparison_write_target "$OUT/${slug}.jsonl" || return 2
  fi
  if [ "$DRY_RUN" = 1 ]; then
    if [ "$pair" = 1 ]; then
      if [ "$round" = 2 ] && [ "${rounds:-1}" = 1 ] && [ -n "$(cell_opt turns "" "${opts[@]}")" ]; then
        echo "DRY-RUN $rt $mid $task beside=$beside: run the pair again only if a launch is missing"
        return
      fi
      python3 "$REPO/scripts/mac_beside.py" plan --dry-run --out "$OUT" --runtime "$rt" --tag "$beside" --model "$mid" \
        --task "$task" --backend "$backend" --slug "${slug%_beside*}" --runs "$runs" --program "$YS" --pins "$BENCH_ENGINE_PINS_FILE"
      return
    fi
    dry_run_ys_cell
    return
  fi

  # Before prompt-specific slugs, text launches could land in the default file.
  # Never resume that file as a fill run or append the other prompt to it.
  if [[ "$rt" = litert-lm && "$task" = native-benchmark-* && -s "$OUT/${slug}.jsonl" ]]; then
    python3 - "$REPO/scripts" "$OUT/${slug}.jsonl" "$native_prompt" <<'CHECK_PROMPT' || return 1
import json, sys
sys.path.insert(0, sys.argv[1])
from bench_common import text_prompt
with open(sys.argv[2]) as capture:
    if any(text_prompt(json.loads(line)) != (sys.argv[3] == "text") for line in capture if line.strip()):
        sys.exit(f"{capture.name} used another native prompt. Use a new campaign.")
CHECK_PROMPT
  fi
  local extra=() task_arg="$task"
  if weight_cache_ours && ys_args && ! captured; then build_weight_cache || return; fi
  # a pair has a cooldown before each of its launches (run_beside_pair)
  [ "$pair" = 1 ] || { [ "$first" = 1 ] && first=0 || { log "cooldown ${cool}s"; sleep "$cool"; }; }

  if [ "$rt" = "core-ai" ]; then
    case "$task" in
      native-benchmark-*)
        if ! coreai_has_forced_task "$mid"; then
          # Engine-native synthetic benchmark of an own export = Apple's external
          # llm-benchmark binary (own timing, no --context-tokens; the caveat travels
          # in the wrapper's provenance note).
          marked "$REPO/scripts/coreai_mac_wrapper.sh" "$mid" "$task" "$runs" "$OUT" \
            || echo "FAIL core-ai $mid $task" >> "$OUT/FAILURES.txt"
          return
        fi ;;  # the stock arm: the same measurement in the yardstick (--coreai-native-benchmark, below)
    esac
    # Prompt tasks run through yardstick's CoreAIRuntime below, like every
    # other arm. A bundle that is not staged is SKIPPED with its reason —
    # "not yet measured" in the table, not four failed runs.
    coreai_bundle_ready "$mid" || return
    coreai_is_stock "$mid" && coreai_stock_provenance "$mid"
  fi
  if [ "$rt" = "cactus" ]; then
    echo "SKIPPED $rt $mid $task reason=no-mac-arm" | tee -a "$OUT/SKIPPED.txt"
    return
  fi
  local why; why="$(metal_build_ready)" || { echo "$why" | tee -a "$OUT/SKIPPED.txt"; return; }

  if captured; then
    log "SKIP $slug round $round (already captured; FORCE=1 to redo)"
    return
  fi

  if [ "$rt" = core-ai ]; then coreai_first_load || return; fi

  # asr-rtf-* cells (docs/asr-rtf-v1.md): LiteRT-LM's own ASR CLI through
  # scripts/asr_rtf_mac.py, not yardstick — same campaign dir, same record shape,
  # one JSONL per cell; the post-capture gate below reads decode metrics and does
  # not apply. validate_cells.py already requires backend= and file= here.
  if [ "$rt" = "uzu" ]; then
    if [ -n "$uzu_file" ] && [ ! -f "$uzu_file/config.json" ]; then
      echo "SKIPPED $rt $mid $task reason=uzu-own-export-not-staged ($uzu_file)" | tee -a "$OUT/SKIPPED.txt"
      return
    fi
    log "CELL $rt / $mid / $task recipe=$recipe runs=$runs round=$round (cold processes; smoke only)"
    marked "$UZU_PYTHON" "$REPO/scripts/uzu_mac.py" "${uzu_args[@]}" --recipe "$recipe" \
      --task "$task" --runs "$runs" --pause "${UZU_PAUSE:-5}" --timeout "${CELL_TIMEOUT:-600}" \
      --output "$OUT/${slug}.jsonl" --campaign-dir "$OUT" \
      || echo "FAIL $rt $mid $task round=$round" >> "$OUT/FAILURES.txt"
    # The driver validates schema, finite counters, total token budget and text.
    # These contended cold smoke rows are not admitted as warm dashboard timing.
    return
  fi
  if [ "$rt" = "executorch" ]; then
    log "CELL $rt / $mid / $task backend=$backend${ctx:+ ctx=$ctx} runs=$runs round=$round ($(date +%H:%M:%S))"
    run_et_cell
    case $? in
      0) ;;
      75) echo "SKIPPED $rt $mid $task backend=$backend reason=executorch-inputs-not-staged" | tee -a "$OUT/SKIPPED.txt"
          return ;;
      *) echo "FAIL $rt $mid $task backend=$backend round=$round" >> "$OUT/FAILURES.txt" ;;
    esac
    # the post-capture gate of the yardstick cells (below), on this cell's JSONL
    if [ -f "$OUT/${slug}.jsonl" ] && [ "${GATE_RETRY:-1}" = "1" ]; then
      gate="$(python3 "$REPO/scripts/cell_gate.py" --runs "$runs" --jsonl "$OUT/${slug}.jsonl")" || true
      case "$gate" in HOT*|SPREAD*|DEAD*|COLLAPSE*)
        log "gate: $gate — quarantine + cooldown ${GATE_COOLDOWN:-180}s, re-run once"
        mv "$OUT/${slug}.jsonl" "$OUT/${slug}.jsonl.attempt1"
        sleep "${GATE_COOLDOWN:-180}"
        run_et_cell || echo "FAIL $rt $mid $task backend=$backend (gate retry)" >> "$OUT/FAILURES.txt"
        gate2="$(python3 "$REPO/scripts/cell_gate.py" --runs "$runs" --jsonl "$OUT/${slug}.jsonl" 2>/dev/null)" || true
        case "$gate2" in HOT*|SPREAD*|DEAD*|COLLAPSE*)
          echo "GATE_FAIL $rt $mid $task${drafter:+ drafter=$drafter} first='$gate' retry='$gate2' (retry kept; ⚠ downstream)" \
            | tee -a "$OUT/FLAGGED.txt" ;;
        esac
        gate="$gate2" ;;
      esac
      flag_loop "$gate"
    fi
    return
  fi
  case "$task" in asr-rtf-*)
    log "CELL $rt / $mid / $task backend=$backend runs=$runs round=$round ($(date +%H:%M:%S))"
    marked python3 "$REPO/scripts/asr_rtf_mac.py" --model-id "$mid" --task "$task" --backend "$backend" \
      --file "$(cell_opt file "" ${opts[@]+"${opts[@]}"})" --runs "$runs" \
      --output "$OUT/${slug}.jsonl" --campaign-dir "$OUT" \
      || echo "FAIL $rt $mid $task backend=$backend round=$round" >> "$OUT/FAILURES.txt"
    return ;;
  esac
  # vl-* cells (docs/vl-response-v1.md): LiteRT-LM's own CLI with an image in the
  # prompt, through scripts/vl_response_mac.py — same campaign dir, same record shape.
  case "$task" in vl-*)
    log "CELL $rt / $mid / $task backend=$backend runs=$runs round=$round ($(date +%H:%M:%S))"
    marked python3 "$REPO/scripts/vl_response_mac.py" --model-id "$mid" --task "$task" --backend "$backend" \
      --file "$(cell_opt file "" ${opts[@]+"${opts[@]}"})" --runs "$runs" \
      --output "$OUT/${slug}.jsonl" --campaign-dir "$OUT"
    case $? in
      0) ;;
      75) echo "SKIPPED $rt $mid $task backend=$backend reason=model-file-not-staged" | tee -a "$OUT/SKIPPED.txt" ;;
      *) echo "FAIL $rt $mid $task backend=$backend round=$round" >> "$OUT/FAILURES.txt" ;;
    esac
    return ;;
  esac
  # tts-rtf-* cells (docs/tts-rtf-v1.md): the model's public LiteRT reference
  # pipeline in its pinned venv, through scripts/tts_rtf_mac.py (runtime `litert`).
  case "$task" in tts-rtf-*)
    log "CELL $rt / $mid / $task runs=$runs round=$round ($(date +%H:%M:%S))"
    marked python3 "$REPO/scripts/tts_rtf_mac.py" --model-id "$mid" --task "$task" \
      --file "$(cell_opt file "" ${opts[@]+"${opts[@]}"})" --runs "$runs" \
      --output "$OUT/${slug}.jsonl" --campaign-dir "$OUT" \
      || echo "FAIL $rt $mid $task round=$round" >> "$OUT/FAILURES.txt"
    return ;;
  esac

  if [[ "$rt" = onnxruntime-genai || "$rt" = litert-lm-npu || -n "$driver" ]]; then
    if [ -n "$driver" ] && [ "$rt" != litert-lm-python ]; then
      log "CELL $rt${beside:+ beside=$beside} / $mid / $task runs=$runs round=$round ($(date +%H:%M:%S)) (one engine process: one load, one warm-up, $runs warm runs)"
    else
      log "CELL $rt / $mid / $task backend=$backend ctx=$ctx runs=$runs round=$round ($(date +%H:%M:%S)) (one engine process: run 1 cold, runs 2..$runs warm)"
    fi
    local rc=0
    run_capture || rc=$?
    case "$rt:$rc" in
      *:0) ;;
      litert-lm-npu:75|litert-lm-python:75|mlx-lm:75|mlx-vlm:75|llama.cpp:75) echo "SKIPPED $rt $mid $task$identity reason=inputs-not-staged" | tee -a "$OUT/SKIPPED.txt"; return ;;
      litert-lm-python:*|mlx-lm:*|mlx-vlm:*|llama.cpp:*)
        echo "FAIL $rt $mid $task$identity round=$round exit=$rc" | tee -a "$OUT/FAILURES.txt"
        [ "$rc" = 1 ] || return ;;
      *) echo "FAIL $rt $mid $task backend=$backend ctx=$ctx round=$round" >> "$OUT/FAILURES.txt" ;;
    esac
    post_capture_gate
    return
  fi

  if ! ys_args; then
    echo "SKIPPED $rt $mid $task$identity reason=backend-option-is-litert-lm-only" | tee -a "$OUT/SKIPPED.txt"
    return
  fi
  if [ "$pair" = 1 ]; then
    run_beside_pair
    LAST_SLUG=""
    return
  fi
  log "CELL $rt / $mid / $task${backend:+ backend=$backend}${sampler:+ sampler=$sampler}${native_prompt:+ native-prompt=$native_prompt}${ctx:+ ctx=$ctx} ${build:+engine-build=$build }runs=$runs round=$round ($(date +%H:%M:%S))"
  if [ -n "${BENCH_LOOK_FD:-}" ]; then look_reading B || return; fi
  took=$SECONDS
  if run_capture; then
    LAST_SLUG="$slug"
  else
    echo "FAIL $rt $mid $task$identity${backend:+ backend=$backend}${sampler:+ sampler=$sampler}${native_prompt:+ native-prompt=$native_prompt}${ctx:+ ctx=$ctx} round=$round" >> "$OUT/FAILURES.txt"
  fi
  LAST_SECS=$(( SECONDS - took ))
  if [ -n "${BENCH_LOOK_FD:-}" ]; then look_reading E || return; fi
  post_capture_gate
  case "$(capture_kind)" in core-ai:native-benchmark-*) native_import ;; esac
}

skip_text(){ # <what helps>: the row asks for a text and its program does not know the option (not_run.py reads the reason)
  # A dry run leaves no line in SKIPPED.txt. bash dynamic scope: rt/mid/task/backend/beside/native_prompt are run_cell locals.
  local said="SKIPPED $rt $mid $task$identity${backend:+ backend=$backend}${beside:+ beside=$beside} native-prompt=$native_prompt reason=program-without-native-prompt ($1)"
  echo "$said" >&2
  [ "$DRY_RUN" = 1 ] || echo "$said" >> "$OUT/SKIPPED.txt"
}

captured(){
  local count=$round passes=$runs
  # The Python driver publishes the first pass and all later passes together.
  [ -z "${driver:-}" ] || [ "$rt" = litert-lm-python ] || passes=$((runs + 1))
  [ -z "${start:-}" ] || count=1
  # Resume-safe: a JSONL that already holds >= runs records (x rounds so far) is a finished cell for this round.
  [ "${FORCE:-0}" != "1" ] && [ -s "$OUT/${slug}.jsonl" ] \
    && [ "$(grep -c '"task"' "$OUT/${slug}.jsonl" 2>/dev/null || echo 0)" -ge $((passes * count)) ]
}

# A re-run repeats a reply that repeats itself: the capture is flagged and kept, never retried. Asked last, of the capture that
# stands. The tables keep the number with the reason beside it, in no order (scripts/stored_reply.py). rt/mid/task are run_cell's.
flag_loop(){ # <verdict>
  case "$1" in DEGENERATE*)
    echo "GATE_FAIL $rt $mid $task$identity${sampler:+ sampler=$sampler}${native_prompt:+ native-prompt=$native_prompt} verdict='$1' (the reply repeats itself — not retried, a re-run repeats it too)" \
      | tee -a "$OUT/FLAGGED.txt" ;;
  esac
}

post_capture_gate(){
  # Post-capture gate (scripts/cell_gate.py): a HOT or wide-spread capture is
  # quarantined (.jsonl.attempt1 — kept in raw, outside build_summary's
  # *.jsonl glob) and the cell re-runs ONCE after a real cooldown. SHORT is
  # never retried here — that is a failure, and failed runs stay. bash dynamic
  # scope: rt/mid/task/runs/slug (and ort_args / npu_args / extra) are run_cell locals.
  local gate gate2 basis=auto
  [ -z "$driver" ] || [ "$rt" = litert-lm-python ] || basis=warm
  if [ -f "$OUT/${slug}.jsonl" ] && [ "${GATE_RETRY:-1}" = "1" ]; then
    gate="$(python3 "$REPO/scripts/cell_gate.py" --basis "$basis" --runs "$runs" --jsonl "$OUT/${slug}.jsonl")" || true
    case "$gate" in HOT*|SPREAD*|DEAD*|COLLAPSE*)
      log "gate: $gate — quarantine + cooldown ${GATE_COOLDOWN:-180}s, re-run once"
      mv "$OUT/${slug}.jsonl" "$OUT/${slug}.jsonl.attempt1"
      sleep "${GATE_COOLDOWN:-180}"
      run_capture || echo "FAIL $rt $mid $task$identity${backend:+ backend=$backend}${sampler:+ sampler=$sampler}${native_prompt:+ native-prompt=$native_prompt} (gate retry)" >> "$OUT/FAILURES.txt"
      gate2="$(python3 "$REPO/scripts/cell_gate.py" --basis "$basis" --runs "$runs" --jsonl "$OUT/${slug}.jsonl" 2>/dev/null)" || true
      case "$gate2" in HOT*|SPREAD*|DEAD*|COLLAPSE*)
        echo "GATE_FAIL $rt $mid $task$identity${sampler:+ sampler=$sampler}${native_prompt:+ native-prompt=$native_prompt} first='$gate' retry='$gate2' (retry kept; ⚠ downstream)" \
          | tee -a "$OUT/FLAGGED.txt" ;;
      esac
      gate="$gate2" ;;
    esac
    flag_loop "$gate"
  fi
}

at_end(){ # every end of cmd_run, a stop from outside too
  trap '' HUP INT TERM      # a stop is sent again until everything has ended: it must not end lsof or rm here
  drop_weight_caches
  # a cache that is still open stays, and then the notes stay for the next runner
  [ -n "$(left_over_caches "$CACHES_SINCE")" ] || rm -f "$CACHES_SINCE" "$CACHES_SINCE.files"
  # the declaration outlives the runner otherwise (readers skip a dead pid, but the file stays)
  [ "$LEG_MARK_ON" = 1 ] && rm -f "${LEG_LOCK:-$HOME/code/coreai/_GPU_LOCK}.legs/sitting-$$.json"
  return 0
}

launch_row(){ # <round> <index of the row> <index of the row that is launched next, or empty>...
  # The weight cache of a LiteRT-LM row stays while the next LiteRT-LM launch is of the same row.
  local round="$1" idx="$2" next; shift 2
  run_cell "$round" "${cell_lines[$idx]}"
  [ -n "$CACHE_LINE" ] || return 0
  for next in "$@"; do
    case "${cell_lines[$next]% start=*}" in
      "$CACHE_LINE") return 0 ;;
      "litert-lm "*) break ;;
    esac
  done
  drop_weight_caches
}

cmd_run(){
  local -a coreai_failed=()
  local cells_file="${1:?usage: run <cells-file>}"
  case "${2:-}" in
    --dry-run) DRY_RUN=1 ;;
    "") ;;
    *) echo "unknown option: $2" >&2; exit 1 ;;
  esac
  python3 "$REPO/scripts/validate_cells.py" "$cells_file" || exit 1
  local -a cell_lines=() at=() in_round=() labels=() group_caches=()
  local turn_group=""
  local rounds="${ROUNDS:-1}" alternate="${ROUND_ALTERNATE:-1}" line p
  if [ "$DRY_RUN" = 1 ]; then
    local first=1
    while IFS= read -r line; do cell_lines+=("$line"); done < <(mac_cells "$cells_file")
    plan_launches
    for ((p = 0; p < ${#at[@]}; p++)); do
      run_cell "${in_round[$p]}" "${cell_lines[${at[$p]}]}" || return
    done
    return
  fi
  BENCH_UNIT="$(python3 "$REPO/scripts/which_unit.py")" || BENCH_UNIT=""
  export BENCH_UNIT
  if mac_cells "$cells_file" 2>/dev/null | awk '!($1 == "llama.cpp" && / drafter=/) {print $1}' | grep -vxE 'uzu|onnxruntime-genai|litert-lm-npu|litert-lm-python|mlx-lm|mlx-vlm' >/dev/null; then
    check_binary
  else
    echo "yardstick: not needed (every mac cell uses a Python driver)"
  fi
  guard
  comparison_write_target "$OUT" "$OUT/session_provenance.txt" "$OUT/SKIPPED.txt" \
    "$OUT/FAILURES.txt" "$OUT/FLAGGED.txt" "$OUT/host_load.log" "$OUT/list.cells" || return 2
  mkdir -p "$OUT"
  drop_left_over_caches
  CACHES_SINCE="$(weight_cache_folder)/edge-llm-bench-runner.$$"
  : > "$CACHES_SINCE"
  trap at_end EXIT
  trap 'exit 129' HUP; trap 'exit 130' INT; trap 'exit 143' TERM
  leg_setup
  local shown   # a published record names no folder of this computer
  shown="$(python3 "$REPO/scripts/list_copy.py" lay "$cells_file" "$OUT")" || shown="${cells_file##*/}"
  { sw_vers; date "+session start %F %T"; echo "cells: $shown"; } >> "$OUT/session_provenance.txt"

  export BENCH_BUSY_FROM="$(wc -c < "$OUT/session_provenance.txt")"
  while IFS= read -r line; do cell_lines+=("$line"); done \
    < <(mac_cells "$cells_file" 2> >(tee -a "$OUT/SKIPPED.txt" >&2))

  # A week sends one row at a time and has already checked the server.
  if [ -z "${BENCH_LLAMA_SERVER_READY:-}${BENCH_LLAMA_SERVER_ERROR:-}" ]; then
    for line in "${cell_lines[@]}"; do
      if [[ "$line" = "llama.cpp "* && "$line" = *" drafter="* ]]; then
        local problem
        if problem="$(python3 "$REPO/scripts/llama_server_mac.py" --prepare 2>&1)"; then
          export BENCH_LLAMA_SERVER_READY=1
        else
          export BENCH_LLAMA_SERVER_ERROR="${problem##*$'\n'}"
        fi
        [ -z "$problem" ] || echo "$problem"
        break
      fi
    done
  fi

  # ROUNDS=N (default 1): the whole cell list N times, one launch of `runs`
  # runs per cell per round, order reversed on even rounds (ROUND_ALTERNATE=1,
  # the default) so a slow drift hits every cell from both sides — a paired
  # A/B on the matrix
  # runner. Records accumulate in the cell's JSONL across rounds; the
  # per-launch gate is off in round mode (its quarantine would move a file
  # holding earlier rounds) and the spread is judged over the rounds afterwards.
  if [ "$rounds" -gt 1 ]; then
    log "ROUNDS=$rounds (ROUND_ALTERNATE=$alternate): post-capture gate off, spread judged across rounds"
    echo "rounds: $rounds alternate=$alternate runs-per-launch=$DEFAULT_RUNS gate=off" >> "$OUT/session_provenance.txt"
    GATE_RETRY=0
  fi
  local first=1 round n=${#cell_lines[@]} release_list=0
  for line in "${cell_lines[@]}"; do
    case " $line " in *" beside="*) release_list=1 ;; esac
  done
  drop_left_beside_caches
  [ -n "${BENCH_MAC_LOOK:-}" ] || beside_programs "$cells_file"
  plan_launches
  for ((p = 0; p < ${#at[@]}; p++)); do
    round="${in_round[$p]}"
    if [ "$rounds" -gt 1 ] && [ $((p % n)) -eq 0 ]; then
      log "ROUND $round/$rounds ($(date +%H:%M:%S), $(uptime | sed 's/.*load/load/'))"
      # Host-idleness audit trail (the ynnpack A/B logged the same): load and
      # the top CPU consumers at every round start, next to the records.
      { echo "== round $round $(date '+%F %T')"; uptime
        ps -Ao pcpu,pid,comm -r | head -5 | python3 "$REPO/scripts/program_names.py" ps --log "$OUT/other-programs.local.txt"
      } >> "$OUT/host_load.log"
    fi
    turn_group="${labels[${at[$p]}]:-}"
    launch_row "$round" "${at[$p]}" "${at[@]:$((p + 1))}"
    if [ -n "$turn_group" ] && { [ $((p + 1)) -eq ${#at[@]} ] || [ "${labels[${at[$((p + 1))]}]}" != "$turn_group" ]; }; then
      drop_weight_caches
      group_caches=()
    fi
  done

  log "campaign dir: $OUT"
  [ -f "$OUT/FAILURES.txt" ] && { echo "failures (failed-runs-stay — keep in the table):"; cat "$OUT/FAILURES.txt"; }
  [ -f "$OUT/SKIPPED.txt" ] && { echo "skipped:"; cat "$OUT/SKIPPED.txt"; }
  [ -f "$OUT/BESIDE.txt" ] && { echo "new releases beside the pinned ones:"; cat "$OUT/BESIDE.txt"; }
  exit 0
}

case "${1:-}" in
  run) shift; trap 'exit 130' INT; cmd_run "$@" ;;   # a Ctrl-C ends the run after its row, not the row alone
  *) sed -n '2,18p' "$0"; exit 1 ;;
esac

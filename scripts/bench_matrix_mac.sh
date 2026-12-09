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
# Binary resolution: $YS_BIN -> $DD_MAC/Build/Products/Release/yardstick
# (scripts/build_yardstick_mac.sh) -> error. The runner REFUSES the spm-lite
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
# .jsonl like LiteRT-LM's --litert-native-benchmark rows (import: docs/coreai-arm-v1.md).
# mlx-swift native-benchmark-* rows run yardstick --mlx-native-benchmark <P>x<D> --runs N
# (MLXRuntime.nativeBenchmark: forced counts, token ids, one model load, run 1 cold), the
# same line shape with runtime=mlx-swift, appended to the cell's .jsonl.
# --dry-run prints each yardstick row's resolved command and whether a Core AI bundle
# is staged, and writes nothing.
#
# executorch cells (docs/executorch-arm-v1.md): scripts/executorch_mac.py runs the
# ExecuTorch tag's own runner of the model's family on an own export staged under
# ET_MODEL_DIR (python: ET_PYTHON), run 1 cold and the rest warm (--warmup); backend=
# picks the runner build (.build/executorch-<tag>[-<backend>]/). A cell whose inputs
# are not staged is SKIPPED with its reason; the post-capture gate applies as for
# yardstick cells.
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
# Rows dispatched to their own drivers need no yardstick.
set -uo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
. "$REPO/scripts/lib/matrix_common.sh"

# Repo-local build dir: an out-of-repo default (~/bench-dd-mac) let a fresh
# clone silently run whatever stale yardstick another checkout had built —
# an unpinned harness under this clone's protocol (2026-08-26 rehearsal).
DD_MAC="${DD_MAC:-$REPO/.build/dd-mac}"
YS="${YS_BIN:-$DD_MAC/Build/Products/Release/yardstick}"
# Engine-pin witness: without this the CLI stamps nothing and rows read
# "pre-stamp" (found 2026-08-27 — the convention lived in the lockfile but
# no runner wired it). stamp_engine_pins.sh regenerates the file at build.
export BENCH_ENGINE_PINS_FILE="${BENCH_ENGINE_PINS_FILE:-$REPO/ios/BenchmarkApp/Vendored/engine-pins.json}"
DEFAULT_RUNS="${RUNS:-4}"
BASE_COOLDOWN="${BASE_COOLDOWN:-30}"
EXPLICIT_CAMPAIGN="${CAMPAIGN:-}"
CAMPAIGN="${CAMPAIGN:-$(date +%F)-mac-matrix}"
OUT="$REPO/results/raw/$CAMPAIGN"
UZU_PYTHON="${UZU_PYTHON:-python3}"
UZU_MODEL_DIR="${UZU_MODEL_DIR:-$REPO/models/uzu}"
ET_PYTHON="${ET_PYTHON:-python3}"
ORTGENAI_PYTHON="${ORTGENAI_PYTHON:-$HOME/.venvs/ortgenai-0.17.1/bin/python}"
OMLX_PYTHON="${OMLX_PYTHON:-$HOME/.venvs/omlx/bin/python}"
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

log(){ printf '\n=== %s ===\n' "$*"; }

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
    core-ai/gemma4-e4b-stock-ctx2048) echo stock_gemma4_e4b_ctx2048 ;;
    core-ai/qwen3-0.6b-stock-ctx2048) echo stock_qwen3_0_6b_ctx2048 ;;
    core-ai/qwen3-1.7b-stock-ctx2048) echo stock_qwen3_1_7b_ctx2048 ;;
    core-ai/qwen3-4b-stock-ctx2048)   echo stock_qwen3_4b_ctx2048 ;;
    *) echo "" ;;   # other ids: no preflight here; yardstick reports the miss itself
  esac
}

coreai_is_stock(){ # <model-id> -> 0 for the Core AI stock arm's ids (Apple's exports, folder stock_*)
  case "$(coreai_folder "$1")" in stock_*) return 0 ;; esac
  return 1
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

run_ys_cell(){
  # One capture attempt for the current loop cell (bash dynamic scope: rt/mid/
  # task_arg/runs/extra/slug are run_cell locals). Wrapped in gtimeout when
  # present (CELL_TIMEOUT, default 1800 s): a litert cell can hang at teardown
  # after its records are on disk (CLAUDE.md), and a hung launch must not stall
  # the session — the records already appended stand.
  local -a to=()
  command -v gtimeout >/dev/null && to=(gtimeout "${CELL_TIMEOUT:-1800}")
  ${to[@]+"${to[@]}"} "$YS" run --runtime "$rt" --model-id "$mid" --task "$task_arg" --runs "$runs" \
    ${extra[@]+"${extra[@]}"} --output "$OUT/${slug}.jsonl" 2>&1 | tail -4
}

dry_run_ys_cell(){
  # --dry-run for a row the yardstick (or a task driver) runs: its resolved command, read
  # only — no cooldown, no capture file, no SKIPPED.txt / session_provenance.txt line.
  # bash dynamic scope: rt/mid/task/runs/ctx/maxtok/backend/slug are run_cell locals. The
  # argument assembly mirrors the capture path in run_cell; keep the two in step.
  local extra=() task_arg="$task" dir
  if [ "$rt" = "core-ai" ]; then
    case "$task" in native-benchmark-*)
      if ! coreai_is_stock "$mid"; then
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
  fi
  if [ "$rt" = "cactus" ]; then
    printf 'DRY-RUN SKIPPED %s %s %s reason=no-mac-arm\n' "$rt" "$mid" "$task"
    return
  fi
  case "$task" in asr-rtf-*|vl-*|tts-rtf-*)
    printf 'DRY-RUN %s %s %s -> its task driver (scripts/{asr_rtf,vl_response,tts_rtf}_mac.py), no dry run of its own\n' "$rt" "$mid" "$task"
    return ;;
  esac
  [ -n "$ctx" ] && extra+=(--context-tokens "$ctx")
  [ -n "$maxtok" ] && extra+=(--max-tokens "$maxtok")
  if [ -n "$backend" ]; then
    if [ "$rt" = "litert-lm" ]; then
      extra+=(--litert-backend "$backend")
      [ "$ynnpack" = "1" ] && extra+=(--litert-ynnpack on)
    elif [ "$rt" != "core-ai" ] || [ "$backend" != "ane" ]; then
      printf 'DRY-RUN SKIPPED %s %s %s reason=backend-option-is-litert-lm-only\n' "$rt" "$mid" "$task"
      return
    fi
  fi
  [ -n "$outcap" ] && [ "$rt" = "litert-lm" ] && extra+=(--litert-output-cap "$outcap")
  case "$task" in native-benchmark-*)
    if [ "$rt" = "core-ai" ]; then
      extra+=(--coreai-native-benchmark "${task#native-benchmark-}")
    elif [ "$rt" = "mlx-swift" ]; then
      extra+=(--mlx-native-benchmark "${task#native-benchmark-}")
    else
      extra+=(--litert-native-benchmark "${task#native-benchmark-}")
    fi
    task_arg="short-chat" ;;
  esac
  local xs=""
  [ ${#extra[@]} -gt 0 ] && xs=" ${extra[*]}"   # bash 3.2 + set -u: an empty "${extra[@]}" is unbound
  printf 'DRY-RUN %s run --runtime %s --model-id %s --task %s --runs %s%s --output %s\n' \
    "$YS" "$rt" "$mid" "$task_arg" "$runs" "$xs" "$OUT/${slug}.jsonl"
}

run_et_cell(){
  # One capture attempt of the current executorch cell (bash dynamic scope: et_args/slug
  # are run_cell locals): one runner process per run, records appended to the cell's JSONL.
  # Exit 75 = the cell's inputs or runner are not staged (nothing ran).
  "$ET_PYTHON" "$REPO/scripts/executorch_mac.py" "${et_args[@]}" --pause "${ET_PAUSE:-30}" \
    --timeout "${CELL_TIMEOUT:-1800}" --output "$OUT/${slug}.jsonl" --campaign-dir "$OUT"
}

run_ort_cell(){
  # One capture attempt of an onnxruntime-genai cell: ort_args is a run_cell local.
  # The driver bounds each run itself (--timeout: the load with run 1, then each later
  # run); its exit is 1 when a run failed (crash, missing metric, text check, telemetry
  # or GPU witness) or was not attempted (the engine process ended before it).
  "$ORTGENAI_PYTHON" "$REPO/scripts/ortgenai_mac.py" "${ort_args[@]}" \
    --output "$OUT/${slug}.jsonl" --campaign-dir "$OUT"
}

run_capture(){
  case "$rt" in
    omlx) "$OMLX_PYTHON" "$REPO/scripts/omlx_mac.py" "${omlx_args[@]}" --output "$OUT/${slug}.jsonl" ;;
    onnxruntime-genai) run_ort_cell ;;
    *) run_ys_cell ;;
  esac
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
  # python argv[0] runs. Unanchored, a name anywhere in an argv matched: on
  # 2026-10-08 the guard refused an idle Mac because two coding-agent CLI sessions'
  # argv (their prompt text) named coreai-models/.venv/bin/python.
  local py='^[^ ]*[Pp]ython[0-9.]*( [^ ]+)* '
  if running '^[^ ]*coreai-models/\.venv/bin/python|^[^ ]*release/llm-benchmark( |$)|^[^ ]*coreai-build compile' \
     || running "$py"'(-m coreai\.llm\.export|[^ ]*export_simple_template\.py|[^ ]*scratchpad/export_[A-Za-z0-9_]*\.py|[^ ]*scripts/(convert|verify_lock)\.py)'; then
    echo "refusing to start: heavy pipeline running (unified-memory contention)" >&2; exit 1
  fi
  # ExecuTorch exports (export_llm, export_gemma4.py; scripts/executorch/) load the same
  # unified memory for minutes
  if running "$py"'(-m executorch\.extension\.llm\.export|[^ ]*export_gemma4\.py|[^ ]*scripts/executorch/(export_|run_gemma4_export))'; then
    echo "refusing to start: ExecuTorch export running (unified-memory contention)" >&2; exit 1
  fi
}

running(){ # <ERE> -> 0 when a live process's command line (argv joined by spaces) matches it
  # grep -c reads every line: under `set -o pipefail`, `grep -q` closing early made ps exit 141 (SIGPIPE)
  # and the pipeline false, so a heavy job was missed (2026-10-08 06:21, a Core AI export at 518 %)
  [ "$(ps -Awwo command= | grep -Ec "$1")" -gt 0 ]
}

uses_yardstick(){ # runtime model task, following the dispatch in run_cell
  case "$1" in omlx|uzu|executorch|onnxruntime-genai|cactus) return 1 ;; esac
  case "$3" in
    asr-rtf-*|vl-*|tts-rtf-*) return 1 ;;
    native-benchmark-*) if [ "$1" = core-ai ]; then coreai_is_stock "$2"; return; fi ;;
  esac
  return 0
}

check_binary(){
  local ver flavor tag_count
  # Resolve even a relative symlink before version: run_ys_cell uses this same path.
  YS="$(python3 -c 'import os, sys; print(os.path.realpath(sys.argv[1]))' "$YS")" || exit 1
  [ -x "$YS" ] || { echo "no yardstick at $YS — run scripts/build_yardstick_mac.sh" >&2; exit 1; }
  if ! ver="$("$YS" version </dev/null)"; then
    echo "refusing $YS: version failed" >&2; exit 1
  fi
  flavor="$(sed -En 's/^yardstick flavor=([a-z-]+)( .*)?$/\1/p' <<<"$ver")"
  tag_count="$(grep -c '^engine-build=' <<<"$ver")"
  binary_tag="$(sed -n 's/^engine-build=//p' <<<"$ver")"
  if [[ -z "$flavor" || "$flavor" == *$'\n'* || "$tag_count" -gt 1 ]] ||
     { [[ "$tag_count" -eq 1 ]] && ! [[ "$binary_tag" =~ ^[a-zA-Z0-9][a-zA-Z0-9._-]*$ ]]; }; then
    echo "refusing $YS: invalid yardstick version or engine-build declaration" >&2; exit 1
  elif [ "$flavor" = "spm-lite" ] && [ "${YS_ALLOW_SPM:-0}" != "1" ]; then
    echo "refusing spm-lite yardstick ($YS): llama-cpp/coreml/executorch/anemll are" >&2
    echo "compiled out of the SwiftPM build. Use scripts/build_yardstick_mac.sh" >&2
    echo "(or YS_ALLOW_SPM=1 if every mac cell is mlx/litert/apple-fm)." >&2
    exit 1
  fi
  echo "yardstick: $YS ${ver:+($ver)}"
}

run_cell(){
  # One cell (one line of the cells file) in round $1. bash dynamic scope:
  # `first` and OUT/YS come from cmd_run; rt/mid/task/task_arg/runs/extra/slug
  # are read by run_ys_cell.
  local round="$1" line="$2"
  local rt mid task rest
  read -r rt mid task rest <<<"$line"
  read -r -a opts <<<"${rest:-}"
  local runs cool ctx maxtok backend ynnpack outcap slug
  runs="$(cell_opt runs "$DEFAULT_RUNS" ${opts[@]+"${opts[@]}"})"
  cool="$(cell_opt cooldown "$BASE_COOLDOWN" ${opts[@]+"${opts[@]}"})"
  ctx="$(cell_opt context-tokens "" ${opts[@]+"${opts[@]}"})"
  maxtok="$(cell_opt max-tokens "" ${opts[@]+"${opts[@]}"})"
  backend="$(cell_opt backend "" ${opts[@]+"${opts[@]}"})"
  ynnpack="$(cell_opt ynnpack "" ${opts[@]+"${opts[@]}"})"
  outcap="$(cell_opt output-cap "" ${opts[@]+"${opts[@]}"})"
  # Capture file = cell identity. backend= and context-tokens= are part of it
  # (2026-09-18): the long-context column runs one (arm, model, task) at several
  # KV allocations, and the litert cpu/gpu arms never pool — without the suffix
  # the second such cell appended into the first one's file and was then
  # "already captured".
  slug="$(echo "${rt}_${mid}_${task}" | tr '/.' '__')"
  [ -n "$backend" ] && slug="${slug}_${backend}"
  [ "$ynnpack" = "1" ] && slug="${slug}_ynnpack"
  [ -n "$ctx" ] && slug="${slug}_ctx${ctx}"
  local row_tag
  row_tag="$(cell_opt engine-build "" ${opts[@]+"${opts[@]}"})"
  [ -n "$row_tag" ] && slug="${slug}_${row_tag}"

  if [ "$rt" = omlx ]; then
    local -a omlx_args=(--model-id "$mid" --engine-build "$row_tag" --model-dir "$OMLX_MODEL_DIR" --task "$task" --runs "$runs")
    [ -n "$ctx" ] && omlx_args+=(--context-tokens "$ctx")
    if [ "$DRY_RUN" = 1 ]; then
      printf 'DRY-RUN %q ' "$OMLX_PYTHON"
      printf '%q ' "$REPO/scripts/omlx_mac.py" "${omlx_args[@]}"
      printf '%q %q\n' --output "$OUT/${slug}.jsonl"
      return
    fi
  fi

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
    local et_file et_recipe
    local -a et_args=()
    et_file="$(cell_opt file "" ${opts[@]+"${opts[@]}"})"
    et_recipe="$(cell_opt recipe "" ${opts[@]+"${opts[@]}"})"
    # file and recipe are capture identity, as for uzu
    slug="${slug}_$(printf '%s' "$et_file|$et_recipe" | shasum -a 256 | cut -c1-12)"
    et_args=(--model-id "$mid" --file "$et_file" --recipe "$et_recipe" --backend "$backend" \
      --task "$task" --runs "$runs")
    [ -n "$ctx" ] && et_args+=(--context-tokens "$ctx")
    if [ "$DRY_RUN" = 1 ]; then
      "$ET_PYTHON" "$REPO/scripts/executorch_mac.py" "${et_args[@]}" --output "$OUT/${slug}.jsonl" --dry-run \
        || echo "DRY-RUN executorch $mid $task: not runnable as staged (above)"
      return 0
    fi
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
  if [ "$DRY_RUN" = 1 ]; then
    dry_run_ys_cell
    return
  fi

  [ "$first" = 1 ] && first=0 || { log "cooldown ${cool}s"; sleep "$cool"; }

  if [ "$rt" = "core-ai" ]; then
    case "$task" in
      native-benchmark-*)
        if ! coreai_is_stock "$mid"; then
          # Engine-native synthetic benchmark of an own export = Apple's external
          # llm-benchmark binary (own timing, no --context-tokens; the caveat travels
          # in the wrapper's provenance note).
          "$REPO/scripts/coreai_mac_wrapper.sh" "$mid" "$task" "$runs" "$OUT" \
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

  # Resume-safe: a JSONL that already holds >= runs records (x rounds so far)
  # is a finished cell for this round.
  if [ "${FORCE:-0}" != "1" ] && [ -f "$OUT/${slug}.jsonl" ] \
     && [ "$(grep -c '"task"' "$OUT/${slug}.jsonl" 2>/dev/null || echo 0)" -ge $((runs * round)) ]; then
    log "SKIP $slug round $round (already captured; FORCE=1 to redo)"
    return
  fi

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
    "$UZU_PYTHON" "$REPO/scripts/uzu_mac.py" "${uzu_args[@]}" --recipe "$recipe" \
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
      case "$gate" in DEGENERATE*)
        echo "GATE_FAIL $rt $mid $task verdict='$gate' (output is a repetition loop — not retried; the rate is not a measurement)" \
          | tee -a "$OUT/FLAGGED.txt" ;;
      esac
      case "$gate" in HOT*|SPREAD*|DEAD*|COLLAPSE*)
        log "gate: $gate — quarantine + cooldown ${GATE_COOLDOWN:-180}s, re-run once"
        mv "$OUT/${slug}.jsonl" "$OUT/${slug}.jsonl.attempt1"
        sleep "${GATE_COOLDOWN:-180}"
        run_et_cell || echo "FAIL $rt $mid $task (gate retry)" >> "$OUT/FAILURES.txt"
        gate2="$(python3 "$REPO/scripts/cell_gate.py" --runs "$runs" --jsonl "$OUT/${slug}.jsonl" 2>/dev/null)" || true
        case "$gate2" in HOT*|SPREAD*|DEAD*|COLLAPSE*)
          echo "GATE_FAIL $rt $mid $task first='$gate' retry='$gate2' (retry kept; ⚠ downstream)" \
            | tee -a "$OUT/FLAGGED.txt" ;;
        esac ;;
      esac
    fi
    return
  fi
  case "$task" in asr-rtf-*)
    log "CELL $rt / $mid / $task backend=$backend runs=$runs round=$round ($(date +%H:%M:%S))"
    python3 "$REPO/scripts/asr_rtf_mac.py" --model-id "$mid" --task "$task" --backend "$backend" \
      --file "$(cell_opt file "" ${opts[@]+"${opts[@]}"})" --runs "$runs" \
      --output "$OUT/${slug}.jsonl" --campaign-dir "$OUT" \
      || echo "FAIL $rt $mid $task backend=$backend round=$round" >> "$OUT/FAILURES.txt"
    return ;;
  esac
  # vl-* cells (docs/vl-response-v1.md): LiteRT-LM's own CLI with an image in the
  # prompt, through scripts/vl_response_mac.py — same campaign dir, same record shape.
  case "$task" in vl-*)
    log "CELL $rt / $mid / $task backend=$backend runs=$runs round=$round ($(date +%H:%M:%S))"
    python3 "$REPO/scripts/vl_response_mac.py" --model-id "$mid" --task "$task" --backend "$backend" \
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
    python3 "$REPO/scripts/tts_rtf_mac.py" --model-id "$mid" --task "$task" \
      --file "$(cell_opt file "" ${opts[@]+"${opts[@]}"})" --runs "$runs" \
      --output "$OUT/${slug}.jsonl" --campaign-dir "$OUT" \
      || echo "FAIL $rt $mid $task round=$round" >> "$OUT/FAILURES.txt"
    return ;;
  esac

  if [ "$rt" = "onnxruntime-genai" ] || [ "$rt" = omlx ]; then
    log "CELL $rt / $mid / $task backend=$backend ctx=$ctx runs=$runs round=$round ($(date +%H:%M:%S)) (one engine process: run 1 cold, runs 2..$runs warm)"
    if ! run_capture; then
      echo "FAIL $rt $mid $task backend=$backend ctx=$ctx round=$round" >> "$OUT/FAILURES.txt"
    fi
    post_capture_gate
    return
  fi

  local extra=() task_arg="$task"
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
    elif [ "$rt" = "core-ai" ] && [ "$backend" = "ane" ]; then
      :   # the Core AI stock arm: arm identity only (core-ai-ane); the engine picks the Neural Engine
    else
      echo "SKIPPED $rt $mid $task reason=backend-option-is-litert-lm-only" | tee -a "$OUT/SKIPPED.txt"
      return
    fi
  fi
  # output-cap= on a mac litert-lm row (engine | drain), with or without backend= (a GPU row names none)
  [ -n "$outcap" ] && [ "$rt" = "litert-lm" ] && extra+=(--litert-output-cap "$outcap")
  case "$task" in native-benchmark-*)
    # The native benchmark runs INSTEAD of a task (yardstick resolves --task
    # before the native branch, so it must still name a real task id): LiteRT-LM's
    # benchmark(), MLXRuntime.nativeBenchmark, LlamaCppRuntime.nativeBenchmark, or for
    # the Core AI stock arm Apple's llm-benchmark measurement.
    if [ "$rt" = "core-ai" ]; then
      extra+=(--coreai-native-benchmark "${task#native-benchmark-}")
    elif [ "$rt" = "mlx-swift" ]; then
      extra+=(--mlx-native-benchmark "${task#native-benchmark-}")
    elif [ "$rt" = "llama.cpp" ]; then
      extra+=(--llama-native-benchmark "${task#native-benchmark-}")
    else
      extra+=(--litert-native-benchmark "${task#native-benchmark-}")
    fi
    task_arg="short-chat" ;;
  esac

  log "CELL $rt / $mid / $task${backend:+ backend=$backend}${ctx:+ ctx=$ctx} runs=$runs round=$round ($(date +%H:%M:%S))"
  if ! run_capture; then
    echo "FAIL $rt $mid $task${backend:+ backend=$backend}${ctx:+ ctx=$ctx} round=$round" >> "$OUT/FAILURES.txt"
  fi
  post_capture_gate
}

post_capture_gate(){
  # Post-capture gate (scripts/cell_gate.py): a HOT or wide-spread capture is
  # quarantined (.jsonl.attempt1 — kept in raw, outside build_summary's
  # *.jsonl glob) and the cell re-runs ONCE after a real cooldown. SHORT is
  # never retried here — that is a failure, and failed runs stay. bash dynamic
  # scope: rt/mid/task/runs/slug (and ort_args / extra) are run_cell locals.
  local gate gate2
  if [ -f "$OUT/${slug}.jsonl" ] && [ "${GATE_RETRY:-1}" = "1" ]; then
    gate="$(python3 "$REPO/scripts/cell_gate.py" --runs "$runs" --jsonl "$OUT/${slug}.jsonl")" || true
    case "$gate" in DEGENERATE*)
      # A repetition loop reproduces on re-run: flag it, keep the capture,
      # never read its rate as a speed (cell_gate.py; the 2026-09-08 finding).
      echo "GATE_FAIL $rt $mid $task verdict='$gate' (output is a repetition loop — not retried; the rate is not a measurement)" \
        | tee -a "$OUT/FLAGGED.txt" ;;
    esac
    case "$gate" in HOT*|SPREAD*|DEAD*|COLLAPSE*)
      log "gate: $gate — quarantine + cooldown ${GATE_COOLDOWN:-180}s, re-run once"
      mv "$OUT/${slug}.jsonl" "$OUT/${slug}.jsonl.attempt1"
      sleep "${GATE_COOLDOWN:-180}"
      run_capture || echo "FAIL $rt $mid $task (gate retry)" >> "$OUT/FAILURES.txt"
      gate2="$(python3 "$REPO/scripts/cell_gate.py" --runs "$runs" --jsonl "$OUT/${slug}.jsonl" 2>/dev/null)" || true
      case "$gate2" in HOT*|SPREAD*|DEAD*|COLLAPSE*)
        echo "GATE_FAIL $rt $mid $task first='$gate' retry='$gate2' (retry kept; ⚠ downstream)" \
          | tee -a "$OUT/FLAGGED.txt" ;;
      esac ;;
    esac
  fi
}

cmd_run(){
  local cells_file="${1:?usage: run <cells-file>}"
  case "${2:-}" in
    --dry-run) DRY_RUN=1 ;;
    "") ;;
    *) echo "unknown option: $2" >&2; exit 1 ;;
  esac
  python3 "$REPO/scripts/validate_cells.py" "$cells_file" || exit 1
  local binary_tag="" omlx_tag="" checked=0 rt mid task rest requested
  local -a options
  while read -r rt mid task rest; do
    read -r -a options <<<"$rest"
    requested="$(cell_opt engine-build "" ${options[@]+"${options[@]}"})"
    if [ "$rt" = omlx ]; then
      if [[ ! -x "$OMLX_PYTHON" || ! -d "${OMLX_MODEL_DIR:-}" ]]; then
        echo "refusing oMLX: set OMLX_PYTHON and OMLX_MODEL_DIR to the registered environment and model" >&2
        return 1
      fi
      if [[ -n "$omlx_tag" && "$omlx_tag" != "$requested" ]]; then
        echo "refusing mixed oMLX builds in one campaign" >&2; return 1
      fi
      omlx_tag="$requested"
      "$OMLX_PYTHON" "$REPO/scripts/omlx_mac.py" --check --engine-build "$omlx_tag" \
        --model-dir "$OMLX_MODEL_DIR" --model-id "$mid" --task "$task" </dev/null || return 1
      continue
    fi
    uses_yardstick "$rt" "$mid" "$task" || continue
    # Untagged plans still work before a yardstick has been built.
    if [[ "$DRY_RUN" = 1 && ! -x "$YS" && -z "$requested" ]]; then continue; fi
    if [ "$checked" = 0 ]; then check_binary; checked=1; fi
    if [[ "$requested" != "$binary_tag" ]]; then
      echo "refusing $rt $mid $task: row requests ${requested:-pinned}, $YS declares ${binary_tag:-pinned}" >&2
      exit 1
    fi
  done < <(cells_for mac "$cells_file" 2>/dev/null)
  if [ "$DRY_RUN" = 1 ]; then
    local first=1 dry_line
    while IFS= read -r dry_line; do run_cell 1 "$dry_line" || return; done < <(cells_for mac "$cells_file")
    return
  fi
  local campaign_dir="$OUT"
  local -a pin_args=()
  if [[ -n "$binary_tag" ]]; then pin_args+=(--side-pins "$binary_tag" --yardstick "$YS"); fi
  if [[ -n "$omlx_tag" ]]; then pin_args+=(--omlx-pins "$omlx_tag"); fi
  if [[ -n "$binary_tag$omlx_tag" ]]; then
    case "$EXPLICIT_CAMPAIGN" in ""|.|..|*/*)
      echo "refusing Mac side capture: specify a fresh campaign name" >&2; return 1 ;;
    esac
  fi
  guard
  OUT="$(python3 "$REPO/scripts/mac_side_build.py" "$campaign_dir" "$binary_tag" "$YS" "$omlx_tag")" || exit 1
  { sw_vers; date "+session start %F %T"; echo "cells: $cells_file"; } >> "$OUT/session_provenance.txt"

  local -a cell_lines=()
  local line
  while IFS= read -r line; do cell_lines+=("$line"); done \
    < <(cells_for mac "$cells_file" 2> >(tee -a "$OUT/SKIPPED.txt" >&2))

  # ROUNDS=N (default 1): the whole cell list N times, one launch of `runs`
  # runs per cell per round, order reversed on even rounds (ROUND_ALTERNATE=1,
  # the default) so a slow drift hits every cell from both sides — the paired
  # A/B shape of litertlm-convert/ynnpack_work/bench_ab.py, on the matrix
  # runner. Records accumulate in the cell's JSONL across rounds; the
  # per-launch gate is off in round mode (its quarantine would move a file
  # holding earlier rounds) and the spread is judged over the rounds afterwards.
  local rounds="${ROUNDS:-1}" alternate="${ROUND_ALTERNATE:-1}"
  if [ "$rounds" -gt 1 ]; then
    log "ROUNDS=$rounds (ROUND_ALTERNATE=$alternate): post-capture gate off, spread judged across rounds"
    echo "rounds: $rounds alternate=$alternate runs-per-launch=$DEFAULT_RUNS gate=off" >> "$OUT/session_provenance.txt"
    GATE_RETRY=0
  fi
  local first=1 round k idx n=${#cell_lines[@]}
  for round in $(seq 1 "$rounds"); do
    if [ "$rounds" -gt 1 ]; then
      log "ROUND $round/$rounds ($(date +%H:%M:%S), $(uptime | sed 's/.*load/load/'))"
      # Host-idleness audit trail (the ynnpack A/B logged the same): load and
      # the top CPU consumers at every round start, next to the records.
      { echo "== round $round $(date '+%F %T')"; uptime; ps -Ao pcpu,pid,comm -r | head -5; } >> "$OUT/host_load.log"
    fi
    for ((k = 0; k < n; k++)); do
      if [ "$rounds" -gt 1 ] && [ "$alternate" = 1 ] && [ $((round % 2)) -eq 0 ]; then
        idx=$((n - 1 - k))
      else
        idx=$k
      fi
      run_cell "$round" "${cell_lines[$idx]}"
    done
  done

  if [[ -n "$binary_tag$omlx_tag" ]]; then
    if [[ -n "$omlx_tag" && -f "$OUT/FAILURES.txt" ]] && grep '^FAIL omlx ' "$OUT/FAILURES.txt" >/dev/null; then
      echo "refusing to promote campaign after an oMLX capture failed" >&2; exit 1
    fi
    python3 "$REPO/scripts/session_check.py" "${pin_args[@]}" "$OUT" || exit 1
    # Only complete, verified captures become visible to build_summary's raw globs.
    python3 -c 'import os, sys; os.rename(sys.argv[1], sys.argv[2])' "$OUT" "$campaign_dir" || exit 1
    OUT="$campaign_dir"
  fi
  log "campaign dir: $OUT"
  [ -f "$OUT/FAILURES.txt" ] && { echo "failures (failed-runs-stay — keep in the table):"; cat "$OUT/FAILURES.txt"; }
  [ -f "$OUT/SKIPPED.txt" ] && { echo "skipped:"; cat "$OUT/SKIPPED.txt"; }
  exit 0
}

case "${1:-}" in
  run) shift; cmd_run "$@" ;;
  *) sed -n '2,18p' "$0"; exit 1 ;;
esac

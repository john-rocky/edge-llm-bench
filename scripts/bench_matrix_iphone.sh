#!/usr/bin/env bash
# Generic iPhone matrix runner — drives BenchmarkApp headlessly over an arbitrary
# cells file (matrices/README.md grammar), one `devicectl process launch` per cell.
#
# Supersedes scripts/bench_warm_matrix_iphone.sh for new campaigns (that script
# stays frozen as provenance for its published captures). Differences:
#   - platform column + task column + per-cell overrides (runs / context-tokens /
#     max-tokens / cooldown / cool-wait) come from the cells file, not env
#   - anchor=1 cells run first (the session is admitted by them)
#   - exclude=/manual= cells are skipped with the reason logged to SKIPPED.txt
#   - optional catalog preflight: CATALOG_JSON=<yardstick list --json output>
#
#   BENCH_UDID=<udid> scripts/bench_matrix_iphone.sh run matrices/apple-warm-matrix.cells
#   scripts/bench_matrix_iphone.sh pull      # recover an aborted session
#   scripts/bench_matrix_iphone.sh report
#
# Physics carried over verbatim from the warm-matrix driver (hard-won):
#   - gtimeout --kill-after=30: LiteRT-LM can hang at teardown
#     (callback_thread_pool DEADLINE_EXCEEDED) and never exit; completed runs
#     are already persisted on-device, so killing the console is lossless.
#   - </dev/null: devicectl --console forwards stdin, which would otherwise
#     swallow the rest of the cell list feeding the while-read loop.
#   - capture gate (scripts/cell_gate.py): every run must start nominal AND the
#     warm spread must stay under 5% (spread-rule). A flagged capture is moved
#     to device-jsonl-flagged/ (kept for audit, out of build_summary's glob),
#     the cell cools THERMAL_COOLDOWN and re-runs once; a flagged retry stands
#     with a FLAGGED.txt note.
#   - BENCH_GATE_DEADLINE=<epoch s> (the dashboard job's release_by less 2 min,
#     scripts/dashboard_job.py): a payload cell's re-run starts only when it and
#     the cells still to run end by then — its cooldown, its runs again at the
#     length of its first capture, each later cell's cooldown and runs at the
#     longest seconds per run of a cell this session, the pause a serious capture
#     owes the next cell, and SERIOUS_COOLDOWN more after a HOT capture (its
#     re-run may turn serious). This runner re-runs a cell right after it, so a
#     re-run pushes every later cell back (2026-11-07: eight re-runs, an hour,
#     held the phone to 08:06:21). A later one is deferred: the flagged capture is
#     quarantined all the same, GATE_DEFERRED.txt names the cell, its verdict and
#     its row, and a later sitting takes the cell (docs/dashboard-recurring-job-
#     v1.md §11). An anchor row's re-run is never deferred.
#
# No step of this runner waits for the host's measurement window (scripts/phone_host_gate.py): the phone is held while it
# runs, and all of them are light (LIGHT_CPU_S; a pull copies far less than MIN_TRANSFER, or it is marked as a transfer and
# waits). Their CPU seconds are in the log. What is heavy, the summary and the pages built from it, comes after the phone is
# given back (dashboard_job.py).
#
# Native llama.cpp, mlx-swift and litert-lm tasks write one device record per call.
# Pull after each launch (even on a teardown abort) and once before reporting.
# import_iphone_native.py fills individual missing runs from the console when their
# provenance is available. Core AI's legacy flag still uses the same-model task template.
#
#   DRY_RUN=1 scripts/bench_matrix_iphone.sh run <cells>   # print every launch; no device call
#     (the loop below runs with xcrun / gtimeout / sleep replaced by printers and the campaign
#     directory in a temp dir: nothing under results/, no wait). The clock is a virtual one
#     (DRY_RUN_START, epoch s, default now) that each cooldown moves. DRY_RUN_PLAN=<file> replays
#     a run on it: one line per cell, tab-separated, "<runtime> <model-id> <task>", the first
#     capture's seconds and verdict, then the re-run's seconds and verdict (a cell not in the file:
#     60 s, OK); scripts/dashboard_job_selftest.py replays 2026-11-07's part a this way.
set -euo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
. "$REPO/scripts/lib/matrix_common.sh"

# BenchmarkRunner records keep the whole retained reply (up to its 4,000 characters) in outputSample (the app's BENCH_FULL_OUTPUT_SAMPLE, handed through
# devicectl's DEVICECTL_CHILD_ prefix), as on the Mac: the text screen reads the whole reply, as the Android
# phones' check does, not its first 200 characters (2026-12-20, LFM3). The run itself is the same.
export DEVICECTL_CHILD_BENCH_FULL_OUTPUT_SAMPLE="${DEVICECTL_CHILD_BENCH_FULL_OUTPUT_SAMPLE:-1}"
DEV="${BENCH_UDID:-${DEV:-}}"  # devicectl id, iPhone 18 Pro (the bench iPhone from
                                                                       # 2026-09-25; the 17 Pro <device-id> only when phones run short)
APP="${APP:-com.example.CoreMLLLMChat}"              # borrowed App ID (memory entitlements)
DEFAULT_RUNS="${RUNS:-4}"
BASE_COOLDOWN="${BASE_COOLDOWN:-100}"                # s between cells (fairness cold-warm-split)
THERMAL_COOLDOWN="${THERMAL_COOLDOWN:-240}"          # s before the one thermal re-run
# `fair` is this phone's charging label (the anchor rule handles it); `serious` /
# `critical` is a real escalation. Since 2026-09-09: pause, capped —
# a capture that saw serious/critical waits SERIOUS_COOLDOWN before its retry
# and again before the next cell, instead of the 240 s, and the run goes on.
SERIOUS_COOLDOWN="${SERIOUS_COOLDOWN:-600}"
SILENT_S="${BENCH_SILENT_S:-120}"                    # a launch that has not begun its work so long after its first line is ended
CELL_TIMEOUT="${CELL_TIMEOUT:-3600}"                 # litert teardown stalls: keep 3600 for litert cells
GATE_DEADLINE="${BENCH_GATE_DEADLINE:-}"             # epoch s; empty = none (the header's BENCH_GATE_DEADLINE)
GATE_DEADLINE="${GATE_DEADLINE%%.*}"                 # whole seconds: a float (run_campaign.py takes one) leaves no -gt to fail
CAMPAIGN="${CAMPAIGN:-$(date +%F)-iphone-matrix}"
OUT="$REPO/results/raw/$CAMPAIGN"
DRY_PLAN="${DRY_RUN_PLAN:-}"
if [ "${DRY_RUN:-0}" = 1 ]; then
  # Every device call of this script goes through xcrun (gtimeout only wraps it): print it to
  # the terminal (fd 3) instead; `device info details` answers the two lines the provenance
  # grep expects. The campaign directory is a temp dir and cooldowns do not wait: they move
  # the virtual clock (DRY_NOW), as a replayed launch does (run_cell).
  exec 3>&1
  OUT="$(mktemp -d)/$CAMPAIGN"
  printf 'DRY-RUN campaign dir (temp): %s\n' "$OUT" >&3
  xcrun(){
    printf 'DRY-RUN xcrun %s\n' "$*" >&3
    case "$*" in *"device info details"*) printf 'OS Version: (dry run)\nOS Build Update: (dry run)\n' ;; esac
  }
  gtimeout(){ while [ $# -gt 0 ] && [ "${1#--}" != "$1" ]; do shift; done; shift; "$@"; }
  DRY_NOW="${DRY_RUN_START:-$(date +%s)}"
  sleep(){ DRY_NOW=$((DRY_NOW + ${1%.*})); }
fi

log(){ printf '\n=== %s ===\n' "$*"; }

now_s(){ # the clock in epoch seconds (a dry run's virtual one)
  if [ "${DRY_RUN:-0}" = 1 ]; then echo "$DRY_NOW"; else date +%s; fi
}

hms(){ # <epoch s> -> HH:MM:SS local (date -r and date -d differ between macOS and Linux)
  python3 -c 'import sys, time; print(time.strftime("%H:%M:%S", time.localtime(int(sys.argv[1]))))' "$1"
}

clock_hms(){ # the clock as HH:MM:SS (a CELL line's time)
  if [ "${DRY_RUN:-0}" = 1 ]; then hms "$DRY_NOW"; else date +%H:%M:%S; fi
}

dry_plan(){ # "<runtime> <model-id> <task>" <field: 2 first seconds, 3 first verdict, 4 re-run seconds, 5 re-run verdict>
  local v=""
  [ -n "$DRY_PLAN" ] && v="$(awk -F'\t' -v k="$1" -v f="$2" '$1 == k { print $f; exit }' "$DRY_PLAN")"
  if [ -z "$v" ]; then case "$2" in 2|4) v=60 ;; *) v=OK ;; esac; fi
  echo "$v"
}

STAMP(){ echo "$OUT/.campaign_start"; }
light(){ # <step> <command...>: a step beside the host's own measurements, its CPU seconds in the log
  if [ "${DRY_RUN:-0}" != 1 ] && [ -n "${BENCH_PHONE_WAIT_TOOL:-}" ]; then
    python3 "$REPO/scripts/phone_host_gate.py" light "$@"
  else
    "${@:2}"
  fi
}

pull_new(){ # records (*.json) + endurance turn sidecars (*.turns.ndjson, next to their record)
  local tmp; tmp="$(mktemp -d)"
  if [ "${DRY_RUN:-0}" != 1 ] && [ -n "${BENCH_PHONE_WAIT_TOOL:-}" ]; then
    python3 "$REPO/scripts/phone_host_gate.py" iphone-pull "$DEV" "$APP" "$tmp" ${PULL_MEMORY:+"$PULL_MEMORY"} || true
  else
    xcrun devicectl device copy from --device "$DEV" --domain-type appDataContainer \
      --domain-identifier "$APP" --source Documents/results --destination "$tmp" >/dev/null 2>&1
  fi
  mkdir -p "$OUT/device-jsonl"
  local n=0 f base
  while IFS= read -r -d '' f; do
    base="$(basename "$f")"
    # A quarantined capture is still on the device: once moved to
    # device-jsonl-flagged/ it must not be pulled back into the session
    # (observed 2026-09-04: the HOT retry re-pulled the flagged trio).
    [ -e "$OUT/device-jsonl/$base" ] || [ -e "$OUT/device-jsonl-flagged/$base" ] \
      || {
        cp "$f" "$OUT/device-jsonl/$base"
        n=$((n+1))
        # A later start can leave records even when an earlier one left none.
        if [ -n "${comparison_start:-}" ]; then
          printf '%s\t%s\n' "$comparison_start" "$base" >> "$OUT/compare-starts.tsv"
        fi
      }
  done < <(find "$tmp" \( -name "*.json" -o -name "*.ndjson" \) -newer "$(STAMP)" -print0 2>/dev/null)
  rm -rf "$tmp"
  # what the app does not write of the conditions a comparison needs; session_check.py says in a note which cell has records that lack one, and what they lack
  [ "${DRY_RUN:-0}" = 1 ] || python3 "$REPO/scripts/record_conditions.py" folder "$OUT/device-jsonl" >&2 ||
    echo "error: the conditions were not added to the records in $OUT/device-jsonl" >&2
  echo "$n"
}

cell_files(){ # <runtime> <model-id> <task> -> matching device-jsonl paths, sorted
  # the Core AI stock arm's records stamp core-ai-ane, which names their files (ResultStore)
  case "$1/$2" in core-ai/core-ai/*-stock-ctx*) set -- core-ai-ane "$2" "$3" ;; esac
  RT="$1" MID="$2" TASK="$3" OUT="$OUT" PICK="$sampler" python3 - "$REPO/scripts" <<'PY'
import glob, json, os, sys
pick = os.environ["PICK"]
if pick:
    sys.path.insert(0, sys.argv[1])
    from validate_cells import sampler_of
pat = (os.environ["RT"] + "_" + os.environ["MID"].replace("/", "_")
       + "_" + os.environ["TASK"] + "_*.json")
for f in sorted(glob.glob(os.path.join(os.environ["OUT"], "device-jsonl", pat))):
    if pick:
        with open(f) as fh:
            if sampler_of(json.load(fh)) != pick:
                continue
    print(f)
PY
}

cell_verdict(){ # <runtime> <model-id> <task> <runs> -> OK / SHORT n / HOT ... / SPREAD pct / DEAD n / COLLAPSE pct / GATE_ERROR
  local files v
  # a replayed dry run: the plan's verdict for this capture (CELL_ATTEMPT 1 = first, 2 = re-run)
  if [ "${DRY_RUN:-0}" = 1 ] && [ -n "$DRY_PLAN" ]; then
    dry_plan "$CELL_LABEL" $(( CELL_ATTEMPT * 2 + 1 )); return 0
  fi
  files="$(cell_files "$1" "$2" "$3")"
  [ -z "$files" ] && { echo "SHORT 0"; return 0; }
  # word-splitting is safe: device-jsonl names carry no spaces
  # shellcheck disable=SC2086
  v="$(python3 "$REPO/scripts/cell_gate.py" --runs "$4" $files 2>/dev/null)" || true
  # a crashed gate must not read as a pass (empty matched no flag pattern and
  # the capture sailed through — the guard's own failure mode, audited 2026-08-27)
  echo "${v:-GATE_ERROR}"
}

quarantine_cell(){ # <runtime> <model-id> <task> <runs> — move the judged capture aside.
  # The flagged runs must leave device-jsonl/: build_summary ingests that whole
  # dir, so a kept-in-place flagged capture would pool into the same session
  # median the re-run was meant to clean (the pre-2026-08-26 behavior).
  mkdir -p "$OUT/device-jsonl-flagged"
  cell_files "$1" "$2" "$3" | tail -n "$4" | while IFS= read -r f; do
    # An endurance record names its per-turn sidecar; the series goes with it.
    local sc
    sc="$(python3 -c 'import json,sys; print((json.load(open(sys.argv[1])).get("endurance") or {}).get("turnsSidecar") or "")' "$f" 2>/dev/null || true)"
    [ -n "$sc" ] && [ -e "$OUT/device-jsonl/$sc" ] && mv "$OUT/device-jsonl/$sc" "$OUT/device-jsonl-flagged/"
    mv "$f" "$OUT/device-jsonl-flagged/"
  done
}

launch_app(){ # <command of one launch>: ended when the app has begun nothing in SILENT_S (a box of iOS over it)
  if [ "${DRY_RUN:-0}" = 1 ]; then "$@"; else
    python3 "$REPO/scripts/iphone_screen.py" launch --within "$SILENT_S" -- "$@"
  fi
}

console_path(){ # <runtime> <model-id> <task>
  local stem="${1}_${2}_${3}"
  printf '%s/console_%s%s.txt\n' "$OUT" "${stem//[\/.]/_}" "${sampler:+_sampler-$sampler}${native_prompt:+_prompt-$native_prompt}${drafter:+_drafter-$drafter}"
}

run_cell(){ # <runtime> <model-id> <task> <runs> [extra launch args...]
  local rt="$1" mid="$2" task="$3" runs="$4"; shift 4
  local logf; logf="$(console_path "$rt" "$mid" "$task")"
  if [ "${DRY_RUN:-0}" = 1 ] && [ -n "$sampler$drafter" ]; then echo "DRY-RUN console: $logf" >&3; fi
  local quiet0; quiet0="$(count_lines YARDSTICK_SILENT "$logf")"
  log "CELL $rt / $mid / $task runs=$runs $* ($(clock_hms))"
  local rc=0
  launch_app gtimeout --kill-after=30 "$CELL_TIMEOUT" \
    xcrun devicectl device process launch --console --terminate-existing --device "$DEV" "$APP" \
    -- --yardstick-autorun --runtime "$rt" --model-id "$mid" --task "$task" --runs "$runs" "$@" \
    </dev/null 2>&1 | tee -a "$logf" \
    | grep -E "YARDSTICK_(BEGIN|RUN_OK|RUN_FAIL|FATAL|ALL_DONE|SILENT)" || rc=$?
  LAUNCH_SILENT=$(( $(count_lines YARDSTICK_SILENT "$logf") - quiet0 ))
  # a replayed dry run: the launch takes the plan's seconds on the virtual clock
  if [ "${DRY_RUN:-0}" = 1 ] && [ -n "$DRY_PLAN" ]; then
    DRY_NOW=$(( DRY_NOW + $(dry_plan "$rt $mid $task" $(( ${CELL_ATTEMPT:-1} * 2 ))) ))
  fi
  # PIPESTATUS is bash-specific; recover the launch status from gtimeout's exit
  # conventions where it matters: 124 = timeout (runs already persisted on
  # device — lossless, note and continue).
  return 0
}

launch_refused(){ # <runtime> <model-id> <task> -> 0 when the cell's launch was refused by CoreDevice (no app run at all)
  # The device-side reasons a launch fails without the app running: the trusted USB
  # session gone (error 4016, seen 2026-09-09 06:42 — 13 cells then cycled through
  # their cooldowns for 47 min), a locked phone, a device no longer listed.
  local logf; logf="$(console_path "$1" "$2" "$3")"
  [ -f "$logf" ] || return 1
  tail -40 "$logf" | grep -qE "CoreDeviceError error 4016|not able to fulfill the requested usage assertion|could not be, unlocked|specified device was not found|Device is not connected"
}

silent_end(){ # <runtime> <model-id> <task> -> 0 when the session ends: its first launch began nothing, or two in a row
  if [ "$LAUNCH_SILENT" -le 0 ]; then silent=0; began=1; return 1; fi
  silent=$((silent + 1))
  [ "$began" = 0 ] || [ "$silent" -ge 2 ] || return 1
  echo "DEVICE_LOST after $1 $2 $3: the app was launched and began nothing in ${SILENT_S} s ($(date +%T)) — session ended, captured cells stand; remaining cells not attempted" \
    | tee -a "$OUT/DEVICE_LOST.txt"
}

count_lines(){ # <pattern> <file> -> how many lines of the file match (0 when it does not exist)
  local n=0
  [ -f "$2" ] && n="$(grep -c -- "$1" "$2" || true)"
  echo "${n:-0}"
}

core_ai_bundle(){ # <model-id> -> which bundle the phone holds, in session_provenance.txt once: its records are named by it
  [ "${DRY_RUN:-0}" = 1 ] || grep -qF "core-ai bundle $1: " "$OUT/session_provenance.txt" 2>/dev/null && return 0
  light "Core AI bundle hash" python3 "$REPO/scripts/record_conditions.py" bundle "$1" "$DEV" "$APP" >> "$OUT/session_provenance.txt" ||
    echo "error: session_check.py will refuse the records of $1: nothing names its bundle" >&2
}

# Ask the installed app without giving it a model: 0 = it knows the option, 1 = it answered and does not (an older app exits at
# "missing --runtime"), 2 = no answer: a locked phone, no cable, 60 seconds over. The next row asks again after a 2 only.
supports_option(){ # <option without -->, one answer per option
  local option="$1" cache="support_${1//-/_}" reply marker="$1"
  if [ "${DRY_RUN:-0}" = 1 ]; then
    [ "$option" != mlx-drafter ] || marker=mlx-drafter-model
    [ -z "${IPHONE_APP_BIN:-}" ] || LC_ALL=C grep -qa -- "--$marker" "$IPHONE_APP_BIN"
    return
  fi
  if [ -z "${!cache:-}" ]; then
    reply="$(gtimeout 60 xcrun devicectl device process launch --console --terminate-existing --device "$DEV" "$APP" \
      -- --yardstick-autorun "--check-$option" 2>&1)" || true
    case "$reply" in
      *"YARDSTICK_SUPPORT $option"*) printf -v "$cache" yes ;;
      *YARDSTICK_FATAL*) printf -v "$cache" no ;;
      *) return 2 ;;
    esac
  fi
  [ "${!cache}" = yes ]
}

require_option(){ # <option> <row>
  local option="$1" why flags="--$1"
  if supports_option "$option"; then return 0
  elif [ "$?" = 1 ]; then
    [ "$option" != mlx-drafter ] || flags+=" and --mlx-drafter-model"
    why="program-without-$option (update BenchmarkApp on the iPhone to a build supporting $flags)"
  else
    why="app-did-not-answer (the launch that asks for --$option did not start)"
  fi
  echo "SKIPPED $2 reason=$why" | tee -a "$OUT/SKIPPED.txt" >&2
  return 1
}

native_cell(){ # <runtime> <model-id> <task> <runs> [extra launch args...] — one native-benchmark launch
  # Legacy native flags use a catalog task as a placeholder. The newer path uses the native
  # task id directly. A launch with no YARDSTICK_NATIVE_OK line is logged and the session goes on.
  local rt="$1" mid="$2" task="$3" runs="$4"; shift 4
  local flag="" arm="$rt" launch_task="$task" native_args=()
  case "$rt" in
    core-ai)   flag=--coreai-native-benchmark; arm=core-ai-ane ;;
    llama.cpp|mlx-swift|litert-lm) ;;
    *) echo "SKIPPED $rt $mid $task reason=no-native-benchmark-entry-on-ios" | tee -a "$OUT/SKIPPED.txt"; return 0 ;;
  esac
  if [ -n "$flag" ]; then
    launch_task=short-chat
    native_args=("$flag" "${task#native-benchmark-}")
  fi
  # Match the app's CPU arm labels. Keep llama.cpp CPU and Metal in separate import logs.
  local a prev=""
  for a in "$@"; do
    case "$prev/$a" in
      --litert-backend/cpu) arm=litert-lm-cpu ;;
      --llama-backend/cpu) arm=llama.cpp-cpu ;;
    esac
    prev="$a"
  done
  local console_rt="$arm"
  [ "$rt" = core-ai ] && console_rt="$rt"
  local logf; logf="$(console_path "$console_rt" "$mid" "$task")"
  local ok0 fatal0 t0 t1 ok fatal quiet0
  quiet0="$(count_lines YARDSTICK_SILENT "$logf")"
  ok0="$(count_lines YARDSTICK_NATIVE_OK "$logf")"; fatal0="$(count_lines YARDSTICK_FATAL "$logf")"
  t0="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  log "CELL $rt / $mid / $task runs=$runs (native: one launch, ${flag:---task}) $* ($(date +%H:%M:%S))"
  launch_app gtimeout --kill-after=30 "$CELL_TIMEOUT" \
    xcrun devicectl device process launch --console --terminate-existing --device "$DEV" "$APP" \
    -- --yardstick-autorun --runtime "$rt" --model-id "$mid" --task "$launch_task" --runs "$runs" "$@" \
    ${native_args[@]+"${native_args[@]}"} \
    </dev/null 2>&1 | tee -a "$logf" \
    | grep -E "YARDSTICK_(BEGIN|NATIVE_OK|WARN|FATAL|ALL_DONE|SILENT)" || true
  LAUNCH_SILENT=$(( $(count_lines YARDSTICK_SILENT "$logf") - quiet0 ))
  t1="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  ok=$(( $(count_lines YARDSTICK_NATIVE_OK "$logf") - ok0 ))
  fatal=$(( $(count_lines YARDSTICK_FATAL "$logf") - fatal0 ))
  # the importer counts launches from the lines (a LiteRT-LM run=1 or a Core AI trial that does
  # not go up starts one) and takes one start time per launch that printed any
  [ "$ok" -gt 0 ] && echo "$t0" >> "$logf.launch_times"
  printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' "$t0" "$t1" "$arm" "$mid" "$task" "$runs" "$ok" "$fatal" "$(basename "$logf")" \
    >> "$OUT/native_launches.tsv"
  echo "native lines=$ok fatal=$fatal ($(basename "$logf"))"
  local pulled
  pulled="$(pull_new)"
  echo "pulled $pulled new files after $arm $mid $task"
  if [ "$rt" = core-ai ]; then
    native_import "$arm" "$mid" "$logf" "$task"
  else
    reconcile_native --last
  fi
  return 0
}

native_like(){ # <arm> <model-id> -> this campaign's task record of that arm and model (the 1K text task first, newest)
  ARM="$1" MID="$2" OUT="$OUT" python3 - <<'PY'
import glob, json, os
best = None
for f in glob.glob(os.path.join(os.environ["OUT"], "device-jsonl", "*.json")):
    try:
        r = json.load(open(f))
    except (OSError, ValueError):
        continue
    task = r.get("task") or ""
    if (r.get("runtime") != os.environ["ARM"] or (r.get("model") or {}).get("id") != os.environ["MID"]
            or task.startswith("native-benchmark-")):
        continue
    key = (task == "long-context-1024-gen256", r.get("timestamp") or "")
    if best is None or key > best[0]:
        best = (key, f)
if best:
    print(best[1])
PY
}

native_import(){ # <arm> <model-id> <console log> <task> -> schema-v1 records in app-path-native/, or NATIVE_IMPORT_PENDING
  local arm="$1" mid="$2" logf="$3" task="$4" like dev instrument rc=0
  if [ ! -s "$logf.launch_times" ]; then
    echo "NATIVE_IMPORT_PENDING $(basename "$logf") (no launch printed a YARDSTICK_NATIVE_OK line)" \
      | tee -a "$OUT/NATIVE_IMPORT_PENDING.txt"
    return 0
  fi
  like="$(native_like "$arm" "$mid")" || like=""   # set -e: a failed lookup must not end the session
  if [ -z "$like" ]; then
    echo "NATIVE_IMPORT_PENDING $(basename "$logf") (no $arm task record of $mid in device-jsonl/ for --like)" \
      | tee -a "$OUT/NATIVE_IMPORT_PENDING.txt"
    return 0
  fi
  dev="$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["device"]["modelIdentifier"])' "$like" 2>/dev/null)" || dev=""
  if [ -z "$dev" ]; then
    echo "NATIVE_IMPORT_PENDING $(basename "$logf") (--like $(basename "$like") has no device.modelIdentifier)" \
      | tee -a "$OUT/NATIVE_IMPORT_PENDING.txt"
    return 0
  fi
  case "$arm" in
    core-ai-ane) instrument="core-ai llm-benchmark measurement (CoreAIRuntime.nativeBenchmarkStock) via BenchmarkApp --coreai-native-benchmark" ;;
  esac
  # every launch of the console so far, again: the importer numbers a console's lines 1..N, so the
  # records of a later launch land beside the earlier ones (same files rewritten, new ids)
  light "iPhone native record import" bash -c '"$@" 2>> "$0"' "$OUT/native_import.log" \
    python3 "$REPO/scripts/import_native_benchmark.py" --schema-v1 "$logf" --out "$OUT/app-path-native" \
    --like "$like" --launch-times "$(paste -sd, "$logf.launch_times")" --instrument "$instrument" \
    --device "$dev" || rc=$?
  python3 "$REPO/scripts/record_conditions.py" folder "$OUT/app-path-native" 2>> "$OUT/native_import.log" || rc=$?
  if [ "$rc" = 0 ]; then
    echo "NATIVE_IMPORTED $(basename "$logf") -> app-path-native/ (--like $(basename "$like"))"
  else
    echo "NATIVE_IMPORT_PENDING $(basename "$logf") (importer exit $rc; native_import.log)" \
      | tee -a "$OUT/NATIVE_IMPORT_PENDING.txt"
  fi
}

preflight(){ # <cells-file>
  [ -n "${CATALOG_JSON:-}" ] || { echo "preflight: CATALOG_JSON unset — skipping (advisory)"; return 0; }
  python3 "$REPO/scripts/validate_cells.py" --catalog "$CATALOG_JSON" "$1"
}

ALL_CELLS=()   # the run's cells as cells_for prints them, in order (rest_after reads them)

rest_after(){ # <index in ALL_CELLS> <seconds per run> -> seconds the cells after it take with no gate re-run:
  # each one's cooldown, then its runs at <seconds per run>
  local i=$(( $1 + 1 )) s=0 r c
  local f=()
  while [ "$i" -lt "${#ALL_CELLS[@]}" ]; do
    read -r -a f <<<"${ALL_CELLS[$i]}"
    r="$(cell_opt runs "$DEFAULT_RUNS" "${f[@]:3}")"
    c="$(cell_opt cooldown "$BASE_COOLDOWN" "${f[@]:3}")"
    s=$(( s + c + r * $2 ))
    i=$(( i + 1 ))
  done
  echo "$s"
}

gate_defer(){ # <runtime> <model-id> <task> <runs> <record runtime> <verdict> <seconds needed> <row>
  # BENCH_GATE_DEADLINE: the re-run and the cells after it would end past it. The flagged capture leaves
  # device-jsonl/ as for a re-run (no number pools it, spread-rule); GATE_DEFERRED.txt names the cell and
  # its row as written for the sitting that takes it later (scripts/dashboard_job.py gate_deferred)
  quarantine_cell "$5" "$2" "$3" "$4"
  local end why
  end=$(( $(now_s) + $7 ))
  why="~$(( ($7 + 30) / 60 )) min would end $(hms "$end"), past the deadline $(hms "$GATE_DEADLINE")"
  log "gate: $6 — quarantined, re-run deferred: $why (a later sitting takes the cell)"
  echo "GATE_DEFERRED $1 $2 $3$identity verdict=$6 $why; $4 records quarantined, not re-run: row=$8" >> "$OUT/GATE_DEFERRED.txt"
  echo "gate deferred $1 $2 $3 verdict=$6 ($why: quarantined, no re-run)" >> "$OUT/session_provenance.txt"
}

cmd_run(){
  : "${DEV:?set BENCH_UDID or DEV to the devicectl identifier of the iPhone, from xcrun devicectl list devices}"
  local cells_file="${1:?usage: run <cells-file>}"
  python3 "$REPO/scripts/validate_cells.py" "$cells_file"
  preflight "$cells_file"
  mkdir -p "$OUT/device-jsonl"
  PULL_MEMORY="$(mktemp)"; trap 'rm -f "$PULL_MEMORY"' EXIT   # what the newest pull held (phone_host_gate.py iphone_pull)
  [ -f "$(STAMP)" ] || touch "$(STAMP)"
  xcrun devicectl device info details --device "$DEV" 2>/dev/null \
    | grep -E "OS Build Update|OS Version" >> "$OUT/session_provenance.txt"
  date "+session start %F %T" >> "$OUT/session_provenance.txt"
  local shown   # a published record names no folder of this computer
  shown="$(python3 "$REPO/scripts/list_copy.py" lay "$cells_file" "$OUT")" || shown="${cells_file##*/}"
  echo "cells: $shown" >> "$OUT/session_provenance.txt"

  local first=1 refused=0 silent=0 began=0 serious_wait=0
  # every cell in the order the loop runs them, for the gate's deadline (rest_after)
  local line ci=-1 per_run=0
  ALL_CELLS=()
  while IFS= read -r line; do ALL_CELLS+=("$line"); done < <(cells_for ios "$cells_file" 2>/dev/null)
  # The app knows a model outside its build only from the extra catalog in its own Documents (docs/dashboard-recurring-
  # job-v1.md §17). When the catalog does not get there, the rows that need it stay out and the others run.
  local dry_opt=() untold=""
  [ "${DRY_RUN:-0}" != 1 ] || dry_opt=(--dry-run)
  untold="$(printf '%s\n' ${ALL_CELLS[@]+"${ALL_CELLS[@]}"} | light "iPhone model list" python3 "$REPO/scripts/iphone_store.py" \
    catalog --device "$DEV" --app "$APP" ${dry_opt[@]+"${dry_opt[@]}"})" \
    || { echo "WARN the model list was not sent: a row that only it names will end as not_in_catalog" >&2; untold=""; }
  [ -z "$untold" ] || BENCH_ROWS_OUT="${BENCH_ROWS_OUT:+$BENCH_ROWS_OUT
}$untold"
  if [ -n "$GATE_DEADLINE" ]; then
    echo "gate deadline $(hms "$GATE_DEADLINE") (BENCH_GATE_DEADLINE): a payload cell's re-run starts only when it and the cells after it end by then" \
      | tee -a "$OUT/session_provenance.txt"
  fi
  # cells_for prints anchors first and logs CELL_SKIP lines to stderr.
  local -a cell_lines=() at=() in_round=() labels=()
  local rounds=1 sampler native_prompt drafter drafter_file identity
  while IFS= read -r line; do cell_lines+=("$line"); done < <(cells_for ios "$cells_file" 2> >(tee -a "$OUT/SKIPPED.txt" >&2))
  plan_launches iphone
  ALL_CELLS=()
  for ci in "${at[@]}"; do ALL_CELLS+=("${cell_lines[$ci]}"); done
  for ((ci = 0; ci < ${#ALL_CELLS[@]}; ci++)); do
    read -r rt mid task rest <<<"${ALL_CELLS[$ci]}"
    read -r -a opts <<<"${rest:-}"
    local runs cool ctx maxtok comparison_start
    comparison_start="$(cell_opt start "" ${opts[@]+"${opts[@]}"})"
    runs="$(cell_opt runs "$DEFAULT_RUNS" ${opts[@]+"${opts[@]}"})"
    cool="$(cell_opt cooldown "$BASE_COOLDOWN" ${opts[@]+"${opts[@]}"})"
    ctx="$(cell_opt context-tokens "" ${opts[@]+"${opts[@]}"})"
    maxtok="$(cell_opt max-tokens "" ${opts[@]+"${opts[@]}"})"
    local counters
    counters="$(cell_opt engine-counters "" ${opts[@]+"${opts[@]}"})"   # litert-lm: on|off (see MediaPipeRuntime.loadModel)
    local extra=()
    [ -n "$ctx" ] && extra+=(--context-tokens "$ctx")
    [ -n "$maxtok" ] && extra+=(--max-tokens "$maxtok")
    [ -n "$counters" ] && extra+=(--litert-engine-counters "$counters")
    native_prompt="$(cell_opt native-prompt "" ${opts[@]+"${opts[@]}"})"
    sampler="$(cell_opt sampler "" ${opts[@]+"${opts[@]}"})"
    [ -n "$sampler" ] && extra+=(--litert-sampler "$sampler")
    drafter="$(cell_opt drafter "" ${opts[@]+"${opts[@]}"})"
    drafter_file="$(cell_opt drafter-file "" ${opts[@]+"${opts[@]}"})"
    identity="${drafter:+ drafter=$drafter}"
    local outcap
    outcap="$(cell_opt output-cap "" ${opts[@]+"${opts[@]}"})"   # litert-lm: engine|drain (MediaPipeRuntime.engineOutputCap)
    [ -n "$outcap" ] && [ "$rt" = litert-lm ] && extra+=(--litert-output-cap "$outcap")
    local be
    be="$(cell_opt backend "" ${opts[@]+"${opts[@]}"})"   # arm identity
    # litert-lm: the app's --litert-backend cpu|gpu. executorch: the delegate is the build's
    # (ios/BenchmarkApp/project-executorch.yml links XNNPACK only) and its records carry the
    # arm id executorch-<backend>, which names their files (ResultStore) — the gate looks
    # them up by that id (docs/executorch-arm-v1.md "iPhone"). onnxruntime-genai: the release
    # XCFramework is CPU-only (no flag) and its records carry onnxruntime-genai-<backend> the
    # same way (docs/ortgenai-arm-v1.md "iPhone").
    [ -n "$be" ] && [ "$rt" = litert-lm ] && extra+=(--litert-backend "$be")
    [ -n "$be" ] && [ "$rt" = llama.cpp ] && extra+=(--llama-backend "$be")
    local rec_rt="$rt"
    [ "$rt" = executorch ] && [ -n "$be" ] && rec_rt="executorch-$be"
    [ "$rt" = onnxruntime-genai ] && [ -n "$be" ] && rec_rt="onnxruntime-genai-$be"
    # a LiteRT-LM CPU row: the app stamps its records litert-lm-cpu (BenchmarkApp --litert-backend cpu), which names
    # their files; gated as litert-lm, the cell found no files (SHORT 0) and its runs went ungated (2026-10-19 13:10:
    # the 18 Pro's Qwen3 0.6B CPU 1K cell, warm runs 48 / 29 / 27 tok/s with no verdict)
    [ "$rt" = litert-lm ] && [ "$be" = cpu ] && rec_rt="litert-lm-cpu"
    [ "$rt" = llama.cpp ] && [ "$be" = cpu ] && rec_rt="llama.cpp-cpu"

    # a row whose model is not on the phone and cannot come during a run does not start (dashboard_job.py iphone_start)
    local out_why
    out_why="$(awk -v r="$rt" -v m="$mid" '$1 == r && $2 == m { $1 = $2 = ""; sub(/^ +/, ""); print; exit }' \
      <<<"${BENCH_ROWS_OUT:-}")"
    if [ -n "$out_why" ]; then
      echo "CELL_SKIP ios $rt $mid $task$identity reason=$out_why" | tee -a "$OUT/SKIPPED.txt"
      continue
    fi

    if [ -n "$drafter" ]; then
      require_option "${rt%%-*}-drafter" "$rec_rt $mid $task$identity" || continue
      rec_rt="$rec_rt-drafter-$drafter"
      drafter_args
    fi
    [ "$first" = 1 ] && first=0 || { log "cooldown ${cool}s"; sleep "$cool"; }
    if [ "${serious_wait:-0}" -gt 0 ]; then
      log "previous capture saw serious/critical thermal — pausing ${serious_wait}s more before this cell"
      sleep "$serious_wait"; serious_wait=0
    fi
    [ "$rt" != core-ai ] || core_ai_bundle "$mid"
    case "$task" in native-benchmark-*)
      # the engine's own benchmark: one launch, its console lines imported, no capture gate
      # The app pauses before each call, up to twice as long while thermal state stays elevated.
      if [ "$rt" = mlx-swift ]; then
        extra+=(--mlx-native-step "$(cell_opt mlx-native-step package ${opts[@]+"${opts[@]}"})")
      fi
      if [ "$rt" = litert-lm ] && [ -n "$native_prompt" ]; then
        require_option native-prompt "$rt $mid $task native-prompt=$native_prompt" || continue
        extra+=(--native-prompt "$native_prompt")
      fi
      local coolwait; coolwait="$(cell_opt cool-wait "" ${opts[@]+"${opts[@]}"})"
      case "$rt" in litert-lm|llama.cpp|mlx-swift)
        [ -n "$coolwait" ] && extra+=(--native-cool-wait "$coolwait") ;;
      esac
      native_cell "$rt" "$mid" "$task" "$runs" ${extra[@]+"${extra[@]}"}
      silent_end "$rt" "$mid" "$task" && break
      continue ;;
    esac
    local t0 span
    t0="$(now_s)"; CELL_LABEL="$rt $mid $task"; CELL_ATTEMPT=1
    if [ "${DRY_RUN:-0}" = 1 ]; then
      printf 'DRY-RUN record runtime: %s\n' "$rec_rt" >&3
    fi
    # a CPU row's rest between its passes (validate_cells.py: the same for every CPU row of the file); the app records it
    local rest_s; rest_s="$(cell_opt cool-wait "" ${opts[@]+"${opts[@]}"})"
    [ -n "$rest_s" ] && extra+=(--cool-wait "$rest_s")
    run_cell "$rt" "$mid" "$task" "$runs" ${extra[@]+"${extra[@]}"}
    silent_end "$rt" "$mid" "$task" && break
    local pulled verdict
    pulled="$(pull_new)"; verdict="$(cell_verdict "$rec_rt" "$mid" "$task" "$runs")"
    echo "pulled=$pulled verdict=$verdict"
    # the first capture's launch, pull and verdict; per run, the longest of the session so far
    span=$(( $(now_s) - t0 ))
    if [ "$runs" -gt 0 ] && [ $(( (span + runs - 1) / runs )) -gt "$per_run" ]; then
      per_run=$(( (span + runs - 1) / runs ))
    fi
    local retry_cool="$THERMAL_COOLDOWN"
    case "$verdict" in *serious*|*critical*) retry_cool="$SERIOUS_COOLDOWN"; serious_wait="$SERIOUS_COOLDOWN" ;; esac
    # A phone that stopped accepting launches ends the session now: two cells in a
    # row refused by CoreDevice with nothing pulled is a lost device, not two cell
    # failures. Captured cells stand; the job reads DEVICE_LOST.txt (verdict DEVICE).
    if [[ "$pulled" == 0 && "$verdict" == SHORT* ]] && launch_refused "$rt" "$mid" "$task"; then
      refused=$((refused + 1))
      if [ "$refused" -ge 2 ]; then
        echo "DEVICE_LOST after $rt $mid $task: the phone refused $refused launches in a row ($(date +%T)) — session ended, captured cells stand; remaining cells not attempted" \
          | tee -a "$OUT/DEVICE_LOST.txt"
        break
      fi
    else
      refused=0
    fi
    if [[ "$verdict" == HOT* || "$verdict" == SPREAD* || "$verdict" == DEAD* || "$verdict" == COLLAPSE* || "$verdict" == GATE_ERROR* ]]; then
      if [ -n "$comparison_start" ]; then
        # A comparison keeps all starts. Quarantining this file would also remove earlier rounds.
        echo "GATE_FAIL $rt $mid $task$identity verdict='$verdict' (kept in turns)" | tee -a "$OUT/FLAGGED.txt"
        continue
      elif [ -n "${labels[${at[$ci]}]}" ]; then
        # A retry would break the order and could take an earlier launch away with it.
        local note=FLAGGED.txt
        [ -z "$drafter" ] || note=session_provenance.txt
        echo "no gate retry $rt $mid $task$identity${sampler:+ sampler=$sampler} verdict=$verdict" | tee -a "$OUT/$note"
        continue
      fi
      if [ -n "$GATE_DEADLINE" ] && [ "$(cell_opt anchor "" ${opts[@]+"${opts[@]}"})" != 1 ]; then
        # the re-run, then every cell after it (rest_after) and the pause owed before the next one
        local need after=$(( ${#ALL_CELLS[@]} - ci - 1 ))
        need=$(( retry_cool + span + $(rest_after "$ci" "$per_run") ))
        if [ "$after" -gt 0 ]; then
          need=$(( need + serious_wait ))
          # a HOT capture's re-run may see serious and owe the next cell SERIOUS_COOLDOWN (2026-11-07 06:42)
          if [[ "$verdict" == HOT* ]] && [ "$serious_wait" -eq 0 ]; then need=$(( need + SERIOUS_COOLDOWN )); fi
        fi
        if [ $(( $(now_s) + need )) -gt "$GATE_DEADLINE" ]; then
          gate_defer "$rt" "$mid" "$task" "$runs" "$rec_rt" "$verdict" "$need" "ios $rt $mid $task${rest:+ $rest}"
          continue
        fi
      fi
      log "gate: $verdict — quarantine flagged capture, cooldown ${retry_cool}s, re-run once"
      quarantine_cell "$rec_rt" "$mid" "$task" "$runs"
      sleep "$retry_cool"
      CELL_ATTEMPT=2
      run_cell "$rt" "$mid" "$task" "$runs" ${extra[@]+"${extra[@]}"}
      pulled="$(pull_new)"; verdict="$(cell_verdict "$rec_rt" "$mid" "$task" "$runs")"
      echo "pulled=$pulled verdict=$verdict"
      case "$verdict" in *serious*|*critical*) serious_wait="$SERIOUS_COOLDOWN" ;; esac
      [[ "$verdict" == HOT* || "$verdict" == SPREAD* || "$verdict" == DEAD* || "$verdict" == COLLAPSE* || "$verdict" == GATE_ERROR* ]] \
        && echo "GATE_FAIL $rt $mid $task$identity${sampler:+ sampler=$sampler} retry='$verdict' (retry kept; flagged capture in device-jsonl-flagged/)" \
        | tee -a "$OUT/FLAGGED.txt"
    fi
    if [[ "$verdict" == DEGENERATE* ]]; then
      # A re-run repeats a reply that repeats itself: flag, keep, never retry. The tables keep the number with the reason
      # beside it, in no order (stored_reply.py).
      echo "GATE_FAIL $rt $mid $task$identity${sampler:+ sampler=$sampler} verdict='$verdict' (the reply repeats itself — not retried, a re-run repeats it too)" \
        | tee -a "$OUT/FLAGGED.txt"
    fi
  done
  [ "${DRY_RUN:-0}" = 1 ] && printf 'DRY-RUN clock at the end of the cells: %s\n' "$(clock_hms)" >&3
  cmd_pull
  cmd_report
}

reconcile_native(){
  [ -f "$OUT/native_launches.tsv" ] || return 0
  light "iPhone record reconciliation" python3 "$REPO/scripts/import_iphone_native.py" "$OUT" "$@" | tee -a "$OUT/native_pull.log" ||
    echo "NATIVE_IMPORT_PENDING reconciliation failed for $OUT (see console)" | tee -a "$OUT/NATIVE_IMPORT_PENDING.txt"
}

cmd_pull(){
  : "${DEV:?set BENCH_UDID or DEV to the devicectl identifier of the iPhone, from xcrun devicectl list devices}"
  mkdir -p "$OUT"
  [ -f "$(STAMP)" ] || touch -t 197001010000 "$(STAMP)"
  local pulled
  pulled="$(pull_new)"
  echo "pulled $pulled new files -> $OUT/device-jsonl"
  reconcile_native
}

cmd_report(){
  export OUT
  light "iPhone results report" python3 - "$REPO/scripts" <<'PY'
import json, glob, os, statistics, collections, sys
sys.path.insert(0, sys.argv[1])
from validate_cells import sampler_of
from bench_common import text_prompt
out = os.environ["OUT"]
samplers = glob.glob(os.path.join(out, "console_*_sampler-*.txt"))
cells = collections.defaultdict(list)
for f in sorted(glob.glob(os.path.join(out, "device-jsonl", "*.json"))):
    d = json.load(open(f))
    pick = sampler_of(d) if samplers else ""
    prompt = " native-prompt=text" if text_prompt(d) else ""
    key = (d["runtime"] + (f" sampler={pick}" if pick else "") + prompt, d["model"]["id"], d["task"])
    cells[key].append(d)
lines = ["| runtime | model | task | cold (run1) | warm (med r2-4) | n | thermal |",
         "|---|---|---|---|---|---|---|"]
for (rt, mid, task), rows in sorted(cells.items()):
    rows.sort(key=lambda d: d["timestamp"])
    cold = [r for r in rows if r["metrics"].get("coldRun")]
    warm = [r for r in rows if not r["metrics"].get("coldRun")]
    cold_s = f"{cold[-1]['metrics']['decodeTokensPerSecond']:.1f}" if cold else "—"
    wtps = [r["metrics"]["decodeTokensPerSecond"] for r in warm[-3:]]
    warm_s = f"{statistics.median(wtps):.1f}" if wtps else "—"
    therm = sorted({r["metrics"].get("initialThermalState", "?") for r in rows})
    lines.append(f"| {rt} | {mid} | {task} | {cold_s} | {warm_s} | {len(rows)} | {','.join(therm)} |")
report = "\n".join(lines) + "\n"
open(os.path.join(out, "summary.md"), "w").write(report)
print(report)
PY
}

if [ "${DRY_RUN:-0}" != 1 ] && { [ "${1:-}" = run ] || [ "${1:-}" = pull ]; }; then
  # which single phone (scripts/which_unit.py), never the unit of the Mac that it hangs on. Without an answer the records do not say it
  BENCH_UNIT="$(BENCH_UDID="$DEV" python3 "$REPO/scripts/which_unit.py" --iphone)" || BENCH_UNIT=""
  export BENCH_UNIT
fi

case "${1:-}" in
  run)    shift; trap 'exit 130' INT; cmd_run "$@" ;;   # as in bench_matrix_mac.sh
  pull)   cmd_pull ;;
  report) cmd_report ;;
  *) sed -n '2,25p' "$0"; exit 1 ;;
esac

#!/bin/bash
# One part of the Mac's weekly table, run as a queued session.
# stack.sh queues one entry per pending part or rung:
#   bash part.sh <part tag>
# Preflight checks stop the session before measurement and send a notification.
# The dashboard job runs the selected part and posts its results. Holds and failures send a notification.
# The queue serializes sessions to prevent overlapping measurements.
# Exit: 0 measured and committed, or nothing to do; 2 configuration error; 3 stopped by a check;
# 4 measured, post unresolved; else the job's.
# WEEKLY_MAC_DRY=1: read only (no reset, no merge, no post, no job); WEEKLY_MAC_FORCE=1: run a part the week counts done.
set -u
config_error(){ printf 'Configuration error: %s\n' "$1" >&2; exit 2; }
TMPDIR=$(CDPATH= cd -- "${TMPDIR:-/tmp}" && pwd) || config_error "cannot resolve TMPDIR"
export TMPDIR
# Run a private copy so fast-forwarding the checkout cannot change Bash's input.
if [ "${_WEEKLY_MAC_PART_COPY:-}" != "$0" ] || [[ "$0" != "${TMPDIR%/}"/weekly-mac-part.????????/part.sh ]]; then
  original_dir=$(cd "$(dirname "$0")" && pwd) || exit 1
  copy_dir=$(mktemp -d "${TMPDIR%/}/weekly-mac-part.XXXXXXXX") || exit 1
  copy="$copy_dir/part.sh"
  trap 'rm -f "$copy"; rmdir "$copy_dir"' EXIT
  cp "$0" "$copy" || exit 1
  export _WEEKLY_MAC_PART_COPY="$copy" _WEEKLY_MAC_PART_DIR="$original_dir"
  exec /bin/bash "$copy" "$@"
fi
D=${_WEEKLY_MAC_PART_DIR:?}
unset _WEEKLY_MAC_PART_COPY _WEEKLY_MAC_PART_DIR
trap 'rm -f "$0" "$0.left-out"; rmdir "$(dirname "$0")"' EXIT
[ -n "${1:-}" ] || config_error "usage: part.sh <part tag>"
TAG=$1
for name in WEEKLY_MAC_WORKTREE WEEKLY_MAC_LOG WEEKLY_MAC_PYTHON LEG_MARK; do
  [ -n "${!name:-}" ] || config_error "set $name"
done
[ -f "$LEG_MARK" ] || config_error "LEG_MARK file $LEG_MARK missing"
W=$WEEKLY_MAC_WORKTREE
L=$WEEKLY_MAC_LOG
STATE_DIR=$(dirname "$L")
PY=$WEEKLY_MAC_PYTHON
NOTIFY=${WEEKLY_MAC_NOTIFY_CMD:-}
DRY=${WEEKLY_MAC_DRY:-0}
log(){ echo "[$(date '+%F %T')] part $TAG: $*" | tee -a "$L"; }   # Include the reason in the queue output.
notify(){
  local message="$(date '+%F %T') Weekly Mac part $TAG: $*"
  [ "$DRY" = 1 ] && { log "(dry) notification: $*"; return; }
  if [ -z "$NOTIFY" ] || ! "$NOTIFY" "$message" >/dev/null 2>&1; then
    if printf '%s\n' "$message" >> "$STATE_DIR/notify-fallback.txt"; then
      log "notification failed: kept in notify-fallback.txt"
    else
      log "cannot write notify-fallback.txt: $message"
    fi
  fi
}
in_hours(){ # from-to in hours, over midnight too: is it that time now?
  local h=$((10#$(date +%H))) a=${1%-*} b=${1#*-}
  if [ "$a" -lt "$b" ]; then [ "$h" -ge "$a" ] && [ "$h" -lt "$b" ]; else [ "$h" -ge "$a" ] || [ "$h" -lt "$b" ]; fi; }
stop(){ log "STOP: $1"; notify "Stopped before measuring: $1"; exit 3; }
committed(){ git cat-file -e "HEAD:$1" 2>/dev/null; }        # in the commit, not only staged
for t in git jq "$PY"; do command -v "$t" >/dev/null 2>&1 || stop "$t is not available"; done
cd "$W" || stop "worktree $W missing"
# The post fast-forwards this branch before committing so upstream changes during measurement
# do not prevent the result from being pushed to origin/main.
DASHBOARD_POST_FF_BRANCHES=$(git branch --show-current) || stop "git branch failed"; export DASHBOARD_POST_FF_BRANCHES
log "start"
if [ -n "${WEEKLY_MAC_HOURS:-}" ] && ! in_hours "$WEEKLY_MAC_HOURS"; then   # stack.sh gives them to a monthly list
  log "to be measured between the hours $WEEKLY_MAC_HOURS only: nothing to do, stack.sh queues it again"; exit 0
fi

# 1. The matrix rebuilds results/summary, so restore it to HEAD to avoid stale data or conflict markers. A build of the program
# writes the project's files (xcodegen, from project.yml); one that was cut off leaves them changed.
GENERATED=(ios/BenchmarkApp/BenchmarkApp.xcodeproj ios/BenchmarkApp/Sources/Info.plist)
if [ "$DRY" != 1 ]; then
  git checkout -q HEAD -- results/summary "${GENERATED[@]}" || stop "cannot put results/summary and the project's files back to HEAD"
fi
st=$(git -c status.showUntrackedFiles=all status --porcelain -- results/summary) || stop "git status failed"
[ -z "$st" ] || [ "$DRY" = 1 ] || stop "results/summary still differs from HEAD (untracked or changed files): ${st:0:120}"
git diff --cached --quiet || stop "staged changes in the worktree (git diff --cached)"
st=$(git status --porcelain --untracked-files=no) || stop "git status failed"
[ -z "$st" ] || [ "$DRY" = 1 ] || stop "tracked changes in the worktree: ${st:0:160}"

# 2. Refuse unpublished commits, which would prevent the post from pushing. Fast-forward without discarding commits.
check_ahead(){
  git fetch -q origin || stop "git fetch failed"
  local ahead; ahead=$(git rev-list --count origin/main..HEAD) || stop "git rev-list failed"
  [ "$ahead" = 0 ] || stop "$ahead local commit(s) not on origin/main ($1): a post would refuse to push them"
}
check_ahead "before the session"
if [ "$DRY" != 1 ]; then git merge -q --ff-only origin/main || stop "cannot fast-forward the worktree to origin/main"; fi

# 3. Post existing admitted results first to avoid repeating their measurements.
#    The current week runs from Monday through today, inclusive.
today=$(date +%F) || stop "date failed"
dow=$(date -j -f %F "$today" +%u) || stop "date failed"
mon=$(date -j -v-$(( dow - 1 ))d -f %F "$today" +%F) || stop "date failed"
inweek(){ [[ ! "$1" < "$mon" ]] && [[ ! "$1" > "$today" ]]; }
admitted(){ local a; a=$(jq -r '.admitted' "$1/SESSION.json" 2>/dev/null) || return 2; [ "$a" = true ]; }
posted=0
for d in results/raw/*-dashboard-v1-m4max-*-mac; do
  [ -e "$d/SESSION.json" ] || continue
  n=$(basename "$d"); inweek "${n:0:10}" || continue
  case "$n" in *-anchor-mac|*-retake-*) continue ;; esac
  committed "$d/SESSION.json" && continue
  admitted "$d"; rc=$?; [ "$rc" = 2 ] && stop "cannot read $n/SESSION.json"; [ "$rc" = 0 ] || continue
  t=${n#*-dashboard-v1-m4max-}; t=${t%-mac}; t=${t%%-r[0-9]*}
  held=0   # an admitted session of the same part this week already in the commit
  for c in results/raw/*-dashboard-v1-m4max-"$t"-mac results/raw/*-dashboard-v1-m4max-"$t"-r[0-9]*-mac; do
    [ -e "$c/SESSION.json" ] || continue; cn=$(basename "$c"); inweek "${cn:0:10}" || continue
    if committed "$c/SESSION.json"; then admitted "$c"; arc=$?; [ "$arc" = 2 ] && stop "cannot read $cn/SESSION.json"; [ "$arc" = 0 ] && held=1; fi
  done
  [ "$held" = 1 ] && continue
  # Leave held results from other parts available for review without blocking this part.
  if [ -e "$d/REVIEW.md" ]; then
    if [ "$t" = "$TAG" ]; then
      # A queued retake archives its own held result and anchor before measuring again.
      [ "$DRY" = 1 ] && { log "(dry) would move the held $n aside and retake"; continue; }
      hq="$STATE_DIR/held/$(date +%Y%m%d-%H%M)-$t"; mkdir -p "$hq" || stop "cannot make $hq"
      mv "$d" "${d%-mac}-anchor-mac" "$hq/" 2>/dev/null; [ -e "$d" ] && stop "cannot move the held $n aside"
      log "held $n moved to $hq: this session is its retake"; continue
    fi
    log "part $t ($n) is held (REVIEW.md), left for its reader"; continue
  fi
  log "part $t on disk ($n), admitted, not committed: post it first"
  [ "$DRY" = 1 ] && { log "(dry) would post ${d%-mac}-anchor-mac $d"; continue; }
  "$PY" scripts/dashboard_post.py "${d%-mac}-anchor-mac" "$d" >> "$L" 2>&1
  if ! committed "$d/SESSION.json"; then
    [ "$t" = "$TAG" ] && stop "this part's result $n is still not committed after its post: see $n/REVIEW.md"
    notify "Part $t ($n) was held by the post (REVIEW.md); continuing this session"; continue
  fi
  posted=1
done
[ "$posted" = 1 ] && check_ahead "after posting an earlier result"

# 4. Is the part still pending this week? (the job's own reading, in its dry run; it must exit 0)
plan=$("$PY" scripts/dashboard_job.py m4max --dry-run --no-retake 2>&1); prc=$?
[ "$prc" = 0 ] || stop "the job's dry run exited $prc: $(printf '%s\n' "$plan" | tail -1 | cut -c1-160)"
pending=$(printf '%s\n' "$plan" | grep -o 'pending: [a-z0-9, ]*' | head -1 | sed -E 's/pending: //; s/,/ /g; s/ +/ /g; s/(^| )none( |$)/ /g')
# A list to be measured once more (stack.sh) goes only while it still is one: somebody may have measured it since, or a file is gone.
once_rows=
if [ "${WEEKLY_MAC_ONCE_MORE:-0}" = 1 ]; then
  once_rows=$("$PY" "$D/once_more.py" "$today" 2>> "$L" | awk -F'\t' -v t="$TAG" -v c="${WEEKLY_MAC_CELLS:-}" '(c == "" ? $1 == t : $2 == c) { print $3; exit }')
  # An entry that waited over Sunday holds the place of the new week's own list: without an admitted session of this week it goes on as that.
  cells=${WEEKLY_MAC_CELLS:-$(jq -r --arg t "$TAG" '.devices.m4max | (.parts // []) + (.monthly // []) | .[] | select(.tag == $t) | .cells' ops/dashboard-v1/schedule.json)}
  for s in results/raw/*-dashboard-v1-m4max-*-mac/SESSION.json; do
    [ -z "$once_rows" ] && [ "$(jq -r --arg c "$cells" --arg m "$mon" --arg t "$today" '(.ended // "")[:10] as $e | .cells == $c and .admitted == true and $e >= $m and $e <= $t' "$s" 2>/dev/null)" = true ] || continue
    log "not to be measured once more any longer: nothing to do"; exit 0
  done
fi
if [ -z "$once_rows" ] && [ -z "${WEEKLY_MAC_CELLS:-}" ] && [ "${WEEKLY_MAC_FORCE:-0}" != 1 ] && ! printf ' %s ' "$pending" | grep -q " $TAG "; then
  log "not pending this week (pending: ${pending:-none}): nothing to do"
  exit 0
fi

# 5. The session: the job for exactly this part. Its post commits, pushes and builds the page (ops/autopilot/switch.json).
# Keep the device default for the input checks and the separate anchor prefetch.
caller_catalog=${BENCH_EXTRA_CATALOG:-}
if [ -z "$caller_catalog" ]; then
  BENCH_EXTRA_CATALOG=$(jq -r '.devices.m4max.env.BENCH_EXTRA_CATALOG // empty' ops/dashboard-v1/schedule.json) || stop "cannot read extra catalog from schedule"
fi
export BENCH_EXTRA_CATALOG
# The runner declares capture marks only when the host specifies a helper.
export LEG_MARK
# Rung mode runs one model and task as a separate session to split long parts into shorter jobs.
# Check the parent part for pending work when it is specified.
if [ -n "${WEEKLY_MAC_CELLS:-}" ]; then
  [ -f "$WEEKLY_MAC_CELLS" ] || stop "cells file $WEEKLY_MAC_CELLS missing"
  # a rung of a part: nothing to do once the part is done this week (a night session may have run it whole),
  # but one to be measured once more is left to once_more.py, which was asked above
  if [ -z "$once_rows" ] && [ -n "${WEEKLY_MAC_PART:-}" ] && [ "${WEEKLY_MAC_FORCE:-0}" != 1 ] && ! printf ' %s ' "$pending" | grep -q " $WEEKLY_MAC_PART "; then
    log "rung of part $WEEKLY_MAC_PART, which is not pending this week (pending: ${pending:-none}): nothing to do"; exit 0
  fi
  jobargs=(--once --cells "$WEEKLY_MAC_CELLS" --suffix "$TAG" --no-retake)
else
  jobargs=(--once --part "$TAG")
fi
# 5a. Check every ExecuTorch cell's export, tokenizer, prompt and release runner build before measuring.
# Missing inputs would leave an incomplete result that cannot be posted.
# 5b. Require 50 GB free on the internal disk because model downloads can consume substantial space.
ifree=$(df -g / | awk 'NR==2 {print $4}')
[ -n "$ifree" ] && [ "$ifree" -ge 50 ] || stop "internal disk ${ifree:-?} GB free, under 50: not measured until it is freed"
icells=${WEEKLY_MAC_CELLS:-$(jq -r --arg t "$TAG" '.devices.m4max | (.parts // []) + (.monthly // []) | .[] | select(.tag == $t) | .cells' ops/dashboard-v1/schedule.json)}
if [ "$TAG" = release ] && [ -z "$icells" ]; then
  icells=$(printf '%s\n' "$plan" | sed -nE 's|^.*release sitting: (logs/dashboard-job/release-[0-9-]+-m4max.cells) [0-9.]+ h(, number [0-9]+)?$|\1|p' | head -1)
  jobargs+=(--no-retake)
fi
[ -n "$icells" ] || stop "no cells file for part $TAG in the schedule"
icheck=$(bash "$D/inputs_check.sh" "$PWD" "$icells" 2>&1); irc=$?
log "$(printf '%s\n' "$icheck" | tail -1)"
[ "$irc" = 0 ] || stop "inputs missing, not measured: $(printf '%s\n' "$icheck" | grep '^MISSING' | head -3 | cut -c1-200 | tr '\n' ';')"
# 5c. Fetch the payload and the dashboard's separate anchors inside the sitting's hold.
anchors=$(jq -r '.anchors' ops/dashboard-v1/schedule.json) || stop "cannot read anchors from schedule"
[ -f "$anchors" ] || stop "anchor cells file $anchors missing"
prefetch_args=("$icells" --platform mac --anchors "$anchors")
has_entry_catalogs=no
if [ -z "$caller_catalog" ]; then
  catalog_config=$("$PY" -B -c '
import json, os, sys
sys.path.insert(0, "scripts")
from dashboard_plan import plan_entries, scheduled_entry
with open("ops/dashboard-v1/schedule.json") as f:
    dev = json.load(f)["devices"]["m4max"]
print("yes" if any(e.get("extra_catalog") for e in plan_entries(dev)) else "no")
print((scheduled_entry(dev, sys.argv[1], os.getcwd()) or {}).get("extra_catalog", ""))
' "$icells") || stop "cannot read part catalog from schedule"
  has_entry_catalogs=${catalog_config%%$'\n'*}
  entry_catalog=${catalog_config#*$'\n'}
  [ "$catalog_config" != "$has_entry_catalogs" ] || entry_catalog=
  [ -z "$entry_catalog" ] || prefetch_args+=(--extra-catalog "$entry_catalog")
fi
[ "$DRY" = 1 ] && prefetch_args+=(--dry-run)
# A row whose model files cannot come (more than BENCH_PREFETCH_MAX_FETCH, no room, a download that breaks off) is left out:
# the runner reads these rows from this file (BENCH_CELLS_LEFT_OUT), and left-out.log gets one line for the morning check, the
# files and the reasons first (docs/weekly-mac.md, "Rows left out").
left_out="$0.left-out"
if [ -n "$once_rows" ] && [ "$DRY" != 1 ]; then
  # Each try is written down before it begins, whatever comes of it (once_more.py counts them).
  cells=${prefetch_args[0]} tries="$STATE_DIR/once-more.tsv" try_at=$(date '+%F %T')
  printf '%s\t%s\n' "$try_at" "$cells" >> "$tries" || stop "cannot write $tries"
  last_try(){ # after the second try without an admitted session: the rows once more in left-out.log, for the morning check
    [ "$(awk -F'\t' -v m="$mon" -v c="$cells" '$1 >= m && $2 == c' "$tries" | wc -l | tr -d ' ')" -ge 2 ] || return 0
    local s
    for s in results/raw/*-dashboard-v1-m4max-*-mac/SESSION.json; do
      [ -e "$s" ] && [ "$(jq -r --arg c "$cells" --arg t "$try_at" '.cells == $c and .admitted == true and (.ended | sub("T"; " ")) >= $t' "$s" 2>/dev/null)" = true ] && return 0
    done
    printf '%s %s left out for this week: tried once more twice, without an admitted session; rows: %s; they come with the list'"'"'s next turn; why: %s\n' \
      "$(date '+%F %T')" "$TAG" "$once_rows" "$L" >> "$STATE_DIR/left-out.log" || log "cannot write left-out.log"
  }
  trap 'last_try; rm -f "$0" "$0.left-out"; rmdir "$(dirname "$0")"' EXIT
fi
printf -v fetch ' %q' "$PY" scripts/prefetch_models.py "${prefetch_args[@]}"
[ "$DRY" = 1 ] || prefetch_args+=(--left-out "$left_out")
"$PY" scripts/prefetch_models.py "${prefetch_args[@]}" </dev/null >> "$L" 2>&1; prc=$?
if [ -s "$left_out" ]; then
  export BENCH_CELLS_LEFT_OUT="$left_out"
  lacks=$(cut -f2- "$left_out" | awk '!seen[$0]++ { printf "%s%s", sep, $0; sep = ", " }')
  log "left out, their model files are not here ($lacks): $(cut -f1 "$left_out" | awk '{ printf "%s%s", sep, $0; sep = "; " }')"
  printf '%s %s left out for want of their model files: %s; rows: %s; once they are here, or can be fetched before the sitting, the list is measured again, on a later day of this week or with its next turn; to fetch them now: cd %q && BENCH_EXTRA_CATALOG=%q BENCH_PREFETCH_MAX_FETCH=%s\n' \
    "$(date '+%F %T')" "$TAG" "$lacks" "$(wc -l < "$left_out" | tr -d ' ')" "$W" "$BENCH_EXTRA_CATALOG" "$fetch" >> "$STATE_DIR/left-out.log" || log "cannot write left-out.log"
fi
if [ "$prc" = 0 ] && [ -s "$left_out" ] && [ -n "$once_rows" ]; then
  stop "measured once more only with the files it lacked, and they did not come: $lacks"
fi
if [ "$prc" != 0 ]; then
  log "STOP: model prefetch exited $prc (see $L)"
  notify "Stopped before measuring: model prefetch exited $prc (see $L)"
  exit "$prc"
fi
# 5d. A program that this checkout built itself is built again when the benchmark's own code has changed here since: an older
# one times an engine in the older way, and its numbers would stand beside numbers of the newer way.
why=$("$PY" scripts/mac_build.py fresh 2>&1); frc=$?
if [ "$frc" = 1 ] && [ "$DRY" = 1 ]; then
  log "(dry) would build the program again: $why"
elif [ "$frc" != 0 ] && [ "$DRY" = 1 ]; then
  log "(dry) would stop: the program is not of this checkout's code: $why"
elif [ "$frc" = 1 ]; then
  log "the program is built again: $why"
  for n in 1 2; do     # a first build can move the list of its packages; the second one then says what it was built from
    bash scripts/build_yardstick_mac.sh </dev/null >> "$L" 2>&1 || { why="the build failed, see $L"; break; }
    why=$("$PY" scripts/mac_build.py fresh 2>&1); frc=$?
    [ "$frc" = 1 ] || break
  done
  git checkout -q HEAD -- "${GENERATED[@]}" || stop "cannot put the project's files back to HEAD after the build"
fi
[ "$frc" = 0 ] || [ "$DRY" = 1 ] || stop "the program is not of this checkout's code: $why"
# 5e. The second program of a pair (a line with beside=<release>) has to hold the same code as the first one, so it is built again after it.
# Without it the pair's line gives no number for the release, and every other line is measured.
if [ "$DRY" != 1 ] && ! "$PY" scripts/build_mac_beside.py --for "$icells" </dev/null >> "$L" 2>&1; then
  log "a second program for the pairs of this part is not there, see $L"
fi
if [ "$DRY" = 1 ]; then log "(dry) would run: dashboard_job.py m4max ${jobargs[*]}"; exit 0; fi
t0=$(date '+%F %T') || stop "date failed"
log "job: dashboard_job.py m4max ${jobargs[*]}"
# The exported device default is only a prefetch/input-check default on a
# schedule with entry catalogs. Let dashboard_job select the payload catalog,
# including retakes of other entries before this part.
if [ "$has_entry_catalogs" = yes ]; then
  BENCH_EXTRA_CATALOG=
fi
"$PY" scripts/dashboard_job.py m4max "${jobargs[@]}" </dev/null >> "$L" 2>&1; rc=$?
log "job rc=$rc"

# 6. Find this session's own post ledger row, started at or after t0, for this part's campaign.
row=$(awk -F'\t' -v t0="$t0" -v pat="-m4max-$TAG(-r[0-9]+)?-mac" '$1 >= t0 && $3 ~ pat' \
        logs/dashboard-job/autopilot-ledger.tsv 2>/dev/null | tail -1)
verdicts=$(printf '%s' "$row" | cut -f4)
if [ "$rc" != 0 ]; then
  notify "Job exited $rc (see $L)"; exit "$rc"
elif [ -z "$row" ]; then
  notify "Job exited 0 but no post row since $t0 (see $L)"; exit 4
elif printf '%s' "$verdicts" | grep -qE '=(HOLD|FAIL)'; then
  why=$(printf '%s' "$row" | awk -F'\t' '{print $NF}')
  notify "Measurement finished, but the post reported a hold or failure: ${verdicts:0:200}; ${why:0:200}"; exit 4
fi
refused=$(printf '%s' "$row" | awk -F'\t' '$9 ~ /^push refused/ || $10 ~ /^push refused/ {print $9 "; " $10}')
if [ -n "$refused" ]; then
  notify "Measurement finished, but the post refused a push: ${refused:0:200}"; exit 4
fi
git fetch -q origin || { notify "Measurement finished, but fetching origin to verify the result failed (see $L)"; exit 4; }
camp=$(printf '%s' "$verdicts" | grep -oE "[^ =]*-m4max-$TAG(-r[0-9]+)?-mac" | head -1)
if [ -n "$camp" ] && git cat-file -e "origin/main:results/raw/$camp/SESSION.json" 2>/dev/null; then
  log "committed and pushed: $camp"
else
  notify "Measurement finished, but ${camp:-the result campaign} is missing from origin/main (see logs/dashboard-job/autopilot-ledger.tsv)"; exit 4
fi
exit 0

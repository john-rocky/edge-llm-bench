#!/bin/bash
# Queue the Mac's weekly parts that are still pending this week, one queue entry each.
# Meant for launchd once a day; a part with a queued or running entry is not queued twice.
# Each entry runs part.sh and declares its hold from origin/main's schedule.json.
# The queue controls the order. A list that cannot be queued as the schedule holds it is left out, with a notification
# and exit 3 at the end; any other failure sends one and stops adding entries.
#   bash stack.sh                    queue what is missing
#   WEEKLY_MAC_DRY=1 bash stack.sh   print what it would queue
set -u
config_error(){ printf 'Configuration error: %s\n' "$1" >&2; exit 2; }
TMPDIR=$(CDPATH= cd -- "${TMPDIR:-/tmp}" && pwd) || config_error "cannot resolve TMPDIR"
export TMPDIR
# Run a private copy so fast-forwarding the checkout cannot change Bash's input.
if [ "${_WEEKLY_MAC_STACK_COPY:-}" != "$0" ] || [[ "$0" != "${TMPDIR%/}"/weekly-mac-stack.????????/stack.sh ]]; then
  original_dir=$(cd "$(dirname "$0")" && pwd) || exit 1
  copy_dir=$(mktemp -d "${TMPDIR%/}/weekly-mac-stack.XXXXXXXX") || exit 1
  copy="$copy_dir/stack.sh"
  trap 'rm -f "$copy"; rmdir "$copy_dir"' EXIT
  cp "$0" "$copy" || exit 1
  export _WEEKLY_MAC_STACK_COPY="$copy" _WEEKLY_MAC_STACK_DIR="$original_dir"
  exec /bin/bash "$copy" "$@"
fi
D=${_WEEKLY_MAC_STACK_DIR:?}
unset _WEEKLY_MAC_STACK_COPY _WEEKLY_MAC_STACK_DIR
trap 'rm -f "$0" "$0.argv"; rmdir "$(dirname "$0")"' EXIT
DRY=${WEEKLY_MAC_DRY:-0}
for name in WEEKLY_MAC_WORKTREE WEEKLY_MAC_LOG WEEKLY_MAC_PYTHON WEEKLY_MAC_QUEUE_CMD WEEKLY_MAC_QUEUE_FILE WEEKLY_MAC_QUEUE_LANE LEG_MARK; do
  [ -n "${!name:-}" ] || config_error "set $name"
done
[ "$DRY" = 1 ] || [ -n "${WEEKLY_MAC_WAIT_CMD:-}" ] || config_error "set WEEKLY_MAC_WAIT_CMD"
[ -f "$LEG_MARK" ] || config_error "LEG_MARK file $LEG_MARK missing"
W=$WEEKLY_MAC_WORKTREE
L=$WEEKLY_MAC_LOG
STATE_DIR=$(dirname "$L")
PY=$WEEKLY_MAC_PYTHON
BQSTATE=$WEEKLY_MAC_QUEUE_FILE
QUEUE_LANE=$WEEKLY_MAC_QUEUE_LANE
NOTIFY=${WEEKLY_MAC_NOTIFY_CMD:-}
# A monthly list is in no hurry, so it is measured at night only: queued between these hours, one at a time. Its entry carries
# them: the first run of this script after them takes an entry that still waits out again, and part.sh measures nothing outside them.
MONTHLY_HOURS=${WEEKLY_MAC_MONTHLY_HOURS:-22-6}
[[ "$MONTHLY_HOURS" =~ ^([0-9]|1[0-9]|2[0-3])-([0-9]|1[0-9]|2[0-3])$ ]] || config_error "WEEKLY_MAC_MONTHLY_HOURS '$MONTHLY_HOURS' is not from-to in hours, such as 22-6"
in_hours(){ # from-to in hours, over midnight too: is it that time now?
  local h=$((10#$(date +%H))) a=${1%-*} b=${1#*-}
  if [ "$a" -lt "$b" ]; then [ "$h" -ge "$a" ] && [ "$h" -lt "$b" ]; else [ "$h" -ge "$a" ] || [ "$h" -lt "$b" ]; fi; }
log(){ echo "[$(date '+%F %T')] stack: $*" >> "$L"; }
notify(){ # one English message to the notify command, else to notify-fallback.txt; none in a dry run
  [ "$DRY" = 1 ] && return 0
  local message="$(date '+%F %T') Weekly Mac stack: $1"
  if [ -z "$NOTIFY" ] || ! "$NOTIFY" "$message" >/dev/null 2>&1; then
    printf '%s\n' "$message" >> "$STATE_DIR/notify-fallback.txt" || log "cannot write notify-fallback.txt: $message"
  fi; }
fail(){
  log "FAIL: $1"
  [ "$DRY" = 1 ] && exit 3
  local message="$(date '+%F %T') Weekly Mac stack: $1"
  if [ -z "$NOTIFY" ] || ! "$NOTIFY" "$message" >/dev/null 2>&1; then
    printf '%s\n' "$message" >> "$STATE_DIR/notify-fallback.txt" || log "cannot write notify-fallback.txt: $message"
  fi
  exit 3
}
for t in git jq "$PY"; do command -v "$t" >/dev/null 2>&1 || fail "$t is not available"; done
# Preserve single executable paths (including spaces), or parse a quoted command string
# into arguments without shell evaluation or pathname expansion.
split_command(){
  local arg
  command_argv=()
  if command -v "$1" >/dev/null 2>&1; then
    command_argv=("$1")
    return
  fi
  "$PY" -c 'import os, shlex, sys
try:
    args = shlex.split(sys.argv[1])
except ValueError as exc:
    sys.exit(str(exc))
if not args or not args[0]:
    sys.exit(1)
sys.stdout.buffer.write(b"".join(os.fsencode(arg) + b"\0" for arg in args))' "$1" > "$0.argv" || return 1
  while IFS= read -r -d '' arg; do command_argv+=("$arg"); done < "$0.argv"
}
split_command "$WEEKLY_MAC_QUEUE_CMD" || config_error "invalid WEEKLY_MAC_QUEUE_CMD"
BQ=("${command_argv[@]}")
command -v "${BQ[0]}" >/dev/null 2>&1 || fail "${BQ[0]} is not available"
if [ "$DRY" != 1 ]; then
  split_command "$WEEKLY_MAC_WAIT_CMD" || config_error "invalid WEEKLY_MAC_WAIT_CMD"
  QW=("${command_argv[@]}")
  command -v "${QW[0]}" >/dev/null 2>&1 || fail "${QW[0]} is not available"
fi
cd "$W" || fail "worktree $W missing"
# python on the Mac waits for an idle period to avoid interfering with benchmark timing
run(){
  if [ "$DRY" = 1 ]; then "$@"; else "${QW[@]}" --max-wait 7200 --poll 30 -- "$@"; fi
}
# The queue has no hours for one entry and would start it in the next gap of the day. So this comes before all that waits
# for an idle Mac, and goes without waiting. One that runs, or that the queue does not give back, stays: one line.
take_out(){
  local entries id label hours state out
  entries=$(jq -rs '
    (reduce (.[] | select(.rec == "state")) as $s ({}; .[$s.id] = $s.state)) as $state
    | .[] | select(.rec == "add") | . as $e | ($state[.id] // "queued") as $now | select($now == "queued" or $now == "running")
    | (.cmd // [])[] | strings | select(startswith("WEEKLY_MAC_HOURS=")) | [$e.id, $e.label, .[17:], $now] | join(" ")' "$BQSTATE" 2>/dev/null) || return 0   # read again below, where a failure is told
  while read -r id label hours state; do
    { [ -n "$id" ] && ! in_hours "$hours"; } || continue
    if [ "$state" = running ]; then log "$label runs outside its hours $hours: left to its end"
    elif [ "$DRY" = 1 ]; then log "(dry) would take $label out of the queue"; echo "would take out $id"
    elif out=$("${BQ[@]}" withdraw "$id" 2>&1); then log "$label taken out of the queue, its hours $hours are over: it comes again in the next night"
    else log "$label stays in the queue: withdraw $id: $(printf '%s' "$out" | tail -1 | cut -c1-160)"; fi
  done <<< "$entries"
}
take_out

# A queued process may launch later from a different environment.
part_env=(env "WEEKLY_MAC_WORKTREE=$W" "WEEKLY_MAC_LOG=$L" "WEEKLY_MAC_PYTHON=$PY"
          "WEEKLY_MAC_NOTIFY_CMD=$NOTIFY" "LEG_MARK=$LEG_MARK" "PATH=$PATH"
          "TMPDIR=$TMPDIR" "WEEKLY_MAC_FORCE=${WEEKLY_MAC_FORCE:-0}")
[ -z "${ET_PYTHON:-}" ] || part_env+=("ET_PYTHON=$ET_PYTHON")
[ -z "${BENCH_EXTRA_PINS:-}" ] || part_env+=("BENCH_EXTRA_PINS=$BENCH_EXTRA_PINS")
[ -z "${BENCH_PREFETCH_MIN_FREE:-}" ] || part_env+=("BENCH_PREFETCH_MIN_FREE=$BENCH_PREFETCH_MIN_FREE")
# A queued part downloads up to 5 GB of missing model files; rows that need more are left out and named (part.sh, 5c).
# Set it empty for no limit.
export BENCH_PREFETCH_MAX_FETCH=${BENCH_PREFETCH_MAX_FETCH-5000000000}
part_env+=("BENCH_PREFETCH_MAX_FETCH=$BENCH_PREFETCH_MAX_FETCH")

# the job reads its own checkout: bring it to origin/main first (as part.sh does), so the schedule and the
# rung rules it plans with are the ones the queued jobs will use
git fetch -q origin || fail "git fetch failed"
if [ "$DRY" != 1 ]; then git merge -q --ff-only origin/main || fail "cannot fast-forward $W to origin/main"; fi
[ "$(git rev-parse HEAD)" = "$(git rev-parse origin/main)" ] || [ "$DRY" = 1 ] || fail "$W is not at origin/main"
plan=$(run "$PY" scripts/dashboard_job.py m4max --dry-run --no-retake 2>&1); prc=$?
[ "$prc" = 0 ] || fail "the job's dry run exited $prc: $(printf '%s\n' "$plan" | tail -1 | cut -c1-160)"
pending=$(printf '%s\n' "$plan" | grep -o 'pending: [a-z0-9, ]*' | head -1 | sed -E 's/pending: //; s/,/ /g; s/ +/ /g; s/(^| )none( |$)/ /g')
# a list whose session left rows out for want of their model files is measured once more when these are here or can be fetched,
# once no other list of the week waits or runs: what is queued later would stand behind it
more=$(run "$PY" "$D/once_more.py" "$(date +%F)" 2>> "$L") || { log "cannot tell which lists left rows out that could be measured now"; more=; }
again=" "
while IFS=$'\t' read -r tag cells _; do
  [ -n "$tag" ] || continue
  log "$cells left rows out this week, and their model files are here or can be fetched now: to be measured once more"
  case "$again" in *" $tag "*) ;; *) again="$again$tag " ;; esac
done <<< "$more"
if [ -z "${pending// /}${again// /}" ]; then log "nothing pending this week"; exit 0; fi
# the same tree and disk checks part.sh makes before its sitting (part.sh restores results/summary first, so a change
# there passes unless it is untracked), made here before anything is queued: an entry that would stop in its first
# seconds takes the Mac's turn for nothing (2026-12-21: 18:06 tracked changes, 19:35 a local commit)
if [ "$DRY" != 1 ]; then
  git diff --cached --quiet -- . ':(exclude)results/summary' || fail "staged changes in $W: not queued until they are cleared"
  st=$(git status --porcelain --untracked-files=no -- . ':(exclude)results/summary') || fail "git status failed"
  [ -z "$st" ] || fail "tracked changes in $W: ${st:0:160}: not queued until they are cleared"
  # part.sh puts results/summary back to HEAD, which leaves a file HEAD lacks (untracked or newly staged) in place
  st=$(git status --porcelain --untracked-files=all -- results/summary) || fail "git status failed"
  st=$(printf '%s\n' "$st" | grep -vE '^[ MD][ MD] |^$' || true)   # only edits and deletions of HEAD's files are put back
  [ -z "$st" ] || fail "files outside HEAD in $W/results/summary: ${st:0:120}: not queued until they are removed"
  ifree=$(df -g / | awk 'NR==2 {print $4}')
  [ -n "$ifree" ] && [ "$ifree" -ge 50 ] || fail "internal disk ${ifree:-?} GB free, under 50: not queued until it is freed"
fi

git fetch -q origin || fail "git fetch failed"
sched=$(git show origin/main:ops/dashboard-v1/schedule.json) || fail "cannot read origin/main's schedule.json"
entry(){ # tag, field: of the weekly part or the monthly list with this tag
  printf '%s' "$sched" | jq -r --arg t "$1" '.devices.m4max | (.parts // []) + (.monthly // []) | .[] | select(.tag == $t) | '"$2"; }
weekly=$(printf '%s' "$sched" | jq -r '.devices.m4max.parts // [] | .[].tag') || fail "cannot read the parts in schedule.json"
# A machine whose queue goes by numbers names them in the schedule: queue.number for the week's entries, release_sitting.numbers for a release's.
week_number=$(printf '%s' "$sched" | jq -r '.devices.m4max.queue.number // empty') || fail "cannot read the queue's number in schedule.json"
release_plan=$(printf '%s\n' "$plan" | sed -nE 's|^.*release sitting: logs/dashboard-job/release-[0-9-]+-m4max.cells ([0-9.]+) h(, number ([0-9]+))?$|\1 \3|p' | head -1)
release_hours=${release_plan%% *} release_number=${release_plan#* }
if [ -n "$release_hours" ]; then
  weekly=$(printf '%s\nrelease' "$weekly")
  if [ "$DRY" != 1 ]; then
    # Hold the same lock as queue_sittings from the look at the queue until the last add.
    lock=$("$PY" -c 'import json, os
dev = json.load(open("ops/dashboard-v1/schedule.json"))["devices"]["m4max"]
print(os.path.expanduser(dev.get("quiet_lock") or "logs/dashboard-job/mac"))') || fail "cannot read the Mac lock"
    exec 9>>"$lock.release.queue.lock" || fail "cannot open the release queue lock"
    "$PY" -c 'import fcntl; fcntl.flock(9, fcntl.LOCK_EX)' || fail "cannot take the release queue lock"
  fi
fi
week_owes=0
for tag in $pending; do printf '%s\n' "$weekly" | grep -qx "$tag" && week_owes=$((week_owes + 1)); done
# A list that cannot be queued as the schedule holds it is left out with a line and a notice; the others go into the queue.
left_out=0
leave(){ log "LEFT OUT: $1"; notify "$1. It is not queued; the other lists are."; left_out=1; }
# live entries = the queue's add records whose last state is queued or running (none yet = queued), read from its file.
# A part that the dashboard job's shared firing entered (dashboard_job.py queue_sittings: "dashboard-job m4max ... --part TAG")
# counts as weekly-mac-part-TAG, so neither it nor one of its rungs is queued beside it.
[ -r "$BQSTATE" ] || fail "cannot read $BQSTATE"
live=$(jq -rs '
  (map(select(.rec == "add") | (.cmd // []) as $c | {key: .id, value: [.label,
      (($c | index("dashboard-job")) as $j | ($c | index("--part")) as $p
       | select($j != null and $p != null and $c[$j + 1] == "m4max") | "weekly-mac-part-" + $c[$p + 1])]}) | from_entries) as $labels
  | (reduce (.[] | select(.rec == "state")) as $s ({}; .[$s.id] = $s.state)) as $state
  | $labels | to_entries[] | select(($state[.key] // "queued") | test("^(queued|running)$")) | .value[]' "$BQSTATE") \
  || fail "cannot read the live entries of $BQSTATE"
# the stacker runs several times a day so a sitting that failed is queued again the same day; a label whose
# entries failed twice today is not: the same cause would fail it again, and a person reads it first
today_q=$(date +%F | tr -d -)   # the queue ids carry YYYYMMDD
twice=$(jq -rs --arg d "$today_q" '
  (map(select(.rec == "add") | {key: .id, value: .label}) | from_entries) as $label
  | (reduce (.[] | select(.rec == "state")) as $s ({}; .[$s.id] = $s.state)) as $state
  | [$label | to_entries[] | select((.key | contains("-" + $d + "-")) and ($state[.key] // "") == "failed") | .value]
  | group_by(.) | map(select(length >= 2) | .[0]) | .[]' "$BQSTATE") \
  || fail "cannot read the failed entries of $BQSTATE"
launches(){ # stdin = a cells file: how many launches its rows cost; rows that run in turns (turns=<label>) are launched twice
  awk '/^[[:space:]]*(#|$)/ || /anchor=1/ || /exclude=/ {next} {n += / turns=/ ? 2 : 1} END {print n + 0}'
}
stopped(){ # label: true (and one notice) when it failed twice today
  printf '%s\n' "$twice" | grep -qx "$1" || return 1
  log "$1 failed twice today: not queued again until a person reads why"; notify "$1 failed twice today; not queued again until its cause is read"; return 0; }
program_came(){ # SESSION.json: whether the program here knows by now the option that this set of runs lacked, as the job asks it
  local said
  said=$(run "$PY" -B -c 'import sys
sys.path.insert(0, "scripts")
import dashboard_job as job
print("yes" if job.program_came(job.read_session_json(sys.argv[1])) else "no")' "${1%/SESSION.json}" 2>> "$L") || log "cannot tell whether the program here is newer than that of $1"
  [ "$said" = yes ]; }
owed=0 once=0   # owed: a list of the week waits, runs or failed twice today; once: from here on the lists to be measured once more
number_it(){ # what add printed, label: the entry gets $number; without one it waits behind those that have one, and that is a line
  local id out
  [ -n "$number" ] || return 0
  id=$(printf '%s\n' "$1" | grep -E -- "^$QUEUE_LANE-[0-9]{8}-[0-9]{6}-[0-9]+\$" | tail -1)
  if [ -z "$id" ]; then log "$2 goes without its number $number: the queue named no entry"
  elif out=$("${BQ[@]}" number "$id" "$number" 2>&1); then log "$2 has the number $number"
  else log "$2 goes without its number $number: $(printf '%s' "$out" | tail -1 | cut -c1-160)"; fi; }
month=$(printf '%s' "$sched" | jq -r '.devices.m4max.monthly // [] | .[].tag') || fail "cannot read the monthly lists in schedule.json"
month=$(for tag in $month; do printf '%s\n' "$live" | grep -x "weekly-mac-part-$tag"; done | head -1)   # the one that waits or runs
for tag in $pending -- $again; do
  if [ "$tag" = -- ]; then once=1; continue; fi
  if [ "$once$owed" = 11 ]; then log "to be measured once more after the week's own lists:$again"; break; fi
  label="weekly-mac-part-$tag"
  hours=   # of a monthly list, which holds back no list to be measured once more: its month is longer than their week
  printf '%s\n' "$weekly" | grep -qx "$tag" || hours=$MONTHLY_HOURS
  if printf '%s\n' "$live" | grep -qx "$label"; then log "$label already queued or running"; [ -n "$hours" ] || owed=1; continue; fi
  stopped "$label" && { [ -n "$hours" ] || owed=1; continue; }
  if [ -n "$hours" ]; then
    [ "$week_owes" = 0 ] || { log "$tag waits: a monthly list goes when no weekly part is pending"; continue; }
    in_hours "$hours" || { log "$tag waits: a monthly list is queued between the hours $hours only"; continue; }
    [ -z "$month" ] || { log "$tag waits: one monthly list at a time, now $month"; continue; }
  fi
  number=$week_number
  if [ "$tag" = release ] && [ -n "$release_hours" ]; then
    eh=$release_hours number=${release_number:-$week_number}
  else
    eh=$(entry "$tag" .expected_hours) || { leave "cannot read part $tag in schedule.json"; continue; }
  fi
  [[ "$eh" =~ ^[0-9]+(\.[0-9]+)?$ ]] && awk -v h="$eh" 'BEGIN { exit !(h >= 0.01 && h <= 12) }' \
    || { leave "part $tag: expected_hours '$eh' is not a number of hours in (0, 12]"; continue; }
  rungs=$(entry "$tag" '.rungs // [] | .[]') || { leave "cannot read the rungs of part $tag"; continue; }
  # what the queue keeps free for the part: its mem_gb in schedule.json, never less than 24 GB
  mem=$(entry "$tag" '[.mem_gb // 24, 24] | max') || { leave "cannot read mem_gb of part $tag"; continue; }
  if [ -n "$rungs" ]; then
    # a part with rungs goes in short sessions, one per rung file still without an admitted session this week
    # (the job counts the part done once every rung has one); each rung's hold = its launches at the part's
    # minutes per launch, plus the anchor, x 1.25; where the rung file names a longer "expected session", that x 1.25
    pcells=$(entry "$tag" .cells)
    git cat-file -e "origin/main:$pcells" 2>/dev/null || { leave "part $tag: $pcells is not on origin/main"; continue; }
    plines=$(git show "origin/main:$pcells" | launches) || { leave "part $tag: cannot read $pcells"; continue; }
    today=$(date +%F); dow=$(date -j -f %F "$today" +%u); mon=$(date -j -v-$(( dow - 1 ))d -f %F "$today" +%F)
    spent=0 open=0   # rungs measured again whose rows the program still did not know; rungs that are still to be measured
    for rf in $rungs; do
      rn=$(basename "$rf" .cells); rn=${rn#m4max-}; rlabel="weekly-mac-rung-$rn"
      if [ "$once" = 1 ] && ! printf '%s\n' "$more" | cut -f2 | grep -qxF "$rf"; then continue; fi
      if printf '%s\n' "$live" | grep -qx "$rlabel"; then log "$rlabel already queued or running"; open=1; [ "$once" = 1 ] || owed=1; continue; fi
      stopped "$rlabel" && { open=1; [ "$once" = 1 ] || owed=1; continue; }
      # A set of runs that left rows out, because the program did not know an option of theirs, counts until a newer program
      # is here. Then the rung is measured again, whole, and only once in a week.
      done_this_week=0 lacked=()
      for s in results/raw/*-dashboard-v1-m4max-"$rn"*-mac/SESSION.json; do
        [ -e "$s" ] || continue; e=$(jq -r '.ended // ""' "$s" 2>/dev/null); e=${e:0:10}; { [[ "$e" < "$mon" ]] || [[ "$e" > "$today" ]]; } && continue
        [ "$(jq -r '"\(.cells) \(.admitted)"' "$s" 2>/dev/null)" = "$rf true" ] || continue
        if grep -q '"program-too-old"' "$s"; then lacked+=("$s"); else done_this_week=1; fi
      done
      if [ "$done_this_week$once" = 00 ] && [ "${#lacked[@]}" -gt 0 ]; then
        if [ "${#lacked[@]}" -gt 1 ]; then done_this_week=1 spent=1
        elif program_came "${lacked[0]}"; then log "$rlabel left rows out this week, and the program here knows their option now: to be measured once more"
        else done_this_week=1; fi
      fi
      if [ "$done_this_week$once" = 10 ]; then log "$rlabel admitted this week"; continue; fi
      open=1
      [ "$once" = 1 ] || owed=1
      git cat-file -e "origin/main:$rf" 2>/dev/null || { leave "$rlabel: $rf is not on origin/main"; continue; }
      rtext=$(git show "origin/main:$rf") || { leave "$rlabel: cannot read $rf on origin/main"; continue; }
      rl=$(printf '%s\n' "$rtext" | launches)
      [ "$rl" -gt 0 ] && [ "$plines" -gt 0 ] || { leave "$rlabel: $rl of $plines launches"; continue; }
      rhold=$(awk -v h="$eh" -v n="$rl" -v p="$plines" 'BEGIN { s = (h * 3600 * n / p + 300) * 1.25; i = int(s); if (s - i > 1e-6) i++; printf "%d", i }') \
        || fail "hold arithmetic failed for $rlabel"
      rwhy="$rl of $plines launches of expected_hours $eh, + anchor, x 1.25"
      rmin=$(printf '%s\n' "$rtext" | sed -nE 's/^#.*expected session ([0-9]+(\.[0-9]+)?) min.*/\1/p' | sed -n 1p)
      own=$(awk -v m="${rmin:-0}" 'BEGIN { s = m * 75; i = int(s); if (s - i > 1e-6) i++; printf "%d", i }')   # x 60 x 1.25, up to the second
      [ "$own" -le "$rhold" ] || { rhold=$own; rwhy="its file expects $rmin min, x 1.25"; }
      rcmd=("${BQ[@]}" add --lane "$QUEUE_LANE" --kind bench --label "$rlabel" --hold-max "$rhold" --mem-need "$mem"
            --cwd "$W" --released-only "the pinned engines of environment.lock.json (weekly table)"
            --form "weekly table (bench completion): Mac M4 Max, one rung of part $tag ($rf: one model and task, every arm, its own anchor)"
            --note "stack.sh: rung of part $tag, $rwhy"
            -- "${part_env[@]}" ${hours:+"WEEKLY_MAC_HOURS=$hours"} WEEKLY_MAC_CELLS="$rf" WEEKLY_MAC_PART="$tag" WEEKLY_MAC_ONCE_MORE="$once" bash "$D/part.sh" "$rn")
      if [ "$DRY" = 1 ]; then log "(dry) would queue $rlabel hold_max $rhold"; echo "would queue $rlabel hold_max $rhold"; continue; fi
      out=$(run "${rcmd[@]}" 2>&1); arc=$?
      [ "$arc" = 0 ] || fail "queue add $rlabel exited $arc: $(printf '%s' "$out" | tail -1 | cut -c1-160)"
      log "queued $rlabel hold_max $rhold: $(printf '%s' "$out" | tail -1 | cut -c1-160)"
      number_it "$out" "$rlabel"
    done
    # a part that waits only for a program that is not here yet holds back no monthly list
    [ "$once$spent$open" != 010 ] || week_owes=$((week_owes - 1))
    continue
  fi
  [ "$once" = 1 ] || [ -n "$hours" ] || owed=1
  hold=$(awk -v h="$eh" 'BEGIN { s = h * 4500; i = int(s); if (s - i > 1e-6) i++; printf "%d", i }') || fail "hold arithmetic failed for part $tag"   # x 3600 x 1.25, up to the second
  cmd=("${BQ[@]}" add --lane "$QUEUE_LANE" --kind bench --label "$label" --hold-max "$hold" --mem-need "$mem"
       --cwd "$W" --released-only "the pinned engines of environment.lock.json (weekly table)"
       --form "weekly table (bench completion): Mac M4 Max, part $tag of schedule.json, every arm of its cells file, session anchor first"
       --note "stack.sh: expected_hours $eh x 1.25" -- "${part_env[@]}" ${hours:+"WEEKLY_MAC_HOURS=$hours"})
  [ "$once" = 0 ] || cmd+=("WEEKLY_MAC_ONCE_MORE=1")      # the week counts it as measured; part.sh asks again at its start
  cmd+=(bash "$D/part.sh" "$tag")
  [ -z "$hours" ] || month=$label
  if [ "$DRY" = 1 ]; then log "(dry) would queue $label hold_max $hold"; echo "would queue $label hold_max $hold"; continue; fi
  out=$(run "${cmd[@]}" 2>&1); arc=$?
  [ "$arc" = 0 ] || fail "queue add $label exited $arc: $(printf '%s' "$out" | tail -1 | cut -c1-160)"
  log "queued $label hold_max $hold: $(printf '%s' "$out" | tail -1 | cut -c1-160)"
  number_it "$out" "$label"
done
[ "$left_out" = 0 ] || exit 3

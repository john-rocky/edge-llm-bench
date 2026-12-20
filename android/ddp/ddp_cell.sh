#!/system/bin/sh
# ddp_cell.sh — one cell or two paired cells of edge-llm-bench on a Developer Device Platform (DDP) unit: the job's
# androidNativeBinary (android/ddp/run_ddp.py builds the job; design:
# results/raw/2026-10-15-ddp-backend-dev/DESIGN.md). Runs --runs fresh engine processes of one
# command per cell, alternating A B A B for a pair, each inside the adb route's on-device sampler
# shell (android/bench/run_cell.py sampler_shell: the same string, built here from the args),
# and keeps everything under
# --output_dir for the session's pull:
#   provenance.txt    getprop identity, kernel, taskset / timeout paths, argc and every arg, sha256 of
#                     the engine files, the model(s) and the prompt(s) on the unit
#   run<i>.state      before the run: the gate waits, epoch, thermal, mWakefulness, stay-on setting,
#                     dumpsys battery; after it: epoch, thermal, dumpsys battery
#   run<i>.log        the sampler shell's stdout (what run_once's adb call returns): CPUPOLICY / CPUMAX /
#                     VmRSS / VmHWM / Cpus_allowed_list lines, ===ENGINE_OUTPUT===, the engine's output,
#                     EXIT_CODE=<n>; run<i>.err its stderr
#   run<i>.exit       the engine's exit code (from EXIT_CODE=; "missing" without one)
#   run<i>.engine.txt the engine's own output file of the run; run<i>_logcat.txt logcat of the run
#   run<i>.skipped    a run not started: the --budget would not hold it
#   for a pair, a/ and b/ contain each cell's run files; provenance and wrapper.log are shared.
#   wrapper.log       this script's progress lines (the platform keeps no stdout of a native binary)
# Args (key=value; --command= LAST — every argv element after it is joined with one space, so the
# command is the same whether the platform keeps that element whole or splits it at its spaces):
#   --runs=N --cooldown=S --mask=<hex|none> --env=<VAR=value> --binname=<engine tool> --dir=<device dir>
#   --output_dir=<dir> --timeout=<s per run> --thermal_wait=<s> --cpucap_wait=<s> --budget=<s, 0 = none>
#   --cell=<capture stem> [--print_shell=1: print the sampler shell and stop]
#   for a pair: --pair_env=<VAR=value> --pair_binname=<tool> [--pair_err_file=<path>]
#   commands at the end: [--pair_command2=<decode>] [--pair_command=<cell B command>]
#                        [--command2=<decode>] --command=<cell A command>
# Android /system/bin/sh (mksh / toybox): no arrays, no `local`. Always exits 0 so the pull step runs;
# each run's own exit code is in run<i>.exit.

RUNS=1
COOLDOWN=0
LAUNCH_COOLDOWN=""
MASK=none
ENV="LD_LIBRARY_PATH=."
ENV_SET=0
ERR_FILE=""
BINNAME=""
DIR=/data/local/tmp/llmbench
OUTPUT_DIR=""
TIMEOUT=1800
THERMAL_WAIT=600
CPUCAP_WAIT=300
BUDGET=0
CELL=""
PRINT_SHELL=0
CMD=""
CMD2=""
PAIR_CMD=""
PAIR_CMD2=""
PAIR_ENV=""
PAIR_BINNAME=""
PAIR_ERR_FILE=""
IN_CMD=0
UNKNOWN=""
for ARG in "$@"; do
  if [ "$IN_CMD" = 1 ]; then
    CMD="$CMD $ARG"
    continue
  fi
  # Command arguments are ordered pair_command2, pair_command, command2, command.
  # The platform can split each command at spaces, so accumulate until the next marker.
  case "$ARG" in
    --pair_command2=*) PAIR_CMD2="${ARG#*=}"; IN_CMD=4; continue ;;
    --pair_command=*) PAIR_CMD="${ARG#*=}"; IN_CMD=3; continue ;;
    --command2=*) CMD2="${ARG#*=}"; IN_CMD=2; continue ;;
    --command=*) CMD="${ARG#*=}"; IN_CMD=1; continue ;;
  esac
  case "$IN_CMD" in
    2) CMD2="$CMD2 $ARG"; continue ;;
    3) PAIR_CMD="$PAIR_CMD $ARG"; continue ;;
    4) PAIR_CMD2="$PAIR_CMD2 $ARG"; continue ;;
  esac
  case "$ARG" in
    --runs=*) RUNS="${ARG#*=}" ;;
    --cooldown=*) COOLDOWN="${ARG#*=}" ;;
    --launch_cooldown=*) LAUNCH_COOLDOWN="${ARG#*=}" ;;
    --mask=*) MASK="${ARG#*=}" ;;
    --env=*)
      if [ "$ENV_SET" = 0 ]; then
        ENV="${ARG#*=}"
        ENV_SET=1
      else
        ENV="$ENV ${ARG#*=}"
      fi
      ;;
    --pair_env=*) PAIR_ENV="${PAIR_ENV:+$PAIR_ENV }${ARG#*=}" ;;
    --pair_binname=*) PAIR_BINNAME="${ARG#*=}" ;;
    --pair_err_file=*) PAIR_ERR_FILE="${ARG#*=}" ;;
    --err_file=*) ERR_FILE="${ARG#*=}" ;;
    --binname=*) BINNAME="${ARG#*=}" ;;
    --dir=*) DIR="${ARG#*=}" ;;
    --output_dir=*) OUTPUT_DIR="${ARG#*=}" ;;
    --timeout=*) TIMEOUT="${ARG#*=}" ;;
    --thermal_wait=*) THERMAL_WAIT="${ARG#*=}" ;;
    --cpucap_wait=*) CPUCAP_WAIT="${ARG#*=}" ;;
    --budget=*) BUDGET="${ARG#*=}" ;;
    --cell=*) CELL="${ARG#*=}" ;;
    --print_shell=*) PRINT_SHELL="${ARG#*=}" ;;
    *) UNKNOWN="$UNKNOWN $ARG" ;;
  esac
done
[ -n "$OUTPUT_DIR" ] || OUTPUT_DIR="$DIR/ddp-out"
[ -n "$LAUNCH_COOLDOWN" ] || LAUNCH_COOLDOWN="$COOLDOWN"

# run_cell.sampler_shell(cmd, binname, f"{DEV_DIR}/run_out.txt", env, taskset_prefix, timeout_prefix),
# piece for piece (android/ddp/selftest.py compares the two strings byte for byte)
case "$MASK" in
  none|"") TASKSET_PREFIX="" ;;
  *) TASKSET_PREFIX="taskset $MASK " ;;
esac
TIMEOUT_PREFIX="timeout -k 5 $TIMEOUT "
OUT_FILE="$DIR/run_out.txt"
CPUFREQ=/sys/devices/system/cpu/cpufreq
CPU_HEAD='for p in '"$CPUFREQ"'/policy*; do h=; r=; read h <$p/cpuinfo_max_freq; read r <$p/related_cpus; echo "CPUPOLICY ${p##*/} ${h:--} $r"; done; '
CPU_TICK='c=CPUMAX; for f in '"$CPUFREQ"'/policy*/scaling_max_freq; do m=; read m <$f; c="$c ${m:--}"; done; [ "$c" = "$pc" ] || echo "$c"; pc=$c; '
RSS_COMMAND="grep -E 'VmRSS|VmHWM|Cpus_allowed_list'"
build_shell() {
  if [ -z "$4" ]; then
    printf '%s' "cd $DIR && $2 $TASKSET_PREFIX$TIMEOUT_PREFIX$1 >$OUT_FILE 2>&1 </dev/null & pid=\$!; $CPU_HEAD${CPU_TICK}sleep 1; epid=\$(pgrep -n -f $3); [ -z \"\$epid\" ] && epid=\$pid; sk=; while kill -0 \$pid 2>/dev/null; do $RSS_COMMAND /proc/\$epid/status 2>/dev/null; ${CPU_TICK}sleep 0.5; done; wait \$pid; ec=\$?; echo ===ENGINE_OUTPUT===; cat $OUT_FILE; echo EXIT_CODE=\$ec"
  else
    printf '%s' "cd $DIR && $2 $TASKSET_PREFIX$TIMEOUT_PREFIX$1 >$OUT_FILE 2>$4 </dev/null & pid=\$!; $CPU_HEAD${CPU_TICK}sleep 1; epid=\$(pgrep -n -f $3); [ -z \"\$epid\" ] && epid=\$pid; sk=; while kill -0 \$pid 2>/dev/null; do $RSS_COMMAND /proc/\$epid/status 2>/dev/null; ${CPU_TICK}sleep 0.5; done; wait \$pid; ec=\$?; echo ===ENGINE_OUTPUT===; cat $OUT_FILE; echo EXIT_CODE=\$ec; echo ===ENGINE_STDERR===; cat $4 2>/dev/null; rm -f $4"
  fi
}
SHELL_STR=$(build_shell "$CMD" "$ENV" "$BINNAME" "$ERR_FILE")
SHELL_STR2=""
[ -n "$CMD2" ] && SHELL_STR2=$(build_shell "$CMD2" "$ENV" "$BINNAME" "$ERR_FILE")

PAIR_SHELL=""
PAIR_SHELL2=""
if [ -n "$PAIR_CMD" ]; then
  [ -n "$PAIR_ENV" ] || PAIR_ENV="$ENV"
  [ -n "$PAIR_BINNAME" ] || PAIR_BINNAME="$BINNAME"
  PAIR_SHELL=$(build_shell "$PAIR_CMD" "$PAIR_ENV" "$PAIR_BINNAME" "$PAIR_ERR_FILE")
  [ -n "$PAIR_CMD2" ] && PAIR_SHELL2=$(build_shell "$PAIR_CMD2" "$PAIR_ENV" "$PAIR_BINNAME" "$PAIR_ERR_FILE")
fi

if [ "$PRINT_SHELL" = 1 ]; then
  printf '%s\n' "$SHELL_STR"
  exit 0
fi

mkdir -p "$OUTPUT_DIR"
LOG="$OUTPUT_DIR/wrapper.log"
T0=$(date +%s)
say() {
  echo "$(date +%s) $*" | tee -a "$LOG"
}
say "ddp_cell.sh start cell=$CELL runs=$RUNS cooldown=$COOLDOWN mask=$MASK timeout=$TIMEOUT budget=$BUDGET"

BAD=""
for V in "$RUNS" "$COOLDOWN" "$TIMEOUT" "$THERMAL_WAIT" "$CPUCAP_WAIT" "$BUDGET"; do
  case "$V" in
    ""|*[!0-9]*) BAD="$BAD $V" ;;
  esac
done
[ -n "$CMD" ] || BAD="$BAD (no --command)"
[ -n "$BINNAME" ] || BAD="$BAD (no --binname)"
[ -n "$UNKNOWN" ] && say "unknown args:$UNKNOWN"
if [ -n "$BAD" ]; then
  say "bad args:$BAD — no run started"
  exit 0
fi

# a pushed binary may arrive without the execute bit (09-17 session); the .so files are dlopen'ed
for B in litert_lm_main litert_lm_advanced_main llama-cli llama-bench "$BINNAME" "$PAIR_BINNAME"; do
  [ -f "$DIR/$B" ] && chmod 755 "$DIR/$B"
done
# a side build in engines/<tag>/: llama.cpp's tools in bin/ (libs in lib/), LiteRT-LM's tools and libs
# side by side in the dir itself (run_cell.SIDE_DIRS)
for B in "$DIR"/engines/*/bin/* "$DIR"/engines/*/litert_lm_main "$DIR"/engines/*/litert_lm_advanced_main \
         "$DIR"/executorch-*/*; do
  [ -f "$B" ] && chmod 755 "$B"
done
for D in "$DIR"/engines/*; do
  [ -d "$D" ] && mkdir -p "$D/clcache"
done

PROV="$OUTPUT_DIR/provenance.txt"
{
  echo "date: $(date)"
  echo "epoch: $T0"
  for P in ro.product.model ro.product.device ro.build.fingerprint ro.serialno ro.build.version.release \
           ro.build.version.security_patch ro.soc.model; do
    echo "$P: $(getprop "$P")"
  done
  echo "kernel: $(uname -a)"
  echo "taskset: $(command -v taskset)"
  echo "timeout: $(command -v timeout)"
  echo "cell: $CELL"
  echo "argc: $#"
  for ARG in "$@"; do
    echo "arg: $ARG"
  done
  echo "sha256:"
  # every engine file record.witness reads: the flat build, a side build's in either layout (above), ExecuTorch's
  sha256sum "$DIR"/litert_lm_main "$DIR"/litert_lm_advanced_main "$DIR"/llama-cli "$DIR"/llama-bench "$DIR"/*.so "$DIR"/engines/*/bin/* "$DIR"/engines/*/lib/*.so "$DIR"/engines/*/litert_lm_main "$DIR"/engines/*/litert_lm_advanced_main "$DIR"/engines/*/*.so "$DIR"/executorch-*/* "$DIR"/models/* "$DIR"/prompts/* 2>&1
} > "$PROV"
say "provenance written"

thermal_now() {
  dumpsys thermalservice 2>/dev/null | grep -m1 'Thermal Status:' | tr -cd '0-9'
}

# run_campaign.wait_nominal: Thermal Status 0, polled every 30 s for at most $1 s
gate_thermal() {
  GW0=$(date +%s)
  GATE_TIMED_OUT=0
  while :; do
    [ "$(thermal_now)" = 0 ] && break
    NOW=$(date +%s)
    if [ $((NOW - GW0)) -ge "$1" ]; then
      GATE_TIMED_OUT=1
      break
    fi
    W=$(($1 - (NOW - GW0)))
    [ "$W" -gt 30 ] && W=30
    sleep "$W"
  done
  GATE_WAITED=$(($(date +%s) - GW0))
}

# run_cell.wait_cpu_uncapped: every policy's scaling_max_freq back at its cpuinfo_max_freq, polled
# every 10 s for at most $1 s; CAP_LAST = the capped policies of the last read
caps_now() {
  CAPS=""
  for P in "$CPUFREQ"/policy*; do
    H=
    M=
    read H 2>/dev/null <"$P/cpuinfo_max_freq"
    read M 2>/dev/null <"$P/scaling_max_freq"
    case "$H" in ""|*[!0-9]*) continue ;; esac
    case "$M" in ""|*[!0-9]*) continue ;; esac
    [ "$M" -lt "$H" ] && CAPS="$CAPS ${P##*/} $M/$H"
  done
  echo "$CAPS"
}

wait_cpucap() {
  CW0=$(date +%s)
  CAP_TIMED_OUT=0
  while :; do
    CAP_LAST=$(caps_now)
    [ -z "$CAP_LAST" ] && break
    NOW=$(date +%s)
    if [ $((NOW - CW0)) -ge "$1" ]; then
      CAP_TIMED_OUT=1
      break
    fi
    W=$(($1 - (NOW - CW0)))
    [ "$W" -gt 10 ] && W=10
    sleep "$W"
  done
  CAP_WAITED=$(($(date +%s) - CW0))
}

state_block() {
  echo "${1}_epoch=$(date +%s)"
  echo "${1}_ns=$(date +%s%N 2>/dev/null)"
  echo "${1}_thermal=$(dumpsys thermalservice 2>/dev/null | grep -m1 'Thermal Status:')"
  echo "${1}_wakefulness=$(dumpsys power 2>/dev/null | grep -m1 'mWakefulness=')"
  echo "${1}_stay_on=$(settings get global stay_on_while_plugged_in 2>/dev/null)"
  echo "${1}_battery_begin"
  dumpsys battery 2>/dev/null
  echo "${1}_battery_end"
}

# the seconds left for gate waits once this launch, all reserved launches/cooldowns
# and the wrapper's 60 s margin are kept back
RESERVE=0
PAIR_REMAINING=0
spare() {
  if [ "$BUDGET" -gt 0 ]; then
    S=$((BUDGET - ($(date +%s) - T0) - TIMEOUT - 60 - RESERVE))
    [ "$S" -lt 0 ] && S=0
    [ "$S" -lt "$1" ] && echo "$S" && return
  fi
  echo "$1"
}

run_one_launch() {
  STEM="$1"
  SH="$2"
  LABEL="$3"
  if [ "$PAIR_REMAINING" -gt 0 ]; then
    PAIR_REMAINING=$((PAIR_REMAINING - 1))
    RESERVE=$((PAIR_REMAINING * (TIMEOUT + COOLDOWN)))
  fi
  gate_thermal "$(spare "$THERMAL_WAIT")"
  wait_cpucap "$(spare "$CPUCAP_WAIT")"
  ST="$OUTPUT_DIR/${STEM}.state"
  {
    echo "run=$I"
    echo "thermal_gate_waited_s=$GATE_WAITED"
    echo "thermal_gate_timed_out=$GATE_TIMED_OUT"
    echo "cpucap_waited_s=$CAP_WAITED"
    echo "cpucap_timed_out=$CAP_TIMED_OUT"
    echo "cpucap_caps=$CAP_LAST"
    state_block start
  } > "$ST"
  logcat -c 2>/dev/null
  say "$LABEL start"
  sh -c "$SH" > "$OUTPUT_DIR/${STEM}.log" 2> "$OUTPUT_DIR/${STEM}.err"
  EC=$(grep '^EXIT_CODE=' "$OUTPUT_DIR/${STEM}.log" | tail -n 1)
  EC=${EC#EXIT_CODE=}
  [ -n "$EC" ] || EC=missing
  echo "$EC" > "$OUTPUT_DIR/${STEM}.exit"
  cp "$OUT_FILE" "$OUTPUT_DIR/${STEM}.engine.txt" 2>/dev/null
  logcat -d > "$OUTPUT_DIR/${STEM}_logcat.txt" 2>/dev/null
  state_block end >> "$ST"
  say "$LABEL end exit=$EC"
}

# Assemble the logical run after both of its phases have finished.
finish_two_launch_run() {
  {
    echo "===LAUNCH 1/2 prefill==="
    cat "$OUTPUT_DIR/run${I}_p1.log"
    echo "===LAUNCH 2/2 decode==="
    cat "$OUTPUT_DIR/run${I}_p2.log"
  } > "$OUTPUT_DIR/run$I.log"
  if [ "$1" != "0" ]; then
    echo "$1" > "$OUTPUT_DIR/run$I.exit"
  else
    echo "$2" > "$OUTPUT_DIR/run$I.exit"
  fi
}

# One logical run of either cell (a llama-bench run retains its prefill/decode phases).
run_one_cell() {
  CELL_OUT="$1"
  FIRST_SHELL="$2"
  SECOND_SHELL="$3"
  RUN_LABEL="$4"
  OUTPUT_DIR="$CELL_OUT"
  if [ -z "$SECOND_SHELL" ]; then
    run_one_launch "run$I" "$FIRST_SHELL" "$RUN_LABEL"
  else
    run_one_launch "run${I}_p1" "$FIRST_SHELL" "$RUN_LABEL p1 (prefill)"
    EC1="$EC"
    if [ "$LAUNCH_COOLDOWN" -gt 0 ]; then
      say "launch cooldown $LAUNCH_COOLDOWN s"
      sleep "$LAUNCH_COOLDOWN"
    fi
    run_one_launch "run${I}_p2" "$SECOND_SHELL" "$RUN_LABEL p2 (decode)"
    finish_two_launch_run "$EC1" "$EC"
  fi
}

pair_cooldown() {
  if [ "$COOLDOWN" -gt 0 ]; then
    say "cooldown $COOLDOWN s"
    sleep "$COOLDOWN"
  fi
}

run_pair_round() {
  if [ -n "$SHELL_STR2" ] && [ -n "$PAIR_SHELL2" ]; then
    # Both arms prefill before either decodes. Every physical launch has the
    # same cooldown/gates, and each arm's phases have one other-arm launch between them.
    OUTPUT_DIR="$ROOT_OUT/a"
    run_one_launch "run${I}_p1" "$SHELL_STR" "run $I a p1 (prefill)"
    A_EC1="$EC"
    pair_cooldown
    OUTPUT_DIR="$ROOT_OUT/b"
    run_one_launch "run${I}_p1" "$PAIR_SHELL" "run $I b p1 (prefill)"
    B_EC1="$EC"
    pair_cooldown
    OUTPUT_DIR="$ROOT_OUT/a"
    run_one_launch "run${I}_p2" "$SHELL_STR2" "run $I a p2 (decode)"
    finish_two_launch_run "$A_EC1" "$EC"
    pair_cooldown
    OUTPUT_DIR="$ROOT_OUT/b"
    run_one_launch "run${I}_p2" "$PAIR_SHELL2" "run $I b p2 (decode)"
    finish_two_launch_run "$B_EC1" "$EC"
  else
    run_one_cell "$ROOT_OUT/a" "$SHELL_STR" "$SHELL_STR2" "run $I a"
    pair_cooldown
    run_one_cell "$ROOT_OUT/b" "$PAIR_SHELL" "$PAIR_SHELL2" "run $I b"
  fi
}

ROOT_OUT="$OUTPUT_DIR"
LAUNCHES=1
[ -n "$CMD2" ] && LAUNCHES=$((LAUNCHES + 1))
if [ -n "$PAIR_CMD" ]; then
  mkdir -p "$ROOT_OUT/a" "$ROOT_OUT/b"
  LAUNCHES=$((LAUNCHES + 1))
  [ -n "$PAIR_CMD2" ] && LAUNCHES=$((LAUNCHES + 1))
fi
# A planner-budgeted pair already has one 60 s wrapper margin, protected by
# spare(). Prior launches may have spent part of it on wrapper work, so do
# not require another full margin at every round admission. For a smaller
# manually supplied budget, retain the per-round guard.
ROUND_MARGIN=60
if [ -n "$PAIR_CMD" ] && [ "$BUDGET" -ge "$((RUNS * LAUNCHES * (TIMEOUT + COOLDOWN) - COOLDOWN + 60))" ]; then
  ROUND_MARGIN=0
fi
I=1
while [ "$I" -le "$RUNS" ]; do
  NEED=$((TIMEOUT * LAUNCHES + ROUND_MARGIN))
  if [ -n "$PAIR_CMD" ]; then
    NEED=$((NEED + COOLDOWN * (LAUNCHES - 1)))
  elif [ -n "$CMD2" ]; then
    NEED=$((NEED + LAUNCH_COOLDOWN))
  fi
  [ "$I" -gt 1 ] && NEED=$((NEED + COOLDOWN))
  LEFT=$((BUDGET - ($(date +%s) - T0)))
  if [ "$BUDGET" -gt 0 ] && [ "$LEFT" -lt "$NEED" ]; then
    WHY="run $I not started: $LEFT s of the $BUDGET s budget left, $NEED s needed"
    if [ -n "$PAIR_CMD" ]; then
      echo "$WHY" > "$ROOT_OUT/a/run$I.skipped"
      echo "$WHY" > "$ROOT_OUT/b/run$I.skipped"
    else
      echo "$WHY" > "$ROOT_OUT/run$I.skipped"
    fi
    say "run $I not started (budget)"
    break
  fi
  if [ "$I" -gt 1 ] && [ "$COOLDOWN" -gt 0 ]; then
    say "cooldown $COOLDOWN s"
    sleep "$COOLDOWN"
  fi
  if [ -n "$PAIR_CMD" ]; then
    PAIR_REMAINING=$(((RUNS - I + 1) * LAUNCHES))
    run_pair_round
  else
    run_one_cell "$ROOT_OUT" "$SHELL_STR" "$SHELL_STR2" "run $I"
  fi
  I=$((I + 1))
done
OUTPUT_DIR="$ROOT_OUT"

say "all runs finished"
ls -l "$OUTPUT_DIR" | tee -a "$LOG"
exit 0

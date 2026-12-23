#!/system/bin/sh
# why_unit.sh: the launches of `./bench profile` on one Android phone, attached or in a device lab.
# scripts/why_slow/legs.py writes the list of launches; this script runs them in order and keeps what each printed.
#
#   why_unit.sh --output_dir=<dir> --legs=<legs.tsv> [--budget=<s>] [--freq=<samples a second>] [--stack=<bytes>]
#
# legs.tsv, one launch a line, tab separated:
#   name  kind  dir  cool  timeout  mask  env  link  command
#   kind: warm      writes the engine's own caches, not read
#         control   the row's command, no profiling
#         timers    the row's command with the engine's own timers on
#         functions the row's command under simpleperf (stacks of every thread, <freq> times a second)
#   dir: the folder of this engine build; the launch starts there. link: <file>=<name in dir> or -
# Per launch: <name>.log (state before, ===ENGINE_OUTPUT===, what the engine printed, EXIT_CODE=, state after) and, for a
# functions launch, <name>.samples.gz (simpleperf report-sample --protobuf) and <name>.record.txt.
# Android sh (mksh, toybox): no arrays. Always exits 0, so that a lab job still pulls the files.
OUT=""; LEGS=""; BUDGET=0; FREQ=400; STACK=16384
for A in "$@"; do case "$A" in
  --output_dir=*) OUT=${A#*=};; --legs=*) LEGS=${A#*=};; --budget=*) BUDGET=${A#*=};;
  --freq=*) FREQ=${A#*=};; --stack=*) STACK=${A#*=};;
esac; done
[ -n "$OUT" ] && [ -f "$LEGS" ] || { echo "why_unit.sh: --output_dir= and --legs=<file> are needed"; exit 0; }
mkdir -p "$OUT"
T0=$(date +%s); CPUFREQ=/sys/devices/system/cpu/cpufreq; TAB=$(printf '\t')
say() { echo "$(date +%s) $*" >> "$OUT/progress.txt"; }
state() {
  C=""; for P in "$CPUFREQ"/policy*; do M=; H=; read M < "$P/scaling_max_freq"; read H < "$P/cpuinfo_max_freq"; C="$C ${P##*/}=${M:--}/${H:--}"; done 2>/dev/null
  echo "STATE $1 epoch=$(date +%s)$C thermal=$(dumpsys thermalservice 2>/dev/null | grep -m1 'Thermal Status' | tr -cd '0-9')"
}
{ for P in ro.product.model ro.product.device ro.build.version.release ro.soc.model ro.build.fingerprint; do echo "$P: $(getprop $P)"; done
  echo "kernel: $(uname -r)"; echo "simpleperf: $(simpleperf --version 2>&1 | head -1)"; } > "$OUT/unit.txt" 2>&1

# simpleperf asks for this setting; what was found is put back on every way out
HARDEN=$(getprop security.perf_harden)
restore() { [ "$(getprop security.perf_harden)" = "$HARDEN" ] || setprop security.perf_harden "$HARDEN" 2>/dev/null; }
trap restore EXIT
trap 'restore; exit 0' HUP INT TERM
EVENT=""
if cut -f2 "$LEGS" | grep -q '^functions$'; then
  setprop security.perf_harden 0 2>/dev/null; sleep 1
  # time on a CPU, kernel included; then without the kernel; then cycles, where a phone has no clock event for the shell
  for E in cpu-clock cpu-clock:u cpu-cycles:u; do
    if simpleperf record -e $E -f 100 -o "$OUT/try.data" sleep 0.1 > "$OUT/try.txt" 2>&1 && ! grep -q "Can't record kernel" "$OUT/try.txt"; then EVENT=$E; break; fi
  done
  rm -f "$OUT/try.data"
  echo "event: ${EVENT:-none}" >> "$OUT/unit.txt"
fi

while IFS="$TAB" read -r NAME KIND DIR COOL LIMIT MASK ENV LINK CMD <&3; do
  [ -n "$CMD" ] || continue
  NEED=$((COOL + LIMIT))
  if [ "$BUDGET" -gt 0 ] && [ $((BUDGET - ($(date +%s) - T0))) -lt "$NEED" ]; then say "$NAME not started: less than $NEED s of the budget left"; echo "budget" > "$OUT/$NAME.skipped"; continue; fi
  if [ "$KIND" = functions ] && [ -z "$EVENT" ]; then say "$NAME not started: simpleperf records nothing for this user"; echo "simpleperf" > "$OUT/$NAME.skipped"; continue; fi
  cd "$DIR" || { say "$NAME no folder $DIR"; echo "folder" > "$OUT/$NAME.skipped"; continue; }
  chmod 755 ./* 2>/dev/null
  [ "$LINK" = - ] || ln -sf "${LINK%%=*}" "${LINK#*=}"
  [ "$COOL" -gt 0 ] && sleep "$COOL"
  PRE=""; [ "$MASK" = none ] || PRE="taskset $MASK "
  [ "$ENV" = - ] && ENV=""
  LOG="$OUT/$NAME.log"
  { echo "LEG $NAME $KIND"; echo "COMMAND $ENV $PRE$CMD"; state before; } > "$LOG"
  say "$NAME start"
  if [ "$KIND" = functions ]; then
    # the engine writes to its own file, so that simpleperf's lines stay apart
    printf '%s\n' "exec $PRE$CMD > '$DIR/why_out.txt' 2>&1 < /dev/null" > "$DIR/why_run.sh"
    sh -c "$ENV timeout -s INT -k 20 $LIMIT simpleperf record -o '$DIR/why.data' -e $EVENT -f $FREQ --call-graph dwarf,$STACK sh '$DIR/why_run.sh'" > "$OUT/$NAME.record.txt" 2>&1
    EC=$?
  else
    sh -c "$ENV ${PRE}timeout -k 5 $LIMIT $CMD > '$DIR/why_out.txt' 2>&1 < /dev/null"
    EC=$?
  fi
  { echo "===ENGINE_OUTPUT==="; cat "$DIR/why_out.txt"; echo; echo "EXIT_CODE=$EC"; state after; } >> "$LOG"
  if [ "$KIND" = functions ]; then
    # its default leaves out samples whose call chain broke (runs of up to three): their time would look idle
    simpleperf report-sample --protobuf --show-callchain --remove-gaps 0 -i "$DIR/why.data" -o "$OUT/$NAME.samples" >> "$OUT/$NAME.record.txt" 2>&1 ||
      simpleperf report-sample --protobuf --show-callchain -i "$DIR/why.data" -o "$OUT/$NAME.samples" >> "$OUT/$NAME.record.txt" 2>&1
    gzip -f "$OUT/$NAME.samples"
    rm -f "$DIR/why.data" "$DIR/why_run.sh"
  fi
  rm -f "$DIR/why_out.txt"
  say "$NAME end exit=$EC"
done 3< "$LEGS"
say "all launches finished"
exit 0

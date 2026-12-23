#!/system/bin/sh
# turns_unit.sh: several LiteRT-LM builds in turns on ONE phone, the same model file, prompt and command for all of them,
# so that only builds launched minutes apart on one unit are ever compared (scripts/engine_bisect.py). It is the job's
# program on a cloud phone and is started with `adb shell sh` on an attached one.
#   --legs=<kind>:<build>,...   the launches in order. w = writes the build's caches, not counted; m = measured
#   --root=<dir>     one folder per build below it, <dir>/<build>/, with the build's files; each gets its own link to
#                    the model, hence its own caches
#   --model=<file>   the model on the phone            --output_dir=<dir>  what is kept
#   --cool=<s>       rest after each launch            --timeout=<s>       one launch at most
#   --budget=<s>     no launch starts after it         --mask=<hex|none>   taskset mask
#   --capwait=<s>    wait at most this long before a launch for the clock ceilings to be back at the hardware's
#   --fresh=1        delete the build's caches before every measured launch, so that each one builds them
#   --command=...    LAST: the command; @DIR@ is the build's folder, @MODEL@ its link to the model
# Kept: unit.txt (the phone, sha256 of the model and of every build's files), NN-<kind>-<build>.txt per launch (clock
# ceilings before and during it, thermal state, the engine's whole output, the caches after it), progress.txt.
# Changes no setting of the phone. Always exits 0, so that a cloud session pulls what there is.
OUT=""; LEGS=""; ROOT=""; MODEL=""; COOL=45; TIMEOUT=600; BUDGET=3000; MASK=none; CAPWAIT=0; FRESH=0; CMD=""; IN=0; BAD=""
for A in "$@"; do
  # the platform may split the command at its spaces: everything after --command= belongs to it
  [ "$IN" = 1 ] && { CMD="$CMD $A"; continue; }
  case "$A" in
    --output_dir=*) OUT=${A#*=} ;; --legs=*) LEGS=${A#*=} ;; --root=*) ROOT=${A#*=} ;; --model=*) MODEL=${A#*=} ;;
    --cool=*) COOL=${A#*=} ;; --timeout=*) TIMEOUT=${A#*=} ;; --budget=*) BUDGET=${A#*=} ;; --mask=*) MASK=${A#*=} ;;
    --capwait=*) CAPWAIT=${A#*=} ;; --fresh=*) FRESH=${A#*=} ;; --command=*) CMD=${A#*=}; IN=1 ;;
    *) BAD="$BAD $A" ;;
  esac
done
[ -n "$OUT" ] || exit 0
mkdir -p "$OUT"
say() { echo "$(date +%s) $*" >> "$OUT/progress.txt"; }
[ -z "$BAD" ] && [ -n "$LEGS" ] && [ -n "$CMD" ] && [ -f "$MODEL" ] && cd "$ROOT" || { say "not started: arguments$BAD, model $MODEL, root $ROOT"; exit 0; }
FQ=${CPUFREQ_DIR:-/sys/devices/system/cpu/cpufreq}
T0=$(date +%s)
ceilings() { cat $FQ/policy*/scaling_max_freq 2>/dev/null | tr '\n' ' '; }
hardware() { cat $FQ/policy*/cpuinfo_max_freq 2>/dev/null | tr '\n' ' '; }
{
  echo "model: $(getprop ro.product.model)"; echo "device: $(getprop ro.product.device)"
  echo "fingerprint: $(getprop ro.build.fingerprint)"; echo "soc: $(getprop ro.soc.model)"
  echo "model_sha256: $(sha256sum "$MODEL" | cut -d' ' -f1)"; echo "ceilings_hw: $(hardware)"
  echo "legs: $LEGS"; echo "command: $CMD"; echo "cool: $COOL fresh: $FRESH mask: $MASK"
  sha256sum */litert_lm_advanced_main */*.so; grep -m1 Features /proc/cpuinfo; df "$ROOT" | tail -1
} > "$OUT/unit.txt" 2>&1
BASE=$(basename "$MODEL")
for D in */; do
  D=${D%/}
  chmod 755 "$D/litert_lm_advanced_main"
  mkdir -p "$D/models"
  [ -e "$D/models/$BASE" ] || ln -s "$MODEL" "$D/models/$BASE"
done
TASK=""; case "$MASK" in none|"") ;; *) TASK="taskset $MASK" ;; esac
N=0
for L in $(echo "$LEGS" | tr ',' ' '); do
  N=$((N+1)); KIND=${L%%:*}; ARM=${L#*:}; F="$OUT/$(printf %02d $N)-$KIND-$ARM.txt"; DIR="$ROOT/$ARM"
  [ $(( $(date +%s) - T0 )) -gt "$BUDGET" ] && { say "budget of $BUDGET s used: stopped before launch $N $L"; break; }
  [ -d "$DIR" ] || { say "launch $N $L: no such build"; continue; }
  [ "$FRESH" = 1 ] && [ "$KIND" = m ] && find "$DIR/models" -type f -exec rm -f {} \;
  W=0
  while [ "$W" -lt "$CAPWAIT" ] && [ "$(ceilings)" != "$(hardware)" ]; do sleep 5; W=$((W+5)); done
  { echo "LEG $N $KIND $ARM $(date +%s)"; echo "CEIL0 $(ceilings)"; echo "WAITED $W"
    dumpsys battery 2>/dev/null | grep -E "^  (level|temperature|status):"; dumpsys thermalservice 2>/dev/null | grep -m1 "Thermal Status"; } > "$F" 2>&1
  RUN=$(echo "$CMD" | sed -e "s#@DIR@#$DIR#g" -e "s#@MODEL@#$DIR/models/$BASE#g")
  ( cd "$DIR" && LD_LIBRARY_PATH="$DIR" exec timeout -k 5 "$TIMEOUT" $TASK $RUN > "$OUT/run.tmp" 2>&1 < /dev/null ) &
  P=$!; LAST=""
  while kill -0 $P 2>/dev/null; do
    C=$(ceilings); [ "$C" = "$LAST" ] || echo "CEIL $(date +%s) $C" >> "$F"; LAST=$C; sleep 1
  done
  wait $P; echo "EXIT $?" >> "$F"
  { echo "===OUT==="; cat "$OUT/run.tmp"; echo; echo "===AFTER==="; ls -l "$DIR/models"; echo "CEIL1 $(ceilings)"; } >> "$F" 2>&1
  rm -f "$OUT/run.tmp"
  say "launch $N $L $(grep -m1 '^EXIT' "$F")"
  sleep "$COOL"
done
say "end"
exit 0

#!/system/bin/sh
# ddp_cell.sh — one cell, two paired cells or several cells in turns of edge-llm-bench on a Developer
# Device Platform (DDP) unit: the job's androidNativeBinary (android/ddp/run_ddp.py builds the job;
# design: results/raw/2026-10-15-ddp-backend-dev/DESIGN.md). Runs --runs fresh engine processes of one
# command per cell, alternating A B A B for a pair, each inside the adb route's on-device sampler
# shell (android/bench/run_cell.py sampler_shell: the same string, built here from the args),
# and keeps everything under
# --output_dir for the session's pull:
#   provenance.txt    getprop identity, kernel, taskset / timeout paths, argc and every arg, sha256 of
#                     the engine files, the model(s) and the prompt(s) on the unit
#   run<i>.state      before the run: the gate waits, epoch, thermal, mWakefulness, stay-on setting,
#                     dumpsys battery; after it: epoch, thermal, dumpsys battery
#   run<i>.log        the sampler shell's stdout (what run_once's adb call returns): CPUPOLICY / CPUMAX /
#                     VmRSS / VmHWM / RssAnon / RssFile / RssShmem / Cpus_allowed_list lines, ===ENGINE_OUTPUT===, the engine's output,
#                     EXIT_CODE=<n>; run<i>.err its stderr
#   run<i>.exit       the engine's exit code (from EXIT_CODE=; "missing" without one)
#   run<i>.engine.txt the engine's own output file of the run; run<i>_logcat.txt logcat of the run
#   run<i>.skipped    a run not started: the --budget would not hold it
#   for a pair, a/ and b/ contain each cell's run files; provenance and wrapper.log are shared. With --turns every
#   row of the file has such a folder (a/, b/, c/ ...), and turns.sh is kept beside them.
#   wrapper.log       this script's progress lines (the platform keeps no stdout of a native binary)
# Args (key=value; --command= LAST — every argv element after it is joined with one space, so the
# command is the same whether the platform keeps that element whole or splits it at its spaces):
#   --runs=N --cooldown=S --mask=<hex|none> --env=<VAR=value> --binname=<engine tool> --dir=<device dir>
#   --output_dir=<dir> --timeout=<s per run> --thermal_wait=<s> --cpucap_wait=<s> --budget=<s, 0 = none>
#   --cell=<capture stem> [--print_shell=1: print the sampler shell and stop]
#   [--gpu_memory=<rows>: the rows whose GPU memory is read beside VmRSS, by their letters (a = the first): a,c]
#   for a pair: --pair_env=<VAR=value> --pair_binname=<tool> [--pair_err_file=<path>]
#                [--model_links=1: two LiteRT-LM builds of one file; each side build gets links to the models in
#                its own folder, so each build writes and reads its own caches]
#   --turns=<pushed file>: the rows, their commands and the order of their launches come from this file
#                (android/ddp/turns.py writes it), so a command may hold quotes and braces; no command argument then
#                [--wait_total=<s>: all waits for a cool phone and for its clock ceiling together]
#                [--clock_wait=<s> --clock_total=<s> --clock_rows=a,b --clock_held=0:<kHz>,6:<kHz>: for a phone whose clock a lab holds
#                below its maximum all the time. A launch of these rows waits, so long at most, until the ceiling of every CPU policy is
#                back where the lab has held it so far. Once such a wait ends in vain, the highest ceiling that the job has seen counts
#                instead. All these waits together take at most the total]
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
GPU_ROWS=""
CLOCK_WAIT=0
CLOCK_LEFT=0
CLOCK_ROWS=""
CLOCK_HELD=""
FOLLOWS=0
ROW=a
CMD=""
CMD2=""
PAIR_CMD=""
PAIR_CMD2=""
PAIR_ENV=""
PAIR_BINNAME=""
PAIR_ERR_FILE=""
MODEL_LINKS=0
PROMPT_LINKS=0
TURNS=""
WAIT_LEFT=""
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
    --prompt_links=*) PROMPT_LINKS="${ARG#*=}" ;;
    --model_links=*) MODEL_LINKS="${ARG#*=}" ;;
    --turns=*) TURNS="${ARG#*=}" ;;
    --wait_total=*) WAIT_LEFT="${ARG#*=}" ;;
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
    --gpu_memory=*) GPU_ROWS=",${ARG#*=}," ;;
    --clock_wait=*) CLOCK_WAIT="${ARG#*=}" ;;
    --clock_total=*) CLOCK_LEFT="${ARG#*=}" ;;
    --clock_rows=*) CLOCK_ROWS=",${ARG#*=}," ;;
    --clock_held=*) CLOCK_HELD=",${ARG#*=}," ;;
    *) UNKNOWN="$UNKNOWN $ARG" ;;
  esac
done
[ -n "$OUTPUT_DIR" ] || OUTPUT_DIR="$DIR/ddp-out"
[ -n "$LAUNCH_COOLDOWN" ] || LAUNCH_COOLDOWN="$COOLDOWN"

# run_cell.sampler_shell(cmd, binname, f"{DEV_DIR}/run_out.txt", env, taskset_prefix, timeout_prefix),
# piece for piece (android/ddp/selftest.py compares the two strings byte for byte)
TIMEOUT_PREFIX="timeout -k 5 $TIMEOUT "
OUT_FILE="$DIR/run_out.txt"
CPUFREQ=/sys/devices/system/cpu/cpufreq
CPU_HEAD='for p in '"$CPUFREQ"'/policy*; do h=; r=; read h <$p/cpuinfo_max_freq; read r <$p/related_cpus; echo "CPUPOLICY ${p##*/} ${h:--} $r"; done; '
CPU_TICK='c=CPUMAX; for f in '"$CPUFREQ"'/policy*/scaling_max_freq; do m=; read m <$f; c="$c ${m:--}"; done; [ "$c" = "$pc" ] || { echo "$c"; echo "CPUTIME $EPOCHREALTIME"; }; pc=$c; '
RSS_COMMAND="grep -E 'VmRSS|VmHWM|RssAnon|RssFile|RssShmem|Cpus_allowed_list'"
LLAMA_HEAD='bk=; pk=; '
LLAMA_TICK='[ -n "$bk" ] && [ "$bk" = "$pk" ] || { pk=$bk; bk=; for l in $(grep -o '"'/[^ ]*libggml-cpu[^ ]*'"' /proc/$epid/maps 2>/dev/null); do case " $bk" in *" $l "*) ;; *) bk="$bk$l ";; esac; done; [ -z "$bk" ] || [ "$bk" = "$pk" ] || echo "CPUPART $bk"; }; '
# run_cell.start_dir: the flat folder, but a llama.cpp side build's own
start_dir() {
  case "${1%% *}" in
    "LD_LIBRARY_PATH=$DIR"/engines/*-snapdragon/lib|"LD_LIBRARY_PATH=$DIR"/engines/*-snapdragon/lib:*)
      S=${1%% *}; S=${S#*=}; S=${S%%:*}; echo "${S%/lib}/bin" ;;
    "LD_LIBRARY_PATH=$DIR"/engines/*/lib) S=${1%% *}; echo "${S#*=}" ;;
    *) echo "$DIR" ;;
  esac
}
# android/bench/gpu_memory.py TICK, byte for byte (android/ddp/test_ddp_gpu_memory.py; --write there copies it here)
GPU_TICK='[ -n "$gk" ] || { gv=0; gs=0; gi=0; ge=; gk=gpuservice; [ -e /sys/class/kgsl/kgsl-3d0 ] && gk=kgsl; gq() { gn=; { while read -r gx gy gz; do [ "$gx" = VmSize: ] && { gn=$gy; break; }; done </proc/$epid/status; } 2>/dev/null; }; }; gr=; gq; if [ -n "$gn" ]; then gd=$((gn-gv)); if [ ${gd#-} -ge 4096 ]; then gv=$gn; gs=1; gr=change; elif [ $gs = 1 ]; then gs=0; gr=settled; fi; fi; case $gr in change) gl=30;; *) gl=40;; esac; if [ -n "$gr" ] && [ $gi -ge $gl ]; then [ $gr = change ] && [ $gd -lt 0 ] || echo "GPUMEM $gi $gr skipped"; gr=; fi; if [ -n "$gr" ]; then gi=$((gi+1)); g="GPUMEM $gi $gr"; echo "$g start $gk ${EPOCHREALTIME:--}"; if [ $gk = kgsl ]; then ga=; { read -r ga </sys/class/kgsl/kgsl/page_alloc; } 2>/dev/null; echo "$g phone ${ga:--}"; if { read -r gx </proc/$epid/smaps; } 2>/dev/null; then grep -F -A 6 kgsl-3d0 /proc/$epid/smaps 2>/dev/null | awk -v g="$g" '\''$1=="Size:"{s+=$2} $1=="Rss:"{r+=$2} END{printf "%s mapped %.0f %.0f\n",g,s,r}'\''; else echo "$g said /proc/<pid>/smaps cannot be read"; fi; else dumpsys -t 2 gpu --gpumem 2>&1 </dev/null | while read -r gw gx gy gz; do case "$gw $gx" in "Global total:") echo "$g phone $gy";; "Proc $epid") echo "$g proc $gz";; "Proc "*|"Memory snapshot"|" ") ;; *) echo "$g said $gw $gx $gy $gz";; esac; done; fi; if [ $gr = settled ]; then cat /proc/$epid/fdinfo/* 2>/dev/null | awk -v g="$g" '\''$1=="pos:"{i="fd" NR} $1=="ino:"{i=$2} $1=="size:"{s=$2} $1=="exp_name:"{if(!(i in n)){n[i]=1;t+=s}} END{if(NR)printf "%s dmabuf %.0f\n",g,t}'\''; [ $gk = kgsl ] || { gx=$(grep -m 1 -o -E '\''/dev/(mali|dri/renderD)'\'' /proc/$epid/maps 2>/dev/null); case $gx in */renderD) [ -n "$ge" ] || ge=$(getprop ro.hardware.egl 2>/dev/null);; esac; echo "$g node $gx $ge"; }; fi; gq; [ -n "$gn" ] || echo "$g gone"; echo "$g end ${EPOCHREALTIME:--}"; fi; '
# the launch of row $ROW: command, env, binary, stderr file
GPU_STATE_SHELL='gpu_state() { for d in /sys/class/kgsl/kgsl-3d0 /sys/class/misc/mali0/device /sys/class/devfreq/*gpu*; do for f in max_clock_mhz thermal_pwrlevel temp freq_table_mhz gpu_clock_stats time_in_state trans_stat; do [ -r $d/$f ] && while read -r l; do echo "GPUSTATE $1 $f $l"; done < $d/$f; done; done 2> /dev/null; [ -d /sys/class/kgsl/kgsl-3d0 ] || dumpsys -t 2 thermalservice 2> /dev/null | { hal=; while read -r l; do case $l in Current*) hal=1;; *static*) hal=;; Temperature*mType=1,*|CoolingDevice*mType=3,*) [ -z "$hal" ] || echo "GPUSTATE $1 heat $l";; esac; done; }; }; '
BESIDE_READ='beside_list() { ps -A -o PID,UID,PSR,TIME+,NAME 2> /dev/null; }; beside_rows() { case $1 in *[0-9]*) return 0;; *) return 1;; esac; }; beside_start() { local l p x; read -r l < /proc/$$/stat; set -- ${l##*\) }; sid=$4; lt=$EPOCHREALTIME; list=$(beside_list) || list=; gpu_stats=; for p in $(echo "$list" | grep -E "[[](kgsl|gmu|mali|pvr)" | while read -r p x; do echo $p; done); do gpu_stats="$gpu_stats /proc/$p/stat"; done; }; beside_mark() { local now t w own b y p u c m n h v d o; t=$EPOCHREALTIME; now=$(beside_list) || now=; beside_rows "$list" && beside_rows "$now" || { list=$now; lt=$t; return 0; }; own=" $(echo $(ps -s $sid -o PID 2> /dev/null)) "; echo "BESIDE from $lt to $t"; { echo "$list" | grep -vxF -e "$now"; echo =; echo "$now" | grep -vxF -e "$list"; } | { b=; y=0; w=${t%.*}; o=${lt%.*}; w=$((${w:-0} - ${o:-0})); [ $w -ge 10 ] || w=10; while read -r p u c m n; do case $p in =) b=1; continue;; *[!0-9]*|"") continue;; esac; case $n in "[kgsl"*|"[gmu"*|"[mali"*|"[pvr"*) continue;; esac; h=00; case $m in *.*) h=${m#*.}; m=${m%.*};; esac; v=$((${m%:*} * 6000 + 1${m#*:}$h - 10000)); [ -n "$b" ] || { eval "T$p=$v"; continue; }; [ "$p" = "$epid" ] && continue; eval "d=\${T$p:-0}"; [ $d -le $v ] || d=0; d=$((v - d)); o=-; case $own in *" $p "*) o=bench; y=$((y + d));; esac; [ $d -lt $w ] && continue; [ $((u % 100000)) -lt 10000 ] || n="another app"; echo "BESIDE $d $c $o $p $n"; done; echo "BESIDE bench $y"; }; list=$now; lt=$t; }; beside_engine() { local x; read -r x < /proc/$epid/stat || return; set -- ${x##*\) }; x=${x%%\)*}; [ $4 = $sid ] && echo "BESIDEOF $epid ${x#*\(}"; } 2> /dev/null; beside_tick() { local x u n s w q r t o g p l c k f; c=; o=-; g=0; f=0; { read -r x u n s w w q r t w; while read -r k l; do case $k in cpu*) set -- $l 0 0 0 0 0 0 0 0; c="$c ${k#cpu}:$(($1 + $2 + $3 + $6 + $7 + $8))";; *) break;; esac; done; } < /proc/stat; [ -n "$epid" ] && read -r l < /proc/$epid/stat && { set -- ${l##*\) } 0 0 0 0 0 0 0 0 0 0 0 0 0; o=$((${12} + ${13})); f=${10}; }; for p in $gpu_stats; do read -r l < $p && { set -- ${l##*\) } 0 0 0 0 0 0 0 0 0 0 0 0 0; g=$((g + ${12} + ${13})); }; done; echo "BUSY $EPOCHREALTIME $u $n $s $q $r $t $o $g $f$c"; } 2> /dev/null; '
BESIDE_START='epid=; beside_start; beside_tick; '
BESIDE_ENGINE='beside_engine; '
build_shell() {
  ROW_MASK=$MASK
  [ -z "$ARMS" ] || eval "ROW_MASK=\${ARM_${ROW}_MASK:-$MASK}"
  case "$ROW_MASK" in
    none|"") TASKSET_PREFIX="" ;;
    *) TASKSET_PREFIX="taskset $ROW_MASK " ;;
  esac
  case "$GPU_ROWS" in *",$ROW,"*) MEM_TICK=$GPU_TICK ;; *) MEM_TICK= ;; esac
  case "$3" in
    llama-*) PART_HEAD=$LLAMA_HEAD; PART_TICK=$LLAMA_TICK ;;
    *) PART_HEAD=""; PART_TICK="" ;;
  esac
  if [ -z "$4" ]; then
    printf '%s' "${GPU_STATE_SHELL}${BESIDE_READ}gpu_state start; ${BESIDE_START}cd $(start_dir "$2") && $2 $TASKSET_PREFIX$TIMEOUT_PREFIX$1 >$OUT_FILE 2>&1 </dev/null & pid=\$!; $CPU_HEAD${CPU_TICK}sleep 1; epid=\$(pgrep -n -f $3); [ -z \"\$epid\" ] && epid=\$pid; ${BESIDE_ENGINE}sk=; ${PART_HEAD}while kill -0 \$pid 2>/dev/null; do ${PART_TICK}$RSS_COMMAND /proc/\$epid/status 2>/dev/null; ${CPU_TICK}beside_tick; ${MEM_TICK}sleep 0.5; done; wait \$pid; ec=\$?; gpu_state end; beside_mark; echo ===ENGINE_OUTPUT===; cat $OUT_FILE; echo EXIT_CODE=\$ec"
  else
    printf '%s' "${GPU_STATE_SHELL}${BESIDE_READ}gpu_state start; ${BESIDE_START}cd $(start_dir "$2") && $2 $TASKSET_PREFIX$TIMEOUT_PREFIX$1 >$OUT_FILE 2>$4 </dev/null & pid=\$!; $CPU_HEAD${CPU_TICK}sleep 1; epid=\$(pgrep -n -f $3); [ -z \"\$epid\" ] && epid=\$pid; ${BESIDE_ENGINE}sk=; ${PART_HEAD}while kill -0 \$pid 2>/dev/null; do ${PART_TICK}$RSS_COMMAND /proc/\$epid/status 2>/dev/null; ${CPU_TICK}beside_tick; ${MEM_TICK}sleep 0.5; done; wait \$pid; ec=\$?; gpu_state end; beside_mark; echo ===ENGINE_OUTPUT===; cat $OUT_FILE; echo EXIT_CODE=\$ec; echo ===ENGINE_STDERR===; cat $4 2>/dev/null; rm -f $4"
  fi
}
SHELL_STR=$(build_shell "$CMD" "$ENV" "$BINNAME" "$ERR_FILE")
SHELL_STR2=""
[ -n "$CMD2" ] && SHELL_STR2=$(build_shell "$CMD2" "$ENV" "$BINNAME" "$ERR_FILE")

PAIR_SHELL=""
PAIR_SHELL2=""
if [ -n "$PAIR_CMD" ]; then
  ROW=b
  [ -n "$PAIR_ENV" ] || PAIR_ENV="$ENV"
  [ -n "$PAIR_BINNAME" ] || PAIR_BINNAME="$BINNAME"
  PAIR_SHELL=$(build_shell "$PAIR_CMD" "$PAIR_ENV" "$PAIR_BINNAME" "$PAIR_ERR_FILE")
  [ -n "$PAIR_CMD2" ] && PAIR_SHELL2=$(build_shell "$PAIR_CMD2" "$PAIR_ENV" "$PAIR_BINNAME" "$PAIR_ERR_FILE")
fi

ARMS=""
LEGS=""
if [ -n "$TURNS" ] && [ -f "$TURNS" ]; then
  . "$TURNS"
fi

if [ "$PRINT_SHELL" = 1 ]; then
  if [ -n "$TURNS" ]; then
    for A in $ARMS; do
      ROW=$A
      eval "TIMEOUT_PREFIX=\"timeout -k 5 \$ARM_${A}_LIMIT \"; CMD=\$ARM_${A}_CMD; CMD2=\$ARM_${A}_CMD2; ENV=\$ARM_${A}_ENV; BINNAME=\$ARM_${A}_BIN; ERR_FILE=\$ARM_${A}_ERR"
      printf '%s\n' "$(build_shell "$CMD" "$ENV" "$BINNAME" "$ERR_FILE")"
      [ -n "$CMD2" ] && printf '%s\n' "$(build_shell "$CMD2" "$ENV" "$BINNAME" "$ERR_FILE")"
    done
    exit 0
  fi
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
for V in "$RUNS" "$COOLDOWN" "$TIMEOUT" "$THERMAL_WAIT" "$CPUCAP_WAIT" "$CLOCK_WAIT" "$CLOCK_LEFT" "$BUDGET" "${WAIT_LEFT:-0}"; do
  case "$V" in
    ""|*[!0-9]*) BAD="$BAD $V" ;;
  esac
done
if [ -n "$TURNS" ]; then
  [ -n "$LEGS" ] || BAD="$BAD (no launches in $TURNS)"
else
  [ -n "$CMD" ] || BAD="$BAD (no --command)"
  [ -n "$BINNAME" ] || BAD="$BAD (no --binname)"
fi
[ -n "$UNKNOWN" ] && say "unknown args:$UNKNOWN"
if [ -n "$BAD" ]; then
  say "bad args:$BAD — no run started"
  exit 0
fi

# engine files that came as one tar per build (a job may push at most 50 files)
for F in "$DIR"/packs/*.tar; do
  [ -f "$F" ] || continue
  if tar xf "$F" -C "$DIR"; then
    say "unpacked ${F##*/}"
    rm -f "$F"
  else
    say "cannot unpack ${F##*/}"
  fi
done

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
# LiteRT-LM names its caches after the model path it is given (run_cell.side_model_path)
if [ "$MODEL_LINKS" = 1 ]; then
  for D in "$DIR"/engines/*; do
    [ -f "$D/litert_lm_advanced_main" ] || continue
    mkdir -p "$D/models"
    for F in "$DIR"/models/* "$DIR"/models/*/*; do
      [ -f "$F" ] && ln -sf "$F" "$D/models/${F##*/}"
    done
  done
fi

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
  # A diagnostic can split a buffered checksum line if both streams share the file.
  # every engine file record.witness reads: the flat build, a side build's in either layout (above), ExecuTorch's
  sha256sum "$DIR"/litert_lm_main "$DIR"/litert_lm_advanced_main "$DIR"/llama-cli "$DIR"/llama-bench "$DIR"/llama-server "$DIR"/llama_two_pass.sh "$DIR"/*.so "$DIR"/engines/*/bin/* "$DIR"/engines/*/lib/*.so "$DIR"/engines/*/litert_lm_main "$DIR"/engines/*/litert_lm_advanced_main "$DIR"/engines/*/*.so "$DIR"/executorch-*/* "$DIR"/models/* "$DIR"/models/*/* "$DIR"/prompts/* ${TURNS:+"$TURNS"} 2> "$PROV.err"
  cat "$PROV.err"
  rm -f "$PROV.err"
} > "$PROV"
[ -n "$TURNS" ] && cp "$TURNS" "$OUTPUT_DIR/turns.sh"
say "provenance written"

# Match run_cell.prompt_model_path, after hashing the original file once.
if [ "$PROMPT_LINKS" = 1 ]; then
  for F in "$DIR"/models/* "$DIR"/engines/*/models/*; do
    [ -f "$F" ] && ln -s "$F" "${F}_prompt-text.litertlm"
  done
fi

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

# --clock_wait: CLOCK_LOW = the policies whose ceiling is, by more than 2 % of the policy's maximum, below the higher of two: where the
# lab has held it (CLOCK_HELD), and the highest that this job has seen (CLOCK_TOP_<n>). Not in a subshell: it keeps what it saw
clock_low() {
  CLOCK_LOW=""
  for P in "$CPUFREQ"/policy*; do
    H=
    M=
    read H 2>/dev/null <"$P/cpuinfo_max_freq"
    read M 2>/dev/null <"$P/scaling_max_freq"
    case "$H" in ""|*[!0-9]*) continue ;; esac
    case "$M" in ""|*[!0-9]*) continue ;; esac
    N=${P##*/policy}
    eval "TOP=\${CLOCK_TOP_$N:-0}"
    if [ "$M" -gt "$TOP" ]; then
      TOP=$M
      eval "CLOCK_TOP_$N=$M"
    fi
    case "$CLOCK_HELD" in
      *",$N:"*)
        HELD=${CLOCK_HELD#*",$N:"}
        HELD=${HELD%%,*}
        [ "$HELD" -gt "$TOP" ] && [ "$HELD" -le "$H" ] && TOP=$HELD       # above the phone's own maximum: not meant for this one
        ;;
    esac
    if [ $(( (TOP - M) * 100 )) -gt $((H * 2)) ]; then
      CLOCK_LOW="$CLOCK_LOW ${P##*/} $M/$TOP"
    fi
  done
}

# until no policy is low, polled every 5 s for at most $1 s
wait_clock() {
  LW0=$(date +%s)
  CLOCK_BACK=1
  while :; do
    clock_low
    [ -z "$CLOCK_LOW" ] && break
    NOW=$(date +%s)
    if [ $((NOW - LW0)) -ge "$1" ]; then
      CLOCK_BACK=0
      CLOCK_HELD=""     # the lab may hold it lower now
      break
    fi
    W=$(($1 - (NOW - LW0)))
    [ "$W" -gt 5 ] && W=5
    sleep "$W"
  done
  CLOCK_WAITED=$(($(date +%s) - LW0))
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

# the seconds left for a wait of at most $1 s once this launch, all reserved launches/cooldowns
# and the wrapper's 60 s margin are kept back; $2 = what the job has left for such waits, "" = no limit
RESERVE=0
PAIR_REMAINING=0
spare() {
  MOST="$1"
  [ -n "$2" ] && [ "$2" -lt "$MOST" ] && MOST="$2"
  if [ "$BUDGET" -gt 0 ]; then
    S=$((BUDGET - ($(date +%s) - T0) - TIMEOUT - 60 - RESERVE))
    [ "$S" -lt 0 ] && S=0
    [ "$S" -lt "$MOST" ] && echo "$S" && return
  fi
  echo "$MOST"
}

# --wait_total: what the last wait took is gone for the rest of the job
wait_used() {
  [ -n "$WAIT_LEFT" ] || return 0
  WAIT_LEFT=$((WAIT_LEFT - $1))
  [ "$WAIT_LEFT" -ge 0 ] || WAIT_LEFT=0
}

run_one_launch() {
  STEM="$1"
  SH="$2"
  LABEL="$3"
  if [ "$PAIR_REMAINING" -gt 0 ]; then
    PAIR_REMAINING=$((PAIR_REMAINING - 1))
    RESERVE=$((PAIR_REMAINING * (TIMEOUT + COOLDOWN)))
  fi
  CLOCKED=""
  if [ "$FOLLOWS" = 1 ]; then       # the second program of one run in turns: it starts at once, whatever the first one did to the phone
    gate_thermal 0
    wait_cpucap 0
  else
    gate_thermal "$(spare "$THERMAL_WAIT" "$WAIT_LEFT")"
    wait_used "$GATE_WAITED"
    wait_cpucap "$(spare "$CPUCAP_WAIT" "$WAIT_LEFT")"
    wait_used "$CAP_WAITED"
    if [ "$CLOCK_WAIT" -gt 0 ]; then
      clock_low
      case "$CLOCK_ROWS" in
        *",$A,"*)
          CLOCKED=1
          wait_clock "$(spare "$CLOCK_WAIT" "$CLOCK_LEFT")"
          CLOCK_LEFT=$((CLOCK_LEFT - CLOCK_WAITED))
          [ "$CLOCK_LEFT" -ge 0 ] || CLOCK_LEFT=0
          ;;
      esac
    fi
  fi
  ST="$OUTPUT_DIR/${STEM}.state"
  {
    echo "run=$I"
    [ -n "$TURNS" ] && echo "leg=$LEG_NO" && echo "rest_before_s=$REST" && echo "after=$AFTER"
    [ -n "$CLOCKED" ] && echo "clock_waited_s=$CLOCK_WAITED" && echo "clock_back=$CLOCK_BACK" && echo "clock_low=$CLOCK_LOW"
    echo "thermal_gate_waited_s=$GATE_WAITED"
    echo "thermal_gate_timed_out=$GATE_TIMED_OUT"
    echo "cpucap_waited_s=$CAP_WAITED"
    echo "cpucap_timed_out=$CAP_TIMED_OUT"
    echo "cpucap_caps=$CAP_LAST"
    state_block start
  } > "$ST"
  logcat -c 2>/dev/null
  say "$LABEL start"
  L0=$(date +%s)
  sh -c "$SH" > "$OUTPUT_DIR/${STEM}.log" 2> "$OUTPUT_DIR/${STEM}.err"
  TOOK=$(($(date +%s) - L0))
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

# the time limit of one launch of --turns, never past the job's budget, then its sampler shell in SH
turn_shell() {
  ROW=$A
  eval "TIMEOUT=\$ARM_${A}_LIMIT"
  if [ "$BUDGET" -gt 0 ]; then
    FIT=$((BUDGET - ($(date +%s) - T0) - ${WAIT_LEFT:-0} - CLOCK_LEFT - 20))
    [ "$FIT" -lt 30 ] && FIT=30
    [ "$FIT" -lt "$TIMEOUT" ] && TIMEOUT=$FIT
  fi
  TIMEOUT_PREFIX="timeout -k 5 $TIMEOUT "
  SH=$(build_shell "$1" "$ENV" "$BINNAME" "$ERR_FILE")
}

# --turns: the rows of the pushed file, in its order. A round starts only when the time left holds all of it, so
# every row keeps the same number of runs. A row that hit its time limit, or that failed twice in a row, is not
# started again: its reason goes to run<i>.skipped, and the other rows go on.
run_turns() {
  for A in $ARMS; do
    mkdir -p "$ROOT_OUT/$A"
    eval "GONE_$A=; FAILS_$A=0; RUN_$A=0"
  done
  ROUND=0
  STOP=""
  LEG_NO=0
  REST=0
  AFTER=""
  for LEG in $LEGS; do
    A=${LEG#*:}
    LEG_NO=$((LEG_NO + 1))
    eval "RUN_$A=\$((RUN_$A + 1)); I=\$RUN_$A"     # a row may join in a later round
    OUTPUT_DIR="$ROOT_OUT/$A"
    if [ "${LEG%%:*}" != "$ROUND" ]; then
      ROUND=${LEG%%:*}
      NEED=0
      for L in $LEGS; do
        [ "${L%%:*}" = "$ROUND" ] && eval "NEED=\$((NEED + ARM_${L#*:}_NEED))"
      done
      LEFT=$((BUDGET - ($(date +%s) - T0)))
      if [ -z "$STOP" ] && [ "$BUDGET" -gt 0 ] && [ "$LEFT" -lt "$NEED" ]; then
        STOP="round $ROUND not started: $LEFT s of the $BUDGET s budget left, $NEED s needed"
        say "$STOP"
      fi
    fi
    eval "WHY=\$GONE_$A"
    [ -n "$STOP" ] && WHY="$STOP"
    if [ -n "$WHY" ]; then
      echo "$WHY" > "$OUTPUT_DIR/run$I.skipped"
      continue
    fi
    [ "$REST" -gt 0 ] && sleep "$REST"
    eval "ENV=\$ARM_${A}_ENV; BINNAME=\$ARM_${A}_BIN; ERR_FILE=\$ARM_${A}_ERR; CMD=\$ARM_${A}_CMD; CMD2=\$ARM_${A}_CMD2"
    turn_shell "$CMD"
    if [ -z "$CMD2" ]; then
      run_one_launch "run$I" "$SH" "run $I $A"
      RC=$EC
    else
      run_one_launch "run${I}_p1" "$SH" "run $I $A p1 (prefill)"
      RC=$EC
      if [ "$TOOK" -lt "$TIMEOUT" ]; then
        REST=0
        turn_shell "$CMD2"
        FOLLOWS=1
        run_one_launch "run${I}_p2" "$SH" "run $I $A p2 (decode)"
        FOLLOWS=0
        finish_two_launch_run "$RC" "$EC"
        [ "$RC" = 0 ] && RC=$EC
      fi
    fi
    eval "REST=\$ARM_${A}_REST"
    AFTER=$A
    if [ "$RC" = 0 ]; then
      eval "FAILS_$A=0"
    elif [ "$TOOK" -ge "$TIMEOUT" ]; then
      eval "GONE_$A=\"run $I was stopped at its time limit of $TIMEOUT s\""
      [ -f "$OUTPUT_DIR/run$I.log" ] || echo "run $I was stopped at its time limit of $TIMEOUT s" > "$OUTPUT_DIR/run$I.skipped"
    else
      eval "FAILS_$A=\$((FAILS_$A + 1)); FAILED=\$FAILS_$A"
      [ "$FAILED" -ge 2 ] && eval "GONE_$A=\"two runs in a row failed, the last with exit code $RC\""
    fi
  done
}

ROOT_OUT="$OUTPUT_DIR"
if [ -n "$TURNS" ]; then
  run_turns
  RUNS=0
fi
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

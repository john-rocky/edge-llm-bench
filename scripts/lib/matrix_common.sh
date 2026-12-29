# Shared cell-file parsing for the matrix runners (sourced, not executed).
# Grammar: matrices/README.md — "<platform> <runtime> <model-id> <task> [k=v ...]".
#
# Usage pattern (see scripts/bench_matrix_mac.sh):
#   source "$REPO/scripts/lib/matrix_common.sh"
#   cells_for ios "$CELLS_FILE" | while read -r rt mid task rest; do
#     runs="$(cell_opt runs 4 $rest)"
#     ...
#   done
#
# cells_for strips comments/blanks, filters to one platform, drops the platform
# column, SKIPS exclude=/manual= cells (logging them to stderr so the runner can
# tee into SKIPPED.txt), and orders anchor=1 cells first (file order otherwise).

# cells_for <platform> <file...>  -> lines "<runtime> <model-id> <task> [k=v ...]"
cells_for() {
  local plat="$1"; shift
  awk -v plat="$plat" '
    { sub(/#.*/, "") }
    NF == 0 { next }
    $1 != plat { next }
    {
      excl = ""; manual = 0; anchor = 0
      for (i = 5; i <= NF; i++) {
        if ($i ~ /^exclude=/) excl = substr($i, 9)
        if ($i == "manual=1") manual = 1
        if ($i == "anchor=1") anchor = 1
      }
      line = $2; for (i = 3; i <= NF; i++) line = line " " $i
      if (excl != "") { print "CELL_SKIP " $2 " " $3 " " $4 " reason=" excl > "/dev/stderr"; next }
      if (manual)     { print "CELL_SKIP " $2 " " $3 " " $4 " reason=manual" > "/dev/stderr"; next }
      if (anchor) print "0 " line; else print "1 " line
    }
  ' "$@" | sort -s -k1,1n | cut -d' ' -f2-
}

# cell_opt <key> <default> [k=v ...]  -> value of key, or default
cell_opt() {
  local key="$1" def="$2" kv; shift 2
  for kv in "$@"; do
    case "$kv" in "$key="*) printf '%s\n' "${kv#*=}"; return ;; esac
  done
  printf '%s\n' "$def"
}

drafter_args(){ # Append the Swift program's options to extra.
  if [ -n "$drafter" ] && [ "$rt" = mlx-swift ]; then
    extra+=(--mlx-drafter "$drafter" --mlx-drafter-model "$drafter_file")
  elif [ -n "$drafter" ]; then
    extra+=(--litert-drafter "$drafter")
  fi
}

plan_launches(){ # [iphone] Read cell_lines and rounds, fill at, in_round and labels in the caller.
  # The launches in their order: a round and a row each. Rows in turns (turns=<label>, 2026-12-23): neighbouring rows with
  # one label run forwards and then backwards, A B C, C B A: two launches a row, none of them always behind the same other
  # one. The rest of the list runs once. With ROUNDS > 1 the whole list already runs so, and the label changes nothing.
  local -a opts=()
  local k last idx round n=${#cell_lines[@]}
  if [ "$rounds" -eq 1 ]; then
    if [ "${1:-}" = iphone ]; then
      local label
      while IFS= read -r label; do labels+=("$label"); done < <(
        printf '%s\n' ${cell_lines[@]+"${cell_lines[@]}"} | python3 -c '
import sys
sys.path.insert(0, sys.argv[1])
from validate_cells import iphone_turns, parse_line
for label in iphone_turns([parse_line("ios " + line.strip())[1:] for line in sys.stdin if line.strip()]):
    print(label or "")
' "$REPO/scripts")
    else
      for ((k = 0; k < n; k++)); do
        read -r -a opts <<<"${cell_lines[$k]}"
        labels+=("$(cell_opt turns "" "${opts[@]}")")
      done
    fi
    for ((k = 0; k < n; k = last + 1)); do
      last=$k
      while [ -n "${labels[$k]}" ] && [ $((last + 1)) -lt "$n" ] && [ "${labels[$((last + 1))]}" = "${labels[$k]}" ]; do
        last=$((last + 1))
      done
      for ((idx = k; idx <= last; idx++)); do at+=("$idx"); in_round+=(1); done
      [ "$last" -gt "$k" ] || continue
      # Only yardstick pairs need the pinned launch first on the return. Separate packages take turns as usual.
      for ((idx = last; idx >= k; idx--)); do
        case "${cell_lines[$idx]}" in
          litert-lm\ *" beside="*|llama.cpp\ *" beside="*|mlx-swift\ *" beside="*)
            if [ "$idx" -gt "$k" ]; then
              at+=("$((idx - 1))" "$idx"); in_round+=(2 2)
              idx=$((idx - 1))
              continue
            fi ;;
        esac
        at+=("$idx"); in_round+=(2)
      done
      [ "${DRY_RUN:-0}" = 1 ] && continue
      log "TURNS ${labels[$k]}: $((last - k + 1)) rows, forwards and then backwards"
      echo "turns: ${labels[$k]} rows=$((last - k + 1)) launches-per-row=2 gate=off" >> "$OUT/session_provenance.txt"
    done
  else
    for ((round = 1; round <= rounds; round++)); do
      for ((k = 0; k < n; k++)); do
        idx=$k
        [ "$alternate" = 1 ] && [ $((round % 2)) -eq 0 ] && idx=$((n - 1 - k))
        at+=("$idx"); in_round+=("$round")
      done
    done
  fi
}

#!/bin/bash
# Check weekly Mac measurement inputs before starting a session.
# Run each ExecuTorch cell (pinned and beside=<tag>) through scripts/executorch_mac.py --dry-run,
# using the runner's environment for beside builds. Missing inputs or runner builds would leave
# incomplete results that cannot be posted. Exit 75 indicates missing staged inputs.
#   inputs_check.sh <worktree> <cells file, relative to it>    exit 0 all present; 3 something missing (listed)
set -u
W=${1:?worktree}; C=${2:?cells file}
cd "$W" || exit 2
[ -f "$C" ] || { echo "MISSING cells file $C"; exit 3; }
ETPY=${ET_PYTHON:-python3}; miss=0; n=0
tmp=$(mktemp -d)
while IFS= read -r line; do
  set -- $line
  [ "${1:-}" = mac ] && [ "${2:-}" = executorch ] || continue
  mid=$3; task=$4; shift 4
  file= recipe= backend= ctx= beside=
  for kv in "$@"; do case "$kv" in
    file=*) file=${kv#file=} ;; recipe=*) recipe=${kv#recipe=} ;; backend=*) backend=${kv#backend=} ;;
    context-tokens=*) ctx=${kv#context-tokens=} ;; beside=*) beside=${kv#beside=} ;;
    exclude=*|manual=1) continue 2 ;;
  esac; done
  n=$((n + 1))
  args=(--model-id "$mid" --file "$file" --recipe "$recipe" --backend "$backend" --task "$task" --runs 1
        --output "$tmp/x.jsonl" --dry-run)
  [ -n "$ctx" ] && args+=(--context-tokens "$ctx")
  if [ -n "$beside" ]; then
    out=$(BENCH_EXECUTORCH_TAG="$beside" BENCH_EXECUTORCH_BESIDE="$beside" BENCH_EXTRA_PINS="${BENCH_EXTRA_PINS:-$W/ops/beside-pins.json}" \
          "$ETPY" scripts/executorch_mac.py "${args[@]}" 2>&1); rc=$?
  else
    out=$("$ETPY" scripts/executorch_mac.py "${args[@]}" 2>&1); rc=$?
  fi
  # the dry run exits 0 with "binarySha256": "missing" when the runner build is absent
  if [ "$rc" = 0 ] && printf '%s' "$out" | grep -q '"binarySha256": "missing"'; then rc=75; out="runner missing: $(printf '%s' "$out" | grep -o '"binary": "[^"]*"' | head -1)"; fi
  if [ "$rc" != 0 ]; then
    miss=$((miss + 1)); echo "MISSING executorch $mid $task backend=$backend${beside:+ beside=$beside} (rc $rc): $(printf '%s' "$out" | tail -1 | cut -c1-160)"
  fi
done < <(grep -v '^[[:space:]]*\(#\|$\)' "$C")
rm -rf "$tmp"
echo "inputs: $n executorch lines checked, $miss missing ($C)"
[ "$miss" = 0 ] || exit 3

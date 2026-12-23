#!/usr/bin/env bash
# The function names of a stripped runner, as a file to keep beside the release: address, size, type and name of each
# function. With it, the addresses a sampling profiler sees in the published binary have names (./bench profile).
#
#   android/scripts/runner_symbols.sh <the runner's CMake build directory> <runner> <the NDK's llvm bin directory> <out.txt.gz>
#
# The runner itself stays as it is: its own link command (CMake's Makefile generator keeps it in link.txt) runs once more
# without -s, into a temporary file. The names are written only if the code of the two is the same bytes at the same address.
set -euo pipefail

DIR="$(cd "${1:?build directory}" && pwd -P)"; NAME="${2:?runner}"; LLVM="${3:?llvm bin directory}"; OUT="${4:?output}"
LINK="$DIR/CMakeFiles/$NAME.dir/link.txt"
[[ -f "$LINK" ]] || { echo "ERROR: no $LINK (CMake's Makefile generator writes it)" >&2; exit 1; }
COMMAND="$(cat "$LINK")"
[[ "$COMMAND" == *" -o $NAME "* ]] || { echo "ERROR: $LINK does not link '-o $NAME'" >&2; exit 1; }
WORK="$(mktemp -d)"; trap 'rm -rf "${WORK:?}"' EXIT

COMMAND="${COMMAND/ -o $NAME / -o \"$WORK/named\" }"
COMMAND="${COMMAND// -Wl,-s / }"; COMMAND="${COMMAND// -Xlinker -s / }"  # how CMake writes LINKER:-s depends on the compiler
(cd "$DIR" && eval "$COMMAND")

code() {  # address and size of .text; its bytes go to $2
  "$LLVM/llvm-objcopy" --dump-section ".text=$2" "$1" /dev/null
  "$LLVM/llvm-readelf" -S -W "$1" | sed -n 's/^ *\[ *[0-9]*\] \.text  *PROGBITS  *\([0-9a-f]*\) [0-9a-f]* \([0-9a-f]*\) .*/\1 \2/p'
}
A="$(code "$DIR/$NAME" "$WORK/a")"; B="$(code "$WORK/named" "$WORK/b")"
[[ -n "$A" && "$A" == "$B" ]] && cmp -s "$WORK/a" "$WORK/b" || {
  echo "ERROR: linked without -s, $NAME has other code (.text '$A' and '$B'): its names would not fit the runner" >&2; exit 1; }

"$LLVM/llvm-nm" --defined-only --numeric-sort --print-size --demangle "$WORK/named" > "$WORK/all"
grep -E '^[0-9a-f]+ [0-9a-f]+ [TtWw] ' "$WORK/all" > "$WORK/functions" || { echo "ERROR: $NAME linked without -s has no function names" >&2; exit 1; }
SHA="$(shasum -a 256 "$DIR/$NAME" | cut -d' ' -f1)"
mkdir -p "$(dirname "$OUT")"
{ echo "# $NAME sha256 $SHA: address, size, type and name of its functions"; cat "$WORK/functions"; } | gzip -n -9 > "$OUT"
echo "== $NAME: $(wc -l < "$WORK/functions" | tr -d ' ') function names -> $OUT"

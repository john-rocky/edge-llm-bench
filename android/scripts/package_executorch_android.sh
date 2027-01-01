#!/usr/bin/env bash
# Package the XNNPACK runners, build metadata, checksums and notices. Linux (GNU tar). Never publishes.
#
#   ET_RUNNERS="llama_main gemma4_e2e_runner et_native_bench" BENCH_BIN_ROOT=<build root>/bin ET_SRC=<build root>/src/executorch \
#     android/scripts/build_executorch_llama_main.sh
#   android/scripts/package_executorch_android.sh <build root> <ndk directory>      # writes <build root>/pkg-executorch-v1.6.0/
#
# The runners are published without function names. The build keeps those in executorch-<tag>-symbols/, and they become a
# second archive, -symbols.tar.gz, so that a profile of a published runner can be read later. A build that kept none is
# packed without it, and the script says so.
#
# Use a neutral build root such as /var/tmp/et-v1.6.0 (__FILE__ paths end up in the runners) and build from a checkout
# of this repository at <build root>/bench.
set -euo pipefail
umask 022
export GIT_OPTIONAL_LOCKS=0
TAG=v1.6.0 COMMIT=4776f71b6f0daa5dfc7d758d5836fc1cc0d40154
R=$(cd "${1:?build root}" && pwd -P); NDK=$(cd "${2:?ndk directory}" && pwd -P)
PINS=$(cd "$(dirname "$0")/.." && pwd -P)/engine-pins.json
if [[ $# == 5 && "$3" != "$TAG" ]]; then
  TAG=${3:?tag} COMMIT=${4:?commit} PINS=${5:?staged pins}
fi
N=executorch-$TAG-android-arm64-xnnpack; OUT=$R/pkg-executorch-$TAG
RUNNERS=(llama_main gemma4_e2e_runner et_native_bench)
if [[ "$TAG" != v1.6.0 ]]; then
  for runner in et_llama_passes et_gemma4_passes; do
    if [[ -f "$R/bin/executorch-$TAG/$runner" ]]; then RUNNERS+=("$runner"); fi
  done
fi
(cd "$R/bin/executorch-$TAG" && sha256sum --strict --quiet -c SHA256SUMS)
S=$(mktemp -d "$R/pack.XXXXXX"); trap 'rm -rf "$S"' EXIT; P=$S/$N; install -d -m 755 "$P"
PACKER=$(cd "$(dirname "$0")/../../scripts/executorch" && pwd -P)/release_package.py
python3 -I "$PACKER" android "$R" "$NDK" "$P" "$PINS" "$TAG" "$COMMIT" "${RUNNERS[@]}"
chmod 644 "$P"/*.json "$P"/*.txt
(cd "$P" && sha256sum BUILD_INFO.json NOTICE.txt THIRD_PARTY_LICENSES.txt "${RUNNERS[@]}" > SHA256SUMS && chmod 644 SHA256SUMS)
mkdir -p "$OUT"
unset TAR_OPTIONS GZIP
pack() {  # one folder of $S -> $OUT/<folder>.tar.gz, the same bytes on every run
  LC_ALL=C tar --format=gnu --sort=name --owner=0 --group=0 --numeric-owner --mtime=@0 -C "$S" -cf - "$1" |
    gzip -n -6 > "$OUT/$1.tar.gz"
  (cd "$OUT" && sha256sum "$1.tar.gz" | tee "$1.tar.gz.sha256")
}
pack "$N"

NAMES=$R/bin/executorch-$TAG-symbols
if [[ ! -d "$NAMES" ]]; then
  echo "WARN: no $NAMES: this build kept no function names, so profiles of these runners will show addresses only"
  exit 0
fi
install -d -m 755 "$S/$N-symbols"
for runner in "${RUNNERS[@]}"; do
  sha=$(sha256sum "$P/$runner" | cut -d' ' -f1)
  gzip -dc "$NAMES/$runner.symbols.txt.gz" > "$S/$N-symbols/$runner.symbols.txt"
  [[ "$(sed -n 1p "$S/$N-symbols/$runner.symbols.txt")" == "# $runner sha256 $sha: "* ]] || {
    echo "ERROR: $NAMES/$runner.symbols.txt.gz belongs to another build of $runner" >&2; exit 1; }
done
chmod 644 "$S/$N-symbols"/*.txt
pack "$N-symbols"

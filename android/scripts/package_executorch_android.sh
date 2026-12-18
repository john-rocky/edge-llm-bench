#!/usr/bin/env bash
# Package three XNNPACK runners, build metadata, checksums and notices. Linux (GNU tar). Never publishes.
#
#   ET_RUNNERS="llama_main gemma4_e2e_runner et_native_bench" BENCH_BIN_ROOT=<build root>/bin ET_SRC=<build root>/src/executorch \
#     android/scripts/build_executorch_llama_main.sh
#   android/scripts/package_executorch_android.sh <build root> <ndk directory>      # writes <build root>/pkg-executorch-v1.5.1/
#
# Use a neutral build root such as /var/tmp/et-v1.5.1 (__FILE__ paths end up in the runners) and build from a checkout
# of this repository at <build root>/bench.
set -euo pipefail
umask 022
export GIT_OPTIONAL_LOCKS=0
TAG=v1.5.1 COMMIT=3b60683923245cf472b7323426920e15623ba361
R=$(cd "${1:?build root}" && pwd -P); NDK=$(cd "${2:?ndk directory}" && pwd -P)
PINS=$(cd "$(dirname "$0")/.." && pwd -P)/engine-pins.json
N=executorch-$TAG-android-arm64-xnnpack; OUT=$R/pkg-executorch-$TAG
RUNNERS=(llama_main gemma4_e2e_runner et_native_bench)
(cd "$R/bin/executorch-$TAG" && sha256sum --strict --quiet -c SHA256SUMS)
S=$(mktemp -d "$R/pack.XXXXXX"); trap 'rm -rf "$S"' EXIT; P=$S/$N; install -d -m 755 "$P"
PACKER=$(cd "$(dirname "$0")/../../scripts/executorch" && pwd -P)/release_package.py
python3 -I "$PACKER" android "$R" "$NDK" "$P" "$PINS" "$TAG" "$COMMIT" "${RUNNERS[@]}"
chmod 644 "$P"/*.json "$P"/*.txt
(cd "$P" && sha256sum BUILD_INFO.json NOTICE.txt THIRD_PARTY_LICENSES.txt "${RUNNERS[@]}" > SHA256SUMS && chmod 644 SHA256SUMS)
mkdir -p "$OUT"
unset TAR_OPTIONS GZIP
LC_ALL=C tar --format=gnu --sort=name --owner=0 --group=0 --numeric-owner --mtime=@0 -C "$S" -cf - "$N" |
  gzip -n -6 > "$OUT/$N.tar.gz"
(cd "$OUT" && sha256sum "$N.tar.gz" | tee "$N.tar.gz.sha256")

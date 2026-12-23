#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/release_common.sh"

setup_environment
release_python inside "$RUN" "$RESULTS/build-witness.json" "$RUN/exports/latest-archive.txt"
bench_commit="$(cat "$STAGE/.bench-commit")"
git -C "$SRC" merge-base --is-ancestor "$bench_commit" HEAD ||
    die "The build commit is not an ancestor of the script checkout."
build_date="$(sed -n 's/^Build date: //p' "$RESULTS/build-info.txt")"
[[ "$build_date" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ ]] || die "Missing UTC build date."
prefix="${build_date//-/}-yardstick-${bench_commit:0:12}-llama_${LLAMA_TAG}-${LITERT_TAG}"
staging="$(mktemp -d "$CACHE/package.XXXXXXXX")"
bundle="$staging/payload"
mkdir "$bundle"
release_python stage-bundle "$RUN" "$bundle" 2>&1 | tee "$RESULTS/package.log"
pack_notices "$bundle" "LICENSES-${bench_commit:0:8}.txt" \
    "LiteRT-LM=$LITERT_ZIPS_TAG" "llama.cpp and ggml=$LLAMA_TAG" "mlx-swift=$MLX_VERSION" \
    "mlx-swift-lm=$MLX_LM_REV" "coreai-models=$COREAI_REV" 2>&1 | tee -a "$RESULTS/package.log"
release_python write-manifest "$RUN" "$bundle" "$bench_commit" "$LLAMA_TAG" "$LITERT_TAG"

manifest_sum="$(sha256 "$bundle/BUNDLE.sha256")"
bundle_name="$prefix-${manifest_sum:0:12}"
mv "$bundle" "$staging/$bundle_name"
bundle="$staging/$bundle_name"
archive_tmp="$staging/$bundle_name.tar.gz"
release_python archive "$bundle" "$archive_tmp"
archive_sum="$(sha256 "$archive_tmp")"
archive="$RUN/exports/$bundle_name.tar.gz"
if [[ -e "$archive" ]]; then
    cmp "$archive_tmp" "$archive" || die "An archive with this content name already has different bytes."
else
    mv "$archive_tmp" "$archive"
fi
( cd "$RUN/exports" && shasum -a 256 "$(basename "$archive")" ) > "$archive.sha256"
printf '%s\n' "$archive" > "$RUN/exports/latest-archive.txt"
printf 'Archive %s\nSHA-256 %s\nBytes %s\nBUNDLE.sha256 SHA-256 %s\n' \
    "$archive" "$archive_sum" "$(stat -f '%z' "$archive")" "$manifest_sum"

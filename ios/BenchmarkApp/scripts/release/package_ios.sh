#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/ios_common.sh"

setup_ios_release
ios_select_commit
[[ "$(cat "$RESULTS/ios/built-commit")" = "$bench_commit" ]] ||
    die "Run build_release_ios.sh for this bench commit first."
rm -f "$RUN/exports/latest-ios-archive.txt"
staging="$(mktemp -d "$CACHE/ios-package.XXXXXXXX")"
bundle="$staging/payload"
mkdir "$bundle"
developer_dir="${DEVELOPER_DIR:-$(/usr/bin/xcode-select -p)}"
for engine in "${IOS_ENGINES[@]}"; do
    ios_engine "$engine"
    release_python ios-package-pair "$pair" "$bundle/$engine"
    release_python ios-check-test-zip "$bundle/$engine/BenchmarkAppDDPTests.zip" \
        "$RUN" "$SRC" "${HOME:?}" "$developer_dir"
done
pack_notices "$bundle" "LICENSES-ios-${bench_commit:0:8}.txt" \
    "LiteRT-LM=$LITERT_ZIPS_TAG" "llama.cpp and ggml=$LLAMA_TAG" "mlx-swift=$MLX_VERSION" \
    "mlx-swift-lm=$MLX_LM_REV"
release_python ios-write-manifest "$bundle"
build_date="$(/usr/bin/python3 -I -B -c 'import json,sys; print(json.load(open(sys.argv[1]))["context"]["date"])' "$bundle/litert/BUILD_INFO")"
[[ "$build_date" =~ ^[0-9]{8}$ ]] || die "Missing UTC build date."
manifest_sum="$(sha256 "$bundle/BUNDLE.sha256")"
bundle_name="$build_date-yardstick-ios-${bench_commit:0:12}-litert_llamacpp_mlx-${manifest_sum:0:12}"
mv "$bundle" "$staging/$bundle_name"
bundle="$staging/$bundle_name"
release_python ios-check-manifest "$bundle" "$IOS_MIN" "$IOS_SIGNER" "$LLAMA_TAG" "$LITERT_TAG" \
    "$LITERT_REV" "$LITERT_ZIPS_TAG" "$LITERT_IOS_SUM" "$MLX_VERSION" "$MLX_REV" "$MLX_LM_REV"
archive_tmp="$staging/$bundle_name.tar.gz"
archive="$RUN/exports/$bundle_name.tar.gz"
release_python inside "$RUN" "$archive" "$archive.sha256"
release_python archive "$bundle" "$archive_tmp"
if [[ -e "$archive" ]]; then
    cmp "$archive_tmp" "$archive" || die "An archive with this content name already has different bytes."
else
    mv "$archive_tmp" "$archive"
fi
(cd "$RUN/exports" && shasum -a 256 "$(basename "$archive")") > "$archive.sha256"
printf '%s\n' "$archive" > "$RUN/exports/latest-ios-archive.txt"
printf 'Archive %s\nSHA-256 %s\nBytes %s\nBUNDLE.sha256 SHA-256 %s\n' \
    "$archive" "$(sha256 "$archive")" "$(stat -f '%z' "$archive")" "$manifest_sum" | tee "$RESULTS/ios/package.log"

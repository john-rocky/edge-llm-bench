#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/ios_common.sh"

setup_ios_release
export DEVELOPER_DIR="${DEVELOPER_DIR:-$(/usr/bin/xcode-select -p)}"
archive="${1:-$(cat "$RUN/exports/latest-ios-archive.txt")}"
release_python inside "$RUN/exports" "$archive" "$archive.sha256"
release_python inside "$RUN" "$RESULTS/ios/verified-bundle.txt" "$RESULTS/ios/verify.log"
rm -f "$RESULTS/ios/verified-bundle.txt"
verify_dir="$(mktemp -d "$CACHE/ios-verify.XXXXXXXX")"
mkdir "$verify_dir/archive"
(
    [[ "$(cat "$archive.sha256")" = "$(sha256 "$archive")  $(basename "$archive")" ]] ||
        die "Archive SHA-256 mismatch."
    check_sha256 "$LLAMA_SUM" "$DOWNLOADS/$LLAMA_ASSET"
    check_sha256 "$LITERT_IOS_SUM" "$DOWNLOADS/CLiteRTLM.xcframework.zip"
    bundle="$(release_python extract "$archive" "$verify_dir/archive")"
    [[ "$(basename "$archive")" = "$(basename "$bundle").tar.gz" ]]
    release_python ios-check-manifest "$bundle" "$IOS_MIN" "$IOS_SIGNER" "$LLAMA_TAG" "$LITERT_TAG" \
        "$LITERT_REV" "$LITERT_ZIPS_TAG" "$LITERT_IOS_SUM" "$MLX_VERSION" "$MLX_REV" "$MLX_LM_REV"
    printf 'Outer bundle symlinks: 0\n'
    (cd "$bundle" && shasum -a 256 -c BUNDLE.sha256)
    [[ -f "$bundle/LICENSES.txt" ]] || echo "WARNING: NOT FOR A RELEASE: this bundle holds no LICENSES.txt" >&2
    release_python check-private-paths "$bundle" "$RUN" "$SRC" "${HOME:?}" "$DEVELOPER_DIR"
    for engine in "${IOS_ENGINES[@]}"; do
        release_python ios-verify-pair "$engine" "$bundle/$engine" "$verify_dir/$engine" "$DOWNLOADS" \
            "$RUN" "$SRC" "$HOME" "$DEVELOPER_DIR"
    done
    printf '%s\n' "$bundle" > "$RESULTS/ios/verified-bundle.txt"
) 2>&1 | tee "$RESULTS/ios/verify.log"

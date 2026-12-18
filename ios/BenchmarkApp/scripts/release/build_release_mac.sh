#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/release_common.sh"

setup_environment
select_xcode
prepare_project
prepare_vendors
generate_project
require_pinned_resolution
[[ -d "$PACKAGES/artifacts/litert-lm/CLiteRTLM_mac" &&
   -d "$PACKAGES/artifacts/litert-lm/CLiteRTLM" ]] ||
    die "Fresh SwiftPM resolution did not stage the LiteRT macOS artifact."
(
    printf 'Build date: %s\n' "$(date -u +%F)"
    printf 'Bench commit: %s\nDEVELOPER_DIR: %s\n' "$bench_commit" "$DEVELOPER_DIR"
    printf '%s\n' "$xcode_version"
    printf 'macOS SDK: %s (%s)\n' "$(xcrun --sdk macosx --show-sdk-version)" \
        "$(xcrun --sdk macosx --show-sdk-build-version)"
    printf 'macOS deployment target: %s\n' "$DEPLOYMENT"
    printf 'coreai-models: %s\n' "$COREAI_REV"
    xcrun swift --version
    printf 'XcodeGen: %s\n' "$xcodegen_version"
    printf '\nPackage.resolved %s (SHA-256 %s)\n' "$RESOLVED" "$(sha256 "$RESOLVED")"
    cat "$RESOLVED"
) > "$RESULTS/build-info.txt"
cp "$RESOLVED" "$RESULTS/build.Package.resolved"

# A failed rebuild cannot promote a previous stamp or the previous product.
rm -f "$RESULTS/build-witness.json" "$APP/Vendored/engine-pins.json"
prefix_flags='$(inherited)'
prefix_flags+=" \"-ffile-prefix-map=$RUN=/build/yardstick\""
prefix_flags+=" \"-ffile-prefix-map=$SRC=/src/edge-llm-bench\""
cmd=(/usr/bin/xcodebuild -project "$PROJECT" -scheme yardstick -configuration Release
    -destination 'platform=macOS,arch=arm64' -derivedDataPath "$DD"
    -clonedSourcePackagesDirPath "$PACKAGES" -disableAutomaticPackageResolution
    -disablePackageRepositoryCache -skipPackageUpdates -skipPackagePluginValidation -skipMacroValidation -jobs 4 ARCHS=arm64
    ONLY_ACTIVE_ARCH=YES CODE_SIGN_IDENTITY=- CODE_SIGNING_REQUIRED=NO
    "OTHER_CFLAGS=$prefix_flags" "OTHER_CPLUSPLUSFLAGS=$prefix_flags"
    "LD_MAP_FILE_PATH=$RESULTS/yardstick.linkmap" build)
printf '%q ' "${cmd[@]}" > "$RESULTS/build.command"
printf '\n' >> "$RESULTS/build.command"
"${cmd[@]}" 2>&1 | tee "$RESULTS/build.log"

[[ -x "$PRODUCTS/yardstick" && -s "$APP/Vendored/engine-pins.json" ]] ||
    die "The release executable or the build's engine stamp is missing."
cmp "$RESOLVED" "$RESULTS/build.Package.resolved"
require_pinned_resolution

# Remove the debug map before packaging and refresh the executable's signature.
# Neither prebuilt library goes through these commands.
/usr/bin/strip -S "$PRODUCTS/yardstick"
/usr/bin/codesign --force --sign - --timestamp=none "$PRODUCTS/yardstick"
/usr/bin/codesign --verify --strict --verbose=2 "$PRODUCTS/yardstick"

cp "$APP/Vendored/engine-pins.json" "$RESULTS/build.engine-pins.json"
release_python build-witness "$RUN" "$LITERT_TAG" "$LITERT_REV" "$LITERT_MAC_SUM" \
    "$LLAMA_TAG" "$MLX_VERSION" "$MLX_REV" "$MLX_LM_REV" "$COREAI_REV" "$DEPLOYMENT" "$LITERT_ZIPS_TAG"

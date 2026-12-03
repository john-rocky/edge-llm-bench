#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/release_common.sh"

RUN="${BENCH_RELEASE_WORK_ROOT:-$SRC/.build/yardstick-ios-release}"
CACHE="$RUN/cache"
RESULTS="$RUN/results"
DOWNLOADS="$CACHE/ios-downloads"
IOS_PROJECTS="$CACHE/ios-projects"
IOS_MIN=18.0
IOS_ENGINES=(litert llamacpp mlx)
IOS_SIGNER='Yardstick Lab Placeholder'
IOS_PATCHES=(litert-lm-swift-benchmark-maxnumtokens.patch litert-lm-swift-benchmarkinfo-turns.patch)

setup_ios_release() {
    setup_environment
    release_python inside "$RUN" "$DOWNLOADS" "$IOS_PROJECTS" "$RESULTS/ios" \
        "$RUN/exports/latest-ios-archive.txt"
    mkdir -p "$DOWNLOADS" "$IOS_PROJECTS" "$RESULTS/ios"
    mkdir -p "$CACHE/tmp/no-git-hooks"
    export GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=core.hooksPath GIT_CONFIG_VALUE_0="$CACHE/tmp/no-git-hooks"
}

ios_engine() {
    engine="$1"
    case "$engine" in
        litert) spec=project-ddp.yml; project_name=BenchmarkApp-ddp ;;
        llamacpp) spec=project-ddp-llamacpp.yml; project_name=BenchmarkApp-ddp-llamacpp ;;
        mlx) spec=project-ddp-mlx.yml; project_name=BenchmarkApp-ddp-mlx ;;
        *) die "Unexpected iOS engine $engine" ;;
    esac
    engine_root="$IOS_PROJECTS/$engine"
    stage="$engine_root/stage"
    app_dir="$stage/ios/BenchmarkApp"
    vendor="$app_dir/Vendored"
    project="$app_dir/$project_name.xcodeproj"
    resolved="$project/project.xcworkspace/xcshareddata/swiftpm/Package.resolved"
    engine_log="$RESULTS/ios/$engine"
    dd="$engine_root/DerivedData"
    packages="$engine_root/SourcePackages"
    products="$dd/Build/Products/Release-iphoneos"
    pair="$engine_root/pair"
    release_python inside "$RUN" "$stage" "$app_dir" "$vendor" "$resolved" "$engine_log" "$dd" "$packages" "$pair"
    mkdir -p "$engine_root" "$engine_log"
}

ios_select_commit() {
    bench_commit="$(git -C "$SRC" rev-parse --verify "${BENCH_RELEASE_COMMIT:-HEAD}^{commit}")"
    git -C "$SRC" merge-base --is-ancestor "$bench_commit" HEAD ||
        die "BENCH_RELEASE_COMMIT must be an ancestor of the script checkout."
    [[ -z "$(git -C "$SRC" status --porcelain)" ]] || die "Release checkout has uncommitted changes."
}

ios_stage_sources() {
    if [[ ! -f "$stage/.bench-commit" ]]; then
        mkdir "$stage"
        git -C "$SRC" archive "$bench_commit" "ios/BenchmarkApp/$spec" \
            ios/BenchmarkApp/Sources ios/BenchmarkApp/SourcesDDP ios/BenchmarkApp/Tests/DDP \
            ios/BenchmarkApp/patches ios/BenchmarkApp/scripts/stamp_engine_pins.sh \
            ios/BenchmarkApp/BenchmarkApp.entitlements ios/BenchmarkApp/BenchmarkAppDDP-NoMemoryLimits.entitlements |
            tar -xf - -C "$stage"
        printf '%s\n' "$bench_commit" > "$stage/.bench-commit"
    fi
    [[ "$(cat "$stage/.bench-commit")" = "$bench_commit" ]] ||
        die "The iOS staging project belongs to a different bench commit."
    mkdir -p "$vendor"
    # Optional files are omitted by XcodeGen when absent at generation time.
    if [[ ! -f "$vendor/engine-pins.json" ]]; then
        printf '{}\n' > "$vendor/engine-pins.json"
    fi
}

ios_generate_project() {
    (cd "$app_dir" && xcodegen generate --spec "$spec" --project "$app_dir")
    mkdir -p "$(dirname "$resolved")"
}

ios_check_litert() {
    local lite="$vendor/LiteRT-LM" patch
    [[ "$(git -C "$lite" rev-parse HEAD)" = "$LITERT_REV" &&
       "$(git -C "$lite" rev-parse "refs/tags/$LITERT_TAG^{commit}")" = "$LITERT_REV" ]] ||
        die "Expected LiteRT-LM $LITERT_TAG at $LITERT_REV."
    grep -Fq "$LITERT_IOS_SUM" "$lite/Package.swift" &&
        grep -Fq "$LITERT_MAC_SUM" "$lite/Package.swift" ||
        die "Unexpected LiteRT-LM binary targets."
    for patch in "${IOS_PATCHES[@]}"; do
        git -C "$lite" apply --reverse --check "$app_dir/patches/$patch"
    done
}

ios_check_inputs() {
    case "$engine" in
        litert)
            ios_check_litert
            check_sha256 "$LITERT_IOS_SUM" "$DOWNLOADS/CLiteRTLM.xcframework.zip"
            check_sha256 "$LITERT_MAC_SUM" "$DOWNLOADS/CLiteRTLM_mac.xcframework.zip"
            ;;
        llamacpp)
            [[ "$(cat "$vendor/llama.xcframework.tag")" = "$LLAMA_TAG" ]] ||
                die "Unexpected staged llama.cpp tag."
            check_sha256 "$LLAMA_SUM" "$DOWNLOADS/$LLAMA_ASSET"
            ;;
    esac
}

ios_xcode_arguments() {
    xcode_args=(-project "$project" -scheme BenchmarkAppDDP -configuration Release
        -destination 'generic/platform=iOS' -derivedDataPath "$dd" -clonedSourcePackagesDirPath "$packages"
        -disablePackageRepositoryCache -onlyUsePackageVersionsFromResolvedFile
        -skipPackagePluginValidation -skipMacroValidation)
}

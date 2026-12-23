#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
SRC="$(cd "$SCRIPT_DIR/../../../.." && pwd -P)"
RUN="${BENCH_RELEASE_WORK_ROOT:-$SRC/.build/yardstick-release}"
[[ "$RUN" = /* ]] || { printf 'BENCH_RELEASE_WORK_ROOT must be an absolute path.\n' >&2; exit 1; }
CACHE="$RUN/cache"
RESULTS="$RUN/results"
STAGE="$CACHE/release-project"
APP="$STAGE/ios/BenchmarkApp"
PROJECT="$APP/YardstickRelease.xcodeproj"
RESOLVED="$PROJECT/project.xcworkspace/xcshareddata/swiftpm/Package.resolved"
DD="$CACHE/dd-release"
PACKAGES="$CACHE/SourcePackages"
DOWNLOADS="$CACHE/downloads"
PRODUCTS="$DD/Build/Products/Release"
LITERT_TAG=v0.21.0
LITERT_REV=a38b9962f8f24a65b23d2d870770e43d7da2c8f6
# The release whose CLiteRTLM zips the tag's Package.swift names. pin_litert_lm.py writes these five lines.
LITERT_ZIPS_TAG=v0.21.0
LITERT_IOS_SUM=1bc82b9f478bd4dff4435adf8c23ebf499aa1891c44240a79476b916c7fa5ec5
LITERT_MAC_SUM=66eaa42dd57674203788a013d002fc6ac16da82a2608b84ebe25f98ac5da224e
LITERT_URL="https://github.com/google-ai-edge/LiteRT-LM/releases/download/$LITERT_ZIPS_TAG"
LLAMA_TAG=b13368
LLAMA_SUM=00ecc2c07b9f3c8fbbc428015e11757b431eec126ef8761b5f67dc18fa40fef6
LLAMA_ASSET="llama-$LLAMA_TAG-xcframework.zip"
LLAMA_URL="https://github.com/ggml-org/llama.cpp/releases/download/$LLAMA_TAG/$LLAMA_ASSET"
MLX_VERSION=0.33.0
MLX_REV=7ede4fd6d05f63305c1c0ebf4f8c1909a637c574
MLX_LM_REV=ca661dc6885f8603e911746838b60d312439a368
COREAI_URL=https://github.com/apple/coreai-models
COREAI_REV=bd3c539540c1f9aa96675079b38810f51845653c
DEPLOYMENT=27.0

die() {
    printf 'ERROR: %s\n' "$*" >&2
    exit 1
}

release_python() {
    /usr/bin/python3 -I -B "$SCRIPT_DIR/release_files.py" "$@"
}

setup_environment() {
    release_python inside "$RUN" "$CACHE" "$RESULTS" "$RUN/exports" \
        "$CACHE/tmp" "$CACHE/user" "$CACHE/xdg-cache" "$CACHE/xdg-config" \
        "$CACHE/xdg-data" "$CACHE/xdg-state" "$CACHE/clang" "$CACHE/empty.gitconfig"
    mkdir -p "$CACHE"/{tmp,user,xdg-cache,xdg-config,xdg-data,xdg-state,clang} "$RESULTS" "$RUN/exports"
    touch "$CACHE/empty.gitconfig"
    export TMPDIR="$CACHE/tmp/"
    export CFFIXED_USER_HOME="$CACHE/user"
    export XDG_CACHE_HOME="$CACHE/xdg-cache" XDG_CONFIG_HOME="$CACHE/xdg-config"
    export XDG_DATA_HOME="$CACHE/xdg-data" XDG_STATE_HOME="$CACHE/xdg-state"
    export CLANG_MODULE_CACHE_PATH="$CACHE/clang"
    export GIT_CONFIG_GLOBAL="$CACHE/empty.gitconfig" GIT_CONFIG_NOSYSTEM=1
    export GIT_OPTIONAL_LOCKS=0 GIT_TERMINAL_PROMPT=0 GIT_LFS_SKIP_SMUDGE=1
    export PYTHONDONTWRITEBYTECODE=1 LC_ALL=C
    export COPYFILE_DISABLE=1
    unset DYLD_LIBRARY_PATH DYLD_FRAMEWORK_PATH DYLD_FALLBACK_LIBRARY_PATH \
        DYLD_FALLBACK_FRAMEWORK_PATH DYLD_INSERT_LIBRARIES DYLD_VERSIONED_LIBRARY_PATH \
        DYLD_VERSIONED_FRAMEWORK_PATH DYLD_IMAGE_SUFFIX
}

select_xcode() {
    export DEVELOPER_DIR="${DEVELOPER_DIR:-$(/usr/bin/xcode-select -p)}"
    [[ "$DEVELOPER_DIR" = /* && -x "$DEVELOPER_DIR/usr/bin/xcodebuild" ]] ||
        die "Set DEVELOPER_DIR to an installed Xcode 27 developer directory."
    xcode_version="$(/usr/bin/xcodebuild -version)"
    [[ "$xcode_version" =~ ^Xcode\ 27([.]|$) ]] || die "Xcode 27 required. Found: $xcode_version"
    xcodegen_version="$(xcodegen --version)"
    [[ "$xcodegen_version" = "Version: 2.44.1" ]] ||
        die "XcodeGen 2.44.1 required. Found: $xcodegen_version"
}

sha256() {
    shasum -a 256 "$1" | cut -d ' ' -f 1
}

# The notice file of everything linked into this release goes into the bundle as LICENSES.txt: the file
# BENCH_RELEASE_LICENSES names, else release/NAME beside the work folder, where the file made for a
# release's binaries is written. No file, or one that does not fit, stops the packaging. That file is
# made from the finished binaries, so the first packaging of a build says BENCH_RELEASE_LICENSES=later:
# such a bundle is for that step alone and is packed again before it goes out.
pack_notices() { # BUNDLE NAME REQUIRED...
    local bundle=$1 file="${BENCH_RELEASE_LICENSES:-$RUN/../release/$2}"
    shift 2
    if [[ "$file" = later ]]; then
        echo "WARNING: NOT FOR A RELEASE: this bundle holds no third-party notices (BENCH_RELEASE_LICENSES=later)." >&2
        return 0
    fi
    release_python add-notices "$file" "$bundle" "$@"
}

check_sha256() {
    local actual
    actual="$(sha256 "$2")"
    [[ "$actual" = "$1" ]] || die "SHA-256 mismatch for $2 (expected $1, observed $actual)."
}

prepare_project() {
    bench_commit="$(git -C "$SRC" rev-parse --verify "${BENCH_RELEASE_COMMIT:-HEAD}^{commit}")"
    git -C "$SRC" merge-base --is-ancestor "$bench_commit" HEAD ||
        die "BENCH_RELEASE_COMMIT must be an ancestor of the script checkout."
    [[ -z "$(git -C "$SRC" status --porcelain)" ]] || die "Release checkout has uncommitted changes."
    release_python inside "$RUN" "$STAGE" "$APP/Vendored" "$PROJECT" "$RESOLVED" "$DD" "$PACKAGES"
    if [[ ! -f "$STAGE/.bench-commit" ]]; then
        mkdir "$STAGE"
        git -C "$SRC" archive "$bench_commit" \
            ios/BenchmarkApp/project-yardstick-release.yml ios/BenchmarkApp/Sources \
            ios/BenchmarkApp/scripts/stamp_engine_pins.sh \
            ios/BenchmarkApp/patches apple/YardstickCLI/Sources | tar -xf - -C "$STAGE"
        printf '%s\n' "$bench_commit" > "$STAGE/.bench-commit"
    fi
    [[ "$(cat "$STAGE/.bench-commit")" = "$bench_commit" ]] ||
        die "The staging project belongs to a different bench commit."
    mkdir -p "$APP/Vendored"
}

prepare_litert_vendor() {
    local app="$1" inventory="$2" lite="$1/Vendored/LiteRT-LM"
    release_python inside "$RUN" "$lite" "$inventory"
    [[ -d "$lite/.git" ]] || die "Stage the local LiteRT-LM clone with the release fetch script."
    [[ "$(git -C "$lite" rev-parse HEAD)" = "$LITERT_REV" &&
       "$(git -C "$lite" rev-parse "refs/tags/$LITERT_TAG^{commit}")" = "$LITERT_REV" ]] ||
        die "Unexpected LiteRT-LM tag or commit."
    BOOTSTRAP_YARDSTICK_RELEASE=1 LITERTLM_TAG="$LITERT_TAG" LITERTLM_ZIPS_TAG="$LITERT_ZIPS_TAG" LITERTLM_PATCH_INVENTORY="$inventory" \
        /bin/bash "$SCRIPT_DIR/../bootstrap.sh" "$app"
    grep -Fq "$LITERT_IOS_SUM" "$lite/Package.swift" &&
        grep -Fq "$LITERT_MAC_SUM" "$lite/Package.swift" ||
        die "The LiteRT-LM wrapper does not name the expected release zips."
}

prepare_vendors() {
    local vendor="$APP/Vendored" zip="$DOWNLOADS/$LLAMA_ASSET" unpack
    release_python inside "$RUN" "$DOWNLOADS" "$zip" "$zip.sha256" \
        "$vendor/llama.xcframework" "$vendor/llama.xcframework.tag" "$vendor/LiteRT-LM" \
        "$vendor/coreai-models"
    [[ -d "$vendor/coreai-models/.git" && -f "$vendor/coreai-models/Package.swift" &&
       "$(git -C "$vendor/coreai-models" rev-parse HEAD)" = "$COREAI_REV" &&
       -z "$(git -C "$vendor/coreai-models" status --porcelain)" ]] ||
        die "Expected a clean coreai-models checkout at $COREAI_REV. Start with a fresh release work root."
    [[ "$(cat "$zip.sha256")" = "$LLAMA_SUM" ]] || die "Unexpected llama.cpp release archive digest."
    check_sha256 "$LLAMA_SUM" "$zip"
    check_sha256 "$LITERT_IOS_SUM" "$DOWNLOADS/CLiteRTLM.xcframework.zip"
    check_sha256 "$LITERT_MAC_SUM" "$DOWNLOADS/CLiteRTLM_mac.xcframework.zip"
    if [[ ! -d "$vendor/llama.xcframework" ]]; then
        unpack="$(mktemp -d "$CACHE/llama-unpack.XXXXXXXX")"
        ditto -x -k "$zip" "$unpack"
        if [[ -d "$unpack/llama.xcframework" ]]; then
            mv "$unpack/llama.xcframework" "$vendor/"
        else
            mv "$unpack/build-apple/llama.xcframework" "$vendor/"
        fi
        printf '%s\n' "$LLAMA_TAG" > "$vendor/llama.xcframework.tag"
        printf '%s\n' "$(cat "$zip.sha256")" > "$vendor/llama.xcframework.sha256"
    fi
    [[ "$(cat "$vendor/llama.xcframework.tag")" = "$LLAMA_TAG" &&
       "$(cat "$vendor/llama.xcframework.sha256")" = "$(cat "$zip.sha256")" ]] ||
        die "The staged llama framework came from a different archive."
    prepare_litert_vendor "$APP" "$RESULTS/litert-patches.sha256"
}

generate_project() {
    local saved="$CACHE/release.Package.resolved"
    if [[ -f "$RESOLVED" ]]; then
        cp "$RESOLVED" "$saved"
    fi
    (cd "$APP" && xcodegen generate --spec project-yardstick-release.yml --project "$APP")
    if [[ -f "$saved" ]]; then
        mkdir -p "$(dirname "$RESOLVED")"
        cp "$saved" "$RESOLVED"
    fi
}

require_pinned_resolution() {
    release_python resolution "$RESOLVED" "$MLX_VERSION" "$MLX_REV" "$MLX_LM_REV" "$PACKAGES" \
        "$SCRIPT_DIR/Package.resolved" "$@"
}

#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/ios_common.sh"

setup_ios_release
select_xcode
ios_select_commit
rm -f "$RESULTS/ios/fetched-commit"
printf 'file\tdigest_or_revision\tsource\n' > "$RESULTS/ios/fetch-inputs.tsv"

curl_public() {
    /usr/bin/curl --disable --fail --silent --show-error --location --proto '=https' \
        --proto-redir '=https' --retry 2 --connect-timeout 30 "$@"
}

download() {
    local url="$1" expected="$2" destination="$3" temp
    release_python inside "$RUN" "$destination"
    if [[ ! -e "$destination" ]]; then
        temp="$(mktemp "$DOWNLOADS/asset.XXXXXXXX")"
        curl_public --output "$temp" "$url"
        check_sha256 "$expected" "$temp"
        mv "$temp" "$destination"
    fi
    check_sha256 "$expected" "$destination"
    printf '%s\t%s\t%s\n' "$destination" "$expected" "$url" >> "$RESULTS/ios/fetch-inputs.tsv"
}

llama_api="https://api.github.com/repos/ggml-org/llama.cpp/releases/tags/$LLAMA_TAG"
release_python inside "$RUN" "$DOWNLOADS/llama-release.json"
curl_public --header 'Accept: application/vnd.github+json' --output "$DOWNLOADS/llama-release.json" "$llama_api"
release_python ios-release-asset "$DOWNLOADS/llama-release.json" "$LLAMA_TAG" "$LLAMA_ASSET" "$LLAMA_URL" "$LLAMA_SUM"
download "$LLAMA_URL" "$LLAMA_SUM" "$DOWNLOADS/$LLAMA_ASSET"
download "$LITERT_URL/CLiteRTLM.xcframework.zip" "$LITERT_IOS_SUM" "$DOWNLOADS/CLiteRTLM.xcframework.zip"
download "$LITERT_URL/CLiteRTLM_mac.xcframework.zip" "$LITERT_MAC_SUM" "$DOWNLOADS/CLiteRTLM_mac.xcframework.zip"

for engine in "${IOS_ENGINES[@]}"; do
    ios_engine "$engine"
    ios_stage_sources
    case "$engine" in
        litert)
            lite="$vendor/LiteRT-LM"
            litert_repo=https://github.com/google-ai-edge/LiteRT-LM.git
            release_python inside "$RUN" "$lite"
            if [[ ! -d "$lite/.git" ]]; then
                git clone --no-local --depth 1 --branch "$LITERT_TAG" "$litert_repo" "$lite"
            fi
            [[ "$(git -C "$lite" rev-parse HEAD)" = "$LITERT_REV" ]] ||
                die "Expected LiteRT-LM $LITERT_TAG at $LITERT_REV."
            for patch in "${IOS_PATCHES[@]}"; do
                if ! git -C "$lite" apply --reverse --check "$app_dir/patches/$patch" 2>/dev/null; then
                    git -C "$lite" apply "$app_dir/patches/$patch"
                fi
                printf '%s\t%s\tbench@%s\n' "$patch" "$(sha256 "$app_dir/patches/$patch")" "$bench_commit" \
                    >> "$RESULTS/ios/fetch-inputs.tsv"
            done
            printf '%s\t%s\t%s\n' "$lite" "$LITERT_REV" "$litert_repo@$LITERT_REV" >> "$RESULTS/ios/fetch-inputs.tsv"
            ;;
        llamacpp)
            if [[ ! -d "$vendor/llama.xcframework" ]]; then
                unpack="$(mktemp -d "$DOWNLOADS/llama.XXXXXXXX")"
                ditto -x -k "$DOWNLOADS/$LLAMA_ASSET" "$unpack"
                if [[ -d "$unpack/llama.xcframework" ]]; then
                    mv "$unpack/llama.xcframework" "$vendor/"
                else
                    mv "$unpack/build-apple/llama.xcframework" "$vendor/"
                fi
                printf '%s\n' "$LLAMA_TAG" > "$vendor/llama.xcframework.tag"
            fi
            ;;
    esac
    ios_check_inputs
    ios_generate_project
    release_python ios-seed-lock "$engine" "$SCRIPT_DIR/Package.resolved" "$resolved"
    ios_xcode_arguments
    /usr/bin/xcodebuild "${xcode_args[@]}" -resolvePackageDependencies 2>&1 | tee "$engine_log/fetch.resolve.log"
    release_python ios-resolution "$engine" "$SCRIPT_DIR/Package.resolved" "$resolved" "$packages"
    cp "$resolved" "$engine_log/fetch.Package.resolved"
    release_python resolved-inventory "$resolved" "$engine_log/fetch.swiftpm.tsv" \
        "$packages" "$engine_log/fetch.submodules.tsv"
done
printf '%s\n' "$bench_commit" > "$RESULTS/ios/fetched-commit"

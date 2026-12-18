#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/release_common.sh"

# This step requires network access. SwiftPM resolves into the same
# staged project and cloned-package directory later used by the offline build.
setup_environment
select_xcode
prepare_project
release_python inside "$RUN" "$DOWNLOADS"
mkdir -p "$DOWNLOADS"

curl_public() {
    /usr/bin/curl --disable --fail --silent --show-error --location --proto '=https' \
        --proto-redir '=https' --retry 2 --connect-timeout 30 "$@"
}

download() {
    local url="$1" expected="$2" destination="$3" temp
    if [[ ! -e "$destination" ]]; then
        temp="$(mktemp "$DOWNLOADS/asset.XXXXXXXX")"
        curl_public --output "$temp" "$url"
        check_sha256 "$expected" "$temp"
        mv "$temp" "$destination"
    else
        check_sha256 "$expected" "$destination"
    fi
    printf '%s\t%s\t%s\n' "$destination" "$expected" "$url" >> "$RESULTS/fetch-inputs.tsv"
}

for path in "$DOWNLOADS/llama-release.json" "$DOWNLOADS/$LLAMA_ASSET" \
    "$DOWNLOADS/$LLAMA_ASSET.sha256" "$DOWNLOADS/CLiteRTLM.xcframework.zip" \
    "$DOWNLOADS/CLiteRTLM_mac.xcframework.zip"; do
    release_python inside "$RUN" "$path"
done
printf 'file\tdigest_or_revision\tsource\n' > "$RESULTS/fetch-inputs.tsv"
llama_release_api="https://api.github.com/repos/ggml-org/llama.cpp/releases/tags/$LLAMA_TAG"
if [[ ! -f "$DOWNLOADS/llama-release.json" ]]; then
    metadata="$(mktemp "$DOWNLOADS/llama-release.XXXXXXXX")"
    curl_public --header 'Accept: application/vnd.github+json' --output "$metadata" "$llama_release_api"
    mv "$metadata" "$DOWNLOADS/llama-release.json"
fi
llama_sum="$(/usr/bin/python3 -I -B - "$DOWNLOADS/llama-release.json" "$LLAMA_TAG" "$LLAMA_ASSET" "$LLAMA_URL" <<'PY'
import json, re, sys
path, tag, asset, url = sys.argv[1:]
release = json.load(open(path))
entries = [entry for entry in release["assets"] if entry["name"] == asset]
if release["tag_name"] != tag or len(entries) != 1 or entries[0]["browser_download_url"] != url:
    sys.exit("Unexpected GitHub release asset")
digest = entries[0].get("digest") or ""
if not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
    sys.exit("GitHub asset metadata has no published SHA-256")
print(digest.split(":")[1])
PY
)"
[[ "$llama_sum" = "$LLAMA_SUM" ]] || die "The upstream llama asset digest has changed."
download "$LLAMA_URL" "$llama_sum" "$DOWNLOADS/$LLAMA_ASSET"
printf '%s\n' "$llama_sum" > "$DOWNLOADS/$LLAMA_ASSET.sha256"
download "$LITERT_URL/CLiteRTLM.xcframework.zip" "$LITERT_IOS_SUM" \
    "$DOWNLOADS/CLiteRTLM.xcframework.zip"
download "$LITERT_URL/CLiteRTLM_mac.xcframework.zip" "$LITERT_MAC_SUM" \
    "$DOWNLOADS/CLiteRTLM_mac.xcframework.zip"

litert="$APP/Vendored/LiteRT-LM"
litert_repo=https://github.com/google-ai-edge/LiteRT-LM.git
release_python inside "$RUN" "$litert"
if [[ ! -d "$litert/.git" ]]; then
    git -c core.hooksPath="$CACHE/tmp" clone --no-local --depth 1 --branch "$LITERT_TAG" \
        "$litert_repo" "$litert"
fi
[[ "$(git -C "$litert" rev-parse HEAD)" = "$LITERT_REV" ]] ||
    die "Expected LiteRT-LM $LITERT_TAG at $LITERT_REV. Start with a fresh release work root."
printf '%s\t%s\t%s\n' "$litert" "$LITERT_REV" "$litert_repo@$LITERT_REV" >> "$RESULTS/fetch-inputs.tsv"

coreai="$APP/Vendored/coreai-models"
release_python inside "$RUN" "$coreai"
if [[ ! -d "$coreai/.git" ]]; then
    git init "$coreai"
    git -C "$coreai" remote add origin "$COREAI_URL"
    git -C "$coreai" fetch --depth 1 --no-tags origin "$COREAI_REV"
    git -C "$coreai" -c core.hooksPath="$CACHE/tmp" checkout --detach "$COREAI_REV"
fi
prepare_vendors
printf '%s\t%s\t%s\n' "$coreai" "$COREAI_REV" "$COREAI_URL@$COREAI_REV" >> "$RESULTS/fetch-inputs.tsv"
generate_project
mkdir -p "$(dirname "$RESOLVED")"
cp "$SCRIPT_DIR/Package.resolved" "$RESOLVED"
resolve_flag=-onlyUsePackageVersionsFromResolvedFile
if [[ "${1:-}" = --extend-lock ]]; then
    # Generate a candidate under results/. Release builds still require the committed lock.
    resolve_flag=-skipPackageUpdates
fi
/usr/bin/xcodebuild -resolvePackageDependencies -project "$PROJECT" -scheme yardstick \
    -derivedDataPath "$DD" -clonedSourcePackagesDirPath "$PACKAGES" \
    "$resolve_flag" -disablePackageRepositoryCache 2>&1 | tee "$RESULTS/fetch.resolve.log"
require_pinned_resolution "${1:-}"
cp "$RESOLVED" "$RESULTS/fetch.Package.resolved"
release_python resolved-inventory "$RESOLVED" "$RESULTS/fetch.swiftpm.tsv" \
    "$PACKAGES" "$RESULTS/fetch.submodules.tsv"

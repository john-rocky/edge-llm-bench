#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/ios_common.sh"

setup_ios_release
select_xcode
ios_select_commit
[[ "$(cat "$RESULTS/ios/fetched-commit")" = "$bench_commit" ]] ||
    die "Run fetch_ios.sh for this bench commit first."
rm -f "$RESULTS/ios/built-commit" "$RUN/exports/latest-ios-archive.txt"
build_context="$RESULTS/ios/build-context.json"
release_python ios-build-context "$build_context" "$bench_commit" "$(date -u +%Y%m%d)" \
    "$(xcrun --sdk iphoneos --show-sdk-version)" "$(xcrun --sdk iphoneos --show-sdk-build-version)" \
    "$(sw_vers -productVersion)" "$(sw_vers -buildVersion)" "$xcode_version" "$IOS_MIN" \
    "$LLAMA_TAG" "$LITERT_TAG" "$LITERT_REV" "$LITERT_IOS_SUM" "$MLX_VERSION" "$MLX_REV" "$MLX_LM_REV" "$IOS_SIGNER"

prefix_flags='$(inherited)'
prefix_flags+=" \"-ffile-prefix-map=$RUN=/build/yardstick\""
prefix_flags+=" \"-ffile-prefix-map=$SRC=/src/edge-llm-bench\""

for engine in "${IOS_ENGINES[@]}"; do
    ios_engine "$engine"
    ios_stage_sources
    ios_check_inputs
    ios_generate_project
    cp "$engine_log/fetch.Package.resolved" "$resolved"
    release_python ios-resolution "$engine" "$SCRIPT_DIR/Package.resolved" "$resolved" "$packages"
    rm -rf "$pair" "$dd"
    ios_xcode_arguments
    command=(/usr/bin/xcodebuild "${xcode_args[@]}"
        -disableAutomaticPackageResolution -skipPackageUpdates -jobs 4 ARCHS=arm64
        CODE_SIGNING_ALLOWED=NO CODE_SIGNING_REQUIRED=NO CODE_SIGN_IDENTITY=
        CODE_SIGN_ENTITLEMENTS= CODE_SIGN_INJECT_BASE_ENTITLEMENTS=NO
        LD_AD_HOC_CODE_SIGNING_ALLOWED=NO ENABLE_DEBUG_DYLIB=NO
        COPY_PHASE_STRIP=NO STRIP_INSTALLED_PRODUCT=NO
        "OTHER_CFLAGS=$prefix_flags" "OTHER_CPLUSPLUSFLAGS=$prefix_flags"
        LD_GENERATE_MAP_FILE=YES "LD_MAP_FILE_PATH=$engine_log/"'$(TARGET_NAME).linkmap'
        build-for-testing)
    printf '%q ' "${command[@]}" > "$engine_log/build.command"
    printf '\n' >> "$engine_log/build.command"
    "${command[@]}" 2>&1 | tee "$engine_log/build.log"
    cmp "$resolved" "$engine_log/fetch.Package.resolved"
    release_python ios-prepare-pair "$products" "$pair" "$engine" "$DOWNLOADS" "$LLAMA_TAG" \
        2>&1 | tee "$engine_log/prepare.log"
done

# security and codesign always receive the explicit keychain file when changing or using it.
# Read the real user domain for these snapshots, outside the private CFFIXED_USER_HOME override.
snapshot_users_keychains() {
    env -u CFFIXED_USER_HOME /usr/bin/security list-keychains -d user > "$RESULTS/ios/keychains.$1"
    env -u CFFIXED_USER_HOME /usr/bin/security default-keychain -d user > "$RESULTS/ios/default-keychain.$1"
}
compare_users_keychains() {
    cmp "$RESULTS/ios/keychains.before" "$RESULTS/ios/keychains.$1" &&
        cmp "$RESULTS/ios/default-keychain.before" "$RESULTS/ios/default-keychain.$1"
}

snapshot_users_keychains before
umask 077
signing="$(mktemp -d "$CACHE/ios-signing.XXXXXXXX")"
keychain="$signing/ys.keychain-db"
finish_signing() {
    local status="$?"
    rm -f "$signing/key.pem" "$signing/identity.p12" "$signing/openssl.rnd"
    if ! snapshot_users_keychains after || ! compare_users_keychains after; then
        printf 'User keychain search list or default keychain differs.\n' >&2
        exit 1
    fi
    printf 'User keychain search list and default keychain equal before and after.\n'
    exit "$status"
}
trap finish_signing EXIT

export RANDFILE="$signing/openssl.rnd"
password="$(/usr/bin/openssl rand -hex 24)"
cat > "$signing/openssl.cnf" <<'CONF'
[req]
distinguished_name = dn
prompt = no
x509_extensions = signing
[dn]
CN = Yardstick Lab Placeholder
[signing]
basicConstraints = critical,CA:FALSE
keyUsage = critical,digitalSignature
extendedKeyUsage = codeSigning
CONF
/usr/bin/openssl req -new -x509 -newkey rsa:2048 -nodes -sha256 -days 365 \
    -config "$signing/openssl.cnf" -keyout "$signing/key.pem" -out "$signing/cert.pem"
/usr/bin/openssl pkcs12 -export -inkey "$signing/key.pem" -in "$signing/cert.pem" \
    -name "$IOS_SIGNER" -out "$signing/identity.p12" -passout "pass:$password"
fingerprint="$(/usr/bin/openssl x509 -in "$signing/cert.pem" -noout -sha1 -fingerprint | cut -d= -f2 | tr -d ':')"
[[ "$fingerprint" =~ ^[A-Fa-f0-9]{40}$ ]] || die "Cannot read placeholder certificate fingerprint."
/usr/bin/security create-keychain -p "$password" "$keychain"
/usr/bin/security unlock-keychain -p "$password" "$keychain"
/usr/bin/security import "$signing/identity.p12" -k "$keychain" -f pkcs12 -P "$password" -x -T /usr/bin/codesign
/usr/bin/security set-key-partition-list -S apple-tool:,apple:,codesign: -s -k "$password" "$keychain"
snapshot_users_keychains imported
compare_users_keychains imported || die "Creating or importing into the isolated keychain changed user keychain preferences."

for engine in "${IOS_ENGINES[@]}"; do
    ios_engine "$engine"
    test_bundle="$pair/BenchmarkAppDDPTests.xctest"
    /usr/bin/codesign --force --sign "$fingerprint" --keychain "$keychain" --timestamp=none "$test_bundle"
    release_python ios-record-pair "$engine" "$pair" "$DOWNLOADS" "$build_context" \
        "$engine_log/BenchmarkAppDDP.linkmap" "$app_dir/patches" 2>&1 | tee "$engine_log/build.witness.log"
done
/usr/bin/security lock-keychain "$keychain"
snapshot_users_keychains after
compare_users_keychains after || die "Signing changed user keychain preferences."
printf '%s\n' "$bench_commit" > "$RESULTS/ios/built-commit"

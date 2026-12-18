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
    "$LLAMA_TAG" "$LITERT_TAG" "$LITERT_REV" "$LITERT_ZIPS_TAG" "$LITERT_IOS_SUM" "$MLX_VERSION" "$MLX_REV" "$MLX_LM_REV" "$IOS_SIGNER"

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
    ios_xcode_arguments build-for-testing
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

# Only snapshots and restoration use the real user domain. Signing uses the explicit work keychain.
user_security() {
    env -u CFFIXED_USER_HOME /usr/bin/security "$@"
}

snapshot_users_keychains() {
    local phase="$1" status=0
    user_security list-keychains -d user > "$RESULTS/ios/keychains.$phase" || status=1
    user_security default-keychain -d user > "$RESULTS/ios/default-keychain.$phase" || status=1
    return "$status"
}

compare_users_keychains() {
    cmp "$RESULTS/ios/keychains.before" "$RESULTS/ios/keychains.$1" &&
        cmp "$RESULTS/ios/default-keychain.before" "$RESULTS/ios/default-keychain.$1"
}

keychain_restore_args() {
    local snapshot="$1" line
    local quoted_path='^[[:blank:]]*"(/.*)"$'
    shift
    restore_args=("$@")
    # security prints the literal path between quotes. Preserve its contents as one argument.
    while IFS= read -r line || [[ -n "$line" ]]; do
        [[ "$line" =~ $quoted_path ]] || return 1
        restore_args+=("${BASH_REMATCH[1]}")
    done < "$snapshot"
}

check_users_keychains() {
    local phase="$1" status=0
    snapshot_users_keychains "$phase" || status=1
    if compare_users_keychains "$phase"; then
        return "$status"
    fi
    printf 'User keychain settings differ at %s. Restoring both from the before snapshots.\n' "$phase" >&2
    user_security "${restore_search_list[@]}" || printf 'Could not set the search list.\n' >&2
    user_security "${restore_default_keychain[@]}" || printf 'Could not set the default keychain.\n' >&2
    if snapshot_users_keychains "restored-$phase" && compare_users_keychains "restored-$phase"; then
        printf 'Keychain restore matched both before snapshots at %s.\n' "$phase" >&2
    else
        printf 'Keychain restore did not match both before snapshots at %s.\n' "$phase" >&2
    fi
    return 1
}

snapshot_users_keychains before
keychain_restore_args "$RESULTS/ios/keychains.before" list-keychains -d user -s ||
    die "Cannot parse the original user keychain search list."
restore_search_list=("${restore_args[@]}")
keychain_restore_args "$RESULTS/ios/default-keychain.before" default-keychain -d user -s &&
    [[ "${#restore_args[@]}" -eq 5 ]] || die "Cannot parse exactly one original default keychain."
restore_default_keychain=("${restore_args[@]}")

umask 077
signing="$(mktemp -d "$CACHE/ios-signing.XXXXXXXX")"
keychain="$signing/ys.keychain-db"
signing_completed=0
finish_signing() {
    local status="$?"
    rm -f "$signing/key.pem" "$signing/identity.p12" "$signing/openssl.rnd" || status=1
    check_users_keychains exit || status=1
    [[ "$signing_completed" -eq 1 ]] || status=1
    if [[ "$status" -eq 0 ]]; then
        printf 'User keychain search list and default keychain equal before and after.\n'
        printf '%s\n' "$bench_commit" > "$RESULTS/ios/built-commit" || status=1
    fi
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
check_users_keychains imported

for engine in "${IOS_ENGINES[@]}"; do
    ios_engine "$engine"
    test_bundle="$pair/BenchmarkAppDDPTests.xctest"
    /usr/bin/codesign --force --sign "$fingerprint" --keychain "$keychain" --timestamp=none "$test_bundle"
    release_python ios-record-pair "$engine" "$pair" "$DOWNLOADS" "$build_context" \
        "$engine_log/BenchmarkAppDDP.linkmap" "$engine_log/litert-patches.sha256" \
        "$engine_log/build.log" "$IOS_MLX_SWIFT_CONDITION" 2>&1 | tee "$engine_log/build.witness.log"
done
/usr/bin/security lock-keychain "$keychain"
check_users_keychains after
signing_completed=1

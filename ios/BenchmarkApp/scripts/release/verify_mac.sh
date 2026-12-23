#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/release_common.sh"

setup_environment
archive="${1:-$(cat "$RUN/exports/latest-archive.txt")}"
release_python inside "$RUN/exports" "$archive" "$archive.sha256"
verify_dir="$(mktemp -d "$CACHE/verify.XXXXXXXX")"
log="$RESULTS/verify.log"
release_python inside "$RUN" "$log" "$RESULTS/verified-bundle.txt"
rm -f "$RESULTS/verified-bundle.txt"
(
    ( cd "$(dirname "$archive")" && shasum -a 256 -c "$(basename "$archive").sha256" )
    bundle="$(release_python extract "$archive" "$verify_dir")"
    [[ "$(basename "$archive")" = "$(basename "$bundle").tar.gz" ]]
    cd "$bundle"
    count="$(find . -type l | wc -l | tr -d ' ')"
    printf 'Symlinks: %s\n' "$count"
    [[ "$count" = 0 ]]
    shasum -a 256 -c BUNDLE.sha256
    grep -q ' ./LICENSES.txt$' BUNDLE.sha256 || echo "WARNING: NOT FOR A RELEASE: this bundle holds no LICENSES.txt" >&2
    release_python verify-images "$bundle" "$COREAI_REV"
    DYLD_PRINT_LIBRARIES=1 BENCH_ENGINE_PINS_FILE="$bundle/engine-pins.json" \
        ./yardstick version > "$verify_dir/version.stdout" 2> "$verify_dir/dyld.log"
    printf 'yardstick version exit: 0\n'
    cat "$verify_dir/version.stdout"
    cmp VERSION.txt "$verify_dir/version.stdout"
    grep -q '^yardstick flavor=mac-release ' "$verify_dir/version.stdout"
    cat "$verify_dir/dyld.log"
    release_python verify-trace "$bundle" "$verify_dir/dyld.log"
    ./yardstick list --json > "$verify_dir/catalog.json"
    /usr/bin/python3 -I -B -c 'import json,sys; assert json.load(open(sys.argv[1])) == json.load(open(sys.argv[2]))' catalog.json "$verify_dir/catalog.json"
    /usr/bin/python3 -I -B -c 'import json,sys; assert set(json.load(open(sys.argv[1]))["models"]) == {"llama.cpp", "litert-lm", "mlx-swift", "core-ai"}' "$verify_dir/catalog.json"
    printf 'Four-engine catalog PASS\n'
    # The compiled adapter refuses this id before it loads a model; a build without Core AI answers otherwise.
    rc=0
    ./yardstick run --runtime core-ai --model core-ai/qwen3-0.6b-ane --coreai-native-benchmark 1x1 \
        > "$verify_dir/coreai.log" 2>&1 || rc=$?
    [[ "$rc" = 1 ]] && grep -q 'is not a stock id' "$verify_dir/coreai.log" ||
        { cat "$verify_dir/coreai.log"; die "Core AI is not compiled into the executable."; }
    printf 'Core AI adapter PASS\n'
    release_python check-private-paths "$bundle" "$RUN" "$SRC" "${HOME:?HOME must be set}"
    printf '%s\n' "$bundle" > "$RESULTS/verified-bundle.txt"
) 2>&1 | tee "$log"

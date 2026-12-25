#!/bin/bash
# Compiles EngineClock.swift alone and checks its arithmetic: the first token of a later pass on one engine is not
# charged for the passes before it, and what other programs used of a Mac is the whole less the engine. Runs on the Mac and on Linux. SWIFTC names the compiler (default: swiftc).
set -eu
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
"${SWIFTC:-swiftc}" -o "$TMP/check" "$ROOT/ios/BenchmarkApp/Sources/Benchmark/EngineClock.swift" "$ROOT/scripts/testdata/engine_clock_check.swift"
"$TMP/check"

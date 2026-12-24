#!/usr/bin/env bash
# Build the CANONICAL Mac yardstick: the xcodebuild target, not `swift build`.
# The SwiftPM binary defines YARDSTICK_SPM, which compiles OUT llama-cpp /
# coreml-llm / executorch / anemll (flavor "spm-lite" in `yardstick version`);
# the xcodebuild target also carries project.yml's pinned mlx-swift-lm revision.
# Prints the binary path on success. The engine versions it was built with go beside it (engine-pins.json), so a later
# bootstrap.sh does not change what the records of this build say.
#
# Env: DD_MAC (derivedData, default <repo>/.build/dd-mac — repo-local so two
# checkouts never share a binary; the old ~/bench-dd-mac default let a fresh
# clone run another checkout's stale yardstick). YS_SWIFT_CONDITIONS: extra
# Swift compilation conditions for the yardstick target (e.g. LITERTLM_YNNPACK,
# which compiles in `--litert-ynnpack` for a LiteRT-LM built with YNNPACK).
set -euo pipefail
REPO="$(cd "$(dirname "$0")/.." && pwd)"
DD_MAC="${DD_MAC:-$REPO/.build/dd-mac}"
YS="$DD_MAC/Build/Products/Release/yardstick"

command -v xcodegen >/dev/null || {
  echo "xcodegen not found — brew install xcodegen" >&2; exit 1; }
# Verify only the Vendored/ dependencies actually referenced by project.yml's yardstick
# target (always llama.xcframework and LiteRT-LM; optional local Swift packages Anemll,
# CoreML-LLM, coreai-models only when active in yardstick's dependencies so lab builds
# that skip/drop unused third-party arms do not fail this preflight).
REQUIRED_VENDORED=("llama.xcframework" "LiteRT-LM")
PROJECT_YML="$REPO/ios/BenchmarkApp/project.yml"
YARDSTICK_YML="$(awk '/^  yardstick:/{in_y=1; next} in_y && /^  [^ ]/{in_y=0} in_y' "$PROJECT_YML")"
for pkg in Anemll CoreML-LLM coreai-models; do
  if printf '%s\n' "$YARDSTICK_YML" | grep -Eq "^[[:space:]]*-[[:space:]]*package:[[:space:]]*${pkg}([[:space:]]|$|#)"; then
    REQUIRED_VENDORED+=("$pkg")
  fi
done
for d in "${REQUIRED_VENDORED[@]}"; do
  [ -e "$REPO/ios/BenchmarkApp/Vendored/$d" ] || {
    echo "Vendored/$d missing — run ios/BenchmarkApp/scripts/bootstrap.sh first" >&2; exit 1; }
done
# A Vendored/LiteRT-LM from before 2026-12-23 lacks this patch, and the compiler only says that a method is internal.
grep -Fqs "public func initializeForBenchmark" "$REPO/ios/BenchmarkApp/Vendored/LiteRT-LM/swift/Engine.swift" || {
  echo "Vendored/LiteRT-LM is without patches/litert-lm-swift-engine-benchmark-public.patch — run ios/BenchmarkApp/scripts/bootstrap.sh first" >&2; exit 1; }
( cd "$REPO/ios/BenchmarkApp" && xcodegen generate >/dev/null )
# What of this repository goes into the program, for BUILD.json beside it. The build goes on without it: only a pair of
# two programs with two MLX versions (scripts/mac_beside.py) needs it.
CODE="$(python3 "$REPO/scripts/mac_build.py" code)" || CODE=""
# ARCHS=arm64: Release otherwise also builds the x86_64 slice of every package,
# and CoreML-LLM uses Float16, which does not exist on x86_64 macOS.
# The grep is display-only; the build verdict is xcodebuild's own exit code —
# a resolution error ("xcodebuild: error: Could not resolve...") matches no
# .swift: pattern and used to vanish, letting a stale binary pass the -x check.
LOG="$(mktemp)"
if ! xcodebuild -project "$REPO/ios/BenchmarkApp/BenchmarkApp.xcodeproj" -scheme yardstick \
  -configuration Release -destination "platform=macOS,arch=arm64" -derivedDataPath "$DD_MAC" \
  -skipPackagePluginValidation -skipMacroValidation ARCHS=arm64 ONLY_ACTIVE_ARCH=YES \
  YS_SWIFT_CONDITIONS="${YS_SWIFT_CONDITIONS:-}" \
  build > "$LOG" 2>&1; then
  grep -E "\.swift:[0-9]+:[0-9]+: error|xcodebuild: error|BUILD FAILED" "$LOG" | sort -u | head -20 >&2
  echo "xcodebuild failed — full log: $LOG" >&2
  exit 1
fi
grep -E "BUILD (SUCCEEDED|FAILED)" "$LOG" | sort -u
rm -f "$LOG"
[ -x "$YS" ] || { echo "build produced no binary at $YS" >&2; exit 1; }
cp "$REPO/ios/BenchmarkApp/Vendored/engine-pins.json" "$(dirname "$YS")/engine-pins.json"
# which mlx-swift it was built with: the versions file names mlx-swift-lm's commit only (scripts/mac_beside.py reads this)
RESOLVED="$REPO/ios/BenchmarkApp/BenchmarkApp.xcodeproj/project.xcworkspace/xcshareddata/swiftpm/Package.resolved"
[ ! -f "$RESOLVED" ] || cp "$RESOLVED" "$(dirname "$YS")/Package.resolved"
[ -z "$CODE" ] || python3 "$REPO/scripts/mac_build.py" witness "$YS" --code "$CODE" ||
  echo "no BUILD.json: this program cannot be one side of a pair of two MLX versions" >&2
echo "$YS"

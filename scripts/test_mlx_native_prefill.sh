#!/bin/bash
# Exercise the pinned package's CPU-side chunk planner without loading MLX or a model.
set -euo pipefail
repo=$(cd "$(dirname "$0")/.." && pwd)
package=${1:?pass the mlx-swift-lm checkout used by yardstick}
work=$(mktemp -d "${TMPDIR:-/tmp}/mlx-prefill.XXXXXX")
trap 'rm -rf "$work"' EXIT
cd "$work"
export CLANG_MODULE_CACHE_PATH="$work/modules"

# Memory.clearCache is the only MLX call in PrefillParameters.forEachChunk.
# There are no tensors in this test and no GPU allocator to clear.
echo 'public enum Memory { public static func clearCache() {} }' > Memory.swift
swiftc -emit-library -static -emit-module -module-name MLX Memory.swift
swiftc -I . -emit-library -static -emit-module -module-name MLXLMCommon \
    "$package/Libraries/MLXLMCommon/PrefillParameters.swift"
cat > main.swift <<'SWIFT'
import MLXLMCommon

for p in [1, 2, 1024, 1025, 1124, 2048, 4096, 32768] {
    let capture = MLXNativePrefill(promptCount: p)
    let parameters = capture.parameters
    // LLMModel.prepare takes this fast path for prompts at or below the ceiling.
    var prefix: [Range<Int>] = []
    let processed = p > parameters.resolvedStepSize()
        ? try parameters.forEachChunk(total: p) { prefix.append($0) } : 0
    if p <= MLXNativePrefill.maxStepSize + 1 {
        precondition(prefix == (p == 1 ? [] : [0..<(p - 1)]))
    } else {
        precondition(!prefix.isEmpty)
        // A chunk of 1024 or more can fail on an M5 GPU (MLXNativePrefill.maxStepSize).
        precondition(prefix.allSatisfy { $0.count < 1024 })
    }
    precondition(p - processed == 1)
    // TokenIterator reports the remaining forward after model.prepare returns .tokens.
    parameters.progress?(p, p)
    precondition(capture.chunks.reduce(0, +) == p)
    precondition(capture.chunks.last == 1)
    if p <= MLXNativePrefill.maxStepSize + 1 {
        precondition(capture.chunks == (p == 1 ? [1] : [p - 1, 1]))
    }
    print("PASS P=\(p) split=" + capture.chunks.map(String.init).joined(separator: "+"))
}
SWIFT
swiftc -I . -L . "$repo/ios/BenchmarkApp/Sources/Models/MLXNativePrefill.swift" \
    main.swift -lMLXLMCommon -lMLX -o check
./check

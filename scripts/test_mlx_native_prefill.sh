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

for p in [1, 2, 1024, 1124] {
    let capture = MLXNativePrefill(promptCount: p)
    let parameters = capture.parameters
    // LLMModel.prepare takes this fast path for prompts at or below the ceiling.
    var prefix: [Range<Int>] = []
    let processed = p > parameters.resolvedStepSize()
        ? try parameters.forEachChunk(total: p) { prefix.append($0) } : 0
    precondition(prefix == (p == 1 ? [] : [0..<(p - 1)]))
    precondition(p - processed == 1)
    // TokenIterator reports the remaining forward after model.prepare returns .tokens.
    parameters.progress?(p, p)
    precondition(capture.chunks == (p == 1 ? [1] : [p - 1, 1]))
    print("PASS P=\(p) split=" + capture.chunks.map(String.init).joined(separator: "+"))
}
SWIFT
swiftc -I . -L . "$repo/ios/BenchmarkApp/Sources/Models/MLXNativePrefill.swift" \
    main.swift -lMLXLMCommon -lMLX -o check
./check

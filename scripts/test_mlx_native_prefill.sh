#!/bin/bash
# Exercise the pinned package's CPU-side chunk planner without loading MLX or a model, for each way its model classes
# split a prompt: with the step the Mac's and the iPhone's program pass, with the package's own, and with a number asked for.
# Runs on the Mac and on Linux; SWIFTC names the compiler (default: swiftc).
set -euo pipefail
repo=$(cd "$(dirname "$0")/.." && pwd)
package=${1:?pass the mlx-swift-lm checkout used by yardstick}
work=$(mktemp -d "${TMPDIR:-/tmp}/mlx-prefill.XXXXXX")
trap 'rm -rf "$work"' EXIT
cd "$work"
export CLANG_MODULE_CACHE_PATH="$work/modules"
swiftc=${SWIFTC:-swiftc}

# The three ways below are written after these lines of the package. When one of them is gone, read the new code first.
has() { grep -Fq "$2" "$package/Libraries/$1" || { echo "FAIL $1 no longer has: $2"; exit 1; }; }
has MLXLLM/LLMModel.swift 'guard total > stepSize else { return .tokens(y) }'
has MLXVLM/Models/Gemma4.swift 'let processed = try prefill.forEachChunk(total: totalPositions) { range in'
has MLXLLM/Models/Gemma3Text.swift 'maximumStepSize: config.slidingWindow'
has MLXLLM/Models/Gemma3Text.swift 'defaultPrefillChunkSize = 128'
has MLXLMCommon/PrefillParameters.swift 'defaultStepSize = 512'

# Memory.clearCache is the only MLX call in PrefillParameters.forEachChunk.
# There are no tensors in this test and no GPU allocator to clear.
cat > Memory.swift <<'SWIFT'
public enum Memory { public static func clearCache() {} }
#if !canImport(ObjectiveC)
public func autoreleasepool<R>(_ body: () throws -> R) rethrows -> R { try body() }
#endif
SWIFT
"$swiftc" -emit-library -static -emit-module -module-name MLX Memory.swift
"$swiftc" -I . -emit-library -static -emit-module -module-name MLXLMCommon \
    "$package/Libraries/MLXLMCommon/PrefillParameters.swift"
cat > main.swift <<'SWIFT'
import Foundation
import MLXLMCommon

enum ModelClass: String, CaseIterable {
    case text       // LLMModel.prepare (Qwen3): at or below the step the whole prompt goes to one forward
    case vision     // Gemma 4 (MLXVLM): always leaves the last token to a forward of its own
    case window     // Gemma3Text: the same, and no chunk above its sliding window
}

var failed = 0
func check(_ ok: Bool, _ what: String) { if !ok { failed += 1; print("FAIL \(what)") } }

// How 1,024 tokens are cut, by the text classes and by Gemma's class for pictures.
let ways: [(name: String, step: MLXNativeStep, mac: Bool, text: [Int], vision: [Int])] = [
    ("default, Mac", .standard, true, [1023, 1], [1023, 1]),
    ("default, iPhone", .standard, false, [1024], [1023, 1]),
    ("package", .package, true, [512, 511, 1], [512, 511, 1]),
    ("package", .package, false, [512, 511, 1], [512, 511, 1]),
    ("1023", .tokens(1023), true, [1023, 1], [1023, 1]),
    ("256", .tokens(256), false, [256, 256, 256, 255, 1], [256, 256, 256, 255, 1]),
]
for way in ways {
    for modelClass in ModelClass.allCases {
        for p in [1, 2, 256, 512, 1024, 1124, 2048, 4096, 32768] {
            let capture = MLXNativePrefill(promptCount: p, step: way.step, mac: way.mac)
            let parameters = capture.parameters
            let step = switch modelClass {
            case .text, .vision: capture.passedStep ?? 512
            case .window: min(512, capture.passedStep ?? 128)
            }
            let processed: Int = switch modelClass {
            case .text: p > parameters.resolvedStepSize() ? try parameters.forEachChunk(total: p) { _ in } : 0
            case .vision: try parameters.forEachChunk(total: p) { _ in }
            case .window: try parameters.forEachChunk(total: p, defaultStepSize: 128, maximumStepSize: 512) { _ in }
            }
            // The forward that makes the logits reports the end of the prompt.
            parameters.progress?(p, p)
            let split = capture.chunks.map(String.init).joined(separator: "+")
            let what = "\(modelClass.rawValue), step \(way.name)\(way.step.harnessSuffix), P=\(p), split \(split)"
            let whole = modelClass == .text && p <= step      // one forward over all of it
            check(p - processed == (whole ? p : 1), "\(what): the logits forward holds \(p - processed) tokens")
            check(capture.chunks.reduce(0, +) == p && (whole || capture.chunks.last == 1), "\(what): the record's split")
            check(capture.chunks.allSatisfy { $0 <= step }, "\(what): a chunk above \(step)")
            if !whole, p > 1, p <= step + 1 { check(capture.chunks == [p - 1, 1], "\(what): not one chunk and the last token") }
            if p == 1024, modelClass != .window {
                check(capture.chunks == (modelClass == .text ? way.text : way.vision), "\(what): another split than before")
            }
            check(capture.stepSize == capture.passedStep ?? capture.chunks.max(), "\(what): step \(capture.stepSize)")
            if failed == 0 { print("PASS \(what)") }
        }
    }
}
for p in 1...3000 {
    check(MLXNativePrefill(promptCount: p, mac: true).passedStep == min(1023, max(1, p - 1)), "the Mac's default, P=\(p)")
    check(MLXNativePrefill(promptCount: p, mac: false).passedStep == (p <= 1024 ? max(512, p) : 1023), "the iPhone's default, P=\(p)")
}
check(MLXNativeStep.standard.harnessSuffix == "" && MLXNativeStep("package") == .package && MLXNativeStep("256") == .tokens(256), "the option")
for bad in ["", "0", "-1", "1024", "512.0", "Package"] { check(MLXNativeStep(bad) == nil, "the option takes \(bad)") }
if failed > 0 { print("FAILED \(failed)"); exit(1) }
SWIFT
"$swiftc" -I . -L . "$repo/ios/BenchmarkApp/Sources/Models/MLXNativePrefill.swift" \
    main.swift -lMLXLMCommon -lMLX -o check
./check

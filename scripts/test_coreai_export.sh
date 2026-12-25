#!/bin/bash
# Which Core AI models have the forced task: the stock arm and the exports a catalog entry names (ModelInfo.coreAIAppleExport), no other.
# Compiles the real CoreAIRuntime.swift, LLMRuntime.swift and ModelCatalog.swift against a stand-in of Apple's package (its engine gives as many
# tokens as it is asked for) and asks for the forced task of every catalog model; then asks the Mac runner what it would start.
# Needs no model and no Core AI. Runs on the Mac and on Linux; SWIFTC names the compiler (default: swiftc).
set -euo pipefail
repo=$(cd "$(dirname "$0")/.." && pwd)
work=$(mktemp -d "${TMPDIR:-/tmp}/coreai-export.XXXXXX")
trap 'rm -rf "$work"' EXIT
export CLANG_MODULE_CACHE_PATH="$work/modules" BENCH_COREAI_MODELS_DIR="$work/bundles"
swiftc=${SWIFTC:-swiftc}
cd "$work"

cat > Tokenizers.swift <<'SWIFT'
public protocol Tokenizer: Sendable {
    var eosTokenId: Int? { get }
    func encode(text: String) -> [Int]
    func decode(tokens: [Int]) -> String
    func applyChatTemplate(messages: [[String: String]]) throws -> [Int]
}
SWIFT
# The part of apple/coreai-models bd3c539 that CoreAIRuntime.swift calls, with its names and signatures.
cat > CoreAILanguageModels.swift <<'SWIFT'
import Foundation
import Tokenizers

public enum StopReason: Sendable, Equatable { case maxTokens, eos, stopSequence(String), cancelled, error }
public struct InferenceOutput: Sendable { public let tokenId: Int32 }
public struct SamplingConfiguration: Sendable { public init(temperature: Double = 0) {} }
public struct InferenceOptions: Sendable {
    public var maxTokens: Int?
    public init(maxTokens: Int? = nil, includeLogits: Bool = false) { self.maxTokens = maxTokens }
}
public protocol InferenceOutputSequence: AsyncSequence<InferenceOutput, any Error> {
    var stopReason: StopReason? { get }
    func setStopReason(_ reason: StopReason)
}
public protocol InferenceEngine: Sendable {
    associatedtype OutputSequence: InferenceOutputSequence
    func generate(with input: [Int32], samplingConfiguration: SamplingConfiguration, inferenceOptions: InferenceOptions) async throws -> OutputSequence
    func reset() async throws
    func warmup(queryLength: Int, sampling: SamplingConfiguration?) async throws
    func validateSamplingStrategy(_ config: SamplingConfiguration) throws
}
/// Token 0 again and again, which is this stand-in's end token too: nothing may stop at it.
public struct Tokens: InferenceOutputSequence {
    let base: AsyncThrowingStream<InferenceOutput, any Error>
    public var stopReason: StopReason? { .maxTokens }
    public func setStopReason(_ reason: StopReason) {}
    public func makeAsyncIterator() -> AsyncThrowingStream<InferenceOutput, any Error>.Iterator { base.makeAsyncIterator() }
}
public enum Made { nonisolated(unsafe) public static var engines = 0 }
extension InferenceEngine where OutputSequence == Tokens {
    public func generate(with input: [Int32], samplingConfiguration: SamplingConfiguration, inferenceOptions: InferenceOptions) async throws -> Tokens {
        Tokens(base: AsyncThrowingStream { c in
            for _ in 0..<(inferenceOptions.maxTokens ?? 0) { c.yield(InferenceOutput(tokenId: 0)) }
            c.finish()
        })
    }
    public func reset() async throws {}
    public func warmup(queryLength: Int, sampling: SamplingConfiguration?) async throws {}
    public func validateSamplingStrategy(_ config: SamplingConfiguration) throws {}
}
public final class StaticShapeEngine: InferenceEngine { public typealias OutputSequence = Tokens }
public final class CoreAIPipelinedEngine: InferenceEngine { public typealias OutputSequence = Tokens }
public struct EngineOptions: Sendable {
    public enum KVCacheStrategy: Sendable { case auto }
    public init(variant: String? = nil, kvCacheStrategy: KVCacheStrategy = .auto, prefillChunkSize: Int? = nil,
                prefillChunkThreshold: Int? = nil, tensorData: [String: URL] = [:]) {}
}
public struct ModelConfig: Codable, Sendable {
    public init(name: String, tokenizer: String, vocabSize: Int, maxContextLength: Int, serializedModel: [String], function: String) {}
}
public enum EngineFactory {
    /// Apple's factory looks into the asset; here its name says what it is.
    public static func createEngine(bundle: LanguageModelBundle, options: EngineOptions = EngineOptions()) async throws -> any InferenceEngine {
        Made.engines += 1
        return bundle.name.hasSuffix("_static") ? StaticShapeEngine() : CoreAIPipelinedEngine()
    }
    public static func createEngine(config: Data, modelURL: URL, options: EngineOptions = EngineOptions()) async throws -> any InferenceEngine {
        Made.engines += 1
        return CoreAIPipelinedEngine()
    }
}
public enum PreparedModel { public static func isCached(at url: URL) -> Bool { true } }
public struct ModelBundle: Sendable {
    public enum ComponentKey { public static let main = "main" }
    let path: URL
    let assets: [String: String]
    public var componentKeys: [String] { assets.keys.sorted() }
    public func modelURL(for key: String) -> URL? { assets[key].map { path.appendingPathComponent($0) } }
    public func requireModelURL(for key: String) throws -> URL { modelURL(for: key)! }
}
public struct LanguageConfig: Sendable {
    public struct FunctionMap: Sendable { public func name(for key: String) -> String? { key } }
    public let functionMap: FunctionMap? = nil
    public let prefillChunkSize: Int? = nil
    public let prefillChunkThreshold: Int? = nil
    public static func additionalStopTokenIds(from tokenizerDir: URL, tokenizer: any Tokenizer) -> Set<Int32> { [] }
}
struct NoText: Tokenizer {
    let eosTokenId: Int? = 0
    func encode(text: String) -> [Int] { [] }
    func decode(tokens: [Int]) -> String { "" }
    func applyChatTemplate(messages: [[String: String]]) throws -> [Int] { [] }
}
public struct LanguageModelBundle: Sendable {
    public let modelBundle: ModelBundle
    public let name: String, tokenizer = "", modelAssetPath = ""
    public let vocabSize: Int, maxContextLength: Int
    public let language = LanguageConfig()
    public let tensorData: [String: URL] = [:]
    public let tokenizerPath: URL? = nil
    public let rawMetadata: Data
    public init(at url: URL) throws {
        rawMetadata = try Data(contentsOf: url.appendingPathComponent("metadata.json"))
        let top = try JSONSerialization.jsonObject(with: rawMetadata) as! [String: Any]
        let language = top["language"] as! [String: Any]
        modelBundle = ModelBundle(path: url, assets: top["assets"] as! [String: String])
        name = top["name"] as! String
        vocabSize = language["vocab_size"] as! Int
        maxContextLength = language["max_context_length"] as! Int
    }
    public func loadTokenizer() async throws -> any Tokenizer { NoText() }
}
public enum ThinkingFormat { case none }
public func detectThinkingFormat(using tokenizer: any Tokenizer) -> ThinkingFormat { .none }
public func agenticEndOfTurnTokenId(thinkingFormat: ThinkingFormat, tokenizer: any Tokenizer) -> Int32? { nil }
public struct PromptUtils {
    public enum Input { case prompt(String) }
    public static func maybeApplyTokenizerChatTemplate(_ input: Input, tokenizer: any Tokenizer) throws -> [Int] { [] }
}
SWIFT
# What the three files use of the rest of the app.
cat > Rest.swift <<'SWIFT'
import Foundation
#if os(Linux)
import Glibc
public typealias CFAbsoluteTime = Double
public func CFAbsoluteTimeGetCurrent() -> CFAbsoluteTime { Date().timeIntervalSinceReferenceDate }
nonisolated(unsafe) var stdout: UnsafeMutablePointer<_IO_FILE>? = fopen("/dev/stdout", "w")
extension ProcessInfo {
    public enum ThermalState: Sendable { case nominal }
    public var thermalState: ThermalState { .nominal }
}
#endif
public struct RunConditions: Sendable {}
public struct GenerationParameters: Sendable { public let maxTokens: Int }
public enum PassState: Sendable { case firstPass }
public enum MemoryMonitor {
    public static func footprintMB() -> Double { 7 }
    public static func residentMB() -> Double { 7 }
}
public actor MemorySampler {
    public let peakMB = 7.0, medianMB = 7.0, medianResidentMB = 7.0, sampleCount = 1
    public init() {}
    public func start(intervalMS: Int = 100) {}
    public func stop() {}
}
public enum ThermalMonitor { public static func describe(_ state: ProcessInfo.ThermalState) -> String { "nominal" } }
public actor ThermalSampler {
    public let initialState = ProcessInfo.ThermalState.nominal, peakState = ProcessInfo.ThermalState.nominal, finalState = ProcessInfo.ThermalState.nominal
    public init() {}
    public func start() {}
    public func stop() {}
}
SWIFT
cat > main.swift <<'SWIFT'
import CoreAILanguageModels
import Foundation

nonisolated(unsafe) var failed = 0
func check(_ ok: Bool, _ what: String) { if !ok { failed += 1; print("FAIL \(what)") } }
let bundles = URL(fileURLWithPath: ProcessInfo.processInfo.environment["BENCH_COREAI_MODELS_DIR"]!)

/// A bundle on disk for every folder the app knows, so that no refusal can come from a missing file.
func write(_ folder: String, name: String, context: Int) throws {
    let asset = bundles.appendingPathComponent("\(folder)/\(name).aimodel")
    try FileManager.default.createDirectory(at: asset, withIntermediateDirectories: true)
    try Data([0xab, 0x01]).write(to: asset.appendingPathComponent("main.hash"))
    let meta: [String: Any] = ["name": name, "assets": ["main": "\(name).aimodel"],
                               "language": ["vocab_size": 151936, "max_context_length": context]]
    try JSONSerialization.data(withJSONObject: meta).write(to: bundles.appendingPathComponent("\(folder)/metadata.json"))
}

let named = ["core-ai/qwen3-0.6b-macos-4bit": "qwen3_0_6b_4bit_dynamic", "core-ai/qwen3-1.7b-macos-4bit": "qwen3_1_7b_4bit_dynamic"]
var refused = 0, ran = 0
for model in ModelCatalog.coreAI {
    guard let bundle = CoreAIRuntime.bundle(of: model) else { check(false, "\(model.id) has no folder"); continue }
    let stock = bundle.folder.hasPrefix("stock_")
    try write(bundle.folder, name: stock ? "x_static" : bundle.folder, context: stock ? 2048 : 8192)
    check(model.coreAIAppleExport == named[model.id], "\(model.id): the catalog names \(model.coreAIAppleExport ?? "no export")")
    if named[model.id] != nil { check(!model.hfRepoId.isEmpty, "\(model.id) says no repository") }
    let runtime = CoreAIRuntime(), before = Made.engines
    do {
        let r = try await runtime.nativeBenchmarkStock(model, prefill: 1024, decode: 256, trials: 3) { _, _ in }
        check(stock || named[model.id] != nil, "\(model.id) was measured and its entry names no export")
        check(([r.warmup] + r.trials).map(\.tokens) == [256, 256, 256, 256], "\(model.id): \(r.trials.map(\.tokens)) tokens")
        check(r.trials.allSatisfy { $0.promptTokens == 1024 && !$0.cold && $0.wallSeconds > 0.05 && $0.footprintAfterMB == 7 }, "\(model.id): a trial's values")
        let engine = stock ? "StaticShapeEngine, max_context_length 2048" : "CoreAIPipelinedEngine, max_context_length 8192"
        check(r.setup.export == "\(stock ? "x_static" : bundle.folder).aimodel, main.hash ab01, \(engine)", "\(model.id) says \(r.setup.export)")
        let label = await runtime.recordRuntimeLabel
        check(label == (stock ? "core-ai-ane" : "core-ai"), "\(model.id) is a \(label) row")
        let context = await runtime.recordedContextTokens
        check(context == (stock ? 2048 : nil), "\(model.id): the record would carry a context of \(context ?? 0)")
        ran += 1
    } catch {
        check(!stock && named[model.id] == nil, "\(model.id) was refused: \(error.localizedDescription)")
        check(error.localizedDescription.contains("is not a stock id"), "\(model.id): \(error.localizedDescription)")
        check(Made.engines == before, "\(model.id): an engine was made before the refusal")
        refused += 1
    }
}
check(ran == 10, "\(ran) models have the forced task, not the 8 of the stock arm and the 2 named ones")

// The mark decides, not the name: the same id without it is refused, any id with it is not.
let bare = ModelInfo(id: "core-ai/qwen3-0.6b-macos-4bit", displayName: "", quantization: "", hfRepoId: "")
do {
    _ = try await CoreAIRuntime().nativeBenchmarkStock(bare, prefill: 1024, decode: 256, trials: 1) { _, _ in }
    check(false, "a model without the mark was measured")
} catch { check(error.localizedDescription.contains("is not a stock id"), "without the mark: \(error.localizedDescription)") }
let marked = ModelInfo(id: "core-ai/any-name", displayName: "", quantization: "", hfRepoId: "", coreAIAppleExport: "any_folder")
check(CoreAIRuntime.bundle(of: marked)?.appleExport == true && CoreAIRuntime.bundle(of: marked)?.folder == "any_folder", "the mark does not count")
// Records and extra catalogs without the mark stay as they were.
let json = String(decoding: try JSONEncoder().encode(bare), as: UTF8.self)
check(!json.contains("coreAIAppleExport"), "an unmarked model's record has the key: \(json)")
check(try JSONDecoder().decode(ModelInfo.self, from: Data(json.utf8)).coreAIAppleExport == nil, "an entry without the key is not read")

print("\(ran) Core AI models have the forced task, \(refused) are refused\(failed == 0 ? "" : ", \(failed) FAILED")")
exit(failed == 0 ? 0 : 1)
SWIFT
extra=()
if [ "$(uname)" != Darwin ]; then echo > Metal.swift; "$swiftc" -emit-module -module-name Metal -parse-as-library Metal.swift; extra=(-I "$work"); fi
"$swiftc" -parse-as-library -emit-library -static -emit-module -module-name Tokenizers Tokenizers.swift
"$swiftc" -I . -parse-as-library -emit-library -static -emit-module -module-name CoreAILanguageModels CoreAILanguageModels.swift
s=$repo/ios/BenchmarkApp/Sources
"$swiftc" -swift-version 6 -strict-concurrency=minimal -suppress-warnings -I . -L . ${extra[@]+"${extra[@]}"} -o forced main.swift Rest.swift \
    "$s/Models/ModelCatalog.swift" "$s/Models/RuntimeKind.swift" "$s/Runtimes/LLMRuntime.swift" "$s/Runtimes/CoreAIRuntime.swift" -lCoreAILanguageModels -lTokenizers
BENCH_EXTRA_CATALOG="$work/none.json" ./forced > forced.out 2> forced.err || { grep -a "FAIL\|rror" forced.out forced.err | head -20; tail -1 forced.out; exit 1; }
tail -1 forced.out

# The runner: which program it starts, and whether the launch writes records or console lines.
fail(){ echo "FAIL runner: $*"; exit 1; }
cat > list.cells <<'CELLS'
mac mlx-swift mlx-community/Qwen3-0.6B-4bit short-chat anchor=1 runs=3
mac core-ai core-ai/qwen3-0.6b-macos-4bit native-benchmark-1024x256 runs=4 context-tokens=2048
mac core-ai core-ai/qwen3-1.7b-macos-4bit native-benchmark-1024x256 runs=4 context-tokens=2048
mac core-ai core-ai/qwen3-1.7b-gpu native-benchmark-1024x256 runs=4
mac core-ai core-ai/qwen3-0.6b-stock-ctx2048 native-benchmark-1024x256 runs=4 backend=ane
CELLS
CAMPAIGN=2026-12-23-test-mac bash "$repo/scripts/bench_matrix_mac.sh" run "$work/list.cells" --dry-run > dry.out 2>&1 || { tail -5 dry.out; fail "the dry run ended with an error"; }
for id in core-ai/qwen3-0.6b-macos-4bit core-ai/qwen3-1.7b-macos-4bit core-ai/qwen3-0.6b-stock-ctx2048; do
  grep -F -- "--model-id $id " dry.out | grep -qF -- "--coreai-native-benchmark 1024x256" || { cat dry.out; fail "$id is not measured by yardstick"; }
done
grep -F "core-ai/qwen3-1.7b-gpu " dry.out | grep -qF coreai_mac_wrapper.sh || fail "an entry that names no export does not go to the outside program"
for f in coreai_folder coreai_export_folder coreai_is_stock coreai_has_forced_task capture_kind; do sed -n "/^$f(){/,/^}/p" "$repo/scripts/bench_matrix_mac.sh"; done > functions.sh
kind(){ REPO=$repo rt=$1 mid=$2 task=native-benchmark-1024x256 bash -c 'source ./functions.sh; capture_kind'; }
[ "$(kind core-ai core-ai/qwen3-1.7b-macos-4bit)" = records ] || fail "a named export's launch is taken for console lines"
[ "$(kind core-ai core-ai/qwen3-0.6b-stock-ctx2048)" = core-ai:native-benchmark-1024x256 ] || fail "the stock arm's console lines are not imported"
[ "$(kind mlx-swift mlx-community/Qwen3-0.6B-4bit)" = mlx-swift:native-benchmark-1024x256 ] || fail "another runtime's cell"
echo "the runner starts yardstick for them, and the outside program for the others"

import Foundation

/// Adapter protocol that every benchmarked runtime conforms to.
///
/// One implementation per runtime (MLX, llama.cpp, CoreML-LLM, …).
/// The benchmark runner only sees this surface, never the underlying SDK.
public protocol LLMRuntime: AnyObject, Sendable {
    var kind: RuntimeKind { get }
    var loadedModelId: String? { get async }

    /// Whether this runtime can be invoked at runtime.
    /// `false` means the underlying framework is not present in the build
    /// (e.g. MediaPipe XCFramework not added yet).
    var isAvailable: Bool { get }

    /// Models this runtime is able to load. The UI's model picker filters by this.
    var supportedModels: [ModelInfo] { get }

    /// Download (if needed) and load weights into memory.
    /// `progress` reports 0.0–1.0 for the download phase only; load itself is synchronous from the caller's view.
    func loadModel(
        _ model: ModelInfo,
        progress: @Sendable @escaping (Double) -> Void
    ) async throws

    /// Release model weights and any associated GPU/ANE state.
    func unloadModel() async

    /// Stream generation events for a single prompt. The stream finishes after a `.info` event or on cancellation.
    func generate(
        prompt: String,
        parameters: GenerationParameters
    ) -> AsyncThrowingStream<GenerationEvent, Error>

    /// Optional hint, called just before `loadModel`: size the runtime's working context
    /// (e.g. KV pre-allocation) to roughly this many tokens (≈ prompt + output budget), so it
    /// neither rejects a long prompt nor over-reserves for a short one. Runtimes that allocate
    /// KV dynamically ignore it (default no-op). LiteRT-LM pre-allocates KV to a fixed
    /// `maxNumTokens` and *rejects* any prompt longer than it, so long-context tasks must size
    /// this to the prompt, not just the output.
    func prepareContext(maxContextTokens: Int) async

    /// The `runtime` string stamped into the result record. Defaults to the kind's raw
    /// value; a runtime whose arm identity includes a compute backend overrides it the way
    /// the Android CLI does (`litert-lm-cpu`), so cpu and gpu rows never pool.
    var recordRuntimeLabel: String { get async }

    /// The context a loaded model actually runs at, when its artifact fixes it and nothing
    /// passed in can change it (a Core AI static-shape bundle's top rung). The record then
    /// carries this instead of the requested budget. `nil` (the default): the budget applies.
    var recordedContextTokens: Int? { get async }

    /// The conditions of the last `generate` call that its record carries (schema v1
    /// `conditions`) — llama.cpp: how it built the prompt from the model's chat template.
    /// `nil` (the default): the record has no `conditions`.
    var recordConditions: RunConditions? { get async }

    /// Appended to `BenchmarkRunner.harnessStamp` in this runtime's records when its own
    /// measurement contract changed under the same stamp (LiteRT-LM since 2026-11-10: where a
    /// task run stops at its output budget, and channel content kept in the KV cache), so the
    /// rows before and after the change never read as one series. "" (the default): none.
    var harnessSuffix: String { get async }

    /// What this engine has done when its first pass after a load starts (`conditions.passState` of a cold
    /// run). `nil` (the default): not read from its code, and the record says nothing.
    var firstPassState: PassState? { get async }
}

public extension LLMRuntime {
    func prepareContext(maxContextTokens: Int) async {}
    var recordRuntimeLabel: String { get async { kind.rawValue } }
    var recordedContextTokens: Int? { get async { nil } }
    var recordConditions: RunConditions? { get async { nil } }
    var harnessSuffix: String { get async { "" } }
    var firstPassState: PassState? { get async { nil } }
}

public enum GenerationEvent: Sendable {
    case chunk(String)
    case info(GenerationInfo)
}

public struct GenerationInfo: Sendable {
    public let promptTokenCount: Int
    public let generationTokenCount: Int
    public let promptTime: TimeInterval
    public let generateTime: TimeInterval
    public let stopReason: StopReason
    /// When this call's first token was there, on `SteadyClock`, from the engine's own clock, and how much earlier it
    /// can have been. nil for every runtime but LiteRT-LM, which hands a text over only once it can be read.
    public var firstTokenDecoded: (at: Double, slack: Double)? = nil

    public enum StopReason: String, Sendable {
        case stop
        case length
        case cancelled
        case error
    }

    public var promptTokensPerSecond: Double {
        promptTime > 0 ? Double(promptTokenCount) / promptTime : 0
    }

    public var tokensPerSecond: Double {
        generateTime > 0 ? Double(generationTokenCount) / generateTime : 0
    }
}

public enum LLMRuntimeError: LocalizedError {
    case unsupported(String)
    case modelNotLoaded
    case modelNotInCatalog(String)
    case loadFailed(String)
    case generationFailed(String)
    case downloadFailed(String)

    public var errorDescription: String? {
        switch self {
        case .unsupported(let what): return "Unsupported: \(what)"
        case .modelNotLoaded: return "No model is loaded."
        case .modelNotInCatalog(let id): return "Model \(id) is not in this runtime's catalog."
        case .loadFailed(let why): return "Model load failed: \(why)"
        case .generationFailed(let why): return "Generation failed: \(why)"
        case .downloadFailed(let why): return "Model download failed: \(why)"
        }
    }
}

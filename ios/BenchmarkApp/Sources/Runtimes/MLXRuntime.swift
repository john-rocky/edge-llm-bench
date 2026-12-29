import Foundation
import MLX
import MLXLLM
import MLXLMCommon
import HuggingFace
import Tokenizers

/// MLX Swift LM adapter.
///
/// Loads a model from the Hugging Face Hub via `HubClient.default`, runs streaming
/// generation through the `MLXLMCommon.generate(input:parameters:context:)` AsyncStream,
/// and translates events into the runtime-agnostic `GenerationEvent` surface.
public actor MLXRuntime: LLMRuntime {
    public let kind: RuntimeKind = .mlxSwift
    public let isAvailable: Bool = true
    public nonisolated let supportedModels: [ModelInfo] = ModelCatalog.mlx

    public private(set) var loadedModelId: String?
    private var container: ModelContainer?
    public enum Drafter: String, Sendable { case on, off }

    // The package's drafter keeps target-dependent state in each iterator; shared weights are read-only after load.
    private struct LoadedDrafter: @unchecked Sendable {
        let model: any MTPDrafterModel
        let repo: String
        let revision: String?
    }

    private let drafterHalf: Drafter?
    private let drafterModel: String?
    private var draft: LoadedDrafter?
    private var drafterReport: DrafterReport?

    /// The wired limit in force during the last generation, in bytes; `nil` = none was asked for.
    private var wiredLimitBytes: Int?

    /// `enable_thinking` handed to the chat template of the loaded model; `nil` = nothing passed.
    private var templateThinking: Bool?

    /// `MLX_TEXT_CLASS=1` in the launch environment: load with the package's factory for text (`LLMModelFactory`) alone.
    /// Without it `loadModelContainer` asks every factory that is linked, the one for pictures first (mlx-swift-lm 3.33.0
    /// `ModelFactory.swift`, `ModelFactoryRegistry`). The iPhone app links it for the camera, so there Gemma 4 and Qwen3.5
    /// answer text through `MLXVLM`; the Mac's program links `MLXLLM` alone. A trial only; the harness stamp names it.
    static let textClassOnly = ProcessInfo.processInfo.environment["MLX_TEXT_CLASS"] == "1"
    private static var textClassSuffix: String { textClassOnly ? "+mlx-text-class" : "" }
    /// `MLX_SDPA_D512_MIN_KL=<n>` in the launch environment is a variable of the MLX core itself: a reply step with n or more keys
    /// takes the vector kernel for heads of 512 (mlx v0.32.4 `scaled_dot_product_attention.cpp`; 1,024 when nothing is set). Gemma 4
    /// E2B and 26B A4B have such heads, and that kernel was repaired in mlx 0.33.0. The stamp names a value that was set.
    private static let attentionSuffix = ProcessInfo.processInfo.environment["MLX_SDPA_D512_MIN_KL"].map { "+mlx-sdpa-d512-min-kl-\($0)" } ?? ""
    /// Whether the package asks its factory for pictures first (see `textClassOnly`): in the iPhone app, not in the Mac's program.
    private static let picturesFirst = NSClassFromString("MLXVLM.TrampolineModelFactory") != nil
    /// Both halves of a pair load with the class for text there: a helper of `MLXLLM` refuses a model of `MLXVLM` (mlx-swift-lm 3.33.0
    /// `Qwen35MTP.swift`, `validateCompatibility`). The stamp says so, since a row without a helper loads with the other class.
    private var textClass: Bool { Self.textClassOnly || (drafterHalf != nil && Self.picturesFirst) }
    public var harnessSuffix: String { (textClass ? "+mlx-text-class" : "") + Self.attentionSuffix }

    /// `loadModel` reads and evaluates the weights (mlx-swift-lm 3.33.0 `Load.swift`); it runs no pass.
    public var firstPassState: PassState? { .firstPass }

    public init(drafter: Drafter? = nil, drafterModel: String? = nil) {
        drafterHalf = drafter
        self.drafterModel = drafterModel
    }

    public var recordRuntimeLabel: String {
        kind.rawValue + (drafterHalf.map { "-drafter-\($0.rawValue)" } ?? "")
    }

    public var recordConditions: RunConditions? {
        get async {
            guard templateThinking != nil || wiredLimitBytes != nil || drafterHalf != nil else { return nil }
            return RunConditions(chatTemplate: nil, thinking: templateThinking.map { .passed($0) },
                                 mlxWiredLimitBytes: wiredLimitBytes, sampler: drafterHalf.map { _ in "greedy" },
                                 speculativeDecoding: drafterHalf.map { $0 == .on }, drafter: drafterReport)
        }
    }

    /// `BENCH_MLX_WIRED=1`, Mac only: hold the wired limit at the device's recommended working set
    /// during a generation, as mlx-lm does by default. mlx-swift-lm wires nothing unless it is
    /// handed a ticket, and neither do the bench's rows. On a prompt task the wall-clock first-token
    /// time includes setting the limit; the engine's own prefill and decode times do not.
    private static func wiredTicket() throws -> WiredMemoryTicket? {
        #if os(macOS)
        guard ProcessInfo.processInfo.environment["BENCH_MLX_WIRED"] == "1" else { return nil }
        guard let bytes = GPU.maxRecommendedWorkingSetBytes() else {
            throw LLMRuntimeError.generationFailed("BENCH_MLX_WIRED=1: no recommended working set on this device")
        }
        return WiredMemoryTicket(size: bytes, policy: WiredFixedPolicy(limit: bytes))
        #else
        return nil
        #endif
    }

    /// Starts the ticket. A limit that was not applied fails the run: its record would name a
    /// condition it did not have.
    private func start(_ ticket: WiredMemoryTicket?) async throws {
        wiredLimitBytes = nil
        drafterReport = nil
        guard let ticket else { return }
        let applied = await ticket.start()
        guard applied == ticket.size else {
            _ = await ticket.end()
            throw LLMRuntimeError.generationFailed("BENCH_MLX_WIRED=1: wired limit is \(applied), asked for \(ticket.size)")
        }
        wiredLimitBytes = applied
    }

    public func loadModel(
        _ model: ModelInfo,
        progress: @Sendable @escaping (Double) -> Void
    ) async throws {
        let configuration = ModelConfiguration(id: model.id)
        print("[MLX] load starting: \(model.id)")
        let t0 = CFAbsoluteTimeGetCurrent()
        do {
            let downloader = HubDownloaderBridge(client: HubClient.default)
            let report: @Sendable (Foundation.Progress) -> Void = { p in
                let pct = Int(p.fractionCompleted * 100)
                print(String(format: "[MLX] download progress: %d%% (%lld/%lld bytes)",
                              pct, p.completedUnitCount, p.totalUnitCount))
                progress(p.fractionCompleted)
            }
            let container = if textClass {
                try await LLMModelFactory.shared.loadContainer(
                    from: downloader, using: HFTokenizerLoaderBridge(), configuration: configuration, progressHandler: report)
            } else {
                try await loadModelContainer(
                    from: downloader, using: HFTokenizerLoaderBridge(), configuration: configuration, progressHandler: report)
            }
            if drafterHalf == .on, let repo = drafterModel {
                let draft = try await Self.loadDrafter(repo, from: downloader, progress: report)
                try await container.perform { context in
                    try draft.model.validateCompatibility(with: context.model)
                }
                self.draft = draft
            }
            // mlx-swift-lm 3.33.0 sends the text a model frames as reasoning (Qwen3's <think>
            // block; Gemma 4's thought channel) as `.reasoning` events, delimiters removed, and
            // leaves it out of `.chunk`; 60bd0d78 sent every decoded token as `.chunk`. A row
            // stores and times the whole reply, its first chunk being the first decoded token,
            // as the llama.cpp adapter does. With no reasoning protocol on the configuration,
            // every token reaches `.chunk` again. The counts and clocks of `.info` do not
            // depend on it.
            await container.update { $0.configuration.reasoningConfig = nil }
            self.container = container
            self.loadedModelId = model.id
            self.templateThinking = model.chatTemplateThinking ?? RunConditions.familyThinking(model.id)
            let dt = CFAbsoluteTimeGetCurrent() - t0
            print(String(format: "[MLX] load complete in %.2fs", dt))
            let modelClass = await container.perform { context in String(reflecting: type(of: context.model)) }
            print("[MLX] model class \(modelClass)")
        } catch {
            print("[MLX] load FAILED: \(error.localizedDescription)")
            throw LLMRuntimeError.loadFailed(error.localizedDescription)
        }
    }

    private static func loadDrafter(
        _ repo: String, from downloader: HubDownloaderBridge, progress: @Sendable @escaping (Foundation.Progress) -> Void
    ) async throws -> LoadedDrafter {
        let directory = try await downloader.download(
            id: repo, revision: nil, matching: ["config.json", "*.safetensors", "*.safetensors.index.json"],
            useLatest: false, progressHandler: progress)
        let config = try modelConfig(at: directory)
        let type = config["model_type"] as? String ?? ""
        switch type {
        case "qwen3_5_mtp", "qwen3_8_mtp":
            await Qwen35TextMTPRegistration.register()
        case "qwen3" where (config["architectures"] as? [String])?.contains("Lfm2DSparkDraftModel") == true:
            await LFM2DSparkRegistration.register()
        case let name where name.hasPrefix("gemma4") || name.hasPrefix("gemma_4"):
            throw LLMRuntimeError.loadFailed("Gemma 4 helpers require MLXVLM and its Gemma 4 target. A pair loads its model with MLXLLM.")
        default:
            throw LLMRuntimeError.loadFailed("unsupported MLXLLM helper model_type '\(type)'")
        }
        let context = try await MTPDrafterModelFactory.shared.load(from: directory, using: HFTokenizerLoaderBridge())
        return LoadedDrafter(model: context.model, repo: repo, revision: HFDownloader.resolvedRevision(hfRepoId: repo))
    }

    public func unloadModel() async {
        container = nil
        draft = nil
        drafterReport = nil
        loadedModelId = nil
        templateThinking = nil
    }

    public nonisolated func generate(
        prompt: String,
        parameters: GenerationParameters
    ) -> AsyncThrowingStream<GenerationEvent, Error> {
        AsyncThrowingStream { continuation in
            let task = Task {
                var ticket: WiredMemoryTicket?
                do {
                    guard let container = await self.container else {
                        throw LLMRuntimeError.modelNotLoaded
                    }
                    ticket = try Self.wiredTicket()
                    try await self.start(ticket)

                    let mlxParameters = GenerateParameters(
                        maxTokens: parameters.maxTokens,
                        temperature: self.drafterHalf == nil ? parameters.temperature : 0,
                        topP: parameters.topP
                    )

                    let lmInput = try await container.prepare(input: UserInput(
                        prompt: prompt,
                        additionalContext: await self.templateThinking.map { ["enable_thinking": $0] }))
                    let draft = await self.draft
                    let stream: AsyncStream<Generation>
                    if let draft {
                        stream = try await container.perform(nonSendable: lmInput) { context, input in
                            // as many guesses a round as the helper was made for (mlx-swift-lm: Qwen3.5 one, LFM2.5 DSpark nine)
                            try MLXLMCommon.generate(input: input, parameters: mlxParameters, context: context,
                                                     mtpDrafter: draft.model, blockSize: draft.model.maximumBlockSize ?? 4)
                        }
                    } else {
                        stream = try await container.generate(input: lmInput, parameters: mlxParameters)
                    }

                    for await event in stream {
                        try Task.checkCancellation()
                        switch event {
                        case .chunk(let text):
                            continuation.yield(.chunk(text))
                        case .info(let info):
                            if let draft {
                                await self.report(info, draft: draft)
                            }
                            continuation.yield(.info(GenerationInfo(
                                promptTokenCount: info.promptTokenCount,
                                generationTokenCount: info.generationTokenCount,
                                promptTime: info.promptTime,
                                generateTime: info.generateTime,
                                stopReason: Self.translate(info.stopReason)
                            )))
                        case .toolCall:
                            break
                        default:
                            // 3.33.0's other events (reasoning, rejected tool calls,
                            // steering); none carries text once the reasoning protocol is
                            // cleared at load.
                            break
                        }
                    }

                    continuation.finish()
                } catch is CancellationError {
                    continuation.yield(.info(GenerationInfo(
                        promptTokenCount: 0,
                        generationTokenCount: 0,
                        promptTime: 0,
                        generateTime: 0,
                        stopReason: .cancelled
                    )))
                    continuation.finish()
                } catch {
                    continuation.finish(throwing: error)
                }
                _ = await ticket?.end()
            }

            continuation.onTermination = { _ in
                task.cancel()
            }
        }
    }

    private func report(_ info: GenerateCompletionInfo, draft: LoadedDrafter) {
        // A round adds the guesses that were right and one token of the model itself. The first token, and a last single one, come without a round.
        let accepted = info.acceptedDraftTokens ?? 0, rounds = info.speculativeDecodingTelemetry?.roundCount ?? 0
        drafterReport = DrafterReport(
            guessed: info.proposedDraftTokens ?? 0, accepted: accepted, emitted: accepted + rounds, rounds: rounds,
            repo: draft.repo, revision: draft.revision, passthroughReason: info.passthroughReason)
    }

    /// The counts and clocks of one `nativeBenchmark` call.
    public struct NativeBenchmarkResult: Sendable {
        /// token ids handed to the one prefill (the LMInput's length)
        public let prefillTokenCount: Int
        /// tokens the iterator returned (the first is the pick from the prefill logits)
        public let decodeTokenCount: Int
        /// TokenIterator.promptPrefillTime (prepare) + the wait for the first token: mlx-swift-lm's promptTime
        public let prefillSeconds: Double
        /// first token -> last token: mlx-swift-lm's generateTime
        public let decodeSeconds: Double
        /// the prefill step passed (`nativeStep`), or the longest chunk where none was
        public let prefillStepSize: Int
        /// Positions in each prefill segment.
        public let prefillChunks: [Int]
        public let modelClass: String
        public var prefillSplit: String { prefillChunks.map(String.init).joined(separator: "+") }
        /// the first ids, for the record (the rest follow from the seed)
        public let firstTokenIds: [Int]
        public let seed: UInt64
        /// the ids are drawn below it (config.json vocab_size)
        public let vocabSize: Int
        /// the wired limit held during the call (`BENCH_MLX_WIRED=1`); `nil` = none
        public let wiredLimitBytes: Int?
        /// mlx-swift-lm's definitions, the ones the app's MLX records use (BenchmarkRunner)
        public var prefillTokensPerSecond: Double { Double(prefillTokenCount) / prefillSeconds }
        public var decodeTokensPerSecond: Double { Double(decodeTokenCount) / decodeSeconds }
    }

    /// `--mlx-native-step package|<n>`: the prompt step `nativeBenchmark` hands the package.
    public nonisolated(unsafe) static var nativeStep = MLXNativeStep.standard
    public nonisolated static var nativeHarnessSuffix: String { nativeStep.harnessSuffix + textClassSuffix + attentionSuffix }

    /// `native-benchmark-<P>x<D>` on the MLX Swift engine, after mlx-lm's own benchmark
    /// (mlx_lm/benchmark.py: random token ids below the config's vocab_size, EOS cleared,
    /// `max_tokens` = D): P token ids below the model's vocab_size (its
    /// config.json, as mlx-lm reads it), drawn by SplitMix64 from seed 0 as Apple's llm-benchmark
    /// and the Core AI port here do (CoreAIRuntime.randomPrompt; no text, no tokenizer, no chat
    /// template), go to one `TokenIterator`, whose model prepares the prompt, and
    /// the iterator runs to `maxTokens` = D: `TokenIterator.next()` stops only there; the EOS check
    /// lives in `generate(...)`, which this path does not call, so the model's output cannot end
    /// the decode. Greedy (temperature 0), as mlx-lm's default sampler. The timing cut points are
    /// mlx-swift-lm's own (`runSynchronousGenerationLoop`): prefill = prepare + the wait for the
    /// first token, decode = the first token to the last, and the rates the app's MLX records use.
    public func nativeBenchmark(prefillTokens: Int, decodeTokens: Int, seed: UInt64 = 0) async throws
        -> NativeBenchmarkResult
    {
        guard let container else { throw LLMRuntimeError.modelNotLoaded }
        let modelDirectory = try await container.modelDirectory
        let vocab = try Self.vocabSize(at: modelDirectory)
        var state = seed &+ 0x9E37_79B9_7F4A_7C15
        let ids: [Int32] = (0..<prefillTokens).map { _ in
            // SplitMix64 (CoreAIRuntime.randomPrompt): one fixed sequence per seed on every device
            state &+= 0x9E37_79B9_7F4A_7C15
            var z = state
            z = (z ^ (z >> 30)) &* 0xBF58_476D_1CE4_E5B9
            z = (z ^ (z >> 27)) &* 0x94D0_49BB_1331_11EB
            return Int32((z ^ (z >> 31)) % UInt64(vocab))
        }
        let prefill = MLXNativePrefill(promptCount: prefillTokens, step: Self.nativeStep)
        struct Clocks: Sendable {
            let modelClass: String
            let count: Int
            let prefillSeconds: Double
            let decodeSeconds: Double
        }
        let ticket = try Self.wiredTicket()
        try await start(ticket)
        let clocks: Clocks
        do {
            clocks = try await container.perform { context in
                let input = LMInput(tokens: MLXArray(ids))
                let parameters = GenerateParameters(maxTokens: decodeTokens, temperature: 0, prefill: prefill.parameters)
                var iterator = try TokenIterator(input: input, model: context.model, parameters: parameters)
                var start = Date.timeIntervalSinceReferenceDate
                var promptWait: TimeInterval = 0
                var count = 0
                while let _ = iterator.next() {
                    if count == 0 {
                        let now = Date.timeIntervalSinceReferenceDate
                        promptWait = now - start
                        start = now
                    }
                    count += 1
                }
                let decodeSeconds = Date.timeIntervalSinceReferenceDate - start
                // TokenIterator keeps one step in flight (asyncEval); finish it before returning.
                // The default stream of the default device: mlx-swift 0.33's `Stream()` is a new stream,
                // whose synchronize would not wait for that step (0.31.6's was the default stream).
                Stream.defaultStream(Device.defaultDevice()).synchronize()
                return Clocks(modelClass: String(reflecting: type(of: context.model)), count: count, prefillSeconds: iterator.promptPrefillTime + promptWait,
                              decodeSeconds: decodeSeconds)
            }
        } catch {
            _ = await ticket?.end()
            throw error
        }
        _ = await ticket?.end()
        let chunks = prefill.chunks
        guard chunks.reduce(0, +) == ids.count else {
            throw LLMRuntimeError.generationFailed("Incomplete MLX prefill progress for \(clocks.modelClass)")
        }
        return NativeBenchmarkResult(
            prefillTokenCount: ids.count, decodeTokenCount: clocks.count,
            prefillSeconds: clocks.prefillSeconds, decodeSeconds: clocks.decodeSeconds,
            prefillStepSize: prefill.stepSize, prefillChunks: chunks, modelClass: clocks.modelClass,
            firstTokenIds: ids.prefix(8).map { Int($0) }, seed: seed, vocabSize: vocab,
            wiredLimitBytes: wiredLimitBytes)
    }

    private static func modelConfig(at directory: URL) throws -> [String: Any] {
        let data = try Data(contentsOf: directory.appendingPathComponent("config.json"))
        return try JSONSerialization.jsonObject(with: data) as? [String: Any] ?? [:]
    }

    /// config.json's vocab_size, or text_config.vocab_size (mlx_lm/benchmark.py reads the same two).
    static func vocabSize(at directory: URL) throws -> Int {
        let config = try modelConfig(at: directory)
        if let v = config["vocab_size"] as? Int, v > 0 { return v }
        if let text = config["text_config"] as? [String: Any], let v = text["vocab_size"] as? Int, v > 0 {
            return v
        }
        throw LLMRuntimeError.loadFailed("no vocab_size in \(directory.path)/config.json")
    }

    private static func translate(_ reason: GenerateStopReason) -> GenerationInfo.StopReason {
        switch reason {
        case .stop: return .stop
        case .length: return .length
        case .cancelled: return .cancelled
        @unknown default: return .stop
        }
    }
}

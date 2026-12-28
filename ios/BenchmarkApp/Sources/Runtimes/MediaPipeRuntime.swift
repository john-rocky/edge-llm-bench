#if canImport(LiteRTLM)
import Foundation
// LiteRT-LM 0.12.0 is pre-concurrency: its `Engine` is an actor but `Conversation`
// isn't Sendable, so awaiting `engine.createConversation(...)` from this actor trips
// strict actor-isolation. `@preconcurrency` treats LiteRTLM types with the legacy
// rules (the Conversation is only ever used within this one runGenerate scope).
@preconcurrency import LiteRTLM

/// Lets a LiteRT-LM framework built from the OSS tree find a prebuilt GPU accelerator.
///
/// LiteRT's accelerator registry (`litert/runtime/accelerators/gpu_registry.cc`) registers a
/// statically linked accelerator first (the released `CLiteRTLM.xcframework` carries one); only
/// when none is linked does it `dlopen` `libLiteRtMetalAccelerator.dylib` by bare name, and
/// LiteRT-LM sets no runtime library dir. dyld resolves a bare name against the working
/// directory, so when the app bundle carries the dylib in `Frameworks/` (signed, embedded) this
/// makes that folder the working directory and opens the dylib by absolute path first. With the
/// released framework the folder holds no dylib and this is a no-op; the working directory is left
/// in `Frameworks/` for the process lifetime because the runtime may open the top-k sampler dylib
/// lazily (the app addresses its own files by absolute path throughout).
enum LiteRTPrebuiltAccelerator {
    static let dylibNames = ["libLiteRtMetalAccelerator.dylib", "libLiteRtTopKMetalSampler.dylib"]

    /// Returns one status per dylib name ("loaded", "absent", or the dlopen error). Idempotent:
    /// a second call re-opens an already loaded image (dlopen returns the same handle).
    @discardableResult
    static func prepare() -> [String: String] {
        guard let frameworks = Bundle.main.privateFrameworksPath else { return [:] }
        var status: [String: String] = [:]
        var present = false
        for name in dylibNames {
            let path = (frameworks as NSString).appendingPathComponent(name)
            guard FileManager.default.fileExists(atPath: path) else { status[name] = "absent"; continue }
            present = true
            FileManager.default.changeCurrentDirectoryPath(frameworks)
            let handle = dlopen(path, RTLD_NOW | RTLD_GLOBAL)
            status[name] = handle != nil ? "loaded" : (dlerror().map { String(cString: $0) } ?? "dlopen failed")
        }
        if present {
            let line = "INFO: prebuilt GPU accelerator dylibs in Frameworks/: \(status)\n"
            FileHandle.standardError.write(line.data(using: .utf8)!)
        }
        return status
    }
}

/// Lets the Mac's log say which library does the arithmetic on the CPU.
///
/// LiteRT-LM names it, with the operations it takes of each graph ("Replacing 1921 out of 2091 node(s) with delegate
/// (YNNPackDelegate) ..."), at its most talkative log level only. A release build on a Mac starts at the level above it
/// (LiteRT `tflite/minimal_logging_default.cc`), one on Android at that level. The engine hands its graphs out while it opens a model,
/// so the level is lowered for that time only: nothing more than before is printed once a prompt runs.
/// `scripts/litertlm_cpu_mac.py` reads the lines into the record. The iPhone's app is left as it is: LiteRT-LM never chooses YNNPACK there.
enum LiteRTGraphLog {
    static func lower() { set(0) }    // kLiteRtLmLogSeverityVerbose
    static func restore() { set(2) }  // kLiteRtLmLogSeverityInfo

    /// `litert_lm_set_min_log_level` of the C interface, which the Swift package does not offer. Looked up by name, so that a
    /// framework without it still runs. Its result (a status since v0.19.0, nothing before) is not read.
    private static func set(_ level: Int32) {
        #if os(macOS)
        guard let symbol = dlsym(UnsafeMutableRawPointer(bitPattern: -2), "litert_lm_set_min_log_level") else { return }  // RTLD_DEFAULT
        unsafeBitCast(symbol, to: (@convention(c) (Int32) -> Void).self)(level)
        #endif
    }
}

extension BenchmarkInfo {
    /// The prefill turn at `index` (token count, tokens per second), nil when the engine reported
    /// fewer turns. From LiteRT-LM v0.19.0 one message can run more than one prefill turn (the
    /// Mac's 1K task: the 1,355-token prompt, then a later turn), and `lastPrefillTokenCount` then
    /// reads the later one (392 on 2026-10-31). The turn lists come from
    /// `patches/litert-lm-swift-benchmarkinfo-turns.patch`.
    func prefillTurn(_ index: Int) -> (count: Int, tokensPerSecond: Double)? {
        guard index >= 0, index < prefillTokenCounts.count, index < prefillTokensPerSecond.count else { return nil }
        return (prefillTokenCounts[index], prefillTokensPerSecond[index])
    }

    /// Every turn's token counts, for the console (`YARDSTICK_NOTE litert_turns`).
    var turnsNote: String {
        "prefill=\(prefillTokenCounts) decode=\(decodeTokenCounts)"
    }
}


/// LiteRT-LM adapter — wraps Google's official `google-ai-edge/LiteRT-LM`
/// Swift API (`import LiteRTLM`, ≥ 0.12.0).
///
/// Loads `.litertlm` bundles (e.g. `litert-community/gemma-4-E2B-it-litert-lm`)
/// and drives generation through `Engine` → `Conversation.sendMessageStream`.
/// The decode backend is Metal GPU (`.gpu`) unless the adapter is created with
/// `backend: .cpu` (Mac CLI `--litert-backend cpu`): then the engine runs LiteRT's
/// XNNPACK CPU path and the record's `runtime` reads `litert-lm-cpu`, the arm id the
/// Android CLI stamps — cpu and gpu rows are different arms and never pool.
///
/// This replaces the deprecated MediaPipe Tasks GenAI 0.10.x (`.task`) path,
/// which was iOS-only and could not read Gemma 4. The 0.12.0 package ships an
/// `ios-arm64` + `macos-arm64` xcframework, so it runs on both the iOS app
/// and the macOS `yardstick` CLI.
///
/// The runtime kind is still `.mediaPipe` (raw value `"litert-lm"`) for
/// source/JSONL stability.
public actor MediaPipeRuntime: LLMRuntime {
    /// See `loadModel`: whether to ask the engine for its benchmark counters.
    public nonisolated(unsafe) static var engineBenchmarkCounters = true
    /// Backend for runtimes created without an explicit one (`--litert-backend cpu|gpu`).
    public nonisolated(unsafe) static var launchBackend: ComputeBackend = .gpu
    /// Diagnostic: also send each prompt through the non-streaming API and log the reply.
    public nonisolated(unsafe) static var debugSyncSend = false
    /// `--litert-output-cap engine`: ask the engine to stop at the task's output budget
    /// (`sendMessageStream(_:maxOutputTokens:)`, v0.16+ API) instead of letting it run on to its
    /// context bound after the app's cap (the DRAIN branch in `runGenerate`). The engine's decode
    /// counters then cover exactly the budget, as the Android CLI's `--max_output_tokens` rows do,
    /// and a launch at an 8,192-token allocation does not decode thousands of uncounted tokens
    /// between run 1 and run 2 (2026-10-17). Default on to match Android's
    /// `--max_output_tokens` single-turn benchmark behavior (`--litert-output-cap drain` restores
    /// the legacy unbounded drain path).
    public nonisolated(unsafe) static var engineOutputCap = true
    /// `--litert-native-engine one|new`: what the calls of one `native-benchmark-<P>x<D>` launch run on. `one`
    /// (the default) loads the model once and opens a new conversation for each pass, as the llama.cpp and MLX
    /// adapters do; `new` is LiteRT-LM's `benchmark()`, which builds and releases an engine in every call (the
    /// rows before 2026-12-23, `nativeHarnessSuffix` "").
    public enum NativeEngine: String, Sendable { case one, new }
    public nonisolated(unsafe) static var nativeEngine: NativeEngine = .one
    public enum NativePrompt: String, Sendable { case fill, text }
    public nonisolated(unsafe) static var nativePrompt: NativePrompt = .fill
    /// `--litert-sampler file|top1`: how each token is picked, in the forced passes and the text tasks. `file` (the
    /// default) passes no sampler, so the engine uses the one the model file names, or the most likely token where
    /// it names none; it is seeded anew for each conversation (the file's seed, 0 without one).
    /// `top1` takes the most likely token. The endurance session keeps the sampler of its own protocol.
    public enum SamplerPick: String, Sendable { case file, top1 }
    public nonisolated(unsafe) static var samplerPick: SamplerPick = .file
    /// `--litert-drafter on|off`: a text task with or without the helper model that guesses the next tokens for the large
    /// one to check (`SpeculativeDecodingConfig`). Both take the most likely token each time (`samplerPick`). `nil` (no
    /// flag) says nothing, and the engine's default holds: off. With `on` a file without a helper model fails to load.
    public enum Drafter: String, Sendable { case on, off, adaptive }
    public nonisolated(unsafe) static var drafter: Drafter?
    /// The switches in a native record's harness stamp: rows of two settings never read as one series, and a
    /// row without any suffix is `benchmark()` with the model file's sampler.
    public nonisolated static var nativeHarnessSuffix: String {
        (nativeEngine == .one ? "+litert-one-engine" : "") + (samplerPick == .top1 ? "+litert-top1" : "")
            + (nativePrompt == .text ? "+text-prompt" : "")
    }
    /// `conditions.enginePackage` of a native record: what our copy of LiteRT-LM's Swift package changes so that
    /// the passes can share an engine; `nil` where `benchmark()` ran. The patches touch the Swift wrapper only
    /// (`patches/litert-lm-swift-*.patch`); the engine is the binary `engineArtifact` names by its sha256.
    public nonisolated static func nativePackageNote(engineArtifact: String?) -> String? {
        guard nativeEngine == .one else { return nil }
        let released = engineArtifact.map { $0.hasPrefix("CLiteRTLM") && $0.contains(".xcframework.zip@v") } ?? false
        return "LiteRT-LM's Swift package with one method made public (Engine.initializeForBenchmark) and every turn's counters added to BenchmarkInfo; "
            + (released ? "the engine is the released binary" : "the engine is the binary engineArtifact names")
    }
    /// `conditions.sampler`: what picks the tokens, read from the model file (`LLMCapability.defaultSamplerParams`) once
    /// and after the timed part.
    public var samplerWords: String {
        if Self.samplerPick == .top1 { return "greedy" }
        guard let path = samplerFile else { return "model file" }
        if let read = samplerRead, read.path == path { return read.words }
        var words = "model file: its sampler could not be read"
        if let params = LiteRTLM.ModelInfo(modelPath: path)?.llm?.defaultSamplerParams {
            // engine_settings.cc: with no sampler in the file, or no k, the CPU and the GPU take top-k 1.
            let temperature = String(format: "temperature %g", params.temperature)
            switch params.type.rawValue {  // LiteRtLmSamplerType (c/engine.h): 0 unspecified, 1 top-k, 2 top-p, 3 greedy
            case 3: words = "model file: greedy"
            case 0 where params.topK == 0: words = "model file: none, the engine's top-k 1"
            case 1: words = "model file: top-k \(params.topK), \(temperature)"
            default: words = "model file: top-k \(params.topK), " + String(format: "top-p %g, ", params.topP) + temperature
            }
        }
        samplerRead = (path, words)
        return words
    }
    /// `--litert-ynnpack on|off`: the CPU backend's YNNPACK kernels (`ExperimentalFlags.enableYnnpack`)
    /// instead of XNNPACK's; nil leaves the engine's default. Only a LiteRT-LM built with YNNPACK
    /// (`--define=litert_enable_ynnpack=true`) and an API that has the flag, compiled in with the
    /// LITERTLM_YNNPACK condition (build_xctest.sh SWIFT_CONDITIONS), takes it.
    public nonisolated(unsafe) static var enableYnnpack: Bool?
    /// `ExperimentalFlags.filterChannelContentFromKvCache` for the next `loadModel`. Off (the default
    /// here) keeps every decoded token in the KV, as llama.cpp, MLX and ExecuTorch do: a single-turn
    /// cell does not rewind and re-prefill to strip the `<think>` channel after decode. The endurance
    /// session turns it on (the engine's own default), so its multi-turn conversation drops each turn's
    /// `<think>` content from the KV, as the 2026-09 endurance sessions did (methodology/endurance.md).
    public nonisolated(unsafe) static var filterChannelContentFromKvCache = false
    public let kind: RuntimeKind = .mediaPipe
    public let isAvailable: Bool = true
    public nonisolated let supportedModels: [ModelInfo] = ModelCatalog.liteRTLM

    public private(set) var loadedModelId: String?

    /// Compute backend for the engine (arm identity, see the type doc).
    public enum ComputeBackend: String, Sendable { case cpu, gpu }
    public nonisolated let backend: ComputeBackend
    /// `litert-lm` for the Metal GPU arm (every Apple row so far), `litert-lm-cpu` for
    /// the CPU arm — the same spelling as the Android CLI's records.
    /// A run with `--litert-drafter` ends in `-drafter-on` or `-drafter-off`: an arm of its own.
    public var recordRuntimeLabel: String {
        (backend == .cpu ? "\(kind.rawValue)-cpu" : kind.rawValue) + (Self.drafter.map { "-drafter-\($0.rawValue)" } ?? "")
    }
    /// `LLMRuntime.harnessSuffix`: where a task run stops at its output budget (`engineOutputCap`:
    /// the engine's turn ends at the budget and decode reads the engine's counters; drain: the app
    /// caps the stream and decode reads its wall clock) and the channel KV filter `loadModel` turns
    /// off. Rows stamped before 2026-11-10 drained with the engine's default filter (on). The last part says which
    /// sampler ran (`samplerPick`); rows without one passed top-k 40 at the task's temperature 0.
    public var harnessSuffix: String {
        "+litert-cap-\(Self.engineOutputCap ? "engine" : "drain")-kvfilter-off"
            + (Self.samplerPick == .top1 ? "+litert-top1" : "+litert-file-sampler")
    }
    /// The engine runs nothing at load on the CPU or the GPU (v0.21.0 `runtime/executor/llm_litert_compiled_model_executor.cc`).
    public var firstPassState: PassState? { .firstPass }
    private var cacheDirectory: String {
        #if YARDSTICK_MAC_RELEASE
        if let directory = ProcessInfo.processInfo.environment["BENCH_LITERT_CACHE_DIR"] {
            return directory
        }
        #endif
        return EnginePins.liteRTCaches
    }

    private var engineBackend: Backend { backend == .cpu ? .cpu() : .gpu }

    private var engine: Engine?
    private var engineOpening: EngineOpening?
    private var samplerFile: String?
    private var samplerRead: (path: String, words: String)?
    /// The engine of the forced passes (`loadNativeBenchmark`); never the task runs' engine.
    private var nativeEngineLoaded: Engine?
    private var nativeOpening: EngineOpening?
    private var nativeMessage = "How are you"
    private var modelPath: String?
    /// What the helper model did in the last task run, by the engine's own counters; `nil` where it guessed nothing.
    private var drafted: DrafterReport?
    /// `enable_thinking` handed to the model file's chat template (`ModelInfo.chatTemplateThinking`,
    /// the setting every arm of the family runs: budget-mode-rule); `nil` = nothing passed, the
    /// template's own default decides.
    private var templateThinking: Bool?
    // LiteRT-LM pre-allocates KV for `maxNumTokens`, so an over-provisioned context
    // inflates peak memory for short tasks. Sized to the task's output budget by
    // `prepareContext` (called before loadModel); default covers a long-ish chat.
    private var contextBudget = 2048

    public init(backend: ComputeBackend = .gpu) { self.backend = backend }

    /// Size the LiteRT-LM context (KV pre-allocation = `maxNumTokens`) to ≈ prompt + output.
    /// LiteRT-LM rejects any prompt longer than `maxNumTokens` (`INVALID_ARGUMENT: Input token
    /// ids are too long`), so the runner passes prompt+output here; a 128-token short-chat still
    /// gets a small KV, while a long-context task gets one sized to its prompt. (Still not
    /// directly comparable to a dynamic-KV runtime like MLX — disclosed — but no longer wrong.)
    public func prepareContext(maxContextTokens: Int) async {
        contextBudget = max(256, maxContextTokens)
    }

    public func loadModel(
        _ model: ModelInfo,
        progress: @Sendable @escaping (Double) -> Void
    ) async throws {
        guard supportedModels.contains(where: { $0.id == model.id }) else {
            throw LLMRuntimeError.modelNotInCatalog(model.id)
        }

        // Enable LiteRT-LM's benchmark counters so generation can report *real*
        // tokenizer token counts + tok/s (via Conversation.getBenchmarkInfo),
        // instead of estimating from streamed chunks. Must opt in first.
        // `engineBenchmarkCounters == false` (launch arg `--litert-engine-counters off`)
        // leaves the flag off: on LiteRT-LM main after v0.17.1 the same flag also puts the
        // engine into its benchmark mode, which replaces the real prompt with synthetic
        // prefill tokens (2026-09-25, main@1dadd00c on iOS: promptTokenCount 8-9 and an
        // answer to a prompt the app never sent). Rates then come from the app's wall
        // clock and the token counts from the tokenizer-free fallback.
        ExperimentalFlags.optIntoExperimentalAPIs()
        ExperimentalFlags.enableBenchmark = Self.engineBenchmarkCounters
        // Single-turn benchmarks should not rewind and re-prefill to strip `<think>` channel
        // tokens after decode (matching llama.cpp, MLX, and ExecuTorch); the endurance session
        // turns the filter on before its load (see `filterChannelContentFromKvCache`).
        ExperimentalFlags.filterChannelContentFromKvCache = Self.filterChannelContentFromKvCache
        #if LITERTLM_YNNPACK
        if let ynnpack = Self.enableYnnpack {
            ExperimentalFlags.enableYnnpack = ynnpack
        }
        #endif

        let snapshot = try await HFDownloader.snapshot(for: model, runtime: kind, progress: progress)
        let modelFile = try locateModelFile(in: snapshot, expected: model.primaryFile)

        do {
            // maxNumTokens caps the working context (and the KV LiteRT-LM pre-allocates);
            // sized to the task via `prepareContext` so short tasks don't reserve a huge KV.
            // The per-run output budget is enforced separately in `runGenerate`.
            let config = try EngineConfig(
                modelPath: modelFile.path,
                backend: engineBackend,
                maxNumTokens: contextBudget,
                cacheDir: cacheDirectory,
                speculativeDecodingConfig: Self.drafter.map { SpeculativeDecodingConfig(mode: $0 == .on ? .on : $0 == .adaptive ? .adaptive : .off) }
            )
            // An OSS-built framework has no built-in GPU accelerator; give the registry the
            // embedded prebuilt dylib (no-op with the released framework, see the type doc).
            LiteRTPrebuiltAccelerator.prepare()
            let engine = Engine(engineConfig: config)
            if backend == .cpu { LiteRTGraphLog.lower() }
            defer { if backend == .cpu { LiteRTGraphLog.restore() } }
            let called = SteadyClock.seconds()
            try await engine.initialize()
            engineOpening = EngineOpening(called: called, returned: SteadyClock.seconds())
            self.engine = engine
            self.modelPath = modelFile.path
            self.samplerFile = modelFile.path
            self.loadedModelId = model.id
            self.templateThinking = model.chatTemplateThinking ?? RunConditions.familyThinking(model.id)
        } catch {
            throw LLMRuntimeError.loadFailed(error.localizedDescription)
        }
    }

    public func unloadModel() async {
        engine = nil
        engineOpening = nil
        nativeEngineLoaded = nil
        nativeOpening = nil
        modelPath = nil
        loadedModelId = nil
        templateThinking = nil
    }

    /// Every conversation this runtime opens: the sampler, and the catalog's thinking setting when
    /// it has one (`nil` = no thinking config, the config every model had before).
    /// Nonisolated, so the config is a fresh value the call can send to the engine (an
    /// actor-isolated result is not: the non-Sendable config would stay in this actor's region).
    private nonisolated static func conversationConfig(
        _ sampler: SamplerConfig?, thinking: Bool?
    ) -> ConversationConfig {
        ConversationConfig(
            samplerConfig: sampler,
            thinkingConfig: thinking.map { ThinkingConfig(enableThinking: $0) })
    }

    /// What the chat template was told about thinking when the catalog sets it; otherwise no
    /// conditions, as before.
    public var recordConditions: RunConditions? {
        get async {
            RunConditions(chatTemplate: nil, thinking: templateThinking.map { .passed($0) }, sampler: samplerWords,
                          speculativeDecoding: Self.drafter.map { $0 != .off }, drafter: drafted)
        }
    }

    /// LiteRT-LM's own benchmark entry point (`LiteRTLM.benchmark`), which prefills
    /// `prefillTokens` and decodes `decodeTokens` and reports the engine's internal
    /// counters. This is the direct analogue of Cactus's `cactus_benchmark_tokens`,
    /// so the two engines can be compared on their own instruments rather than
    /// through this app's streaming path. It is a card-reconciliation instrument
    /// (a forced prefill with no prompt), not a cross-runtime one — the cross-arm
    /// prefill row comes from the task path in `runGenerate`.
    ///
    /// Stands apart from `loadModel`: `benchmark` builds its own `Engine`, so call it
    /// on a runtime with no model loaded.
    ///
    /// LiteRT-LM's own `BenchmarkInfo` is not `Sendable`, so its fields are copied out
    /// here rather than crossing the actor boundary.
    public struct NativeBenchmarkInfo: Sendable {
        public let prefillTokenCount: Int
        public let decodeTokenCount: Int
        public let prefillTokensPerSecond: Double
        public let decodeTokensPerSecond: Double
        /// The engine's own number: the prompt's time plus one mean decode step. Nothing times it.
        public let timeToFirstTokenSeconds: Double
        public let initTimeSeconds: Double
        /// From the end of the prompt to the first output token, at most (`EngineOpening.firstStepAtMost`).
        public let firstStepAtMostSeconds: Double?
    }

    /// - Parameter maxNumTokens: the engine's context (KV) budget. Passed **explicitly and
    ///   without relying on a default** on purpose: `maxNumTokens` is a local patch to the
    ///   vendored (and gitignored) LiteRT-LM Swift package, so re-vendoring the stock package
    ///   must break the build here rather than silently reverting the context to the stock
    ///   `max(prefill, decode) + 32` — 1056 at 1024x256, where the protocol says 2048.
    ///   See `ios/BenchmarkApp/Vendored-patches/README.md`.
    public func nativeBenchmark(
        _ model: ModelInfo,
        prefillTokens: Int,
        decodeTokens: Int,
        maxNumTokens: Int
    ) async throws -> NativeBenchmarkInfo {
        let modelFile = try await prepareNativeBenchmark(model)
        let info = try await LiteRTLM.benchmark(
            modelPath: modelFile.path,
            backend: engineBackend,
            prefillTokens: prefillTokens,
            decodeTokens: decodeTokens,
            cacheDir: cacheDirectory,
            prompt: try Self.nativeText(prefillTokens),
            maxNumTokens: maxNumTokens,  // as upstream added it (and the patch for older tags)
            samplerConfig: try Self.samplerConfig()
        )
        return Self.nativeInfo(info) { EngineOpening.firstStepAtMost(afterOpeningThatTook: $0.initTimeInSecond, span: $0.initToFirstTokenTimeInSecond, promptTook: $1) }
    }

    private nonisolated static func nativeText(_ prefillTokens: Int) throws -> String {
        guard nativePrompt == .text else { return "How are you" }
        // Mirror gen_task_prompts.native_text. Only LiteRT-LM tokenizes and truncates the message.
        let lengths = [1024, 2048, 3072, 4096, 7168, 8192, 15360, 16384, 31744, 32768]
        let target = lengths.first { $0 >= prefillTokens } ?? 32768
        guard let task = BenchmarkTaskCatalog.all.first(where: { $0.id == "long-context-\(target)-gen256" }) else {
            throw LLMRuntimeError.modelNotLoaded
        }
        let text = task.prompt
        let words = text.split(whereSeparator: \.isWhitespace).count
        return Array(repeating: text, count: (2 * prefillTokens + words - 1) / words).joined(separator: "\n")
    }

    /// The model file and the engine-wide flags, the same for both ways of running the forced passes.
    private func prepareNativeBenchmark(_ model: ModelInfo) async throws -> URL {
        let snapshot = try await HFDownloader.snapshot(for: model, runtime: kind, progress: { _ in })
        let modelFile = try locateModelFile(in: snapshot, expected: model.primaryFile)
        ExperimentalFlags.optIntoExperimentalAPIs()
        #if LITERTLM_YNNPACK
        if let ynnpack = Self.enableYnnpack {
            ExperimentalFlags.enableYnnpack = ynnpack
        }
        #endif
        samplerFile = modelFile.path
        return modelFile
    }

    /// `nil` = the model file's own sampler. With k = 1 the engine reads neither the temperature nor top-p
    /// (v0.21.0 `runtime/components/sampling_cpu_util.cc`, `top_k_gpu_sampler.cc`); 1 and 1 are what its command
    /// line passes with `--sampler_top_k=1` alone.
    private nonisolated static func samplerConfig() throws -> SamplerConfig? {
        samplerPick == .top1 ? try SamplerConfig(topK: 1, topP: 1, temperature: 1) : nil
    }

    /// Loads the model once for `nativeBenchmarkPass`, with the settings `benchmark()` loads it with: every
    /// conversation of this engine then runs a prompt of exactly `prefillTokens` ids and a reply of exactly
    /// `decodeTokens` steps, stop tokens ignored (v0.21.0 `runtime/core/session_utils.cc`, `tasks.cc`).
    /// `Engine.initializeForBenchmark` is internal in the package; `patches/litert-lm-swift-engine-benchmark-public.patch`
    /// opens it.
    public func loadNativeBenchmark(
        _ model: ModelInfo,
        prefillTokens: Int,
        decodeTokens: Int,
        maxNumTokens: Int
    ) async throws {
        let modelFile = try await prepareNativeBenchmark(model)
        nativeMessage = try Self.nativeText(prefillTokens)
        // `Conversation.getBenchmarkInfo()` refuses without it; `benchmark()` sets it for its own call.
        ExperimentalFlags.enableBenchmark = true
        let engine = Engine(engineConfig: try EngineConfig(
            modelPath: modelFile.path,
            backend: engineBackend,
            maxNumTokens: maxNumTokens,
            cacheDir: cacheDirectory
        ))
        if backend == .cpu { LiteRTGraphLog.lower() }
        defer { if backend == .cpu { LiteRTGraphLog.restore() } }
        let called = SteadyClock.seconds()
        try await engine.initializeForBenchmark(prefillTokens: prefillTokens, decodeTokens: decodeTokens)
        nativeOpening = EngineOpening(called: called, returned: SteadyClock.seconds())
        nativeEngineLoaded = engine
    }

    /// One forced pass on the engine `loadNativeBenchmark` left, in a conversation of its own.
    public func nativeBenchmarkPass() async throws -> NativeBenchmarkInfo {
        guard let engine = nativeEngineLoaded, let opening = nativeOpening else { throw LLMRuntimeError.modelNotLoaded }
        return try await Self.nativePass(on: engine, opening: opening, message: nativeMessage)
    }

    /// The body of `benchmark()` after its engine is up (v0.21.0 `swift/Benchmark.swift`): the chosen message, a new
    /// conversation, the counters. The conversation ends with this function, before the next one opens: the engine
    /// then starts from an empty context instead of keeping this one's beside it, and its counters are this pass's
    /// alone (`runtime/core/engine_advanced_impl.cc`, "Each session will have its own benchmark info").
    /// Nonisolated for the reason `conversationConfig` is.
    private nonisolated static func nativePass(on engine: Engine, opening: EngineOpening, message: String) async throws -> NativeBenchmarkInfo {
        let conversation = try await engine.createConversation(
            with: ConversationConfig(samplerConfig: try samplerConfig()))
        let sent = SteadyClock.seconds()
        _ = try await conversation.sendMessage(Message(message))
        return nativeInfo(try conversation.getBenchmarkInfo()) {
            opening.firstStepAtMost(sent: sent, span: $0.initToFirstTokenTimeInSecond, openingTook: $0.initTimeInSecond, promptTook: $1)
        }
    }

    /// `firstStep` gets the counters and the prompt's seconds.
    private nonisolated static func nativeInfo(
        _ info: BenchmarkInfo, firstStep: (BenchmarkInfo, Double) -> Double?
    ) -> NativeBenchmarkInfo {
        // One pass sends one message: its first prefill turn is the synthetic prompt.
        let prefill = info.prefillTurn(0)
        FileHandle.standardError.write("YARDSTICK_NOTE litert_turns \(info.turnsNote) prompt_turn=0\n".data(using: .utf8)!)
        return NativeBenchmarkInfo(
            prefillTokenCount: prefill?.count ?? 0,
            decodeTokenCount: info.lastDecodeTokenCount,
            prefillTokensPerSecond: prefill?.tokensPerSecond ?? 0,
            decodeTokensPerSecond: info.lastDecodeTokensPerSecond,
            timeToFirstTokenSeconds: info.timeToFirstTokenInSecond,
            initTimeSeconds: info.initTimeInSecond,
            firstStepAtMostSeconds: prefill.flatMap { $0.tokensPerSecond > 0 ? firstStep(info, Double($0.count) / $0.tokensPerSecond) : nil }
        )
    }

    // MARK: - Endurance (multi-turn) session

    /// Outcome of the endurance turn loop (per-turn records travel through the
    /// `onTurn` callback; see `EnduranceSession`).
    public struct EnduranceLoopOutcome: Sendable {
        /// completed | crash | hang | empty-output
        public let status: String
        public let failureDetail: String?
    }

    /// Watchdog needs to poke `Conversation.cancel()` from a detached task;
    /// the box makes the single non-Sendable capture explicit.
    private final class ConversationCancelBox: @unchecked Sendable {
        private let conversation: Conversation
        init(_ c: Conversation) { conversation = c }
        func cancel() { try? conversation.cancel() }
    }

    private final class TurnWatchdogState: @unchecked Sendable {
        private let lock = NSLock()
        private var lastEvent = CFAbsoluteTimeGetCurrent()
        private var finished = false
        private var fired: String?
        func touch() { lock.lock(); lastEvent = CFAbsoluteTimeGetCurrent(); lock.unlock() }
        func finish() { lock.lock(); finished = true; lock.unlock() }
        func fire(_ reason: String) { lock.lock(); fired = fired ?? reason; lock.unlock() }
        var lastEventTime: CFAbsoluteTime { lock.lock(); defer { lock.unlock() }; return lastEvent }
        var isFinished: Bool { lock.lock(); defer { lock.unlock() }; return finished }
        var firedReason: String? { lock.lock(); defer { lock.unlock() }; return fired }
    }

    /// The endurance turn loop (`methodology/endurance.md`): one engine
    /// process, one conversation whose KV accumulates across scripted turns,
    /// for `task.minutes` of wall clock. Per-turn output is capped natively
    /// (`maxOutputTokens` — v0.16+ API, so no post-cap drain and the engine's
    /// per-turn decode counters cover exactly the measured tokens; the 0.12-era
    /// cap-by-draining in `runGenerate` is unnecessary here). When the next
    /// turn would not fit `contextTokens`, the conversation is replaced (a
    /// rollover) — the chat-app behavior, recorded, never silent widening.
    ///
    /// LiteRT-LM-only by design, like `nativeBenchmark`: the loop needs
    /// `getTokenCount` / per-turn `getBenchmarkInfo` / a persistent
    /// conversation, which the generic `LLMRuntime` surface does not expose.
    public func enduranceChat(
        task: EnduranceChatTask,
        contextTokens: Int,
        onTurn: @Sendable @escaping (EnduranceTurnRecord) -> Void
    ) async throws -> EnduranceLoopOutcome {
        guard let engine else { throw LLMRuntimeError.modelNotLoaded }

        let stallSeconds: Double = 180      // no stream event for this long => hang
        let turnCapSeconds: Double = 600    // absolute per-turn bound => hang
        let duration = Double(task.minutes) * 60
        let cap = task.parameters.maxTokens

        let sampler = try SamplerConfig(
            topK: 40,
            topP: task.parameters.topP,
            temperature: task.parameters.temperature
        )
        func makeConversation() async throws -> Conversation {
            try await engine.createConversation(
                with: Self.conversationConfig(sampler, thinking: templateThinking))
        }

        var conversation = try await makeConversation()
        let sessionStart = CFAbsoluteTimeGetCurrent()
        var turnIndex = 0
        var emptyStreak = 0

        while CFAbsoluteTimeGetCurrent() - sessionStart < duration {
            turnIndex += 1
            let promptIndex = (turnIndex - 1) % EnduranceChatTask.turnPrompts.count
            let promptText = EnduranceChatTask.turnPrompts[promptIndex]

            // Rollover check: leave room for this prompt + the output cap.
            var rollover = false
            var rolloverReason: String?
            let kvNow = (try? conversation.getTokenCount()) ?? 0
            let reserve = promptText.count / 3 + 16 + cap + 32
            if kvNow + reserve > contextTokens {
                conversation = try await makeConversation()
                rollover = true
                rolloverReason = "budget"
            }

            var turnStart = CFAbsoluteTimeGetCurrent()
            var firstChunkAt: CFAbsoluteTime?
            var lastChunkAt: CFAbsoluteTime?
            var chunkCount = 0
            var collected = ""
            var turnError: Error?
            var watchdogFired: String?
            var attempt = 0
            var prefillTurnsBefore = 0

            attemptLoop: while true {
                attempt += 1
                turnStart = CFAbsoluteTimeGetCurrent()
                firstChunkAt = nil; lastChunkAt = nil
                chunkCount = 0; collected = ""; turnError = nil

                let watchdog = TurnWatchdogState()
                let cancelBox = ConversationCancelBox(conversation)
                let attemptStart = turnStart
                let watchTask = Task.detached {
                    while !Task.isCancelled {
                        try? await Task.sleep(nanoseconds: 5_000_000_000)
                        if watchdog.isFinished { return }
                        let now = CFAbsoluteTimeGetCurrent()
                        if now - watchdog.lastEventTime > stallSeconds {
                            watchdog.fire("stall>\(Int(stallSeconds))s"); break
                        }
                        if now - attemptStart > turnCapSeconds {
                            watchdog.fire("turn>\(Int(turnCapSeconds))s"); break
                        }
                    }
                    if watchdog.firedReason != nil { cancelBox.cancel() }
                }

                do {
                    if Self.debugSyncSend {
                        FileHandle.standardError.write("YARDSTICK_NOTE sync_send start prompt_chars=\(promptText.count)\n".data(using: .utf8)!)
                        // Diagnostic (`--litert-send-mode sync`): send the same prompt through
                        // the non-streaming API first and log what came back, to tell a
                        // streaming-path defect from an engine-side one.
                        let probe = try await conversation.sendMessage(Message(promptText), maxOutputTokens: 48)
                        let probeText = probe.toString
                        let note = "YARDSTICK_NOTE sync_send prompt_chars=\(promptText.count) prompt_head=\(promptText.prefix(48).replacingOccurrences(of: "\n", with: " ")) reply_head=\(probeText.prefix(160).replacingOccurrences(of: "\n", with: " "))\n"
                        FileHandle.standardError.write(note.data(using: .utf8)!)
                    }
                    // This turn's prompt prefill is the first prefill turn its send runs.
                    prefillTurnsBefore = (try? conversation.getBenchmarkInfo())?.prefillTokenCounts.count ?? 0
                    for try await chunk in conversation.sendMessageStream(
                        Message(promptText), maxOutputTokens: cap
                    ) {
                        watchdog.touch()
                        // Visible text may arrive as plain content OR on a channel
                        // (thinking models stream their thought channel); both count
                        // for degeneracy and for the wall-clock chunk tally.
                        var text = chunk.toString
                        for (_, v) in chunk.channels.sorted(by: { $0.key < $1.key }) {
                            text += v
                        }
                        guard !text.isEmpty else { continue }
                        let now = CFAbsoluteTimeGetCurrent()
                        if firstChunkAt == nil { firstChunkAt = now }
                        lastChunkAt = now
                        chunkCount += 1
                        if collected.count < 4000 { collected.append(text) }
                    }
                } catch {
                    turnError = error
                    if Self.debugSyncSend {
                        FileHandle.standardError.write("YARDSTICK_NOTE turn_error=\(error)\n".data(using: .utf8)!)
                    }
                }
                watchdog.finish()
                watchTask.cancel()
                if watchdog.firedReason != nil {
                    // surfaced below as a hang; never retried
                    turnError = turnError ?? LLMRuntimeError.generationFailed("watchdog")
                    watchdogFired = watchdog.firedReason
                    break attemptLoop
                }

                // KV-wall rollover: the engine refuses a turn outright when the
                // remaining state entries are smaller than its smallest prefill
                // signature — the bundle's REAL context ceiling, which can sit
                // below the requested budget (gemma-4-E2B: wall at 2048 under a
                // 4096 request, 2026-09-01). A chat app rolls over here; so do
                // we — once, on a fresh conversation, recorded as such.
                if let e = turnError, chunkCount == 0, attempt == 1,
                   String(describing: e).contains("state entries") {
                    conversation = try await makeConversation()
                    rollover = true
                    rolloverReason = "kv-wall@\(kvNow): \(String(describing: e).prefix(120))"
                    continue attemptLoop
                }
                break attemptLoop
            }

            let turnEnd = lastChunkAt ?? CFAbsoluteTimeGetCurrent()
            // The engine's "last*" counters describe the last COMPLETED turn.
            // A turn that died before streaming anything would otherwise
            // inherit the previous turn's numbers — a wrong-looking-right
            // record (observed on the 2026-09-01 smoke: the crashed turn 2
            // carried turn 1's 256 tokens).
            let bench = chunkCount > 0 ? (try? conversation.getBenchmarkInfo()) : nil
            let decodeTokens = bench.map { $0.lastDecodeTokenCount }
            let wallRate: Double? = {
                guard let f = firstChunkAt, let l = lastChunkAt, chunkCount >= 2,
                      l > f else { return nil }
                return Double(chunkCount - 1) / (l - f)
            }()

            let hung = watchdogFired != nil
            let stopReason: String
            if hung { stopReason = "hang" }
            else if turnError != nil { stopReason = "error" }
            else if (decodeTokens ?? chunkCount) >= cap { stopReason = "length" }
            else { stopReason = "stop" }

            let record = EnduranceTurnRecord(
                turn: turnIndex,
                promptIndex: promptIndex,
                startedAtSeconds: turnStart - sessionStart,
                rollover: rollover,
                rolloverReason: rolloverReason,
                ttftMS: firstChunkAt.map { ($0 - turnStart) * 1000 },
                wallSeconds: turnEnd - turnStart,
                chunkCount: chunkCount,
                prefillTokens: bench?.prefillTurn(prefillTurnsBefore)?.count,
                prefillTokensPerSecond: bench?.prefillTurn(prefillTurnsBefore)?.tokensPerSecond,
                decodeTokens: decodeTokens,
                decodeTokensPerSecond: bench.map { $0.lastDecodeTokensPerSecond },
                decodeTokensPerSecondWallClock: wallRate,
                kvTokensAfterTurn: try? conversation.getTokenCount(),
                footprintAfterTurnMB: MemoryMonitor.footprintMB(),
                residentAfterTurnMB: MemoryMonitor.residentMB(),
                thermalState: ThermalMonitor.describe(ProcessInfo.processInfo.thermalState),
                stopReason: stopReason,
                degenerate: DegeneracyCheck.isDegenerate(collected),
                outputHead: String(collected.prefix(160))
            )
            onTurn(record)

            if hung {
                return EnduranceLoopOutcome(
                    status: "hang", failureDetail: watchdogFired)
            }
            if let e = turnError {
                return EnduranceLoopOutcome(
                    status: "crash", failureDetail: String(describing: e))
            }
            // A model that streams nothing turn after turn is a collapse
            // finding, not a reason to spin for the rest of the window.
            emptyStreak = chunkCount == 0 ? emptyStreak + 1 : 0
            if emptyStreak >= 3 {
                return EnduranceLoopOutcome(
                    status: "empty-output",
                    failureDetail: "3 consecutive turns streamed no text")
            }
            if Task.isCancelled { break }
        }
        return EnduranceLoopOutcome(status: "completed", failureDetail: nil)
    }

    /// Diagnostic transcript dump (yardstick `debug-render`): run a short
    /// scripted conversation and report, per turn, (a) the incremental render
    /// of the user message, (b) what the stream delivered on content vs
    /// channels, (c) how the template renders a synthesized assistant-history
    /// message shaped like that turn, and (d) KV occupancy. Exists to answer
    /// "what does an assistant turn look like in history after channel
    /// filtering" from the public API surface alone.
    public func debugRenderTranscript(
        prompts: [String], maxOutputTokens: Int
    ) async throws -> [String] {
        guard let engine else { throw LLMRuntimeError.modelNotLoaded }
        func esc(_ s: String) -> String {
            s.replacingOccurrences(of: "\n", with: "⏎")
        }
        var out: [String] = []
        let sampler = try SamplerConfig(topK: 40, topP: 0.9, temperature: 0.7)
        let conversation = try await engine.createConversation(
            with: Self.conversationConfig(sampler, thinking: templateThinking))
        out.append("PREFACE=[\(esc((try? conversation.renderPrefaceIntoString()) ?? "<err>"))]")
        for (i, p) in prompts.enumerated() {
            let n = i + 1
            let userMsg = Message(p)
            out.append("TURN \(n) USER-RENDER=[\(esc((try? conversation.renderMessageIntoString(userMsg)) ?? "<err>"))]")
            var text = ""
            var channels: [String: String] = [:]
            do {
                for try await chunk in conversation.sendMessageStream(
                    userMsg, maxOutputTokens: maxOutputTokens
                ) {
                    text += chunk.toString
                    for (k, v) in chunk.channels { channels[k, default: ""] += v }
                }
            } catch {
                out.append("TURN \(n) STREAM-ERROR=\(error)")
                break
            }
            out.append("TURN \(n) STREAM content(\(text.count)ch)=[\(esc(String(text.prefix(240))))…] channels=\(channels.map { "\($0.key)(\($0.value.count)ch)" }.sorted())")
            let historyShape = Message(
                contents: Contents(contents: text.isEmpty ? [] : [.text(text)]),
                role: .model, channels: channels)
            out.append("TURN \(n) ASSISTANT-HISTORY-RENDER=[\(esc((try? conversation.renderMessageIntoString(historyShape)) ?? "<err>"))]")
            out.append("TURN \(n) kvAfter=\((try? conversation.getTokenCount()) ?? -1)")
        }
        return out
    }

    public nonisolated func generate(
        prompt: String,
        parameters: GenerationParameters
    ) -> AsyncThrowingStream<GenerationEvent, Error> {
        AsyncThrowingStream { continuation in
            let task = Task {
                do {
                    try await self.runGenerate(prompt: prompt, parameters: parameters, continuation: continuation)
                } catch {
                    continuation.finish(throwing: error)
                }
            }
            continuation.onTermination = { _ in task.cancel() }
        }
    }

    private func runGenerate(
        prompt: String,
        parameters: GenerationParameters,
        continuation: AsyncThrowingStream<GenerationEvent, Error>.Continuation
    ) async throws {
        guard let engine else { throw LLMRuntimeError.modelNotLoaded }

        // Fresh conversation per run so each measurement is independent (no
        // KV reuse across runs). No system message is injected, to keep the
        // prompt identical to the other runtimes' single-prompt path.
        // The task's temperature and top-p do not reach this engine: it keeps the model file's sampler
        // (methodology/protocol-gemma4.md, "defaults, unchanged"), as `conditions.sampler` says. Until 2026-12-23
        // a run passed top-k 40 with the task's temperature 0.
        let sampler = try Self.samplerConfig()
        // v0.12.0 is an early-preview API: `ConversationConfig`'s `systemMessage`
        // is optional here; if a future release makes it required, pass
        // `Message("")` or fall back to `engine.createConversation()`.
        let conversation = try await engine.createConversation(
            with: Self.conversationConfig(sampler, thinking: templateThinking)
        )

        drafted = nil
        let prefillStart = CFAbsoluteTimeGetCurrent()
        var firstTokenAt: CFAbsoluteTime?
        var tokenCount = 0
        var capped = false
        var cappedAt: CFAbsoluteTime? = nil

        if Self.debugSyncSend {
            // Diagnostic (`--litert-send-mode sync`): the same prompt through the
            // non-streaming API first, reply logged, to tell a streaming-path defect from
            // an engine-side one (2026-09-25, OSS main@1dadd00c on iOS: the model answered
            // a prompt the app never sent).
            FileHandle.standardError.write("YARDSTICK_NOTE sync_send start prompt_chars=\(prompt.count) head=\(prompt.prefix(60).replacingOccurrences(of: "\n", with: " "))\n".data(using: .utf8)!)
            // What the engine renders for this message through the bundle's prompt template
            // (the text the model will see), and the preface it rendered before it.
            let preface = (try? conversation.renderPrefaceIntoString()) ?? "<err>"
            let rendered = (try? conversation.renderMessageIntoString(Message(prompt))) ?? "<err>"
            FileHandle.standardError.write("YARDSTICK_NOTE render preface=[\(preface.prefix(200).replacingOccurrences(of: "\n", with: "⏎"))] message=[\(rendered.prefix(400).replacingOccurrences(of: "\n", with: "⏎"))]\n".data(using: .utf8)!)
            do {
                let probe = try await conversation.sendMessage(Message(prompt), maxOutputTokens: 48)
                let probeText = probe.toString
                FileHandle.standardError.write("YARDSTICK_NOTE sync_send reply_head=\(probeText.prefix(200).replacingOccurrences(of: "\n", with: " "))\n".data(using: .utf8)!)
            } catch {
                FileHandle.standardError.write("YARDSTICK_NOTE sync_send error=\(error)\n".data(using: .utf8)!)
            }
        }

        // The prompt's prefill is the first turn this send runs: count the turns before it (0 on
        // a fresh conversation; the sync probe above runs its own).
        let prefillTurnsBefore = (try? conversation.getBenchmarkInfo())?.prefillTokenCounts.count ?? 0

        // `engineOutputCap`: the engine stops at the budget itself (nil = the stock unbounded
        // stream, capped and drained below as before).
        for try await chunk in conversation.sendMessageStream(
            Message(prompt), maxOutputTokens: Self.engineOutputCap ? parameters.maxTokens : nil
        ) {
            try Task.checkCancellation()
            // The turn's last message holds the counters and no text (v0.21.0 `runtime/executor/executor_stats.cc`).
            if let counted = chunk.executorStats?.metrics { drafted = DrafterReport(counted) }
            if capped {
                // Cap reached: DRAIN the stream silently instead of breaking out.
                // Abandoning the stream leaves its callback task queued and the NEXT
                // in-process run blocks ~10 min on `callback_thread_pool
                // DEADLINE_EXCEEDED` (observed on iPhone and Mac; `conversation
                // .cancel()` does not release it either). The engine stops at its
                // context bound (~maxNumTokens) within a few seconds; nothing drained
                // here is yielded or timed — measurement ended at `cappedAt`.
                continue
            }
            if firstTokenAt == nil { firstTokenAt = CFAbsoluteTimeGetCurrent() }
            // Text may arrive as plain content OR on a channel: a bundle whose header
            // declares a `thought` channel streams its thinking there with an empty
            // `toString` (the 08-04 wi4b32 Qwen3 build, every litert-torch-main export).
            // Both count, as in `enduranceChat` — otherwise the cap below applied to the
            // visible answer only, so such a bundle decoded 380-1,200 tokens against a
            // 128/256 budget while MLX and the mixed-int4 file (whose `<think>` text is
            // plain content) were capped at 128/256, and a capped run's wall-clock window
            // still started at the first hidden chunk (2026-09-10: 104 tok/s reported for
            // 256 visible tokens over 4.55 s that also held ~1,000 thinking tokens).
            var text = chunk.toString
            for (_, v) in chunk.channels.sorted(by: { $0.key < $1.key }) {
                text += v
            }
            if !text.isEmpty {
                continuation.yield(.chunk(text))
                tokenCount += 1  // chunk tally ≈ tokens
            }
            // Cap output at the task's token budget so LiteRT-LM is measured over the
            // SAME number of generated tokens as every other runtime (fairness rule 1:
            // same maxTokens). 0.12/0.13's streaming API has no per-call cap, so at the
            // cap the DECODE measure falls back to chunk-count + wall-clock (the
            // CoreML-style measure) — the engine's own decode turn runs on to the
            // context bound and covers more tokens than the cap. Prefill counters stay
            // valid either way; see the `bench` block below.
            // (`conversation.cancel()` is NOT used here: it surfaces as a thrown
            // `CANCELLED` stream error and fails the run. Pure draining is enough —
            // the engine stops at its context bound within a few seconds.)
            if tokenCount >= parameters.maxTokens {
                capped = true
                cappedAt = CFAbsoluteTimeGetCurrent()
            }
        }

        let end = cappedAt ?? CFAbsoluteTimeGetCurrent()
        let wallPrefill = (firstTokenAt ?? end) - prefillStart
        let wallGenerate = max(end - (firstTokenAt ?? prefillStart), 0.001)

        // Prefer LiteRT-LM's own per-turn counters: real tokenizer token counts
        // and tok/s. We back-derive promptTime / generateTime so GenerationInfo's
        // computed tok/s == LiteRT's reported rates exactly. Fall back to
        // chunk-count + wall-clock if the benchmark info is unavailable (e.g. flag
        // not honored on this build).
        //
        // Prefill and decode are NOT symmetric under a cap. The prefill turn is
        // recorded at prefill completion — runtime/core/tasks.cc calls
        // TimePrefillTurnEnd() right after executor.Prefill() returns, before decode
        // starts — so where decode is later stopped cannot change it; the counters
        // are valid for every run. Decode's turn, by contrast, only reflects OUR
        // measurement window on a natural EOS finish: a capped run drains to the
        // engine's context bound, so its decode turn covers more tokens than the
        // cap. Capped → decode falls back to chunk-count + wall-clock.
        let bench = try? conversation.getBenchmarkInfo()
        // Under `engineOutputCap` the engine's own turn ended at the budget, so its decode
        // counters describe exactly the measured tokens and are kept.
        let decodeBench = (capped && !Self.engineOutputCap) ? nil : bench
        let decodeTokens = (decodeBench.map { $0.lastDecodeTokenCount } ?? 0) > 0
            ? decodeBench!.lastDecodeTokenCount : tokenCount
        let promptTurn = bench?.prefillTurn(prefillTurnsBefore)
        if let b = bench {
            FileHandle.standardError.write("YARDSTICK_NOTE litert_turns \(b.turnsNote) prompt_turn=\(prefillTurnsBefore)\n".data(using: .utf8)!)
        }
        let promptTokens = promptTurn?.count ?? 0
        let generateTime: TimeInterval = {
            if let b = decodeBench, b.lastDecodeTokensPerSecond > 0, b.lastDecodeTokenCount > 0 {
                return Double(b.lastDecodeTokenCount) / b.lastDecodeTokensPerSecond
            }
            return wallGenerate
        }()
        let promptTime: TimeInterval = {
            if let t = promptTurn, t.tokensPerSecond > 0, t.count > 0 {
                return Double(t.count) / t.tokensPerSecond
            }
            return wallPrefill
        }()

        continuation.yield(.info(GenerationInfo(
            promptTokenCount: promptTokens,
            generationTokenCount: decodeTokens,
            promptTime: promptTime,
            generateTime: generateTime,
            stopReason: (capped || decodeTokens >= parameters.maxTokens) ? .length : .stop,
            // The engine marks the first token of a conversation once, so only a call that is its first has one here.
            firstTokenDecoded: prefillTurnsBefore == 0 ? bench.flatMap {
                engineOpening?.moment(after: $0.initToFirstTokenTimeInSecond, openingTook: $0.initTimeInSecond)
            } : nil
        )))
        continuation.finish()
    }

    /// Resolve the `.litertlm` file inside a downloaded snapshot.
    /// A named `primaryFile` must be there. With none named: a standard (non-web, non-NPU)
    /// `.litertlm`, then any `.litertlm`, then a legacy `.task`.
    private func locateModelFile(in dir: URL, expected: String) throws -> URL {
        if !expected.isEmpty {
            let direct = dir.appendingPathComponent(expected)
            if FileManager.default.fileExists(atPath: direct.path) { return direct }
            // Another file of the repo would run under this model's id.
            throw LLMRuntimeError.loadFailed("\(expected) not found in \(dir.path)")
        }
        let contents = try FileManager.default.contentsOfDirectory(at: dir, includingPropertiesForKeys: nil)
        let litertlm = contents.filter { $0.pathExtension == "litertlm" }
        let isPlatformVariant: (URL) -> Bool = { url in
            let n = url.lastPathComponent.lowercased()
            return n.contains("-web") || n.contains("intel") || n.contains("qualcomm")
        }
        if let standard = litertlm.first(where: { !isPlatformVariant($0) }) { return standard }
        if let any = litertlm.first { return any }
        if let task = contents.first(where: { $0.pathExtension == "task" }) { return task }
        throw LLMRuntimeError.loadFailed("No .litertlm or .task file found in \(dir.path)")
    }
}
#else
import Foundation

/// Compile-time-disabled LiteRT-LM runtime. Add the `LiteRTLM` product from
/// `https://github.com/google-ai-edge/LiteRT-LM` (≥ 0.12.0) to enable it.
/// See `runtimes/litert-lm.md` for the integration steps.
public final class MediaPipeRuntime: LLMRuntime, @unchecked Sendable {
    public nonisolated(unsafe) static var engineBenchmarkCounters = true
    /// As in the real runtime, so the app's --litert-* flags and the DDP harness compile without
    /// the LiteRTLM package (the other engines' lab builds).
    public nonisolated(unsafe) static var launchBackend: ComputeBackend = .gpu
    public nonisolated(unsafe) static var engineOutputCap = true
    public enum NativeEngine: String, Sendable { case one, new }
    public nonisolated(unsafe) static var nativeEngine: NativeEngine = .one
    public enum NativePrompt: String, Sendable { case fill, text }
    public nonisolated(unsafe) static var nativePrompt: NativePrompt = .fill
    public enum SamplerPick: String, Sendable { case file, top1 }
    public nonisolated(unsafe) static var samplerPick: SamplerPick = .file
    public enum Drafter: String, Sendable { case on, off, adaptive }
    public nonisolated(unsafe) static var drafter: Drafter?
    public nonisolated(unsafe) static var enableYnnpack: Bool?
    public nonisolated(unsafe) static var filterChannelContentFromKvCache = false
    public enum ComputeBackend: String, Sendable { case cpu, gpu }
    public nonisolated(unsafe) static var debugSyncSend = false
    public let kind: RuntimeKind = .mediaPipe
    public let isAvailable: Bool = false
    public nonisolated let supportedModels: [ModelInfo] = ModelCatalog.liteRTLM
    public var loadedModelId: String? { nil }

    public init(backend: ComputeBackend = .gpu) {}

    public func loadModel(_ model: ModelInfo, progress: @Sendable @escaping (Double) -> Void) async throws {
        throw LLMRuntimeError.unsupported("LiteRTLM package not added to the project. See runtimes/litert-lm.md.")
    }

    public func unloadModel() async {}

    public func generate(prompt: String, parameters: GenerationParameters) -> AsyncThrowingStream<GenerationEvent, Error> {
        AsyncThrowingStream { c in
            c.finish(throwing: LLMRuntimeError.unsupported("LiteRTLM package not added — see runtimes/litert-lm.md."))
        }
    }
}

#endif

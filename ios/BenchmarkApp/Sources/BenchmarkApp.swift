import SwiftUI
#if canImport(UIKit)
import UIKit
#endif
#if canImport(Darwin)
import Darwin   // exit(), fflush(), stdout
#endif
#if canImport(Metal)
import Metal    // MTLCreateSystemDefaultDevice() for the YARDSTICK_METAL_DEVICE line
#endif

// The lab build (project-ddp.yml) compiles this file with BENCH_DDP_LAB: it has its own @main
// (SourcesDDP/DDPApp.swift) and the LiteRT-LM runtime only, and keeps HeadlessAutoRun and HeadlessRun.
#if !BENCH_DDP_LAB
@main
struct BenchmarkApp: App {
    @StateObject private var session = AppSession()
    private let autoRun = HeadlessAutoRun.specFromLaunchArgs()

    init() {
        // Gemma-4 PLE (S=1 decode graphs): the Core AI binary runtime reads
        // COREAI_CHUNK_THRESHOLD at its first framework touch, so setting it inside
        // `loadModel` (where CoreAIRuntime sets it) is too late — the engine has already
        // chosen S=8 chunked prefill and the load dies with
        //   NDArrayDescriptor.swift:139: Shape at dimension 1 of 8 is not a valid
        //   substitution for source shape 1
        // (reproduced on this device 2026-07-27). GemmaPLEDeviceBench sets it at app start
        // for exactly this reason. Gated on a legacy gemma4 PLE id (bundle folder `gemma4_*`)
        // so S=1 stepping never leaks into another model's prefill measurement — the stock
        // Gemma 4 ids contain "gemma4" too and run Apple's export with no COREAI_* variable.
        let args = CommandLine.arguments
        func value(_ flag: String) -> String? {
            guard let i = args.firstIndex(of: flag), i + 1 < args.count else { return nil }
            return args[i + 1]
        }
        if value("--runtime") == RuntimeKind.coreAI.rawValue,
           CoreAIRuntime.needsEarlySingleStepPrefill(modelId: value("--model-id") ?? ""),
           getenv("COREAI_CHUNK_THRESHOLD") == nil {
            setenv("COREAI_CHUNK_THRESHOLD", "1", 1)
        }
    }

    var body: some Scene {
        WindowGroup {
            if let autoRun {
                HeadlessRunnerView(spec: autoRun)
                    .environmentObject(session)
            } else {
                RootView()
                    .environmentObject(session)
            }
        }
    }
}

@MainActor
final class AppSession: ObservableObject {
    @Published var selectedRuntime: RuntimeKind = .mlxSwift
    @Published var selectedModel: ModelInfo = ModelCatalog.defaultModel
    @Published var history: [BenchmarkResult] = []

    private(set) var runtimes: [RuntimeKind: any LLMRuntime] = [:]

    /// VLM (camera) runtimes, keyed by the engine they drive — the two
    /// camera-relevant backends only: MLX on the GPU, CoreML on the ANE.
    private(set) var vlmRuntimes: [RuntimeKind: any VLMRuntime] = [:]
    static let vlmRuntimeKinds: [RuntimeKind] = [.mlxSwift, .coreMLLLM]

    init() {
        for kind in RuntimeKind.allCases {
            runtimes[kind] = makeRuntime(for: kind)
        }
        // Deployment target is iOS 18, so both VLM backends are referenceable
        // without a runtime availability gate.
        vlmRuntimes[.mlxSwift] = MLXVLMRuntime()
        vlmRuntimes[.coreMLLLM] = CoreMLVLMRuntime()
        Task { await reloadHistory() }
    }

    func runtime(for kind: RuntimeKind) -> any LLMRuntime {
        runtimes[kind]!
    }

    func vlmRuntime(for kind: RuntimeKind) -> any VLMRuntime {
        vlmRuntimes[kind]!
    }

    /// Models the currently-selected runtime can load.
    func availableModels() -> [ModelInfo] {
        runtime(for: selectedRuntime).supportedModels
    }

    /// Ensure the selected model is one the current runtime supports;
    /// if not, fall back to the runtime's first model.
    func reconcileSelectedModel() {
        let supported = availableModels()
        if !supported.contains(where: { $0.id == selectedModel.id }), let first = supported.first {
            selectedModel = first
        }
    }

    func reloadHistory() async {
        if let loaded = try? await ResultStore.shared.load() {
            await MainActor.run { self.history = loaded }
        }
    }

    func record(_ result: BenchmarkResult) async {
        _ = try? await ResultStore.shared.save(result)
        await reloadHistory()
    }

    private func makeRuntime(for kind: RuntimeKind) -> any LLMRuntime {
        switch kind {
        case .mlxSwift:
            return MLXRuntime()
        case .llamaCpp:
            return LlamaCppRuntime()
        case .mediaPipe:
            return MediaPipeRuntime(backend: MediaPipeRuntime.launchBackend)
        case .executorch:
            return ExecuTorchRuntime()
        case .coreMLLLM:
            if #available(iOS 18, *) {
                return CoreMLRuntime()
            } else {
                return UnavailableRuntime(kind: kind, reason: "Requires iOS 18.")
            }
        case .anemll:
            if #available(iOS 18, *) {
                return AnemllRuntime()
            } else {
                return UnavailableRuntime(kind: kind, reason: "Requires iOS 18.")
            }
        case .appleFM:
            if #available(iOS 26, *) {
                return AppleFMRuntime()
            } else {
                return UnavailableRuntime(
                    kind: kind,
                    reason: "Apple Foundation Models requires iOS 26 + an Apple-Intelligence-eligible device."
                )
            }
        case .coreAI:
            // CoreAIRuntime self-reports availability via canImport: when the
            // coreai-models Swift package is linked (iOS 27 build) it runs; when
            // it isn't, it returns an unavailable stub.
            return CoreAIRuntime()
        case .cactus:
            // CactusRuntime self-reports availability via canImport(cactus):
            // vendored xcframework present -> runs; absent -> unavailable stub.
            return CactusRuntime()
        case .onnxRuntimeGenAI:
            // Same pattern, canImport(onnxruntime_genai): the release XCFramework and its
            // module map vendored (scripts/fetch_ortgenai_xcframework.sh) -> runs; absent -> stub.
            return ONNXRuntimeGenAIRuntime()
        }
    }
}
#endif

/// Used when a runtime can never become available at this iOS version.
public final class UnavailableRuntime: LLMRuntime, @unchecked Sendable {
    public let kind: RuntimeKind
    public let isAvailable: Bool = false
    public let supportedModels: [ModelInfo] = []
    private let reason: String
    public var loadedModelId: String? { nil }

    public init(kind: RuntimeKind, reason: String) {
        self.kind = kind
        self.reason = reason
    }

    public func loadModel(_ model: ModelInfo, progress: @Sendable @escaping (Double) -> Void) async throws {
        throw LLMRuntimeError.unsupported(reason)
    }

    public func unloadModel() async {}

    public func generate(prompt: String, parameters: GenerationParameters) -> AsyncThrowingStream<GenerationEvent, Error> {
        AsyncThrowingStream { c in c.finish(throwing: LLMRuntimeError.unsupported(reason)) }
    }
}

// MARK: - Headless auto-run (CLI-drivable benchmark, no UI taps)

/// Parses the launch arguments that put the app into automated benchmark mode.
///
/// An external driver launches the app with, e.g.:
///
///     xcrun devicectl device process launch --terminate-existing \
///         --device <udid> com.iosllmbenchmark.benchmarkapp -- \
///         --yardstick-autorun --runtime llama.cpp \
///         --model-id "unsloth/Qwen3.5-2B-GGUF/Q4_K_M" \
///         --task short-chat --runs 1
///
/// Each completed run is saved to `Documents/results/` via the same
/// `ResultStore` the interactive path uses, so the export / import pipeline
/// picks it up unchanged. The process prints `YARDSTICK_*` sentinel lines and
/// `exit(0)`s when finished, so the driver can detect completion.
enum HeadlessAutoRun {
    struct Spec {
        var runtime: RuntimeKind
        var modelId: String
        var taskId: String
        var runs: Int
        /// Optional override for the energy task's sustain window (seconds).
        var sustainSeconds: Double?
        /// Optional override for the energy task's per-call output cap. Lowering
        /// this (e.g. 128) keeps each generation's context short so full-attention
        /// runtimes (MLX) stay near their burst rate instead of being dragged into
        /// their long-context regime — a fairer comparison vs SWA runtimes (CoreML).
        var maxTokens: Int?
        /// `--context-tokens <n>` forces the runtime's context (KV) budget to exactly `n`
        /// instead of letting the runner derive it from prompt + output. The protocol
        /// pins Gemma-4 at 2048; without it our memory cells sat at
        /// ~660-1,849 and were not comparable with the model card's 1,450 MB at 2048.
        var contextTokens: Int?
        /// `--litert-native-benchmark <prefillTokens>x<decodeTokens>` bypasses the
        /// task/runner path and calls LiteRT-LM's own `benchmark` entry point, the
        /// analogue of Cactus's `cactus_benchmark_tokens`. litert-lm only. `--runs` = calls
        /// in this process, back to back (default 1): run 1 is cold, runs 2...N warm.
        var nativeBenchmark: (prefill: Int, decode: Int)?
        /// `--task native-benchmark-<prefill>x<decode>` (a cells row's task, which the lab driver
        /// ios/ddp/run_ddp_ios_lm.py passes as it stands; litert-lm only): that task id, with
        /// `nativeBenchmark` set from it. These calls also write one record each, under this task.
        /// nil with `--litert-native-benchmark` (the attached iPhone's driver): no record there, the
        /// driver imports the console lines (scripts/import_native_benchmark.py).
        var nativeRecordTask: String? = nil
        /// `--coreai-native-benchmark <prefillTokens>x<decodeTokens>`: Apple's `llm-benchmark`
        /// measurement on the Core AI stock path (`CoreAIRuntime.nativeBenchmarkStock`) instead
        /// of a task; `--runs` = timed trials after one warmup trial (printed as trial 0, cold).
        /// core-ai stock ids only.
        var coreAINativeBenchmark: (prefill: Int, decode: Int)?
        /// `--native-cool-wait <seconds>` (with `--litert-native-benchmark`): before every call the
        /// app pauses this long, then, while the thermal state is not nominal, waits on (polling every
        /// 15 s) up to twice the pause in all. Back-to-back calls of a bigger model heat a phone inside
        /// the launch and the later runs fall, the label sometimes still nominal (2026-10-20, iPhone 17
        /// Pro: Granite 4.0 H 1B decode 31.8 -> 21.9 tok/s, LFM2 2.6B 34.7 -> 28.8 at nominal). A call
        /// that still starts warm keeps its thermal_initial. nil = no pause, calls back to back.
        var nativeCoolWaitSeconds: Int?
        /// `--cool-wait <seconds>` (task runs): the same pause before runs 2...N of a task, for the
        /// same reason (2026-10-27, DDP iPhone 16 Pro: LiteRT-LM CPU long-context decode 49 -> 29
        /// tok/s and ExecuTorch XNNPACK 50 -> 43 over four back-to-back runs). Run 1 has the lab
        /// harness's thermal gate. nil = runs back to back.
        var coolWaitSeconds: Int? = nil
        var mlxPair: (any LLMRuntime)? = nil
    }

    static func specFromLaunchArgs(_ args: [String] = CommandLine.arguments) -> Spec? {
        guard args.contains("--yardstick-autorun") else { return nil }
        func value(_ flag: String) -> String? {
            guard let i = args.firstIndex(of: flag), i + 1 < args.count else { return nil }
            return args[i + 1]
        }
        // Bad args used to fall through to the interactive UI, so an external driver
        // would sit waiting for sentinel lines that never came. Fail loudly instead.
        // `--runtime` takes a RuntimeKind raw value (`mlx-swift`, not `mlx`).
        func fatal(_ reason: String) -> Never {
            print("YARDSTICK_FATAL \(reason)")
            fflush(stdout)
            exit(2)
        }
        func support(_ option: String) {
            guard args.contains("--check-\(option)") else { return }
            print("YARDSTICK_SUPPORT \(option)")
            fflush(stdout)
            exit(0)
        }
        #if canImport(LiteRTLM)
        support("native-prompt")
        support("litert-drafter")
        #endif
        #if canImport(MLXLLM)
        support("mlx-drafter")
        #endif
        guard let runtimeRaw = value("--runtime") else { fatal("missing --runtime") }
        guard let runtime = RuntimeKind(rawValue: runtimeRaw) else {
            fatal("unknown runtime '\(runtimeRaw)' — expected one of "
                  + RuntimeKind.allCases.map(\.rawValue).joined(separator: ", "))
        }
        guard let modelId = value("--model-id") else { fatal("missing --model-id") }
        let taskId = value("--task") ?? "short-chat"
        let runs = max(1, Int(value("--runs") ?? "1") ?? 1)
        let sustainSeconds = value("--sustain-seconds").flatMap(Double.init)
        let maxTokens = value("--max-tokens").flatMap(Int.init)
        // A typo'd context budget must not silently fall back to the derived sizing —
        // that is the exact failure the flag exists to close.
        var contextTokens: Int?
        if let raw = value("--context-tokens") {
            guard let n = Int(raw), n > 0 else { fatal("bad --context-tokens '\(raw)'") }
            contextTokens = n
        }
        // `--litert-backend cpu|gpu`: the LiteRT-LM compute backend (arm identity; the
        // record's runtime id becomes `litert-lm-cpu` for cpu, as on the Mac CLI).
        if let be = value("--litert-backend") {
            guard let backend = MediaPipeRuntime.ComputeBackend(rawValue: be) else { fatal("bad --litert-backend '\(be)'") }
            MediaPipeRuntime.launchBackend = backend
            print("YARDSTICK_NOTE litert_backend=\(be)")
        }
        // `--llama-backend cpu|gpu`: llama.cpp's layers on the CPU or on Metal (default gpu; the
        // record's runtime id becomes `llama.cpp-cpu` for cpu).
        if let be = value("--llama-backend") {
            guard let backend = LlamaCppRuntime.ComputeBackend(rawValue: be) else { fatal("bad --llama-backend '\(be)'") }
            LlamaCppRuntime.launchBackend = backend
            print("YARDSTICK_NOTE llama_backend=\(be)")
        }
        // `--litert-ynnpack on|off`: LiteRT-LM's CPU kernels, YNNPACK or XNNPACK (a build without
        // the LITERTLM_YNNPACK condition cannot honour it, so it refuses the flag).
        if let ynn = value("--litert-ynnpack") {
            guard ynn == "on" || ynn == "off" else { fatal("bad --litert-ynnpack '\(ynn)' — expected on or off") }
            #if LITERTLM_YNNPACK
            MediaPipeRuntime.enableYnnpack = (ynn == "on")
            print("YARDSTICK_NOTE litert_ynnpack=\(ynn)")
            #else
            fatal("--litert-ynnpack: this build's LiteRT-LM has no YNNPACK switch (build with SWIFT_CONDITIONS=LITERTLM_YNNPACK)")
            #endif
        }
        if value("--litert-send-mode") == "sync" { MediaPipeRuntime.debugSyncSend = true }
        // `--litert-output-cap engine|drain`: where a LiteRT-LM task run stops at the output
        // budget (see MediaPipeRuntime.engineOutputCap). engine = the default, matching the
        // Android CLI's `--max_output_tokens`; drain restores the legacy unbounded drain path.
        if let cap = value("--litert-output-cap") {
            guard cap == "engine" || cap == "drain" else { fatal("bad --litert-output-cap '\(cap)' — expected engine or drain") }
            MediaPipeRuntime.engineOutputCap = (cap == "engine")
            print("YARDSTICK_NOTE litert_output_cap=\(cap)")
        }
        // `--litert-native-engine one|new`: how LiteRT-LM's forced benchmark runs its passes; `--litert-sampler
        // file|top1`: how LiteRT-LM picks its tokens (see MediaPipeRuntime.nativeEngine and samplerPick).
        if args.contains("--native-prompt") {
            guard let raw = value("--native-prompt"), let prompt = MediaPipeRuntime.NativePrompt(rawValue: raw) else {
                fatal("bad --native-prompt — expected text or fill")
            }
            MediaPipeRuntime.nativePrompt = prompt
        }
        if let raw = value("--litert-native-engine") {
            guard let way = MediaPipeRuntime.NativeEngine(rawValue: raw) else { fatal("bad --litert-native-engine '\(raw)' — expected one or new") }
            MediaPipeRuntime.nativeEngine = way
        }
        MediaPipeRuntime.samplerPick = .file
        if let raw = value("--litert-sampler") {
            guard let pick = MediaPipeRuntime.SamplerPick(rawValue: raw) else { fatal("bad --litert-sampler '\(raw)' — expected file or top1") }
            MediaPipeRuntime.samplerPick = pick
        }
        // `--mlx-native-step package|<n>`: another prompt step for MLX's forced benchmark, the package's own or n tokens.
        if let raw = value("--mlx-native-step") {
            #if canImport(MLXLLM)
            guard let step = MLXNativeStep(raw) else { fatal("bad --mlx-native-step '\(raw)' — expected package or 1 to 1023") }
            MLXRuntime.nativeStep = step
            #else
            fatal("--mlx-native-step \(raw): this app was built without MLX")
            #endif
        }
        // `--litert-engine-counters off`: do not enable the engine's benchmark flag (see
        // MediaPipeRuntime.loadModel); the record then carries wall-clock rates only.
        if let counters = value("--litert-engine-counters") {
            guard counters == "on" || counters == "off" else { fatal("bad --litert-engine-counters '\(counters)'") }
            MediaPipeRuntime.engineBenchmarkCounters = (counters == "on")
            print("YARDSTICK_NOTE litert_engine_counters=\(counters)")
        }
        var native: (prefill: Int, decode: Int)? = value("--litert-native-benchmark").flatMap {
            let parts = $0.split(separator: "x")
            guard parts.count == 2, let p = Int(parts[0]), let d = Int(parts[1]) else { return nil }
            return (p, d)
        }
        var nativeRecordTask: String?
        if [.mediaPipe, .mlxSwift, .llamaCpp].contains(runtime), let size = nativeTaskSize(taskId) {
            // The flag next to the task could measure something else under the task's name.
            guard value("--litert-native-benchmark") == nil else {
                fatal("--task \(taskId) and --litert-native-benchmark are exclusive")
            }
            native = size
            nativeRecordTask = taskId
        }
        // A malformed value fails here rather than falling through to the task path, which
        // would measure something else under the cell's name.
        var coreAINative: (prefill: Int, decode: Int)?
        if let raw = value("--coreai-native-benchmark") {
            let parts = raw.lowercased().split(separator: "x")
            guard parts.count == 2, let p = Int(parts[0]), let d = Int(parts[1]), p > 0, d > 0 else {
                fatal("bad --coreai-native-benchmark '\(raw)' — expected <prefill>x<decode>, e.g. 1024x256")
            }
            guard runtime == .coreAI else {
                fatal("--coreai-native-benchmark requires --runtime \(RuntimeKind.coreAI.rawValue) (got '\(runtimeRaw)')")
            }
            guard value("--litert-native-benchmark") == nil else {
                fatal("--coreai-native-benchmark and --litert-native-benchmark are exclusive")
            }
            coreAINative = (p, d)
        }
        let text = native == nil && (taskId.hasPrefix("short-chat") || taskId.hasPrefix("long-context-"))
        MediaPipeRuntime.drafter = nil
        if args.contains("--litert-drafter") {
            guard runtime == .mediaPipe, text else { fatal("--litert-drafter is for a text task of --runtime litert-lm") }
            guard let raw = value("--litert-drafter"), let half = MediaPipeRuntime.Drafter(rawValue: raw.lowercased()) else {
                fatal("bad --litert-drafter — expected on|off|adaptive")
            }
            MediaPipeRuntime.drafter = half
            MediaPipeRuntime.samplerPick = .top1
        }
        var mlxPair: (any LLMRuntime)?
        if args.contains("--mlx-drafter") || args.contains("--mlx-drafter-model") {
            #if canImport(MLXLLM)
            guard runtime == .mlxSwift, text, let raw = value("--mlx-drafter"), let repo = value("--mlx-drafter-model") else {
                fatal("--mlx-drafter on|off and --mlx-drafter-model OWNER/NAME go together on MLX text tasks")
            }
            guard let half = MLXRuntime.Drafter(rawValue: raw) else { fatal("bad --mlx-drafter '\(raw)' (expected on|off)") }
            guard repo.range(of: #"^[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9][A-Za-z0-9._-]*$"#, options: .regularExpression) != nil else {
                fatal("--mlx-drafter-model expects OWNER/NAME")
            }
            mlxPair = MLXRuntime(drafter: half, drafterModel: repo)
            #else
            fatal("--mlx-drafter: this app was built without MLX")
            #endif
        }
        RunConditions.noThoughts = MediaPipeRuntime.drafter != nil || mlxPair != nil
        var nativeCoolWait: Int?
        if let raw = value("--native-cool-wait") {
            guard let n = Int(raw), n > 0 else { fatal("bad --native-cool-wait '\(raw)'") }
            guard native != nil else { fatal("--native-cool-wait requires --litert-native-benchmark") }
            nativeCoolWait = n
        }
        var coolWait: Int?
        if let raw = value("--cool-wait") {
            guard let n = Int(raw), n > 0 else { fatal("bad --cool-wait '\(raw)'") }
            coolWait = n
        }
        // Both run here, before any runtime exists (AppSession builds the runtimes when the
        // first view appears): every autorun console names its GPU, and a purge cannot race
        // an engine that already opened its cache.
        logMetalDevice()
        if args.contains("--purge-engine-cache") { purgeEngineCache(modelId: modelId) }
        return Spec(runtime: runtime, modelId: modelId, taskId: taskId, runs: runs,
                    sustainSeconds: sustainSeconds, maxTokens: maxTokens,
                    contextTokens: contextTokens, nativeBenchmark: native,
                    nativeRecordTask: nativeRecordTask,
                    coreAINativeBenchmark: coreAINative, nativeCoolWaitSeconds: nativeCoolWait,
                    coolWaitSeconds: coolWait, mlxPair: mlxPair)
    }

    /// The token counts in a `native-benchmark-<prefill>x<decode>` task id (the cells grammar,
    /// scripts/validate_cells.py NATIVE_TASK); nil for any other id, which stays an unknown task.
    static func nativeTaskSize(_ taskId: String) -> (prefill: Int, decode: Int)? {
        let prefix = "native-benchmark-"
        guard taskId.hasPrefix(prefix) else { return nil }
        let parts = taskId.dropFirst(prefix.count).split(separator: "x", omittingEmptySubsequences: false)
        guard parts.count == 2, let p = Int(parts[0]), let d = Int(parts[1]), p > 0, d > 0 else { return nil }
        return (p, d)
    }

    /// `YARDSTICK_METAL_DEVICE`: the system default Metal device's `name` (the string a GPU
    /// delegate's device-name table is matched against) and its `registryID`.
    static func logMetalDevice() {
        #if canImport(Metal)
        let device = MTLCreateSystemDefaultDevice()
        print("YARDSTICK_METAL_DEVICE name=\(device?.name ?? "nil") registry_id=\(device.map { String($0.registryID) } ?? "nil")")
        #else
        print("YARDSTICK_METAL_DEVICE name=nil registry_id=nil")
        #endif
        fflush(stdout)
    }

    /// `--purge-engine-cache`: LiteRT-LM's GPU delegate serializes its programs (the kernel
    /// choice included) and weights into its cache folder (`EnginePins.liteRTCaches`) as
    /// `<model file>_<mtime>_<size>_mldrift_{program,weight}_cache.bin` and restores them on the
    /// next load. The key holds the model file and the delegate options, not the GPU name or the
    /// engine build, so a launch of one build can restore what another build compiled. This
    /// removes the regular files directly in that directory whose names start with the launched
    /// model's file name + "_" and end in `_mldrift_program_cache.bin` or
    /// `_mldrift_weight_cache.bin`; other models' caches stay. One `YARDSTICK_CACHE_PURGE` line
    /// per file (`none` when there is none).
    static func purgeEngineCache(modelId: String) {
        let modelFile = ModelCatalog.liteRTLM.first(where: { $0.id == modelId })?.primaryFile ?? ""
        guard !modelFile.isEmpty else {
            print("YARDSTICK_CACHE_PURGE none prefix=? (no LiteRT-LM model file name for \(modelId) in the catalog)")
            fflush(stdout)
            return
        }
        let prefix = modelFile + "_"
        let fm = FileManager.default
        let dir = EnginePins.liteRTCaches
        let suffixes = ["_mldrift_program_cache.bin", "_mldrift_weight_cache.bin"]
        var matched = 0
        for name in ((try? fm.contentsOfDirectory(atPath: dir)) ?? []).sorted()
        where name.hasPrefix(prefix) && suffixes.contains(where: { name.hasSuffix($0) }) {
            let path = (dir as NSString).appendingPathComponent(name)
            guard let attrs = try? fm.attributesOfItem(atPath: path),
                  (attrs[.type] as? FileAttributeType) == FileAttributeType.typeRegular else { continue }
            let bytes = (attrs[.size] as? NSNumber)?.int64Value ?? -1
            let removed = (try? fm.removeItem(atPath: path)) != nil
            print("YARDSTICK_CACHE_PURGE file=\(name) bytes=\(bytes) removed=\(removed ? 1 : 0)")
            matched += 1
        }
        if matched == 0 { print("YARDSTICK_CACHE_PURGE none prefix=\(prefix)") }
        fflush(stdout)
    }
}

#if !BENCH_DDP_LAB
/// UI-less driver view. Shows a scrolling log on-device (handy when watching
/// the phone) while running the benchmark and emitting machine-readable
/// sentinel lines to stdout for the external driver.
struct HeadlessRunnerView: View {
    let spec: HeadlessAutoRun.Spec
    @EnvironmentObject private var session: AppSession
    @State private var lines: [String] = ["yardstick headless: starting…"]
    @State private var started = false

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 6) {
                ForEach(Array(lines.enumerated()), id: \.offset) { _, line in
                    Text(line).font(.system(.footnote, design: .monospaced))
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding()
        }
        .task {
            guard !started else { return }
            started = true
            #if canImport(UIKit)
            UIApplication.shared.isIdleTimerDisabled = true   // don't let the screen lock mid-run
            #endif
            await runAll()
        }
    }

    @MainActor
    private func log(_ line: String) {
        print(line)
        fflush(stdout)
        lines.append(line)
    }

    private func finish(_ code: Int32) async {
        // Give stdout + the on-disk JSON write a moment to flush before tearing down.
        try? await Task.sleep(nanoseconds: 600_000_000)
        exit(code)
    }

    private func runAll() async {
        await HeadlessRun(spec: spec, runtime: spec.mlxPair ?? session.runtime(for: spec.runtime),
                          log: { log($0) }, finish: { await finish($0) }).runAll()
    }
}
#endif

/// The headless run without its view: the view above hands it the runtime, its printer and its
/// exit; the lab build's harness (SourcesDDP/DDPHarness.swift, an XCTest's entry) hands it a
/// printer that also writes Documents/out/ and a finish that keeps the code instead of exiting.
@MainActor
struct HeadlessRun {
    let spec: HeadlessAutoRun.Spec
    let runtime: any LLMRuntime
    /// Prints one YARDSTICK_* line to stdout (and wherever the caller shows it).
    let log: @MainActor (String) -> Void
    /// Ends the run with its exit code; every call is the last thing its path does.
    let finish: @MainActor (Int32) async -> Void

    /// A pause of `pause` seconds, then, while the thermal state is not nominal, more waiting
    /// (polling every 15 s) up to twice the pause in all: `--cool-wait` and `--native-cool-wait`.
    static func coolWait(pause: Int) async -> (waited: Int, before: String, after: String) {
        let before = ThermalMonitor.describe(ProcessInfo.processInfo.thermalState)
        try? await Task.sleep(nanoseconds: UInt64(pause) * 1_000_000_000)
        var waited = pause
        while ProcessInfo.processInfo.thermalState != .nominal && waited < 2 * pause {
            try? await Task.sleep(nanoseconds: 15_000_000_000)
            waited += 15
        }
        return (waited, before, ThermalMonitor.describe(ProcessInfo.processInfo.thermalState))
    }

    func runAll() async {
        guard runtime.isAvailable else {
            await log("YARDSTICK_FATAL runtime=\(spec.runtime.rawValue) not_available")
            await finish(2)
            return
        }
        guard let model = runtime.supportedModels.first(where: { $0.id == spec.modelId }) else {
            await log("YARDSTICK_FATAL model=\(spec.modelId) not_in_catalog runtime=\(spec.runtime.rawValue)")
            await finish(3)
            return
        }
        if let native = spec.coreAINativeBenchmark {
            await runCoreAINativeBenchmark(runtime: runtime, model: model, spec: native,
                                           trials: spec.runs, contextTokensValue: spec.contextTokens)
            return
        }
        if let native = spec.nativeBenchmark {
            await runNativeBenchmark(runtime: runtime, model: model, spec: native,
                                     runs: spec.runs, contextTokensValue: spec.contextTokens,
                                     coolWaitSeconds: spec.nativeCoolWaitSeconds,
                                     recordTask: spec.nativeRecordTask)
            return
        }
        guard var task = BenchmarkTaskCatalog.task(for: spec.taskId) else {
            await log("YARDSTICK_FATAL task=\(spec.taskId) unknown")
            await finish(4)
            return
        }
        // Endurance sessions run INSTEAD of the generic per-run loop (same rule as
        // the Mac CLI, Yardstick.runEndurance): one multi-turn session per
        // invocation, per-turn series streamed to an NDJSON sidecar next to the
        // record, one schema-v1 session record through ResultStore.
        if let enduranceTask = task as? EnduranceChatTask {
            await runEndurance(runtime: runtime, model: model, task: enduranceTask,
                               contextTokens: spec.contextTokens, runs: spec.runs)
            return
        }
        // Energy task: allow the driver to tune the sustain window + per-call
        // output cap per run. A small --max-tokens (e.g. 128) keeps the context
        // short so full-attention runtimes (MLX) stay near their burst rate
        // instead of decaying in their long-context regime — a fair comparison
        // against SWA runtimes (CoreML-LLM) whose context is bounded by design.
        if spec.taskId == "energy" {
            // Tick-window era (r4): the sustain is an upper BOUND, not the window — the
            // runner exits early once two 5%-step battery transitions complete the
            // measurement window. 1800 s gives a slow-draining arm room to finish one.
            task = EnergyTask(
                sustainSeconds: spec.sustainSeconds ?? 1800,
                maxTokens: spec.maxTokens ?? 2048
            )
            // Energy cells must not start throttled (protocol: "not started
            // throttled"). The 07-19 headline cells both began `fair` and read ~25%
            // below their own nominal decode rate. Battery-temperature telemetry is a
            // lagging long-window average, so the gate is the app's own thermal state
            // at launch — the same field the result JSON records — and it runs BEFORE
            // the model load spends 600 s of battery on an unrankable cell. The driver
            // sees the sentinel + exit code, cools, and retries the cell.
            let thermal = ProcessInfo.processInfo.thermalState
            if thermal != .nominal {
                await log("YARDSTICK_THERMAL_DEFER task=energy initial_thermal=\(ThermalMonitor.describe(thermal))")
                await finish(7)
                return
            }
        }

        let sustainNote = task.sustainSeconds.map { " sustain_s=\(Int($0))" } ?? ""
        let contextNote = spec.contextTokens.map { " context_tokens=\($0)" } ?? ""
        let coolNote = spec.coolWaitSeconds.map { " cool_wait_s=\($0)" } ?? ""
        await log("YARDSTICK_BEGIN runtime=\(spec.runtime.rawValue) model=\(model.id) task=\(task.id) runs=\(spec.runs)\(sustainNote)\(contextNote)\(coolNote)")
        var finishedRuns = 0
        for i in 1...spec.runs {
            var rested: Int?
            if i > 1, let pause = spec.coolWaitSeconds {
                let w = await HeadlessRun.coolWait(pause: pause)
                rested = w.waited
                await log("YARDSTICK_NOTE cool_wait run=\(i) waited_s=\(w.waited) pause_s=\(pause) thermal_before=\(w.before) thermal_after=\(w.after)")
            }
            let runner = BenchmarkRunner()
            let cold = (await runtime.loadedModelId) != model.id
            do {
                let result = try await runner.run(
                    .init(runtime: runtime, model: model, task: task, coldRun: cold,
                          contextTokens: spec.contextTokens,
                          // a run that failed after the load leaves the state of the next one unsaid
                          passesBefore: cold ? 0 : (finishedRuns > 0 ? finishedRuns : nil),
                          restBeforeSeconds: rested)
                )
                finishedRuns += 1
                _ = try? await ResultStore.shared.save(result)
                // The console transcript is the raw record a driver keeps, so it carries the
                // fields a cell can't be audited without: the context it actually ran at, the
                // harness wall-clock rates (the only cross-arm-comparable ones), and the median
                // footprint/resident pair rather than the page-cache-noisy peaks.
                await log(String(
                    format: "YARDSTICK_RUN_OK run=%d cold=%d decode_tok_s=%.2f decode_tok_s_wall=%.2f ttft_ms=%d prefill_tok_s=%.1f prefill_tok_s_wall=%.1f prompt_tokens=%d peak_mb=%.0f median_mb=%.0f median_resident_mb=%.0f ctx=%d tokens=%d thermal_initial=%@ thermal_final=%@ harness=%@",
                    i, cold ? 1 : 0,
                    result.metrics.decodeTokensPerSecond,
                    result.metrics.decodeTokensPerSecondWallClock ?? 0,
                    result.metrics.firstTokenLatencyMS,
                    result.metrics.promptTokensPerSecond,
                    result.metrics.promptTokensPerSecondWallClock ?? 0,
                    result.metrics.promptTokenCount,
                    result.metrics.memoryPeakDuringDecodeMB,
                    result.metrics.memoryMedianMB ?? 0,
                    result.metrics.memoryMedianResidentMB ?? 0,
                    result.metrics.contextTokensConfigured ?? 0,
                    result.metrics.generatedTokenCount,
                    result.metrics.initialThermalState,
                    result.metrics.finalThermalState,
                    result.metrics.harnessStamp ?? "?"
                ))
                // Energy is only present on a real, unplugged battery drop.
                if let joules = result.metrics.energyJoules {
                    await log(String(
                        format: "YARDSTICK_ENERGY run=%d state=%@ battery_delta_pct=%.1f joules=%.1f avg_w=%.2f j_per_tok=%.4f window_s=%.0f tokens=%d",
                        i, result.device.batteryState,
                        result.metrics.batteryDeltaPercent,
                        joules,
                        result.metrics.averagePackagePowerW ?? 0,
                        result.metrics.energyJoulesPerToken ?? 0,
                        result.metrics.energyMeasurementWindowSeconds ?? 0,
                        result.metrics.generatedTokenCount
                    ))
                } else {
                    await log(String(
                        format: "YARDSTICK_ENERGY run=%d state=%@ battery_delta_pct=%.1f joules=nil (run too short, or plugged in/charging)",
                        i, result.device.batteryState, result.metrics.batteryDeltaPercent
                    ))
                }
            } catch {
                await log("YARDSTICK_RUN_FAIL run=\(i) error=\(error.localizedDescription)")
            }
        }
        await log("YARDSTICK_ALL_DONE")
        await finish(0)
    }

    /// One endurance session (`methodology/endurance.md`) on the phone: the
    /// multi-turn loop lives on `MediaPipeRuntime.enduranceChat`, the
    /// sampling/assembly in `EnduranceSession` — the same code the Mac CLI
    /// runs. Per-turn records stream to `Documents/results/<cell>_<start>.turns.ndjson`
    /// AS THEY COMPLETE (a crash leaves the series on disk; the record names the
    /// sidecar in `endurance.turnsSidecar`), the session record is saved like any
    /// other run. A session that did not complete keeps its record and reports
    /// RUN_FAIL (failed-runs-stay).
    private func runEndurance(
        runtime: any LLMRuntime, model: ModelInfo, task: EnduranceChatTask,
        contextTokens: Int?, runs: Int
    ) async {
        #if canImport(LiteRTLM)
        guard let litert = runtime as? MediaPipeRuntime else {
            await log("YARDSTICK_FATAL endurance requires runtime=litert-lm (persistent conversation + per-turn engine counters)")
            await finish(5)
            return
        }
        if runs > 1 {
            await log("YARDSTICK_WARN endurance runs=\(runs) ignored — one session per invocation; sessions are never pooled")
        }
        let budget = contextTokens ?? EnduranceChatTask.defaultContextTokens

        // Sidecar name is fixed BEFORE the session so turns can stream as they
        // complete; same shape as ResultStore's record names, stamped with the
        // session start (the record itself is stamped when it is assembled).
        let formatter = ISO8601DateFormatter()
        formatter.formatOptions = [.withInternetDateTime, .withDashSeparatorInDate]
        let stamp = formatter.string(from: Date()).replacingOccurrences(of: ":", with: "-")
        let sidecarName = "\(spec.runtime.rawValue)_\(model.id.replacingOccurrences(of: "/", with: "_"))_\(task.id)_\(stamp).turns.ndjson"
        let sidecarURL = ResultStore.shared.resultsDirectory.appendingPathComponent(sidecarName)
        let sidecar: NDJSONWriter
        do {
            sidecar = try NDJSONWriter(path: sidecarURL.path)
        } catch {
            await log("YARDSTICK_FATAL endurance sidecar_open_failed \(error.localizedDescription)")
            await finish(6)
            return
        }
        let turnEncoder = JSONEncoder()
        turnEncoder.outputFormatting = [.sortedKeys]

        await log("YARDSTICK_BEGIN runtime=\(spec.runtime.rawValue) model=\(model.id) task=\(task.id) runs=1 context_tokens=\(budget) turn_cap=\(task.parameters.maxTokens) sidecar=\(sidecarName)")
        do {
            let output = try await EnduranceSession.run(
                runtime: litert, model: model, task: task,
                contextTokens: contextTokens, turnsSidecarName: sidecarName
            ) { record in
                if let data = try? turnEncoder.encode(record) {
                    sidecar.writeLine(data)
                }
                // Console only (the driver's transcript); the on-screen log stays
                // quiet so a 30-minute session does not grow a 3,000-line view.
                let decode = record.decodeTokensPerSecond.map { String(format: "%.1f", $0) } ?? "-"
                print("YARDSTICK_TURN turn=\(record.turn) t=\(Int(record.startedAtSeconds))s decode=\(decode)tok/s kv=\(record.kvTokensAfterTurn ?? -1) footprintMB=\(Int(record.footprintAfterTurnMB)) residentMB=\(Int(record.residentAfterTurnMB ?? 0)) thermal=\(record.thermalState) stop=\(record.stopReason)\(record.rollover ? " ROLLOVER" : "")\(record.degenerate ? " DEGENERATE" : "")")
                fflush(stdout)
            }
            sidecar.close()
            let result = output.result
            _ = try? await ResultStore.shared.save(result)
            let e = result.endurance
            func fmt(_ v: Double?) -> String { v.map { String(format: "%.2f", $0) } ?? "n/a" }
            await log("YARDSTICK_ENDURANCE status=\(e?.status ?? "?") turns=\(e?.turnsCompleted ?? 0) rollovers=\(e?.conversationRollovers ?? 0) elapsed_s=\(Int(e?.elapsedSeconds ?? 0)) decode_median=\(fmt(result.metrics.decodeTokensPerSecond)) first_window=\(fmt(e?.decodeTokSFirstWindowMedian)) last_window=\(fmt(e?.decodeTokSLastWindowMedian)) decay_pct=\(fmt(e?.decodeDecayPercent)) mem_slope_mb_per_turn=\(fmt(e?.memorySlopeMBPerTurn)) footprint_first_mb=\(fmt(e?.footprintAfterFirstTurnMB)) footprint_last_mb=\(fmt(e?.footprintAfterLastTurnMB)) degenerate_turns=\(e?.degenerateTurnCount ?? 0) thermal_initial=\(result.metrics.initialThermalState) thermal_final=\(result.metrics.finalThermalState) sidecar=\(sidecarName)")
            if let status = e?.status, status != "completed" {
                await log("YARDSTICK_RUN_FAIL run=1 error=endurance \(status): \(e?.failureDetail ?? "?") (record kept)")
            } else {
                await log(String(
                    format: "YARDSTICK_RUN_OK run=1 cold=1 decode_tok_s=%.2f decode_tok_s_wall=%.2f ttft_ms=%d prefill_tok_s=%.1f prefill_tok_s_wall=%.1f prompt_tokens=%d peak_mb=%.0f median_mb=%.0f median_resident_mb=%.0f ctx=%d tokens=%d thermal_initial=%@ thermal_final=%@ harness=%@",
                    result.metrics.decodeTokensPerSecond,
                    result.metrics.decodeTokensPerSecondWallClock ?? 0,
                    result.metrics.firstTokenLatencyMS,
                    result.metrics.promptTokensPerSecond,
                    result.metrics.promptTokensPerSecondWallClock ?? 0,
                    result.metrics.promptTokenCount,
                    result.metrics.memoryPeakDuringDecodeMB,
                    result.metrics.memoryMedianMB ?? 0,
                    result.metrics.memoryMedianResidentMB ?? 0,
                    result.metrics.contextTokensConfigured ?? 0,
                    result.metrics.generatedTokenCount,
                    result.metrics.initialThermalState,
                    result.metrics.finalThermalState,
                    result.metrics.harnessStamp ?? "?"
                ))
            }
        } catch {
            sidecar.close()
            await log("YARDSTICK_RUN_FAIL run=1 error=\(error.localizedDescription) (partial turn series kept in \(sidecarName))")
        }
        await log("YARDSTICK_ALL_DONE")
        await finish(0)
        #else
        await log("YARDSTICK_FATAL endurance unavailable (LiteRTLM not linked)")
        await finish(5)
        #endif
    }

    /// Runs LiteRT-LM's forced benchmark instead of driving a task through
    /// `BenchmarkRunner`. Reports the engine's internal prefill/decode counters, which
    /// is the only way to get a LiteRT prefill tok/s at a fixed prompt length: the
    /// streaming path leaves the counters unfinalized whenever output is capped.
    ///
    /// `runs` passes run back to back in this process, one YARDSTICK_NATIVE_OK line each, on one
    /// engine that is loaded once before them, for every runtime: run 1 is the first pass after
    /// the load (cold), runs 2...N follow a whole pass (warm). `--litert-native-engine new` calls
    /// LiteRT-LM's `benchmark()` instead, which builds and releases an engine in every call (the
    /// rows before 2026-12-23).
    ///
    /// `recordTask` (`--task native-benchmark-<P>x<D>`): each call also writes one record under
    /// that task (`NativeBenchmarkRecord`). Supports LiteRT-LM (`MediaPipeRuntime`), MLX
    /// (`MLXRuntime`), and llama.cpp (`LlamaCppRuntime`).
    private func runNativeBenchmark(
        runtime: any LLMRuntime, model: ModelInfo, spec: (prefill: Int, decode: Int),
        runs: Int, contextTokensValue: Int?, coolWaitSeconds: Int? = nil, recordTask: String? = nil
    ) async {
        struct CallOutcome {
            let prefillTokenCount: Int
            let prefillTokensPerSecond: Double
            let decodeTokenCount: Int
            let decodeTokensPerSecond: Double
            let ttftSeconds: Double
            let initSeconds: Double
            let instrument: String
            var sampler: String? = nil
            var enginePackage: String? = nil
            var firstStepAtMostSeconds: Double? = nil
            var mlxModelClass: String? = nil
            var mlxPrefillSplit: String? = nil

            var harnessSuffix = ""

            var mlxConsoleFields: String {
                guard let mlxModelClass, let mlxPrefillSplit else { return "" }
                return " mlx_model_class=\(mlxModelClass) mlx_prefill_split=\(mlxPrefillSplit)"
            }
        }
        let contextTokens = contextTokensValue ?? (max(spec.prefill, spec.decode) + 32)
        if contextTokensValue == nil {
            await log("YARDSTICK_WARN native_benchmark context_tokens=\(contextTokens) (defaulted; pass --context-tokens)")
        }
        let runtimeLabel = await runtime.recordRuntimeLabel
        await log("YARDSTICK_BEGIN native_benchmark runtime=\(runtimeLabel) model=\(model.id) prefill=\(spec.prefill) decode=\(spec.decode) context_tokens=\(contextTokens) runs=\(runs)")
        let warmRuns = runs > 1 ? "runs 2...\(runs)" : "none (--runs 1)"
        let pauseNote = coolWaitSeconds.map { "before every call a pause of \($0) s, up to \(2 * $0) s until thermal nominal" } ?? "no pause between calls"
        await log("YARDSTICK_NOTE native_benchmark cold=run 1 warm=\(warmRuns) (\(pauseNote))")

        var contextTokensAllocated: Int?
        var sharedLoadSeconds: Double = 0
        var engineKept = true
        var harness = BenchmarkRunner.harnessStamp
        do {
            #if canImport(LiteRTLM)
            if let litert = runtime as? MediaPipeRuntime {
                engineKept = MediaPipeRuntime.nativeEngine == .one
                harness += MediaPipeRuntime.nativeHarnessSuffix
                await log("YARDSTICK_NOTE litert_native_engine=\(MediaPipeRuntime.nativeEngine.rawValue) litert_sampler=\(MediaPipeRuntime.samplerPick.rawValue)")
                if engineKept {
                    let loadSampler = MemorySampler()
                    await loadSampler.start()
                    let t0 = CFAbsoluteTimeGetCurrent()
                    do {
                        try await litert.loadNativeBenchmark(
                            model, prefillTokens: spec.prefill, decodeTokens: spec.decode, maxNumTokens: contextTokens)
                    } catch {
                        await loadSampler.stop()
                        throw error
                    }
                    let loadSeconds = CFAbsoluteTimeGetCurrent() - t0
                    await loadSampler.stop()
                    let loadPeakMB = await loadSampler.peakMB
                    await log(String(format: "YARDSTICK_NOTE litert_native_load wall_s=%.3f peak_mb=%.0f", loadSeconds, loadPeakMB))
                }
            }
            #endif
            #if canImport(MLXLLM)
            if let mlx = runtime as? MLXRuntime {
                let t0 = CFAbsoluteTimeGetCurrent()
                try await mlx.loadModel(model) { _ in }
                sharedLoadSeconds = CFAbsoluteTimeGetCurrent() - t0
            }
            #endif
            #if canImport(llama)
            if let llama = runtime as? LlamaCppRuntime {
                await llama.prepareContext(maxContextTokens: contextTokens)
                let t0 = CFAbsoluteTimeGetCurrent()
                try await llama.loadModel(model) { _ in }
                sharedLoadSeconds = CFAbsoluteTimeGetCurrent() - t0
                contextTokensAllocated = await llama.recordConditions?.contextTokensAllocated
                harness += await llama.harnessSuffix    // the cache of sliding-window layers, known once the model is read
            }
            #endif
        } catch {
            await log("YARDSTICK_FATAL native_benchmark_load_failed \(error.localizedDescription)")
            await finish(6)
            return
        }

        for run in 1...runs {
            var rested: Int?
            if let pause = coolWaitSeconds {
                let w = await HeadlessRun.coolWait(pause: pause)
                rested = w.waited
                await log("YARDSTICK_NOTE native_benchmark cool_wait run=\(run) waited_s=\(w.waited) pause_s=\(pause) thermal_before=\(w.before) thermal_after=\(w.after)")
            }
            let thermalInitial = ThermalMonitor.describe(ProcessInfo.processInfo.thermalState)
            let deviceAtStart = recordTask == nil ? nil : DeviceSnapshot.capture()
            let sampler = MemorySampler()
            await sampler.start()
            do {
                let callStart = CFAbsoluteTimeGetCurrent()
                var outcomeOpt: CallOutcome? = nil
                #if canImport(LiteRTLM)
                if outcomeOpt == nil, let litert = runtime as? MediaPipeRuntime {
                    let info = engineKept
                        ? try await litert.nativeBenchmarkPass()
                        : try await litert.nativeBenchmark(
                            model, prefillTokens: spec.prefill, decodeTokens: spec.decode,
                            maxNumTokens: contextTokens)
                    // Only a text has to show here that it filled the prompt. A pass without one is recorded with the counts it ran.
                    guard MediaPipeRuntime.nativePrompt == .fill
                            || (info.prefillTokenCount == spec.prefill && info.decodeTokenCount == spec.decode) else {
                        await sampler.stop()
                        await log("YARDSTICK_FATAL native count mismatch run=\(run) prefill=\(info.prefillTokenCount) decode=\(info.decodeTokenCount)")
                        await finish(6)
                        return
                    }
                    outcomeOpt = CallOutcome(
                        prefillTokenCount: info.prefillTokenCount,
                        prefillTokensPerSecond: info.prefillTokensPerSecond,
                        decodeTokenCount: info.decodeTokenCount,
                        decodeTokensPerSecond: info.decodeTokensPerSecond,
                        ttftSeconds: info.timeToFirstTokenSeconds,
                        // The engine repeats its load time in every pass; it belongs to the first pass after it.
                        initSeconds: engineKept && run > 1 ? 0 : info.initTimeSeconds,
                        instrument: "litert-lm \(engineKept ? "forced benchmark on one engine" : "native benchmark()") via BenchmarkApp --task \(recordTask ?? "native")",
                        sampler: await litert.samplerWords,
                        enginePackage: MediaPipeRuntime.nativePackageNote(engineArtifact: EnginePins.artifact(for: runtime.kind)),
                        firstStepAtMostSeconds: info.firstStepAtMostSeconds)
                }
                #endif
                #if canImport(MLXLLM)
                if outcomeOpt == nil, let mlx = runtime as? MLXRuntime {
                    let r = try await mlx.nativeBenchmark(prefillTokens: spec.prefill, decodeTokens: spec.decode)
                    outcomeOpt = CallOutcome(
                        prefillTokenCount: r.prefillTokenCount,
                        prefillTokensPerSecond: r.prefillTokensPerSecond,
                        decodeTokenCount: r.decodeTokenCount,
                        decodeTokensPerSecond: r.decodeTokensPerSecond,
                        ttftSeconds: r.prefillSeconds,
                        initSeconds: run == 1 ? sharedLoadSeconds : 0,
                        instrument: "mlx-swift MLXRuntime.nativeBenchmark via BenchmarkApp --task \(recordTask ?? "native")",
                        mlxModelClass: r.modelClass, mlxPrefillSplit: r.prefillSplit,
                        harnessSuffix: MLXRuntime.nativeHarnessSuffix)
                }
                #endif
                #if canImport(llama)
                if outcomeOpt == nil, let llama = runtime as? LlamaCppRuntime {
                    let r = try await llama.nativeBenchmark(prefillTokens: spec.prefill, decodeTokens: spec.decode)
                    outcomeOpt = CallOutcome(
                        prefillTokenCount: r.prefillTokenCount,
                        prefillTokensPerSecond: r.prefillTokensPerSecond,
                        decodeTokenCount: r.decodeTokenCount,
                        decodeTokensPerSecond: r.decodeTokensPerSecond,
                        ttftSeconds: r.prefillSeconds,
                        initSeconds: run == 1 ? sharedLoadSeconds : 0,
                        instrument: "llama.cpp LlamaCppRuntime.nativeBenchmark via BenchmarkApp --task \(recordTask ?? "native")")
                }
                #endif
                guard let outcome = outcomeOpt else {
                    await sampler.stop()
                    await log("YARDSTICK_FATAL native_benchmark unsupported for runtime=\(runtimeLabel)")
                    await finish(5)
                    return
                }

                let wallSeconds = CFAbsoluteTimeGetCurrent() - callStart
                await sampler.stop()
                let thermalFinal = ThermalMonitor.describe(ProcessInfo.processInfo.thermalState)
                let peakMB = await sampler.peakMB
                let peakResidentMB = await sampler.peakResidentMB
                let medianMB = await sampler.medianMB
                let medianResidentMB = await sampler.medianResidentMB
                let samples = await sampler.sampleCount
                let teardownFootprintMB = MemoryMonitor.footprintMB()
                let passState = PassState.native(run: run, engineKept: engineKept)
                await log(String(
                    format: "YARDSTICK_NATIVE_OK runtime=%@ run=%d runs=%d cold=%d prefill_tokens=%d prefill_tok_s=%.2f decode_tokens=%d decode_tok_s=%.2f ttft_ms=%.1f init_s=%.2f context_tokens=%d peak_mb=%.0f median_mb=%.0f median_resident_mb=%.0f samples=%d teardown_footprint_mb=%.0f thermal_initial=%@ thermal_final=%@ wall_s=%.3f harness=%@",
                    runtimeLabel, run, runs, run == 1 ? 1 : 0,
                    outcome.prefillTokenCount, outcome.prefillTokensPerSecond,
                    outcome.decodeTokenCount, outcome.decodeTokensPerSecond,
                    outcome.ttftSeconds * 1000, outcome.initSeconds,
                    contextTokens, peakMB, medianMB, medianResidentMB, samples,
                    teardownFootprintMB,
                    thermalInitial, thermalFinal, wallSeconds,
                    harness + outcome.harnessSuffix
                ) + outcome.mlxConsoleFields + (contextTokensAllocated.map { " context_tokens_allocated=\($0)" } ?? "")
                    + passState.consoleField + (rested.map { " rest_before_s=\($0)" } ?? "") + (outcome.sampler.map { " sampler=\($0.replacingOccurrences(of: " ", with: "_"))" } ?? "")
                    + (outcome.firstStepAtMostSeconds.map { String(format: " first_step_at_most_ms=%.3f", $0 * 1000) } ?? ""))
                if let recordTask, var device = deviceAtStart {
                    let battery = DeviceSnapshot.currentBattery()
                    device.batteryState = battery.state
                    device.batteryLevel = battery.level
                    let record = NativeBenchmarkRecord(
                        timestamp: Date(), device: device, runtime: runtimeLabel,
                        engineVersion: EnginePins.version(for: runtime.kind),
                        engineArtifact: EnginePins.artifact(for: runtime.kind),
                        model: model, modelRevision: HFDownloader.resolvedRevision(hfRepoId: model.hfRepoId),
                        task: recordTask,
                        metrics: .init(
                            coldRun: run == 1,
                            promptTokenCount: outcome.prefillTokenCount,
                            generatedTokenCount: outcome.decodeTokenCount,
                            promptTokensPerSecond: outcome.prefillTokensPerSecond,
                            decodeTokensPerSecond: outcome.decodeTokensPerSecond,
                            firstTokenLatencyMS: outcome.ttftSeconds * 1000,
                            firstStepAtMostMS: outcome.firstStepAtMostSeconds.map { $0 * 1000 },
                            loadTimeSeconds: outcome.initSeconds,
                            memoryPeakDuringDecodeMB: peakMB,
                            memoryPeakResidentMB: peakResidentMB > 0 ? peakResidentMB : nil,
                            memoryMedianMB: medianMB > 0 ? medianMB : nil,
                            memoryMedianResidentMB: medianResidentMB > 0 ? medianResidentMB : nil,
                            memorySampleCount: samples,
                            memoryPostTeardownFootprintMB: teardownFootprintMB,
                            contextTokensConfigured: contextTokens,
                            wallSeconds: wallSeconds,
                            initialThermalState: thermalInitial,
                            finalThermalState: thermalFinal,
                            harnessStamp: harness + outcome.harnessSuffix),
                        conditions: .init(
                            instrument: outcome.instrument,
                            run: run, runs: runs, passState: passState, restBeforeSeconds: rested, sampler: outcome.sampler,
                            nativePrompt: harness.contains("+text-prompt") ? "text" : nil,
                            enginePackage: outcome.enginePackage,
                            mlxModelClass: outcome.mlxModelClass,
                            mlxPrefillSplit: outcome.mlxPrefillSplit, contextTokensAllocated: contextTokensAllocated))
                    do {
                        _ = try await ResultStore.shared.save(record, runtime: record.runtime, modelId: model.id,
                                                              task: recordTask, timestamp: record.timestamp)
                    } catch {
                        await log("YARDSTICK_WARN native_record_not_written run=\(run) \(error.localizedDescription)")
                    }
                }
            } catch {
                await sampler.stop()
                await log("YARDSTICK_FATAL native_benchmark_failed run=\(run) runs=\(runs) \(error.localizedDescription)")
                await finish(6)
                return
            }
        }
        await finish(0)
    }

    /// Apple's `llm-benchmark` measurement on the Core AI stock path
    /// (`CoreAIRuntime.nativeBenchmarkStock`, the code the Mac CLI runs too): `trials` timed
    /// trials after one warmup trial, one YARDSTICK_NATIVE_OK line per trial in the LiteRT row's
    /// field names, so scripts/import_native_benchmark.py lifts them as native-benchmark-<P>x<D>.
    /// The warmup trial has its own line too (trial=0 cold=1: the first generate on this engine);
    /// the timed trials are cold=0.
    private func runCoreAINativeBenchmark(
        runtime: any LLMRuntime, model: ModelInfo, spec: (prefill: Int, decode: Int),
        trials: Int, contextTokensValue: Int?
    ) async {
        guard let coreAI = runtime as? CoreAIRuntime else {
            await log("YARDSTICK_FATAL native_benchmark --coreai-native-benchmark requires runtime=core-ai")
            await finish(5)
            return
        }
        await log("YARDSTICK_BEGIN native_benchmark model=\(model.id) prefill=\(spec.prefill) decode=\(spec.decode) runtime=core-ai trials=\(trials)")
        do {
            let result = try await coreAI.nativeBenchmarkStock(
                model, prefill: spec.prefill, decode: spec.decode, trials: trials
            ) { setup, trial in
                // Console only, like the endurance turn lines; the screen gets the summary.
                print(CoreAINativeBenchmark.line(setup, trial, harness: BenchmarkRunner.harnessStamp))
                fflush(stdout)
            }
            // The bundle fixes the context. A forced budget it could not apply is said out loud
            // (the lines carry the bundle's value), as BenchmarkRunner does for a task run.
            if let forced = contextTokensValue, forced != result.setup.contextTokens {
                await log("YARDSTICK_WARN context_tokens_forced=\(forced) runtime_context_tokens=\(result.setup.contextTokens) recorded=\(result.setup.contextTokens) (fixed by the loaded artifact; the forced value does not apply)")
            }
            await log(CoreAINativeBenchmark.summaryLine(result))
            await log("YARDSTICK_ALL_DONE")
            await finish(0)
        } catch {
            await log("YARDSTICK_FATAL native_benchmark_failed \(error.localizedDescription)")
            await finish(6)
        }
    }
}

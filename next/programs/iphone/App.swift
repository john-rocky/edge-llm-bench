// The entry point in a private copy of BenchmarkApp's single-engine target.
import CryptoKit
import SwiftUI
import UIKit

private struct Question: BenchmarkTask {
    let id: String
    let prompt: String
    let parameters: GenerationParameters
    var title: String { id }
    var summary: String { id }
}

private struct NativePass: Encodable {
    let task, runtime, engineVersion: String
    let model: ModelInfo
    let device: DeviceSnapshot
    let conditions: RunConditions?
    let run, runs: Int
    let promptSplit: String?      // the chunks in which MLX read the prompt, such as 512+511+1
    var metrics: Metrics

    struct Metrics: Encodable {
        let coldRun: Bool
        let promptTokenCount, generatedTokenCount: Int
        let promptTokensPerSecond, decodeTokensPerSecond: Double
        let firstTokenLatencyMS: Double?
        let totalGenerationTimeSeconds: Double
        let contextTokensConfigured: Int?
        let initialThermalState, finalThermalState: String
        var memoryPeakMB, memoryMedianMB: Double?
    }
}

private struct Request: Decodable, Sendable {
    let prompt: String
    let model: ModelInfo
    let files: [String: String]  // relative name to SHA-256
    let makeRoom: [String: Int64]?  // bytes per hash, only with permission
    let keepFree: Int64?

    func digest(_ file: URL) throws -> String {
        guard try FileManager.default.attributesOfItem(atPath: file.path)[.type] as? FileAttributeType == .typeRegular
        else { throw LLMRuntimeError.loadFailed("Expected a regular model file.") }
        let input = try FileHandle(forReadingFrom: file)
        defer { try? input.close() }
        var sum = SHA256()
        while let block = try input.read(upToCount: 1048576), !block.isEmpty { sum.update(data: block) }
        return sum.finalize().map { String(format: "%02x", $0) }.joined()
    }

    func space(_ store: URL, _ tmp: URL, missing: [String], key: String) throws -> Int64 {
        let fm = FileManager.default
        func available() throws -> Int64 {
            let attrs = try fm.attributesOfFileSystem(forPath: store.path)
            return (attrs[.systemFreeSize] as? NSNumber)?.int64Value ?? -1
        }
        var free = try available()
        guard let makeRoom, free >= 0 else { return free }
        var need = keepFree ?? (2 << 30)
        for hash in missing {
            guard let size = makeRoom[hash], size >= 0, size <= Int64.max - need else { return free }
            need += size
        }
        guard free < need else { return free }
        var candidates: [(Date, URL, Int64)] = []
        for name in try fm.contentsOfDirectory(atPath: store.path) {
            guard name.utf8.count == 64, name.allSatisfy({ "0123456789abcdef".contains($0) }),
                  !files.values.contains(name) else { continue }
            let file = store.appendingPathComponent(name)
            guard let attrs = try? fm.attributesOfItem(atPath: file.path),
                  attrs[.type] as? FileAttributeType == .typeRegular,
                  (attrs[.referenceCount] as? NSNumber)?.intValue == 1,
                  let sent = attrs[.modificationDate] as? Date,
                  let size = attrs[.size] as? NSNumber, size.int64Value > 0 else { continue }
            let note = try? fm.attributesOfItem(atPath: file.path + ".used")
            candidates.append((note?[.modificationDate] as? Date ?? sent, file, size.int64Value))
        }
        // Oldest use first, until enough would be free. When even all of them are not enough, none is removed.
        var chosen: [(URL, Int64)] = [], after = free
        for (_, file, size) in candidates.sorted(by: { $0.0 < $1.0 }) {
            guard after < need else { break }
            guard (try? digest(file)) == file.lastPathComponent else { continue }
            chosen.append((file, size))
            after += size
        }
        guard after >= need else { return free }
        for (i, (file, size)) in chosen.enumerated() {
            free = try available()
            guard free >= 0, free < need, !fm.fileExists(atPath: tmp.appendingPathComponent(key + ".cancel").path),
                  chosen[i...].reduce(free, { $0.addingReportingOverflow($1.1).partialValue }) >= need else { break }
            try fm.removeItem(at: file)
            print("NEXT_REMOVED \(key) \(file.lastPathComponent) \(size)")
            fflush(nil)
            free = try available()
        }
        return free
    }

    func stage(_ key: String, _ kind: RuntimeKind, _ tmp: URL) async throws {
        let fm = FileManager.default
        let library = fm.urls(for: .libraryDirectory, in: .userDomainMask)[0]
        let store = library.appendingPathComponent("next")
        guard try fm.attributesOfItem(atPath: library.path)[.type] as? FileAttributeType == .typeDirectory
        else { throw LLMRuntimeError.loadFailed("Invalid library folder.") }
        try fm.createDirectory(at: store, withIntermediateDirectories: true)
        guard try fm.attributesOfItem(atPath: store.path)[.type] as? FileAttributeType == .typeDirectory
        else { throw LLMRuntimeError.loadFailed("Invalid model folder.") }
        func incoming(_ hash: String) -> URL { tmp.appendingPathComponent("next-" + hash) }
        var missing: [String] = []
        for hash in Set(files.values) {
            let path = store.appendingPathComponent(hash)
            if fm.fileExists(atPath: path.path) {
                guard try digest(path) == hash else { throw LLMRuntimeError.loadFailed("A stored model changed.") }
                continue
            }
            // The previous cable may have gone away after copying some complete shards.
            let file = incoming(hash)
            if fm.fileExists(atPath: file.path) {
                if try digest(file) == hash {
                    try fm.moveItem(at: file, to: path)
                    continue
                }
                try fm.moveItem(at: file, to: tmp.appendingPathComponent(UUID().uuidString))
            }
            missing.append(hash)
        }
        let free = try space(store, tmp, missing: missing, key: key)
        let ask = String(decoding: try JSONEncoder().encode(missing), as: UTF8.self)
        print("NEXT_READY \(key) \(free) \(ask)")
        fflush(nil)
        let end = SteadyClock.seconds() + 3600
        while !fm.fileExists(atPath: tmp.appendingPathComponent(key + ".go").path) {
            guard SteadyClock.seconds() < end, !fm.fileExists(atPath: tmp.appendingPathComponent(key + ".cancel").path) else { throw LLMRuntimeError.loadFailed("Copy timed out.") }
            try await Task.sleep(for: .milliseconds(200))
        }
        for hash in missing {
            let file = incoming(hash)
            guard try digest(file) == hash else { throw LLMRuntimeError.loadFailed("Wrong model digest.") }
            try fm.moveItem(at: file, to: store.appendingPathComponent(hash))
        }
        // Give each model its own names, including the tokenizer and all weight shards.
        let folder = HFDownloader.modelDirectory(runtime: kind, hfRepoId: model.hfRepoId)
        for (name, hash) in files {
            let source = store.appendingPathComponent(hash)
            let path = folder.appendingPathComponent(name)
            try fm.createDirectory(at: path.deletingLastPathComponent(), withIntermediateDirectories: true)
            if !fm.fileExists(atPath: path.path) {
                // A hard link would keep the bytes after removal. The container can move on install.
                let depth = path.deletingLastPathComponent().pathComponents.count - library.deletingLastPathComponent().pathComponents.count
                let target = String(repeating: "../", count: depth) + "Library/next/" + hash
                try fm.createSymbolicLink(atPath: path.path, withDestinationPath: target)
            }
            let original = try fm.attributesOfItem(atPath: source.path)[.systemFileNumber] as? NSNumber
            guard let original, original == (try fm.attributesOfItem(atPath: path.resolvingSymlinksInPath().path)[.systemFileNumber] as? NSNumber)
            else { throw LLMRuntimeError.loadFailed("A model file changed.") }
            // LiteRT-LM names its cache by the time of the model file, so the last use stands in a file beside it.
            try Data().write(to: store.appendingPathComponent(hash + ".used"), options: .atomic)
        }
    }
}

@main
struct NextApp: App {
    @State private var started = false

    var body: some Scene {
        WindowGroup {
            Text("Measuring on this iPhone").task {
                guard !started else { return }
                started = true
                UIApplication.shared.isIdleTimerDisabled = true
                do {
                    try await measure()
                    fflush(nil)
                    _exit(0)
                } catch {
                    print("NEXT_ERROR \(error.localizedDescription)")
                    fflush(nil)
                    _exit(1)
                }
            }
        }
    }

    private func measure() async throws {
        let args = CommandLine.arguments
        func value(_ flag: String) -> String? {
            guard let i = args.firstIndex(of: flag), i + 1 < args.count else { return nil }
            return args[i + 1]
        }
        guard let key = value("--next"), UUID(uuidString: key) != nil,
              let name = value("--runtime"), let kind = RuntimeKind(rawValue: name),
              let tokens = Int(value("--tokens") ?? ""), let count = Int(value("--replies") ?? "1"),
              tokens > 0, count > 0, let backend = value("--backend"), ["cpu", "gpu"].contains(backend),
              let release = EnginePins.version(for: kind), release == value("--release")
        else { throw LLMRuntimeError.unsupported("Check the app and release.") }
        let tmp = URL(fileURLWithPath: NSHomeDirectory()).appendingPathComponent("tmp")
        let data = try Data(contentsOf: tmp.appendingPathComponent(key + ".request"))
        let request = try JSONDecoder().decode(Request.self, from: data)
        guard request.model.id == value("--model") else { throw LLMRuntimeError.loadFailed("Wrong model.") }
        let catalog = tmp.appendingPathComponent(key + ".catalog")
        try JSONEncoder().encode([name: [request.model]]).write(to: catalog, options: .withoutOverwriting)
        setenv("BENCH_EXTRA_CATALOG", catalog.path, 1)
        guard ProcessInfo.processInfo.thermalState == .nominal else {
            throw LLMRuntimeError.loadFailed("The phone is warm. Let it cool.")
        }
        try await request.stage(key, kind, tmp)
        let runtime: any LLMRuntime
        switch kind {
        #if canImport(llama)
        case .llamaCpp:
            LlamaCppRuntime.launchBackend = backend == "cpu" ? .cpu : .gpu
            runtime = LlamaCppRuntime()
        #endif
        #if canImport(MLXLLM)
        case .mlxSwift where backend == "gpu": runtime = MLXRuntime()
        #endif
        #if canImport(LiteRTLM)
        case .mediaPipe: runtime = MediaPipeRuntime(backend: backend == "cpu" ? .cpu : .gpu)
        #endif
        default: throw LLMRuntimeError.unsupported(name)
        }
        let result = tmp.appendingPathComponent(key + ".json")
        let context = value("--context").flatMap(Int.init)
        if args.contains("--prompt-tokens") {
            guard let prompt = Int(value("--prompt-tokens") ?? ""), prompt > 0, tokens > 1,
                  !args.contains("--prompt"), !args.contains("--thinking"), request.prompt.isEmpty,
                  !args.contains("--context") || context != nil
            else { throw LLMRuntimeError.unsupported("Check the fixed token counts.") }
            let rows = try await native(runtime, request.model, key: key, release: release, prompt: prompt,
                                        tokens: tokens, count: count, context: context)
            try JSONEncoder().encode(rows).write(to: result, options: .withoutOverwriting)
            return
        }
        let task = Question(id: key, prompt: request.prompt,
                            parameters: GenerationParameters(maxTokens: tokens, temperature: 0, topP: 1))
        var rows: [BenchmarkResult] = []
        let runner = BenchmarkRunner()
        for i in 0..<count {
            guard ProcessInfo.processInfo.thermalState == .nominal else {
                throw LLMRuntimeError.loadFailed("The phone is warm. Let it cool.")
            }
            let row = try await runner.run(.init(runtime: runtime, model: request.model, task: task, coldRun: i == 0,
                                                 contextTokens: context, passesBefore: i, settleSeconds: 0))
            rows.append(row)
        }
        try JSONEncoder().encode(rows).write(to: result, options: .withoutOverwriting)
    }

    private func native(_ runtime: any LLMRuntime, _ model: ModelInfo, key: String, release: String,
                        prompt: Int, tokens: Int, count: Int, context: Int?) async throws -> [NativePass] {
        let sampler = MemorySampler()
        await sampler.start(intervalMS: 500)
        do {
            #if canImport(llama)
            guard let engine = runtime as? LlamaCppRuntime, let context, context >= 256,
                  context <= Int(Int32.max), prompt <= context - (tokens - 1)
            else { throw LLMRuntimeError.unsupported("Check the llama.cpp context size.") }
            await engine.prepareContext(maxContextTokens: context)
            try await engine.loadModel(model) { _ in }
            #elseif canImport(MLXLLM)
            guard let engine = runtime as? MLXRuntime, context == nil else {
                throw LLMRuntimeError.unsupported("MLX sets its own context.")
            }
            MLXRuntime.nativeStep = .package      // each model reads the prompt in its own chunks, as in a question
            try await engine.loadModel(model) { _ in }
            #elseif canImport(LiteRTLM)
            guard let engine = runtime as? MediaPipeRuntime, let context, context > 0, context <= Int(Int32.max)
            else { throw LLMRuntimeError.unsupported("Check the LiteRT-LM context size.") }
            try await engine.loadNativeBenchmark(model, prefillTokens: prompt, decodeTokens: tokens, maxNumTokens: context)
            #endif
            await sampler.stop()
            let loadPeak = await sampler.peakMB
            let label = await runtime.recordRuntimeLabel
            let conditions = await runtime.recordConditions
            var rows: [NativePass] = []
            await sampler.start(intervalMS: 500)
            for run in 1...count {
                let device = DeviceSnapshot.capture()
                guard device.initialThermalState == "nominal" else {
                    throw LLMRuntimeError.loadFailed("The phone is warm. Let it cool.")
                }
                let start = SteadyClock.seconds()
                #if canImport(LiteRTLM)
                let info = try await engine.nativeBenchmarkPass()
                let first: Double? = nil
                #else
                let info = try await engine.nativeBenchmark(prefillTokens: prompt, decodeTokens: tokens)
                let first = info.prefillSeconds * 1000
                #endif
                #if canImport(MLXLLM)
                let split: String? = info.prefillSplit
                #else
                let split: String? = nil
                #endif
                let elapsed = SteadyClock.seconds() - start
                guard info.prefillTokenCount == prompt, info.decodeTokenCount == tokens else {
                    throw LLMRuntimeError.generationFailed("Wrong fixed token counts.")
                }
                let metrics = NativePass.Metrics(
                    coldRun: run == 1, promptTokenCount: info.prefillTokenCount, generatedTokenCount: info.decodeTokenCount,
                    promptTokensPerSecond: info.prefillTokensPerSecond, decodeTokensPerSecond: info.decodeTokensPerSecond,
                    firstTokenLatencyMS: first, totalGenerationTimeSeconds: elapsed, contextTokensConfigured: context,
                    initialThermalState: device.initialThermalState,
                    finalThermalState: ThermalMonitor.describe(ProcessInfo.processInfo.thermalState))
                rows.append(NativePass(task: key, runtime: label, engineVersion: release, model: model,
                                       device: device, conditions: conditions, run: run, runs: count, promptSplit: split,
                                       metrics: metrics))
            }
            await sampler.stop()
            let peak = max(loadPeak, await sampler.peakMB)
            let median = await sampler.medianMB
            let samples = await sampler.sampleCount
            for i in rows.indices {
                if peak > 0 { rows[i].metrics.memoryPeakMB = peak }
                if samples >= 3 && median > 0 { rows[i].metrics.memoryMedianMB = median }
            }
            return rows
        } catch {
            await sampler.stop()
            throw error
        }
    }
}

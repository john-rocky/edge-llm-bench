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

private struct Request: Decodable, Sendable {
    let prompt: String
    let model: ModelInfo
    let files: [String: String]  // relative name to SHA-256

    func digest(_ file: URL) throws -> String {
        let input = try FileHandle(forReadingFrom: file)
        defer { try? input.close() }
        var sum = SHA256()
        while let block = try input.read(upToCount: 1048576), !block.isEmpty { sum.update(data: block) }
        return sum.finalize().map { String(format: "%02x", $0) }.joined()
    }

    func stage(_ key: String, _ kind: RuntimeKind, _ tmp: URL) async throws {
        let fm = FileManager.default
        let store = fm.urls(for: .libraryDirectory, in: .userDomainMask)[0].appendingPathComponent("next")
        try fm.createDirectory(at: store, withIntermediateDirectories: true)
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
        let free = try fm.attributesOfFileSystem(forPath: store.path)[.systemFreeSize] as? NSNumber
        let ask = String(decoding: try JSONEncoder().encode(missing), as: UTF8.self)
        print("NEXT_READY \(key) \(free?.int64Value ?? -1) \(ask)")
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
            if !fm.fileExists(atPath: path.path) { try fm.linkItem(at: source, to: path) }
            let original = try fm.attributesOfItem(atPath: source.path)[.systemFileNumber] as? NSNumber
            guard let original, original == (try fm.attributesOfItem(atPath: path.path)[.systemFileNumber] as? NSNumber)
            else { throw LLMRuntimeError.loadFailed("A model file changed.") }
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
              let backend = value("--backend"), EnginePins.version(for: kind) == value("--release")
        else { throw LLMRuntimeError.unsupported("Check the app and release.") }
        let tmp = URL(fileURLWithPath: NSHomeDirectory()).appendingPathComponent("tmp")
        let data = try Data(contentsOf: tmp.appendingPathComponent(key + ".request"))
        let request = try JSONDecoder().decode(Request.self, from: data)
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
        case .mlxSwift: runtime = MLXRuntime()
        #endif
        #if canImport(LiteRTLM)
        case .mediaPipe: runtime = MediaPipeRuntime(backend: backend == "cpu" ? .cpu : .gpu)
        #endif
        default: throw LLMRuntimeError.unsupported(name)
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
                                                 contextTokens: value("--context").flatMap(Int.init), passesBefore: i))
            rows.append(row)
        }
        try JSONEncoder().encode(rows).write(to: tmp.appendingPathComponent(key + ".json"), options: .withoutOverwriting)
    }
}

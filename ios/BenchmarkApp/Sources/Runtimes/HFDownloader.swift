import Foundation
import HuggingFace

/// Shared helper that downloads a HuggingFace repo (or a subset of it) into
/// the app's `Documents/models/<runtime>/<repo-id>/` directory. Used by every
/// runtime adapter that does not have its own download mechanism.
public enum HFDownloader {
    /// hfRepoId namespaces with no Hub repo behind them: the side-loaded own exports. `own` is
    /// also a Hub user's name, so a download there could fetch someone else's files.
    static let sideLoadedNamespaces = ["litert-local/", "own/", "local/"]

    public static func snapshot(
        for model: ModelInfo,
        runtime: RuntimeKind,
        progress: @Sendable @escaping (Double) -> Void
    ) async throws -> URL {
        let target = modelDirectory(runtime: runtime, hfRepoId: model.hfRepoId)

        // Already downloaded?
        if FileManager.default.fileExists(atPath: target.path),
           let contents = try? FileManager.default.contentsOfDirectory(at: target, includingPropertiesForKeys: nil),
           !contents.isEmpty, holdsPrimaryFile(model, runtime: runtime, in: target) {
            progress(1)
            return target
        }

        #if YARDSTICK_MAC_RELEASE
        if ProcessInfo.processInfo.environment["BENCH_MODELS_DIR"] != nil {
            throw LLMRuntimeError.loadFailed("Missing staged model at \(target.path)")
        }
        #endif
        // A side-loaded id is never asked of the Hub: its missing file is reported here, with the
        // place it goes (as ExecuTorchRuntime does for own-export/), not as the Hub's HTTP error.
        if sideLoadedNamespaces.contains(where: { model.hfRepoId.hasPrefix($0) }) {
            throw LLMRuntimeError.loadFailed(
                "\(model.primaryFile) not found in \(target.path) (\(model.hfRepoId) is side-loaded, not on the Hub)")
        }

        try FileManager.default.createDirectory(at: target, withIntermediateDirectories: true)

        guard let repoID = HuggingFace.Repo.ID(rawValue: model.hfRepoId) else {
            throw LLMRuntimeError.downloadFailed("Invalid HF repo id: \(model.hfRepoId)")
        }

        do {
            let downloaded = try await HubClient.default.downloadSnapshot(
                of: repoID,
                revision: "main",
                matching: model.hfFilePatterns,
                progressHandler: { @MainActor p in
                    progress(p.fractionCompleted)
                }
            )
            // The HubClient downloads into its own cache. Mirror primary file(s) into target.
            // For runtimes that need a stable path, use the HubClient cache directly.
            return downloaded
        } catch {
            throw LLMRuntimeError.downloadFailed(error.localizedDescription)
        }
    }

    /// Several catalog entries can share one repo folder, one file each, so a folder that holds
    /// something does not yet hold this model's file.
    private static func holdsPrimaryFile(_ model: ModelInfo, runtime: RuntimeKind, in dir: URL) -> Bool {
        guard runtime == .mediaPipe || runtime == .llamaCpp, !model.primaryFile.isEmpty else { return true }
        return FileManager.default.fileExists(atPath: dir.appendingPathComponent(model.primaryFile).path)
    }

    /// The HF revision (commit hash) `hfRepoId` currently resolves to on this device,
    /// read from the hub cache's `refs/main` — the same file `stage` pins on a sideload.
    /// Best-effort: `nil` when the model did not come through a hub cache (sideloaded
    /// .litertlm / GGUF / CQ / .aimodelc bundles, whose identity is the file itself).
    public static func resolvedRevision(hfRepoId: String) -> String? {
        #if YARDSTICK_MAC_RELEASE
        // The gate stages exact files independently of the user's Hub refs.
        if ProcessInfo.processInfo.environment["BENCH_MODELS_DIR"] != nil { return nil }
        #endif
        let cacheName = "models--" + hfRepoId.replacingOccurrences(of: "/", with: "--")
        var bases = [
            FileManager.default.urls(for: .cachesDirectory, in: .userDomainMask).first?
                .appendingPathComponent("huggingface/hub", isDirectory: true),
            FileManager.default.urls(for: .documentDirectory, in: .userDomainMask).first?
                .appendingPathComponent("huggingface/hub", isDirectory: true),
        ]
        #if os(macOS)
        // The Mac CLI's hub cache (python-hf layout). `homeDirectoryForCurrentUser` does not
        // exist on iOS — unguarded, this line silently failed the whole iOS build on
        // 2026-07-30 and an r3 binary got installed while the sources said r4.
        bases.append(FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent(".cache/huggingface/hub", isDirectory: true))
        #endif
        for base in bases {
            guard let ref = base?.appendingPathComponent("\(cacheName)/refs/main") else { continue }
            if let rev = try? String(contentsOf: ref, encoding: .utf8) {
                let trimmed = rev.trimmingCharacters(in: .whitespacesAndNewlines)
                if !trimmed.isEmpty { return trimmed }
            }
        }
        return nil
    }

    public static func modelDirectory(runtime: RuntimeKind, hfRepoId: String) -> URL {
        #if YARDSTICK_MAC_RELEASE
        if let root = ProcessInfo.processInfo.environment["BENCH_MODELS_DIR"] {
            return URL(fileURLWithPath: root, isDirectory: true)
                .appendingPathComponent(runtime.rawValue, isDirectory: true)
                .appendingPathComponent(hfRepoId.replacingOccurrences(of: "/", with: "__"), isDirectory: true)
        }
        #endif
        let docs = FileManager.default.urls(for: .documentDirectory, in: .userDomainMask).first!
        return docs
            .appendingPathComponent("models", isDirectory: true)
            .appendingPathComponent(runtime.rawValue, isDirectory: true)
            .appendingPathComponent(hfRepoId.replacingOccurrences(of: "/", with: "__"), isDirectory: true)
    }
}

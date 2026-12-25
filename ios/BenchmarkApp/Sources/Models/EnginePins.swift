import Foundation

/// Engine build identity per arm, bundled into the app at build time.
///
/// `scripts/stamp_engine_pins.sh` (a pre-build phase on both targets) reads the OBSERVED
/// vendored state — git describe of each Vendored/ clone, the CLiteRTLM binaryTarget
/// zip + checksum from LiteRT-LM's Package.swift, the sidecar tag written next to
/// llama.xcframework at download — into `Vendored/engine-pins.json`, which the app
/// target ships as a bundle resource. `BenchmarkRunner` copies the pin for the arm
/// under test into every `BenchmarkResult` as `engineVersion` / `engineArtifact`
/// (schema v1), which is what lets release-regression tracking join rows by engine
/// build instead of prose READMEs.
///
/// A resource, NOT an Info.plist key: the first design mutated the processed plist
/// post-build, and that undeclared edit raced the build graph — on incremental builds
/// it landed after ProcessInfoPlistFile (key dropped) or after codesign (install
/// rejected, 0xe8008001). Both observed 2026-08-13.
///
/// The Mac yardstick CLI bundles no resources: point `BENCH_ENGINE_PINS_FILE` at
/// `ios/BenchmarkApp/Vendored/engine-pins.json` (written by the same script).
/// Missing pin ⇒ `nil` ⇒ the row honestly records nothing — never a guessed default.
public enum EnginePins {
    public static func version(for kind: RuntimeKind) -> String? {
        pins[kind.rawValue]?["version"]
    }

    public static func artifact(for kind: RuntimeKind) -> String? {
        // One pins file feeds both platforms, but LiteRT-LM's package links a different
        // binaryTarget per platform (CLiteRTLM on iOS, CLiteRTLM_mac on macOS) — the row
        // must name the zip THIS binary linked, not the first one in Package.swift.
        #if os(macOS)
        if let mac = pins[kind.rawValue]?["artifact_mac"] { return mac }
        #endif
        return pins[kind.rawValue]?["artifact"]
    }

    /// LiteRT-LM keeps a program cache and a weight cache per model file in this folder and reads them on the next load. Their
    /// names hold the file, its time and its size, not the engine's version, and an app installed over another one finds
    /// the files the other one left. So on the iPhone the folder is named after the engine's version and the app's number:
    /// no app reads what another version wrote. The Mac program and an app without a number keep the temporary folder.
    public static let liteRTCaches: String = {
        let shared = NSTemporaryDirectory()
        guard let number = AppBuild.number else { return shared }
        let engine = (version(for: .mediaPipe) ?? "unknown").map {
            $0.isLetter || $0.isNumber || ".-_".contains($0) ? $0 : "_"
        }
        let folder = (shared as NSString).appendingPathComponent("litert-\(String(engine))-\(number)")
        try? FileManager.default.createDirectory(atPath: folder, withIntermediateDirectories: true)
        return folder
    }()

    private static let pins: [String: [String: String]] = {
        var path = Bundle.main.path(forResource: "engine-pins", ofType: "json")
        if path == nil {
            path = ProcessInfo.processInfo.environment["BENCH_ENGINE_PINS_FILE"]
        }
        if let path,
           let data = FileManager.default.contents(atPath: path),
           let obj = (try? JSONSerialization.jsonObject(with: data)) as? [String: [String: String]] {
            return obj
        }
        return [:]
    }()
}

/// The number of this app, `CFBundleVersion` as `scripts/build_ios_apps.py` sets it: the day and a count, 20261224.1. A
/// build without one has the project's default, 1, which says nothing about the app.
public enum AppBuild {
    public static let number: String? = {
        #if os(iOS)
        let said = Bundle.main.object(forInfoDictionaryKey: "CFBundleVersion") as? String
        return said == "1" ? nil : said
        #else
        return nil
        #endif
    }()
}

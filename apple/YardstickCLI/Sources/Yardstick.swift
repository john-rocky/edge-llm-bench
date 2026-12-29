// Yardstick — Apple Silicon AI benchmark CLI (Mac).
//
// Usage:
//   yardstick run --task short-chat \
//                 --runtime mlx-swift \
//                 --model mlx-community/gemma-4-e2b-it-4bit \
//                 [--output results/raw/<auto>.jsonl]
//
// One run produces one `BenchmarkResult`. Multiple invocations append to the
// output file as JSONL. Aggregation lives outside the CLI (`results/` +
// scripts), so this binary stays tiny.

import Foundation

// The CLI is built two ways:
//
//   1. `swift build` from the repo root — `main.swift` is in the
//      `YardstickCLI` SPM target, and the bench types live in the
//      sibling `YardstickKit` library target.
//   2. `xcodebuild -scheme yardstick` — `main.swift` is compiled
//      together with `Sources/{Benchmark,Models,Runtimes}/...` into a
//      single `yardstick` Mac tool target. In that build there is no
//      separate `YardstickKit` module.
//
// The conditional import keeps both paths happy.
#if canImport(YardstickKit)
    import YardstickKit
#endif

@main
struct YardstickApp {
    static func main() async {
        do {
            try await runMain()
            // The records are written. exit() runs the engines' static destructors, and llama.cpp b12110 and later
            // aborts in ggml_metal_device_free while a model is still loaded: exit 134 on a good run.
            fflush(nil)
            _exit(0)
        } catch {
            FileHandle.standardError.write(Data("error: \(error)\n".utf8))
            exit(1)
        }
    }

    static func runMain() async throws {
        let argv = Array(CommandLine.arguments.dropFirst())
        guard let subcommand = argv.first else {
            printUsage()
            exit(2)
        }

        switch subcommand {
        case "run":
            try await runCommand(Array(argv.dropFirst()))
        case "list":
            if argv.dropFirst().contains("--json") {
                listCatalogJSON()
            } else {
                listCatalog()
            }
        case "version":
            // The only reliable probe of build flavor: the SPM build compiles out
            // four runtimes (YARDSTICK_SPM) but `list` prints all of them statically.
            // Runners hard-fail on spm-lite (scripts/bench_matrix_mac.sh).
            print("yardstick flavor=\(buildFlavor) harness=\(BenchmarkRunner.harnessStamp)")
        case "debug-render":
            // Diagnostic: show EXACTLY what the engine renders for a short
            // scripted conversation — preface, per-message render, and the
            // conversation's own KV token count after each turn. Exists to
            // answer "what does an assistant history turn look like after
            // channel filtering" without instrumenting the engine.
            try await debugRender(Array(argv.dropFirst()))
        case "--help", "-h", "help":
            printUsage()
        default:
            FileHandle.standardError.write(Data("unknown command: \(subcommand)\n".utf8))
            printUsage()
            exit(2)
        }
    }

    // MARK: - `yardstick run`

    static func runCommand(_ argv: [String]) async throws {
        var taskID = "short-chat"
        var runtimeID = "mlx-swift"
        var modelID: String? = nil
        var outputPath: String? = nil
        var coldRun = true
        var runs = 1
        // The protocol has a context length as an independent axis (2048 for Gemma-4).
        // Until 2026-07-28 this CLI had no way to express it, so every Mac cell ran at whatever
        // `prepareContext` derived from the prompt — which is deviation #2 of
        // methodology/protocol-gemma4.md, fixed on iOS months earlier and still open
        // here. A Mac number captured without this flag is not comparable with an iPhone one.
        var contextTokens: Int? = nil
        var nativeBenchmark: (prefill: Int, decode: Int)? = nil
        var coreAINativeBenchmark: (prefill: Int, decode: Int)? = nil
        var mlxNativeBenchmark: (prefill: Int, decode: Int)? = nil
        var llamaNativeBenchmark: (prefill: Int, decode: Int)? = nil
        var mlxDrafter: MLXRuntime.Drafter?
        var mlxDrafterModel: String?
        // LiteRT-LM compute backend (arm identity). Default gpu = every Apple row so far;
        // `cpu` runs the XNNPACK path and stamps `runtime: litert-lm-cpu` (2026-09-18, the
        // dashboard's long-context column: does decode track the allocated KV on each arm).
        var litertBackend: MediaPipeRuntime.ComputeBackend = .gpu

        var i = 0
        while i < argv.count {
            let arg = argv[i]
            switch arg {
            case "--task":
                taskID = argv.value(after: &i)
            case "--runtime":
                runtimeID = argv.value(after: &i)
            case "--model", "--model-id":
                // `--model-id` is the spelling the iOS driver uses; accepting both keeps one
                // protocol expressible by one set of flags on both devices.
                modelID = argv.value(after: &i)
            case "--context-tokens":
                let raw = argv.value(after: &i)
                guard let n = Int(raw), n > 0 else {
                    FileHandle.standardError.write(Data("bad --context-tokens '\(raw)'\n".utf8))
                    exit(2)
                }
                contextTokens = n
            case "--litert-native-benchmark":
                // `<prefill>x<decode>`, e.g. 1024x256 — LiteRT-LM's own force-prefill entry
                // point, the method behind the HF model card numbers. No other runtime has it.
                let raw = argv.value(after: &i)
                let parts = raw.lowercased().split(separator: "x")
                guard parts.count == 2, let p = Int(parts[0]), let d = Int(parts[1]),
                      p > 0, d > 0 else {
                    FileHandle.standardError.write(Data(
                        "bad --litert-native-benchmark '\(raw)' — expected <prefill>x<decode>, e.g. 1024x256\n".utf8))
                    exit(2)
                }
                nativeBenchmark = (p, d)
            case "--coreai-native-benchmark":
                // `<prefill>x<decode>`, e.g. 1024x256 — Apple's llm-benchmark measurement
                // (BenchmarkMain.swift) on the Core AI stock path; `--runs` = timed trials.
                let raw = argv.value(after: &i)
                let parts = raw.lowercased().split(separator: "x")
                guard parts.count == 2, let p = Int(parts[0]), let d = Int(parts[1]),
                      p > 0, d > 0 else {
                    FileHandle.standardError.write(Data(
                        "bad --coreai-native-benchmark '\(raw)' — expected <prefill>x<decode>, e.g. 1024x256\n".utf8))
                    exit(2)
                }
                coreAINativeBenchmark = (p, d)
            case "--mlx-native-benchmark":
                // `<prefill>x<decode>`, e.g. 1024x256 — MLXRuntime.nativeBenchmark: token ids into one
                // TokenIterator prefill, decode to maxTokens (mlx-lm's benchmark on the Swift engine).
                let raw = argv.value(after: &i)
                let parts = raw.lowercased().split(separator: "x")
                guard parts.count == 2, let p = Int(parts[0]), let d = Int(parts[1]),
                      p > 0, d > 0 else {
                    FileHandle.standardError.write(Data(
                        "bad --mlx-native-benchmark '\(raw)' — expected <prefill>x<decode>, e.g. 1024x256\n".utf8))
                    exit(2)
                }
                mlxNativeBenchmark = (p, d)
            case "--mlx-native-step":
                // Another prompt step for --mlx-native-benchmark: the package's own, or a number of tokens.
                let raw = argv.value(after: &i)
                guard let step = MLXNativeStep(raw) else {
                    FileHandle.standardError.write(Data(
                        "bad --mlx-native-step '\(raw)' — expected package or 1 to 1023\n".utf8))
                    exit(2)
                }
                MLXRuntime.nativeStep = step
            case "--llama-native-benchmark":
                let raw = argv.value(after: &i)
                let parts = raw.lowercased().split(separator: "x")
                guard parts.count == 2, let p = Int(parts[0]), let d = Int(parts[1]),
                      p > 0, d > 0 else {
                    FileHandle.standardError.write(Data(
                        "bad --llama-native-benchmark '\(raw)' — expected <prefill>x<decode>, e.g. 1024x256\n".utf8))
                    exit(2)
                }
                llamaNativeBenchmark = (p, d)
            case "--llama-backend":
                let raw = argv.value(after: &i).lowercased()
                #if !YARDSTICK_SPM
                guard let b = LlamaCppRuntime.ComputeBackend(rawValue: raw) else {
                    FileHandle.standardError.write(Data(
                        "bad --llama-backend '\(raw)' — expected cpu|gpu\n".utf8))
                    exit(2)
                }
                LlamaCppRuntime.launchBackend = b
                #else
                FileHandle.standardError.write(Data(
                    "--llama-backend unavailable in YARDSTICK_SPM build ('\(raw)')\n".utf8))
                exit(2)
                #endif
            case "--llama-swa-full":
                let raw = argv.value(after: &i).lowercased()
                #if !YARDSTICK_SPM
                guard raw == "on" || raw == "off" else {
                    FileHandle.standardError.write(Data(
                        "bad --llama-swa-full '\(raw)' — expected on|off\n".utf8))
                    exit(2)
                }
                LlamaCppRuntime.swaFull = raw == "on"
                #else
                FileHandle.standardError.write(Data(
                    "--llama-swa-full unavailable in YARDSTICK_SPM build ('\(raw)')\n".utf8))
                exit(2)
                #endif
            case "--litert-backend":
                let raw = argv.value(after: &i).lowercased()
                guard let b = MediaPipeRuntime.ComputeBackend(rawValue: raw) else {
                    FileHandle.standardError.write(Data(
                        "bad --litert-backend '\(raw)' — expected cpu|gpu\n".utf8))
                    exit(2)
                }
                litertBackend = b
            case "--litert-ynnpack":
                // `on|off`: LiteRT-LM's CPU kernels, YNNPACK or XNNPACK (the iOS app's flag of
                // the same name). Only a build with the LITERTLM_YNNPACK condition, linked to a
                // LiteRT-LM built with YNNPACK (--define=litert_enable_ynnpack=true), takes it.
                let raw = argv.value(after: &i).lowercased()
                guard raw == "on" || raw == "off" else {
                    FileHandle.standardError.write(Data(
                        "bad --litert-ynnpack '\(raw)' — expected on|off\n".utf8))
                    exit(2)
                }
                #if LITERTLM_YNNPACK
                MediaPipeRuntime.enableYnnpack = (raw == "on")
                #else
                FileHandle.standardError.write(Data(
                    "--litert-ynnpack: this yardstick's LiteRT-LM has no YNNPACK switch (build with YS_SWIFT_CONDITIONS=LITERTLM_YNNPACK)\n".utf8))
                exit(2)
                #endif
            case "--litert-output-cap":
                let raw = argv.value(after: &i).lowercased()
                guard raw == "engine" || raw == "drain" else {
                    FileHandle.standardError.write(Data(
                        "bad --litert-output-cap '\(raw)' — expected engine|drain\n".utf8))
                    exit(2)
                }
                MediaPipeRuntime.engineOutputCap = (raw == "engine")
            case "--native-prompt":
                let raw = argv.value(after: &i)
                guard let prompt = MediaPipeRuntime.NativePrompt(rawValue: raw) else {
                    FileHandle.standardError.write(Data("bad --native-prompt '\(raw)' — expected text|fill\n".utf8))
                    exit(2)
                }
                MediaPipeRuntime.nativePrompt = prompt
            case "--litert-native-engine":
                let raw = argv.value(after: &i).lowercased()
                guard let way = MediaPipeRuntime.NativeEngine(rawValue: raw) else {
                    FileHandle.standardError.write(Data(
                        "bad --litert-native-engine '\(raw)' — expected one|new\n".utf8))
                    exit(2)
                }
                MediaPipeRuntime.nativeEngine = way
            case "--litert-sampler":
                let raw = argv.value(after: &i).lowercased()
                guard let pick = MediaPipeRuntime.SamplerPick(rawValue: raw) else {
                    FileHandle.standardError.write(Data(
                        "bad --litert-sampler '\(raw)' — expected file|top1\n".utf8))
                    exit(2)
                }
                MediaPipeRuntime.samplerPick = pick
            case "--litert-drafter":
                // The same text task with or without the helper model in the file that guesses the next tokens; both
                // take the most likely token each time, so nothing else differs between the two.
                let raw = argv.value(after: &i).lowercased()
                guard let half = MediaPipeRuntime.Drafter(rawValue: raw) else {
                    FileHandle.standardError.write(Data(
                        "bad --litert-drafter '\(raw)' — expected on|off|adaptive\n".utf8))
                    exit(2)
                }
                MediaPipeRuntime.drafter = half
            case "--mlx-drafter":
                let raw = argv.value(after: &i)
                guard let half = MLXRuntime.Drafter(rawValue: raw) else {
                    FileHandle.standardError.write(Data("bad --mlx-drafter '\(raw)' (expected on|off)\n".utf8))
                    exit(2)
                }
                mlxDrafter = half
            case "--mlx-drafter-model":
                let raw = argv.value(after: &i)
                guard raw.range(of: #"^[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9][A-Za-z0-9._-]*$"#,
                                options: .regularExpression) != nil else {
                    FileHandle.standardError.write(Data("--mlx-drafter-model expects OWNER/NAME\n".utf8))
                    exit(2)
                }
                mlxDrafterModel = raw
            case "--output":
                outputPath = argv.value(after: &i)
            case "--warm":
                coldRun = false
                i += 1
            case "--runs":
                runs = max(1, Int(argv.value(after: &i)) ?? 1)
            default:
                FileHandle.standardError.write(Data("unknown flag: \(arg)\n".utf8))
                exit(2)
            }
        }

        // Gemma-4 PLE bundles on Core AI read COREAI_CHUNK_THRESHOLD at the engine's
        // first framework touch — the same early setenv BenchmarkApp.init does on the
        // phone (S=1 decode graphs; chunked prefill fatals in NDArrayDescriptor).
        // Gated to a legacy gemma4 PLE id (bundle folder `gemma4_*`) so it never leaks into
        // another cell — the stock Gemma 4 ids contain "gemma4" too and must not get it.
        // CoreAIRuntime is not in the SwiftPM build, which has no core-ai runtime at all.
        #if !YARDSTICK_SPM
        if (runtimeID == "core-ai" || runtimeID == "coreai"),
           CoreAIRuntime.needsEarlySingleStepPrefill(modelId: modelID ?? ""),
           getenv("COREAI_CHUNK_THRESHOLD") == nil {
            setenv("COREAI_CHUNK_THRESHOLD", "1", 1)
        }
        #endif

        let nativeFlagsSet = [
            nativeBenchmark != nil,
            coreAINativeBenchmark != nil,
            mlxNativeBenchmark != nil,
            llamaNativeBenchmark != nil,
        ].filter { $0 }.count
        if nativeFlagsSet > 1 {
            FileHandle.standardError.write(Data(
                "--litert-native-benchmark, --coreai-native-benchmark, --mlx-native-benchmark, and --llama-native-benchmark are mutually exclusive\n".utf8))
            exit(2)
        }
        if litertBackend != .gpu, !["litert-lm", "mediapipe"].contains(runtimeID) {
            FileHandle.standardError.write(Data(
                "--litert-backend applies to --runtime litert-lm only (got '\(runtimeID)')\n".utf8))
            exit(2)
        }
        if MediaPipeRuntime.drafter != nil {
            guard ["litert-lm", "mediapipe"].contains(runtimeID), nativeBenchmark == nil else {
                FileHandle.standardError.write(Data("--litert-drafter is for a text task of --runtime litert-lm\n".utf8))
                exit(2)
            }
            MediaPipeRuntime.samplerPick = .top1
        }
        if mlxDrafter != nil || mlxDrafterModel != nil {
            guard runtimeID == "mlx-swift", nativeFlagsSet == 0, mlxDrafter != nil, mlxDrafterModel != nil,
                  taskID.hasPrefix("short-chat") || taskID.hasPrefix("long-context-") else {
                FileHandle.standardError.write(Data("--mlx-drafter on|off and --mlx-drafter-model OWNER/NAME go together on MLX text tasks\n".utf8))
                exit(2)
            }
        }
        let runtime = try makeRuntime(id: runtimeID, litertBackend: litertBackend,
                                      mlxDrafter: mlxDrafter, mlxDrafterModel: mlxDrafterModel)
        let task = try makeTask(id: taskID)
        RunConditions.noThoughts = MediaPipeRuntime.drafter != nil || mlxDrafter != nil || task is TextKindTask
        let model = try resolveModel(idOrHF: modelID, runtime: runtime)

        // The vendor-benchmark row runs instead of the task, not alongside it: it forces a
        // prefill with no prompt, so there is no task to run.
        if let native = nativeBenchmark {
            try await runNativeBenchmark(runtime: runtime, runtimeID: runtimeID, model: model,
                                         spec: native, runs: runs, contextTokens: contextTokens,
                                         outputPath: outputPath)
            return
        }
        if let native = coreAINativeBenchmark {
            try await runCoreAINativeBenchmark(runtime: runtime, runtimeID: runtimeID, model: model,
                                               spec: native, trials: runs, contextTokens: contextTokens,
                                               outputPath: outputPath)
            return
        }
        if let native = mlxNativeBenchmark {
            try await runMLXNativeBenchmark(runtime: runtime, runtimeID: runtimeID, model: model,
                                            spec: native, runs: runs, contextTokens: contextTokens,
                                            outputPath: outputPath)
            return
        }
        if let native = llamaNativeBenchmark {
            try await runLlamaNativeBenchmark(runtime: runtime, runtimeID: runtimeID, model: model,
                                              spec: native, runs: runs, contextTokens: contextTokens,
                                              outputPath: outputPath)
            return
        }

        // Endurance sessions run INSTEAD of the generic per-run loop: one
        // 30-minute-class multi-turn session per invocation, per-turn series to
        // a sidecar, one schema-v1 session record to the JSONL.
        if var enduranceTask = task as? EnduranceChatTask {
            // Diagnostic-only cap override (see EnduranceChatTask.init) — loud,
            // because a non-256 row is off-protocol by definition.
            if let raw = ProcessInfo.processInfo.environment["ENDURANCE_TURN_CAP"],
               let cap = Int(raw), cap > 0, cap != enduranceTask.parameters.maxTokens {
                FileHandle.standardError.write(Data(
                    "yardstick: WARNING ENDURANCE_TURN_CAP=\(cap) — DIAGNOSTIC run, off the standing protocol (cap 256); do not pool with campaign rows\n".utf8))
                enduranceTask = EnduranceChatTask(minutes: enduranceTask.minutes, turnCap: cap)
            }
            try await runEndurance(
                runtime: runtime, runtimeID: runtimeID, model: model,
                task: enduranceTask, contextTokens: contextTokens,
                runs: runs, outputPath: outputPath)
            return
        }

        let runner = BenchmarkRunner()
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.prettyPrinted, .sortedKeys]
        encoder.dateEncodingStrategy = .iso8601

        // `--runs N` mirrors the iOS app's fairness-rules §2 warm protocol: one
        // process, the model stays loaded across runs — run 1 is cold (fresh
        // process, weights on disk), runs 2..N are warm; report the median of
        // runs 2..N as warm. Each run gets its own JSONL record (coldRun flags
        // the split), identical to what the iPhone campaign driver imports.
        for runIndex in 1...runs {
            let config = BenchmarkRunner.Configuration(
                runtime: runtime,
                model: model,
                task: task,
                coldRun: runs > 1 ? (runIndex == 1) : coldRun,
                contextTokens: contextTokens,
                passesBefore: runIndex - 1
            )

            FileHandle.standardError.write(Data(
                "yardstick: run \(runIndex)/\(runs) task=\(taskID) runtime=\(runtimeID) model=\(model.id)\n".utf8
            ))

            let result = try await runner.run(config)
            let json = try encoder.encode(result)

            // Always print the result to stdout.
            FileHandle.standardOutput.write(json)
            FileHandle.standardOutput.write(Data("\n".utf8))

            // Optionally append to a JSONL file.
            if let outputPath {
                try appendJSONL(result: result, path: outputPath)
                FileHandle.standardError.write(Data("yardstick: appended to \(outputPath)\n".utf8))
            }

            // Friendly one-line summary on stderr.
            let m = result.metrics
            FileHandle.standardError.write(Data(
                "yardstick: run=\(runIndex) cold=\(runIndex == 1 && (runs > 1 || coldRun) ? 1 : 0) TTFT=\(m.firstTokenLatencyMS)ms decode=\(String(format: "%.2f", m.decodeTokensPerSecond))tok/s peakMB=\(Int(m.memoryPeakDuringDecodeMB))\n".utf8
            ))
        }
    }

    /// `yardstick debug-render` — see `MediaPipeRuntime.debugRenderTranscript`.
    /// LiteRT-only, diagnostic-only; prints one greppable line per probe.
    static func debugRender(_ argv: [String]) async throws {
        var modelID: String? = nil
        var contextTokens = 4096
        var turns = 3
        var cap = 256
        var i = 0
        while i < argv.count {
            switch argv[i] {
            case "--model", "--model-id": modelID = argv.value(after: &i)
            case "--context-tokens": contextTokens = Int(argv.value(after: &i)) ?? contextTokens
            case "--turns": turns = Int(argv.value(after: &i)) ?? turns
            case "--max-output-tokens": cap = Int(argv.value(after: &i)) ?? cap
            default:
                FileHandle.standardError.write(Data("unknown flag: \(argv[i])\n".utf8))
                exit(2)
            }
        }
        let runtime = MediaPipeRuntime()
        let model = try resolveModel(idOrHF: modelID, runtime: runtime)
        await runtime.prepareContext(maxContextTokens: contextTokens)
        try await runtime.loadModel(model) { _ in }
        let prompts = Array(EnduranceChatTask.turnPrompts.prefix(max(1, turns)))
        for line in try await runtime.debugRenderTranscript(
            prompts: prompts, maxOutputTokens: cap
        ) {
            print(line)
        }
    }

    /// One endurance session (`methodology/endurance.md`): the multi-turn loop
    /// lives on `MediaPipeRuntime.enduranceChat`, the sampling/assembly in
    /// `EnduranceSession`. Per-turn records stream to `<output>.turns.ndjson`
    /// AS THEY COMPLETE (a crash leaves the series on disk); the session record
    /// appends to the JSONL like any other run. Exit 1 when the session did not
    /// complete — the record still stands (failed-runs-stay).
    static func runEndurance(
        runtime: any LLMRuntime, runtimeID: String, model: ModelInfo,
        task: EnduranceChatTask, contextTokens: Int?, runs: Int,
        outputPath: String?
    ) async throws {
        #if canImport(LiteRTLM)
        guard let litert = runtime as? MediaPipeRuntime else {
            throw CLIError.invalidArgument(
                "endurance-chat requires --runtime litert-lm (got '\(runtimeID)') — the loop needs a persistent conversation + per-turn engine counters")
        }
        if runs > 1 {
            FileHandle.standardError.write(Data(
                "yardstick: WARNING --runs \(runs) ignored for endurance — one session per invocation; sessions are never pooled\n".utf8))
        }

        let sidecarPath: String? = outputPath.map { p in
            p.hasSuffix(".jsonl")
                ? String(p.dropLast(".jsonl".count)) + ".turns.ndjson"
                : p + ".turns.ndjson"
        }
        let sidecar = try sidecarPath.map { try NDJSONWriter(path: $0) }
        let turnEncoder = JSONEncoder()
        turnEncoder.outputFormatting = [.sortedKeys]

        FileHandle.standardError.write(Data(
            "yardstick: endurance session task=\(task.id) model=\(model.id) context_tokens=\(contextTokens ?? EnduranceChatTask.defaultContextTokens) turn_cap=\(task.parameters.maxTokens)\n".utf8))

        let output = try await EnduranceSession.run(
            runtime: litert, model: model, task: task,
            contextTokens: contextTokens,
            turnsSidecarName: sidecarPath.map { URL(fileURLWithPath: $0).lastPathComponent }
        ) { record in
            if let data = try? turnEncoder.encode(record) {
                sidecar?.writeLine(data)
            }
            let decode = record.decodeTokensPerSecond.map { String(format: "%.1f", $0) } ?? "-"
            FileHandle.standardError.write(Data(
                "yardstick: turn=\(record.turn) t=\(Int(record.startedAtSeconds))s decode=\(decode)tok/s kv=\(record.kvTokensAfterTurn ?? -1) footprintMB=\(Int(record.footprintAfterTurnMB)) stop=\(record.stopReason)\(record.rollover ? " ROLLOVER" : "")\(record.degenerate ? " DEGENERATE" : "")\n".utf8))
        }
        sidecar?.close()

        let encoder = JSONEncoder()
        encoder.outputFormatting = [.prettyPrinted, .sortedKeys]
        encoder.dateEncodingStrategy = .iso8601
        let json = try encoder.encode(output.result)
        FileHandle.standardOutput.write(json)
        FileHandle.standardOutput.write(Data("\n".utf8))
        if let outputPath {
            try appendJSONL(result: output.result, path: outputPath)
            FileHandle.standardError.write(Data("yardstick: appended to \(outputPath)\n".utf8))
        }

        let e = output.result.endurance
        FileHandle.standardError.write(Data(
            "yardstick: endurance status=\(e?.status ?? "?") turns=\(e?.turnsCompleted ?? 0) rollovers=\(e?.conversationRollovers ?? 0) decode_median=\(String(format: "%.2f", output.result.metrics.decodeTokensPerSecond))tok/s decay=\(e?.decodeDecayPercent.map { String(format: "%.1f%%", $0) } ?? "n/a") mem_slope=\(e?.memorySlopeMBPerTurn.map { String(format: "%.2fMB/turn", $0) } ?? "n/a") degenerate_turns=\(e?.degenerateTurnCount ?? 0)\n".utf8))
        if let status = e?.status, status != "completed" {
            FileHandle.standardError.write(Data(
                "yardstick: endurance session did not complete (\(status)): \(e?.failureDetail ?? "?") — record kept\n".utf8))
            exit(1)
        }
        #else
        throw CLIError.invalidArgument(
            "endurance-chat unavailable: LiteRTLM is not linked into this build")
        #endif
    }

    /// LiteRT-LM's own `benchmark()` entry point — force-prefill `prefill` tokens with no
    /// prompt, then decode `decode`. This is the method behind the HF model card's numbers.
    ///
    /// `--context-tokens` is not optional in practice even though it is optional here: the
    /// vendor helper hardcodes `maxNumTokens` to `max(prefill, decode) + 32` — 1056 at
    /// 1024x256, not the 2048 the Gemma-4 protocol pins. Running without it produces a number
    /// that looks on-protocol and is not, so the omission is warned about rather than defaulted
    /// silently.
    ///
    /// `runs` passes run back to back in this process, one YARDSTICK_NATIVE_OK line each (stdout,
    /// and appended to `--output` as each ends), on one engine that is loaded once before them
    /// (`MediaPipeRuntime.loadNativeBenchmark`): run 1 is the first pass after the load, runs 2...N
    /// follow a whole pass. `--litert-native-engine new` calls `benchmark()` instead, which builds and
    /// releases its own engine on every call (the rows before 2026-12-23).
    private static func writeNativeOutput(
        outputPath: String?,
        rawLine: String,
        record: NativeBenchmarkRecord
    ) throws {
        guard let outputPath else { return }
        if outputPath.hasSuffix(".jsonl") {
            try appendJSONL(result: record, path: outputPath)
        } else {
            if !FileManager.default.fileExists(atPath: outputPath) {
                FileManager.default.createFile(atPath: outputPath, contents: nil)
            }
            let handle = try FileHandle(forWritingTo: URL(fileURLWithPath: outputPath))
            try handle.seekToEnd()
            try handle.write(contentsOf: Data((rawLine + "\n").utf8))
            try handle.close()
        }
        FileHandle.standardError.write(Data("yardstick: appended to \(outputPath)\n".utf8))
    }

    static func runNativeBenchmark(
        runtime: any LLMRuntime, runtimeID: String, model: ModelInfo,
        spec: (prefill: Int, decode: Int), runs: Int, contextTokens: Int?, outputPath: String?
    ) async throws {
        #if canImport(LiteRTLM)
        guard let litert = runtime as? MediaPipeRuntime else {
            throw CLIError.invalidArgument(
                "--litert-native-benchmark requires --runtime litert-lm (got '\(runtimeID)') — no other runtime has this entry point")
        }
        let ctx = contextTokens ?? (max(spec.prefill, spec.decode) + 32)
        if contextTokens == nil {
            FileHandle.standardError.write(Data(
                "yardstick: WARNING native benchmark context_tokens=\(ctx) (litert stock default; the Gemma-4 protocol is 2048 — pass --context-tokens)\n".utf8))
        }
        let runtimeLabel = await runtime.recordRuntimeLabel
        let taskName = "native-benchmark-\(spec.prefill)x\(spec.decode)"
        FileHandle.standardError.write(Data(
            "yardstick: native benchmark runtime=\(runtimeLabel) model=\(model.id) prefill=\(spec.prefill) decode=\(spec.decode) context_tokens=\(ctx) runs=\(runs)\n".utf8))
        let warmRuns = runs > 1 ? "runs 2...\(runs)" : "none (--runs 1)"
        let oneEngine = MediaPipeRuntime.nativeEngine == .one
        let harness = BenchmarkRunner.harnessStamp + MediaPipeRuntime.nativeHarnessSuffix
        FileHandle.standardError.write(Data(
            "yardstick: native benchmark cold=run 1 warm=\(warmRuns) (same process, no pause between them; \(oneEngine ? "one engine for all of them" : "benchmark() builds a new engine on every call")) sampler=\(MediaPipeRuntime.samplerPick.rawValue)\n".utf8))
        if oneEngine {
            let loadSampler = MemorySampler()
            await loadSampler.start()
            let loadStart = CFAbsoluteTimeGetCurrent()
            do {
                try await litert.loadNativeBenchmark(
                    model, prefillTokens: spec.prefill, decodeTokens: spec.decode, maxNumTokens: ctx)
            } catch {
                await loadSampler.stop()
                throw error
            }
            let loadSeconds = CFAbsoluteTimeGetCurrent() - loadStart
            await loadSampler.stop()
            print(String(format: "YARDSTICK_NOTE litert_native_load wall_s=%.3f peak_mb=%.0f",
                         loadSeconds, await loadSampler.peakMB))
        }

        var mismatch = false
        for run in 1...runs {
            let thermalInitial = ThermalMonitor.describe(ProcessInfo.processInfo.thermalState)
            let deviceAtStart = DeviceSnapshot.capture()
            let sampler = MemorySampler()
            await sampler.start()
            let loadAtStart = HostLoad.Moment.now()
            let callStart = CFAbsoluteTimeGetCurrent()
            do {
                let info = oneEngine
                    ? try await litert.nativeBenchmarkPass()
                    : try await litert.nativeBenchmark(
                        model, prefillTokens: spec.prefill, decodeTokens: spec.decode, maxNumTokens: ctx)
                let wallSeconds = CFAbsoluteTimeGetCurrent() - callStart
                let hostLoad = HostLoad(from: loadAtStart, to: .now())
                await sampler.stop()
                let thermalFinal = ThermalMonitor.describe(ProcessInfo.processInfo.thermalState)
                let peakMB = await sampler.peakMB
                let peakResidentMB = await sampler.peakResidentMB
                let medianMB = await sampler.medianMB
                let medianResidentMB = await sampler.medianResidentMB
                let samples = await sampler.sampleCount
                let accounting = await sampler.accounting
                let teardownFootprintMB = MemoryMonitor.footprintMB()

                if info.prefillTokenCount != spec.prefill || info.decodeTokenCount != spec.decode {
                    print("YARDSTICK_NATIVE_COUNT_MISMATCH runtime=\(runtimeLabel) run=\(run) prefill_tokens=\(info.prefillTokenCount) want=\(spec.prefill) decode_tokens=\(info.decodeTokenCount) want=\(spec.decode)")
                    mismatch = true
                    continue   // no record: its rate is not the one asked for
                }
                let passState = PassState.native(run: run, engineKept: oneEngine)
                let tokenPick = await litert.samplerWords
                // The engine repeats its load time in every pass; it belongs to the first pass after it.
                let initSeconds = oneEngine && run > 1 ? 0 : info.initTimeSeconds
                let line = String(
                    format: "YARDSTICK_NATIVE_OK runtime=%@ run=%d runs=%d cold=%d prefill_tokens=%d prefill_tok_s=%.2f decode_tokens=%d decode_tok_s=%.2f ttft_ms=%.1f init_s=%.2f context_tokens=%d peak_mb=%.0f median_mb=%.0f median_resident_mb=%.0f samples=%d teardown_footprint_mb=%.0f thermal_initial=%@ thermal_final=%@ wall_s=%.3f harness=%@",
                    runtimeLabel, run, runs, run == 1 ? 1 : 0,
                    info.prefillTokenCount, info.prefillTokensPerSecond,
                    info.decodeTokenCount, info.decodeTokensPerSecond,
                    info.timeToFirstTokenSeconds * 1000, initSeconds, ctx,
                    peakMB, medianMB, medianResidentMB, samples, teardownFootprintMB,
                    thermalInitial, thermalFinal, wallSeconds,
                    harness) + passState.consoleField + " sampler=\(tokenPick.replacingOccurrences(of: " ", with: "_"))"
                    + (info.firstStepAtMostSeconds.map { String(format: " first_step_at_most_ms=%.3f", $0 * 1000) } ?? "")
                print(line)
                fflush(stdout)
                let record = NativeBenchmarkRecord(
                    timestamp: Date(), device: deviceAtStart, runtime: runtimeLabel,
                    engineVersion: EnginePins.version(for: runtime.kind),
                    engineArtifact: EnginePins.artifact(for: runtime.kind),
                    model: model, modelRevision: HFDownloader.resolvedRevision(hfRepoId: model.hfRepoId),
                    task: taskName,
                    metrics: .init(
                        coldRun: run == 1,
                        promptTokenCount: info.prefillTokenCount,
                        generatedTokenCount: info.decodeTokenCount,
                        promptTokensPerSecond: info.prefillTokensPerSecond,
                        decodeTokensPerSecond: info.decodeTokensPerSecond,
                        firstTokenLatencyMS: info.timeToFirstTokenSeconds * 1000,
                        firstStepAtMostMS: info.firstStepAtMostSeconds.map { $0 * 1000 },
                        loadTimeSeconds: initSeconds,
                        memoryPeakDuringDecodeMB: peakMB,
                        memoryPeakResidentMB: peakResidentMB > 0 ? peakResidentMB : nil,
                        memoryMedianMB: medianMB > 0 ? medianMB : nil,
                        memoryMedianResidentMB: medianResidentMB > 0 ? medianResidentMB : nil,
                        memorySampleCount: samples,
                        memoryPostTeardownFootprintMB: teardownFootprintMB,
                        contextTokensConfigured: ctx,
                        wallSeconds: wallSeconds,
                        initialThermalState: thermalInitial,
                        finalThermalState: thermalFinal,
                        harnessStamp: harness,
                        memoryAccounting: accounting),
                    conditions: .init(
                        instrument: "litert-lm \(oneEngine ? "forced benchmark on one engine" : "native benchmark()") via yardstick",
                        run: run, runs: runs, passState: passState,
                        sampler: tokenPick,
                        nativePrompt: MediaPipeRuntime.nativePrompt == .text ? "text" : nil,
                        enginePackage: MediaPipeRuntime.nativePackageNote(engineArtifact: EnginePins.artifact(for: runtime.kind)),
                        hostLoad: hostLoad))
                try writeNativeOutput(outputPath: outputPath, rawLine: line, record: record)
            } catch {
                await sampler.stop()
                throw error
            }
        }
        if mismatch {
            throw CLIError.invalidArgument("--litert-native-benchmark: a call's counts were not \(spec.prefill)x\(spec.decode)")
        }
        #else
        throw CLIError.invalidArgument(
            "--litert-native-benchmark unavailable: LiteRTLM is not linked into this build")
        #endif
    }

    static func runMLXNativeBenchmark(
        runtime: any LLMRuntime, runtimeID: String, model: ModelInfo,
        spec: (prefill: Int, decode: Int), runs: Int, contextTokens: Int?, outputPath: String?
    ) async throws {
        guard let mlx = runtime as? MLXRuntime else {
            throw CLIError.invalidArgument(
                "--mlx-native-benchmark requires --runtime mlx-swift (got '\(runtimeID)')")
        }
        let ctx = contextTokens ?? (max(spec.prefill, spec.decode) + 32)
        if let contextTokens {
            FileHandle.standardError.write(Data(
                "yardstick: NOTE --mlx-native-benchmark recording context_tokens=\(contextTokens) (MLX KV cache grows dynamically)\n".utf8))
        }
        let harness = BenchmarkRunner.harnessStamp + MLXRuntime.nativeHarnessSuffix
        let loadStart = CFAbsoluteTimeGetCurrent()
        try await mlx.loadModel(model) { _ in }
        let initSeconds = CFAbsoluteTimeGetCurrent() - loadStart
        let runtimeLabel = await runtime.recordRuntimeLabel
        let taskName = "native-benchmark-\(spec.prefill)x\(spec.decode)"
        FileHandle.standardError.write(Data(
            "yardstick: native benchmark runtime=\(runtimeLabel) model=\(model.id) prefill=\(spec.prefill) decode=\(spec.decode) runs=\(runs) init_s=\(String(format: "%.2f", initSeconds))\n".utf8))
        var mismatch = false
        for run in 1...runs {
            let thermalInitial = ThermalMonitor.describe(ProcessInfo.processInfo.thermalState)
            let deviceAtStart = DeviceSnapshot.capture()
            let sampler = MemorySampler()
            await sampler.start()
            let loadAtStart = HostLoad.Moment.now()
            let callStart = CFAbsoluteTimeGetCurrent()
            let r: MLXRuntime.NativeBenchmarkResult
            do {
                r = try await mlx.nativeBenchmark(prefillTokens: spec.prefill, decodeTokens: spec.decode)
            } catch {
                await sampler.stop()
                throw error
            }
            let wallSeconds = CFAbsoluteTimeGetCurrent() - callStart
            let hostLoad = HostLoad(from: loadAtStart, to: .now())
            await sampler.stop()
            let thermalFinal = ThermalMonitor.describe(ProcessInfo.processInfo.thermalState)
            let peakMB = await sampler.peakMB
            let peakResidentMB = await sampler.peakResidentMB
            let medianMB = await sampler.medianMB
            let medianResidentMB = await sampler.medianResidentMB
            let samples = await sampler.sampleCount
            let accounting = await sampler.accounting
            let teardownFootprintMB = MemoryMonitor.footprintMB()
            let head = r.firstTokenIds.map(String.init).joined(separator: ",")
            if r.prefillTokenCount != spec.prefill || r.decodeTokenCount != spec.decode {
                print("YARDSTICK_NATIVE_COUNT_MISMATCH runtime=mlx-swift run=\(run) prefill_tokens=\(r.prefillTokenCount) want=\(spec.prefill) decode_tokens=\(r.decodeTokenCount) want=\(spec.decode)")
                mismatch = true
                continue
            }
            let passState = PassState.native(run: run, engineKept: true)
            let line = String(
                format: "YARDSTICK_NATIVE_OK runtime=mlx-swift run=%d runs=%d cold=%d prefill_tokens=%d prefill_tok_s=%.2f decode_tokens=%d decode_tok_s=%.2f ttft_ms=%.1f init_s=%.2f prefill_s=%.4f decode_s=%.4f prefill_step=%d prefill_chunks=%d mlx_model_class=%@ mlx_prefill_split=%@ vocab=%d seed=%llu ids_head=%@ kv_cache=dynamic thermal_initial=%@ thermal_final=%@ wall_s=%.3f harness=%@",
                run, runs, run == 1 ? 1 : 0,
                r.prefillTokenCount, r.prefillTokensPerSecond,
                r.decodeTokenCount, r.decodeTokensPerSecond,
                r.prefillSeconds * 1000, initSeconds, r.prefillSeconds, r.decodeSeconds,
                r.prefillStepSize, r.prefillChunks.count, r.modelClass, r.prefillSplit, r.vocabSize, r.seed, head,
                thermalInitial, thermalFinal, wallSeconds, harness) + passState.consoleField
            print(line)
            fflush(stdout)
            let record = NativeBenchmarkRecord(
                timestamp: Date(), device: deviceAtStart, runtime: runtimeLabel,
                engineVersion: EnginePins.version(for: runtime.kind),
                engineArtifact: EnginePins.artifact(for: runtime.kind),
                model: model, modelRevision: HFDownloader.resolvedRevision(hfRepoId: model.hfRepoId),
                task: taskName,
                metrics: .init(
                    coldRun: run == 1,
                    promptTokenCount: r.prefillTokenCount,
                    generatedTokenCount: r.decodeTokenCount,
                    promptTokensPerSecond: r.prefillTokensPerSecond,
                    decodeTokensPerSecond: r.decodeTokensPerSecond,
                    firstTokenLatencyMS: r.prefillSeconds * 1000,
                    loadTimeSeconds: run == 1 ? initSeconds : 0,
                    memoryPeakDuringDecodeMB: peakMB,
                    memoryPeakResidentMB: peakResidentMB > 0 ? peakResidentMB : nil,
                    memoryMedianMB: medianMB > 0 ? medianMB : nil,
                    memoryMedianResidentMB: medianResidentMB > 0 ? medianResidentMB : nil,
                    memorySampleCount: samples,
                    memoryPostTeardownFootprintMB: teardownFootprintMB,
                    contextTokensConfigured: ctx,
                    wallSeconds: wallSeconds,
                    initialThermalState: thermalInitial,
                    finalThermalState: thermalFinal,
                    harnessStamp: harness,
                    memoryAccounting: accounting),
                conditions: .init(
                    instrument: "mlx-swift MLXRuntime.nativeBenchmark via yardstick",
                    run: run, runs: runs, passState: passState,
                    mlxModelClass: r.modelClass, mlxPrefillSplit: r.prefillSplit,
                    mlxWiredLimitBytes: r.wiredLimitBytes, hostLoad: hostLoad))
            try writeNativeOutput(outputPath: outputPath, rawLine: line, record: record)
        }
        if mismatch {
            throw CLIError.invalidArgument("--mlx-native-benchmark: a call's counts were not \(spec.prefill)x\(spec.decode)")
        }
    }

    static func runLlamaNativeBenchmark(
        runtime: any LLMRuntime, runtimeID: String, model: ModelInfo,
        spec: (prefill: Int, decode: Int), runs: Int, contextTokens: Int?, outputPath: String?
    ) async throws {
        #if !YARDSTICK_SPM
        guard let llama = runtime as? LlamaCppRuntime else {
            throw CLIError.invalidArgument(
                "--llama-native-benchmark requires --runtime llama.cpp (got '\(runtimeID)')")
        }
        let ctx = contextTokens ?? max(2048, spec.prefill + spec.decode)
        await llama.prepareContext(maxContextTokens: ctx)
        let loadStart = CFAbsoluteTimeGetCurrent()
        try await llama.loadModel(model) { _ in }
        let initSeconds = CFAbsoluteTimeGetCurrent() - loadStart
        let harness = BenchmarkRunner.harnessStamp + (await llama.harnessSuffix)    // known once the model is read
        let contextTokensAllocated = await llama.recordConditions?.contextTokensAllocated
        let runtimeLabel = await runtime.recordRuntimeLabel
        let taskName = "native-benchmark-\(spec.prefill)x\(spec.decode)"
        FileHandle.standardError.write(Data(
            "yardstick: native benchmark runtime=\(runtimeLabel) model=\(model.id) prefill=\(spec.prefill) decode=\(spec.decode) context_tokens=\(ctx) runs=\(runs) init_s=\(String(format: "%.2f", initSeconds))\n".utf8))
        var mismatch = false
        for run in 1...runs {
            let thermalInitial = ThermalMonitor.describe(ProcessInfo.processInfo.thermalState)
            let deviceAtStart = DeviceSnapshot.capture()
            let sampler = MemorySampler()
            await sampler.start()
            let loadAtStart = HostLoad.Moment.now()
            let callStart = CFAbsoluteTimeGetCurrent()
            let r: LlamaCppRuntime.NativeBenchmarkResult
            do {
                r = try await llama.nativeBenchmark(prefillTokens: spec.prefill, decodeTokens: spec.decode)
            } catch {
                await sampler.stop()
                throw error
            }
            let wallSeconds = CFAbsoluteTimeGetCurrent() - callStart
            let hostLoad = HostLoad(from: loadAtStart, to: .now())
            await sampler.stop()
            let thermalFinal = ThermalMonitor.describe(ProcessInfo.processInfo.thermalState)
            let peakMB = await sampler.peakMB
            let peakResidentMB = await sampler.peakResidentMB
            let medianMB = await sampler.medianMB
            let medianResidentMB = await sampler.medianResidentMB
            let samples = await sampler.sampleCount
            let accounting = await sampler.accounting
            let teardownFootprintMB = MemoryMonitor.footprintMB()
            let head = r.firstTokenIds.map(String.init).joined(separator: ",")
            if r.prefillTokenCount != spec.prefill || r.decodeTokenCount != spec.decode {
                print("YARDSTICK_NATIVE_COUNT_MISMATCH runtime=\(runtimeLabel) run=\(run) prefill_tokens=\(r.prefillTokenCount) want=\(spec.prefill) decode_tokens=\(r.decodeTokenCount) want=\(spec.decode)")
                mismatch = true
                continue
            }
            let passState = PassState.native(run: run, engineKept: true)
            let line = String(
                format: "YARDSTICK_NATIVE_OK runtime=%@ run=%d runs=%d cold=%d prefill_tokens=%d prefill_tok_s=%.2f decode_tokens=%d decode_tok_s=%.2f ttft_ms=%.1f init_s=%.2f prefill_s=%.4f decode_s=%.4f vocab=%d seed=%llu ids_head=%@ context_tokens=%d thermal_initial=%@ thermal_final=%@ wall_s=%.3f harness=%@",
                runtimeLabel, run, runs, run == 1 ? 1 : 0,
                r.prefillTokenCount, r.prefillTokensPerSecond,
                r.decodeTokenCount, r.decodeTokensPerSecond,
                r.prefillSeconds * 1000, initSeconds, r.prefillSeconds, r.decodeSeconds,
                r.vocabSize, r.seed, head, ctx,
                thermalInitial, thermalFinal, wallSeconds, harness)
                + (contextTokensAllocated.map { " context_tokens_allocated=\($0)" } ?? "") + passState.consoleField
            print(line)
            fflush(stdout)
            let record = NativeBenchmarkRecord(
                timestamp: Date(), device: deviceAtStart, runtime: runtimeLabel,
                engineVersion: EnginePins.version(for: runtime.kind),
                engineArtifact: EnginePins.artifact(for: runtime.kind),
                model: model, modelRevision: HFDownloader.resolvedRevision(hfRepoId: model.hfRepoId),
                task: taskName,
                metrics: .init(
                    coldRun: run == 1,
                    promptTokenCount: r.prefillTokenCount,
                    generatedTokenCount: r.decodeTokenCount,
                    promptTokensPerSecond: r.prefillTokensPerSecond,
                    decodeTokensPerSecond: r.decodeTokensPerSecond,
                    firstTokenLatencyMS: r.prefillSeconds * 1000,
                    loadTimeSeconds: run == 1 ? initSeconds : 0,
                    memoryPeakDuringDecodeMB: peakMB,
                    memoryPeakResidentMB: peakResidentMB > 0 ? peakResidentMB : nil,
                    memoryMedianMB: medianMB > 0 ? medianMB : nil,
                    memoryMedianResidentMB: medianResidentMB > 0 ? medianResidentMB : nil,
                    memorySampleCount: samples,
                    memoryPostTeardownFootprintMB: teardownFootprintMB,
                    contextTokensConfigured: ctx,
                    wallSeconds: wallSeconds,
                    initialThermalState: thermalInitial,
                    finalThermalState: thermalFinal,
                    harnessStamp: harness,
                    memoryAccounting: accounting),
                conditions: .init(
                    instrument: "llama.cpp LlamaCppRuntime.nativeBenchmark via yardstick",
                    run: run, runs: runs, passState: passState, contextTokensAllocated: contextTokensAllocated,
                    hostLoad: hostLoad))
            try writeNativeOutput(outputPath: outputPath, rawLine: line, record: record)
        }
        if mismatch {
            throw CLIError.invalidArgument("--llama-native-benchmark: a call's counts were not \(spec.prefill)x\(spec.decode)")
        }
        #else
        throw CLIError.invalidArgument("--llama-native-benchmark unavailable in YARDSTICK_SPM build")
        #endif
    }

    /// Apple's llm-benchmark measurement (BenchmarkMain.swift, apple/coreai-models d30b086) on the
    /// Core AI stock path — `CoreAIRuntime.nativeBenchmarkStock`, the code the iOS app runs too.
    /// `trials` timed trials after one warmup trial; one YARDSTICK_NATIVE_OK line per trial on
    /// stdout as it ends (the warmup's first, as trial 0, cold=1), and with `--output` the BEGIN
    /// line, those lines and the summary appended there, so scripts/import_native_benchmark.py
    /// reads either.
    static func runCoreAINativeBenchmark(
        runtime: any LLMRuntime, runtimeID: String, model: ModelInfo,
        spec: (prefill: Int, decode: Int), trials: Int, contextTokens: Int?, outputPath: String?
    ) async throws {
        #if !YARDSTICK_SPM
        guard let coreAI = runtime as? CoreAIRuntime else {
            throw CLIError.invalidArgument(
                "--coreai-native-benchmark requires --runtime core-ai (got '\(runtimeID)') — it measures the Core AI stock path")
        }
        // A model whose catalog entry names its export (`ModelInfo.coreAIAppleExport`) stands beside the other runtimes' rows: `--runs 4`
        // is four passes there too, the warmup trial being the first, and each pass is a whole record.
        let wholeRecords = model.coreAIAppleExport != nil
        let trials = wholeRecords ? max(trials - 1, 1) : trials
        let device = DeviceSnapshot.capture()
        let begin = "YARDSTICK_BEGIN native_benchmark model=\(model.id) prefill=\(spec.prefill) decode=\(spec.decode) runtime=core-ai trials=\(trials)"
        print(begin)
        fflush(stdout)
        let result = try await coreAI.nativeBenchmarkStock(
            model, prefill: spec.prefill, decode: spec.decode, trials: trials
        ) { setup, trial in
            print(CoreAINativeBenchmark.line(setup, trial, harness: BenchmarkRunner.harnessStamp))
            fflush(stdout)
        }
        if wholeRecords {
            print(CoreAINativeBenchmark.summaryLine(result))
            try await writeCoreAIRecords(result, runtime: runtime, model: model, device: device,
                                         contextTokens: contextTokens, outputPath: outputPath)
            return
        }
        // The bundle fixes the context; the lines carry its value, never a forced one.
        if let forced = contextTokens, forced != result.setup.contextTokens {
            print("YARDSTICK_WARN context_tokens_forced=\(forced) runtime_context_tokens=\(result.setup.contextTokens) recorded=\(result.setup.contextTokens) (fixed by the loaded artifact; the forced value does not apply)")
        }
        let summary = CoreAINativeBenchmark.summaryLine(result)
        print(summary)
        if let outputPath {
            let lines = [begin]
                + ([result.warmup] + result.trials).map { CoreAINativeBenchmark.line(result.setup, $0, harness: BenchmarkRunner.harnessStamp) }
                + [summary]
            if !FileManager.default.fileExists(atPath: outputPath) {
                FileManager.default.createFile(atPath: outputPath, contents: nil)
            }
            let handle = try FileHandle(forWritingTo: URL(fileURLWithPath: outputPath))
            try handle.seekToEnd()
            try handle.write(contentsOf: Data((lines.joined(separator: "\n") + "\n").utf8))
            try handle.close()
            FileHandle.standardError.write(Data("yardstick: appended to \(outputPath)\n".utf8))
        }
        #else
        throw CLIError.invalidArgument(
            "--coreai-native-benchmark unavailable in this build")
        #endif
    }

    #if !YARDSTICK_SPM
    /// The passes of one Core AI launch as records, like MLX's and llama.cpp's.
    private static func writeCoreAIRecords(
        _ result: CoreAINativeBenchmark.Result, runtime: any LLMRuntime, model: ModelInfo, device: DeviceSnapshot,
        contextTokens: Int?, outputPath: String?
    ) async throws {
        let setup = result.setup
        let label = await runtime.recordRuntimeLabel
        // The export's own size where that is fixed, else the asked one (`recordedContextTokens`); coreAIExport has the bundle's maximum.
        let context = await runtime.recordedContextTokens ?? contextTokens ?? setup.contextTokens
        let runs = result.trials.count + 1
        var mismatch = false
        for trial in [result.warmup] + result.trials {
            let run = trial.index + 1
            if trial.promptTokens != setup.prefill || trial.tokens != setup.decode {
                print("YARDSTICK_NATIVE_COUNT_MISMATCH runtime=core-ai run=\(run) prefill_tokens=\(trial.promptTokens) want=\(setup.prefill) decode_tokens=\(trial.tokens) want=\(setup.decode)")
                mismatch = true
                continue
            }
            let record = NativeBenchmarkRecord(
                timestamp: trial.endedAt, device: device, runtime: label,
                engineVersion: EnginePins.version(for: runtime.kind),
                engineArtifact: EnginePins.artifact(for: runtime.kind),
                model: model, modelRevision: HFDownloader.resolvedRevision(hfRepoId: model.hfRepoId),
                task: "native-benchmark-\(setup.prefill)x\(setup.decode)",
                metrics: .init(
                    coldRun: trial.cold,
                    promptTokenCount: trial.promptTokens,
                    generatedTokenCount: trial.tokens,
                    promptTokensPerSecond: trial.promptTokensPerSecond,
                    decodeTokensPerSecond: trial.decodeTokensPerSecond,
                    firstTokenLatencyMS: trial.promptSeconds * 1000,
                    loadTimeSeconds: trial.cold ? setup.prepare.seconds : 0,
                    memoryPeakDuringDecodeMB: trial.peakMB,
                    memoryMedianMB: trial.medianMB > 0 ? trial.medianMB : nil,
                    memoryMedianResidentMB: trial.medianResidentMB > 0 ? trial.medianResidentMB : nil,
                    memorySampleCount: trial.samples,
                    memoryPostTeardownFootprintMB: trial.footprintAfterMB,
                    contextTokensConfigured: context,
                    wallSeconds: trial.wallSeconds,
                    initialThermalState: trial.thermalInitial,
                    finalThermalState: trial.thermalFinal,
                    harnessStamp: BenchmarkRunner.harnessStamp,
                    firstEver: trial.cold && !setup.prepare.cached ? true : nil),   // as the importer marks the stock arm's
                conditions: .init(
                    instrument: "core-ai CoreAIRuntime.nativeBenchmarkStock (Apple's llm-benchmark) via yardstick",
                    run: run, runs: runs, passState: trial.cold ? .afterStartUpRun : .afterFullPass,
                    coreAIExport: setup.export))
            try writeNativeOutput(
                outputPath: outputPath,
                rawLine: CoreAINativeBenchmark.line(setup, trial, harness: BenchmarkRunner.harnessStamp), record: record)
        }
        if mismatch {
            throw CLIError.invalidArgument("--coreai-native-benchmark: a pass's counts were not \(setup.prefill)x\(setup.decode)")
        }
    }
    #endif

    static var buildFlavor: String {
        #if YARDSTICK_MAC_RELEASE
        return "mac-release"
        #elseif YARDSTICK_SPM
        return "spm-lite"
        #else
        return "full"
        #endif
    }

    // MARK: - `yardstick list`

    static var runtimeCatalogs: [(RuntimeKind, [ModelInfo])] {
        #if YARDSTICK_MAC_RELEASE
        return [
            (.mlxSwift, ModelCatalog.mlx),
            (.llamaCpp, ModelCatalog.llamaCpp),
            (.mediaPipe, ModelCatalog.liteRTLM),
            (.coreAI, ModelCatalog.coreAI),
        ]
        #else
        return [
            (.mlxSwift, ModelCatalog.mlx),
            (.coreMLLLM, ModelCatalog.coreML),
            (.executorch, ModelCatalog.executorch),
            (.llamaCpp, ModelCatalog.llamaCpp),
            (.anemll, ModelCatalog.anemll),
            (.appleFM, ModelCatalog.appleFM),
            (.mediaPipe, ModelCatalog.liteRTLM),
            (.coreAI, ModelCatalog.coreAI),
        ]
        #endif
    }

    /// Machine-readable catalog for cell-file preflight (scripts/validate_cells.py
    /// --catalog). Keys are RuntimeKind raw values, matching the cells grammar.
    static func listCatalogJSON() {
        var catalogs = runtimeCatalogs
        #if !YARDSTICK_MAC_RELEASE
        // Include the iPhone-only arms for cell-file validation.
        catalogs += [(.cactus, ModelCatalog.cactus), (.onnxRuntimeGenAI, ModelCatalog.onnxRuntimeGenAI)]
        #endif
        var models: [String: [[String: String]]] = [:]
        for (kind, catalog) in catalogs {
            models[kind.rawValue] = catalog.map {
                ["id": $0.id, "hfRepoId": $0.hfRepoId,
                 "quantization": $0.quantization, "displayName": $0.displayName]
            }
        }
        let payload: [String: Any] = [
            "flavor": buildFlavor,
            "harness": BenchmarkRunner.harnessStamp,
            "tasks": BenchmarkTaskCatalog.all.map { $0.id },
            "models": models,
        ]
        let data = try! JSONSerialization.data(
            withJSONObject: payload, options: [.prettyPrinted, .sortedKeys])
        FileHandle.standardOutput.write(data)
        FileHandle.standardOutput.write(Data("\n".utf8))
    }

    static func listCatalog() {
        print("Available runtimes (Mac CLI):")
        print("  mlx-swift    — MLX Swift LM (default, MLX GPU)")
        #if !YARDSTICK_MAC_RELEASE
        print("  coreml-llm   — CoreML via swift-transformers / CoreMLLLM (ANE / GPU)")
        print("  executorch   — PyTorch ExecuTorch (XNNPACK / CoreML delegate)")
        #endif
        print("  llama-cpp    — llama.cpp via vendored xcframework (CPU + Metal)")
        #if !YARDSTICK_MAC_RELEASE
        print("  anemll       — ANEMLL via vendored anemll-swift-cli (ANE)")
        print("  apple-fm     — Apple Foundation Models (macOS 26+, Apple-Intelligence-eligible Macs)")
        #endif
        print("  litert-lm    — LiteRT-LM (google-ai-edge/LiteRT-LM, Metal GPU; `--litert-backend cpu` = CPU arm (XNNPACK; `--litert-ynnpack on` = YNNPACK), stamped litert-lm-cpu)")
        print("  core-ai      — Apple Core AI (apple/coreai-models, macOS 27; side-loaded .aimodel bundles under BENCH_COREAI_MODELS_DIR)")
        print("")
        print("Available tasks:")
        print("  short-chat   — 128-token reply, measures TTFT + decode tok/s")
        for task in TextKindTask.all { print("  \(task.id) — \(task.summary)") }
        print("  long-context — 2K-token prefill + short reply, measures prefill")
        print("  cactus-parity— 1K-token prefill + 100-token reply, matches `cactus benchmark`")
        print("  sustained    — 512-token generation, watches thermal drift")
        print("  endurance-chat-30m — scripted multi-turn chat, 30 min; per-turn decode/memory/degeneracy series (litert-lm only)")
        print("  lifecycle    — short generation x N, mimics chat session reuse")
        print("")
        print("Available models per runtime — pass `--model <id-or-hf-repo>`.")
        for (kind, models) in runtimeCatalogs {
            guard !models.isEmpty else { continue }
            let label = kind == .llamaCpp ? "llama-cpp" : kind.rawValue
            print("\n  [\(label)]")
            for m in models {
                let size = m.onDiskSizeMB.map { "\($0) MB" } ?? "?"
                print("    \(m.id) — \(m.displayName) (\(m.quantization), ~\(size))")
            }
        }
    }

    // MARK: - Helpers

    static func makeRuntime(id: String,
                            litertBackend: MediaPipeRuntime.ComputeBackend = .gpu,
                            mlxDrafter: MLXRuntime.Drafter? = nil, mlxDrafterModel: String? = nil) throws -> any LLMRuntime {
        switch id {
        case "mlx-swift", "mlx":
            return MLXRuntime(drafter: mlxDrafter, drafterModel: mlxDrafterModel)
        // These adapters pull vendored SDKs not yet wired into the SwiftPM macOS
        // build (CoreMLLLM / executorch / llama.xcframework / AnemllCore); the
        // xcodebuild target still ships them. YARDSTICK_SPM is defined only for the
        // SwiftPM CLI, where their sources are excluded from YardstickKit.
        #if !YARDSTICK_SPM
        case "llama-cpp", "llama.cpp", "llamacpp":
            return LlamaCppRuntime()
        #endif
        #if !YARDSTICK_SPM && !YARDSTICK_MAC_RELEASE
        case "coreml-llm", "coreml":
            return CoreMLRuntime()
        case "executorch", "et":
            return ExecuTorchRuntime()
        case "anemll":
            return AnemllRuntime()
        #endif
        #if !YARDSTICK_SPM
        // Apple Core AI (CoreAILM, macOS 27): the same CoreAIRuntime the iOS app
        // ships, side-loaded bundles under BENCH_COREAI_MODELS_DIR. Xcode target
        // only — the coreai-models package is not a SwiftPM dependency of the
        // spm-lite CLI (Package.swift excludes the adapter).
        case "core-ai", "coreai":
            return CoreAIRuntime()
        #endif
        #if !YARDSTICK_MAC_RELEASE
        case "apple-fm", "apple", "fm", "foundation-models":
            return AppleFMRuntime()
        #endif
        case "litert-lm", "mediapipe":
            return MediaPipeRuntime(backend: litertBackend)
        default:
            #if YARDSTICK_MAC_RELEASE
            throw CLIError.invalidArgument("unknown runtime '\(id)' — supported: mlx-swift, llama-cpp, litert-lm, core-ai")
            #else
            throw CLIError.invalidArgument(
                "unknown runtime '\(id)' — supported on Mac: mlx-swift, coreml-llm, executorch, llama-cpp, anemll, apple-fm, litert-lm, core-ai"
            )
            #endif
        }
    }

    static func makeTask(id: String) throws -> any BenchmarkTask {
        switch id {
        case "short-chat":
            return ShortChatTask()
        case "long-context":
            return LongContextTask()
        case "sustained":
            return SustainedGenerationTask()
        case "lifecycle":
            return AppLifecycleTask()
        default:
            // Resolve any other registered task by id (e.g. long-context-8k /
            // long-context-32k sweep variants, energy) from the shared catalog.
            if let t = BenchmarkTaskCatalog.task(for: id) { return t }
            throw CLIError.invalidArgument(
                "unknown task '\(id)' — see `yardstick list`"
            )
        }
    }

    static func resolveModel(idOrHF: String?, runtime: any LLMRuntime) throws -> ModelInfo {
        let supported = runtime.supportedModels
        guard !supported.isEmpty else {
            throw CLIError.invalidArgument(
                "runtime \(runtime.kind.displayName) has no supportedModels listed"
            )
        }
        guard let idOrHF else {
            return supported[0]
        }
        if let match = supported.first(where: { $0.id == idOrHF || $0.hfRepoId == idOrHF }) {
            return match
        }
        // Fall back: synthesize a ModelInfo for any HF repo id. The runtime
        // will fail loadModel if the repo doesn't fit its expected layout.
        return ModelInfo(
            id: idOrHF,
            displayName: idOrHF,
            quantization: "?",
            hfRepoId: idOrHF
        )
    }

    static func appendJSONL<T: Encodable>(result: T, path: String) throws {
        let url = URL(fileURLWithPath: path)
        try FileManager.default.createDirectory(
            at: url.deletingLastPathComponent(),
            withIntermediateDirectories: true
        )
        let encoder = JSONEncoder()
        encoder.dateEncodingStrategy = .iso8601
        let line = try encoder.encode(result) + Data("\n".utf8)

        if FileManager.default.fileExists(atPath: url.path) {
            let handle = try FileHandle(forWritingTo: url)
            try handle.seekToEnd()
            try handle.write(contentsOf: line)
            try handle.close()
        } else {
            try line.write(to: url)
        }
    }

    static func printUsage() {
        print(
            """
            Yardstick — Apple Silicon AI benchmark CLI

            Usage:
              yardstick run --task <id> --runtime <id> --model <id|hf-repo> [--output <path>] [--warm] [--runs N]
                MLX text pairs: --mlx-drafter on|off --mlx-drafter-model OWNER/NAME
              yardstick list
              yardstick help

            Examples:
              yardstick run --task short-chat \\
                            --runtime mlx-swift \\
                            --model mlx-community/gemma-4-e2b-it-4bit

              yardstick run --task sustained \\
                            --runtime mlx-swift \\
                            --output results/raw/m4max-mlx-sustained.jsonl

            See `yardstick list` for the catalog of available tasks and models.
            """
        )
    }
}

// NDJSONWriter (endurance turn sidecar) lives in Sources/Benchmark/EnduranceSession.swift,
// shared with the iOS headless driver.

enum CLIError: Error, CustomStringConvertible {
    case invalidArgument(String)

    var description: String {
        switch self {
        case .invalidArgument(let msg):
            return msg
        }
    }
}

private extension Array where Element == String {
    func value(after index: inout Int) -> String {
        guard index + 1 < count else {
            FileHandle.standardError.write(Data(
                "flag \(self[index]) requires a value\n".utf8
            ))
            exit(2)
        }
        defer { index += 2 }
        return self[index + 1]
    }
}

import Foundation

public struct BenchmarkResult: Codable, Sendable, Identifiable {
    public let id: UUID
    /// schema/result.v1.json `schemaVersion`. Optional so pre-v1 JSON still decodes;
    /// every row this build writes carries 1 (verified missing from device rows on
    /// 2026-08-13 — fix 3 had landed engineVersion/engineArtifact without it).
    public let schemaVersion: Int?
    public let timestamp: Date
    public let device: DeviceSnapshot
    public let runtime: String
    /// The engine build that produced this row (schema v1 `engineVersion`): the vendored
    /// runtime's tag/commit as OBSERVED at build time by `scripts/stamp_engine_pins.sh`
    /// (via the `BenchEnginePins` Info.plist key — see `EnginePins`). `nil` on rows from
    /// builds that predate the stamp (pre-2026-08-05) or when the pin could not be read.
    /// Recorded because the v0.13.1→v0.15.0 re-measure had to reconstruct build identity
    /// from prose READMEs — engine identity must be data, not prose.
    public let engineVersion: String?
    /// Artifact identity when the engine is a prebuilt binary (schema v1 `engineArtifact`),
    /// e.g. "CLiteRTLM.xcframework.zip@v0.13.0 sha256:af23c77b…". Kept separate from
    /// `engineVersion` because the binary can lag the repo tag (the v0.13.1 LiteRT-LM
    /// checkout ships v0.13.0 engine zips).
    public let engineArtifact: String?
    public let model: ModelInfo
    /// The HF revision (commit hash) the model was actually resolved from, read out of the
    /// on-device hub cache's `refs/main` at run time. Recorded because it is the one fact
    /// that cannot be recovered later: the MLX E2B checkpoint question (2c3e507 vs 238767…,
    /// two uploads under one repo id with different key sets) was unanswerable from stored
    /// results precisely because nothing recorded it. `nil` for sideloaded bundles whose
    /// identity is the file itself (LiteRT .litertlm, GGUF, Cactus CQ, Core AI .aimodelc).
    public let modelRevision: String?
    public let task: String
    public let parameters: GenerationParameters
    public let metrics: Metrics
    public let outputSample: String
    /// Session-level derived stats for endurance tasks (schema v1 `endurance`,
    /// additive). `nil` on every other task. The full per-turn series lives in
    /// the raw sidecar this record's `endurance.turnsSidecar` names — derived
    /// stats travel with the record, raw series stay raw.
    public let endurance: EnduranceSummary?
    /// Run conditions the runtime reports (schema v1 `conditions`, the object the Android
    /// records carry): `nil`, and absent from the JSON, for every runtime but llama.cpp.
    public let conditions: RunConditions?

    public init(
        id: UUID = UUID(),
        schemaVersion: Int? = 1,
        timestamp: Date = Date(),
        device: DeviceSnapshot,
        runtime: String,
        engineVersion: String? = nil,
        engineArtifact: String? = nil,
        model: ModelInfo,
        modelRevision: String? = nil,
        task: String,
        parameters: GenerationParameters,
        metrics: Metrics,
        outputSample: String,
        endurance: EnduranceSummary? = nil,
        conditions: RunConditions? = nil
    ) {
        self.id = id
        self.schemaVersion = schemaVersion
        self.timestamp = timestamp
        self.device = device
        self.runtime = runtime
        self.engineVersion = engineVersion
        self.engineArtifact = engineArtifact
        self.model = model
        self.modelRevision = modelRevision
        self.task = task
        self.parameters = parameters
        self.metrics = metrics
        self.outputSample = outputSample
        self.endurance = endurance
        self.conditions = conditions
    }
}

/// What an engine had done in its process before the pass a record measures (`conditions.passState`), in the
/// words of methodology/fairness-rules.md, "same-state-rule". The first pass of a launch is the cold number.
public enum PassState: String, Codable, Sendable {
    /// Nothing: the pass came right after the load.
    case firstPass = "first pass"
    /// The engine's own run at load, shorter than a pass (Core AI: 1 and 256 dummy tokens, `engine.warmup`).
    case afterStartUpRun = "after a start-up run"
    /// At least one whole pass of the same task, on the same engine.
    case afterFullPass = "after a full pass"
    /// Whole passes in the same process, each on an engine that was built for it and released.
    case newEngine = "new engine in a used process"

    /// Pass `run` (1-based) of a `native-benchmark-<P>x<D>` launch; `engineKept` = every pass on the engine
    /// that was loaded once.
    public static func native(run: Int, engineKept: Bool) -> PassState {
        run == 1 ? .firstPass : (engineKept ? .afterFullPass : .newEngine)
    }

    /// The word as a console field (`pass_state=after_a_full_pass`): scripts/import_native_benchmark.py reads
    /// it back.
    public var consoleField: String {
        " pass_state=" + rawValue.replacingOccurrences(of: " ", with: "_")
    }
}

/// The `conditions` keys an Apple record carries (the Android runner writes many more).
/// Since 2026-10-19 llama.cpp reports how it built the prompt from the model's chat template,
/// and every runtime the version of a task prompt that changed under the same id; since
/// 2026-10-30 llama.cpp also reports its flash attention setting.
public struct RunConditions: Codable, Sendable {
    /// `jinja` (the model file's own template, rendered) | `builtin` (llama.cpp's built-in
    /// template set) | `bare` (no template: the run is not a measurement).
    public let chatTemplate: String?
    /// What the template was told about thinking; `nil` when no template applied.
    public let thinking: Thinking?
    /// llama.cpp's flash attention: the setting it was handed (`auto` | `enabled` | `disabled`)
    /// and, for `auto`, what it set it to (`auto, set to enabled`); `nil` for other runtimes.
    public let flashAttn: String?
    /// `BenchmarkTask.promptVersion` of the run's task; `nil` (no key) = the id's first text.
    public let promptVersion: String?

    /// Number of tokens in the context allocated by llama.cpp.
    public let contextTokensAllocated: Int?

    /// LiteRT-LM: what picked the tokens, in words (`MediaPipeRuntime.samplerWords`); `nil` for the other runtimes, which
    /// run the task's temperature 0.
    public let sampler: String?

    /// MLX on the Mac with `BENCH_MLX_WIRED=1`: the wired limit held during the generation, in bytes.
    public let mlxWiredLimitBytes: Int?

    /// What the engine had done in this process before the pass; `nil` (no key) where the caller or the
    /// runtime does not say (`BenchmarkRunner.Configuration.passesBefore`, `LLMRuntime.firstPassState`).
    public let passState: PassState?

    /// Seconds the program waited before this pass (`--cool-wait`), as they were; `nil` (no key) = it did not wait.
    public let restBeforeSeconds: Int?

    /// Was a helper model told to guess the next tokens? `nil` (no key) = nothing was said, and the engine's default held.
    public let speculativeDecoding: Bool?
    /// What it did in this pass; `nil` (no key) where it guessed nothing.
    public let drafter: DrafterReport?
    /// On a Mac: what kept its processors busy during the pass, under the key `pass`. The runner adds `beforeLaunch`
    /// (scripts/mac_host_busy.py); `nil` (no key) on an iPhone.
    public let hostLoad: [String: HostLoad]?

    public init(chatTemplate: String?, thinking: Thinking?, flashAttn: String? = nil,
                promptVersion: String? = nil, contextTokensAllocated: Int? = nil,
                mlxWiredLimitBytes: Int? = nil, passState: PassState? = nil, sampler: String? = nil,
                restBeforeSeconds: Int? = nil, speculativeDecoding: Bool? = nil, drafter: DrafterReport? = nil, hostLoad: HostLoad? = nil) {
        self.hostLoad = hostLoad.map { ["pass": $0] }
        self.restBeforeSeconds = restBeforeSeconds
        self.speculativeDecoding = speculativeDecoding
        self.drafter = drafter
        self.passState = passState
        self.sampler = sampler
        self.mlxWiredLimitBytes = mlxWiredLimitBytes
        self.contextTokensAllocated = contextTokensAllocated
        self.chatTemplate = chatTemplate
        self.thinking = thinking
        self.flashAttn = flashAttn
        self.promptVersion = promptVersion
    }

    /// A runtime's conditions (`LLMRuntime.recordConditions`) with the task's prompt version, the
    /// pass state, the rest before the pass and, on a Mac, the load of the machine during it:
    /// `nil` when there is none of them, so a record of an unversioned task on a runtime that
    /// reports nothing keeps having no `conditions`.
    static func record(_ runtime: RunConditions?, promptVersion: String?,
                       passState: PassState? = nil, restBeforeSeconds: Int? = nil,
                       hostLoad: HostLoad? = nil) -> RunConditions? {
        guard runtime != nil || promptVersion != nil || passState != nil || restBeforeSeconds != nil || hostLoad != nil else { return nil }
        return RunConditions(chatTemplate: runtime?.chatTemplate, thinking: runtime?.thinking,
                             flashAttn: runtime?.flashAttn, promptVersion: promptVersion,
                             contextTokensAllocated: runtime?.contextTokensAllocated,
                             mlxWiredLimitBytes: runtime?.mlxWiredLimitBytes, passState: passState,
                             sampler: runtime?.sampler, restBeforeSeconds: restBeforeSeconds,
                             speculativeDecoding: runtime?.speculativeDecoding, drafter: runtime?.drafter, hostLoad: hostLoad)
    }

    /// Set before the model loads for a run with or without a helper model: no program may think in those, where the model's
    /// template has a switch for it. 256 tokens of thoughts would be one kind of text for all six questions.
    public nonisolated(unsafe) static var noThoughts = false

    /// The thinking setting of a family every runtime runs the same way when the catalog entry
    /// sets none (methodology/fairness-rules.md, budget-mode-rule): off for Qwen3.5, every size, file
    /// and fine-tune (android/bench/run_cell.py THINKING_OFF_FAMILIES), and for Ornith 1.5, whose
    /// template thinks by default like Qwen3.5 4B's; on for MiniCPM5, whose `.litertlm` files answer
    /// at once when nothing is said, while the other runtimes' files think; `nil` for the rest.
    static func familyThinking(_ modelId: String) -> Bool? {
        if noThoughts { return false }
        let id = modelId.lowercased()
        if id.contains("minicpm5") { return true }
        return id.contains("qwen3.5") || id.contains("ornith-1.5") ? false : nil
    }

    /// `true` / `false` in the JSON when `enable_thinking` was passed, `"template-default"`
    /// when nothing was (the template's own default decides).
    public enum Thinking: Codable, Sendable {
        case passed(Bool)
        case templateDefault

        public var label: String {
            switch self {
            case .passed(let on): return on ? "true" : "false"
            case .templateDefault: return "template-default"
            }
        }

        public init(from decoder: Decoder) throws {
            let c = try decoder.singleValueContainer()
            if let on = try? c.decode(Bool.self) {
                self = .passed(on)
            } else if try c.decode(String.self) == "template-default" {
                self = .templateDefault
            } else {
                throw DecodingError.dataCorruptedError(in: c, debugDescription: "thinking: not a Bool or \"template-default\"")
            }
        }

        public func encode(to encoder: Encoder) throws {
            var c = encoder.singleValueContainer()
            switch self {
            case .passed(let on): try c.encode(on)
            case .templateDefault: try c.encode("template-default")
            }
        }
    }
}

/// What a helper model that guesses the next tokens did in one reply (`conditions.drafter`, schema/result.v1.json).
public struct DrafterReport: Codable, Sendable {
    public let guessedTokens: Int
    public let acceptedTokens: Int
    /// In percent, one decimal.
    public let acceptedPct: Double
    /// Tokens a round of guesses and their check added to the reply.
    public let tokensPerRound: Double

    public let repo: String?
    public let revision: String?
    public let passthroughReason: String?

    init(guessed: Int, accepted: Int, emitted: Int, rounds: Int, repo: String? = nil,
         revision: String? = nil, passthroughReason: String? = nil) {
        guessedTokens = guessed
        acceptedTokens = accepted
        acceptedPct = guessed > 0 ? (Double(accepted) / Double(guessed) * 1000).rounded() / 10 : 0
        tokensPerRound = rounds > 0 ? (Double(emitted) / Double(rounds) * 100).rounded() / 100 : 0
        self.repo = repo
        self.revision = revision
        self.passthroughReason = passthroughReason
    }

    /// From LiteRT-LM's counters of a turn; `nil` where no helper model guessed.
    init?(_ counted: [String: Double]) {
        guard let guessed = counted["mtp_num_draft_tokens"], guessed > 0, let rounds = counted["mtp_rounds"], rounds > 0 else { return nil }
        self.init(guessed: Int(guessed), accepted: Int(counted["mtp_num_accepted_tokens"] ?? 0),
                  emitted: Int(counted["mtp_emitted_tokens"] ?? 0), rounds: Int(rounds))
    }
}

/// Derived session stats for an endurance run (see `EnduranceChatTask` /
/// `methodology/endurance.md`). Every value here is computable from the turn
/// sidecar; they are duplicated onto the record so a session's verdicts —
/// decay, memory slope, degeneracy count, completion status — survive as data
/// even when only the summary layer is consulted.
public struct EnduranceSummary: Codable, Sendable {
    /// The task's wall-clock window as planned (`endurance-chat-<N>m`).
    public let plannedMinutes: Int
    /// Wall-clock actually covered, start of turn 1 → end of last turn.
    public let elapsedSeconds: Double
    /// Turns that finished (streamed to a natural end or the output cap).
    public let turnsCompleted: Int
    /// Conversations created *after* the first one because the next turn would
    /// not have fit the context budget. A rollover turn re-prefills from empty.
    public let conversationRollovers: Int
    /// Per-turn output cap actually enforced (native `maxOutputTokens`).
    public let turnOutputTokenCap: Int
    /// `completed` | `crash` (a turn threw) | `hang` (turn watchdog fired) |
    /// `empty-output` (three consecutive turns streamed no text — a collapse
    /// finding, cut short instead of spinning out the window). Failed sessions
    /// keep their record and their partial series (failed-runs-stay).
    public let status: String
    /// For non-completed sessions: the watchdog reason or the thrown error's
    /// description — the crash record must say why (stored-report-rule).
    public let failureDetail: String?
    /// Median engine decode tok/s over turns starting in the first
    /// `windowSeconds` of the session, and over turns starting in the last
    /// `windowSeconds`. The decay verdict compares like-for-like windows
    /// *within one session* — never across sessions (session-drift rule).
    public let windowSeconds: Double
    public let decodeTokSFirstWindowMedian: Double?
    public let decodeTokSLastWindowMedian: Double?
    /// (first − last) / first × 100; positive = the session got slower.
    public let decodeDecayPercent: Double?
    /// Least-squares slope of after-turn `phys_footprint` (memory.md basis)
    /// against turn index / minutes. A persistent positive slope that survives
    /// rollovers is the leak-class signal this task exists to catch.
    public let memorySlopeMBPerTurn: Double?
    public let memorySlopeMBPerMinute: Double?
    public let footprintAfterFirstTurnMB: Double?
    public let footprintAfterLastTurnMB: Double?
    /// Turns whose (thought + text) output tripped the degeneracy heuristic
    /// (looping n-grams / vocabulary collapse / special-token spam).
    public let degenerateTurnCount: Int
    public let firstDegenerateTurn: Int?
    /// Basename of the per-turn NDJSON sidecar next to this record
    /// (stored-report-rule: the series is the report).
    public let turnsSidecar: String?

    public init(
        plannedMinutes: Int, elapsedSeconds: Double, turnsCompleted: Int,
        conversationRollovers: Int, turnOutputTokenCap: Int, status: String,
        failureDetail: String?,
        windowSeconds: Double,
        decodeTokSFirstWindowMedian: Double?, decodeTokSLastWindowMedian: Double?,
        decodeDecayPercent: Double?,
        memorySlopeMBPerTurn: Double?, memorySlopeMBPerMinute: Double?,
        footprintAfterFirstTurnMB: Double?, footprintAfterLastTurnMB: Double?,
        degenerateTurnCount: Int, firstDegenerateTurn: Int?, turnsSidecar: String?
    ) {
        self.plannedMinutes = plannedMinutes
        self.elapsedSeconds = elapsedSeconds
        self.turnsCompleted = turnsCompleted
        self.conversationRollovers = conversationRollovers
        self.turnOutputTokenCap = turnOutputTokenCap
        self.status = status
        self.failureDetail = failureDetail
        self.windowSeconds = windowSeconds
        self.decodeTokSFirstWindowMedian = decodeTokSFirstWindowMedian
        self.decodeTokSLastWindowMedian = decodeTokSLastWindowMedian
        self.decodeDecayPercent = decodeDecayPercent
        self.memorySlopeMBPerTurn = memorySlopeMBPerTurn
        self.memorySlopeMBPerMinute = memorySlopeMBPerMinute
        self.footprintAfterFirstTurnMB = footprintAfterFirstTurnMB
        self.footprintAfterLastTurnMB = footprintAfterLastTurnMB
        self.degenerateTurnCount = degenerateTurnCount
        self.firstDegenerateTurn = firstDegenerateTurn
        self.turnsSidecar = turnsSidecar
    }
}

public struct GenerationParameters: Codable, Sendable, Hashable {
    public var maxTokens: Int
    public var temperature: Float
    public var topP: Float
    public var seed: UInt64?

    public init(maxTokens: Int, temperature: Float = 0.7, topP: Float = 0.9, seed: UInt64? = nil) {
        self.maxTokens = maxTokens
        self.temperature = temperature
        self.topP = topP
        self.seed = seed
    }

    public static let greedy = GenerationParameters(maxTokens: 128, temperature: 0.0, topP: 1.0)
    public static let chat = GenerationParameters(maxTokens: 512, temperature: 0.7, topP: 0.9)
}

public struct Metrics: Codable, Sendable {
    public let coldRun: Bool
    public let loadTimeSeconds: Double?
    public let downloadTimeSeconds: Double?

    /// Our clock, from the call to the first text the runtime handed over.
    public let firstTokenLatencyMS: Int
    /// LiteRT-LM text tasks (v0.21.0 and later): from the same call to the end of the first decode step of this pass, the
    /// engine's clock placed on ours (`EngineOpening`). The token can have been there up to `firstTokenDecodedSlackMS`
    /// earlier. LiteRT-LM hands a text over once it can be read, so `firstTokenLatencyMS` can be tokens later.
    public let firstTokenDecodedMS: Double?
    public let firstTokenDecodedSlackMS: Double?
    public let promptTokensPerSecond: Double
    public let decodeTokensPerSecond: Double
    /// End-to-end wall-clock rates measured by the harness itself, for every
    /// runtime, on the same basis: prompt = call start -> first chunk,
    /// decode = first chunk -> end of stream. `decodeTokensPerSecond` above
    /// prefers the engine's own counters where a runtime exposes them
    /// (LiteRT-LM, MLX), which excludes host-side detokenize/stream cost;
    /// these two fields are the like-for-like column across all arms.
    public let promptTokensPerSecondWallClock: Double?
    public let decodeTokensPerSecondWallClock: Double?
    public let promptTokenCount: Int
    public let generatedTokenCount: Int
    /// Number of `.chunk` (decoded-text) events actually streamed during the
    /// run. Distinct from `generatedTokenCount` (which prefers the runtime's
    /// `.info` decode-token count): when a run reports tokens but streams *no*
    /// text (`streamedChunkCount == 0` while `generatedTokenCount > 0`) the
    /// model produced only non-decodable / special tokens — i.e. a degenerate
    /// collapse, not a capture bug. Persisting it makes an empty `outputSample`
    /// self-diagnosing. Optional so pre-2026-06 JSONL still decodes.
    public let streamedChunkCount: Int?
    public let totalGenerationTimeSeconds: Double
    public let cancellationLatencyMS: Int?
    public let stopReason: String

    // Memory is `phys_footprint` (jetsam-charged) — see MemoryMonitor. Runs
    // captured before 2026-06 used resident_size (RSS); the two are not
    // byte-identical (phys_footprint runs higher; RSS omits compressed pages).
    public let memoryBaselineMB: Double
    public let memoryAfterLoadMB: Double?
    public let memoryPeakDuringDecodeMB: Double
    public let memoryAfterGenerationMB: Double
    /// Peak `resident_size` over the same window as `memoryPeakDuringDecodeMB`.
    /// Mapped-but-resident pages (mmap'd weights) land here and not in the
    /// footprint, so the gap between the two is the mapped share.
    public let memoryPeakResidentMB: Double?
    /// Median of the sampled footprints / resident sizes over the same window, plus the
    /// settled resident size at the end. Peak resident is page-cache noise (66-281%
    /// run-to-run, measured 2026-07-26); rank on the medians.
    public let memoryMedianMB: Double?
    public let memoryMedianResidentMB: Double?
    public let memoryFinalResidentMB: Double?
    /// Memory in three places over the same window as
    /// `memoryPeakDuringDecodeMB` (`methodology/memory.md` "Three places and a total",
    /// `MemoryMonitor`), MiB, nil on iOS and on records from an older binary: the peak
    /// and median of the total that counts each page once (phys_footprint + external +
    /// the pages in RAM of the regions that look wrapped by the GPU - their two measured
    /// overlaps) and of `external` (mapped file pages in the page table); the reading at
    /// the total's peak; the definition's name; and the overlap queries the window ran.
    public let memoryAccountingBasis: String?
    public let memoryPeakTotalMB: Double?
    public let memoryMedianTotalMB: Double?
    public let memoryPeakExternalMB: Double?
    public let memoryMedianExternalMB: Double?
    public let memoryAtTotalPeak: MemoryBreakdown?
    public let memoryOverlapQueries: Int?
    public let memoryOverlapQueryMS: Double?
    public let memoryOverlapFailedQueries: Int?
    /// The context (KV) budget this run was actually given, i.e. the value handed to
    /// `LLMRuntime.prepareContext`. Either the runner's prompt+output estimate or the
    /// `--context-tokens` override. Recorded because it is not derivable from anything
    /// else in the row, and a memory cell means nothing without it: the LiteRT card's
    /// 1,450 MB is at 2048, our pre-2026-07-27 cells sat at ~660-1,849.
    public let contextTokensConfigured: Int?
    /// Which measurement contract produced this cell. Bump it whenever the semantics of
    /// a recorded field change, so an inherited number can be told apart from a fresh one
    /// — the 92 MB deep-context cell rode five revisions because nothing on it said which
    /// harness it came from.
    public let harnessStamp: String?

    public let initialThermalState: String
    public let peakThermalState: String
    public let finalThermalState: String

    public let decodeRateRollingWindow: [Double]

    /// Inter-token latency distribution in milliseconds, derived from the
    /// gap between consecutive `.chunk` events. `nil` when fewer than two
    /// tokens were emitted. The p95 / p99 numbers surface the worst-case
    /// glitch that a chat UI will perceive as a stall, even when the
    /// average decode tok/s looks smooth.
    public let interTokenLatencyP50MS: Double?
    public let interTokenLatencyP95MS: Double?
    public let interTokenLatencyP99MS: Double?

    /// Estimated joules used during the run, derived from battery-level delta.
    /// `nil` when the run was too short for a 1% battery step to register.
    public let energyJoules: Double?
    /// Battery percentage drop observed during the run (e.g. 1.5 means -1.5%).
    public let batteryDeltaPercent: Float
    /// Joules per generated token, when both `energyJoules` and a token
    /// count are available.
    public let energyJoulesPerToken: Double?
    /// Average whole-system power over the measured window (joules / seconds).
    /// On iOS this is battery-delta-derived; on Mac it is injected post-hoc by
    /// `scripts/measure_energy.py` from `powermetrics`.
    public let averagePackagePowerW: Double?
    /// Length of the window the energy figure covers, in seconds.
    public let energyMeasurementWindowSeconds: Double?
    /// Where the energy number came from: `battery-tick-window` (iOS, measured
    /// between 5%-step battery-level transitions — the only basis valid for
    /// J/tok on iOS 27's coarse gauge), `battery-1pct` (legacy pre-r4 rows,
    /// start/end delta) or `powermetrics` (Mac). `nil` when no energy was
    /// measured (including when no tick window completed — never fabricated).
    public let energySource: String?
    /// Number of complete 5% battery steps inside the tick window (≥1; J is
    /// exactly ticks × 5% × pack capacity).
    public let energyTickCount: Int?
    /// Streamed chunks counted inside the tick window — the denominator of
    /// `energyJoulesPerToken` on the tick basis.
    public let energyWindowTokenCount: Int?
    /// Level-transition timestamps, seconds relative to generation start —
    /// the raw evidence a tick-window cell is audited from.
    public let batteryTickTimestamps: [Double]?

    public init(
        coldRun: Bool,
        loadTimeSeconds: Double?,
        downloadTimeSeconds: Double?,
        firstTokenLatencyMS: Int,
        firstTokenDecodedMS: Double? = nil,
        firstTokenDecodedSlackMS: Double? = nil,
        promptTokensPerSecond: Double,
        decodeTokensPerSecond: Double,
        promptTokensPerSecondWallClock: Double? = nil,
        decodeTokensPerSecondWallClock: Double? = nil,
        promptTokenCount: Int,
        generatedTokenCount: Int,
        streamedChunkCount: Int? = nil,
        totalGenerationTimeSeconds: Double,
        cancellationLatencyMS: Int?,
        stopReason: String,
        memoryBaselineMB: Double,
        memoryAfterLoadMB: Double?,
        memoryPeakDuringDecodeMB: Double,
        memoryAfterGenerationMB: Double,
        memoryPeakResidentMB: Double? = nil,
        memoryMedianMB: Double? = nil,
        memoryMedianResidentMB: Double? = nil,
        memoryFinalResidentMB: Double? = nil,
        contextTokensConfigured: Int? = nil,
        harnessStamp: String? = nil,
        initialThermalState: String,
        peakThermalState: String,
        finalThermalState: String,
        decodeRateRollingWindow: [Double],
        interTokenLatencyP50MS: Double?,
        interTokenLatencyP95MS: Double?,
        interTokenLatencyP99MS: Double?,
        energyJoules: Double?,
        batteryDeltaPercent: Float,
        energyJoulesPerToken: Double?,
        averagePackagePowerW: Double? = nil,
        energyMeasurementWindowSeconds: Double? = nil,
        energySource: String? = nil,
        energyTickCount: Int? = nil,
        energyWindowTokenCount: Int? = nil,
        batteryTickTimestamps: [Double]? = nil,
        memoryAccounting: MemoryAccounting? = nil
    ) {
        self.coldRun = coldRun
        self.loadTimeSeconds = loadTimeSeconds
        self.downloadTimeSeconds = downloadTimeSeconds
        self.firstTokenLatencyMS = firstTokenLatencyMS
        self.firstTokenDecodedMS = firstTokenDecodedMS
        self.firstTokenDecodedSlackMS = firstTokenDecodedSlackMS
        self.promptTokensPerSecond = promptTokensPerSecond
        self.decodeTokensPerSecond = decodeTokensPerSecond
        self.promptTokensPerSecondWallClock = promptTokensPerSecondWallClock
        self.decodeTokensPerSecondWallClock = decodeTokensPerSecondWallClock
        self.promptTokenCount = promptTokenCount
        self.generatedTokenCount = generatedTokenCount
        self.streamedChunkCount = streamedChunkCount
        self.totalGenerationTimeSeconds = totalGenerationTimeSeconds
        self.cancellationLatencyMS = cancellationLatencyMS
        self.stopReason = stopReason
        self.memoryBaselineMB = memoryBaselineMB
        self.memoryAfterLoadMB = memoryAfterLoadMB
        self.memoryPeakDuringDecodeMB = memoryPeakDuringDecodeMB
        self.memoryAfterGenerationMB = memoryAfterGenerationMB
        self.memoryPeakResidentMB = memoryPeakResidentMB
        self.memoryMedianMB = memoryMedianMB
        self.memoryMedianResidentMB = memoryMedianResidentMB
        self.memoryFinalResidentMB = memoryFinalResidentMB
        self.contextTokensConfigured = contextTokensConfigured
        self.harnessStamp = harnessStamp
        self.initialThermalState = initialThermalState
        self.peakThermalState = peakThermalState
        self.finalThermalState = finalThermalState
        self.decodeRateRollingWindow = decodeRateRollingWindow
        self.interTokenLatencyP50MS = interTokenLatencyP50MS
        self.interTokenLatencyP95MS = interTokenLatencyP95MS
        self.interTokenLatencyP99MS = interTokenLatencyP99MS
        self.energyJoules = energyJoules
        self.batteryDeltaPercent = batteryDeltaPercent
        self.energyJoulesPerToken = energyJoulesPerToken
        self.averagePackagePowerW = averagePackagePowerW
        self.energyMeasurementWindowSeconds = energyMeasurementWindowSeconds
        self.energySource = energySource
        self.energyTickCount = energyTickCount
        self.energyWindowTokenCount = energyWindowTokenCount
        self.batteryTickTimestamps = batteryTickTimestamps
        self.memoryAccountingBasis = memoryAccounting == nil ? nil : MemoryAccounting.basis
        self.memoryPeakTotalMB = memoryAccounting?.peakTotalMB
        self.memoryMedianTotalMB = memoryAccounting?.medianTotalMB
        self.memoryPeakExternalMB = memoryAccounting?.peakExternalMB
        self.memoryMedianExternalMB = memoryAccounting?.medianExternalMB
        self.memoryAtTotalPeak = memoryAccounting?.atTotalPeak
        self.memoryOverlapQueries = memoryAccounting?.overlapQueries
        self.memoryOverlapQueryMS = memoryAccounting?.overlapQueryMS
        self.memoryOverlapFailedQueries = memoryAccounting?.overlapFailedQueries
    }
}

/// One `native-benchmark-<P>x<D>` call as a schema-v1 record (`schema/result.v1.json`), shared by
/// the iOS app (`BenchmarkApp.swift`) and the Mac `yardstick` CLI (`Yardstick.swift`).
public struct NativeBenchmarkRecord: Encodable, Sendable {
    public struct Measured: Encodable, Sendable {
        public let coldRun: Bool
        /// Core AI: true on the first pass of a launch whose load built the bundle's specialization (`Prepare.cached` false); no metric pools it.
        public let firstEver: Bool?
        public let promptTokenCount: Int
        public let generatedTokenCount: Int
        public let promptTokensPerSecond: Double
        public let decodeTokensPerSecond: Double
        public let firstTokenLatencyMS: Double
        /// LiteRT-LM v0.21.0 and later (`EngineOpening.firstStepAtMost`); nil for every other engine.
        public let firstStepAtMostMS: Double?
        public let loadTimeSeconds: Double
        public let memoryPeakDuringDecodeMB: Double
        public let memoryPeakResidentMB: Double?
        public let memoryMedianMB: Double?
        public let memoryMedianResidentMB: Double?
        public let memorySampleCount: Int
        public let memoryPostTeardownFootprintMB: Double
        /// Memory in three places: the same fields as in `Metrics`, whose note on
        /// `memoryAccountingBasis` says what they hold.
        public let memoryAccountingBasis: String?
        public let memoryPeakTotalMB: Double?
        public let memoryMedianTotalMB: Double?
        public let memoryPeakExternalMB: Double?
        public let memoryMedianExternalMB: Double?
        public let memoryAtTotalPeak: MemoryBreakdown?
        public let memoryOverlapQueries: Int?
        public let memoryOverlapQueryMS: Double?
        public let memoryOverlapFailedQueries: Int?
        public let contextTokensConfigured: Int
        public let wallSeconds: Double
        public let initialThermalState: String
        public let finalThermalState: String
        public let harnessStamp: String

        public init(
            coldRun: Bool,
            promptTokenCount: Int,
            generatedTokenCount: Int,
            promptTokensPerSecond: Double,
            decodeTokensPerSecond: Double,
            firstTokenLatencyMS: Double,
            firstStepAtMostMS: Double? = nil,
            loadTimeSeconds: Double,
            memoryPeakDuringDecodeMB: Double,
            memoryPeakResidentMB: Double? = nil,
            memoryMedianMB: Double?,
            memoryMedianResidentMB: Double?,
            memorySampleCount: Int,
            memoryPostTeardownFootprintMB: Double,
            contextTokensConfigured: Int,
            wallSeconds: Double,
            initialThermalState: String,
            finalThermalState: String,
            harnessStamp: String,
            memoryAccounting: MemoryAccounting? = nil,
            firstEver: Bool? = nil
        ) {
            self.coldRun = coldRun
            self.firstEver = firstEver
            self.promptTokenCount = promptTokenCount
            self.generatedTokenCount = generatedTokenCount
            self.promptTokensPerSecond = promptTokensPerSecond
            self.decodeTokensPerSecond = decodeTokensPerSecond
            self.firstTokenLatencyMS = firstTokenLatencyMS
            self.firstStepAtMostMS = firstStepAtMostMS
            self.loadTimeSeconds = loadTimeSeconds
            self.memoryPeakDuringDecodeMB = memoryPeakDuringDecodeMB
            self.memoryPeakResidentMB = memoryPeakResidentMB
            self.memoryMedianMB = memoryMedianMB
            self.memoryMedianResidentMB = memoryMedianResidentMB
            self.memorySampleCount = memorySampleCount
            self.memoryPostTeardownFootprintMB = memoryPostTeardownFootprintMB
            self.contextTokensConfigured = contextTokensConfigured
            self.wallSeconds = wallSeconds
            self.initialThermalState = initialThermalState
            self.finalThermalState = finalThermalState
            self.harnessStamp = harnessStamp
            self.memoryAccountingBasis = memoryAccounting == nil ? nil : MemoryAccounting.basis
            self.memoryPeakTotalMB = memoryAccounting?.peakTotalMB
            self.memoryMedianTotalMB = memoryAccounting?.medianTotalMB
            self.memoryPeakExternalMB = memoryAccounting?.peakExternalMB
            self.memoryMedianExternalMB = memoryAccounting?.medianExternalMB
            self.memoryAtTotalPeak = memoryAccounting?.atTotalPeak
            self.memoryOverlapQueries = memoryAccounting?.overlapQueries
            self.memoryOverlapQueryMS = memoryAccounting?.overlapQueryMS
            self.memoryOverlapFailedQueries = memoryAccounting?.overlapFailedQueries
        }
    }

    public struct Conditions: Encodable, Sendable {
        public let instrument: String
        public let run: Int
        public let runs: Int
        /// What the engine had done in this process before this pass.
        public let passState: PassState
        /// LiteRT-LM: what picked the tokens, in words (`MediaPipeRuntime.samplerWords`: the model file's own sampler,
        /// or `greedy`); `nil` (no key) for the adapters that only ever take the most likely token.
        public let sampler: String?
        /// Seconds the program waited before this pass (`--native-cool-wait`); nil = it did not wait.
        public let restBeforeSeconds: Int?
        /// What our copy of the runtime's package changes for this run (`MediaPipeRuntime.nativePackageNote`);
        /// `nil` (no key) = nothing.
        public let enginePackage: String?
        public let nativePrompt: String?

        public let mlxModelClass: String?
        public let mlxPrefillSplit: String?
        public let contextTokensAllocated: Int?
        public let mlxWiredLimitBytes: Int?
        /// Core AI: which export ran (`CoreAINativeBenchmark.exportNote`).
        public let coreAIExport: String?
        /// `RunConditions.hostLoad`, for this pass.
        public let hostLoad: [String: HostLoad]?

        public init(instrument: String, run: Int, runs: Int, passState: PassState, restBeforeSeconds: Int? = nil, sampler: String? = nil,
                    nativePrompt: String? = nil, enginePackage: String? = nil,
                    mlxModelClass: String? = nil, mlxPrefillSplit: String? = nil,
                    contextTokensAllocated: Int? = nil, mlxWiredLimitBytes: Int? = nil, coreAIExport: String? = nil, hostLoad: HostLoad? = nil) {
            self.coreAIExport = coreAIExport
            self.hostLoad = hostLoad.map { ["pass": $0] }
            self.passState = passState
            self.sampler = sampler
            self.restBeforeSeconds = restBeforeSeconds
            self.enginePackage = enginePackage
            self.nativePrompt = nativePrompt
            self.mlxWiredLimitBytes = mlxWiredLimitBytes
            self.contextTokensAllocated = contextTokensAllocated
            self.mlxModelClass = mlxModelClass
            self.mlxPrefillSplit = mlxPrefillSplit
            self.instrument = instrument
            self.run = run
            self.runs = runs
        }
    }

    public var id: UUID
    public var schemaVersion: Int
    public let timestamp: Date
    public let device: DeviceSnapshot
    public let runtime: String
    public let engineVersion: String?
    public let engineArtifact: String?
    public let model: ModelInfo
    public let modelRevision: String?
    public let task: String
    public let metrics: Measured
    public let conditions: Conditions

    public init(
        id: UUID = UUID(),
        schemaVersion: Int = 1,
        timestamp: Date,
        device: DeviceSnapshot,
        runtime: String,
        engineVersion: String?,
        engineArtifact: String?,
        model: ModelInfo,
        modelRevision: String?,
        task: String,
        metrics: Measured,
        conditions: Conditions
    ) {
        self.id = id
        self.schemaVersion = schemaVersion
        self.timestamp = timestamp
        self.device = device
        self.runtime = runtime
        self.engineVersion = engineVersion
        self.engineArtifact = engineArtifact
        self.model = model
        self.modelRevision = modelRevision
        self.task = task
        self.metrics = metrics
        self.conditions = conditions
    }
}

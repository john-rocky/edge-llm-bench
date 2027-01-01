// replies FOLDER (--prompt-file FILE [--thinking true|false] | --prompt-tokens N) --tokens N [--replies N] [--rest SECONDS]
// Line references below are to ios/BenchmarkApp/Sources/Runtimes/CoreAIRuntime.swift.
import Foundation
import CoreAILanguageModels
import Tokenizers

struct Wrong: Error, CustomStringConvertible {
    let description: String
}

func say(_ text: String) { FileHandle.standardOutput.write(Data(text.utf8)) }

func line(_ facts: [String: Any]) throws {
    say(String(decoding: try JSONSerialization.data(withJSONObject: facts, options: [.sortedKeys]), as: UTF8.self) + "\n")
}

func uptime() -> Double { Double(DispatchTime.now().uptimeNanoseconds) / 1e9 }

// 1107-1127. A partial UTF-8 character may need more than one token.
struct IncrementalDetokenizer {
    private static let replacement: Unicode.Scalar = "\u{FFFD}"
    let tokenizer: any Tokenizer
    private(set) var ids: [Int] = []
    private var prefixOffset = 0
    private var readOffset = 0

    init(tokenizer: any Tokenizer) {
        self.tokenizer = tokenizer
    }

    mutating func append(_ id: Int) -> String {
        ids.append(id)
        let prefix = tokenizer.decode(tokens: Array(ids[prefixOffset..<readOffset])).unicodeScalars
        let window = tokenizer.decode(tokens: Array(ids[prefixOffset...])).unicodeScalars
        guard window.count > prefix.count, window.last != Self.replacement else { return "" }
        prefixOffset = readOffset
        readOffset = ids.count
        return String(String.UnicodeScalarView(window.dropFirst(prefix.count)))
    }
}

struct Runner {
    let engine: any InferenceEngine
    let tokenizer: any Tokenizer
    let eosTokenIds: Set<Int32>
    let context: Int?
    let vocabSize: Int

    // 715-721
    private static func metadataEosTokenIds(_ raw: Data) -> Set<Int32> {
        guard let root = try? JSONSerialization.jsonObject(with: raw) as? [String: Any],
              let language = root["language"] as? [String: Any],
              let ids = language["eos_token_ids"] as? [Any]
        else { return [] }
        return Set(ids.compactMap { ($0 as? Int).map(Int32.init) })
    }

    init(bundleURL: URL) async throws {
        // loadStock, 467, 487-491, 512-514, 530-547. The export selects the engine.
        let bundle = try LanguageModelBundle(at: bundleURL)
        let options = EngineOptions(
            prefillChunkSize: bundle.language.prefillChunkSize,
            prefillChunkThreshold: bundle.language.prefillChunkThreshold,
            tensorData: bundle.tensorData
        )
        let engine: any InferenceEngine
        engine = try await EngineFactory.createEngine(bundle: bundle, options: options)
        let tok = try await bundle.loadTokenizer()
        var apple: Set<Int32> = []
        if let e = tok.eosTokenId { apple.insert(Int32(e)) }
        if let dir = bundle.tokenizerPath {
            apple.formUnion(LanguageConfig.additionalStopTokenIds(from: dir, tokenizer: tok))
        }
        if let eot = agenticEndOfTurnTokenId(
            thinkingFormat: detectThinkingFormat(using: tok), tokenizer: tok),
            eot != tok.eosTokenId.map({ Int32($0) }) {
            apple.insert(eot)
        }
        let metadata = Self.metadataEosTokenIds(bundle.rawMetadata)

        // 553-556, 562, 566-572 and 92. A dynamic cache grows as needed.
        let sampling = SamplingConfiguration(temperature: 0)
        try engine.validateSamplingStrategy(sampling)
        try await engine.warmup(queryLength: 0, sampling: sampling)
        FileHandle.standardError.write(Data("device: \(String(describing: type(of: engine)))\n".utf8))
        self.engine = engine
        self.tokenizer = tok
        self.eosTokenIds = apple.union(metadata)
        self.context = engine is StaticShapeEngine ? bundle.maxContextLength : nil
        self.vocabSize = bundle.vocabSize
    }

    // The usual path is runGenerateStock:602. An explicit override uses the same
    // Tokenizers call as ios/BenchmarkApp/Sources/Runtimes/MLXBridges.swift:105-113
    // and the key from MLXRuntime.swift:210.
    func encode(_ prompt: String, thinking: Bool?) throws -> [Int] {
        if let thinking {
            let upstream = tokenizer
            let messages: [[String: any Sendable]] = [["role": "user", "content": prompt]]
            let tools: [[String: any Sendable]]? = nil
            let additionalContext: [String: any Sendable] = ["enable_thinking": thinking]
            return try upstream.applyChatTemplate(
                messages: messages, tools: tools, additionalContext: additionalContext
            )
        }
        let promptIds = try PromptUtils.maybeApplyTokenizerChatTemplate(.prompt(prompt), tokenizer: tokenizer)
        return promptIds
    }

    func ask(_ prompt: String, tokens: Int, thinking: Bool?) async throws {
        let asked = uptime()
        let promptIds = try encode(prompt, thinking: thinking)
        // 603-614. Only the outer clock includes the template and reset.
        let inputIds = promptIds.map { Int32($0) }
        try await engine.reset()
        let sampling = SamplingConfiguration(temperature: 0)
        let options = InferenceOptions(maxTokens: tokens, includeLogits: false)
        let prefillStart = uptime()
        let stream = try await engine.generate(
            with: inputIds,
            samplingConfiguration: sampling,
            inferenceOptions: options
        )
        // 622-650, 689-696. Count the yielded stop ID, never emit its text.
        var detokenizer = IncrementalDetokenizer(tokenizer: tokenizer)
        var firstTokenAt = 0.0, count = 0
        var first = 0.0, last = 0.0, texts = 0, pieces = 0
        for try await out in stream {
            if count == 0 { firstTokenAt = uptime() }
            count += 1
            try Task.checkCancellation()
            let tid = out.tokenId
            if eosTokenIds.contains(tid) {
                stream.setStopReason(.eos)
                break
            }
            let delta = detokenizer.append(Int(tid))
            // Like mlx_swift, include empty steps only between two pieces of text.
            if !delta.isEmpty || texts > 0 { pieces += 1 }
            if !delta.isEmpty {
                last = uptime() - asked
                if texts == 0 { first = last }
                texts = pieces
                say(delta)
            }
        }
        let end = uptime()
        switch stream.stopReason {
        case .cancelled?, .error?: throw Wrong(description: "Generation did not finish.")
        default: break
        }
        guard count > 0, firstTokenAt > prefillStart else { throw Wrong(description: "No timed token.") }
        var facts: [String: Any] = [
            "prompt_tokens": inputIds.count, "reply_tokens": count,
            "prefill_tps": Double(inputIds.count) / (firstTokenAt - prefillStart),
            "ttft_ms": 1000 * (firstTokenAt - asked)
        ]
        // next/lists/README.md: the first token belongs to prefill.
        facts["decode_tps"] = count > 1 && end > firstTokenAt ? Double(count - 1) / (end - firstTokenAt) : NSNull()
        if texts > 0 {
            facts["outside"] = ["first_text_ms": 1000 * first, "last_text_ms": 1000 * last,
                                "texts": texts, "end_ms": 1000 * (end - asked)] as [String: Any]
        }
        facts["context_tokens"] = context
        say("\n")
        try line(facts)
    }

    // 807-827, 866-868. The same seed and vocabulary for each reply.
    private static func randomPrompt(vocabSize: Int, count: Int, seed: UInt64) -> [Int32] {
        var state = seed &+ 0x9E37_79B9_7F4A_7C15
        var out = [Int32]()
        out.reserveCapacity(count)
        let v = UInt64(vocabSize)
        for _ in 0..<count {
            state = state &+ 0x9E37_79B9_7F4A_7C15
            var z = state
            z = (z ^ (z >> 30)) &* 0xBF58_476D_1CE4_E5B9
            z = (z ^ (z >> 27)) &* 0x94D0_49BB_1331_11EB
            z = z ^ (z >> 31)
            out.append(Int32(z % v))
        }
        return out
    }

    /// `Duration.inSeconds` (CoreAIShared, package access, so not visible here), same formula.
    private static func seconds(_ d: Duration) -> Double {
        let (secs, attoseconds) = d.components
        return Double(secs) + Double(attoseconds) / 1e18
    }

    func lengths(prefill: Int, generationTokens: Int) async throws {
        guard vocabSize > 0 else { throw Wrong(description: "No vocabulary size.") }
        let seed: UInt64 = 0
        let prompt = Self.randomPrompt(vocabSize: vocabSize, count: prefill, seed: seed)
        let sampling = SamplingConfiguration(temperature: 0)
        // benchmarkTrial, 735-762. No stop check or detokenization here.
        try? await Task.sleep(for: .milliseconds(50))
        try await engine.reset()

        let options = InferenceOptions(maxTokens: generationTokens, includeLogits: false)
        let start = SuspendingClock.now
        let stream = try await engine.generate(
            with: prompt, samplingConfiguration: sampling, inferenceOptions: options
        )

        var promptTime: Double = 0
        var genStart = SuspendingClock.now
        var count = 0
        for try await _ in stream {
            if promptTime == 0 {
                let now = SuspendingClock.now
                promptTime = Self.seconds(now - start)
                genStart = now
            }
            count += 1
        }

        let end = SuspendingClock.now
        let genTime = Self.seconds(end - genStart)
        let promptTps = promptTime > 0 ? Double(prompt.count) / promptTime : 0
        let decodeCount = max(0, count - 1)
        let genTps = genTime > 0 ? Double(decodeCount) / genTime : 0
        switch stream.stopReason {
        case .cancelled?, .error?: throw Wrong(description: "Generation did not finish.")
        default: break
        }
        guard count == generationTokens, promptTime > 0 else { throw Wrong(description: "Incomplete native reply.") }
        var facts: [String: Any] = [
            "prompt_tokens": prompt.count, "reply_tokens": count, "prefill_tps": promptTps,
            "ttft_ms": 1000 * promptTime, "outside": ["end_ms": 1000 * Self.seconds(end - start)]
        ]
        facts["decode_tps"] = genTps > 0 ? genTps : NSNull()
        facts["context_tokens"] = context
        try line(facts)
    }
}

func main() async throws {
    var words = Array(CommandLine.arguments.dropFirst()), given: [String: String] = [:]
    if words == ["--version"] {
        print("core-ai \(engineVersion)")
        return
    }
    guard let path = words.first, !path.hasPrefix("--") else { throw Wrong(description: "Give the folder of a model first.") }
    words.removeFirst()
    while let name = words.first {
        guard ["--prompt-file", "--prompt-tokens", "--tokens", "--replies", "--thinking", "--rest"].contains(name), words.count > 1 else {
            throw Wrong(description: "\(name) is not known, or has no value.")
        }
        given[name] = words[1]
        words.removeFirst(2)
    }
    func number(_ name: String, _ usual: Int?) throws -> Int {
        guard let value = given[name].map({ Int($0) ?? 0 }) ?? usual, value > 0 else { throw Wrong(description: "Give \(name) a number.") }
        return value
    }
    let tokens = try number("--tokens", 128), replies = try number("--replies", 1)
    guard let rest = Double(given["--rest"] ?? "0"), rest.isFinite, rest >= 0 else {
        throw Wrong(description: "Give --rest a nonnegative number of seconds.")
    }
    guard (given["--prompt-file"] == nil) != (given["--prompt-tokens"] == nil) else {
        throw Wrong(description: "Give either --prompt-file or --prompt-tokens.")
    }
    if let value = given["--thinking"], given["--prompt-file"] == nil || !["true", "false"].contains(value) {
        throw Wrong(description: "Use --thinking true or false with --prompt-file.")
    }
    let thinking = given["--thinking"].map { $0 == "true" }
    let question = try given["--prompt-file"].map { try String(contentsOf: URL(fileURLWithPath: $0), encoding: .utf8) }
    let prompt = question == nil ? try number("--prompt-tokens", nil) : 0
    let runner = try await Runner(bundleURL: URL(fileURLWithPath: path, isDirectory: true))
    for n in 1...replies {
        if n > 1 && rest > 0 { try await Task.sleep(for: .seconds(rest)) }
        say("<<< reply \(n) >>>\n")
        if let question {
            try await runner.ask(question, tokens: tokens, thinking: thinking)
        } else {
            try await runner.lengths(prefill: prompt, generationTokens: tokens)
        }
    }
}

do { try await main() } catch {
    FileHandle.standardError.write(Data("error: \(error)\n".utf8))
    exit(1)
}

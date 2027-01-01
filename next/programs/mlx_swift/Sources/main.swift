// Ask a model several times in one start of MLX Swift, or let it read and write given numbers of tokens.
//
//     replies FOLDER --prompt-file FILE --tokens N [--replies N] [--thinking true|false] [--rest SECONDS]
//     replies FOLDER --prompt-tokens N --tokens N [--replies N] [--rest SECONDS]
//
// Each reply starts with "<<< reply N >>>" and ends with one line of JSON.
// Chat uses the model's template, a fresh cache and greedy decoding.
// The native benchmark uses random tokens and runs to the token limit.
import Foundation
import MLX
import MLXLLM
import MLXLMCommon
import Synchronization
import Tokenizers

struct Wrong: Error, CustomStringConvertible {
    let description: String
}

struct Loader: MLXLMCommon.TokenizerLoader {
    func load(from directory: URL) async throws -> any MLXLMCommon.Tokenizer {
        Words(upstream: try await AutoTokenizer.from(modelFolder: directory))
    }
}

/// The tokenizer of swift-transformers in the form that mlx-swift-lm asks for.
struct Words: MLXLMCommon.Tokenizer, @unchecked Sendable {
    let upstream: any Tokenizers.Tokenizer
    func encode(text: String, addSpecialTokens: Bool) -> [Int] { upstream.encode(text: text, addSpecialTokens: addSpecialTokens) }
    func decode(tokenIds: [Int], skipSpecialTokens: Bool) -> String { upstream.decode(tokens: tokenIds, skipSpecialTokens: skipSpecialTokens) }
    func convertTokenToId(_ token: String) -> Int? { upstream.convertTokenToId(token) }
    func convertIdToToken(_ id: Int) -> String? { upstream.convertIdToToken(id) }
    var bosToken: String? { upstream.bosToken }
    var eosToken: String? { upstream.eosToken }
    var unknownToken: String? { upstream.unknownToken }
    func applyChatTemplate(messages: [[String: any Sendable]], tools: [[String: any Sendable]]?,
                           additionalContext: [String: any Sendable]?) throws -> [Int] {
        try upstream.applyChatTemplate(messages: messages, tools: tools, additionalContext: additionalContext)
    }
}

func say(_ text: String) { FileHandle.standardOutput.write(Data(text.utf8)) }

func line(_ facts: [String: Any]) throws {
    say(String(decoding: try JSONSerialization.data(withJSONObject: facts, options: [.sortedKeys]), as: UTF8.self) + "\n")
}

/// Seconds on a clock that nothing sets back.
func seconds() -> Double { Double(DispatchTime.now().uptimeNanoseconds) / 1e9 }

func speeds(prompt: Int, promptTime: Double, reply: Int, replyTime: Double, reason: GenerateStopReason = .length) -> [String: Any] {
    var steps = reply - 1
    if case .stop = reason { steps = reply }
    return ["prompt_tokens": prompt, "reply_tokens": reply, "prefill_tps": Double(prompt) / promptTime,
            "decode_tps": steps > 0 && replyTime > 0 ? Double(steps) / replyTime : NSNull()]
}

func ask(_ container: ModelContainer, _ question: String, tokens: Int, thinking: Bool?) async throws {
    let asked = seconds()
    let input = try await container.prepare(input: UserInput(prompt: question, additionalContext: thinking.map { ["enable_thinking": $0] }))
    let prepared = seconds() - asked
    var firstToken: Double?
    var first = 0.0, last = 0.0, texts = 0, pieces = 0
    var told: GenerateCompletionInfo?
    for await event in try await container.generate(input: input, parameters: GenerateParameters(maxTokens: tokens, temperature: 0)) {
        switch event {
        case .chunk(let text):
            let elapsed = seconds() - asked
            if firstToken == nil { firstToken = elapsed }
            // Count empty steps only between two pieces of text, as mlx_replies.py does.
            if !text.isEmpty || texts > 0 { pieces += 1 }
            guard !text.isEmpty else { continue }
            last = elapsed
            if texts == 0 { first = last }
            texts = pieces
            say(text)
        case .info(let info): told = info
        default: break
        }
    }
    let ended = seconds() - asked
    guard let told, told.promptTime > 0 else { throw Wrong(description: "mlx-swift-lm ended without its counts.") }
    if case .cancelled = told.stopReason { throw Wrong(description: "The reply was cancelled.") }
    var facts = speeds(prompt: told.promptTokenCount, promptTime: told.promptTime, reply: told.generationTokenCount, replyTime: told.generateTime, reason: told.stopReason)
    facts["ttft_ms"] = 1000 * (firstToken ?? (prepared + told.promptTime))
    if texts > 0 {
        facts["outside"] = ["first_text_ms": 1000 * first, "last_text_ms": 1000 * last, "texts": texts, "end_ms": 1000 * ended] as [String: Any]
    }
    say("\n")
    try line(facts)
}

/// The vocabulary size bounds the random token IDs.
func vocabulary(_ folder: URL) throws -> Int {
    let config = try JSONSerialization.jsonObject(with: Data(contentsOf: folder.appendingPathComponent("config.json"))) as? [String: Any] ?? [:]
    let text = config["text_config"] as? [String: Any] ?? [:]
    guard let size = (config["vocab_size"] ?? text["vocab_size"]) as? Int, size > 0 else { throw Wrong(description: "config.json has no vocab_size.") }
    return size
}

/// The lengths in which a model read its prompt, as the package tells them while it reads.
final class Steps: Sendable {
    private let told = Mutex((read: 0, lengths: [Int]()))
    func add(_ read: Int) {
        told.withLock { now in
            guard read > now.read else { return }
            now.lengths.append(read - now.read)
            now.read = read
        }
    }
    var lengths: [Int] { told.withLock { $0.lengths } }
}

func lengths(_ container: ModelContainer, _ folder: URL, prompt: Int, tokens: Int) async throws {
    let size = UInt64(try vocabulary(folder))
    // SplitMix64 with a fixed seed gives every computer the same tokens.
    var state: UInt64 = 0x9E37_79B9_7F4A_7C15
    let ids: [Int32] = (0..<prompt).map { _ in
        state &+= 0x9E37_79B9_7F4A_7C15
        var z = (state ^ (state >> 30)) &* 0xBF58_476D_1CE4_E5B9
        z = (z ^ (z >> 27)) &* 0x94D0_49BB_1331_11EB
        return Int32((z ^ (z >> 31)) % size)
    }
    let steps = Steps()
    let (promptTime, replyTime, count, whole) = try await container.perform { context in
        let began = seconds()
        // No step is given: each model reads in the step of its own class, 512 tokens for most.
        let prefill = PrefillParameters(stepSize: nil, chunking: .balanced) { read, _ in steps.add(read) }
        let parameters = GenerateParameters(maxTokens: tokens, temperature: 0, prefill: prefill)
        var iterator = try TokenIterator(input: LMInput(tokens: MLXArray(ids)), model: context.model, parameters: parameters)
        var start = seconds(), wait = 0.0, count = 0
        while iterator.next() != nil {
            if count == 0 {
                let first = seconds()
                wait = first - start
                start = first
            }
            count += 1
        }
        let replyTime = seconds() - start
        Stream.defaultStream(Device.defaultDevice()).synchronize()      // the step behind the last token is still under way
        return (iterator.promptPrefillTime + wait, replyTime, count, seconds() - began)
    }
    var facts = speeds(prompt: prompt, promptTime: promptTime, reply: count, replyTime: replyTime)
    facts["ttft_ms"] = 1000 * promptTime
    facts["outside"] = ["end_ms": 1000 * whole]
    guard steps.lengths.reduce(0, +) == prompt else { throw Wrong(description: "mlx-swift-lm did not tell the steps of the whole prompt.") }
    facts["prompt_split"] = steps.lengths.map(String.init).joined(separator: "+")
    try line(facts)
}

func main() async throws {
    var words = Array(CommandLine.arguments.dropFirst()), given: [String: String] = [:]
    if words == ["--version"] {
        print("mlx-swift \(engineVersion)")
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
    FileHandle.standardError.write(Data("device: \(Device.defaultDevice())\n".utf8))
    let folder = URL(fileURLWithPath: path)
    let container = try await LLMModelFactory.shared.loadContainer(from: folder, using: Loader())
    // The thoughts of a model are a part of its reply here, as in every other engine.
    await container.update { $0.configuration.reasoningConfig = nil }
    for n in 1...replies {
        if n > 1 && rest > 0 { try await Task.sleep(for: .seconds(rest)) }
        say("<<< reply \(n) >>>\n")
        if let question { try await ask(container, question, tokens: tokens, thinking: thinking) } else {
            try await lengths(container, folder, prompt: prompt, tokens: tokens)
        }
    }
}

do { try await main() } catch {
    FileHandle.standardError.write(Data("error: \(error)\n".utf8))
    exit(1)
}

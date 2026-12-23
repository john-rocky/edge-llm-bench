#if canImport(MLXLMCommon)
import MLXLMCommon
import Synchronization

/// `--mlx-native-step`: the prompt step MLX's forced benchmark hands the package.
public enum MLXNativeStep: Equatable, Sendable {
    /// The step of the stored rows (`MLXNativePrefill.standardStep`). The default.
    case standard
    /// None: each model class takes its own, 512 for most (Gemma 3's text class 128).
    case package
    case tokens(Int)

    /// `package`, or a number of tokens from 1 to 1023.
    public init?(_ text: String) {
        if text == "package" {
            self = .package
        } else if let n = Int(text), (1...MLXNativePrefill.maxStepSize).contains(n) {
            self = .tokens(n)
        } else {
            return nil
        }
    }

    /// The harness stamp names a step that is not the default. Without one a row has the stamp it always had.
    public var harnessSuffix: String {
        switch self {
        case .standard: ""
        case .package: "+mlx-default-step"
        case .tokens(let n): "+mlx-step-\(n)"
        }
    }
}

/// Configure one native benchmark call and keep the boundaries reported by model.prepare.
final class MLXNativePrefill: Sendable {
    /// The largest step. The MLX core inside mlx-swift 0.33.0 (36969c094) runs a chunk of 1,024 tokens or more through
    /// `attention_nax_dsplit` where the head dimension is 256 (Gemma) and the GPU has neural accelerators (M5), and
    /// that shader does not compile there (ml-explore/mlx#4832; repaired in mlx-swift 0.33.1).
    static let maxStepSize = 1023
    #if os(macOS)
    static let onMac = true
    #else
    static let onMac = false
    #endif

    /// The step handed to the package; nil leaves each model class its own.
    let passedStep: Int?
    private let progress = Mutex((processed: 0, chunks: [Int]()))

    /// The text classes of the package (LLMModel.prepare) hand a prompt of total <= step to one forward, which then
    /// computes the logits of every position. A step below the prompt leaves the last token to a forward of its own.
    init(promptCount: Int, step: MLXNativeStep = .standard, mac: Bool = MLXNativePrefill.onMac) {
        switch step {
        case .standard: passedStep = Self.standardStep(promptCount: promptCount, mac: mac)
        case .package: passedStep = nil
        case .tokens(let n): passedStep = min(n, max(1, promptCount - 1))
        }
    }

    /// 1,024 tokens are one chunk and the last token on the Mac (`1023+1`). The iPhone's step is not below a prompt of up
    /// to 1,024: Gemma's class for pictures reserves the last token itself (`1023+1`), and a text class takes the whole
    /// prompt as one chunk (`1024`).
    static func standardStep(promptCount: Int, mac: Bool) -> Int {
        if !mac && promptCount <= 1024 { return max(512, promptCount) }
        return min(maxStepSize, max(1, promptCount - 1))
    }

    var parameters: PrefillParameters {
        PrefillParameters(stepSize: passedStep, chunking: .balanced) { processed, _ in
            self.progress.withLock { state in
                if processed > state.processed {
                    state.chunks.append(processed - state.processed)
                    state.processed = processed
                }
            }
        }
    }

    var chunks: [Int] { progress.withLock { $0.chunks } }
    /// The step of the call that ran: the one passed, else the longest chunk, which is what the class's own gave.
    var stepSize: Int { passedStep ?? chunks.max() ?? 0 }
}
#endif

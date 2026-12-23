#if canImport(MLXLMCommon)
import MLXLMCommon
import Synchronization

/// Configure one native benchmark call and keep the boundaries reported by model.prepare.
final class MLXNativePrefill: Sendable {
    /// Upper bound on a single MLX prefill chunk. The MLX core in mlx-swift 0.33.0 takes its
    /// `attention_nax_dsplit` shader for a chunk of 1024 tokens or more when the model's
    /// head dimension is 256 and the GPU has neural accelerators (M5), and that shader fails
    /// to compile there (ml-explore/mlx#4832, repaired in mlx-swift 0.33.1). So the Mac stays
    /// one token below; a 1K prompt is still one chunk (`[1023, 1]`).
    #if os(macOS)
    static let maxStepSize = 1023
    #else
    static let maxStepSize = 1024
    #endif

    let stepSize: Int
    private let progress = Mutex((processed: 0, chunks: [Int]()))

    init(promptCount: Int) {
        #if os(macOS)
        // LLMModel.prepare returns the entire prompt for total <= stepSize.
        // Cross that threshold and reserve the last token for the logits, capped at
        // maxStepSize so 2K–32K native prompts chunk cleanly instead of one giant dispatch.
        stepSize = min(Self.maxStepSize, max(1, promptCount - 1))
        #else
        // Gemma's VLM text-only prepare already reserves the last token; cap at maxStepSize
        // for long prompts so mobile/iOS native prefill stays within Metal kernel limits.
        stepSize = min(Self.maxStepSize, max(512, promptCount))
        #endif
    }

    var parameters: PrefillParameters {
        PrefillParameters(stepSize: stepSize, chunking: .balanced) { processed, _ in
            self.progress.withLock { state in
                if processed > state.processed {
                    state.chunks.append(processed - state.processed)
                    state.processed = processed
                }
            }
        }
    }

    var chunks: [Int] { progress.withLock { $0.chunks } }
}
#endif

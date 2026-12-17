#if canImport(MLXLMCommon) && !MLX_LM_PREFILL_STEP_SIZE_API
import MLXLMCommon
import Synchronization

/// Configure one native benchmark call and keep the boundaries reported by model.prepare.
final class MLXNativePrefill: Sendable {
    /// Upper bound on a single MLX prefill chunk. Uncapped >= 2048-token dispatches fail
    /// Metal shader compilation in mlx-swift's `attention_nax_dsplit` on M5 Max, while
    /// <= 1024 preserves single-chunk prefill for 1K prompts (`[1023, 1]`).
    static let maxStepSize = 1024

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

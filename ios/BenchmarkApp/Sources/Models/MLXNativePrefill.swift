#if canImport(MLXLMCommon) && !MLX_LM_PREFILL_STEP_SIZE_API
import MLXLMCommon
import Synchronization

/// Configure one native benchmark call and keep the boundaries reported by model.prepare.
final class MLXNativePrefill: Sendable {
    let stepSize: Int
    private let progress = Mutex((processed: 0, chunks: [Int]()))

    init(promptCount: Int) {
        #if os(macOS)
        // LLMModel.prepare returns the entire prompt for total <= stepSize.
        // Cross that threshold and reserve the last token for the logits.
        stepSize = max(1, promptCount - 1)
        #else
        // Gemma's VLM text-only prepare already reserves the last token.
        stepSize = max(2048, promptCount)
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
